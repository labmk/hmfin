"""Chart series (docs/architecture.md, "Interfaces"): sums over invented rows, checked against hand totals."""
import datetime as dt
import html
import json
import re

from conftest import auth

from hmfin import budget, series, store

H = auth("anna")
TODAY = dt.date(2026, 3, 20)


def _rows(conn):
    conn.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (1, 'Giro', 'bank', 'EUR', 0)")
    conn.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (2, 'Card', 'card', 'EUR', 0)")
    rows = [  # account, date, cents, category, status
        (1, "2026-01-01", 300000, "salary", "booked"),
        (1, "2026-01-03", -120000, "rent", "booked"),
        (1, "2026-01-15", -8050, "groceries", "booked"),
        (1, "2026-02-01", 300000, "salary", "booked"),
        (1, "2026-02-03", -120000, "rent", "booked"),
        (1, "2026-03-03", -120000, "rent", "planned"),   # planned: never in a series
        (2, "2026-02-10", -4999, None, "booked"),
    ]
    for i, (a, d, c, cat, st) in enumerate(rows):
        conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, category, status, dedup_key, accepted_by, "
                     "created_at) VALUES (?, ?, ?, ?, ?, ?, 'auto', 0)", (a, d, c, cat, st, f"k{i}"))
    # the January statement closes Giro at 2026-01-31 with 5000.00
    conn.execute("INSERT INTO document (sha256, filename, mime, size, state, batch, added_by, via, added_at, updated_at, "
                 "account_id, period_to, closing_cents) VALUES ('s1', 'a.pdf', 'application/pdf', 1, 'accepted', 1, "
                 "'anna', 'ui', 0, 0, 1, '2026-01-31', 500000)")
    conn.execute("INSERT OR IGNORE INTO tag (slug, name, source) VALUES ('tax', 'Tax', 'plugin')")
    conn.execute("INSERT INTO item_tag (tag_id, item_kind, item_id, set_by) "
                 "SELECT id, 'txn', 3, 'anna' FROM tag WHERE slug = 'tax'")


def test_cash_flow_is_booked_money_per_month_zero_filled(client):
    _rows(client.conn)
    s = series.get(client.conn, "cashflow", "2026-01", "2026-03", today=TODAY)
    assert (s["from"], s["to"], s["grain"]) == ("2026-01-01", "2026-03-31", "month")
    got = {l["key"]: l["points"] for l in s["lines"]}
    assert got["in"] == [["2026-01", 300000], ["2026-02", 300000], ["2026-03", 0]]
    assert got["out"] == [["2026-01", -128050], ["2026-02", -124999], ["2026-03", 0]]
    giro = series.get(client.conn, "cashflow", "2026-02", "2026-02", account=1, today=TODAY)
    assert {l["key"]: l["points"] for l in giro["lines"]}["out"] == [["2026-02", -120000]]


def test_category_and_tag_series(client):
    _rows(client.conn)
    cat = {l["key"]: l["points"] for l in series.get(client.conn, "category", "2026-01", "2026-02", today=TODAY)["lines"]}
    assert cat["rent"] == [["2026-01", -120000], ["2026-02", -120000]]
    assert cat["uncategorised"] == [["2026-01", 0], ["2026-02", -4999]]
    tag = series.get(client.conn, "tag", "2026-01", "2026-02", today=TODAY)["lines"]
    assert tag == [{"key": "tax", "currency": "EUR", "points": [["2026-01", -8050], ["2026-02", 0]]}]


def test_balance_is_anchored_on_the_statement_and_runs_both_ways(client):
    _rows(client.conn)
    s = series.get(client.conn, "balance", "2026-01", "2026-02", today=TODAY)
    assert [l["key"] for l in s["lines"]] == ["Giro"]            # Card has no statement balance: no line
    pts = dict(map(tuple, s["lines"][0]["points"]))
    # before Jan 1: 5000.00 - (3000.00 - 1200.00 - 80.50) = 3280.50
    assert pts["2026-01-01"] == 328050 + 300000
    assert pts["2026-01-15"] == 500000 and pts["2026-01-31"] == 500000
    assert pts["2026-02-03"] == 500000 + 300000 - 120000


def test_default_window_and_refusals(client):
    assert series.window(None, None, TODAY) == ("2025-04-01", "2026-03-20")
    for bad in (("2026-13", None), ("x", None), ("2026-03", "2026-01")):
        r = client.get("/api/series/cashflow", headers=H, params={"from": bad[0], **({"to": bad[1]} if bad[1] else {})})
        assert r.status_code == 400, bad
    assert client.get("/api/series/nope", headers=H).status_code == 404
    assert client.get("/api/series/cashflow").status_code == 401
    assert client.get("/api/series/cashflow", headers=auth("stranger")).status_code == 403


def test_the_route_and_the_trends_page(client, monkeypatch):
    monkeypatch.setattr(budget, "today", lambda: TODAY)
    _rows(client.conn)
    r = client.get("/api/series/category", headers=H, params={"from": "2026-01", "to": "2026-02", "category": "rent"})
    assert r.status_code == 200 and [l["key"] for l in r.json()["lines"]] == ["rent"]
    html = client.get("/trends", headers=H).text
    assert 'aria-current="page">Accounts</a>' in html
    assert html.count('<figure class="chart">') == 2 and 'aria-label="Balance per account: Giro' in html
    assert '>3.000,00\u00a0\u20ac</a></td>' in html                              # January in, in Figures
    assert '/search?from=2026-01&amp;to=2026-01&amp;way=in&amp;acct=' in html      # and it leads to its bookings
    assert '>3.000</text>' in html or '>2.000</text>' in html                       # an axis label keeps its thousands
    assert not re.search(r"<style|\sstyle\s*=", html, re.I)


def test_an_empty_household_draws_no_chart(client):
    html = client.get("/trends", headers=H).text
    assert "No figures yet" in html and "data-upload" in html and "data-tip" not in html


def test_each_statement_sets_its_balance_and_the_days_none_covers_are_a_gap(client):
    """Every statement's opening and closing are the truth; February has no statement, so it is a gap
    and the March statement's opening sets the level again, whatever the bookings in between said."""
    _rows(client.conn)
    client.conn.execute("UPDATE document SET period_from = '2026-01-01', opening_cents = 328050 WHERE sha256 = 's1'")
    client.conn.execute("INSERT INTO document (sha256, filename, mime, size, state, batch, added_by, via, added_at, "
                        "updated_at, account_id, period_from, period_to, opening_cents, closing_cents) VALUES ('s3', "
                        "'m.pdf', 'application/pdf', 1, 'accepted', 1, 'anna', 'ui', 0, 0, 1, '2026-03-01', "
                        "'2026-03-31', 700000, 700000)")
    line = series.get(client.conn, "balance", "2026-01", "2026-03", today=TODAY)["lines"][0]
    pts = dict(map(tuple, line["points"]))
    assert pts["2026-01-31"] == 500000 and pts["2026-02-03"] == 680000     # the bookings carry it through the gap
    assert pts["2026-03-01"] == 700000 and pts["2026-03-31"] == 700000     # the next opening is the truth
    assert line["gaps"] == [["2026-02-01", "2026-02-28"]]
    html = client.get("/trends", headers=H, params={"from": "2026-01", "to": "2026-03"}).text
    assert 'class="line t-0 gap"' in html and "Dotted: no statement covers these days." in html


def _more(conn):
    """A refund, a purchase in a second currency and a category of a group no plugin knows."""
    conn.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (3, 'Francs', 'bank', 'CHF', 0)")
    conn.executemany("INSERT INTO category (slug, name, grp, source) VALUES (?, ?, ?, 'household') ON CONFLICT (slug) DO "
                     "UPDATE SET grp = excluded.grp", [("odd", "Odd", "elsewhere"), ("rent", "Rent", "housing"),
                                                       ("groceries", "Groceries", "living")])
    for i, (a, d, c, cur, cat) in enumerate([(1, "2026-01-20", 1050, "EUR", "groceries"), (3, "2026-02-05", -7000, "CHF", "groceries"),
                                             (1, "2026-02-06", -300, "EUR", "odd")]):
        conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, currency, category, dedup_key, accepted_by, "
                     "created_at) VALUES (?, ?, ?, ?, ?, ?, 'auto', 0)", (a, d, c, cur, cat, f"m{i}"))


def _listed(client, **q) -> dict:
    """What `api/hm/bookings` lists for the filters, in cents per currency."""
    out, after = {}, None
    while True:
        page = client.get("/api/hm/bookings", headers=H, params={**q, "limit": 2, **({"after": after} if after else {})}).json()
        for i in page["items"]:
            out[i["currency"]] = out.get(i["currency"], 0) + round(i["amount"] * 100)
        if not (after := page["next"]):
            return out


def test_the_bookings_behind_a_bar_and_a_group_add_up_to_it(client, monkeypatch):
    monkeypatch.setattr(budget, "today", lambda: TODAY)
    _rows(client.conn)
    _more(client.conn)
    for accounts in ("1", "1,3", "1,2,3"):
        q = {"from": "2026-01", "to": "2026-03", "accounts": accounts}
        for line in client.get("/api/series/cashflow", headers=H, params=q).json()["lines"]:
            for ym, cents in line["points"]:
                got = _listed(client, **{**q, "from": ym, "to": ym}, way=line["key"])
                assert got.get(line["currency"], 0) == cents, (accounts, line["key"], ym)
        lines = client.get("/api/series/group", headers=H, params=q).json()["lines"]
        for line in lines:
            assert _listed(client, **q, way="out", group=line["key"])[line["currency"]] == sum(v for _, v in line["points"])
        found = store.transactions(client.conn, accounts=[int(a) for a in accounts.split(",")], way="out", group="other")
        assert sum(r["amount"] for r in found) == sum(v for l in lines if l["key"] == "other" for _, v in l["points"])
    assert {(l["key"], l["currency"]) for l in lines} >= {("other", "EUR"), ("living", "EUR"), ("living", "CHF")}


def test_no_account_chosen_is_none_not_all(client):
    _rows(client.conn)
    for name in ("cashflow", "group", "category", "balance"):
        assert client.get(f"/api/series/{name}?from=2026-01&to=2026-02&accounts=", headers=H).json()["lines"] == []
        assert client.get(f"/api/series/{name}?from=2026-01&to=2026-02", headers=H).json()["lines"]
    assert client.get("/api/hm/bookings?accounts=", headers=H).json()["items"] == []
    for path in ("/api/series/cashflow?accounts=x", "/api/series/cashflow?accounts=1,", "/api/hm/bookings?accounts=1;2",
                 "/api/hm/bookings?from=2026-13", "/api/hm/bookings?from=2026-03&to=2026-01"):
        assert client.get(path, headers=H).status_code == 400, path


def test_a_group_is_named_in_the_readers_language_and_a_planned_booking_is_in_no_range(client):
    _rows(client.conn)
    _more(client.conn)
    get = lambda lang: client.get("/api/series/group?from=2026-01&to=2026-03", headers={**H, "Accept-Language": lang})  # noqa: E731
    names = {lang: {l["key"]: l["name"] for l in get(lang).json()["lines"]} for lang in ("en", "ru")}
    assert names["en"]["housing"] == "Housing" and names["ru"]["housing"] != "Housing"
    assert get("ru").headers["vary"] == "Accept-Language"
    assert _listed(client, **{"from": "2026-03", "to": "2026-03"}) == {} and _listed(client, month="2026-03") == {"EUR": -120000}


def test_a_long_range_draws_fewer_bars_and_labels():
    from hmfin import i18n, web
    t = i18n.translator("en")
    axis = lambda a, z: [x["axis"] for x in web.bins(t, series.months(a, z))]  # noqa: E731
    assert axis("2026-01", "2026-12")[:3] == ["Jan", "Feb", "Mar"]
    assert axis("2025-11", "2026-12") == ["", "", "2026", "", "", "Apr", "", "", "Jul", "", "", "Oct", "", ""]
    three = web.bins(t, series.months("2024-02", "2027-01"))
    assert (three[0]["name"], three[0]["months"], three[0]["axis"]) == ("Q1 2024", ["2024-02", "2024-03"], "2024")
    assert [x["axis"] for x in web.bins(t, series.months("2017-01", "2026-12"))] == [str(y) for y in range(2017, 2027)]
    marks = lambda a, z: [w for _, w in web.month_marks(t, series.months(a, z))]  # noqa: E731
    assert marks("2026-01", "2026-12") == ["Jan", "Apr", "Jul", "Oct"]
    assert marks("2025-06", "2026-12") == ["Jul", "Oct", "2026", "Apr", "Jul", "Oct"]
    assert marks("2017-01", "2026-12") == [str(y) for y in range(2017, 2027)]
    assert len(marks("1997-01", "2026-12")) <= 11
    cash = {"from": "2017-01-01", "to": "2026-12-31", "lines": [
        {"key": "in", "currency": "EUR", "points": [["2026-01", 100], ["2026-02", 250]]},
        {"key": "out", "currency": "EUR", "points": [["2026-02", -50]]}]}
    svg = web.flow_chart(t, cash, 0, lambda a, z, way: f"/search?from={a}&to={z}&way={way}")
    assert "/search?from=2026-01&amp;to=2026-12&amp;way=in" in svg and "One pair of bars per year." in svg
    tip = json.loads(html.unescape(svg.split('data-tip="')[1].split('"')[0]))
    assert tip["bins"][-1][:3] == ["2026", 350, 50] and len(tip["bins"]) == 10


def test_a_loans_own_statement_counts_neither_in_nor_out(client):
    """The instalment counts where it was paid from: it repays what the loan paid the developer, and the interest."""
    c = client.conn
    c.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (1, 'Giro', 'bank', 'EUR', 0)")
    c.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (2, 'Loan', 'loan', 'EUR', 0)")
    rows = [(2, "2026-01-05", -5_000_000, "housing", "Bautraeger Muster"), (2, "2026-01-06", -700_000, "transfers", "Anna Muster"),
            (2, "2026-01-07", -900, None, "Musterbank")]
    for m in ("01", "02", "03", "04"):
        rows += [(1, f"2026-{m}-02", -150_000, "housing.mortgage", "Musterbank"),
                 (2, f"2026-{m}-02", 150_000, "housing.mortgage", "Anna Muster"),
                 (2, f"2026-{m}-28", -40_000, "housing.mortgage", "Musterbank")]
    for i, (a, d, cents, cat, who) in enumerate(rows):
        c.execute("INSERT INTO txn (account_id, booking_date, amount_cents, category, counterparty, status, dedup_key, accepted_by, "
                  "created_at) VALUES (?, ?, ?, ?, ?, 'booked', ?, 'auto', 0)", (a, d, cents, cat, who, f"k{i}"))
    budget.recompute(c)
    assert [(r["account_id"], r["amount_cents"]) for r in c.execute("SELECT * FROM recurring")] == [(1, -150_000)]
    m = budget.month(c, "2026-01", "de", TODAY)
    assert m["actual"] == {"in": 0, "out": 150_000, "left": -150_000}
    got = {l["key"]: l["points"][0][1] for l in series.get(c, "group", "2026-01", "2026-01", today=TODAY)["lines"]}
    assert got == {"mortgage": -150_000}
    flow = series.get(c, "cashflow", "2026-01", "2026-01", today=TODAY)["lines"]
    assert [(l["key"], l["points"][0][1]) for l in flow] == [("out", -150_000)]
    listed = lambda q: [x["amount"] for x in client.get(f"/api/hm/bookings?month=2026-01{q}", headers=H).json()["items"]]  # noqa: E731
    assert len(listed("")) == 6 and len(listed("&way=out")) == 1 and len(listed("&group=mortgage")) == 1
    assert len(store.transactions(c, group="mortgage", way="out")) == 4
