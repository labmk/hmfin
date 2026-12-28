"""The investment tracker (hmfin#2): securities, trades, prices, and what they add up to.

A trade comes from a broker's document (a Wertpapierabrechnung, a Dividendengutschrift, a
Depotauszug: kind `broker_statement`) or is typed in. Amounts are positive and the kind says the
direction: a buy costs `amount + fee`, a sale brings `amount - fee - tax`, a dividend or interest
`amount - tax`, a fee costs `amount`.

- **Holdings by average cost.** A sale takes its share of the cost held; the rest is the realised
  gain. Germany taxes by FIFO (§20 Abs. 4 EStG), which belongs to the jurisdiction plugin and the
  return (hmfin#1), not here; the bank's tax certificate is the figure the return uses anyway.
- **Prices**: a depot statement's value per position, a trade's own price, or a price typed in;
  the latest on or before the day wins, typed in before statement before trade before exchange on
  one day. The `exchange` price is the last Xetra or Frankfurt trade, fetched daily by `prices`
  (docs/architecture.md, "Prices").
- **A depot statement's positions are checked** against the trades held: a quantity that differs
  means a trade is missing, and Needs attention says which.
- **A share is stored with or without an ISIN** (`security`); only a printed or confirmed one is used.
- **The cash leg is not booked.** The clearing account's own statement carries the debit of a buy
  and the credit of a dividend; booking it here as well would count it twice.

Quantities are millionths of a unit, prices ten-thousandths of the currency per unit, money cents:
integers throughout, so no float touches a figure.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import errors, i18n

KINDS = ("buy", "sell", "dividend", "interest", "fee")
SOURCES = ("manual", "statement", "trade", "exchange")   # the order a tie on one day is broken in
_ISIN = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}\d$")


def valid_isin(isin: str | None) -> bool:
    """ISO 6166: two letters, nine alphanumerics, a Luhn check digit over the letters as numbers.
    A model that misreads one character of an ISIN fails this almost always."""
    if not isin or not _ISIN.match(isin):
        return False
    digits = "".join(str(int(c, 36)) for c in isin)
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def micro(v) -> int | None:
    """A quantity as millionths: 12.345 -> 12345000."""
    try:
        d = Decimal(str(v).strip().replace(" ", ""))
    except (InvalidOperation, AttributeError):
        return None
    if not d.is_finite() or d < 0 or d >= Decimal("1e12"):
        return None
    return int((d * 1_000_000).quantize(Decimal(1), ROUND_HALF_UP))


def e4(v) -> int | None:
    """A price as ten-thousandths: 101.2345 -> 1012345."""
    q = micro(v)
    return None if q is None else (q + 50) // 100


def value_cents(quantity_micro: int, price_e4: int) -> int:
    """quantity x price in cents, half up: (q / 1e6) x (p / 1e4) x 100 = q x p / 1e8."""
    return (quantity_micro * price_e4 * 2 + 100_000_000) // 200_000_000


def per_unit(cents: int, quantity_micro: int) -> int:
    """cents / quantity as a price in ten-thousandths, half up: (c / 100) / (q / 1e6) x 1e4 = c x 1e8 / q."""
    return (cents * 200_000_000 // quantity_micro + 1) // 2


def qty_text(q: int) -> str:
    s = f"{q // 1_000_000}.{q % 1_000_000:06d}".rstrip("0").rstrip(".")
    return s


# --- storage -------------------------------------------------------------------------------------

def name_key(name: str | None) -> str:
    return " ".join((name or "").casefold().split())


def security(conn, isin: str | None, name: str | None, currency: str | None = None, guess: str | None = None) -> int:
    """The share a paper names, found or stored: by its ISIN, else by a name a paper used for it before.
    One without an ISIN is stored all the same, with a model's `guess` for a person to confirm; an
    ISIN printed later on a share known only by name fills it in. A guess a person has confirmed before,
    for another name of the share, is that share: a plan prints a new name for it every year. A printed
    ISIN that equals an open guess confirms it, whatever the name."""
    key = name_key(name)
    row = conn.execute("SELECT * FROM security WHERE isin = ?", (isin,)).fetchone() if isin else None
    if row is None and key:
        named = conn.execute("SELECT s.* FROM security_name n JOIN security s ON s.id = n.security_id WHERE n.key = ?",
                             (key,)).fetchone()
        if named and (not isin or named["isin"] is None):
            row = named
    if row is None and isin:   # a paper prints what was only guessed: that share, now confirmed
        row = conn.execute("SELECT * FROM security WHERE isin IS NULL AND guess = ? ORDER BY id", (isin,)).fetchone()
    if row is None and guess and not isin:
        row = conn.execute("SELECT * FROM security WHERE isin = ?", (guess,)).fetchone()
    if row is None:
        sid = conn.execute("INSERT INTO security (isin, guess, name, currency) VALUES (?, ?, ?, ?)",
                           (isin, None if isin else guess, (name or "").strip() or isin, currency or "EUR")).lastrowid
    else:
        sid = row["id"]
        if isin and row["isin"] is None:
            conn.execute("UPDATE security SET isin = ?, guess = NULL WHERE id = ?", (isin, sid))
        elif row["isin"] is None and guess and not row["guess"]:
            conn.execute("UPDATE security SET guess = ? WHERE id = ?", (guess, sid))
        if key and row["name"] == row["isin"]:
            conn.execute("UPDATE security SET name = ? WHERE id = ?", (name.strip(), sid))
    if key:
        conn.execute("INSERT OR IGNORE INTO security_name (key, security_id) VALUES (?, ?)", (key, sid))
    return sid


def trade_key(account_id: int, security_id: int, t: dict) -> str:
    """The duplicate rule for a trade: one depot, one security, one day, one kind, one quantity and
    amount. The trade confirmation and the yearly statement listing it name it alike."""
    return f"{account_id}|{security_id}|{t['on_date']}|{t['kind']}|{t['quantity_micro']}|{t['amount_cents']}"


def named(row: dict) -> str | None:
    """What is wrong with how a row names its share, or None: a printed ISIN keeps its check digit,
    and a share without one has a name."""
    if row.get("isin"):
        return None if valid_isin(row["isin"]) else errors.Said(
            f"{row['isin']} is not a valid ISIN", "err.isin", isin=row["isin"])
    return None if name_key(row.get("name")) else errors.Said("no name and no ISIN", "err.no_name")


def check_trade(t: dict) -> str | None:
    """What is wrong with one trade, or None."""
    if t.get("kind") not in KINDS:
        return errors.Said(f"kind is one of {', '.join(KINDS)}", "err.trade_kind", kinds=", ".join(KINDS))
    if bad := named(t):
        return bad
    try:
        dt.date.fromisoformat(t.get("on_date") or "")
    except ValueError:
        return errors.Said("the trade has no date", "err.trade_date")
    if t["kind"] in ("buy", "sell") and not t.get("quantity_micro"):
        return errors.Said("a buy or a sale has a quantity", "err.trade_qty")
    if t.get("amount_cents") is None or t["amount_cents"] < 0:
        return errors.Said("the amount is a number of cents, not negative", "err.trade_amount")
    return None


def add_trade(conn, account_id: int, t: dict, sub: str, document_id: int | None = None,
              name: str | None = None, currency: str | None = None, guess: str | None = None, sec: int | None = None) -> tuple[int, bool]:
    """Store one trade; (id, stored), stored False when the duplicate rule already holds it. A buy
    or a sale also records its own price for the day. `sec` is the share when it is known already.
    The caller holds the transaction."""
    t = {"quantity_micro": 0, "fee_cents": 0, "tax_cents": 0, "name": name, **t}
    bad = check_trade(t)
    if bad:
        raise errors.Invalid(bad)
    sec = sec or security(conn, t.get("isin"), name, currency, guess)
    key = trade_key(account_id, sec, t)
    cur = conn.execute(
        "INSERT OR IGNORE INTO trade (account_id, security_id, on_date, kind, quantity_micro, amount_cents, fee_cents, "
        "tax_cents, document_id, dedup_key, added_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (account_id, sec, t["on_date"], t["kind"], t["quantity_micro"], t["amount_cents"], t["fee_cents"],
         t["tax_cents"], document_id, key, sub, int(time.time())))
    if not cur.rowcount:
        return conn.execute("SELECT id FROM trade WHERE dedup_key = ?", (key,)).fetchone()[0], False
    if t["kind"] in ("buy", "sell") and t["quantity_micro"]:
        p = per_unit(t["amount_cents"], t["quantity_micro"])
        set_price(conn, sec, t["on_date"], p, "trade", document_id)
    return cur.lastrowid, True


def set_price(conn, security_id: int, on_date: str, price_e4: int, source: str, document_id: int | None = None) -> None:
    if source not in SOURCES:
        raise errors.Invalid(f"source is one of {', '.join(SOURCES)}")
    if price_e4 is None or price_e4 < 0:
        raise errors.Invalid("a price is a number, not negative", key="err.price_neg")
    dt.date.fromisoformat(on_date)
    conn.execute("INSERT INTO price (security_id, on_date, price_e4, source, document_id) VALUES (?, ?, ?, ?, ?) "
                 "ON CONFLICT (security_id, on_date, source) DO UPDATE SET price_e4 = excluded.price_e4, "
                 "document_id = excluded.document_id", (security_id, on_date, price_e4, source, document_id))


def add_position(conn, document_id: int, account_id: int, security_id: int, on_date: str, quantity_micro: int) -> None:
    conn.execute("INSERT OR REPLACE INTO position (document_id, account_id, security_id, on_date, quantity_micro) "
                 "VALUES (?, ?, ?, ?, ?)", (document_id, account_id, security_id, on_date, quantity_micro))


def add_lots(conn, account_id: int, lots: list[dict], sub: str, document_id: int) -> tuple[int, int]:
    """The purchases a statement lists as what is still held, each stored as a buy; (stored, already).
    The next statement lists the same lots again, a partly sold one with fewer units. So per share and
    day only what the buys already held do not cover is stored: a known lot adds nothing, a smaller
    one is a sale, which `attention` asks for when no paper told it. A buy this very document names at
    another price than the lot, or sells again in the same quantity (a sell-to-cover), covers no lot of that day."""
    days: dict[tuple[int, str], dict[int, int]] = {}
    for lot in lots:
        sec = security(conn, lot["isin"], lot["name"], lot["currency"], lot["guess"])
        box = days.setdefault((sec, lot["on_date"]), {})
        box[lot["price_e4"]] = box.get(lot["price_e4"], 0) + lot["quantity_micro"]
    stored = already = 0
    for (sec, day), box in days.items():
        buys = conn.execute("SELECT quantity_micro, amount_cents, document_id FROM trade WHERE account_id = ? "
                            "AND security_id = ? AND on_date = ? AND kind = 'buy'", (account_id, sec, day)).fetchall()
        sold = {r[0] for r in conn.execute("SELECT quantity_micro FROM trade WHERE document_id = ? AND security_id = ? AND kind = 'sell'",
                                           (document_id, sec))}
        gone = [b["quantity_micro"] for b in buys if b["document_id"] == document_id and b["quantity_micro"] not in box.values()
                and (b["quantity_micro"] in sold or not any(abs(value_cents(b["quantity_micro"], p) - b["amount_cents"]) * 50 <= b["amount_cents"] + 50 for p in box))]
        have = [b["quantity_micro"] for b in buys]
        for q in gone:
            have.remove(q)
        new = []
        for price, q in box.items():
            if q in have:
                have.remove(q)
                already += 1
            else:
                new.append((price, q))
        covered = sum(have)
        s = conn.execute("SELECT * FROM security WHERE id = ?", (sec,)).fetchone()
        for price, q in new:
            take = min(covered, q)
            covered -= take
            if q == take:
                already += 1
                continue
            _, fresh = add_trade(conn, account_id, {"isin": s["isin"], "on_date": day, "kind": "buy",
                                                    "quantity_micro": q - take, "amount_cents": value_cents(q - take, price)},
                                 sub, document_id, s["name"], s["currency"], sec=sec)
            stored += fresh
            already += not fresh
    return stored, already


def remove_trade(conn, tid: int) -> None:
    if not conn.execute("DELETE FROM trade WHERE id = ?", (tid,)).rowcount:
        raise errors.NotFound("no such trade")


# --- what it adds up to --------------------------------------------------------------------------

def price_on(conn, security_id: int, day: str) -> dict | None:
    """The latest price on or before `day`: {price_e4, on_date, source}."""
    order = " ".join(f"WHEN '{s}' THEN {i}" for i, s in enumerate(SOURCES))
    r = conn.execute(f"SELECT price_e4, on_date, source FROM price WHERE security_id = ? AND on_date <= ? "
                     f"ORDER BY on_date DESC, CASE source {order} END LIMIT 1", (security_id, day)).fetchone()
    return dict(r) if r else None


def _walk(trades) -> dict:
    """Run the trades of one depot and security in order: quantity, cost held, realised gains,
    income, fees and tax, each realised figure kept per year."""
    q = cost = 0
    years: dict[str, dict] = {}
    short = False
    for t in trades:
        y = years.setdefault(t["on_date"][:4], {"realised": 0, "dividends": 0, "interest": 0, "fees": 0, "tax": 0})
        y["tax"] += t["tax_cents"]
        y["fees"] += t["fee_cents"]
        if t["kind"] == "buy":
            q += t["quantity_micro"]
            cost += t["amount_cents"] + t["fee_cents"]
        elif t["kind"] == "sell":
            take = t["quantity_micro"]
            if take > q:
                short, take = True, q
            out = (cost * take * 2 + q) // (2 * q) if q else 0
            y["realised"] += t["amount_cents"] - t["fee_cents"] - out
            cost -= out
            q -= take
        elif t["kind"] == "dividend":
            y["dividends"] += t["amount_cents"]
        elif t["kind"] == "interest":
            y["interest"] += t["amount_cents"]
        else:
            y["fees"] += t["amount_cents"]
    return {"quantity_micro": q, "cost_cents": cost, "years": years, "short": short}


def _trades(conn, day: str | None = None, account: int | None = None, accounts: frozenset | None = None):
    sql, args = "SELECT * FROM trade WHERE 1", []
    if accounts is not None:   # the depots a person chose to see
        sql += f" AND account_id IN ({','.join('?' * len(accounts)) or 'NULL'})"
        args.extend(sorted(accounts))
    if day:
        sql += " AND on_date <= ?"
        args.append(day)
    if account is not None:
        sql += " AND account_id = ?"
        args.append(account)
    groups: dict[tuple[int, int], list] = {}
    for t in conn.execute(sql + " ORDER BY on_date, CASE kind WHEN 'buy' THEN 0 ELSE 1 END, id", args):
        groups.setdefault((t["account_id"], t["security_id"]), []).append(t)
    return groups


def holdings(conn, day: dt.date | None = None, account: int | None = None,
             accounts: frozenset | None = None) -> list[dict]:
    """Every depot and security with trades up to `day`: quantity, cost, the price and its day and
    source, value and unrealised gain (None without a price), and the realised figures in all."""
    d = (day or dt.date.today()).isoformat()
    names = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM security")}
    accts = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM fin_account")}
    out = []
    for (acc, sec), ts in sorted(_trades(conn, d, account, accounts).items()):
        w = _walk(ts)
        p = price_on(conn, sec, d)
        value = value_cents(w["quantity_micro"], p["price_e4"]) if p else None
        tot = {k: sum(y[k] for y in w["years"].values()) for k in ("realised", "dividends", "interest", "fees", "tax")}
        out.append({"account_id": acc, "account": accts.get(acc), "security": sec, "isin": names[sec]["isin"],
                    "name": names[sec]["name"], "currency": names[sec]["currency"], "quantity_micro": w["quantity_micro"],
                    "quantity": qty_text(w["quantity_micro"]), "cost_cents": w["cost_cents"],
                    "price_e4": p["price_e4"] if p else None, "price_on": p["on_date"] if p else None,
                    "price_source": p["source"] if p else None, "value_cents": value,
                    "unrealised_cents": None if value is None else value - w["cost_cents"],
                    "short": w["short"], **{f"{k}_cents": v for k, v in tot.items()}})
    return out


def years(conn, account: int | None = None, accounts: frozenset | None = None) -> list[dict]:
    """Per calendar year over every depot: realised gains, dividends, interest, fees and tax
    withheld, per currency. What Anlage KAP asks for (hmfin#1), before the bank's certificate."""
    cur = {r["id"]: r["currency"] for r in conn.execute("SELECT id, currency FROM security")}
    out: dict[tuple[str, str], dict] = {}
    for (_, sec), ts in _trades(conn, None, account, accounts).items():
        for y, v in _walk(ts)["years"].items():
            box = out.setdefault((y, cur[sec]), {"year": y, "currency": cur[sec], "realised": 0, "dividends": 0,
                                                  "interest": 0, "fees": 0, "tax": 0})
            for k in ("realised", "dividends", "interest", "fees", "tax"):
                box[k] += v[k]
    return [out[k] for k in sorted(out)]


def value_on(conn, day: dt.date, account: int | None = None) -> dict[str, int]:
    """The depot value on `day` per currency, holdings without a price left out."""
    out: dict[str, int] = {}
    for h in holdings(conn, day, account):
        if h["value_cents"] is not None:
            out[h["currency"]] = out.get(h["currency"], 0) + h["value_cents"]
    return out


def summary(conn, today: dt.date | None = None, accounts: frozenset | None = None) -> dict:
    hs = holdings(conn, today, None, accounts)
    held = [h for h in hs if h["quantity_micro"]]
    priced = [h for h in held if h["value_cents"] is not None]
    return {"holdings": hs, "years": years(conn, None, accounts),
            "value_cents": sum(h["value_cents"] for h in priced),
            "cost_cents": sum(h["cost_cents"] for h in priced),
            "unpriced": [h["isin"] or h["name"] for h in held if h["value_cents"] is None]}


def attention(conn, today: dt.date, t=None) -> list[dict]:
    """A depot statement whose position differs from the trades held up to its day, and a
    security sold beyond what was bought: a trade is missing either way."""
    t = t or i18n.translator("en")   # the words come from the string table; the API asks without a reader
    out = []
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM security")}
    latest = conn.execute(
        "SELECT p.* FROM position p WHERE p.on_date = (SELECT MAX(on_date) FROM position x "
        "WHERE x.account_id = p.account_id) ORDER BY p.account_id, p.security_id").fetchall()
    seen_acc = {r["account_id"]: r["on_date"] for r in latest}
    stated = {(r["account_id"], r["security_id"]): r["quantity_micro"] for r in latest}
    for acc, on in seen_acc.items():
        held = {sec: _walk(ts)["quantity_micro"] for (a, sec), ts in _trades(conn, on, acc).items()}
        for sec in sorted(set(held) | {i for a, i in stated if a == acc}):
            want, got = stated.get((acc, sec), 0), held.get(sec, 0)
            if want != got:
                out.append({"id": f"position:{acc}:{sec}",
                            "text": t("attn.position", name=names[sec], on=on,
                                      stated=qty_text(want), trades=qty_text(got))})
    for h in holdings(conn, today):
        if h["short"]:
            out.append({"id": f"short:{h['account_id']}:{h['security']}",
                        "text": t("attn.short", name=h["name"])})
    out += [{"id": f"security:{s['id']}",
             "text": t("attn.isin_confirm", name=s["name"], isin=s["guess"]) if s["guess"]
             else t("attn.isin_enter", name=s["name"])} for s in securities(conn) if s["used"] and not s["isin"]]
    return out


def awards(conn, accounts: frozenset | None = None) -> list[dict]:
    """Units a plan has promised and not handed over, by each depot's latest statement that states anything:
    per depot, share and day they vest. They are no holding and in no value; `value_cents` is what they
    would be worth at the share's latest price."""
    out = []
    for r in conn.execute(
            "SELECT w.account_id, w.security_id, w.on_date, w.vests_on, SUM(w.quantity_micro) AS quantity_micro, s.name, "
            "a.name AS account FROM award w JOIN security s ON s.id = w.security_id JOIN fin_account a ON a.id = w.account_id "
            "WHERE w.on_date = (SELECT MAX(x.on_date) FROM position x WHERE x.account_id = w.account_id) "
            "GROUP BY w.account_id, w.security_id, w.vests_on ORDER BY w.vests_on IS NULL, w.vests_on, a.name"):
        if accounts is None or r["account_id"] in accounts:
            p = price_on(conn, r["security_id"], dt.date.today().isoformat())
            out.append({**dict(r), "value_cents": value_cents(r["quantity_micro"], p["price_e4"]) if p else None})
    return out


def statements(conn, accounts: frozenset | None = None) -> list[dict]:
    """Each depot statement as an account of units, newest first: what was held before its first day,
    what came in and went out by the trades known, and what it states at its end. `ok` when the two
    agree; the next statement then opens where this one closed. One without a period starts the day
    after the depot's statement before it, and has no opening when there is none."""
    out, last = [], {}
    names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM security")}
    groups = _trades(conn)
    for p in conn.execute("SELECT p.*, d.period_from, a.name AS account FROM position p JOIN document d ON d.id = p.document_id "
                          "JOIN fin_account a ON a.id = p.account_id ORDER BY p.on_date, p.document_id, p.security_id"):
        if accounts is not None and p["account_id"] not in accounts:
            continue
        key = (p["account_id"], p["security_id"])
        since = p["period_from"] or ((dt.date.fromisoformat(last[key]) + dt.timedelta(days=1)).isoformat() if key in last else None)
        last[key] = p["on_date"]
        q = {"open": 0, "buy": 0, "sell": 0}
        for t in groups.get(key, []):
            if t["on_date"] > p["on_date"] or t["kind"] not in ("buy", "sell"):
                continue
            if since and t["on_date"] < since:
                q["open"] += t["quantity_micro"] * (1 if t["kind"] == "buy" else -1)
            else:
                q[t["kind"]] += t["quantity_micro"]
        out.append({"document_id": p["document_id"], "account_id": p["account_id"], "account": p["account"], "security": p["security_id"],
                    "name": names[p["security_id"]], "from": since, "to": p["on_date"], "opening_micro": q["open"],
                    "in_micro": q["buy"], "out_micro": q["sell"], "closing_micro": p["quantity_micro"],
                    "ok": q["open"] + q["buy"] - q["sell"] == p["quantity_micro"]})
    return out[::-1]


# --- Shares and ISINs, the settings page HMC draws -----------------------------------------------

def securities(conn) -> list[dict]:
    """Every share known, those that wait for an ISIN first; `used` when a trade or a statement names it."""
    return [dict(r) for r in conn.execute(
        "SELECT s.*, (EXISTS (SELECT 1 FROM trade t WHERE t.security_id = s.id) "
        "OR EXISTS (SELECT 1 FROM position p WHERE p.security_id = s.id) "
        "OR EXISTS (SELECT 1 FROM award w WHERE w.security_id = s.id)) AS used "
        "FROM security s ORDER BY s.isin IS NOT NULL, s.name, s.id")]


def _held_security(conn, sid: int):
    s = conn.execute("SELECT * FROM security WHERE id = ?", (sid,)).fetchone()
    if not s:
        raise errors.NotFound("no such share")
    return s


def set_isin(conn, sid: int, isin: str) -> int:
    """A person's ISIN for a share; the share's id. Another share that already has it is the same
    one under another name: this one's trades, prices and names move there."""
    from .db import tx
    isin = "".join((isin or "").split()).upper()
    if not valid_isin(isin):
        raise errors.Invalid(f"{isin or 'no ISIN'} is not a valid ISIN", key="err.isin", isin=isin or "no ISIN")
    with tx(conn):
        _held_security(conn, sid)
        other = conn.execute("SELECT id FROM security WHERE isin = ? AND id != ?", (isin, sid)).fetchone()
        if other:
            _merge(conn, sid, other[0])
            return other[0]
        conn.execute("UPDATE security SET isin = ?, guess = NULL WHERE id = ?", (isin, sid))
    return sid


def _merge(conn, gone: int, keep: int) -> None:
    for t in conn.execute("SELECT * FROM trade WHERE security_id = ?", (gone,)).fetchall():
        conn.execute("UPDATE OR IGNORE trade SET security_id = ?, dedup_key = ? WHERE id = ?",
                     (keep, trade_key(t["account_id"], keep, dict(t)), t["id"]))
    conn.execute("UPDATE award SET security_id = ? WHERE security_id = ?", (keep, gone))
    for table in ("price", "position", "security_name"):
        conn.execute(f"UPDATE OR IGNORE {table} SET security_id = ? WHERE security_id = ?", (keep, gone))
    for table in ("trade", "price", "position", "security_name"):   # what the kept share already had
        conn.execute(f"DELETE FROM {table} WHERE security_id = ?", (gone,))
    conn.execute("DELETE FROM security WHERE id = ?", (gone,))


def rename(conn, sid: int, name: str) -> None:
    """The name a person gives a share. The names its papers print still find it."""
    from .db import tx
    name = " ".join((name or "").split())[:200]
    if not name:
        raise errors.Invalid("a share has a name", key="err.no_name")
    with tx(conn):
        _held_security(conn, sid)
        conn.execute("UPDATE security SET name = ? WHERE id = ?", (name, sid))
        conn.execute("INSERT OR IGNORE INTO security_name (key, security_id) VALUES (?, ?)", (name_key(name), sid))


def remove_security(conn, sid: int) -> None:
    from .db import tx
    with tx(conn):
        _held_security(conn, sid)
        if next(s for s in securities(conn) if s["id"] == sid)["used"]:
            raise errors.Conflict("a trade or a statement names this share")
        conn.execute("DELETE FROM price WHERE security_id = ?", (sid,))
        conn.execute("DELETE FROM security WHERE id = ?", (sid,))


# --- typed in ------------------------------------------------------------------------------------

def depot(conn, body: dict) -> int:
    """The depot a typed-in trade is for: `account_id` of a depot, or a `depot` name (with an
    optional `institution`) found or created."""
    if body.get("account_id"):
        r = conn.execute("SELECT id FROM fin_account WHERE id = ? AND kind = 'depot'", (body["account_id"],)).fetchone()
        if not r:
            raise errors.Invalid("account_id is not a depot")
        return r[0]
    name, inst = (body.get("depot") or "").strip(), (body.get("institution") or "").strip()
    if not name:
        raise errors.Invalid("a trade names its depot: account_id or depot", key="err.trade_depot")
    r = conn.execute("SELECT id FROM fin_account WHERE kind = 'depot' AND name = ? AND institution = ?",
                     (name, inst)).fetchone()
    if r:
        return r[0]
    return conn.execute("INSERT INTO fin_account (name, kind, institution, currency, created_at) "
                        "VALUES (?, 'depot', ?, ?, ?)", (name, inst, body.get("currency") or "EUR",
                                                         int(time.time()))).lastrowid


def _int(v, what: str, default: int | None = None) -> int:
    if v in (None, "") and default is not None:
        return default
    try:
        return int(v)
    except (TypeError, ValueError):
        raise errors.Invalid(f"{what} is a whole number of cents") from None


def typed_trade(conn, body: dict, sub: str) -> dict:
    from .db import tx
    isin = (body.get("isin") or "").replace(" ", "").upper()
    q = micro(body.get("quantity")) if body.get("quantity") not in (None, "") else 0
    if q is None:
        raise errors.Invalid("quantity is a number of units", key="err.quantity")
    t = {"isin": isin, "on_date": body.get("on_date") or "", "kind": body.get("kind"), "quantity_micro": q,
         "amount_cents": _int(body.get("amount_cents"), "amount_cents"),
         "fee_cents": _int(body.get("fee_cents"), "fee_cents", 0), "tax_cents": _int(body.get("tax_cents"), "tax_cents", 0)}
    if not valid_isin(isin):   # a person types the ISIN; only a paper may name a share without one
        raise errors.Invalid(f"{isin or 'no ISIN'} is not a valid ISIN", key="err.isin", isin=isin or "no ISIN")
    bad = check_trade(t)
    if bad:
        raise errors.Invalid(bad)
    with tx(conn):
        acc = depot(conn, body)
        tid, new = add_trade(conn, acc, t, sub, None, body.get("name"), body.get("currency"))
    if not new:
        raise errors.Conflict("this trade is already held", key="err.trade_held")
    return {"id": tid, "account_id": acc, **t}


def typed_price(conn, body: dict) -> dict:
    """A price for a share held, named by its `isin` or by `security`, its id (one without an ISIN)."""
    isin = (body.get("isin") or "").replace(" ", "").upper()
    p = e4(body.get("price")) if body.get("price") not in (None, "") else None
    if p is None:
        raise errors.Invalid("price is a number per unit", key="err.price")
    sid = str(body.get("security") or "")
    s = conn.execute("SELECT id, isin FROM security WHERE id = ? OR isin = ?",
                     (int(sid) if sid.isascii() and sid.isdigit() else None, isin)).fetchone()
    if not s:
        raise errors.Invalid("no trade holds this ISIN yet", key="err.isin_unknown")
    try:
        on = dt.date.fromisoformat(body.get("on_date") or "").isoformat()
    except ValueError:
        raise errors.Invalid("on_date is YYYY-MM-DD") from None
    set_price(conn, s["id"], on, p, "manual")
    return {"security": s["id"], "isin": s["isin"], "on_date": on, "price_e4": p, "source": "manual"}


def trades(conn, isin: str | None = None, accounts: frozenset | None = None) -> list[dict]:
    sql, args = "SELECT t.*, s.name, s.isin FROM trade t JOIN security s ON s.id = t.security_id WHERE 1", []
    if isin:
        sql += " AND s.isin = ?"
        args.append(isin)
    if accounts is not None:
        sql += f" AND t.account_id IN ({','.join('?' * len(accounts)) or 'NULL'})"
        args.extend(sorted(accounts))
    return [dict(r) for r in conn.execute(sql + " ORDER BY t.on_date DESC, t.id DESC", args)]
