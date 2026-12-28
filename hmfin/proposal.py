"""A proposal: what the model (or a person, by hand) read out of one document, before anyone
accepted it (docs/architecture.md, "Reading and acceptance").

`normalise` turns a model's answer or a person's edit into the one shape the store accepts.
Everything is checked, nothing is trusted: an unknown kind becomes `other`, an amount that is no
number is dropped, a date that is not `YYYY-MM-DD` (or a real day) is dropped, a category or a tag
the jurisdiction does not know is dropped. A field dropped is null, and the person fills it in.

Amounts stay decimal strings here (`"-12.34"`), so an edit round-trips exactly; the store turns
them into integer cents on accept.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import portfolio

KINDS = ("statement", "invoice", "contract", "payslip", "tax_notice", "broker_statement", "other")
NOT_FINANCE = "not_finance"   # the reader's answer for a passport or a school letter: never stored as a kind
ACCOUNT_KINDS = ("bank", "card", "depot", "loan", "mortgage", "cash")
CONTRACT_KINDS = ("subscription", "insurance", "loan", "mortgage", "utility", "other")
HINTS = {"statement": "statement", "invoice": "invoice", "contract": "contract",
         "payslip": "payslip", "tax": "tax_notice"}
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_TEXT_MAX = 500


def _text(v, limit: int = _TEXT_MAX) -> str | None:
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = " ".join(str(v).split())
    return s[:limit] or None


def _date(v) -> str | None:
    if not isinstance(v, str):
        return None
    try:
        return dt.date.fromisoformat(v.strip()[:10]).isoformat()
    except ValueError:
        return None


def _amount(v) -> str | None:
    """A signed decimal string with two places, or None. Accepts a number or a plain string;
    a German "1.234,56" is the model's to convert (the prompt says so), not guessed here."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        d = Decimal(str(v).strip().replace(" ", ""))
    except InvalidOperation:
        return None
    if not d.is_finite() or abs(d) >= Decimal("1e12"):
        return None
    return str(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def cents(amount: str) -> int:
    return int(Decimal(amount) * 100)


def _conf(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return max(0.0, min(1.0, float(v)))


def _tags(v, known: set[str]) -> list[str]:
    if not isinstance(v, list):
        return []
    out = []
    for t in v:
        if isinstance(t, str) and t in known and t not in out:
            out.append(t)
    return out


def _currency(v) -> str | None:
    return v.strip().upper() if isinstance(v, str) and _CURRENCY.match(v.strip().upper()) else None


def empty(hint: str | None) -> dict:
    """The proposal of a document no model read (backend `none`, or the model failed): the kind
    the person said, if any, and nothing else."""
    return {"kind": HINTS.get(hint or "", "other"), "account": None, "period": None,
            "balances": {"opening": None, "closing": None},
            "transactions": [], "item": None, "payslip": None, "trades": [], "positions": [], "lots": [], "awards": [],
            "total": None,
            "confidence": {}}


def iban_ok(iban: str | None) -> bool:
    """The IBAN's own check digits hold (ISO 13616, mod 97): a misread digit fails them."""
    if not iban or not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{10,30}", iban):
        return False
    return int("".join(str(int(c, 36)) for c in iban[4:] + iban[:4])) % 97 == 1


def german_iban(bank_code, number) -> str | None:
    """The IBAN of a German account from its bank code (BLZ) and account number, as banks derive it:
    a statement printed before IBANs, or without one, still names the account it is about."""
    blz, kto = (re.sub(r"\D", "", str(v or "")) for v in (bank_code, number))
    if len(blz) != 8 or not 1 <= len(kto) <= 10:
        return None
    bban = blz + kto.zfill(10)
    check = 98 - int(bban + "131400") % 97
    return f"DE{check:02d}{bban}"


def normalise(raw, plugin, hint: str | None = None) -> dict:
    if not isinstance(raw, dict):
        return empty(hint)
    cats = {c[0] for c in plugin.CATEGORIES}
    tags = {t[0] for t in plugin.TAX_TAGS}
    kind = raw.get("kind") if raw.get("kind") in KINDS else HINTS.get(hint or "", "other")
    out = empty(hint)
    out["kind"] = kind

    acc = raw.get("account")
    if isinstance(acc, dict):
        iban = _text(acc.get("iban"), 34)
        iban = iban.replace(" ", "").upper() if iban else None
        out["account"] = {
            "name": _text(acc.get("name"), 120),
            "institution": _text(acc.get("institution"), 120),
            "holder": _text(acc.get("holder"), 120),
            "iban": iban if iban_ok(iban) else german_iban(acc.get("bank_code"), acc.get("number")) or iban,
            "kind": acc.get("kind") if acc.get("kind") in ACCOUNT_KINDS else "bank",
            "currency": _currency(acc.get("currency")) or "EUR",
        }
    per = raw.get("period")
    if isinstance(per, dict):
        f, t = _date(per.get("from")), _date(per.get("to"))
        out["period"] = {"from": f, "to": t} if f or t else None

    bal = raw.get("balances")
    if isinstance(bal, dict):   # signed, in the account's currency: what auto-accept checks
        out["balances"] = {"opening": _amount(bal.get("opening")), "closing": _amount(bal.get("closing"))}

    rows = raw.get("transactions")
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        row = {
            "booking_date": _date(r.get("booking_date")),
            "value_date": _date(r.get("value_date")),
            "amount": _amount(r.get("amount")),
            "counterparty": _text(r.get("counterparty"), 200),
            "purpose": _text(r.get("purpose")),
            "reference": _text(r.get("reference"), 140),
            "category": r.get("category") if r.get("category") in cats else None,
            "tags": _tags(r.get("tags"), tags),
        }
        if row["booking_date"] or row["amount"]:
            out["transactions"].append(row)

    it = raw.get("item")
    if isinstance(it, dict):
        c = it.get("contract")
        contract = None
        if isinstance(c, dict):
            nd = c.get("notice_days")
            contract = {
                "kind": c.get("kind") if c.get("kind") in CONTRACT_KINDS else "other",
                "start_on": _date(c.get("start_on")),
                "end_on": _date(c.get("end_on")),
                "notice_days": nd if type(nd) is int and 0 <= nd <= 3650 else None,
            }
        out["item"] = {
            "date": _date(it.get("date")),
            "amount": _amount(it.get("amount")),
            "currency": _currency(it.get("currency")) or "EUR",
            "counterparty": _text(it.get("counterparty"), 200),
            "category": it.get("category") if it.get("category") in cats else None,
            "tags": _tags(it.get("tags"), tags),
            "due_on": _date(it.get("due_on")),
            "contract": contract,
        }
    if kind == "payslip":
        _payslip(raw, out)
    if kind == "broker_statement":
        _broker(raw, out)
    conf = raw.get("confidence")
    if isinstance(conf, dict):
        out["confidence"] = {k: c for k in ("kind", "amounts", "dates", "category")
                             if (c := _conf(conf.get(k))) is not None}
    return out


def _payslip(raw: dict, out: dict) -> None:
    """A payslip explains the salary credit and is never money of its own: the item's amount is
    the net pay, unsigned, it carries no tax tag (the yearly certificate is what the return
    uses), and gross, tax and social insurance are kept to read."""
    if out["item"]:
        net = out["item"]["amount"]
        out["item"]["amount"] = net.lstrip("-") if net else None
        out["item"]["tags"] = []
    p = raw.get("payslip")
    p = p if isinstance(p, dict) else {}
    vals = {k: (a.lstrip("-") if (a := _amount(p.get(k))) else None) for k in ("gross", "tax", "social")}
    out["payslip"] = vals if any(vals.values()) else None


TRADE_KINDS = ("buy", "sell", "dividend", "interest", "fee")


def _qty(v) -> str | None:
    """A quantity of units as a plain decimal string, up to six places, never negative."""
    if isinstance(v, bool) or v is None:
        return None
    try:
        d = Decimal(str(v).strip().replace(" ", ""))
    except InvalidOperation:
        return None
    if not d.is_finite() or d < 0 or d >= Decimal("1e12"):
        return None
    return format(d.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP).normalize(), "f")


def _pos(v) -> str | None:
    """A money amount the broker prints without a sign: its absolute value."""
    a = _amount(v)
    return a.lstrip("-") if a else None


def _isin(v) -> str | None:
    s = _text(v, 20)
    return s.replace(" ", "").upper() if s else None


def _guess(row: dict, v) -> str | None:
    """The ISIN a model knows for a share whose paper prints none. One failing its check digit is no guess."""
    s = _isin(v)
    return s if not row["isin"] and portfolio.valid_isin(s) else None


def _broker(raw: dict, out: dict) -> None:
    """hmfin#2: a broker's document. Trades (a confirmation, a dividend notice, or the rows of a
    yearly statement), positions (a depot statement's holdings on a day) and lots (the purchases a
    holding is listed by). Amounts unsigned, the kind says the direction; whether a printed ISIN is
    real is checked on accept (portfolio.py). A row naming its share badly is kept, so a check says so.
    `awards` are units promised and not handed over: never a holding. `total` is the value the paper
    prints for all of it together."""
    out["total"] = _pos(raw.get("total"))
    for t in raw.get("trades") if isinstance(raw.get("trades"), list) else []:
        if not isinstance(t, dict):
            continue
        row = {"on_date": _date(t.get("on_date")), "kind": t.get("kind") if t.get("kind") in TRADE_KINDS else None,
               "isin": _isin(t.get("isin")), "name": _text(t.get("name"), 200), "quantity": _qty(t.get("quantity")),
               "amount": _pos(t.get("amount")), "fee": _pos(t.get("fee")), "tax": _amount(t.get("tax")),
               "currency": _currency(t.get("currency")) or "EUR"}
        row["guess"] = _guess(row, t.get("isin_guess"))
        if row["isin"] or row["amount"]:
            out["trades"].append(row)
    for p in raw.get("positions") if isinstance(raw.get("positions"), list) else []:
        if not isinstance(p, dict):
            continue
        row = {"on_date": _date(p.get("on_date")), "isin": _isin(p.get("isin")), "name": _text(p.get("name"), 200),
               "quantity": _qty(p.get("quantity")), "price": _qty(p.get("price")), "value": _pos(p.get("value")),
               "currency": _currency(p.get("currency")) or "EUR"}
        row["guess"] = _guess(row, p.get("isin_guess"))
        if row["isin"] or row["name"] or row["quantity"]:
            out["positions"].append(row)
    for x in raw.get("lots") if isinstance(raw.get("lots"), list) else []:
        if not isinstance(x, dict):
            continue
        row = {"on_date": _date(x.get("on_date")), "isin": _isin(x.get("isin")), "name": _text(x.get("name"), 200),
               "quantity": _qty(x.get("quantity")), "price": _qty(x.get("price")),
               "currency": _currency(x.get("currency")) or "EUR"}
        row["guess"] = _guess(row, x.get("isin_guess"))
        out["lots"].append(row)
    for a in raw.get("awards") if isinstance(raw.get("awards"), list) else []:
        if not isinstance(a, dict):
            continue
        row = {"granted_on": _date(a.get("granted_on")), "vests_on": _date(a.get("vests_on")), "isin": _isin(a.get("isin")),
               "name": _text(a.get("name"), 200), "quantity": _qty(a.get("quantity")), "value": _pos(a.get("value")),
               "currency": _currency(a.get("currency")) or "EUR"}
        row["guess"] = _guess(row, a.get("isin_guess"))
        out["awards"].append(row)


_KEY_SPLIT = re.compile(r"[^\w]+")


def counterparty_key(name: str | None) -> str:
    """The counterparty as a rule or a recurring payment knows it: lower-cased, punctuation and
    spacing gone, and every word with a digit in it dropped (a card number, a branch number, a
    date), because statements print the same shop with a different tail each time. A name that is
    only such words keeps them."""
    words = [w for w in _KEY_SPLIT.split((name or "").casefold()) if w]
    return " ".join([w for w in words if not any(c.isdigit() for c in w)] or words)


def dedup_key(account_id: int, row: dict) -> str:
    """docs/architecture.md, "Data model": account, booking date, amount and the bank's reference. A row
    without a reference is keyed by its counterparty and purpose text instead, lower-cased and
    with the spaces squeezed out, so two statements that print one booking alike match."""
    ref = row.get("reference") or ""
    if not ref:
        ref = "~" + re.sub(r"\s+", "", f"{row.get('counterparty') or ''}|{row.get('purpose') or ''}").lower()
    return f"{account_id}|{row['booking_date']}|{cents(row['amount'])}|{ref}"
