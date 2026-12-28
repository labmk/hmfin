"""Series for charts (docs/architecture.md, "Quality rules": charts inside hmfin).

Every series is a sum over rows hmfin already keeps, per currency and never converted. They are
read behind the person's own sign-in only: a money figure never goes to Prometheus or Grafana.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3

from . import budget, errors

NAMES = ("cashflow", "category", "group", "tag", "balance", "value", "upcoming", "portfolio", "networth", "tax")
_DAY = re.compile(r"^\d{4}-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?$")
MONTHS = 12   # the default window: the last twelve months up to today


def _bound(v: str | None, end: bool) -> str | None:
    """YYYY-MM or YYYY-MM-DD; a month is its first day (from) or its last (to)."""
    if not v:
        return None
    if not _DAY.match(v):
        raise errors.Invalid("from and to are YYYY-MM or YYYY-MM-DD")
    if len(v) == 10:
        dt.date.fromisoformat(v)
        return v
    y, m = int(v[:4]), int(v[5:])
    if not end:
        return f"{v}-01"
    nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return (nxt - dt.timedelta(days=1)).isoformat()


def window(frm: str | None, to: str | None, today: dt.date) -> tuple[str, str]:
    lo, hi = _bound(frm, False), _bound(to, True)
    hi = hi or today.isoformat()
    if not lo:
        h = dt.date.fromisoformat(hi)
        y, m = h.year, h.month - (MONTHS - 1)
        while m < 1:
            y, m = y - 1, m + 12
        lo = dt.date(y, m, 1).isoformat()
    if lo > hi:
        raise errors.Invalid("from is after to")
    return lo, hi


def months(lo: str, hi: str) -> list[str]:
    y, m = int(lo[:4]), int(lo[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= hi[:7]:
        out.append(f"{y:04d}-{m:02d}")
        y, m = y + (m == 12), m % 12 + 1
    return out


def _filters(account: int | None, category: str | None, tag: str | None,
             accounts: frozenset | None = None) -> tuple[str, list]:
    sql, args = "", []
    if account is not None:
        sql += " AND t.account_id = ?"
        args.append(account)
    if accounts is not None:   # the accounts a person chose to see on Trends
        sql += f" AND t.account_id IN ({','.join('?' * len(accounts)) or 'NULL'})"
        args.extend(sorted(accounts))
    if category:
        sql += " AND t.category = ?"
        args.append(category)
    if tag:
        sql += (" AND t.id IN (SELECT it.item_id FROM item_tag it JOIN tag g ON g.id = it.tag_id "
                "WHERE it.item_kind = 'txn' AND g.slug = ?)")
        args.append(tag)
    return sql, args


def _monthly(conn, lo, hi, key_sql: str, join: str, where: str, args: list) -> list[dict]:
    """Booked money per month and key, zero-filled over the window, one line per key and currency."""
    rows = conn.execute(
        f"SELECT substr(t.booking_date, 1, 7) AS ym, {key_sql} AS k, t.currency AS cur, SUM(t.amount_cents) AS s "
        f"FROM txn t {join} WHERE t.status = 'booked' AND t.booking_date >= ? AND t.booking_date <= ?{where} "
        f"GROUP BY ym, k, cur", [lo, hi, *args]).fetchall()
    span = months(lo, hi)
    lines: dict[tuple[str, str], dict[str, int]] = {}
    for r in rows:
        lines.setdefault((r["k"], r["cur"]), {})[r["ym"]] = r["s"]
    return [{"key": k, "currency": cur, "points": [[ym, pts.get(ym, 0)] for ym in span]}
            for (k, cur), pts in sorted(lines.items(), key=lambda kv: (kv[0][1], str(kv[0][0])))]


def group(conn, lo: str, hi: str, where: str, args: list) -> list[dict]:
    """Money out per month and budget group. A booking without a category, or with a group the plugin does
    not know, is "other", as in the bookings behind it. A refund is money in and lowers no group."""
    from . import store
    known = [g for g, _ in store.plugin(conn).GROUPS]
    return _monthly(conn, lo, hi, f"CASE WHEN c.grp IN ({','.join(f"'{g}'" for g in known)}) THEN c.grp ELSE 'other' END",
                    "LEFT JOIN category c ON c.slug = t.category", " AND t.amount_cents < 0" + where, args)


def balance(conn, lo: str, hi: str, account: int | None, accounts: frozenset | None = None) -> list[dict]:
    """Per account, the balance at the end of every day a booking moved it, inside the window, and the
    stretches no statement covers (`gaps`, [from, to] days).

    A statement's balances are the truth ("saldo from the statement is a single
    source of truth"): its opening sets the level on its first day, its bookings move it, its closing
    sets it on its last day. Outside every statement the bookings move the level from the nearest
    balance and the days are a gap, drawn dotted: a household never sends every statement. An account
    with no statement balance has no line: a running sum from zero would be a guess."""
    out = []
    accts = conn.execute("SELECT id, name, currency, closed_on FROM fin_account" + (" WHERE id = ?" if account is not None else "")
                         + " ORDER BY id", ([account] if account is not None else [])).fetchall()
    for a in accts:
        if accounts is not None and a["id"] not in accounts:
            continue
        stmts = conn.execute(
            "SELECT COALESCE(period_from, period_to) AS f, period_to AS t, opening_cents AS o, closing_cents AS c "
            "FROM document WHERE account_id = ? AND state = 'accepted' AND closing_cents IS NOT NULL "
            "AND period_to IS NOT NULL ORDER BY f, t", (a["id"],)).fetchall()
        if not stmts:
            continue
        days = {r["d"]: r["s"] for r in conn.execute(
            "SELECT booking_date AS d, SUM(amount_cents) AS s FROM txn WHERE account_id = ? AND status = 'booked' "
            "GROUP BY booking_date", (a["id"],))}
        starts = {}
        for st in stmts:
            if st["o"] is not None and st["f"] < st["t"]:
                starts.setdefault(st["f"], st["o"])
        ends = {}
        for st in stmts:
            ends[st["t"]] = st["c"]
        first = stmts[0]
        # the level before the earliest day: back from the first balance through the bookings before it
        if first["f"] in starts:
            run = starts[first["f"]] - sum(v for d, v in days.items() if d < first["f"])
        else:
            run = first["c"] - sum(v for d, v in days.items() if d <= first["t"])
        level = {}
        for d in sorted(set(days) | set(starts) | set(ends)):
            if d in starts:
                run = starts[d]            # the opening is the balance before this day's bookings
            run += days.get(d, 0)
            if d in ends:
                run = ends[d]              # the closing is the balance at the end of this day
            level[d] = run
        pts = [[d, v] for d, v in sorted(level.items()) if lo <= d <= hi]
        before = [v for d, v in sorted(level.items()) if d < lo]
        head = before[-1] if before else None
        if head is None and min(level) > lo:
            head = level[min(level)] - days.get(min(level), 0) if min(level) not in starts else starts[min(level)]
        if head is not None and (not pts or pts[0][0] != lo) and lo <= hi:
            pts.insert(0, [lo, head])
        if pts:
            end = min(hi, counted_to(a["closed_on"], max(days, default=None)) or hi)
            out.append({"key": a["name"], "account": a["id"], "currency": a["currency"], "points": pts,
                        "gaps": _gaps(covered(conn, a["id"]), lo, end) if lo <= end else []})
    return out


def counted_to(closed_on: str | None, last_booking: str | None) -> str | None:
    """The last day an account's statements are expected for; None while it is open. A booking after
    the day a person typed in proves the account lived on, so it counts up to that booking."""
    return max(closed_on, last_booking or "") if closed_on else None


def covered(conn, account_id: int) -> list[tuple[str, str]]:
    """The [from, to] days the account's accepted statements cover, with the permitted gaps between two
    of them: at most `gap_days` long, and the first one's closing balance is exactly the next one's
    opening. A bank's monthly statement can end on the last banking day, so 31 January, a Saturday, is
    in none. A difference of a cent is a booking nobody sent, so no amount is ever permitted."""
    from . import settings
    rows = conn.execute(
        "SELECT COALESCE(period_from, period_to) AS f, period_to AS t, period_from, opening_cents AS o, closing_cents AS c "
        "FROM document WHERE account_id = ? AND state = 'accepted' AND period_to IS NOT NULL ORDER BY f, t", (account_id,)).fetchall()
    allow, last, out = settings.value(settings.GAP_DAYS), None, []
    for r in rows:
        if last and r["f"] > last["t"] and r["period_from"] and r["o"] is not None and r["o"] == last["c"]:
            f, t = dt.date.fromisoformat(last["t"]) + dt.timedelta(days=1), dt.date.fromisoformat(r["f"]) - dt.timedelta(days=1)
            if 0 <= (t - f).days < allow:
                out.append((f.isoformat(), t.isoformat()))
        out.append((r["f"], r["t"]))
        if not last or r["t"] >= last["t"]:
            last = r
    return out


def _gaps(covered: list[tuple[str, str]], lo: str, hi: str) -> list[list[str]]:
    """The days of [lo, hi] outside every [from, to] in `covered`, as [from, to] runs."""
    out, at = [], dt.date.fromisoformat(lo)
    end = dt.date.fromisoformat(hi)
    for f, t in sorted(covered):
        f, t = dt.date.fromisoformat(f), dt.date.fromisoformat(t)
        if t < at:
            continue
        if f > at:
            out.append([at.isoformat(), min(f - dt.timedelta(days=1), end).isoformat()])
        at = max(at, t + dt.timedelta(days=1))
        if at > end:
            break
    if at <= end:
        out.append([at.isoformat(), end.isoformat()])
    return [g for g in out if g[0] <= g[1]]


def upcoming(conn, today: dt.date, account: int | None) -> tuple[str, str, list[dict]]:
    """hmfin#3: the plan's outgoing payments over the next twelve months, per budget group: what
    the recurring rows (detected, typed in, or a loan's instalment) say will go out."""
    lo = today.replace(day=1)
    hi = budget.add_months(lo, MONTHS) - dt.timedelta(days=1)
    span = months(lo.isoformat(), hi.isoformat())
    lines: dict[tuple[str, str], dict[str, int]] = {}
    for r in conn.execute("SELECT r.*, a.currency FROM recurring r JOIN fin_account a ON a.id = r.account_id "
                          "WHERE r.active = 1 AND r.amount_cents < 0" + (" AND r.account_id = ?" if account is not None else ""),
                          ([account] if account is not None else [])):
        for d in budget.occurrences(r, max(lo, today), hi):
            box = lines.setdefault((r["grp"], r["currency"]), {})
            box[f"{d:%Y-%m}"] = box.get(f"{d:%Y-%m}", 0) + r["amount_cents"]
    out = [{"key": k, "currency": cur, "points": [[ym, pts.get(ym, 0)] for ym in span]}
           for (k, cur), pts in sorted(lines.items())]
    return lo.isoformat(), hi.isoformat(), out


def _ends(lo: str, hi: str) -> list[tuple[str, dt.date]]:
    """Each month of the window and the day it is valued on: its last day, or `hi` in the last."""
    out = []
    for ym in months(lo, hi):
        end = dt.date.fromisoformat(_bound(ym, True))
        out.append((ym, min(end, dt.date.fromisoformat(hi))))
    return out


def portfolio_lines(conn, lo: str, hi: str, account: int | None) -> list[dict]:
    """hmfin#2: per holding, its value at each month's end: quantity then x the latest price then.
    A month before the first trade, or with no price yet, has no point."""
    from . import portfolio
    lines: dict[tuple[str, str], list] = {}
    for ym, end in _ends(lo, hi):
        for h in portfolio.holdings(conn, end, account):
            if h["value_cents"] is not None and h["quantity_micro"]:
                lines.setdefault((h["name"], h["currency"]), []).append([ym, h["value_cents"]])
    return [{"key": k, "currency": cur, "points": pts} for (k, cur), pts in sorted(lines.items())]


def depot_values(conn, lo: str, hi: str, accounts: frozenset) -> list[dict]:
    """Each chosen depot's value in EUR at the window's start and every month's end, shaped as `balance` lines."""
    from . import portfolio
    before = dt.date.fromisoformat(lo) - dt.timedelta(days=1)
    days = [(lo, before)] + [(d.isoformat(), d) for _, d in _ends(lo, hi) if d.isoformat() > lo]
    out = []
    for a in conn.execute("SELECT id, name FROM fin_account WHERE kind = 'depot' ORDER BY id").fetchall():
        if a["id"] not in accounts:
            continue
        pts = [[at, v] for at, day in days if (v := portfolio.value_on(conn, day, a["id"]).get("EUR")) is not None]
        if any(v for _, v in pts):
            out.append({"key": a["name"], "account": a["id"], "currency": "EUR", "points": pts, "gaps": []})
    return out


def networth(conn, lo: str, hi: str) -> list[dict]:
    """hmfin#2: at each month's end, per currency, what the accounts hold (their statement-anchored
    balance), what the depots are worth, and what the loans still owe, and the three together. An
    account counts from its first known balance; a loan from a month before its first instalment."""
    from . import loans, portfolio
    bal = balance(conn, lo, hi, None)
    cur_of = {r["id"]: r["currency"] for r in conn.execute("SELECT id, currency FROM fin_account")}
    loan_rows = [dict(r) for r in conn.execute("SELECT l.*, COALESCE(a.currency, 'EUR') AS cur FROM loan l "
                                                "LEFT JOIN fin_account a ON a.id = l.account_id")]
    parts: dict[str, dict[str, list]] = {}
    for ym, end in _ends(lo, hi):
        e = end.isoformat()
        sums: dict[str, dict[str, int]] = {}
        for line in bal:
            known = [v for d, v in line["points"] if d <= e]
            if known:
                box = sums.setdefault(cur_of.get(line["account"], line["currency"]), {})
                box["accounts"] = box.get("accounts", 0) + known[-1]
        for c, v in portfolio.value_on(conn, end).items():
            box = sums.setdefault(c, {})
            box["depots"] = box.get("depots", 0) + v
        for ln in loan_rows:
            if budget.add_months(dt.date.fromisoformat(ln["first_on"]), -1) <= end:
                box = sums.setdefault(ln["cur"], {})
                box["loans"] = box.get("loans", 0) - loans.remaining_on(ln, loans.extras(conn, ln["id"]), end)
        for c, box in sums.items():
            box["net"] = sum(box.values())
            for k, v in box.items():
                parts.setdefault(c, {}).setdefault(k, []).append([ym, v])
    order = ("accounts", "depots", "loans", "net")
    return [{"key": k, "currency": c, "points": parts[c][k]} for c in sorted(parts) for k in order if k in parts[c]]


def get(conn: sqlite3.Connection, name: str, frm: str | None = None, to: str | None = None,
        account: int | None = None, category: str | None = None, tag: str | None = None,
        today: dt.date | None = None, accounts: frozenset | None = None) -> dict:
    """One series: {"series", "grain", "from", "to", "lines": [{"key", "currency", "points"}]}.
    A point is [period, cents]: money in is positive, money out negative, a balance as it stands.
    `accounts`, a set of account ids, narrows the bookings and balances to them (Trends' choice)."""
    if name not in NAMES:
        raise errors.NotFound(f"no series {name}; there are {', '.join(NAMES)}")
    today = today or dt.date.today()
    if name == "upcoming":   # always from today forward: from and to do not apply
        lo, hi, lines = upcoming(conn, today, account)
        return {"series": name, "grain": "month", "from": lo, "to": hi, "lines": lines}
    lo, hi = window(frm, to, today)
    where, args = _filters(account, category, tag, accounts)
    if name != "tag":   # a tag says what a booking is for, on whichever statement it stands
        where = budget.COUNTED + where
    if name == "cashflow":
        lines = _monthly(conn, lo, hi, "CASE WHEN t.amount_cents < 0 THEN 'out' ELSE 'in' END", "", where, args)
    elif name == "category":
        lines = _monthly(conn, lo, hi, "COALESCE(t.category, 'uncategorised')", "", where, args)
    elif name == "group":
        lines = group(conn, lo, hi, where, args)
    elif name == "tag":
        lines = _monthly(conn, lo, hi, "g.slug",
                         "JOIN item_tag it ON it.item_kind = 'txn' AND it.item_id = t.id JOIN tag g ON g.id = it.tag_id",
                         where, args)
    elif name == "portfolio":
        lines = portfolio_lines(conn, lo, hi, account)
    elif name == "networth":
        lines = networth(conn, lo, hi)
    elif name == "tax":   # hmfin#1: per section, its figure per year of the window
        from . import tax
        return {"series": name, "grain": "year", "from": lo, "to": hi, "lines": tax.series_lines(conn, lo, hi)}
    elif name == "value":   # Investments' chart: the balances and, at each month's end, what each depot is worth
        chosen = accounts if accounts is not None else frozenset(
            r[0] for r in conn.execute("SELECT id FROM fin_account") if account in (None, r[0]))
        lines = balance(conn, lo, hi, None, chosen) + depot_values(conn, lo, hi, chosen)
    else:
        lines = balance(conn, lo, hi, account, accounts)
    return {"series": name, "grain": "day" if name in ("balance", "value") else "month", "from": lo, "to": hi, "lines": lines}
