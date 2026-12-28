"""Loans and mortgages (hmfin#3): the contract's terms, the amortisation schedule it implies, the
balance left on any day, and the reminder before the fixed rate ends.

A German Annuitätendarlehen: a fixed monthly instalment pays the month's interest on what is left
and the rest repays principal; a special repayment (Sondertilgung) lowers what is left at once.
Interest is the remaining balance times the nominal yearly rate over twelve, rounded half up to the
cent each month, which is how a bank's own Tilgungsplan rounds. The instalment of the last month
is only what is left plus its interest.

The rate is kept in thousandths of a percent (3.45 % is 3450): an integer, so no float ever
touches a cent.
"""
from __future__ import annotations

import datetime as dt
import time

from . import budget, errors, i18n
from .db import tx
from .proposal import counterparty_key

KINDS = ("mortgage", "loan")
WARN_MONTHS = 6     # hmfin#3: Needs attention from six months before the fixed rate ends
MAX_MONTHS = 1200   # a hundred years: a schedule that runs longer never pays off


def _interest(remaining: int, rate_milli: int) -> int:
    """remaining x rate / 12, rate = rate_milli / 100000, half up to the cent."""
    return (remaining * rate_milli * 2 + 1_200_000) // 2_400_000


def schedule(loan: dict, extras: list[dict] | None = None, until: dt.date | None = None) -> list[dict]:
    """Every instalment from the first to the last (or to `until`): on, interest, principal, extra
    (special repayments booked since the previous instalment, up to and including this one's day)
    and the remaining balance after it."""
    remaining = loan["principal_cents"]
    rate, pay = loan["rate_milli"], loan["instalment_cents"]
    first = dt.date.fromisoformat(loan["first_on"])
    if pay <= _interest(remaining, rate):
        raise errors.Invalid("the instalment does not cover the first month's interest: it never pays off",
                             key="err.loan_cover")
    extra = sorted(extras or [], key=lambda x: x["on_date"])
    rows, prev = [], dt.date.min
    for k in range(MAX_MONTHS):
        on = budget.add_months(first, k)
        if until and on > until or remaining <= 0:
            break
        interest = _interest(remaining, rate)
        principal = min(pay - interest, remaining)
        remaining -= principal
        x = sum(e["amount_cents"] for e in extra if prev < dt.date.fromisoformat(e["on_date"]) <= on)
        x = min(x, remaining)
        remaining -= x
        rows.append({"on": on.isoformat(), "interest": interest, "principal": principal, "extra": x,
                     "remaining": remaining})
        prev = on
    else:
        raise errors.Invalid("the schedule runs past a hundred years", key="err.loan_century")
    return rows


def remaining_on(loan: dict, extras: list[dict], day: dt.date) -> int:
    """The balance after every instalment due on or before `day` (the principal before the first)."""
    rows = schedule(loan, extras, until=day)
    return rows[-1]["remaining"] if rows else loan["principal_cents"]


def years(rows: list[dict]) -> list[dict]:
    """The schedule summed per calendar year, with the balance at the year's end."""
    out: dict[str, dict] = {}
    for r in rows:
        y = out.setdefault(r["on"][:4], {"year": r["on"][:4], "interest": 0, "principal": 0, "extra": 0})
        y["interest"] += r["interest"]
        y["principal"] += r["principal"]
        y["extra"] += r["extra"]
        y["remaining"] = r["remaining"]
    return list(out.values())


# --- storage -------------------------------------------------------------------------------------

def _row(conn, lid: int) -> dict:
    r = conn.execute("SELECT * FROM loan WHERE id = ?", (lid,)).fetchone()
    if not r:
        raise errors.NotFound("no such loan")
    return dict(r)


def extras(conn, lid: int) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM loan_extra WHERE loan_id = ? ORDER BY on_date, id", (lid,))]


def _cents(v, what: str, positive: bool = True) -> int:
    try:
        c = int(v)
    except (TypeError, ValueError):
        raise errors.Invalid(f"{what} is a whole number of cents") from None
    if positive and c <= 0:
        raise errors.Invalid(f"{what} is more than zero")
    return c


def _day(v, what: str, required: bool = True) -> str | None:
    if not v:
        if required:
            raise errors.Invalid(f"{what} is YYYY-MM-DD")
        return None
    try:
        return dt.date.fromisoformat(v).isoformat()
    except (TypeError, ValueError):
        raise errors.Invalid(f"{what} is YYYY-MM-DD") from None


def add(conn, body: dict, sub: str) -> dict:
    """A loan from its contract terms. With a paying account, its instalment joins the plan as a
    person's own monthly payment, so the month counts it before the first one books."""
    name = (body.get("name") or "").strip()
    lender = (body.get("lender") or "").strip()
    if not name or not lender:
        raise errors.Invalid("a loan has a name and a lender", key="err.loan_name")
    kind = body.get("kind") or "mortgage"
    if kind not in KINDS:
        raise errors.Invalid(f"kind is one of {', '.join(KINDS)}")
    rate = _cents(body.get("rate_milli"), "rate_milli", positive=False)
    if not 0 <= rate <= 30000:
        raise errors.Invalid("rate_milli is the yearly rate in thousandths of a percent, 0 to 30000", key="err.loan_rate")
    loan = {"name": name, "lender": lender, "kind": kind,
            "principal_cents": _cents(body.get("principal_cents"), "principal_cents"),
            "rate_milli": rate, "instalment_cents": _cents(body.get("instalment_cents"), "instalment_cents"),
            "first_on": _day(body.get("first_on"), "first_on"),
            "fixed_until": _day(body.get("fixed_until"), "fixed_until", required=False),
            "account_id": body.get("account_id") or None}
    schedule(loan)   # refuses terms that never pay off
    if loan["account_id"] is not None:
        loan["account_id"] = _cents(loan["account_id"], "account_id")
        if not conn.execute("SELECT 1 FROM fin_account WHERE id = ?", (loan["account_id"],)).fetchone():
            raise errors.Invalid("no such account", key="err.no_account")
    now = int(time.time())
    with tx(conn):
        cur = conn.execute(
            "INSERT INTO loan (name, lender, kind, principal_cents, rate_milli, instalment_cents, first_on, "
            "fixed_until, account_id, created_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, lender, kind, loan["principal_cents"], rate, loan["instalment_cents"], loan["first_on"],
             loan["fixed_until"], loan["account_id"], sub, now))
        lid = cur.lastrowid
        if loan["account_id"] is not None:
            plan_payment(conn, loan["account_id"], lender, -loan["instalment_cents"], "monthly", loan["first_on"],
                         "mortgage" if kind == "mortgage" else "other", now)
    return get(conn, lid)


def plan_payment(conn, account_id: int, counterparty: str, amount_cents: int, cadence: str, first_on: str,
                 grp: str, now: int | None = None) -> int:
    """A person's own recurring payment in the plan (`edited`, so detection never removes it). An
    existing row for the same counterparty and direction becomes the person's with these terms."""
    if cadence not in budget.STEP:
        raise errors.Invalid(f"cadence is one of {', '.join(budget.STEP)}")
    key, sign = counterparty_key(counterparty), (1 if amount_cents > 0 else -1)
    if not key:
        raise errors.Invalid("a payment has a counterparty", key="err.payment_to")
    start = dt.date.fromisoformat(first_on)
    nxt = start
    while nxt < budget.today():
        nxt = budget.next_after(nxt, cadence)
    conn.execute(
        "INSERT INTO recurring (account_id, key, sign, counterparty, grp, cadence, amount_cents, first_on, last_on, "
        "next_on, edited, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?) "
        "ON CONFLICT (account_id, key, sign) DO UPDATE SET counterparty = excluded.counterparty, grp = excluded.grp, "
        "cadence = excluded.cadence, amount_cents = excluded.amount_cents, edited = 1, active = 1",
        (account_id, key, sign, counterparty, grp, cadence, amount_cents, first_on, first_on, nxt.isoformat(),
         now or int(time.time())))
    return conn.execute("SELECT id FROM recurring WHERE account_id = ? AND key = ? AND sign = ?",
                        (account_id, key, sign)).fetchone()[0]


def add_extra(conn, lid: int, body: dict, sub: str) -> dict:
    loan = _row(conn, lid)
    on = _day(body.get("on_date"), "on_date")
    cents = _cents(body.get("amount_cents"), "amount_cents")
    if on < loan["first_on"]:
        raise errors.Invalid("a special repayment falls on or after the first instalment", key="err.extra_after")
    conn.execute("INSERT INTO loan_extra (loan_id, on_date, amount_cents, added_by, created_at) VALUES (?, ?, ?, ?, ?)",
                 (lid, on, cents, sub, int(time.time())))
    return get(conn, lid)


def remove(conn, lid: int) -> None:
    _row(conn, lid)
    conn.execute("DELETE FROM loan WHERE id = ?", (lid,))


def get(conn, lid: int, today: dt.date | None = None) -> dict:
    """A loan with its schedule, the balance today and at the fixed-rate end, and the payoff day."""
    loan, today = _row(conn, lid), today or budget.today()
    ex = extras(conn, lid)
    rows = schedule(loan, ex)
    fixed = loan["fixed_until"]
    return {**loan, "extras": ex, "schedule": rows,
            "remaining_today": remaining_on(loan, ex, today),
            "remaining_at_fixed_end": remaining_on(loan, ex, dt.date.fromisoformat(fixed)) if fixed else None,
            "paid_off_on": rows[-1]["on"] if rows and rows[-1]["remaining"] == 0 else None,
            "interest_total": sum(r["interest"] for r in rows)}


def all_loans(conn, today: dt.date | None = None) -> list[dict]:
    out = []
    for r in conn.execute("SELECT id FROM loan ORDER BY id"):
        x = get(conn, r["id"], today)
        x.pop("schedule")
        out.append(x)
    return out


def attention(conn, today: dt.date, t=None) -> list[dict]:
    """A fixed rate that ends within WARN_MONTHS: the follow-up financing (Anschlussfinanzierung)
    is negotiated before then, and a forward loan months earlier still."""
    t = t or i18n.translator("en")   # the words come from the string table; the API asks without a reader
    out = []
    for r in conn.execute("SELECT * FROM loan WHERE fixed_until IS NOT NULL ORDER BY fixed_until"):
        end = dt.date.fromisoformat(r["fixed_until"])
        if budget.add_months(end, -WARN_MONTHS) <= today <= end:
            left = remaining_on(dict(r), extras(conn, r["id"]), end)
            out.append({"id": f"loan:{r['id']}",
                        "text": t("attn.fixed_end", name=r["name"], on=end.isoformat(),
                                  left=f"{left // 100:,}.{left % 100:02d}")})
    return out
