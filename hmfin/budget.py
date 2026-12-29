"""The plan that builds itself (docs/architecture.md, "Reading and acceptance"): recurring payments detected from the
booked history, projected forward, and the month laid against them.

Nobody types a plan. A payment is recurring when one counterparty, one account and one direction
(money in or out) booked at least three times with gaps that are a month, a quarter or a year and
amounts that stay within 10% of their median: rent, salary, childcare, insurance. A person edits
the plan, not the transactions (`edited` rows survive recomputation), and a month is read as
what was booked against what the plan says is due.

Amounts are integer cents, signed: money in positive, out negative.
"""
from __future__ import annotations

import calendar
import datetime as dt
import statistics
import time
from collections import Counter

from .db import tx
from .jurisdictions import get as plugin_of

# Gap in days between two bookings, per cadence. Wide enough for a rent that moves over a weekend
# or a salary paid on the last working day, narrow enough that two different habits never merge.
GAPS = {"monthly": (25, 35), "quarterly": (85, 95), "yearly": (350, 380)}
STEP = {"monthly": 1, "quarterly": 3, "yearly": 12}   # months between two occurrences
MIN_BOOKINGS = 3
TOLERANCE = 0.10          # amounts within 10% of the median
DEVIATION_PCT = 0.15      # a group's spending this far over its plan is a deviation ...
DEVIATION_MIN = 5000      # ... when it is also this many cents over (50 EUR): a small group never nags
PLAN_COVERS = 0.5         # a plan that covers less of a group's usual month than this cannot be exceeded
DUE_DAYS = 14
CATCH_ALL = "other"       # the group of what has no other: nothing in it belongs together, so it has no plan to exceed
LATE_DAYS = 45            # a payment this long overdue, while its account went on booking, has ended
SILENT_DAYS = 365         # ... or this long overdue in an account that books nothing any more


def today() -> dt.date:
    return dt.date.today()


def add_months(d: dt.date, n: int) -> dt.date:
    """`n` months on, the day clamped to the month's end (31 Jan + 1 month = 28 Feb). Always counted
    from the same anchor, never from a clamped result, so the day does not drift."""
    m = d.year * 12 + d.month - 1 + n
    y, mo = divmod(m, 12)
    return dt.date(y, mo + 1, min(d.day, calendar.monthrange(y, mo + 1)[1]))


def _cadence(days: int) -> str | None:
    for name, (lo, hi) in GAPS.items():
        if lo <= days <= hi:
            return name
    return None


def _runs(rows: list) -> list[tuple[str, list]]:
    """The stretches of one counterparty's bookings (oldest first) whose gaps all fall in the same
    cadence, as (cadence, bookings), at least MIN_BOOKINGS long. A missed month ends a stretch, so a
    payment that stopped keeps the stretch before it."""
    out: list[tuple[str, list]] = []
    cur, cad = [rows[0]], None
    for prev, row in zip(rows, rows[1:]):
        c = _cadence((dt.date.fromisoformat(row["booking_date"]) - dt.date.fromisoformat(prev["booking_date"])).days)
        if c and (cad is None or c == cad):
            cur.append(row)
            cad = c
            continue
        if cad:
            out.append((cad, cur))
        cur, cad = ([prev, row], c) if c else ([row], None)
    if cad:
        out.append((cad, cur))
    return [(c, r) for c, r in out if len(r) >= MIN_BOOKINGS]


def _steady(rows: list) -> int | None:
    """The median amount when every booking is within the tolerance of it, else None."""
    med = statistics.median(r["amount_cents"] for r in rows)
    if med == 0 or any(abs(r["amount_cents"] - med) > abs(med) * TOLERANCE for r in rows):
        return None
    return int(round(med))


def next_after(last: dt.date, cadence: str) -> dt.date:
    return add_months(last, STEP[cadence])


# In and out are what the household's own money did. A loan's account is the bank's money: what it pays a
# developer is repaid by the instalments, which count where they leave the giro account, interest included.
# Counting the loan's bookings too would count the house twice, so none of them does. `t` is the booking.
COUNTED = " AND t.account_id NOT IN (SELECT id FROM fin_account WHERE kind IN ('loan', 'mortgage'))"


def detect(conn) -> dict:
    """{(account, key, sign): found} for every payment that recurs now. Booked rows only."""
    from .proposal import counterparty_key
    groups: dict = {}
    newest: dict = {}   # the last booking of each account
    for r in conn.execute("SELECT t.*, c.grp FROM txn t LEFT JOIN category c ON c.slug = t.category "
                          "WHERE t.status = 'booked'" + COUNTED + " ORDER BY t.booking_date, t.id"):
        newest[r["account_id"]] = r["booking_date"]
        key = counterparty_key(r["counterparty"])
        if key and r["amount_cents"]:
            groups.setdefault((r["account_id"], key, 1 if r["amount_cents"] > 0 else -1), []).append(r)
    found = {}
    for k, rows in groups.items():
        if len(rows) < MIN_BOOKINGS:
            continue
        best = None
        for cadence, run in _runs(rows):
            amount = _steady(run)
            if amount is not None:
                best = (cadence, run, amount)   # the latest steady stretch wins
        if best:
            cadence, run, amount = best
            grp = Counter(r["grp"] for r in run if r["grp"]).most_common(1)
            found[k] = {"cadence": cadence, "amount_cents": amount, "counterparty": run[-1]["counterparty"],
                        "grp": grp[0][0] if grp else "other", "first_on": run[0]["booking_date"],
                        "last_on": run[-1]["booking_date"], "ended_on": _ended(rows, amount, cadence, newest[k[0]], max(newest.values())),
                        "next_on": next_after(dt.date.fromisoformat(run[-1]["booking_date"]), cadence).isoformat()}
    return found


def _ended(rows: list, amount: int, cadence: str, account_newest: str, newest: str) -> str | None:
    """The due date a payment first stayed away on for good, or None while it goes on. Judged by the booked
    history and never by the clock: an account whose statements are simply not here yet ends nothing. The last
    booking of about this amount counts, even outside the stretch, so a missing statement ends nothing either."""
    last = [r["booking_date"] for r in rows if abs(r["amount_cents"] - amount) <= abs(amount) * TOLERANCE][-1]
    due = next_after(dt.date.fromisoformat(last), cadence)
    late = lambda upto, days: dt.date.fromisoformat(upto) > due + dt.timedelta(days=days)  # noqa: E731
    return due.isoformat() if late(account_newest, LATE_DAYS) or late(newest, SILENT_DAYS) else None


def recompute(conn) -> None:
    """Re-detect after every accept. A detected payment is inserted or refreshed; one no longer
    detected goes, unless a person edited it. An edited row keeps its amount, cadence and flag and
    only follows the history in `last_on` and `next_on`."""
    found = detect(conn)
    now = int(time.time())
    with tx(conn):
        have = {(r["account_id"], r["key"], r["sign"]): r for r in conn.execute("SELECT * FROM recurring")}
        for k, f in found.items():
            old = have.get(k)
            if old is None:
                conn.execute(
                    "INSERT INTO recurring (account_id, key, sign, counterparty, grp, cadence, amount_cents, "
                    "first_on, last_on, next_on, ended_on, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*k, f["counterparty"], f["grp"], f["cadence"], f["amount_cents"], f["first_on"],
                     f["last_on"], f["next_on"], f["ended_on"], now))
            elif old["edited"]:
                nxt = next_after(dt.date.fromisoformat(f["last_on"]), old["cadence"]).isoformat()
                conn.execute("UPDATE recurring SET counterparty = ?, grp = ?, first_on = ?, last_on = ?, "
                             "next_on = ? WHERE id = ?",
                             (f["counterparty"], f["grp"], f["first_on"], f["last_on"], nxt, old["id"]))
            else:
                conn.execute("UPDATE recurring SET counterparty = ?, grp = ?, cadence = ?, amount_cents = ?, "
                             "first_on = ?, last_on = ?, next_on = ?, ended_on = ? WHERE id = ?",
                             (f["counterparty"], f["grp"], f["cadence"], f["amount_cents"], f["first_on"],
                              f["last_on"], f["next_on"], f["ended_on"], old["id"]))
        for k, old in have.items():
            if k not in found and not old["edited"]:
                conn.execute("DELETE FROM recurring WHERE id = ?", (old["id"],))


def plan_json(r, on: dt.date | None = None) -> dict:
    next_on = None
    if not r["ended_on"]:
        on = on or today()
        anchor = dt.date.fromisoformat(r["last_on"])
        step = STEP[r["cadence"]]
        # A manually scheduled first payment can still be due. A detected payment has already booked.
        first_step = 0 if r["first_on"] == r["last_on"] else 1
        months = (on.year - anchor.year) * 12 + on.month - anchor.month
        offset = max(first_step, months // step) * step
        due_on = add_months(anchor, offset)
        if due_on < on:
            due_on = add_months(anchor, offset + step)
        next_on = due_on.isoformat()
    return {"id": r["id"], "account": r["account_id"], "counterparty": r["counterparty"], "key": r["key"],
            "group": r["grp"], "cadence": r["cadence"], "amount": r["amount_cents"], "first_on": r["first_on"],
            "last_on": r["last_on"], "next_on": next_on, "ended_on": r["ended_on"], "active": bool(r["active"]),
            "edited": bool(r["edited"])}


def plan(conn) -> list[dict]:
    on = today()
    return [plan_json(r, on) for r in conn.execute("SELECT * FROM recurring ORDER BY grp, counterparty, id")]


def occurrences(r, start: dt.date, end: dt.date) -> list[dt.date]:
    """The dates in [start, end] this payment is due: the last booking stepped by its cadence,
    both ways, never before the month it first booked in and not once it has ended."""
    if r["ended_on"]:
        end = min(end, dt.date.fromisoformat(r["ended_on"]) - dt.timedelta(days=1))
    step, anchor = STEP[r["cadence"]], dt.date.fromisoformat(r["last_on"])
    first = dt.date.fromisoformat(r["first_on"]).replace(day=1)
    out = []
    k = ((start.year * 12 + start.month) - (anchor.year * 12 + anchor.month)) // step - 1
    while True:
        d = add_months(anchor, k * step)
        if d > end:
            return out
        if d >= start and d >= first:
            out.append(d)
        k += 1


def _bounds(d: dt.date) -> tuple[dt.date, dt.date]:
    return d.replace(day=1), d.replace(day=calendar.monthrange(d.year, d.month)[1])


def _booked(conn, r, start: dt.date, end: dt.date) -> bool:
    """Did this payment book in [start, end]: the same counterparty, in the same direction."""
    from .proposal import counterparty_key
    for t in conn.execute("SELECT counterparty, amount_cents FROM txn WHERE account_id = ? AND booking_date >= ? "
                          "AND booking_date <= ?", (r["account_id"], start.isoformat(), end.isoformat())):
        if t["amount_cents"] and (t["amount_cents"] > 0) == (r["sign"] > 0) \
                and counterparty_key(t["counterparty"]) == r["key"]:
            return True
    return False


def _zero() -> dict:
    return {"in": 0, "out": 0, "left": 0}


def _add(box: dict, cents: int) -> None:
    box["in" if cents > 0 else "out"] += abs(cents)
    box["left"] = box["in"] - box["out"]


def _usual_out(conn, group: str, start: dt.date) -> float:
    """What a group cost in an average month of the year before `start`, over the months that have bookings."""
    span_ = (add_months(start, -12).isoformat(), start.isoformat())
    months = conn.execute("SELECT COUNT(DISTINCT substr(booking_date, 1, 7)) FROM txn WHERE booking_date >= ? AND booking_date < ?",
                          span_).fetchone()[0]
    out = conn.execute("SELECT -COALESCE(SUM(t.amount_cents), 0) FROM txn t JOIN category c ON c.slug = t.category "
                       "WHERE c.grp = ? AND t.amount_cents < 0 AND t.booking_date >= ? AND t.booking_date < ?" + COUNTED, (group, *span_)).fetchone()[0]
    return out / months if months else 0


def month(conn, ym: str, jurisdiction: str, now: dt.date | None = None) -> dict:
    """One calendar month: what was booked, what the plan says is due, and where the month ends if
    what is due and not booked yet is paid as planned. Money out is a positive number under `out`;
    `left` is in minus out. A deviation is only judged for the month `now` is in."""
    now = now or today()
    start, end = _bounds(dt.date.fromisoformat(ym + "-01"))
    plug = plugin_of(jurisdiction)
    names = dict(plug.GROUPS)
    rows = {g: {"group": g, "name": n, "actual": _zero(), "planned": _zero(), "projected": _zero()}
            for g, n in plug.GROUPS}
    totals = {"actual": _zero(), "planned": _zero(), "projected": _zero()}

    def put(g: str, which: str, cents: int) -> None:
        g = g if g in rows else "other"
        _add(rows[g][which], cents)
        _add(totals[which], cents)

    for t in conn.execute("SELECT t.amount_cents, c.grp FROM txn t LEFT JOIN category c ON c.slug = t.category "
                          "WHERE t.booking_date >= ? AND t.booking_date <= ?" + COUNTED, (start.isoformat(), end.isoformat())):
        put(t["grp"] or "other", "actual", t["amount_cents"])
        put(t["grp"] or "other", "projected", t["amount_cents"])
    unbooked = []
    for r in conn.execute("SELECT * FROM recurring WHERE active = 1 ORDER BY next_on, id").fetchall():
        for d in occurrences(r, start, end):
            put(r["grp"], "planned", r["amount_cents"])
            if not _booked(conn, r, start, end):
                put(r["grp"], "projected", r["amount_cents"])
                unbooked.append({"plan": r["id"], "counterparty": r["counterparty"], "group": r["grp"],
                                 "amount": r["amount_cents"], "on": d.isoformat()})
    deviations = []
    if now.year == start.year and now.month == start.month:
        for g in rows.values():
            plan_out, act_out = g["planned"]["out"], g["actual"]["out"]
            if g["group"] != CATCH_ALL and plan_out and act_out > plan_out * (1 + DEVIATION_PCT) and act_out - plan_out > DEVIATION_MIN \
                    and plan_out >= PLAN_COVERS * _usual_out(conn, g["group"], start):
                deviations.append({"group": g["group"], "name": names[g["group"]], "planned": plan_out,
                                   "actual": act_out})
    return {"month": ym, "groups": list(rows.values()), **totals, "unbooked": unbooked,
            "deviations": deviations}


def span(conn, lo: str, hi: str, jurisdiction: str, now: dt.date | None = None) -> dict:
    """Several calendar months as one (the time range picker): each month as `month` reckons it,
    added up. A deviation is judged only for a range that is the current month alone."""
    months = []
    y, m = int(lo[:4]), int(lo[5:7])
    while f"{y:04d}-{m:02d}" <= hi:
        months.append(month(conn, f"{y:04d}-{m:02d}", jurisdiction, now))
        y, m = y + (m == 12), m % 12 + 1
    if len(months) == 1:
        return {**months[0], "from": lo, "to": hi}
    out = {**months[0], "from": lo, "to": hi, "unbooked": [], "deviations": []}
    out["groups"] = [{**g, **{w: _zero() for w in ("actual", "planned", "projected")}} for g in months[0]["groups"]]
    for w in ("actual", "planned", "projected"):
        out[w] = _zero()
    for one in months:
        for g, add in zip(out["groups"], one["groups"]):
            for w in ("actual", "planned", "projected"):
                for side in add[w]:
                    g[w][side] += add[w][side]
        for w in ("actual", "planned", "projected"):
            for side in one[w]:
                out[w][side] += one[w][side]
        out["unbooked"] += one["unbooked"]
    return out


def due(conn, now: dt.date | None = None, days: int = DUE_DAYS) -> list[dict]:
    """Recurring payments falling due in the next `days` days whose month has not booked them yet."""
    now = now or today()
    out = []
    for r in conn.execute("SELECT * FROM recurring WHERE active = 1").fetchall():
        for d in occurrences(r, now, now + dt.timedelta(days=days)):
            if not _booked(conn, r, *_bounds(d)):
                out.append({"kind": "recurring", "id": r["id"], "on": d.isoformat(),
                            "text": r["counterparty"], "amount": r["amount_cents"], "group": r["grp"]})
    return sorted(out, key=lambda x: x["on"])
