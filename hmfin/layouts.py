"""Bank statements and payslips as PDF, read by code (docs/architecture.md, "Papers read by code").

A bank prints its statements in one layout for years. `parse` knows Deutsche Bank's (German and English)
and ING's account statement by their first lines and returns the raw proposal a model would, or None:
for every other paper, and whenever the rows do not add up from the printed opening balance to the
printed closing one. Siemens' payslip is read the same way, when gross pay less its deductions is the net
pay printed under them. So a changed layout costs a model's reading, never a wrong booking.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

from .statements import _raw

LABEL = "file:pdf"


def parse(text: str) -> dict | None:
    head = text[:600]
    try:
        if "Entgeltnachweis für" in text[:1500]:
            return _payslip(text)
        raw = (_deutsche(text) if re.search(r"(?:Account statement from|Kontoauszug vom) \d\d\.\d\d\.\d{4}", head) else
               _ing(text) if re.match(r"\s*(?:Girokonto|Extra-Konto) Nummer \d+\s+Kontoauszug ", head) else None)
    except (AttributeError, IndexError, TypeError, ValueError):   # a line that is not what this layout prints there
        return None
    if not raw or None in (raw["balances"]["opening"], raw["balances"]["closing"], raw["account"]["iban"]):
        return None
    total = sum((Decimal(r["amount"]) for r in raw["transactions"]), Decimal(raw["balances"]["opening"]))
    return raw if total == Decimal(raw["balances"]["closing"]) else None


def _date(s: str) -> str:
    return dt.datetime.strptime(s, "%d.%m.%Y").date().isoformat()


def _row(day: str, value: str, amount: str, who: str, purpose: str, ref: str | None) -> dict:
    return {"booking_date": day, "value_date": value, "amount": amount, "counterparty": who.strip() or None,
            "purpose": purpose.strip() or None, "reference": ref}


# --- Deutsche Bank -------------------------------------------------------------------------------

_DB_ROW = re.compile(r"^([+-]) ?(\d[\d.,]*[.,]\d\d)(?!\d)\s*(.*)$")
_DB_DAY = r"(\d\d)-(\d\d)-\s*\n?(\d{4})"
# Value date, then booking date: 03-08-2026 twice, 05.06.05.06. or, month first, 12/20 2022 twice and 01/0201/02
_DB_US = r"(\d\d)/(\d\d)\s*\n(\d{4})"
_DB_DAYS = re.compile(rf"^(?:{_DB_DAY}\s*\n{_DB_DAY}|{_DB_US}\s*\n{_DB_US}|(\d\d)\.(\d\d)\.(\d\d)\.(\d\d)\.|(\d\d)/(\d\d)(\d\d)/(\d\d))\s*$", re.M)
_DB_HEAD = re.compile(r"^(?:Credit ?Debit ?Item ?Value ?Booking\s*\ndate|HabenSollVorgangValutaBuchung)\s*$", re.M)
# What ends a page's rows: the letterhead under the first ones, the page's foot, the closing balance
_DB_END = re.compile(r"^(?:Deutsche Bank (?:AG|Privat-)|DB Privat- und Firmenkundenbank|(?:BIC \(SWIFT\))?IBAN\S*(?:Statement|Auszug)"
                     r"|0{6,}\d*\s*/|New balance|Neuer Saldo)", re.M)
_DB_NOTE = re.compile(r"^(?:Payment Reference/E2E-Ref\.|Verwendungszweck/ ?Kundenreferenz)\s*$", re.M)
_DB_TAIL = re.compile(r"^(?:Creditor-ID|Gläubiger-ID|Mand-ID|ULTD|ULTC|ABWA|ABWE|IBAN|BIC|RINP|RCUR|FRST|OOFF|CGDD|OTHR|SALA|SUPP|"
                      r"GOVT|PENS|BONU|IDCP)")


def _db_amount(s: str, german: bool) -> str:
    return s.replace(".", "").replace(",", ".") if german else s.replace(",", "")


def _deutsche(text: str) -> dict:
    german = "Kontoauszug vom" in text[:600]
    start, end = (_date(x) for x in re.search(
        r"(?:Account statement from|Kontoauszug vom) (\S{10}) (?:to|bis) (\S{10})", text).groups())
    first = _DB_HEAD.search(text).start()
    top = re.search(r"^([+-]) ?([\d.,]+[.,]\d\d) ?EUR", text[:first], re.M)
    iban = re.search(r"DE\d\d(?: ?\d{4}){4} ?\d\d", text[:first])
    holder = re.search(r"^(?:Account holder|Kontoinhaber): (.+)$", text[:first], re.M)
    last = re.search(r"^(?:New balance|Neuer Saldo)\s*\n([+-]) ?([\d.,]+[.,]\d\d) ?EUR", text, re.M)
    money = lambda m: m[1].replace("+", "") + _db_amount(m[2], german)   # noqa: E731
    body = ""
    for part in _DB_HEAD.split(text)[1:]:
        cut = _DB_END.search(part)
        body += part[:cut.start()].strip("\n\f") + "\n" if cut else part
    blocks: list[list[str]] = []
    for line in body.splitlines():
        if _DB_ROW.match(line):
            blocks.append([line])
        elif blocks and line.strip():
            blocks[-1].append(line.strip())
    rows = [_db_row(b, german, start, end) for b in blocks]
    return _raw({"iban": iban[0].replace(" ", "") if iban else None, "name": None, "institution": "Deutsche Bank AG",
                 "holder": holder[1] if holder else None, "kind": "bank", "currency": "EUR"}, rows,
                money(top) if top else None, money(last) if last else None, start, end)


def _db_row(block: list[str], german: bool, start: str, end: str) -> dict:
    sign, amount, what = _DB_ROW.match(block[0]).groups()
    rest = "\n".join(block[1:])
    d = _DB_DAYS.search(rest)
    g = d.groups()
    if g[0]:
        value, day = (f"{g[i + 2]}-{g[i + 1]}-{g[i]}" for i in (0, 3))
    elif g[6]:
        value, day = (f"{g[i + 2]}-{g[i]}-{g[i + 1]}" for i in (6, 9))
    else:   # no year printed: the one that puts the day nearest the statement's end
        pair = ((g[13], g[12]), (g[15], g[14])) if g[12] else ((g[16], g[17]), (g[18], g[19]))
        value, day = (_near(m, x, start, end) for m, x in pair)
    before, after = rest[:d.start()], rest[d.end():]
    if _DB_NOTE.match(what):   # cash from a machine, a fee: no other party, only a text, which may stand first
        before, after = "", what + "\n" + before + after
    note = _DB_NOTE.search(before) or _DB_NOTE.search(after)
    who = " ".join(_DB_NOTE.sub("", before).split())
    lines = [x for x in _DB_NOTE.sub("", after).splitlines() if x.strip()]
    mandate = next((x.split(None, 1)[1] for x in lines if x.startswith("Mand-ID ")), None)
    says = [x for x in lines if not _DB_TAIL.match(x)] if note else lines
    purpose = " ".join(says)
    # a booking's own reference is printed last in its text; a card payment has none
    ref = says[-1] if len(says) > 1 and re.fullmatch(r"(?=.*\d{6})[\w./+-]{8,35}", says[-1]) else None
    if not who:   # a card payment names the shop in its text: "REWE SAGT DANKE. 00000001//Musterstadt/DE 05-01-2018T10:00"
        who = re.split(r"/| GIR \d", purpose)[0] or re.sub(r"^(?:SEPA )?", "", what)
    return _row(day, value, sign.replace("+", "") + _db_amount(amount, german), who, purpose,
                ref or (f"Mand-ID {mandate}" if mandate else None))


def _near(month: str, day: str, start: str, end: str) -> str:
    years = {int(start[:4]), int(end[:4]), int(start[:4]) - 1, int(end[:4]) + 1}
    last, best = dt.date.fromisoformat(end), []
    for y in years:
        try:
            best.append(dt.date(y, int(month), int(day)))
        except ValueError:   # 29 February of another year
            continue
    return min(best, key=lambda x: abs((x - last).days)).isoformat()


# --- Siemens' payslip ----------------------------------------------------------------------------

MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")


def _payslip(text: str) -> dict | None:
    """One paper may settle earlier months again above its own: gross pay, tax and social insurance are the
    sums over all of them, as the year's figures count them. A month without a transfer is left to a reader."""
    def sums(words: str) -> list[Decimal]:
        got = re.findall(rf"^\s*{words}.*?(?<![\d.,])(\d[\d.]*,\d\d)(-?)\s*$", text, re.M)
        return [Decimal(sign + n.replace(".", "").replace(",", ".")) for n, sign in got]
    month, year, employer = re.search(r"Entgeltnachweis für\s+(\w+) (\d{4}).*\n\s*([^,\n]+),", text).groups()
    gross, tax, social, net = (sum(sums(w)) for w in (r"Gesamtbrutto \(EBV\):", "Summe gesetzliche Abzüge Steuer:",
                               "Summe gesetzliche Abzüge Sozialversicherung:", r"/55E Gesetzl\. Netto \(EBV\)"))
    paid = sum(sums("Überweisung an IBAN:"))
    if not paid or not gross or gross + tax + social != net:
        return None
    m = MONTHS.index(month) + 1
    last = dt.date(int(year) + m // 12, m % 12 + 1, 1) - dt.timedelta(1)   # paid in the month's last days
    return {"kind": "payslip", "item": {"date": last.isoformat(), "amount": str(paid), "currency": "EUR",
                                        "counterparty": employer.strip(), "category": None, "tags": []},
            "payslip": {"gross": str(gross), "tax": str(-tax), "social": str(-social)}, "confidence": {}}


# --- ING -----------------------------------------------------------------------------------------

_ING_ROW = re.compile(r"^(\d\d\.\d\d\.\d{4}) (.+?) (-?[\d.]*\d,\d\d)\d?$")   # a footnote digit is set right behind the amount
_ING_DAY = re.compile(r"^(\d\d\.\d\d\.\d{4})(?: (.*))?$")
_ING_KIND = re.compile(r"^(?:Lastschrift|Gutschrift(?: aus Dauerauftrag)?|Abbuchung|Überweisung|Dauerauftrag(?: / Terminueberw\.)?|"
                       r"Gehalt/Rente|Entgelt|Retoure|Echtzeitüberweisung|Bezüge|Zinsertrag|Abschluss|Wertpapierkauf)\s*", re.I)


def _ing(text: str) -> dict:
    num = lambda s: s.replace(".", "").replace(",", ".")   # noqa: E731
    find = lambda pat: (m[1] if (m := re.search(pat, text)) else None)   # noqa: E731
    end = _date(find(r"Datum (\d\d\.\d\d\.\d{4})"))
    opening, closing = find(r"Alter Saldo (-?[\d.]*\d,\d\d)"), find(r"Neuer Saldo (-?[\d.]*\d,\d\d)")
    rows: list[list] = []
    for page in text.split("\n\f\n"):
        inside = False
        for line in page.splitlines():
            line = line.strip()
            if line == "Valuta":
                inside = True
            elif re.match(r"\d\dGKKA|Neuer Saldo|Kunden-Information|Bitte beachten", line):
                inside = False
            elif inside and not (rows and rows[-1][3] is None) and (m := _ING_ROW.match(line)):
                rows.append([m[1], m[2], m[3], None, []])
            elif inside and rows and line:
                # the line under a booking opens with its value date, and may end in an amount as well
                m = _ING_DAY.match(line) if rows[-1][3] is None else None
                if m:
                    rows[-1][3] = m[1]
                    line = m[2] or ""
                if line:
                    rows[-1][4].append(line)
    out = []
    for day, what, amount, value, lines in rows:
        ref = next((x.split(None, 1)[1] for x in lines if x.startswith("Referenz: ")), None)
        says = " ".join(x for x in lines if not x.startswith(("Referenz: ", "Mandat: ")))
        arn = re.search(r"\bARN\d{15,}", says)
        who = re.sub(r"^VISA ", "", _ING_KIND.sub("", what)) or what
        out.append(_row(_date(day), _date(value or day), num(amount), who, says, ref or (arn[0] if arn else None)))
    number = re.search(r"Nummer (\d+)", text)[1]
    iban = re.search(r"IBAN (DE\d\d(?: ?\d{4}){4} ?\d\d)", text)
    kind = re.match(r"\s*(\S+)", text)[1]
    return _raw({"iban": iban[1].replace(" ", "") if iban else None, "name": f"{kind} {number}", "institution": "ING-DiBa AG",
                 "kind": "bank", "currency": "EUR"}, out, num(opening) if opening else None,
                num(closing) if closing else None, end[:8] + "01", end)
