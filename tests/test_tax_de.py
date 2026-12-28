"""Tax return preparation (hmfin#1), Germany: an invented year, its tagged items per section,
totals against figures computed by hand, every line linked to its document."""
import re

import fake
from conftest import auth, drain, up

H = auth("anna")


def put(c, kind, iid, section, on=True):
    r = c.put("/api/tax/items", headers=H, json={"kind": kind, "id": iid, "section": section, "on": on})
    assert r.status_code == 204, r.text


def txn(c, day, amount, cp, category=None):
    return c.conn.execute(
        "INSERT INTO txn (account_id, booking_date, amount_cents, counterparty, category, dedup_key, accepted_by, "
        "created_at) VALUES (1, ?, ?, ?, ?, ?, 'anna', 0)", (day, amount, cp, category, f"t|{day}|{amount}|{cp}")).lastrowid


def year(modelled):
    c = modelled
    for m in range(1, 13):
        up(c, fake.camt(2026, m), f"{m}.xml", mime="application/xml")
    up(c, fake.invoice(fake.dt.date(2026, 12, 15)), "rechnung.pdf", hint="invoice")   # -89.00, 2026-11-20, de:haushaltsnah
    assert drain(c) == 13
    rows = c.get("/api/transactions?limit=2000", headers=H).json()["transactions"]
    for t in rows:
        if t["counterparty"] == "Kita Sonnenschein":
            put(c, "txn", t["id"], "kinder")
    put(c, "txn", txn(c, "2026-03-18", 25500, "Familienkasse"), "kinder")         # child benefit: received, not a refund
    put(c, "txn", txn(c, "2026-11-25", -8900, "Handwerker Beispiel GmbH"), "haushaltsnah")   # the invoice paid
    put(c, "txn", txn(c, "2026-12-31", 500, "Musterbank AG Zinsen"), "kapitalertraege")
    txn(c, "2026-05-05", -5000, "Kinderhilfswerk", "donations")                     # a candidate, not yet counted
    for t in fake.TRADES:
        r = c.post("/api/portfolio/trades", headers=H, json={
            "depot": fake.DEPOT, "isin": t[2], "name": t[3], "on_date": t[0], "kind": t[1], "quantity": t[4],
            "amount_cents": round(float(t[5]) * 100), "fee_cents": round(float(t[6]) * 100),
            "tax_cents": round(float(t[7]) * 100)})
        assert r.status_code == 201, r.text
    return c


def test_the_year_per_section_against_hand_figures(modelled):
    c = year(modelled)
    r = c.get("/api/tax/2026", headers=H).json()
    s = {x["slug"]: x for x in r["sections"]}

    kita = len([b for b in fake.bookings(2026) if b[1] == "Kita Sonnenschein" and b[0].year == 2026])
    assert kita == 12
    assert (s["kinder"]["paid"], s["kinder"]["received"], s["kinder"]["total"]) == (252000, 25500, 252000)
    assert s["kinder"]["derived"] == 201600                       # 80 % of 2,520.00
    assert len(s["kinder"]["lines"]) == 13 and all(x["documents"] for x in s["kinder"]["lines"] if x["amount"] < 0)

    # the invoice and its payment are one line, carrying the invoice as its document
    h = s["haushaltsnah"]
    assert (h["paid"], h["total"], h["derived"]) == (8900, 8900, 1780) and len(h["lines"]) == 1
    assert h["lines"][0]["kind"] == "txn" and h["lines"][0]["documents"] == [13]

    k = s["kapitalertraege"]
    assert k["portfolio"]["realised"] == 9100 and k["portfolio"]["dividends"] == 1234 and k["portfolio"]["tax"] == 1325
    assert k["total"] == 500 + 9100 + 1234                        # bank interest plus the portfolio's year

    assert s["sonderausgaben"]["total"] == 0
    assert [(x["counterparty"], x["section"]) for x in r["candidates"]] == [("Kinderhilfswerk", "sonderausgaben")]
    put(c, "txn", r["candidates"][0]["id"], "sonderausgaben")
    again = c.get("/api/tax/2026", headers=H).json()
    assert again["candidates"] == [] and {x["slug"]: x["total"] for x in again["sections"]}["sonderausgaben"] == 5000

    put(c, "txn", r["candidates"][0]["id"], "sonderausgaben", on=False)
    assert {x["slug"]: x["total"] for x in c.get("/api/tax/2026", headers=H).json()["sections"]}["sonderausgaben"] == 0


def test_an_invoice_paid_in_cash_counts_on_its_own(modelled):
    c = modelled
    up(c, fake.invoice(fake.dt.date(2026, 12, 15)), "rechnung.pdf", hint="invoice")
    drain(c)
    h = {x["slug"]: x for x in c.get("/api/tax/2026", headers=H).json()["sections"]}["haushaltsnah"]
    assert h["total"] == 8900 and h["lines"][0]["kind"] == "document" and h["lines"][0]["documents"] == [1]


def test_the_cap_is_applied():
    from hmfin import tax
    sec = {"direction": "out", "rate": 20, "cap": 400_000}
    assert tax._figure(sec, [{"amount": -3_000_000}])["derived"] == 400_000
    assert tax._figure(sec, [{"amount": -10_000}, {"amount": 2_500}])["total"] == 7_500   # a refund lowers it


def test_csv_page_series_and_refusals(modelled):
    c = year(modelled)
    r = c.get("/api/tax/2026/csv", headers=H)
    assert r.status_code == 200 and r.headers["content-disposition"].endswith('hmfin-tax-2026.csv"')
    assert "kinder,Anlage Kind,2520.00,255.00,2520.00,2016.00" in r.text
    assert "haushaltsnah,Anlage Haushaltsnahe Aufwendungen,2026-11-25,Handwerker Beispiel GmbH,,-89.00,hm://hmfin/document/13" in r.text

    page = c.get("/tax?y=2026", headers=H).text
    assert "Tax return 2026" in page and "2,016.00" in page and 'href="/documents/13"' in page and "Kinderhilfswerk" in page
    assert not re.search(r"<style|\sstyle\s*=", page, re.I)
    post = lambda **f: c.post("/tax/items", headers=H, data=f, follow_redirects=False)  # noqa: E731
    cid = c.get("/api/tax/2026", headers=H).json()["candidates"][0]["id"]
    assert post(y="2026", kind="txn", id=str(cid), section="sonderausgaben", on="1").status_code == 303
    after = c.get("/tax?y=2026", headers=H).text
    assert 'id="candidates"' not in after and "Kinderhilfswerk" in after.split('id="s-sonderausgaben"')[1].split("</section>")[0]
    assert "msg=" in post(y="2026", kind="txn", id="1", section="nope", on="1").headers["location"]

    s = c.get("/api/series/tax?from=2026-01&to=2026-12", headers=H).json()
    assert s["grain"] == "year" and {l["key"]: l["points"] for l in s["lines"]}["kinder"] == [["2026", 252000]]
    assert 'href="/tax"' in c.get("/papers", headers=H).text

    assert c.get("/api/tax/20x6", headers=H).status_code == 400
    assert c.put("/api/tax/items", headers=H, json={"kind": "txn", "id": 99999, "section": "kinder"}).status_code == 404
    assert c.put("/api/tax/items", headers=H, json={"kind": "pet", "id": 1, "section": "kinder"}).status_code == 400
    assert c.get("/api/tax/2026", headers=auth("stranger")).status_code == 403
    assert c.post("/tax/items", headers=auth("stranger")).status_code == 403


def bill(c, amount, cp, date, due=None, kind="invoice", tag="de:kinder"):
    did = c.conn.execute(
        "INSERT INTO document (sha256, filename, mime, size, state, kind, doc_date, due_on, amount_cents, currency, "
        "counterparty, added_by, added_at, updated_at, via, batch) VALUES (?, 'b.pdf', 'application/pdf', 1, 'accepted', ?, ?, ?, "
        "?, 'EUR', ?, 'anna', 0, 0, 'ui', 1)", (f"{cp}{amount}{date}{c.conn.total_changes}", kind, date, due, amount, cp)).lastrowid
    if tag:
        c.conn.execute("INSERT OR IGNORE INTO tag (slug, name, source) VALUES (?, ?, 'household')", (tag, tag))
        c.conn.execute("INSERT INTO item_tag (item_kind, item_id, tag_id, set_by) SELECT 'document', ?, id, 'anna' FROM tag WHERE slug = ?", (did, tag))
    return did


def test_a_bill_is_linked_to_the_booking_that_paid_it(modelled):
    from hmfin import store
    c = modelled
    up(c, fake.camt(2026, 1), "1.xml", mime="application/xml")
    drain(c)
    ids = [txn(c, d, a, cp, "living.children") for d, a, cp in (
        ("2026-05-02", -63000, "KITA MUSTER KINDERBETR."), ("2026-05-04", -63000, "Kita Muster Kinderbetr"),
        ("2026-06-20", -8000, "Baumarkt Beispiel"), ("2026-07-10", 41234, "Steuererstattung"))]
    a, b = (bill(c, -63000, "Kita Muster GmbH", "2026-05-01") for _ in range(2))       # two children, one price
    other = bill(c, -8000, "Musterhandwerk GmbH", "2026-06-10")                         # same amount, another name
    late = bill(c, -8000, "Baumarkt Beispiel", "2026-04-01", "2026-05-15")              # paid after its due day
    notice = bill(c, 41234, "Finanzamt Musterstadt", "2026-07-01", kind="tax_notice", tag=None)
    c.conn.execute("INSERT INTO reminder (kind, on_date, text, document_id, created_at) VALUES ('due', '2026-05-15', 'x', ?, 0)", (late,))
    store.link_payments(c.conn)
    got = {d: c.get(f"/api/documents/{d}", headers=H).json()["txn"] for d in (a, b, other, late, notice)}
    assert got == {a: ids[0], b: ids[1], other: None, late: ids[2], notice: ids[3]}
    assert c.get("/api/reminders", headers=H).json()["reminders"] == []
    r = c.get("/api/tax/2026", headers=H).json()
    k = {x["slug"]: x for x in r["sections"]}["kinder"]
    assert (len(k["lines"]), k["paid"]) == (4, 2 * 63000 + 2 * 8000)    # each bill once, none merged
    assert not [x for x in r["candidates"] if x["id"] in ids[:2]]       # their bills stand there already
    put(c, "txn", ids[0], "kinder")
    k = {x["slug"]: x for x in c.get("/api/tax/2026", headers=H).json()["sections"]}["kinder"]
    assert k["paid"] == 2 * 63000 + 2 * 8000 and [x["documents"] for x in k["lines"] if x["kind"] == "txn"] == [[a]]
    page = c.get(f"/documents/{a}", headers=H).text
    assert "Paid" in page and "KITA MUSTER" in page


def test_a_printed_isin_confirms_the_guess(client):
    from hmfin import portfolio
    sid = portfolio.security(client.conn, None, "Muster Energie", guess="DE000A1EWWW0")
    assert portfolio.security(client.conn, "DE000A1EWWW0", "MUSTER ENERGIE HOLDING AG") == sid
    row = client.conn.execute("SELECT isin, guess, name FROM security WHERE id = ?", (sid,)).fetchone()
    assert tuple(row) == ("DE000A1EWWW0", None, "Muster Energie")
