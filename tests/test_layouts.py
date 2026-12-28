"""Bank PDFs read by code (layouts.py), and what a complete statement does to bookings only a picture showed.
Every text is invented and only shaped as the banks print it."""
import fake
import pytest
from conftest import auth, drain, up
from hmfin import layouts, runtime
from test_ladder import reading  # noqa: F401  the shape of a model's answer
from test_readings import GOV, H, doc, paid, use  # noqa: F401  paid: a gateway counting the calls

DB = "DE33760700240000000100"

ENGLISH = """March 31, 2026
Account statement from 01.03.2026 to 31.03.2026
Account holder: Anna Beispiel
Previous balance as at 28.02.2026IBANofPageStatement
+ 1,000.00EUR DE33 7607 0024 0000 0001 00613
CreditDebitItemValueBooking
date
- 24.00SEPA Lastschrifteinzug von
Musterstudio GmbH
01-03-
2026
02-03-
2026
Payment Reference/E2E-Ref.
Beitrag Maerz 2026
STUDIO-0301-000777
Creditor-ID DE00ZZZ00000000001
Mand-ID M-77
Deutsche Bank AG
Musterberatung
0000000003 / 06500900 / 20260401
\f
CreditDebit ItemValueBooking
date
- 700.00Payment Reference/E2E-Ref.
Musterbank GA NR0001/Musterweg 1/DE 05-03-2026 Auszahlung 700,00 EUR
05-03-
2026
05-03-
2026
- 12.50Kartenzahlung
Payment Reference/E2E-Ref.
06-03-
2026
06-03-
2026
REWE SAGT DANKE. 00000001//Musterstadt/DE 05-03-2026
+ 2,100.00SEPA Überweisung von
Arbeitgeber GmbH
30-03-
2026
30-03-
2026
Payment Reference/E2E-Ref.
Lohn/Gehalt 202603
New balance
+ 2,363.50EUR
Account number
0000001 00
"""
OLD = """2. Januar 2018
Kontoauszug vom 30.12.2017 bis 31.01.2018
Kontoinhaber: Anna Beispiel
Alter Saldo per 29.12.2017BIC (SWIFT)IBANSeiteAuszug
+ 1.055,50EURDEUTDEDB760DE33 7607 0024 0000 0001 001/63
HabenSollVorgangValutaBuchung
- 55,50SEPA Lastschrifteinzug von
Musterverkehr
31.12.02.01.
Verwendungszweck/ Kundenreferenz
ABONNEMENT 1
BIC (SWIFT)IBANSeiteAuszug
DEUTDEDB760DE33 7607 0024 0000 0001 002/63
0000000003 / 06500900 / 20180201
Neuer Saldo
+ 1.000,00EUR
"""
ING = """Girokonto Nummer 1234567890
Kontoauszug August 2026
Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
03.08.2026 Lastschrift REWE Markt GmbH -20,50
03.08.2026 REWE SAGT DANKE. 1//Musterstadt/DE
Mandat: 700001
Referenz: 90000000000000000000000001
04.08.2026 Gutschrift VISA MUSTERSHOP 8,001
30.07.2026 NR XXXX 0001 GUTSCHRIFTSBELEG 30.07 8.00
34GKKA1234567890_T
Datum 31.08.2026
Alter Saldo 1.000,00 Euro
Neuer Saldo 1.487,50 Euro
IBAN DE70 5001 0517 1234 5678 90
\f
Buchung Buchung / Verwendungszweck Betrag (EUR)
Valuta
17.08.2026 Gutschrift Finanzamt Musterstadt 500,00
17.08.2026 Einkommensteuer 2025 500,00
Referenz: BY:c1
"""


def rows(raw):
    return [(r["booking_date"], r["value_date"], r["amount"], r["counterparty"]) for r in raw["transactions"]]


def test_deutsche_bank_in_english():
    raw = layouts.parse(ENGLISH)
    assert raw["account"]["iban"] == DB and raw["account"]["holder"] == "Anna Beispiel"
    assert raw["period"] == {"from": "2026-03-01", "to": "2026-03-31"}
    assert raw["balances"] == {"opening": "1000.00", "closing": "2363.50"}
    assert rows(raw) == [   # the value date stands before the booking date; the letterhead belongs to no booking
        ("2026-03-02", "2026-03-01", "-24.00", "Musterstudio GmbH"),
        ("2026-03-05", "2026-03-05", "-700.00", "Musterbank GA NR0001"),
        ("2026-03-06", "2026-03-06", "-12.50", "REWE SAGT DANKE. 00000001"),
        ("2026-03-30", "2026-03-30", "2100.00", "Arbeitgeber GmbH")]
    first = raw["transactions"][0]
    assert first["purpose"] == "Beitrag Maerz 2026 STUDIO-0301-000777" and first["reference"] == "STUDIO-0301-000777"


def test_a_day_without_a_year_gets_the_statement_s():
    raw = layouts.parse(OLD)
    assert rows(raw) == [("2018-01-02", "2017-12-31", "-55.50", "Musterverkehr")] and raw["balances"]["closing"] == "1000.00"
    us = ENGLISH.replace("01-03-\n2026\n02-03-\n2026", "03/0103/02").replace("05-03-\n2026\n05-03-\n2026", "03/05\n2026\n03/05\n2026")
    assert rows(layouts.parse(us)) == rows(layouts.parse(ENGLISH))


def test_ing():
    raw = layouts.parse(ING)
    assert raw["account"]["iban"] == "DE70500105171234567890" and raw["period"] == {"from": "2026-08-01", "to": "2026-08-31"}
    assert rows(raw) == [   # a footnote digit is no cent, and a text line ending in an amount is no booking
        ("2026-08-03", "2026-08-03", "-20.50", "REWE Markt GmbH"),
        ("2026-08-04", "2026-07-30", "8.00", "MUSTERSHOP"),
        ("2026-08-17", "2026-08-17", "500.00", "Finanzamt Musterstadt")]


@pytest.mark.parametrize("text", ["", "Musterbank AG Kontoauszug", ENGLISH.replace("2,363.50", "2,363.51"),
                                  ENGLISH.replace("New balance", "Balance"), ENGLISH.replace("30-03-\n2026\n30-03-\n2026", "soon"),
                                  ING.replace("Datum 31.08.2026", "")])
def test_what_does_not_add_up_or_look_so_is_left_to_a_model(text):
    assert layouts.parse(text) is None


def pdf(text):
    from fpdf import FPDF
    out = FPDF()
    out.set_font("Helvetica", size=8)
    for part in text.split("\f\n"):
        out.add_page()
        for line in part.splitlines():
            out.cell(0, 4, line, new_x="LMARGIN", new_y="NEXT")
    return bytes(out.output())


def txns(client):
    got = client.get("/api/transactions?limit=2000", headers=H).json()["transactions"]
    return sorted((t["booking_date"], t["amount"], t["counterparty"]) for t in got)


PAYSLIP = """Lfd.Nr. 7
Siemens AG HRS4You
Entgeltnachweis für                      Oktober 2026            Lfd.Nr.:    7       Seite:      1
Siemens Beispiel GmbH, Musterstr. 1, 00000 Musterstadt                                Währung:  EUR
Abrechnungsdaten für September 2026
Gesamtbrutto (EBV):                                                    10,00
Summe gesetzliche Abzüge Steuer:                                        1,00-
/55E Gesetzl. Netto (EBV)                                               9,00
Abrechnungsdaten für Oktober 2026
Gesamtbrutto (EBV):                                                 3.000,00
Summe gesetzliche Abzüge Steuer:                                      500,00-
Summe gesetzliche Abzüge Sozialversicherung:                          300,00-
/55E Gesetzl. Netto (EBV)                                           2.200,00
Überweisung an IBAN: DE00****************** Musterbank (Mustersta2.150,00
"""


def test_payslip():
    raw = layouts.parse(PAYSLIP)
    assert raw["item"] == {"date": "2026-10-31", "amount": "2150.00", "currency": "EUR",
                           "counterparty": "Siemens Beispiel GmbH", "category": None, "tags": []}
    assert raw["payslip"] == {"gross": "3010.00", "tax": "501.00", "social": "300.00"}
    assert layouts.parse(PAYSLIP.replace("Oktober", "Dezember"))["item"]["date"] == "2026-12-31"
    for text in (PAYSLIP.replace("2.200,00", "2.200,01"), PAYSLIP.replace("Überweisung", "Bar"), PAYSLIP.replace("Oktober", "Herbst")):
        assert layouts.parse(text) is None


def test_a_payslip_accepts_itself(client, paid):  # noqa: F811
    use(client, "agent")
    up(client, pdf(PAYSLIP), "lohn.pdf")
    drain(client)
    d = doc(client)
    assert (d["kind"], d["state"], d["amount"], d["proposal"]["model"]) == ("payslip", "accepted", 215000, "file:pdf") and paid.calls == 0


def test_no_model_and_no_agent_reads_it(client, paid):  # noqa: F811
    for who in ("agent", "model"):   # whoever reads the others
        use(client, who)
    up(client, pdf(ENGLISH), "maerz.pdf")
    assert client.get("/api/hm/readings", headers=GOV).json()["items"] == []
    assert drain(client) == 1 and paid.calls == 0
    d = doc(client)
    assert d["state"] == "accepted" and d["proposal"]["model"] == "file:pdf"
    got = {t["counterparty"]: t["category"] for t in client.get("/api/transactions", headers=H).json()["transactions"]}
    assert got["Arbeitgeber GmbH"] == "income.salary" and got["REWE SAGT DANKE. 00000001"] == "living.groceries"
    assert client.app.state.conn.execute("SELECT holder FROM fin_account").fetchone()[0] == "Anna Beispiel"


def test_handed_in_it_leaves_nothing_to_read(client, paid):  # noqa: F811
    r = client.post("/api/hm/readings/hand?name=m.pdf&person=anna", content=pdf(ENGLISH),
                    headers={**GOV, "Content-Type": "application/pdf"})
    assert r.status_code == 201 and "lease" not in r.json()
    drain(client)
    assert doc(client)["state"] == "accepted" and paid.calls == 0


def test_a_person_s_read_again_gives_it_to_the_model(client, paid, monkeypatch):  # noqa: F811
    from hmfin import models, store
    use(client, "model")
    conn, asked = client.app.state.conn, []

    def extract(*a, **k):
        asked.append(k.get("job"))
        raise models.Unavailable("not today")
    monkeypatch.setattr(models, "extract", extract)
    up(client, pdf(ENGLISH), "a.pdf")
    drain(client)
    assert asked == []
    conn.execute("UPDATE document SET state = 'proposed'")
    conn.execute("UPDATE proposal SET state = 'open'")
    store.read_again(conn, 1)
    drain(client)
    assert len(asked) == 1


def shown(client, data, monkeypatch, balances=(None, None), name="x"):
    """A document read as `data` rows [(day, amount, payee)] by the model, and accepted by a person."""
    from hmfin import models, store
    raw = {"kind": "statement", "account": {"iban": DB, "kind": "bank"},
           "period": {"from": data[0][0], "to": data[-1][0]}, "balances": dict(zip(("opening", "closing"), balances)),
           "transactions": [{"booking_date": d, "amount": a, "counterparty": who, "category": cat}
                            for d, a, who, cat in data], "confidence": {}}
    monkeypatch.setattr(models, "extract", lambda *a, **k: raw)
    up(client, fake._pdf(["Bild von Umsaetzen", name] + ["Text " * 12] * 3), f"{name}.pdf")
    drain(client)
    conn = client.app.state.conn
    return store.accept(conn, "anna", conn.execute("SELECT id FROM proposal ORDER BY id DESC").fetchone()[0])


PICTURE = [("2026-03-03", "-24.00", "Musterstudio", "education"), ("2026-03-06", "-12.50", "REWE", None),
           ("2026-03-06", "-12.50", "REWE SAGT DANKE", None), ("2026-03-20", "-9.00", "Vorgemerkt", None)]


def test_a_statement_replaces_what_pictures_showed(client, paid, monkeypatch):  # noqa: F811
    use(client, "model")
    assert shown(client, PICTURE, monkeypatch)["stored"] == 4
    monkeypatch.undo()
    up(client, pdf(ENGLISH), "maerz.pdf")
    drain(client)
    want = sorted((r[0], round(float(r[2]) * 100), r[3]) for r in rows(layouts.parse(ENGLISH)))
    assert txns(client) == want   # the row read twice and the one that was never booked are gone
    kept = client.app.state.conn.execute("SELECT category, reference FROM txn WHERE amount_cents = -2400").fetchone()
    assert tuple(kept) == ("education", "STUDIO-0301-000777")   # its category stays
    said = client.app.state.conn.execute("SELECT checks FROM proposal WHERE document_id = 2").fetchone()[0]
    assert "2 bookings that only a picture showed" in said


def test_a_picture_after_the_statement_adds_nothing_in_its_days(client, paid, monkeypatch):  # noqa: F811
    use(client, "model")
    up(client, pdf(ENGLISH), "maerz.pdf")
    drain(client)
    was = txns(client)
    assert shown(client, [*PICTURE, ("2026-04-02", "-5.00", "Kiosk", None)], monkeypatch)["stored"] == 1
    assert [t for t in txns(client) if t not in was] == [("2026-04-02", -500, "Kiosk")]
    # and a second picture of the same day is the same booking, under a longer name of the payee
    assert shown(client, [("2026-04-02", "-5.00", "Kiosk am Markt", None)], monkeypatch, name="y")["stored"] == 0
    assert shown(client, [("2026-04-02", "-5.00", "Bäcker", None)], monkeypatch, name="z")["stored"] == 1


def test_one_statement_as_two_files_is_booked_once(client, paid, monkeypatch):  # noqa: F811
    use(client, "model")
    up(client, pdf(ENGLISH), "a.pdf")
    drain(client)
    was = txns(client)
    up(client, pdf(ENGLISH.replace("Musterberatung", "Andere Beratung")), "b.pdf")
    drain(client)
    assert doc(client, 2)["state"] == "accepted" and txns(client) == was


def test_the_payee_s_own_history_names_the_category(client, paid, monkeypatch):  # noqa: F811
    use(client, "model")
    shown(client, [("2026-02-02", "-24.00", "Musterstudio GmbH", "education")], monkeypatch)
    monkeypatch.undo()
    up(client, pdf(ENGLISH), "maerz.pdf")
    drain(client)
    assert client.app.state.conn.execute("SELECT category FROM txn WHERE booking_date = '2026-03-02'").fetchone()[0] == "education"
