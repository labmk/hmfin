"""The `month` entity (hmfin/views.py, HMCrunchy plan E2): the household's months as totals, through
the views a generic client and HMC's relay read. Invented rows, checked against hand totals."""
import datetime as dt

from conftest import auth
from test_series import _rows

from hmfin import budget, views

H = auth("anna")


def test_the_views_declare_months_and_bookings_listed_and_resolvable(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert doc["views"] == "api/hm/views" and "month" in doc["entities"]
    v = client.get("/api/hm/views", headers=H).json()
    e, b = v["entities"][:2]
    assert b["kind"] == "txn" and [f["key"] for f in b["list"]["filters"]] == ["month", "way", "group"]
    keys = [f["key"] for f in e["fields"]]
    assert e["kind"] == "month" and e["layouts"] == ["list"] and "out_housing" in keys and "out_income" not in keys
    assert client.get("/api/hm/views").status_code == 401
    r = client.get("/api/hm/resolve?uri=hm://hmfin/month/2026-02", headers=H).json()
    assert r == {"uri": "hm://hmfin/month/2026-02", "label": "2026-02", "url": "?m=2026-02", "kind": "month"}
    assert client.get("/api/hm/resolve?uri=hm://hmfin/month/2026-13", headers=H).status_code == 404


def test_native_forms_localize_builtin_categories_without_changing_values(client):
    from hmcontract import views_errors

    client.conn.execute("INSERT INTO category (slug, name, source) VALUES (?, ?, 'household')",
                        ("household.club", "Fictional club",))
    declaration = client.get("/.well-known/hm-app.json").json()
    response = client.get("/api/hm/views", headers=H).json()
    assert views_errors(response, declaration) == []
    forms = {(entity["kind"], action["id"]): action["form"][0]
             for entity in response["entities"] for action in entity.get("actions", []) if "form" in action}
    category = forms["txn", "category"]
    assert category["labels"] == {"en": category["label"], "de": "Kategorie", "ru": "Категория"}
    assert "Groceries" in category["choices"] and "Lebensmittel" not in category["choices"]
    assert category["choices_texts"]["Groceries"] == {"en": "Groceries", "de": "Lebensmittel", "ru": "Продукты"}
    assert "Fictional club" in category["choices"] and "Fictional club" not in category["choices_texts"]
    file = forms["document", "new"]
    assert file["labels"] == {"en": file["label"], "de": "Datei", "ru": "Файл"}


def test_a_month_is_its_totals_and_no_row(client, monkeypatch):
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 3, 20))
    _rows(client.conn)
    page = client.get("/api/hm/months?limit=2", headers=H).json()
    assert [m["id"] for m in page["items"]] == ["2026-03", "2026-02"] and page["next"] == "2026-02"
    rest = client.get("/api/hm/months?after=2026-02", headers=H).json()
    assert [m["id"] for m in rest["items"]] == ["2026-01"] and rest["next"] is None
    jan = rest["items"][0]
    assert (jan["in"], jan["out"], jan["left"]) == (3000.0, 1280.5, 1719.5)
    assert jan["accounts_end"] == 5000.0 and jan["month"] == "2026-01-01"
    assert set(jan) <= {"id", "title", "month", "in", "out", "left",
                        *(f"out_{g}" for g, _ in views._groups()), *(f"{k}_end" for k in views.NET)}
    assert client.get("/api/hm/months/2026-01", headers=H).json() == jan
    assert client.get("/api/hm/months/2026-1", headers=H).status_code == 404
    assert client.get("/api/hm/months?after=1999-01", headers=H).status_code == 400


def _sum(client, q: str) -> float:
    items, after = [], None
    while True:
        page = client.get(f"/api/hm/bookings?{q}&limit=2" + (f"&after={after}" if after else ""), headers=H).json()
        items += page["items"]
        if not (after := page["next"]):
            return round(sum(i["amount"] for i in items), 2), items


def test_the_bookings_of_a_month_sum_to_its_totals(client, monkeypatch):
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 3, 20))
    _rows(client.conn)
    jan = client.get("/api/hm/months/2026-01", headers=H).json()
    total, items = _sum(client, "month=2026-01&way=out")
    assert -total == jan["out"] and [i["date"] for i in items] == ["2026-01-15", "2026-01-03"]
    assert _sum(client, "month=2026-01&way=in")[0] == jan["in"]
    feb = client.get("/api/hm/months/2026-02", headers=H).json()
    for g, _ in views._groups():
        assert -_sum(client, f"month=2026-02&way=out&group={g}")[0] == feb[f"out_{g}"]
    # a planned booking counts in its month, as on the Month page
    mar = client.get("/api/hm/months/2026-03", headers=H).json()
    assert _sum(client, "month=2026-03")[0] == -mar["out"] == -1200.0
    one = items[0]
    assert one["way"] == "out" and one["month"] == "2026-01" and one["currency"] == "EUR"
    assert client.get(f"/api/hm/bookings/{one['id']}", headers=H).json() == one


def test_a_booking_refused_as_the_contract_says(client):
    _rows(client.conn)
    assert client.get("/api/hm/bookings").status_code == 401
    assert client.get("/api/hm/bookings?month=2026-13", headers=H).status_code == 404
    assert client.get("/api/hm/bookings?month=1999-01", headers=H).json() == {"items": [], "next": None}
    assert client.get("/api/hm/bookings?way=up", headers=H).status_code == 400
    assert client.get("/api/hm/bookings?group=pets", headers=H).status_code == 400
    assert client.get("/api/hm/bookings?after=999", headers=H).status_code == 400
    assert client.get("/api/hm/bookings/999", headers=H).status_code == 404


def test_same_period_statements_show_their_accounts_on_papers_and_in_views(client):
    c = client
    c.conn.executemany("INSERT INTO fin_account (id, name, kind, institution, created_at) VALUES (?, ?, 'bank', ?, 0)",
                       [(1, 'First Fixture', 'Test Bank'), (2, 'Second Fixture', 'Example Bank')])
    c.conn.executemany("""INSERT INTO document
        (id, sha256, filename, mime, size, state, kind, batch, added_by, via, added_at, updated_at,
         account_id, counterparty, period_from, period_to)
        VALUES (?, ?, 'statement.pdf', 'application/pdf', 1, 'accepted', 'statement', 1, 'anna',
                'ui', 0, 0, ?, ?, '2026-03-01', '2026-03-31')""",
                       [(1, 'one', 1, None), (2, 'two', 2, None), (3, 'three', None, 'Sender Bank')])
    views_doc = c.get("/api/hm/views", headers=H).json()
    entity = next(entity for entity in views_doc["entities"] if entity["kind"] == "document")
    assert next(f for f in entity["fields"] if f["role"] == "title")["key"] == "title"
    items = c.get("/" + entity["list"]["path"] + "?type=statement", headers=H).json()["items"]
    page = c.get("/papers?kind=statement", headers=H).text
    by_id = {"1": "Test Bank", "2": "Example Bank", "3": "Sender Bank"}
    assert len(items) == len(by_id)
    for item in items:
        bank = by_id[item["id"]]
        assert item["title"].startswith(f"{bank} · Statement ") and item["title"] in page
