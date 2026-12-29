"""Design C's engine (docs/architecture.md, "Reading and acceptance"): statements accept themselves when their
balances check out, a correction becomes a rule, recurring payments are detected, the month is
read against them. Every figure is invented (tests/fake.py)."""
import datetime as dt

import fake
from conftest import auth, drain, up

from hmfin import budget, db, store

H = auth("anna")


def feed(c, months, bent=None):
    """Upload and read the given months' statements, in that order; `bent` bends a month's balances."""
    for m in months:
        assert up(c, fake.statement(2026, m, **(bent or {}).get(m, {})), f"auszug-{m:02d}.pdf", hint="statement").status_code == 201
    drain(c)


def states(c) -> dict[int, str]:
    return {d["id"]: d["state"] for d in c.get("/api/documents", headers=H).json()["documents"]}


def year(c):
    feed(c, range(1, 13))
    assert set(states(c).values()) == {"accepted"}


def test_consistent_statements_accept_themselves_with_their_checks(modelled):
    year(modelled)
    d = modelled.get("/api/documents/2", headers=H).json()
    assert d["accepted_by"] == "auto" and d["state"] == "accepted"
    assert [c["name"] for c in d["checks"]] == ["account", "rows", "balance", "continuity"]
    assert all(c["ok"] for c in d["checks"])
    assert d["proposal"]["data"]["balances"] == {"opening": str(fake.balance(2026, dt.date(2026, 2, 1), False)),
                                                 "closing": str(fake.balance(2026, dt.date(2026, 3, 3), True))}
    assert modelled.get("/api/hm/badge", headers=H).json() == {"items": []}


def test_a_broken_balance_stays_proposed_and_is_a_badge_item(modelled):
    c = modelled
    feed(c, [1, 2])
    feed(c, [3], {3: {"closing_error": "0.01"}})   # one cent off
    assert states(c) == {1: "accepted", 2: "accepted", 3: "proposed"}
    d = c.get("/api/documents/3", headers=H).json()
    failed = [x for x in d["checks"] if not x["ok"]]
    assert [x["name"] for x in failed] == ["balance"] and "closing" in failed[0]["detail"]
    pid = d["proposal"]["id"]
    assert c.get("/api/hm/badge", headers=H).json() == {"items": [f"proposal:{pid}"]}
    item = c.get("/api/attention", headers=H).json()["items"][0]
    assert item["id"] == f"proposal:{pid}" and item["text"].startswith("statement needs a look: balance")
    assert c.get("/api/transactions?since=2026-03-05&limit=5", headers=H).json()["transactions"] == []
    # A person looks and accepts it as it stands: the same route as before.
    assert c.post(f"/api/proposals/{pid}/accept", headers=H, json={}).status_code == 200
    assert c.get("/api/hm/badge", headers=H).json() == {"items": []}


def test_a_statement_after_a_gap_stands_on_its_own_balances(modelled):
    """Nobody sends every statement: a gap passes continuity, the missing month fits in later."""
    c = modelled
    feed(c, [1, 3])   # February is missing
    assert states(c) == {1: "accepted", 2: "accepted"}
    gap = [x for x in c.get("/api/documents/2", headers=H).json()["checks"] if x["name"] == "continuity"][0]
    assert gap["ok"] and "no statement covers" in gap["detail"]
    feed(c, [2])      # it arrives and meets both neighbours
    assert states(c) == {1: "accepted", 2: "accepted", 3: "accepted"}
    assert c.get("/api/hm/badge", headers=H).json() == {"items": []}


def test_a_statement_that_meets_the_previous_must_match_it(modelled):
    c = modelled
    feed(c, [1])
    feed(c, [2], {2: {"opening_error": "1.00", "closing_error": "1.00"}})
    assert states(c) == {1: "accepted", 2: "proposed"}
    failed = [x for x in c.get("/api/documents/2", headers=H).json()["checks"] if not x["ok"]]
    assert [x["name"] for x in failed] == ["continuity"]


def test_a_statement_without_balances_or_account_is_not_accepted(modelled):
    c = modelled
    up(c, fake.statement(2026, 1, balances=False), "a.pdf", hint="statement")
    drain(c)
    d = c.get("/api/documents/1", headers=H).json()
    assert d["state"] == "proposed" and [x["name"] for x in d["checks"] if not x["ok"]] == ["balance"]
    assert d["proposal"]["data"]["balances"] == {"opening": None, "closing": None}


def test_an_item_needs_a_date_and_an_amount(modelled, monkeypatch):
    from hmfin import models
    monkeypatch.setattr(models, "_generate", lambda *a, **k: {"kind": "contract", "item": {"date": "2026-05-01"}})
    up(modelled, fake.invoice(dt.date(2026, 12, 1)), "vertrag.pdf")
    drain(modelled)
    d = modelled.get("/api/documents/1", headers=H).json()
    assert d["state"] == "proposed" and [x["name"] for x in d["checks"] if not x["ok"]] == ["amount"]
    item = modelled.get("/api/attention", headers=H).json()["items"][0]
    assert item["text"] == "document needs a look: amount, no amount was read"


def test_a_document_about_no_money_is_discarded_and_its_bytes_deleted(modelled, monkeypatch):
    from hmfin import models
    monkeypatch.setattr(models, "_generate", lambda *a, **k: {"kind": "not_finance"})
    pdf = fake.invoice(dt.date(2026, 12, 1))
    assert up(modelled, pdf, "reisepass.pdf", hint="statement").status_code == 201
    drain(modelled)
    d = modelled.get("/api/documents/1", headers=H).json()
    assert (d["state"], d["kind"], d["error"]) == ("discarded", "other", "not a finance document")
    assert modelled.get("/api/documents/1/file", headers=H).status_code == 404
    assert modelled.get("/api/attention", headers=H).json()["items"] == []
    again = up(modelled, pdf, "reisepass.pdf", hint="statement")   # sent again: a duplicate, not read again
    assert again.status_code in (200, 201) and modelled.get("/api/documents", headers=H).json()["documents"][0]["id"] == 1


def test_a_payslip_explains_the_salary_credit_and_is_never_counted(modelled, monkeypatch):
    from hmfin import models
    feed(modelled, [3, 4])
    month = modelled.get("/api/months/2026-03", headers=H).json()
    credit = next(t for t in modelled.get("/api/transactions?limit=500", headers=H).json()["transactions"]
                  if t["booking_date"] == "2026-03-27")
    monkeypatch.setattr(models, "_generate", lambda *a, **k: {
        "kind": "payslip", "payslip": {"gross": "4800.00", "tax": "-700.10", "social": "979.35"},
        "item": {"date": "2026-03-31", "amount": "-3120.55", "counterparty": "Arbeitgeber GmbH",
                 "tags": ["de:haushaltsnah"]}})
    up(modelled, fake._pdf(["Gehaltsabrechnung Maerz 2026"]), "gehalt-03.pdf", hint="payslip")
    drain(modelled)
    d = modelled.get("/api/documents/3", headers=H).json()
    assert (d["state"], d["kind"], d["amount"]) == ("accepted", "payslip", 312055)
    assert d["payslip"] == {"gross": 480000, "tax": 70010, "social": 97935, "txn": credit["id"]}
    assert modelled.get("/api/months/2026-03", headers=H).json() == month     # the credit, counted once
    r = modelled.put("/api/tax/items", headers=H, json={"kind": "document", "id": 3, "section": "haushaltsnah"})
    assert r.status_code == 400 and "not a tax item" in r.text
    assert all(not s["lines"] for s in modelled.get("/api/tax/2026", headers=H).json()["sections"] if s["slug"] == "haushaltsnah")
    assert "Paid by" in modelled.get("/documents/3", headers=H).text
    assert modelled.delete("/api/documents/1", headers=H).status_code == 204   # the statement goes, the link with it
    assert modelled.get("/api/documents/3", headers=H).json()["payslip"]["txn"] is None


def test_backend_none_is_not_checked(client):
    up(client, fake.statement(2026, 1), "a.pdf", hint="statement")
    drain(client)
    d = client.get("/api/documents/1", headers=H).json()
    assert d["state"] == "proposed" and d["checks"] is None


def test_a_correction_becomes_a_rule_for_the_next_statement(modelled):
    c = modelled
    feed(c, [1])
    t = next(t for t in c.get("/api/transactions?q=Supermarkt&limit=50", headers=H).json()["transactions"])
    assert t["category"] == "living.groceries"
    r = c.put(f"/api/transactions/{t['id']}", headers=H, json={"category": "living.clothing"})
    assert r.status_code == 200, r.text
    assert r.json()["transaction"]["category"] == "living.clothing"
    rule = r.json()["rule"]
    assert rule["key"] == "supermarkt nord" and rule["source"] == "learned" and rule["hits"] == 0
    feed(c, [2])
    new = [x for x in c.get("/api/transactions?q=Supermarkt&since=2026-02-04&limit=100", headers=H).json()["transactions"]]
    assert new and {x["category"] for x in new} == {"living.clothing"}
    rules = c.get("/api/rules", headers=H).json()["rules"]
    assert len(rules) == 1 and rules[0]["hits"] == len(new)
    # Switched off, the model's guess stands again; deleted, the rule is gone.
    assert c.put(f"/api/rules/{rule['id']}", headers=H, json={"active": False}).json()["active"] is False
    feed(c, [3])
    later = c.get("/api/transactions?q=Supermarkt&since=2026-03-04&limit=100", headers=H).json()["transactions"]
    assert later and {x["category"] for x in later} == {"living.groceries"}
    assert c.delete(f"/api/rules/{rule['id']}", headers=H).status_code == 204
    assert c.get("/api/rules", headers=H).json() == {"rules": []}
    assert c.delete(f"/api/rules/{rule['id']}", headers=H).status_code == 404


def test_rule_and_category_writes_are_checked(modelled):
    c = modelled
    feed(c, [1])
    tid = c.get("/api/transactions?limit=1", headers=H).json()["transactions"][0]["id"]
    assert c.put(f"/api/transactions/{tid}", headers=H, json={"category": "nonsense"}).status_code == 400
    assert c.put(f"/api/transactions/{tid}", headers=H, json={}).status_code == 400
    assert c.put("/api/transactions/99999", headers=H, json={"category": "other"}).status_code == 404
    assert c.put(f"/api/transactions/{tid}", headers=H, content=b'{"category": "other"}').status_code == 415
    assert c.put("/api/rules/1", headers=H, json={"active": False}).status_code == 404
    c.put(f"/api/transactions/{tid}", headers=H, json={"category": "other"})
    assert c.put("/api/rules/1", headers=H, json={"active": "no"}).status_code == 400


def test_categories_carry_their_group(client):
    body = client.get("/api/categories", headers=H).json()
    group = {c["slug"]: c["group"] for c in body["categories"]}
    assert group["housing.mortgage"] == "mortgage"
    assert group["housing.rent"] == "housing" and group["living.children"] == "children"
    assert group["income.salary"] == "income" and group["transport"] == "mobility"
    assert group["living.health"] == "health" and group["insurance.vehicle"] == "insurance"
    assert {c["group"] for c in body["categories"]} <= {g["slug"] for g in body["groups"]}
    assert [g["slug"] for g in body["groups"]] == ["housing", "mortgage", "living", "children", "mobility", "insurance",
                                                   "health", "leisure", "savings", "taxes", "work", "income", "other"]


def test_a_category_that_moves_to_another_group_takes_its_recurring_payment_along(modelled):
    from hmfin import store
    c = modelled
    year(c)
    c.conn.execute("UPDATE category SET grp = 'other' WHERE slug = 'housing.rent'")   # as an older release filed it
    c.conn.execute("UPDATE recurring SET grp = 'other' WHERE key = 'vermieter muster'")
    store.seed_plugin(c.conn)
    assert c.conn.execute("SELECT grp FROM recurring WHERE key = 'vermieter muster'").fetchone()[0] == "housing"


def test_rent_salary_and_childcare_are_found_as_monthly(modelled):
    c = modelled
    year(c)
    plan = {p["key"]: p for p in c.get("/api/plan", headers=H).json()["plan"]}
    assert set(plan) == {"vermieter muster", "arbeitgeber gmbh", "kita sonnenschein", "stadtwerke musterstadt"}
    assert all(p["cadence"] == "monthly" and p["active"] and not p["edited"] for p in plan.values())
    assert plan["vermieter muster"]["amount"] == -85000 and plan["vermieter muster"]["group"] == "housing"
    assert plan["arbeitgeber gmbh"]["amount"] == 312055 and plan["arbeitgeber gmbh"]["group"] == "income"
    assert plan["kita sonnenschein"]["amount"] == -21000 and plan["kita sonnenschein"]["group"] == "children"
    assert plan["vermieter muster"]["last_on"] == "2027-01-01" and plan["vermieter muster"]["next_on"] == "2027-02-01"
    assert plan["arbeitgeber gmbh"]["last_on"] == "2026-12-27" and plan["arbeitgeber gmbh"]["next_on"] == "2027-01-27"
    # Shops that come every few days are not a plan.
    assert not any("markt" in k or "ckerei" in k for k in plan)


def test_a_person_edits_the_plan_and_recomputation_keeps_it(modelled):
    c = modelled
    feed(c, range(1, 7))
    rent = next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["key"] == "vermieter muster")
    r = c.put(f"/api/plan/{rent['id']}", headers=H, json={"amount": 900, "cadence": "monthly"})
    assert r.status_code == 200 and r.json()["amount"] == -90000 and r.json()["edited"] is True
    assert c.put(f"/api/plan/{rent['id']}", headers=H, json={"amount": "nope"}).status_code == 400
    assert c.put(f"/api/plan/{rent['id']}", headers=H, json={"cadence": "weekly"}).status_code == 400
    assert c.put(f"/api/plan/{rent['id']}", headers=H, json={"colour": "red"}).status_code == 400
    assert c.put("/api/plan/9999", headers=H, json={"active": False}).status_code == 404
    feed(c, range(7, 10))
    store.recurring(c.conn)
    again = next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["id"] == rent["id"])
    assert again["amount"] == -90000 and again["edited"] is True
    assert again["last_on"] > rent["last_on"]      # it still follows the history
    other = next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["key"] == "kita sonnenschein")
    assert other["edited"] is False
    # Switched off, it stays off and drops out of the month.
    c.put(f"/api/plan/{rent['id']}", headers=H, json={"active": False})
    m = c.get("/api/months/2026-12", headers=H).json()
    assert all(u["counterparty"] != "Vermieter Muster" for u in m["unbooked"])


def test_detection_rules(client, monkeypatch):
    """Gaps and amounts decide: a missed month ends a stretch, a swing in amount is no plan."""
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 7, 10))
    conn, now = client.conn, 0
    conn.execute("INSERT INTO fin_account (name, created_at) VALUES ('Konto', 0)")

    def book(cp, dates, amounts, cat=None):
        for i, (d, a) in enumerate(zip(dates, amounts)):
            conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, counterparty, category, dedup_key, "
                         "accepted_by, created_at) VALUES (1, ?, ?, ?, ?, ?, 'x', 0)", (d, a, cp, cat, f"{cp}{i}"))
    book("Quarter AG 123", ["2026-01-05", "2026-04-04", "2026-07-06"], [-12000, -11500, -12400])
    book("Yearly Verein", ["2024-03-01", "2025-03-03", "2026-03-02"], [-6000] * 3)
    book("Two Only", ["2026-01-01", "2026-02-01"], [-500, -500])
    book("Swinging", ["2026-01-01", "2026-02-01", "2026-03-01"], [-1000, -2000, -1000])
    book("Gappy", ["2026-01-01", "2026-02-01", "2026-03-01", "2026-05-01", "2026-06-01"], [-700] * 5)
    book("Weekly", ["2026-01-01", "2026-01-08", "2026-01-15", "2026-01-22"], [-5] * 4)
    store.recurring(conn)
    got = {p["key"]: p for p in store.plan(conn)}
    assert set(got) == {"quarter ag", "yearly verein", "gappy"}   # "123" is a branch number, not a name
    assert got["quarter ag"]["cadence"] == "quarterly" and got["quarter ag"]["amount"] == -12000
    assert got["quarter ag"]["next_on"] == "2026-10-06"
    assert got["yearly verein"]["cadence"] == "yearly" and got["yearly verein"]["next_on"] == "2027-03-02"
    assert got["gappy"]["last_on"] == "2026-03-01"                  # the stretch before the missed April


def test_the_month_against_the_plan(modelled, monkeypatch):
    c = modelled
    feed(c, range(1, 7))   # January to the 3rd of July
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 7, 10))
    conn = c.conn
    conn.execute("INSERT INTO reminder (kind, on_date, text, created_at) VALUES ('due', '2026-07-20', 'Pay Heizung', 0)")
    conn.execute("INSERT INTO reminder (kind, on_date, text, created_at) VALUES ('due', '2026-09-20', 'Far away', 0)")

    # March, whole: every figure from the invented bookings themselves.
    mar = c.get("/api/months/2026-03", headers=H).json()
    rows = [b for b in fake.bookings(2026) if b[0].month == 3]
    cents = lambda cat: sum(int(b[3].replace(".", "")) for b in rows if fake.CATEGORY.get(b[2]) in cat)  # noqa: E731
    g = {x["group"]: x for x in mar["groups"]}
    assert g["housing"]["actual"] == {"in": 0, "out": 85000 + 8200, "left": -93200}
    assert g["children"]["actual"]["out"] == 21000
    assert g["income"]["actual"] == {"in": 312055, "out": 0, "left": 312055}
    assert g["living"]["actual"]["out"] == -cents({"living.groceries"})
    assert g["other"]["actual"]["out"] == sum(-int(b[3].replace(".", "")) for b in rows if b[2] == "Brötchen")
    assert g["housing"]["planned"]["out"] == 93200 and g["income"]["planned"]["in"] == 312055
    assert mar["unbooked"] == [] and mar["projected"] == mar["actual"]
    assert mar["actual"]["left"] == mar["actual"]["in"] - mar["actual"]["out"]

    # July, as of the 10th: rent and childcare booked (the 1st and 3rd, on June's statement), power
    # (15th) and salary (27th) still to come.
    jul = c.get("/api/months/2026-07", headers=H).json()
    assert jul["planned"] == {"in": 312055, "out": 85000 + 21000 + 8200, "left": 312055 - 114200}
    assert jul["actual"]["out"] == 85000 + 21000 + sum(
        abs(int(b[3].replace(".", ""))) for b in fake.bookings(2026) if b[0].month == 7 and b[0].day <= 3 and b[2] in ("Brötchen", "Einkauf"))
    assert {u["counterparty"] for u in jul["unbooked"]} == {"Stadtwerke Musterstadt", "Arbeitgeber GmbH"}
    assert jul["projected"]["out"] == jul["actual"]["out"] + 8200
    assert jul["projected"]["in"] == 312055
    assert jul["deviations"] == []
    assert [(d["kind"], d["on"]) for d in jul["due"]] == [("recurring", "2026-07-15"), ("reminder", "2026-07-20")]
    assert jul["due"][0]["text"] == "Stadtwerke Musterstadt" and jul["due"][0]["amount"] == -8200
    assert jul["due"][1]["text"] == "Pay Heizung"

    # A month nothing booked in is the plan whole.
    aug = c.get("/api/months/2026-08", headers=H).json()
    assert aug["actual"] == {"in": 0, "out": 0, "left": 0} and aug["projected"] == aug["planned"]
    assert len(aug["unbooked"]) == 4

    assert c.get("/api/months/2026-13", headers=H).status_code == 400
    assert c.get("/api/months/nope", headers=H).status_code == 400


def test_a_group_over_its_plan_is_a_badge_item_for_the_current_month_only(modelled, monkeypatch):
    c = modelled
    feed(c, range(1, 7))
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 7, 10))

    def spend(day, cents):
        c.conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, counterparty, category, dedup_key, "
                       "accepted_by, created_at) VALUES (1, ?, ?, 'Handwerker', 'housing.services', ?, 'x', 0)",
                       (day, cents, f"hw{day}"))
    before = c.get("/api/hm/badge", headers=H).json()["items"]
    assert not [i for i in before if i.startswith("deviation")]
    spend("2026-07-08", -5000)   # housing out 85000 + 5000 against 93200 planned: within 15%
    assert not [i for i in c.get("/api/hm/badge", headers=H).json()["items"] if i.startswith("deviation")]
    spend("2026-07-09", -30000)  # 120000 > 107180 and 26800 over: a deviation
    items = c.get("/api/hm/badge", headers=H).json()["items"]
    assert "deviation:2026-07:housing" in items
    text = next(i["text"] for i in c.get("/api/attention", headers=H).json()["items"] if i["id"].startswith("deviation"))
    assert text == "Housing spent 1200.00 EUR, planned 932.00 EUR"
    # The same overspend in a month that is over is history, not a deviation.
    spend("2026-06-20", -30000)
    assert c.get("/api/months/2026-06", headers=H).json()["deviations"] == []
    # Over by a share but under 50 EUR is no deviation either.
    c.conn.execute("DELETE FROM txn WHERE counterparty = 'Handwerker' OR (booking_date >= '2026-07-01' "
                   "AND category LIKE 'housing%')")   # July's rent goes too: only the 40.00 below is spent
    c.conn.execute("UPDATE recurring SET amount_cents = -1000 WHERE key = 'stadtwerke musterstadt'")
    c.conn.execute("UPDATE recurring SET active = 0 WHERE key = 'vermieter muster'")
    spend("2026-07-09", -4000)   # planned 10.00 out of housing, 40.00 spent: 300% over but only 30 EUR
    assert not [i for i in c.get("/api/hm/badge", headers=H).json()["items"] if i.startswith("deviation")]


def test_what_needs_a_look_opens_what_it_is_about(modelled, monkeypatch):
    """The deviation rows led to an anchor on the page they stand on, so a tap did nothing."""
    c = modelled
    feed(c, range(1, 7))
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 7, 10))
    for day, cents in (("2026-07-08", -5000), ("2026-07-09", -30000)):
        c.conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, counterparty, category, dedup_key, "
                       "accepted_by, created_at) VALUES (1, ?, ?, 'Handwerker', 'housing.services', ?, 'x', 0)",
                       (day, cents, f"hw{day}"))
    from hmfin import store
    real = store.attention
    monkeypatch.setattr(store, "attention", lambda *a: real(*a) + [
        {"id": "loan:3", "text": "rate"}, {"id": "position:1:DE0005140008", "text": "differs"}])
    look = c.get("/papers", headers=H).text.split('<ul class="look">')[1].split("</ul>")[0]
    assert 'href="/loans/3"' in look and 'href="/portfolio#statements"' in look
    href = "/search?from=2026-07&to=2026-07&way=out&group=housing"
    assert href.replace("&", "&amp;") in look
    found = c.get(href, headers=H).text
    assert found.count("Handwerker") >= 2 and "2026-06" not in found


def _book(c, day, cents, who, category=None):
    c.conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, counterparty, category, dedup_key, accepted_by, "
                   "created_at) VALUES (1, ?, ?, ?, ?, ?, 'x', 0)", (day, cents, who, category, f"{who}{day}"))


def test_everything_else_has_no_plan_to_exceed(modelled, monkeypatch):
    c = modelled
    feed(c, range(1, 7))
    for m in (4, 5, 6):
        _book(c, f"2026-{m:02d}-05", -2000, "Verein")
        _book(c, f"2026-{m:02d}-06", -2000, "Amt", "taxes")
    budget.recompute(c.conn)
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 7, 10))
    _book(c, "2026-07-08", -90000, "Unbekannt")
    _book(c, "2026-07-08", -90000, "Finanzamt", "taxes")
    items = c.get("/api/hm/badge", headers=H).json()["items"]
    assert "deviation:2026-07:taxes" in items and "deviation:2026-07:other" not in items


def test_a_payment_that_stopped_ends_and_leaves_the_plan(modelled, monkeypatch):
    c = modelled
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 7, 10))
    feed(c, range(1, 7))
    for m in (1, 2, 3):
        _book(c, f"2026-{m:02d}-05", -2000, "Verein")
    for m in (2, 3, 4):
        _book(c, f"2026-{m:02d}-06", -3000, "Kurs")
    _book(c, "2026-06-20", -3000, "Kurs")   # after a gap, as when a statement is missing
    budget.recompute(c.conn)
    row = lambda who: next(p for p in budget.plan(c.conn) if p["counterparty"] == who)  # noqa: E731
    ended = row("Verein")
    assert ended["ended_on"] == "2026-04-05" and ended["next_on"] is None and row("Kurs")["ended_on"] is None
    out = lambda ym: next(g for g in budget.month(c.conn, ym, "de", dt.date(2026, 7, 10))["groups"] if g["group"] == "other")["planned"]["out"]  # noqa: E731
    assert (out("2026-03"), out("2026-05")) == (5000, 3000)   # its own months keep it
    page = c.get("/plan", headers=H).text
    assert "Kurs" in page and "Verein" not in page


def test_a_purchase_through_paypal_does_not_decide_the_next(modelled):
    c = modelled
    feed(c, range(1, 2))
    _book(c, "2026-01-05", -2000, "PayPal Europe S.a.r.l.", "living")
    _book(c, "2026-01-06", -2000, "Laden am Eck", "living")
    blank = {"purpose": "Einkauf", "category": None, "tags": []}
    rows = store.categorise(c.conn, {"transactions": [{**blank, "counterparty": n} for n in ("PayPal Europe S.a.r.l.", "Laden am Eck")]})
    assert [r["category"] for r in rows["transactions"]] == [None, "living"]


def test_a_plan_that_covers_little_of_a_group_is_not_exceeded(modelled):
    c = modelled
    feed(c, range(1, 7))
    for m in range(1, 7):
        _book(c, f"2026-{m:02d}-05", -2000, "Abo", "subscriptions")
        _book(c, f"2026-{m:02d}-{m + 7:02d}", -9000 * m, f"Kino {'abcdef'[m - 1]}", "subscriptions")
    budget.recompute(c.conn)
    _book(c, "2026-07-08", -30000, "Konzert", "subscriptions")
    month = lambda: budget.month(c.conn, "2026-07", "de", dt.date(2026, 7, 10))  # noqa: E731
    assert next(g for g in month()["groups"] if g["group"] == "leisure")["planned"]["out"] == 2000
    assert month()["deviations"] == []
    c.conn.execute("DELETE FROM txn WHERE counterparty LIKE 'Kino%'")   # now the plan is the usual month
    assert [d["group"] for d in month()["deviations"]] == ["leisure"]
