"""docs/development.md, "Tests": a year of statements and an invoice through ingest, read, accept."""
import datetime as dt
import hashlib

import fake
import pytest
from conftest import auth, drain, up

from hmfin import models, store


def test_a_year_of_statements_stores_each_transaction_once(modelled):
    """docs/development.md, "Tests", with design C: the statements pass their checks and accept
    themselves; nobody presses anything."""
    c = modelled
    for m in range(1, 13):
        r = up(c, fake.statement(2026, m), f"auszug-{m:02d}.pdf", hint="statement")
        assert r.status_code == 201, r.text
        assert r.json()["from"]["uri"] == f"hm://hmfin/document/{m}"
    r = up(c, fake.invoice(dt.date.today() + dt.timedelta(days=5)), "rechnung.pdf", hint="invoice")
    assert r.status_code == 201
    assert drain(c) == 13

    docs = c.get("/api/documents", headers=auth("ben")).json()["documents"]
    assert {d["state"] for d in docs} == {"accepted"}
    assert {d["accepted_by"] for d in docs} == {"auto"}
    assert len({d["batch"] for d in docs}) == 1          # one person, one sitting: one batch
    assert len([d for d in docs if d["kind"] == "statement"]) == 12
    assert all(d["proposal"]["model"] == "ollama/qwen2.5:7b-instruct" for d in docs)

    total = len(fake.bookings(2026))
    overlap = sum(1 for b in fake.bookings(2026) if b[0].day <= 3 and dt.date(2026, 1, 3) < b[0] < dt.date(2027, 1, 1))
    txns = c.get("/api/transactions?limit=1000", headers=auth("anna")).json()["transactions"]
    assert len(txns) == total
    assert len({t["id"] for t in txns}) == total
    assert sum(1 for t in txns if len(t["documents"]) > 1) == overlap > 0   # the overlapping days, read twice, stored once
    kita = [t for t in txns if t["counterparty"] == "Kita Sonnenschein"]
    assert kita and all(t["tags"] == ["de:kinder"] for t in kita)
    assert all(t["accepted_by"] == "auto" for t in txns)

    # The invoice: its due date waits as a reminder; the unknown tag was dropped.
    inv = c.get("/api/documents/13", headers=auth("anna")).json()
    assert inv["state"] == "accepted" and inv["amount"] == -8900 and inv["proposal"]["data"]["item"]["tags"] == ["de:haushaltsnah"]
    badge = c.get("/api/hm/badge", headers=auth("anna")).json()["items"]
    assert len(badge) == 1 and badge[0].startswith("reminder:")
    rid = int(badge[0].split(":")[1])
    assert c.post(f"/api/reminders/{rid}/done", headers=auth("anna"), json={}).status_code == 200
    assert c.get("/api/hm/badge", headers=auth("anna")).json() == {"items": []}

    # Undo one statement: transactions only it held go, the overlap another statement holds stays.
    jan = [t for t in txns if t["documents"] == [1]]
    shared = [t for t in txns if 1 in t["documents"] and len(t["documents"]) > 1]
    assert c.delete("/api/hm/resolve?uri=hm://hmfin/document/1", headers=auth("anna")).status_code == 204
    left = c.get("/api/transactions?limit=1000", headers=auth("anna")).json()["transactions"]
    assert len(left) == total - len(jan)
    assert {t["id"] for t in shared} <= {t["id"] for t in left}


def test_a_batch_is_accepted_by_hand_when_nothing_accepts_itself(modelled, monkeypatch):
    monkeypatch.setattr(store, "auto_accept", lambda *a, **k: False)
    c = modelled
    for m in (1, 2, 3):
        up(c, fake.statement(2026, m), f"auszug-{m:02d}.pdf", hint="statement")
    drain(c)
    docs = c.get("/api/documents", headers=auth("ben")).json()["documents"]
    assert {d["state"] for d in docs} == {"proposed"}
    assert len(c.get("/api/hm/badge", headers=auth("ben")).json()["items"]) == 3
    out = c.post(f"/api/batches/{docs[0]['batch']}/accept", headers=auth("ben"), json={}).json()
    assert len(out["accepted"]) == 3 and out["left"] == []
    assert out["already"] == 6                           # Feb and Mar open on days Jan and Feb already booked
    assert all(t["accepted_by"] == "ben" for t in
               c.get("/api/transactions?limit=1000", headers=auth("ben")).json()["transactions"])


def test_backend_none_stores_and_leaves_the_proposal_empty(client):
    r = up(client, fake.statement(2026, 3), "auszug.pdf", hint="statement")
    assert r.status_code == 201
    drain(client)
    d = client.get("/api/documents/1", headers=auth("anna")).json()
    assert d["state"] == "proposed" and d["proposal"]["model"] is None
    assert d["proposal"]["data"]["kind"] == "statement" and d["proposal"]["data"]["transactions"] == []
    # Accepting the empty statement as it stands is refused; filled by hand it is accepted.
    pid = d["proposal"]["id"]
    assert client.post(f"/api/proposals/{pid}/accept", headers=auth("anna"), json={}).status_code == 400
    data = {"kind": "statement", "account": {"name": "Girokonto", "iban": fake.IBAN},
            "transactions": [{"booking_date": "2026-03-02", "amount": "-12.5", "counterparty": "Kiosk"}]}
    r = client.post(f"/api/proposals/{pid}/accept", headers=auth("anna"), json={"data": data})
    assert r.status_code == 200 and r.json()["stored"] == 1
    t = client.get("/api/transactions", headers=auth("anna")).json()["transactions"][0]
    assert t["amount"] == -1250 and t["booking_date"] == "2026-03-02"


def test_duplicate_upload_names_the_held_document(client):
    data = fake.invoice(dt.date(2026, 12, 1))
    assert up(client, data, "a.pdf").status_code == 201
    r = up(client, data, "b.pdf", sub="ben")
    assert r.status_code == 200 and r.json()["duplicate"] is True
    assert r.json()["from"]["uri"] == "hm://hmfin/document/1"


def test_undo_the_newest_then_ingest_again_gives_a_new_uri(client):
    """spec.md §11: an id that is a uri needs AUTOINCREMENT."""
    a = up(client, fake.invoice(dt.date(2026, 12, 1)), "a.pdf").json()["from"]["uri"]
    assert client.delete(f"/api/hm/resolve?uri={a}", headers=auth("anna")).status_code == 204
    b = up(client, fake.invoice(dt.date(2026, 12, 2)), "b.pdf").json()["from"]["uri"]
    assert a != b


def test_ingest_refusals(client):
    data = fake.invoice(dt.date(2026, 12, 1))
    assert up(client, data, "a.pdf", hint="photo").status_code == 400
    assert up(client, b"\x00\x01 not text \xff", "a.txt", mime="text/plain").status_code == 415
    r = client.post("/api/hm/ingest", headers=auth("anna"), files={"file": ("a.pdf", data, "application/pdf")},
                    data={"sha256": "0" * 64})
    assert r.status_code == 400
    r = client.post("/api/hm/ingest", headers=auth("anna"), files={"file": ("a.pdf", data, "application/pdf")},
                    data={"sha256": hashlib.sha256(data).hexdigest()})
    assert r.status_code == 201
    # octet-stream is decided by the bytes
    assert up(client, fake.invoice(dt.date(2026, 12, 9)), "x", mime="application/octet-stream").status_code == 201


def test_a_failed_reading_waits_to_be_filled_by_hand(modelled, monkeypatch):
    def broken(*a, **k):
        raise models.Unavailable("ollama/qwen did not answer: timed out")
    monkeypatch.setattr(models, "_generate", broken)
    up(modelled, fake.invoice(dt.date(2026, 12, 1)), "a.pdf")
    drain(modelled)
    d = modelled.get("/api/documents/1", headers=auth("anna")).json()
    assert d["state"] == "failed" and "did not answer" in d["error"]
    assert modelled.get("/api/hm/badge", headers=auth("anna")).json()["items"] == [f"proposal:{d['proposal']['id']}"]


def _long(lines_per_page: int, pages: int, head: str) -> bytes:
    """`pages` pages of numbered bookings, `head` on the first page and the closing on the last."""
    from fpdf import FPDF
    pdf = FPDF()
    pdf.set_font("Helvetica", size=8)
    n = 0
    for p in range(pages):
        pdf.add_page()
        if p == 0:
            pdf.cell(0, 4, head, new_x="LMARGIN", new_y="NEXT")
            pdf.cell(0, 4, "Anfangssaldo: 1000.00 EUR", new_x="LMARGIN", new_y="NEXT")
        for _ in range(lines_per_page):
            n += 1
            pdf.cell(0, 4, f"Buchung {n:03d} | Beispiel Empfaenger {n} | Verwendungszweck Rechnung {n} | -1.00",
                     new_x="LMARGIN", new_y="NEXT")
        if p == pages - 1:
            pdf.cell(0, 4, f"Endsaldo: {1000 - n}.00 EUR", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


def test_a_long_statement_is_read_in_runs_of_whole_pages(modelled, monkeypatch):
    import re
    from hmfin import reader
    calls = []

    def runs(value, prompt, images, use=None, job="", rung="basic"):
        text = prompt.split("The document's text:\n", 1)[1]
        calls.append((re.search(r"These are pages (\d+) to (\d+) of (\d+)", prompt).groups(), len(text)))
        bal = {k: (float(m[1]) if m else None) for k, m in (("opening", re.search(r"Anfangssaldo: ([\d.]+)", text)),
                                                           ("closing", re.search(r"Endsaldo: ([\d.]+)", text)))}
        return {"kind": "statement" if "Kontoauszug" in text or len(calls) > 1 else "invoice",
                "balances": bal, "period": {"from": "2026-11-01", "to": None} if len(calls) == 1 else None,
                "transactions": [{"booking_date": "2026-11-02", "amount": -1, "reference": r}
                                 for r in re.findall(r"Buchung (\d+)", text)],
                "confidence": {"amounts": 0.9 if len(calls) == 1 else 0.6}}
    monkeypatch.setattr(models, "_generate", runs)
    up(modelled, _long(40, 6, "Kontoauszug Girokonto"), "long.pdf", hint="statement")
    drain(modelled)
    assert len(calls) > 2 and all(n <= reader.PART_CHARS for _, n in calls)
    assert [c[0][0] for c in calls][0] == "1" and calls[-1][0][1] == calls[-1][0][2] == "6"
    data = modelled.get("/api/documents/1", headers=auth("anna")).json()["proposal"]["data"]
    assert [t["reference"] for t in data["transactions"]] == [f"{n:03d}" for n in range(1, 241)]
    assert data["balances"] == {"opening": "1000.00", "closing": "760.00"}
    # anything but a statement is read from its first pages alone
    calls.clear()
    up(modelled, _long(40, 6, "Rechnung"), "long-invoice.pdf")
    drain(modelled)
    assert len(calls) == 1


def test_a_scan_goes_to_vision_extract(modelled, monkeypatch):
    seen = {}

    def look(value, prompt, images, use=None, job="", rung="basic"):
        seen["images"] = images
        return {"kind": "invoice", "item": {"amount": -5, "due_on": "2026-12-01"}}
    monkeypatch.setattr(models, "_generate", look)
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buf, "PNG")
    assert up(modelled, buf.getvalue(), "scan.png", mime="image/png").status_code == 201
    drain(modelled)
    assert seen["images"] and seen["images"][0].startswith(b"\x89PNG")
    # A PDF with no text layer is rendered too.
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()
    seen.clear()
    up(modelled, bytes(pdf.output()), "blank.pdf")
    drain(modelled)
    assert seen["images"] and seen["images"][0].startswith(b"\x89PNG")


def test_search_matches_never_guesses(modelled):
    up(modelled, fake.statement(2026, 1), "jan.pdf")
    drain(modelled)
    modelled.post("/api/batches/1/accept", headers=auth("anna"), json={})
    r = modelled.get("/api/hm/search?q=Kita", headers=auth("anna")).json()
    assert r["rows"] and all("Kita" in x["from"]["label"] for x in r["rows"])
    assert modelled.get("/api/hm/search?q=zzzzqqq", headers=auth("anna")).json()["rows"] == []
    assert modelled.get("/api/hm/search?q=", headers=auth("anna")).status_code == 400
    uri = r["rows"][0]["from"]["uri"]
    res = modelled.get(f"/api/hm/resolve?uri={uri}", headers=auth("anna")).json()
    assert res["kind"] == "txn" and res["url"].startswith("transactions/")


def test_contract_reminders_from_notice_period(modelled, monkeypatch):
    end = dt.date.today() + dt.timedelta(days=40)
    monkeypatch.setattr(models, "_generate", lambda *a, **k: {
        "kind": "contract", "item": {"counterparty": "Mobilfunk Beispiel", "contract":
                                     {"kind": "subscription", "end_on": end.isoformat(), "notice_days": 30}}})
    up(modelled, fake.invoice(dt.date(2026, 12, 1)), "vertrag.pdf")
    drain(modelled)
    pid = modelled.get("/api/documents/1", headers=auth("anna")).json()["proposal"]["id"]
    modelled.post(f"/api/proposals/{pid}/accept", headers=auth("anna"), json={})
    rem = modelled.get("/api/reminders", headers=auth("anna")).json()["reminders"]
    assert [r["kind"] for r in rem] == ["notice"]        # the end itself is past remind_days
    assert rem[0]["on_date"] == (end - dt.timedelta(days=30)).isoformat()


def test_a_cloud_model_reads_a_long_statement_in_one_call(monkeypatch):
    calls = []

    def gen(value, prompt, images, use=None, job="", rung="basic"):
        calls.append(value["backend"])
        return {"kind": "statement", "transactions": []}
    monkeypatch.setattr(models, "_generate", gen)
    monkeypatch.setattr(models, "prompt", lambda *a, **k: "p")
    text = "\n\f\n".join("x" * 1900 for _ in range(10))
    models.extract({"backend": "anthropic", "model": "m"}, None, None, text=text)
    assert calls == ["anthropic"]
    calls.clear()
    models.extract({"backend": "ollama", "model": "m"}, None, None, text=text)
    assert len(calls) > 1


def test_a_statement_whose_text_holds_no_bookings_is_looked_at(modelled, monkeypatch):
    """A bank that draws its bookings under a text layer of letterhead: the text reading finds a
    statement and nothing in it, so the pages go to vision.extract and that reading stands."""
    seen = []

    def read(value, prompt, images, use=None, job="", rung="basic"):
        seen.append("images" if images else "text")
        if not images:
            return {"kind": "statement", "account": {"institution": "Musterbank AG"}, "transactions": []}
        return {"kind": "statement", "account": {"institution": "Musterbank AG", "bank_code": "12345678",
                                                 "number": "9012345678"},
                "balances": {"opening": 10, "closing": 10}, "transactions": []}
    monkeypatch.setattr(models, "_generate", read)
    up(modelled, fake._pdf(["Musterbank AG  Kontoauszug", "Ihre Bank fuer alle Faelle " * 4]), "drawn.pdf")
    drain(modelled)
    assert seen == ["text", "images"]
    d = modelled.get("/api/documents", headers=auth("ben")).json()["documents"][0]
    assert d["proposal"]["data"]["account"]["iban"] == fake.IBAN.replace(" ", "")


def test_an_iban_is_checked_and_derived(client):
    from hmfin import proposal
    iban = fake.IBAN.replace(" ", "")
    assert proposal.iban_ok(iban) and not proposal.iban_ok(iban[:-1] + "9")
    assert proposal.german_iban("1234 5678", "9012345678") == iban
    assert proposal.german_iban("123", "1") is None
    raw = {"kind": "statement", "account": {"iban": iban[:-1] + "9", "bank_code": "12345678", "number": "9012345678"}}
    plug = store.plugin(client.app.state.conn)
    assert proposal.normalise(raw, plug, "statement")["account"]["iban"] == iban


SHARED = ("Rechnung Nr. 4711\nHandwerker Beispiel GmbH\nReparatur Heizung 89,00 EUR\n"
          "zahlbar bis 15.12.2026\nRaten: 3 \u00d7 29,67 EUR\n").encode()


def test_shared_plain_text_is_read_as_a_document(modelled):
    """hmfin#69: selected text shared from a phone (one UTF-8 Shared text.txt, text/plain) is a
    document read by text.extract; its original downloads as sent, a repeat is the duplicate, and
    an MT940 file declared the same way is still parsed as a statement."""
    r = up(modelled, SHARED, "Shared text.txt", mime="text/plain", hint="invoice")
    assert r.status_code == 201, r.text
    assert up(modelled, SHARED, "Shared text.txt", mime="text/plain", hint="invoice").json()["duplicate"] is True
    drain(modelled)
    d = modelled.get("/api/documents", headers=auth("anna")).json()["documents"][0]
    assert d["mime"] == "text/plain" and d["state"] != "failed", d
    f = modelled.get(f"/api/documents/{d['id']}/file", headers=auth("anna"))
    assert f.status_code == 200 and f.content == SHARED
    assert up(modelled, fake.mt940(2026, 5), "umsaetze.sta", mime="text/plain").status_code == 201
    drain(modelled)
    sta = modelled.get("/api/documents", headers=auth("anna")).json()["documents"]
    assert any(x["filename"] == "umsaetze.sta" and x["state"] != "failed" for x in sta)
