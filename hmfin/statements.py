"""Statement files (hmfin#6): a bank's own export, read by code, not by a model.

The only bank intake (docs/architecture.md, "Quality rules"). A file reaches hmfin the way a
PDF does, by upload or by HMC routing; it is parsed here into the same raw proposal a model would
return for a PDF statement, and from there it is the PDF's path exactly: `proposal.normalise`,
the statement checks, auto-accept and the duplicate rule.

- **CAMT.053** (ISO 20022 XML, any version): account, opening (`PRCD`/`OPBD`) and closing
  (`CLBD`) balance, every booked entry. Several statements of one account in one file are read
  as one period; two accounts in one file are refused.
- **MT940** (SWIFT text): `:25:` account, `:60F:`/`:60M:` opening, `:61:`/`:86:` rows, `:62F:`/
  `:62M:` closing; the German `?20`-`?33` subfields give purpose, references and the name.
- **CSV**: the German banks' exports, by their column names. No two banks share a layout, so the
  columns are found by name (`COLUMNS`), never by position. A CSV carries no opening or closing
  balance; when it has a running balance column, they are derived from it, and only when every row
  agrees with it. A CSV without one is proposed and waits for a person.

The reference used for the duplicate rule is the one a model is told to read off a PDF
(jurisdictions/de.py): the end-to-end reference, else the mandate reference. So the CAMT file and
the PDF of one month name a booking alike and it is stored once.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation

from .reader import Unreadable

CAMT, MT940, CSV = "application/xml", "text/plain", "text/csv"
MIMES = (CAMT, MT940, CSV)
LABEL = {CAMT: "file:camt.053", MT940: "file:mt940", CSV: "file:csv"}
# What browsers and mail clients declare for these files: decided by the bytes (`detect`).
DECLARED = ("", "application/octet-stream", "text/plain", "text/csv", "text/xml", "application/xml",
            "application/vnd.ms-excel", "application/csv", "text/comma-separated-values")
_NOREF = {"", "notprovided", "nonref", "none"}
_IBAN = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$")


def detect(data: bytes) -> str | None:
    """The statement format the bytes are, as its stored mime type, or None."""
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<") and b"camt.053" in data[:4096]:
        return CAMT
    text = _decode(data[:4096])
    if text is None:
        return None
    if re.search(r"(^|\n)\s*:20:", text) and re.search(r"\n\s*:6[01][FMC]?:", text):
        return MT940
    try:
        _header(_rows(_decode(data) or ""))
    except Unreadable:
        return None
    return CSV


def parse(data: bytes, mime: str) -> dict:
    """The raw proposal of one statement file. Raises `Unreadable` with what was wrong."""
    if mime == CAMT:
        return _camt(data)
    text = _decode(data)
    if text is None:
        raise Unreadable("the file is not text in UTF-8 or Windows-1252")
    return _mt940(text) if mime == MT940 else _csv(text)


def _decode(data: bytes) -> str | None:
    if b"\x00" in data:
        return None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def _raw(acc: dict, rows: list[dict], opening, closing, start=None, end=None) -> dict:
    days = sorted(r["booking_date"] for r in rows if r["booking_date"])
    return {"kind": "statement", "account": acc,
            "period": {"from": start or (days[0] if days else None), "to": end or (days[-1] if days else None)},
            "balances": {"opening": opening, "closing": closing}, "transactions": rows,
            "confidence": {"kind": 1.0, "amounts": 1.0, "dates": 1.0}}


def _ref(*candidates) -> str | None:
    for c in candidates:
        if c and c.strip().casefold() not in _NOREF:
            return c.strip()
    return None


# --- CAMT.053 ------------------------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(el, path: str):
    """The first element down `path` (slash-separated local names), any namespace."""
    for step in path.split("/"):
        if el is None:
            return None
        el = next((c for c in el if _local(c.tag) == step), None)
    return el


def _all(el, name: str):
    return [c for c in el if _local(c.tag) == name] if el is not None else []


def _txt(el, path: str) -> str | None:
    e = _find(el, path)
    return " ".join(e.text.split()) if e is not None and e.text and e.text.strip() else None


def _signed(el) -> str | None:
    amt, ind = _txt(el, "Amt"), _txt(el, "CdtDbtInd")
    if amt is None or ind not in ("CRDT", "DBIT"):
        return None
    return amt if ind == "CRDT" else f"-{amt}"


def _camt(data: bytes) -> dict:
    if b"<!DOCTYPE" in data[:8192] or b"<!ENTITY" in data:
        raise Unreadable("an XML file with a DOCTYPE or entities is not a bank statement")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise Unreadable(f"not readable XML: {e}") from e
    stmts = _all(_find(root, "BkToCstmrStmt"), "Stmt")
    if not stmts:
        raise Unreadable("no BkToCstmrStmt/Stmt in the file: not a CAMT.053 statement")
    ibans = {_txt(s, "Acct/Id/IBAN") or _txt(s, "Acct/Id/Othr/Id") for s in stmts}
    if len(ibans) > 1:
        raise Unreadable("the file holds statements of more than one account; export one account per file")
    s0 = stmts[0]
    iban = _txt(s0, "Acct/Id/IBAN")
    acc = {"iban": iban, "name": _txt(s0, "Acct/Nm") or (None if iban else _txt(s0, "Acct/Id/Othr/Id")),
           "institution": _txt(s0, "Acct/Svcr/FinInstnId/Nm") or _txt(s0, "Acct/Svcr/FinInstnId/BICFI")
           or _txt(s0, "Acct/Svcr/FinInstnId/BIC"), "kind": "bank", "currency": _txt(s0, "Acct/Ccy")}

    def bal(s, codes):
        for b in _all(s, "Bal"):
            if _txt(b, "Tp/CdOrPrtry/Cd") in codes:
                return _signed(b)
        return None

    def when(e, name):
        return (_txt(e, f"{name}/Dt") or _txt(e, f"{name}/DtTm") or "")[:10] or None

    rows = []
    for s in stmts:
        for e in _all(s, "Ntry"):
            status = _txt(e, "Sts") or _txt(e, "Sts/Cd")
            if status and status != "BOOK":
                continue   # pending and information-only entries are not on the statement
            credit = _txt(e, "CdtDbtInd") == "CRDT"
            tx = _find(e, "NtryDtls/TxDtls")
            party = "Dbtr" if credit else "Cdtr"
            name = (_txt(tx, f"RltdPties/{party}/Nm") or _txt(tx, f"RltdPties/{party}/Pty/Nm")) if tx is not None else None
            purpose = " ".join(u.text.strip() for u in (_all(_find(tx, "RmtInf"), "Ustrd") if tx is not None else [])
                               if u.text) or _txt(e, "AddtlNtryInf")
            rows.append({"booking_date": when(e, "BookgDt"), "value_date": when(e, "ValDt"), "amount": _signed(e),
                         "counterparty": name, "purpose": purpose,
                         "reference": _ref(_txt(tx, "Refs/EndToEndId") if tx is not None else None,
                                           _txt(tx, "Refs/MndtId") if tx is not None else None)})
    start = (_txt(s0, "FrToDt/FrDtTm") or "")[:10] or None
    end = (_txt(stmts[-1], "FrToDt/ToDtTm") or "")[:10] or None
    return _raw(acc, rows, bal(s0, ("PRCD", "OPBD")), bal(stmts[-1], ("CLBD",)), start, end)


# --- MT940 ---------------------------------------------------------------------------------------

_FIELD = re.compile(r"^:(\d\d[A-Z]?):(.*)$")
_BAL = re.compile(r"^([CD])(\d{6})([A-Z]{3})([\d,]+)$")
_LINE61 = re.compile(r"^(\d{6})(\d{4})?(R?[CD])([A-Z])?([\d,]+)([NFS][A-Z0-9]{3})(.*)$")
_SEPA = re.compile(r"(EREF|KREF|MREF|CRED|DEBT|SVWZ|ABWA|ABWE|IBAN|BIC)\+")


def _mt_amount(s: str) -> str:
    return s.replace(",", ".").rstrip(".") or "0"


def _mt_date(yymmdd: str) -> str:
    return dt.date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:])).isoformat()


def _mt_balance(v: str) -> tuple[str, str, str]:
    m = _BAL.match(v.strip())
    if not m:
        raise Unreadable(f"an MT940 balance that cannot be read: {v.strip()[:40]}")
    amt = _mt_amount(m[4])
    return ("-" if m[1] == "D" else "") + amt, _mt_date(m[2]), m[3]


def _mt86(text: str) -> tuple[str | None, str | None, str | None]:
    """(counterparty, purpose, reference) of a `:86:` field: German structured or free text."""
    flat = text.replace("\n", "")
    if not re.match(r"^(\d{3})?\?\d\d", flat):
        return None, " ".join(text.split()) or None, None
    sub: dict[str, str] = {}
    for part in flat.split("?")[1:]:
        if len(part) >= 2 and part[:2].isdigit():
            sub[part[:2]] = sub.get(part[:2], "") + part[2:]
    free = "".join(sub.get(f"{i}", "") for i in range(20, 30)) + "".join(sub.get(f"{i}", "") for i in range(60, 64))
    name = " ".join((sub.get("32", "") + sub.get("33", "")).split()) or None
    tags = dict(re.findall(r"(EREF|KREF|MREF|CRED|DEBT|SVWZ|ABWA|ABWE|IBAN|BIC)\+(.*?)(?=(?:EREF|KREF|MREF|CRED|DEBT|SVWZ|ABWA|ABWE|IBAN|BIC)\+|$)", free))
    purpose = tags.get("SVWZ") or (_SEPA.sub(" ", free) if not tags else None) or sub.get("00")
    return name, " ".join((purpose or "").split()) or None, _ref(tags.get("EREF"), tags.get("MREF"))


def _mt940(text: str) -> dict:
    fields: list[list[str]] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.strip() in ("-", "-}", "") or line.startswith(("{1:", "{2:", "{3:", "{4:")) and not _FIELD.match(line):
            continue
        m = _FIELD.match(line.strip())
        if m:
            fields.append([m[1], m[2]])
        elif fields:
            fields[-1][1] += "\n" + line.rstrip()
    accounts = {v.strip() for k, v in fields if k == "25"}
    if not accounts:
        raise Unreadable("no :25: account field: not an MT940 statement")
    if len(accounts) > 1:
        raise Unreadable("the file holds statements of more than one account; export one account per file")
    account = accounts.pop()
    iban = account.replace(" ", "").upper() if _IBAN.match(account.replace(" ", "").upper()) else None
    opening = closing = currency = None
    rows: list[dict] = []
    for k, v in fields:
        if k in ("60F", "60M") and opening is None:
            opening, _, currency = _mt_balance(v)
        elif k in ("62F", "62M"):
            closing, _, currency = _mt_balance(v)
        elif k == "61":
            first = v.split("\n", 1)[0].strip()
            m = _LINE61.match(first)
            if not m:
                raise Unreadable(f"an MT940 booking line that cannot be read: {first[:40]}")
            value = _mt_date(m[1])
            booking = value
            if m[2]:   # the entry date has no year: the value date's, or the next one across New Year
                b = dt.date(int(value[:4]), int(m[2][:2]), int(m[2][2:]))
                if (b - dt.date.fromisoformat(value)).days < -180:
                    b = b.replace(year=b.year + 1)
                elif (b - dt.date.fromisoformat(value)).days > 180:
                    b = b.replace(year=b.year - 1)
                booking = b.isoformat()
            negative = m[3] in ("D", "RC")
            rows.append({"booking_date": booking, "value_date": value,
                         "amount": ("-" if negative else "") + _mt_amount(m[5]),
                         "counterparty": None, "purpose": None, "reference": None})
        elif k == "86" and rows and rows[-1]["purpose"] is None:
            rows[-1]["counterparty"], rows[-1]["purpose"], rows[-1]["reference"] = _mt86(v)
    acc = {"iban": iban, "name": None if iban else account, "institution": None, "kind": "bank", "currency": currency}
    return _raw(acc, rows, opening, closing)


# --- CSV -----------------------------------------------------------------------------------------

# Column names, lower-cased with the spaces gone; a column matches a name exactly, or failing
# that starts with it. The first name of a field that matches wins.
COLUMNS = {
    "booking_date": ("buchungstag", "buchungsdatum", "buchung", "datum", "date", "bookingdate"),
    "value_date": ("valuta", "valutadatum", "wertstellung", "wert", "valuedate"),
    "amount": ("betrag", "umsatz", "amount"),
    "debit": ("soll", "debit", "ausgang"),
    "credit": ("haben", "credit", "eingang"),
    "counterparty": ("namezahlungsbeteiligter", "auftraggeber/empfänger", "begünstigter/auftraggeber",
                     "beguenstigter/zahlungspflichtiger", "sender/empfänger", "zahlungsempfänger",
                     "empfänger", "auftraggeber", "name", "counterparty", "payee"),
    "purpose": ("verwendungszweck", "purpose", "buchungstext", "umsatzart"),
    "reference": ("end-to-end-referenz", "kundenreferenz(end-to-end)", "kundenreferenz", "mandatsreferenz",
                  "reference"),
    "balance": ("saldonachbuchung", "saldo", "kontostand", "balance"),
    "currency": ("währung", "waehrung", "currency"),
    "own_iban": ("ibanauftragskonto", "auftragskonto"),
}


def _rows(text: str) -> list[list[str]]:
    sample = text[:8192]
    try:
        delim = csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
    except csv.Error:
        delim = ";"
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]


def _norm(h: str) -> str:
    return "".join(h.split()).casefold().strip('"')


def _header(rows: list[list[str]]) -> tuple[int, dict[str, int]]:
    """The header row's index and the column of each field found in it."""
    for i, row in enumerate(rows[:30]):
        names = [_norm(c) for c in row]
        cols: dict[str, int] = {}
        for field, wanted in COLUMNS.items():
            for w in wanted:
                hit = next((j for j, n in enumerate(names) if n == w and j not in cols.values()), None)
                if hit is None:
                    hit = next((j for j, n in enumerate(names) if n.startswith(w) and j not in cols.values()), None)
                if hit is not None:
                    cols[field] = hit
                    break
        if "booking_date" in cols and ("amount" in cols or "debit" in cols or "credit" in cols):
            return i, cols
    raise Unreadable("no header row with a booking date and an amount column: not a bank's CSV export")


def _num(s: str | None) -> Decimal | None:
    s = (s or "").strip().replace("€", "").replace("EUR", "").replace(" ", "").replace(" ", "")
    if not s:
        return None
    neg = s.endswith("-") or s.startswith("-")
    s = s.strip("+-")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return -d if neg else d


def _csv_date(s: str | None) -> str | None:
    s = (s or "").strip()
    for fmt in ("%d.%m.%Y", "%d.%m.%y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _csv(text: str) -> dict:
    rows = _rows(text)
    at, cols = _header(rows)
    acc: dict = {"iban": None, "name": None, "institution": None, "kind": "bank", "currency": None}
    for r in rows[:at]:   # the preamble some banks print above the header: IBAN, account name, bank
        cells = [c.strip() for c in r]
        label = _norm(cells[0]) if cells else ""
        value = next((c for c in cells[1:] if c), "")
        if _IBAN.match(value.replace(" ", "").upper()) and not acc["iban"]:
            acc["iban"] = value.replace(" ", "").upper()
        elif label in ("kontoname", "konto", "kunde", "account") and value and not acc["name"]:
            acc["name"] = value
        elif label == "bank" and value:
            acc["institution"] = value

    def cell(r, field):
        j = cols.get(field)
        return r[j].strip() if j is not None and j < len(r) else None

    out, balances = [], []
    for r in rows[at + 1:]:
        day = _csv_date(cell(r, "booking_date"))
        if not day:
            continue   # a footer line ("Kontostand am ...") or a blank one
        if "amount" in cols:
            amount = _num(cell(r, "amount"))
        else:
            debit, credit = _num(cell(r, "debit")), _num(cell(r, "credit"))
            amount = (credit or 0) - abs(debit or 0) if debit is not None or credit is not None else None
        if not acc["iban"] and (own := (cell(r, "own_iban") or "").replace(" ", "").upper()) and _IBAN.match(own):
            acc["iban"] = own
        acc["currency"] = acc["currency"] or (cell(r, "currency") or "").upper() or None
        out.append({"booking_date": day, "value_date": _csv_date(cell(r, "value_date")),
                    "amount": None if amount is None else str(amount), "counterparty": cell(r, "counterparty") or None,
                    "purpose": cell(r, "purpose") or None, "reference": _ref(cell(r, "reference"))})
        balances.append(_num(cell(r, "balance")) if "balance" in cols else None)
    if len(out) > 1 and out[0]["booking_date"] > out[-1]["booking_date"]:
        out.reverse()   # newest first, as most banks export: the running balance reads oldest first
        balances.reverse()
    opening = closing = None
    amounts = [Decimal(r["amount"]) if r["amount"] else None for r in out]
    if out and None not in balances and None not in amounts and all(
            balances[i] == balances[i - 1] + amounts[i] for i in range(1, len(out))):
        opening, closing = str(balances[0] - amounts[0]), str(balances[-1])
    return _raw(acc, out, opening, closing)
