"""Invented documents and a stand-in model for them. Nothing here is anyone's real data: the
bank, the IBAN (on bank code 12345678, which no bank has) and every counterparty are made up.

A statement's lines are printed as `DD.MM.YYYY | counterparty | purpose | amount | reference`,
and the fake model reads exactly that back, so a test proves the pipeline (PDF text layer →
text.extract → proposal → accept → dedup) without a real model.
"""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

from fpdf import FPDF

IBAN = "DE43 1234 5678 9012 3456 78"
OPENING = Decimal("1500.00")   # the invented account's balance on 1 January of the year
DAILY = [("Bäckerei Korn", "Brötchen", "-4.80"), ("Supermarkt Nord", "Einkauf", "-61.37")]
# (day of month, counterparty, purpose, amount): what comes back every month
MONTHLY = [(1, "Vermieter Muster", "Miete", "-850.00"), (3, "Kita Sonnenschein", "Beitrag", "-210.00"),
           (15, "Stadtwerke Musterstadt", "Abschlag Strom", "-82.00"), (27, "Arbeitgeber GmbH", "Gehalt", "3120.55")]
CATEGORY = {"Miete": "housing.rent", "Gehalt": "income.salary", "Beitrag": "living.children",
            "Abschlag Strom": "housing.utilities", "Einkauf": "living.groceries"}   # the model's guesses


def bookings(year: int = 2026) -> list[tuple[dt.date, str, str, str, str]]:
    """The invented account's year, plus three days into January of the next: the monthly payments
    (rent on the 1st, childcare on the 3rd, power on the 15th, salary on the 27th) and, every
    second day, a baker or a supermarket alternately. Each booking has a reference."""
    out, d, n = [], dt.date(year, 1, 1), 0
    while d <= dt.date(year + 1, 1, 3):
        todays = [m[1:] for m in MONTHLY if m[0] == d.day]
        if (d - dt.date(year, 1, 1)).days % 2 == 0:
            todays.append(DAILY[(d - dt.date(year, 1, 1)).days // 2 % 2])
        for cp, purpose, amt in todays:
            out.append((d, cp, purpose, amt, f"E2E{d:%Y%m%d}{n:03d}"))
            n += 1
        d += dt.timedelta(days=1)
    return out


def balance(year: int, upto: dt.date, inclusive: bool) -> Decimal:
    """The balance after every booking up to `upto` (before its bookings unless `inclusive`)."""
    return OPENING + sum((Decimal(b[3]) for b in bookings(year) if b[0] < upto or (inclusive and b[0] == upto)),
                         Decimal(0))


def _pdf(lines: list[str]) -> bytes:
    pdf = FPDF()
    pdf.set_creation_date(dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))   # the same lines are the same bytes
    pdf.add_page()
    pdf.set_font("Helvetica", size=9)
    for line in lines:
        pdf.cell(0, 5, line.encode("latin-1", "replace").decode("latin-1"), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def statement(year: int, month: int, opening_error: str = "0", closing_error: str = "0",
              balances: bool = True) -> bytes:
    """One month, from the 1st to the 3rd of the next: consecutive statements overlap three days.
    It prints the balances a bank does (Anfangssaldo, Endsaldo), consistent with the bookings;
    `opening_error` and `closing_error` bend them, `balances=False` leaves them out."""
    start = dt.date(year, month, 1)
    end = (dt.date(year + (month == 12), month % 12 + 1, 3))
    rows = [b for b in bookings(year) if start <= b[0] <= end]
    lines = ["Musterbank AG  Kontoauszug", f"IBAN {IBAN}", f"Zeitraum {start:%d.%m.%Y} - {end:%d.%m.%Y}"]
    if balances:
        lines.append(f"Anfangssaldo: {balance(year, start, False) + Decimal(opening_error)} EUR")
        lines.append(f"Endsaldo: {balance(year, end, True) + Decimal(closing_error)} EUR")
    lines.append("Buchungstag | Empfaenger | Verwendungszweck | Betrag | Referenz")
    lines += [f"{d:%d.%m.%Y} | {cp} | {p} | {a} | {ref}" for d, cp, p, a, ref in rows]
    return _pdf(lines)


def invoice(due: dt.date) -> bytes:
    return _pdf(["Rechnung Nr. 4711", "Handwerker Beispiel GmbH", "Rechnungsdatum 20.11.2026",
                 "Reparatur Heizung, Arbeitslohn 89,00 EUR", f"zahlbar bis {due:%d.%m.%Y}",
                 "Bitte ueberweisen Sie den Betrag auf unser Konto. Vielen Dank fuer Ihren Auftrag."])


LINE = re.compile(r"^(\d\d)\.(\d\d)\.(\d{4}) \| (.+?) \| (.+?) \| (-?[\d.]+) \| (\S+)$", re.M)


def model(value, prompt, images, timeout, use=None, job="", rung="basic") -> dict:
    """Stands in for models._generate: reads the text the prompt carries."""
    text = prompt.split("The document's text:\n", 1)[-1]
    if "Kontoauszug" in text:
        rows = [{"booking_date": f"{y}-{m}-{d}", "value_date": None, "amount": float(a), "counterparty": cp,
                 "purpose": p, "reference": ref, "category": CATEGORY.get(p),
                 "tags": ["de:kinder"] if "Kita" in cp else []}
                for d, m, y, cp, p, a, ref in LINE.findall(text)]
        per = re.search(r"Zeitraum (\d\d)\.(\d\d)\.(\d{4}) - (\d\d)\.(\d\d)\.(\d{4})", text)
        bal = {k: float(m[1]) for k, m in (("opening", re.search(r"Anfangssaldo: (-?[\d.]+) EUR", text)),
                                           ("closing", re.search(r"Endsaldo: (-?[\d.]+) EUR", text))) if m}
        return {"kind": "statement", "balances": bal or None,
                "account": {"name": "Girokonto", "institution": "Musterbank AG", "iban": IBAN, "kind": "bank"},
                "period": {"from": f"{per[3]}-{per[2]}-{per[1]}", "to": f"{per[6]}-{per[5]}-{per[4]}"},
                "transactions": rows, "item": None, "confidence": {"kind": 0.99, "amounts": 0.97}}
    if "Depotnummer" in text:
        return broker_reading(text)
    due = re.search(r"zahlbar bis (\d\d)\.(\d\d)\.(\d{4})", text)
    return {"kind": "invoice", "account": None, "period": None, "transactions": [],
            "item": {"date": "2026-11-20", "amount": -89.0, "currency": "EUR",
                     "counterparty": "Handwerker Beispiel GmbH", "category": "housing.services",
                     "tags": ["de:haushaltsnah", "not-a-tag"], "due_on": f"{due[3]}-{due[2]}-{due[1]}",
                     "contract": None},
            "confidence": {"kind": 0.9}}


# --- statement files (hmfin#6): the same invented account as a bank's export ---------------------

def _month(year: int, month: int):
    start = dt.date(year, month, 1)
    end = dt.date(year + (month == 12), month % 12 + 1, 3)
    return start, end, [b for b in bookings(year) if start <= b[0] <= end]


def camt(year: int, month: int) -> bytes:
    """One month as CAMT.053.001.08: the Pty level of v8 names, and a pending entry the bank shows
    but has not booked."""
    start, end, rows = _month(year, month)
    def bal(code, amt):
        return (f"<Bal><Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp><Amt Ccy=\"EUR\">{abs(amt):.2f}</Amt>"
                f"<CdtDbtInd>{'CRDT' if amt >= 0 else 'DBIT'}</CdtDbtInd><Dt><Dt>{start:%Y-%m-%d}</Dt></Dt></Bal>")
    ntry = []
    for d, cp, p, a, ref in rows:
        credit = not a.startswith("-")
        party = "Dbtr" if credit else "Cdtr"
        ntry.append(
            f"<Ntry><Amt Ccy=\"EUR\">{a.lstrip('-')}</Amt><CdtDbtInd>{'CRDT' if credit else 'DBIT'}</CdtDbtInd>"
            f"<Sts><Cd>BOOK</Cd></Sts><BookgDt><Dt>{d:%Y-%m-%d}</Dt></BookgDt><ValDt><Dt>{d:%Y-%m-%d}</Dt></ValDt>"
            f"<NtryDtls><TxDtls><Refs><EndToEndId>{ref}</EndToEndId></Refs><RltdPties><{party}><Pty><Nm>{cp}</Nm>"
            f"</Pty></{party}></RltdPties><RmtInf><Ustrd>{p}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>")
    ntry.append("<Ntry><Amt Ccy=\"EUR\">99.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts><Cd>PDNG</Cd></Sts>"
                f"<BookgDt><Dt>{end:%Y-%m-%d}</Dt></BookgDt></Ntry>")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"><BkToCstmrStmt>'
        f"<GrpHdr><MsgId>M{year}{month:02d}</MsgId></GrpHdr><Stmt><Id>S{month}</Id>"
        f"<FrToDt><FrDtTm>{start}T00:00:00</FrDtTm><ToDtTm>{end}T23:59:59</ToDtTm></FrToDt>"
        f"<Acct><Id><IBAN>{IBAN.replace(' ', '')}</IBAN></Id><Ccy>EUR</Ccy><Svcr><FinInstnId><Nm>Musterbank AG</Nm>"
        "</FinInstnId></Svcr></Acct>"
        + bal("PRCD", balance(year, start, False)) + bal("CLBD", balance(year, end, True))
        + "".join(ntry) + "</Stmt></BkToCstmrStmt></Document>").encode()


def _de(a: Decimal) -> str:
    """1234.5 as a German bank prints it: 1.234,50."""
    s = f"{abs(a):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if a < 0 else "") + s


def mt940(year: int, month: int) -> bytes:
    """One month as MT940, one statement per day with bookings, German ?-subfields."""
    start, end, rows = _month(year, month)
    out, bal = [":20:STARTUMSE", f":25:{IBAN.replace(' ', '')}"], balance(year, start, False)
    def fld(tag, b, d):
        return f":{tag}:{'C' if b >= 0 else 'D'}{d:%y%m%d}EUR{abs(b):.2f}".replace(".", ",")
    days = sorted({r[0] for r in rows})
    for n, d in enumerate(days):
        out += [f":28C:{n + 1}/1", fld("60F" if n == 0 else "60M", bal, d)]
        for _, cp, p, a, ref in [r for r in rows if r[0] == d]:
            amt = Decimal(a)
            out.append(f":61:{d:%y%m%d}{d:%m%d}{'C' if amt >= 0 else 'D'}{abs(amt):.2f}".replace(".", ",") + "NTRFNONREF")
            out.append(f":86:166?00SEPA-UEBERWEISUNG?20EREF+{ref}?21SVWZ+{p}?32{cp[:27]}?33{cp[27:]}")
            bal += amt
        out.append(fld("62F" if d == days[-1] else "62M", bal, d))
    return ("\r\n".join(out) + "\r\n-").encode("cp1252")


def csv_export(year: int, month: int, running: bool = True) -> bytes:
    """One month as a German bank's CSV: a preamble with the IBAN, then newest first, semicolons,
    German numbers, Windows-1252. `running` adds a Saldo column (as ING does); without it the
    amounts are split into Soll and Haben columns (as Deutsche Bank does) and no balance is given."""
    start, end, rows = _month(year, month)
    lines = [f"IBAN;{IBAN}", "Kontoname;Girokonto", "Bank;Musterbank AG", ""]
    bal = balance(year, start, False)
    body = []
    for d, cp, p, a, ref in rows:
        amt = Decimal(a)
        bal += amt
        if running:
            body.append(f"{d:%d.%m.%Y};{d:%d.%m.%Y};{cp};Lastschrift;{p};{_de(bal)};EUR;{_de(amt)};EUR;{ref}")
        else:
            soll, haben = (_de(amt), "") if amt < 0 else ("", _de(amt))
            body.append(f"{d:%d.%m.%Y};{d:%d.%m.%Y};{cp};{p};{ref};{soll};{haben};EUR")
    head = ("Buchung;Valuta;Auftraggeber/Empfänger;Buchungstext;Verwendungszweck;Saldo;Währung;Betrag;Währung;"
            "Kundenreferenz (End-to-End)" if running else
            "Buchungstag;Wert;Begünstigter / Auftraggeber;Verwendungszweck;Kundenreferenz;Soll;Haben;Währung")
    return "\r\n".join(lines + [head] + body[::-1] + ["Kontostand;" + _de(bal) + ";EUR"]).encode("cp1252")


# --- broker documents (hmfin#2): an invented depot and two invented funds -------------------------

def isin(body: str) -> str:
    """An invented ISIN: country ZZ (assigned to no one) and a valid check digit."""
    digits = "".join(str(int(c, 36)) for c in body)
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (1 if i % 2 else 2)
        total += n - 9 if n > 9 else n
    return body + str((10 - total % 10) % 10)


FUND_A, FUND_B = isin("ZZ000000001"), isin("ZZ000000002")
DEPOT = "Depot 0000123"
# (day, kind, isin, name, quantity, amount, fee, tax): one invented year of a depot
TRADES = [("2026-02-10", "buy", FUND_A, "Welt Aktien Fonds", "10", "1000.00", "5.00", "0"),
          ("2026-04-15", "buy", FUND_A, "Welt Aktien Fonds", "5", "550.00", "5.00", "0"),
          ("2026-06-01", "buy", FUND_B, "Anleihen Fonds", "20.5", "1025.00", "0", "0"),
          ("2026-09-20", "sell", FUND_A, "Welt Aktien Fonds", "6", "720.00", "5.00", "10.00"),
          ("2026-11-02", "dividend", FUND_A, "Welt Aktien Fonds", "0", "12.34", "0", "3.25")]
POSITIONS = [("2026-12-31", FUND_A, "Welt Aktien Fonds", "9", "125.50"),
             ("2026-12-31", FUND_B, "Anleihen Fonds", "20.5", "49.80")]


def broker(trades=TRADES, positions=POSITIONS) -> bytes:
    """A broker's yearly statement: its bookings and the holdings at the year's end."""
    lines = ["Beispiel Broker AG  Depotauszug und Umsaetze", f"Depotnummer {DEPOT}"]
    lines += ["TRADE | " + " | ".join(t) for t in trades]
    lines += ["POS | " + " | ".join(p) for p in positions]
    return _pdf(lines)


# An employee share plan's yearly statement: no ISIN printed, the holding listed purchase by purchase.
# (day, quantity, cost basis per unit); two of one day at one price are two plans.
SHARE = "Beispiel Werke Share"
LOTS_2025 = [("2024-03-14", "5.5", "40.00"), ("2025-02-25", "4.209", "50.10"), ("2025-02-25", "2.946", "50.10"),
             ("2025-06-13", "6", "45.00")]
LOTS_2026 = [("2025-02-25", "4.209", "50.10"), ("2025-02-25", "2.946", "50.10"), ("2025-06-13", "2", "45.00"),
             ("2026-01-15", "3", "48.00")]


def plan(year: int, lots, total: str, trades=(), guess: str = "", isin: str = "", bank: str = "Beispiel Broker AG",
         share: str = "", worth: str = "") -> bytes:
    lines = ["Beispiel Plan AG  Plan Holdings Statement", f"Depotnummer {DEPOT}", f"PERIOD {year}-01-01 {year}-12-31"]
    lines += ["TRADE | " + " | ".join(t) for t in trades]
    share = share or SHARE
    lines += [f"BANK {bank}"] + ([f"WORTH {worth}"] if worth else [])
    lines += [f"POS | {year}-12-31 | {isin} | {share} | {total} | 44.00"]
    lines += [f"LOT | {d} | {isin} | {share} | {q} | {c}" for d, q, c in lots]
    return _pdf(lines + ([f"MODEL KNOWS {guess[:6]} {guess[6:]}X"] if guess else []))


def broker_reading(text: str) -> dict:
    trades = [dict(zip(("on_date", "kind", "isin", "name", "quantity", "amount", "fee", "tax"),
                       [c.strip() for c in m.split("|")])) for m in re.findall(r"^TRADE \| (.+)$", text, re.M)]
    positions = [dict(zip(("on_date", "isin", "name", "quantity", "price"), [c.strip() for c in m.split("|")]))
                 for m in re.findall(r"^POS \| (.+)$", text, re.M)]
    lots = [dict(zip(("on_date", "isin", "name", "quantity", "price"), [c.strip() for c in m.split("|")]))
            for m in re.findall(r"^LOT \| (.+)$", text, re.M)]
    if knows := re.search(r"^MODEL KNOWS (\w+) (\w+)X$", text, re.M):
        for row in trades + positions + lots:
            row["isin_guess"] = knows[1] + knows[2]
    bank, worth = (re.search(rf"^{w} (.+)$", text, re.M) for w in ("BANK", "WORTH"))
    per = re.search(r"^PERIOD (\S+) (\S+)$", text, re.M)
    return {"kind": "broker_statement", "account": {"name": DEPOT, "institution": bank[1].strip() if bank else "Beispiel Broker AG", "kind": "depot"},
            "total": worth[1].strip() if worth else None,
            "period": {"from": per[1], "to": per[2]} if per else None, "lots": lots,
            "trades": trades, "positions": positions, "item": None, "confidence": {"kind": 0.95}}
