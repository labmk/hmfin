"""What an account is for, the Accounts menu HMC draws, and the accounts Trends counts."""
import sys
from pathlib import Path

from conftest import auth

from hmfin import runtime, store

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract  # noqa: E402

H, GOV = auth("anna"), {**auth("hmc"), "Content-Type": "application/json"}


def account(c, aid, name, kind="bank", iban=None, bank="Bank"):
    c.conn.execute("INSERT INTO fin_account (id, name, kind, institution, iban, created_at) VALUES (?, ?, ?, ?, ?, 0)",
                   (aid, name, kind, bank, iban))


def book(c, aid, day, cents, n=1):
    for i in range(n):
        c.conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, counterparty, dedup_key, accepted_by, "
                       "created_at) VALUES (?, ?, ?, 'Shop', ?, 'auto', 0)", (aid, day, cents, f"{aid}-{day}-{cents}-{i}"))


def household(c):
    """A current account paying out daily, a savings account taking in, a loan, and one a misread left empty."""
    account(c, 1, "Giro", iban="DE43123456789012345678")
    account(c, 2, "Rainy day")
    account(c, 3, "Loan", kind="loan")
    account(c, 4, "Garbled")
    for m in ("2026-01", "2026-02", "2026-03"):
        book(c, 1, f"{m}-10", -2500, n=8)
        book(c, 1, f"{m}-28", 300000)
        book(c, 2, f"{m}-01", 20000)
    book(c, 2, "2026-03-15", -5000)
    book(c, 3, "2026-01-30", -90000)


def test_what_an_account_is_for_is_guessed_from_its_kind_name_and_bookings(client):
    household(client)
    account(client, 5, "Extra-Konto")
    roles = {a["id"]: a["role"] for a in store.accounts(client.conn)}
    assert roles == {1: "spending", 2: "investment", 3: "credit", 4: "spending", 5: "investment"}
    assert all(a["guessed"] for a in store.accounts(client.conn))


def test_the_accounts_menu_sets_what_it_is_for_and_removes_only_an_empty_one(client):
    household(client)
    d = client.get("/.well-known/hm-app.json").json()
    menu = client.get("/" + d["menu"], headers=GOV).json()
    assert hmcontract.app_menu_errors(menu) == []
    assert client.get("/api/menu", headers=H).status_code == 403
    items = {i["id"]: i for i in client.get("/api/menu/accounts", headers=GOV).json()["items"]}
    assert items["1"]["facts"]["role"] == "spending (guessed)" and items["1"]["actions"] == ["short", "closed", "role"]
    assert items["4"]["actions"] == ["short", "closed", "role", "remove"]

    assert client.post("/api/menu/accounts/2/role", headers=GOV, json={"role": "spending"}).status_code == 200
    assert client.post("/api/menu/accounts/2/role", headers=GOV, json={"role": "savings"}).status_code == 400
    items = {i["id"]: i for i in client.get("/api/menu/accounts", headers=GOV).json()["items"]}
    assert items["2"]["facts"]["role"] == "spending"

    assert client.post("/api/menu/accounts/1/remove", headers=GOV, json={"confirm": "remove"}).status_code == 400
    assert client.post("/api/menu/accounts/4/remove", headers=GOV, json={"confirm": "remove"}).status_code == 200
    assert "4" not in {i["id"] for i in client.get("/api/menu/accounts", headers=GOV).json()["items"]}


def test_trends_is_the_first_view_and_counts_the_spending_accounts(client):
    household(client)
    page = client.get("/?from=2026-01&to=2026-03", headers=H).text
    assert 'aria-current="page">Accounts</a>' in page
    pressed = dict(__import__("re").findall(r'accounts/(\d+)">.*?aria-pressed="(\w+)"', page))
    assert pressed == {"1": "true", "2": "false", "3": "false"}   # the empty one has no chip
    # out per month: the current account's eight payments only
    assert store.shown_accounts(client.conn, "anna") == {1, 4}


def test_an_account_chip_shows_or_leaves_out_its_account_for_that_person(client):
    household(client)
    r = client.post("/trends/accounts/2", headers=H, data={"q": "r=3m"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?r=3m"
    client.post("/trends/accounts/1", headers=H, data={"q": ""}, follow_redirects=False)
    assert store.shown_accounts(client.conn, "anna") == {2, 4}
    assert store.shown_accounts(client.conn, "ben") == {1, 4}
    assert client.post("/trends/accounts/9", headers=H, data={"q": ""}, follow_redirects=False).status_code == 303


def test_an_account_is_named_by_its_bank_and_account_number():
    assert store.account_label({"institution": "Musterbank Privat- und Geschäftskunden AG",
                                "iban": "DE43123456780001234567", "name": "Giro"}) == "Musterbank 1234567"
    assert store.account_label({"institution": "Spar-Bank Nord eG", "iban": "NL91ABNA0417164300", "name": "x"}) == "Spar-Bank Nord 17164300"
    assert store.account_label({"institution": "", "iban": None, "name": "Wallet"}) == "Wallet"


def test_a_chip_names_the_bank_in_a_word_and_the_ibans_last_four():
    short = lambda bank, iban="DE43123456780001234567", name="x": store.account_short({"institution": bank, "iban": iban, "name": name})  # noqa: E731
    assert short("Musterbank Privat- und Geschäftskunden AG") == "Muster 4567"
    assert short("VR-Bank Nord eG") == "VR 4567" and short("Nordbank") == "Nordbank 4567" and short("S-Broker") == "S-Broker 4567"
    assert short("Deutsche Bank AG") == "DE 4567" and store.account_short({"institution": "Beispiel Broker AG", "iban": None, "name": "Depot 1234567", "kind": "depot"}) == "Beispiel 4567"
    assert short("Muster AG", None) == "Muster" and short("", None, "Wallet") == "Wallet"


def test_an_account_without_an_iban_is_named_by_its_number_or_its_plan_and_holder():
    of = lambda **a: (store.account_short(a), store.account_label(a))  # noqa: E731
    assert of(institution="Deutsche Bank AG", kind="card", name="MasterCard 1234") == ("DE 1234", "Deutsche Bank 1234")
    assert of(institution="Beispiel Broker AG", kind="depot", name="Depot 1234567") == ("Beispiel 4567", "Beispiel Broker 1234567")
    plan = {"institution": "Muster AG", "kind": "bank"}
    assert of(**plan, name="BSAV - Altersversorgung", holder="Anna Beispiel") == ("BSAV Anna", "Muster BSAV Anna")
    assert of(**plan, name="BSAV 05550123", holder="Beispiel, Dr. Ben") == ("BSAV Ben", "Muster BSAV Ben")
    assert of(**plan, name="Sparplan", holder="Frau Anna Beispiel") == ("Muster Anna", "Muster Anna")
    assert of(**plan, name="Sparplan", holder="") == ("Muster", "Muster")


def test_two_accounts_with_the_same_last_four_show_the_digit_they_differ_in():
    acct = lambda i, iban, bank="VR-Bank Nord eG": {"id": i, "institution": bank, "iban": iban, "name": "Loan"}  # noqa: E731
    assert store.short_names([acct(1, "DE43123456780510000123"), acct(2, "DE17123456780520000123"),
                              acct(3, "DE43123456780001234567"), acct(4, None, ""), acct(5, None, "")]) == {
        1: "VR 1…0123", 2: "VR 2…0123", 3: "VR 4567", 4: "Loan", 5: "Loan"}


def test_accounts_draws_the_chips_then_the_charts(client):
    household(client)
    page = client.get("/?from=2026-01&to=2026-03", headers=H).text
    at = [page.index(x) for x in ('class="acct-chips"', 'id="charts"', "<h2>Balances", "<h2>In and out",
                                      "<h2>Out per group")]
    assert at == sorted(at)
    assert 'id="completeness"' in client.get("/missing", headers=H).text
    assert ">Bank 5678</button>" in page.split('class="acct-chips"')[1].split("</div>")[0]


def test_a_bar_on_trends_opens_search_with_what_it_stands_for(client):
    household(client)
    client.conn.execute("INSERT INTO category (slug, name, grp, source) VALUES ('food', 'Food', 'living', 'household')")
    client.conn.execute("UPDATE txn SET category = 'food' WHERE account_id = 1 AND amount_cents < 0 AND booking_date LIKE '2026-02%'")
    page = client.get("/?from=2026-01&to=2026-03", headers=H).text
    assert 'href="/search?from=2026-02&amp;to=2026-02&amp;way=out&amp;acct=1%2C4"' in page
    assert 'href="/search?from=2026-01&amp;to=2026-03&amp;way=out&amp;group=living&amp;acct=1%2C4"' in page

    found = client.get("/search?from=2026-02&to=2026-02&way=out&acct=1,4", headers=H).text
    assert found.count('<li id="t') == 8 and "8 bookings, together \u2212200.00" in found
    # each filter is a chip, and its × keeps the others
    assert 'href="/search?from=2026-02&amp;to=2026-02&amp;acct=1%2C4"' in found
    assert client.get("/search?from=2026-02&to=2026-02&acct=1", headers=H).text.count('<li id="t') == 9
    assert client.get("/search?from=2026-01&to=2026-03&way=out&group=living&acct=1", headers=H).text.count('<li id="t') == 8
    assert client.get("/search?from=2026-01&to=2026-03&way=out&group=other&acct=1", headers=H).text.count('<li id="t') == 16
    # a malformed filter is dropped, not an error
    assert client.get("/search?from=x&way=sideways&acct=1;2", headers=H).status_code == 200


def test_data_completeness_marks_each_month_a_statement_covers(client):
    import datetime as dt
    household(client)
    client.conn.execute("INSERT INTO document (sha256, filename, mime, size, kind, state, batch, added_by, via, added_at, updated_at, account_id, "
                        "period_from, period_to) VALUES ('a', 'a.pdf', 'application/pdf', 1, 'statement', 'accepted', 1, 'anna', "
                        "'ui', 0, 0, 1, '2026-01-01', '2026-01-31'), ('b', 'b.pdf', 'application/pdf', 1, 'statement', 'accepted', "
                        "1, 'anna', 'ui', 0, 0, 1, '2026-03-01', '2026-03-31')")
    rows = {r["id"]: r for r in store.completeness(client.conn, store.accounts(client.conn), dt.date(2026, 4, 10))}
    assert set(rows) == {1, 2, 3}
    assert rows[1]["months"] == {"2026-01": "ok", "2026-02": "gap", "2026-03": "ok", "2026-04": "gap"}
    assert rows[1]["years"] == [2026] and rows[1]["label"] == "Bank 9012345678"
    got = client.get("/api/trends/completeness", headers=H).json()
    assert [(a["id"], a["short"], a["label"], a["role"]) for a in got["accounts"]][0] == (1, "Bank 5678", "Bank 9012345678", "spending")
    assert got["accounts"][0]["months"]["2026-02"] == "gap" and got["missing"] == store.months_missing(got["accounts"])
    assert client.get("/api/trends/completeness").status_code == 401


def _statement(conn, key, frm, to, opening, closing, aid=1):
    conn.execute("INSERT INTO document (sha256, filename, mime, size, kind, state, batch, added_by, via, added_at, updated_at, account_id, "
                 "period_from, period_to, opening_cents, closing_cents) VALUES (?, 'a.pdf', 'application/pdf', 1, 'statement', "
                 "'accepted', 1, 'anna', 'ui', 0, 0, ?, ?, ?, ?, ?)", (key, aid, frm, to, opening, closing))


def test_a_short_gap_is_covered_only_when_the_balances_meet_to_the_cent(client):
    """A bank's January statement can end on Friday the 30th; the 31st is in none."""
    import datetime as dt
    account(client, 1, "Giro")
    _statement(client.conn, "a", "2026-01-01", "2026-01-30", 100, 574422)
    _statement(client.conn, "b", "2026-02-01", "2026-02-27", 574422, 636635)
    _statement(client.conn, "c", "2026-03-01", "2026-03-31", 636636, 700000)     # a cent off: a booking is missing
    _statement(client.conn, "d", "2026-04-07", "2026-04-30", 700000, 700000)     # meets, but six days
    months = lambda: store.completeness(client.conn, store.accounts(client.conn), dt.date(2026, 4, 30))[0]["months"]  # noqa: E731
    gaps = lambda: client.get("/api/series/balance?from=2026-01&to=2026-04", headers=H).json()["lines"][0]["gaps"]  # noqa: E731
    assert months() == {"2026-01": "ok", "2026-02": "gap", "2026-03": "ok", "2026-04": "gap"}
    assert gaps() == [["2026-02-28", "2026-02-28"], ["2026-04-01", "2026-04-06"]]
    runtime.use({"gap_days": 6})
    assert months()["2026-04"] == "ok" and months()["2026-02"] == "gap"
    runtime.use({"gap_days": 0})
    assert months()["2026-01"] == "gap" and len(gaps()) == 3
    runtime.reset()


def test_a_closed_account_is_counted_up_to_its_last_day(client):
    import datetime as dt
    account(client, 1, "Giro")
    _statement(client.conn, "a", "2025-01-01", "2025-02-10", 100, 0)
    row = lambda: store.completeness(client.conn, store.accounts(client.conn), dt.date(2026, 4, 30))[0]  # noqa: E731
    put = lambda aid, v: client.post(f"/api/menu/accounts/{aid}/closed", headers=GOV, json={"closed": v}).status_code  # noqa: E731
    assert store.months_missing([row()]) == 15 and row()["years"] == [2025, 2026]
    assert put(1, "2025-02-10") == 200
    assert row()["months"] == {"2025-01": "ok", "2025-02": "ok"} and row()["years"] == [2025] and row()["closed_on"] == "2025-02-10"
    assert client.get("/api/menu/accounts", headers=GOV).json()["items"][0]["facts"]["closed"] == "2025-02-10"
    assert client.get("/api/series/balance?from=2025-01&to=2025-12", headers=H).json()["lines"][0]["gaps"] == []
    # refused: no day, a day to come, a day before a booking, an unknown account
    client.conn.execute("INSERT INTO txn (account_id, booking_date, amount_cents, currency, dedup_key, accepted_by, "
                        "created_at) VALUES (1, '2025-02-05', -100, 'EUR', 'k', 'anna', 0)")
    assert [put(1, v) for v in ("10.02.2025", "2025-02-30", "2999-01-01", "2025-02-04")] == [400] * 4 and put(99, "2025-03-01") == 404
    # a booking that arrives later shows the account lived on
    client.conn.execute("UPDATE txn SET booking_date = '2025-03-05'")
    assert row()["months"]["2025-03"] == "gap" and "2025-04" not in row()["months"]
    assert put(1, "") == 200 and store.months_missing([row()]) == 15
    assert client.post("/api/menu/accounts/1/closed", headers=H, json={"closed": ""}).status_code == 403


def test_a_short_name_set_in_the_menu_holds_everywhere_and_empty_returns_to_the_rule(client):
    household(client)
    account(client, 5, "Loan part 1", kind="loan", iban="DE43123456781000000123")
    account(client, 6, "Loan part 2", kind="loan", iban="DE43123456782000000123")
    put = lambda aid, v: client.post(f"/api/menu/accounts/{aid}/short", headers=GOV, json={"short": v}).status_code  # noqa: E731
    short = lambda: {a["id"]: a["short"] for a in client.get("/api/trends/accounts", headers=H).json()["accounts"]}  # noqa: E731
    ruled = short()
    assert put(1, "  Our \n house  ") == 200 and short() == {**ruled, 1: "Our house"}
    facts = {i["id"]: i["facts"] for i in client.get("/api/menu/accounts", headers=GOV).json()["items"]}
    assert facts["1"]["short"] == "Our house" and facts["5"]["short"] == ruled[5]
    page = client.get("/?from=2026-01&to=2026-03", headers=H).text
    assert '>Our house</button>' in page and 'title="Bank 9012345678">Our house</span>' in client.get("/missing", headers=H).text
    assert client.get("/api/accounts", headers=H).json()["accounts"]
    assert {a["id"]: a["short"] for a in client.get("/api/accounts", headers=H).json()["accounts"]} == short()

    # a name another account has, in any case, is refused; its twin keeps the digit it is told apart by
    assert put(5, "our HOUSE") == 400 and put(5, ruled[6]) == 400 and put(5, "x" * 25) == 400 and put(99, "x") == 404
    assert put(5, "House loan") == 200 and short()[6] == ruled[6]
    # empty returns to the rule, and so does saving the rule's own name: it follows a later change
    assert put(1, "") == 200 and put(5, ruled[5]) == 200 and short() == ruled
    assert not client.conn.execute("SELECT 1 FROM fin_account WHERE short_name IS NOT NULL").fetchone()
    assert client.post("/api/menu/accounts/1/short", headers=H, json={"short": "x"}).status_code == 403


def test_what_needs_a_look_names_its_page(client):
    did = client.conn.execute("INSERT INTO document (sha256, filename, mime, size, kind, state, batch, added_by, via, added_at, updated_at) VALUES "
                              "('a', 'a.pdf', 'application/pdf', 1, 'other', 'accepted', 1, 'anna', 'ui', 0, 0)").lastrowid
    client.conn.execute("INSERT INTO proposal (id, document_id, data, state, created_at) VALUES (7, ?, '{}', 'open', 0)", (did,))
    url = lambda i: store.attention_url(client.conn, i)  # noqa: E731
    assert url("proposal:7") == f"documents/{did}" and url("reminder:99") is None
    assert url("deviation:2026-03:food") == "search?from=2026-03&to=2026-03&way=out&group=food"
    assert (url("loan:3"), url("position:1:2"), url("security:4")) == ("loans/3", "portfolio#statements", "/_hmc/registry/hmfin/menu/securities")
    assert client.get("/api/attention", headers=H).status_code == 200
    assert client.get("/api/portfolio/securities", headers=H).json() == {"securities": []}


def test_a_person_sets_the_accounts_trends_shows_and_the_web_draws_them(client):
    household(client)
    rows = {a["id"]: a for a in client.get("/api/trends/accounts", headers=H).json()["accounts"]}
    assert rows[1] == {"id": 1, "short": "Bank 5678", "name": "Bank 9012345678", "role": "spending", "currency": "EUR",
                       "bookings": True, "shown": True}
    assert (rows[2]["shown"], rows[4]["bookings"]) == (False, False)
    for _ in range(2):   # the state, not a toggle: a repeated request changes nothing
        r = client.put("/api/trends/accounts/2", headers=H, json={"shown": True})
        assert r.status_code == 200 and r.json()["shown"] is True
    client.put("/api/trends/accounts/1", headers=H, json={"shown": False})
    assert store.shown_accounts(client.conn, "anna") == {2, 4} and store.shown_accounts(client.conn, "ben") == {1, 4}
    page = client.get("/?from=2026-01&to=2026-03", headers=H).text
    assert 'accounts/1"><input type="hidden" name="q" value="from=2026-01&amp;to=2026-03"><button type="submit" class="acct-chip" aria-pressed="false"' in page

    assert client.put("/api/trends/accounts/9", headers=H, json={"shown": True}).status_code == 404
    assert client.put("/api/trends/accounts/1", headers=H, json={"shown": 1}).status_code == 400
    assert client.put("/api/trends/accounts/1", headers=H, content="shown=1").status_code == 415
    assert client.get("/api/trends/accounts").status_code == 401
