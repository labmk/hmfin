"""Statement files (hmfin#6): CAMT.053, MT940 and CSV, parsed without a model, through the same
checks, auto-accept and duplicate rule as a PDF statement. Every file is invented (fake.py)."""
import datetime as dt

import fake
from conftest import auth, drain, up

from hmfin import statements

H = auth("anna")


def txns(c):
    return c.get("/api/transactions?limit=2000", headers=H).json()["transactions"]


def docs(c):
    return c.get("/api/documents", headers=H).json()["documents"]


def year_total():
    return len(fake.bookings(2026))


def test_a_year_of_camt_files_accepts_itself_without_any_model(client):
    """Backend `none`: a PDF would wait for a person, a CAMT file does not."""
    for m in range(1, 13):
        r = up(client, fake.camt(2026, m), f"camt-{m:02d}.xml", mime="text/xml")
        assert r.status_code == 201, r.text
    assert drain(client) == 12
    d = docs(client)
    assert {x["state"] for x in d} == {"accepted"} and {x["accepted_by"] for x in d} == {"auto"}
    assert {x["proposal"]["model"] for x in d} == {"file:camt.053"}
    rows = txns(client)
    assert len(rows) == year_total()   # the overlapping days stored once, the pending entry never
    kita = next(t for t in rows if t["counterparty"] == "Kita Sonnenschein")
    assert kita["amount"] == -21000 and kita["purpose"] == "Beitrag" and kita["reference"].startswith("E2E")
    assert client.get("/api/documents/1/file", headers=H).headers["content-type"].startswith("application/xml")


def test_the_camt_file_and_the_pdf_of_one_month_store_each_booking_once(modelled):
    c = modelled
    up(c, fake.camt(2026, 3), "maerz.xml", mime="application/xml")
    up(c, fake.statement(2026, 3), "maerz.pdf", hint="statement")
    assert drain(c) == 2
    rows = txns(c)
    assert len(rows) == len(fake._month(2026, 3)[2])
    assert all(len(t["documents"]) == 2 for t in rows)


def test_mt940_with_german_subfields(client):
    r = up(client, fake.mt940(2026, 5), "umsaetze.sta", mime="application/octet-stream")
    assert r.status_code == 201
    drain(client)
    d = docs(client)[0]
    assert d["state"] == "accepted" and d["proposal"]["model"] == "file:mt940"
    rows = txns(client)
    assert len(rows) == len(fake._month(2026, 5)[2])
    salary = next(t for t in rows if t["purpose"] == "Gehalt")
    assert salary["amount"] == 312055 and salary["counterparty"] == "Arbeitgeber GmbH" and salary["booking_date"] == "2026-05-27"


def test_a_csv_with_a_running_balance_accepts_itself(client):
    """Newest first, Windows-1252, German numbers, a preamble with the IBAN, sent as Excel."""
    r = up(client, fake.csv_export(2026, 7), "umsaetze.csv", mime="application/vnd.ms-excel")
    assert r.status_code == 201, r.text
    drain(client)
    d = docs(client)[0]
    assert d["state"] == "accepted", d["checks"]
    assert d["proposal"]["data"]["account"]["iban"] == fake.IBAN.replace(" ", "")
    start, end, rows = fake._month(2026, 7)
    assert d["proposal"]["data"]["balances"]["opening"] == str(fake.balance(2026, start, False))
    assert len(txns(client)) == len(rows)
    assert {t["counterparty"] for t in txns(client)} >= {"Bäckerei Korn", "Stadtwerke Musterstadt"}


def test_a_csv_without_balances_waits_for_a_person_with_the_reason(client):
    up(client, fake.csv_export(2026, 7, running=False), "export.csv", mime="text/csv")
    drain(client)
    d = docs(client)[0]
    assert d["state"] == "proposed"
    failed = {x["name"] for x in d["checks"] if not x["ok"]}
    assert failed == {"balance"}
    data = d["proposal"]["data"]
    assert len(data["transactions"]) == len(fake._month(2026, 7)[2])
    assert {r["amount"] for r in data["transactions"]} >= {"-850.00", "3120.55"}
    r = client.post(f"/api/proposals/{d['proposal']['id']}/accept", headers=H, json={})
    assert r.status_code == 200, r.text
    assert len(txns(client)) == len(data["transactions"])


def test_the_previous_csv_month_continues_into_the_next_camt(client):
    """The CSV's derived closing is the CAMT's opening: the continuity check passes across formats."""
    up(client, fake.csv_export(2026, 1), "jan.csv", mime="text/csv")
    up(client, fake.camt(2026, 2), "feb.xml", mime="application/xml")
    drain(client)
    assert [x["state"] for x in docs(client)] == ["accepted", "accepted"]


def test_refusals_and_downloads(client):
    assert up(client, b"\x00\x01 not text \xff", "a.txt", mime="text/plain").status_code == 415
    assert up(client, b"a;b;c\n1;2;3\n", "a.csv", mime="text/csv").status_code == 415
    evil = (b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY x "y">]>'
            b'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt/></Document>')
    assert up(client, evil, "evil.xml", mime="application/xml").status_code == 201
    drain(client)
    bad = docs(client)[0]
    assert bad["state"] == "failed" and "DOCTYPE" in bad["error"]
    up(client, fake.csv_export(2026, 2), "feb.csv", mime="text/csv")
    drain(client)
    f = client.get("/api/documents/2/file", headers=H)
    assert f.headers["content-disposition"].startswith("attachment") and f.headers["content-security-policy"] == "sandbox"
    assert f.headers["x-content-type-options"] == "nosniff"


def test_references_that_say_none_are_no_reference():
    assert statements._ref("NOTPROVIDED", "M-42") == "M-42"
    assert statements._ref("nonref", "") is None
    assert statements.detect(fake.invoice(dt.date(2026, 1, 1))) is None
