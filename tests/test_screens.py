"""The screens of design C (docs/architecture.md, "Reading and acceptance"): Month, Document, Plan, Search.
Every figure is invented (tests/fake.py)."""
import datetime as dt
import re
from pathlib import Path

import fake
import pytest
from conftest import auth, drain, up

from hmfin import budget, runtime
from test_engine import feed

H = auth("anna")
NOW = dt.date(2026, 7, 10)


@pytest.fixture
def year(modelled, monkeypatch):
    """Six statements read, a clock in July, and the plan detected from them."""
    feed(modelled, range(1, 7))
    monkeypatch.setattr(budget, "today", lambda: NOW)
    return modelled


def post(c, path, **form):
    return c.post(path, headers=H, data=form, follow_redirects=False)


def location(r) -> str:
    assert r.status_code == 303, r.text[:200]
    return r.headers["location"]


def test_every_page_is_200_signed_in(year):
    c = year
    for path in ("/", "/?m=2026-03", "/?m=2027-01", "/plan", "/search", "/search?q=miete", "/search?q=zzz",
                 "/documents/1", "/documents/1?rows=1", "/transactions/1"):
        r = c.get(path, headers=H)
        assert r.status_code == 200, path
        assert r.text.index("<hm-bar") < r.text.index("<main"), path   # first in the body: it renews the cookie
    assert c.get("/?m=nope", headers=H, follow_redirects=False).status_code == 303
    assert c.get("/documents/999", headers=H).status_code == 404


def test_the_account_menu_is_four_items_in_order_on_every_page(year):
    """Operator, 2026-12-07 (hmkit blocks/ui.md): Account, About, Reload, Sign out and nothing else, a
    <details> so it opens with JavaScript off, Reload hidden until the script runs."""
    for path in ("/", "/plan", "/trends", "/search", "/documents/1", "/about"):
        t = year.get(path, headers=H).text
        assert t.count('<details class="hdr-menu acct">') == 1, path
        menu = t[t.index('hdr-menu acct"'):].split("</details>")[0]
        assert re.findall(r'role="menuitem"[^>]*>([^<]+)<', menu) == ["Account", "About", "Reload", "Sign out"], path
        assert 'href="/_hmc/account"' in menu and 'action="/_hmc/logout"' in menu, path
        assert 'data-reload hidden>' in menu, path
        assert t.index("</header>") > t.index('hdr-menu acct"') > t.index("<h1>"), path   # far right of the bar
    # App settings (hmkit 7.04.0): HMC's page for hmfin, for a person HMC lists as hmfin's admin only
    from hmfin import runtime
    who = "anna"   # H is anna's token
    runtime.STATE.people = [{"handle": who, "display": who, "level": "admin"}]
    try:
        menu = year.get("/", headers=H).text
        menu = menu[menu.index('hdr-menu acct"'):].split("</details>")[0]
        assert re.findall(r'role="menuitem"[^>]*>([^<]+)<', menu) == ["Account", "About", "App settings", "Reload", "Sign out"]
        assert 'href="/_hmc/registry/hmfin"' in menu
    finally:
        runtime.STATE.people = []
    # the sections: Accounts first
    t = year.get("/", headers=H).text
    assert re.findall(r'<a href="[^"]*"[^>]*>(\w+)</a>', re.findall(r'<nav class="pill".*?</nav>', t, re.S)[0]) == [
        "Accounts", "Invest", "Plan", "Papers"]


def test_about_shows_the_version_and_is_not_cached(year):
    r = year.get("/about", headers=H)
    ver = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert f'id="about-version">{ver}<' in r.text and "How to use it" in r.text


def test_no_grant_no_page(year):
    c = year
    for path in ("/", "/plan", "/search", "/documents/1", "/about"):
        assert c.get(path, headers=auth("stranger")).status_code == 403
        r = c.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
        assert r.status_code == 401 and "/_hmc/login?next=" + path in r.text
    for path in ("/upload", "/plan/1", "/documents/1/accept", "/documents/1/read-again", "/documents/1/discard",
                 "/transactions/1/category"):
        assert c.post(path, headers=auth("stranger")).status_code == 403
        assert c.post(path).status_code == 401


def test_no_inline_script_or_style(year):
    c = year
    c.conn.execute("INSERT INTO reminder (kind, on_date, text, created_at) VALUES ('due', '2026-07-20', 'Pay Heizung', 0)")
    for path in ("/", "/?m=2026-03", "/plan", "/search?q=a", "/documents/1?rows=1"):
        html = c.get(path, headers=H).text
        assert not re.search(r"<style|\sstyle\s*=", html, re.I), path
        assert not re.search(r"<script(?![^>]*\ssrc=)", html, re.I), path
        assert not re.search(r"\son[a-z]+\s*=", html, re.I), path
        assert not re.search(r"javascript:", html, re.I), path
    assert "script-src 'self'" in c.get("/", headers=H).headers["content-security-policy"]


def test_papers_holds_what_needs_a_look_and_every_document(year):
    c = year
    t = c.get("/papers", headers=H).text
    assert "<h1>HMFin</h1>" in t and 'data-upload' in t and 'aria-current="page">Papers' in t
    n = c.conn.execute("SELECT count(*) FROM document WHERE state != 'discarded'").fetchone()[0]
    assert t.count('class="row-link" href="/documents/') == n and 'data-context="June 2026"' in t
    assert "accepted automatically" in t
    assert "Needs a look" not in t and "Projected month end" not in t
    # a notice further out than 14 days is listed once, without a link when no paper carries it
    runtime.STATE.settings["remind_days"] = 30     # HMC's copy changed
    c.conn.execute("INSERT INTO reminder (kind, on_date, text, created_at) VALUES ('notice', '2026-08-05', 'Cancel Mobilfunk', 0)")
    t = c.get("/papers", headers=H).text
    assert "Needs a look, 1" in t and "Cancel Mobilfunk" in t
    first = c.get("/", headers=H).text
    assert 'class="looks" href="/papers"' in first and "Needs a look, 1" in first and "Cancel Mobilfunk" not in first
    assert c.get("/api/months/2026-07", headers=H).status_code == 200   # the month's numbers stay


def test_the_time_range_picker(year):
    c = year
    t = c.get("/?r=3m", headers=H).text
    assert '<p id="context">Last 3 months</p>' in t and 'aria-checked="true" href="/?r=3m">Last 3 months' in t
    first, last = t.split('<select name="fm"')[1].split('<select name="tm"')
    assert '<option value="05" selected>May</option>' in first and '<option value="2026" selected>' in first
    assert '<option value="07" selected>Jul</option>' in last and 'type="month"' not in t
    assert 'href="/?from=2026-02&amp;to=2026-04"' in t and 'href="/?from=2026-08&amp;to=2026-10"' in t
    t = c.get("/?from=2026-01&to=2026-03", headers=H).text
    assert '<p id="context">January 2026 to March 2026</p>' in t
    r = c.get("/?from=2026-05&to=2026-01", headers=H, follow_redirects=False)
    assert r.status_code == 303
    t = c.get("/?fm=01&fy=2026&tm=03&ty=2026", headers=H).text       # the From and To lists
    assert '<p id="context">January 2026 to March 2026</p>' in t
    assert t.split('id="context">')[1][:30] == c.get("/?fm=03&fy=2026&tm=01&ty=2026", headers=H).text.split('id="context">')[1][:30]
    assert c.get("/?fm=1&fy=2026&tm=x&ty=2026", headers=H, follow_redirects=False).status_code == 303
    for r, words in (("3y", "Last 3 years"), ("5y", "Last 5 years"), ("10y", "Last 10 years")):
        for path in ("/", "/portfolio"):
            assert f'<p id="context">{words}</p>' in c.get(f"{path}?r={r}", headers=H).text
    t = c.get("/trends?r=6m", headers=H).text
    assert '<p id="context">Last 6 months</p>' in t and t.count("<h1") == 1


def test_a_failed_check_is_looked_at_and_accepted_anyway(year):
    c = year
    feed(c, [7], {7: {"closing_error": "0.01"}})   # one cent off
    did = max(int(i) for i in re.findall(r"/documents/(\d+)", c.get("/papers", headers=H).text))
    assert c.get(f"/api/documents/{did}", headers=H).json()["state"] == "proposed"
    home = c.get("/papers", headers=H).text
    assert "Needs a look" in home and f'href="/documents/{did}"' in home and "balance" in home
    assert "which category" not in home.lower() and "<select" not in home

    page = c.get(f"/documents/{did}", headers=H).text
    assert 'class="failed"' in page and 'aria-label="failed"' in page and 'aria-label="ok"' in page
    assert "Accept anyway" in page and "Discard" in page
    assert "<select" not in page and "category" not in page.lower().replace("category=", "")
    n = int(re.search(r"Show all (\d+) rows", page).group(1))
    assert n > 10 and "<ul class=\"rows\">" not in page          # collapsed
    assert page.count('<li class="rows"') == 0
    full = c.get(f"/documents/{did}?rows=1", headers=H).text
    assert full.count('<ul class="rows">') == 1 and "Hide the rows" in full
    assert f'href="/api/documents/{did}/file"' in page             # Open the file

    r = post(c, f"/documents/{did}/accept")
    assert location(r).startswith(f"/documents/{did}?msg=Accepted")
    d = c.get(f"/api/documents/{did}", headers=H).json()
    assert d["state"] == "accepted" and d["accepted_by"] == "anna"
    after = c.get(location(r), headers=H).text          # the redirect, with its message
    assert "Accept anyway" not in after and "Accepted: " in after and "Discard" not in after
    assert "Needs a look" not in c.get("/", headers=H).text
    # a second press is a message, not an error page
    assert "nothing%20is%20waiting" in location(post(c, f"/documents/{did}/accept")).replace("+", "%20")


def test_read_again_puts_a_waiting_reading_back_in_the_queue(year):
    c = year
    feed(c, [7], {7: {"closing_error": "0.01"}})
    did = c.get("/api/documents?state=proposed", headers=H).json()["documents"][0]["id"]
    assert "Read again" in c.get(f"/documents/{did}", headers=H).text
    assert location(post(c, f"/documents/{did}/read-again")).startswith(f"/documents/{did}?msg=Reading")
    d = c.get(f"/api/documents/{did}", headers=H).json()
    assert d["state"] == "waiting" and d["proposal"]["state"] == "open"
    drain(c)
    assert c.get(f"/api/documents/{did}", headers=H).json()["state"] == "proposed"
    # an accepted document has no reading left to redo
    jan = c.get("/api/documents?state=accepted", headers=H).json()["documents"][0]["id"]
    assert "nothing%20is%20waiting" in location(post(c, f"/documents/{jan}/read-again")).replace("+", "%20")


def test_discard_keeps_the_file_and_the_record_clean(year):
    c = year
    feed(c, [7], {7: {"closing_error": "0.01"}})
    did = c.get("/api/documents?state=proposed", headers=H).json()["documents"][0]["id"]
    before = len(c.get("/api/transactions?limit=1000", headers=H).json()["transactions"])
    assert location(post(c, f"/documents/{did}/discard")).startswith("/?msg=Discarded")
    assert c.get(f"/api/documents/{did}", headers=H).json()["state"] == "discarded"
    assert c.get(f"/api/documents/{did}/file", headers=H).status_code == 200
    assert len(c.get("/api/transactions?limit=1000", headers=H).json()["transactions"]) == before
    assert "Accept anyway" not in c.get(f"/documents/{did}", headers=H).text


def test_a_form_from_another_site_is_refused(year):
    c = year
    evil = {**H, "Sec-Fetch-Site": "cross-site"}
    for path in ("/plan/1", "/documents/1/accept", "/documents/1/discard", "/transactions/1/category", "/upload"):
        assert c.post(path, headers=evil, data={"x": "1"}).status_code == 403, path
    assert c.get("/api/plan", headers=H).json()["plan"][0]["edited"] is False
    # the same site, and a browser that sends nothing, pass the guard
    assert c.post("/plan/1", headers={**H, "Sec-Fetch-Site": "same-origin"}, data={"amount": "1"},
                  follow_redirects=False).status_code == 303


def test_upload_goes_through_the_ingest_path_as_ui(modelled):
    c = modelled
    pdf = fake.statement(2026, 1)
    r = c.post("/upload", headers=H, files=[("file", ("auszug.pdf", pdf, "application/pdf"))], follow_redirects=False)
    assert location(r).startswith("/papers?msg=1+sent+to+be+read")
    doc = c.get("/api/documents", headers=H).json()["documents"][0]
    assert doc["state"] == "waiting" and doc["added_by"] == "anna"
    assert c.conn.execute("SELECT via FROM document").fetchone()[0] == "ui"
    ev = c.get("/api/hm/events", headers=auth("hmc")).json()["events"]
    assert [(e["type"], e["via"]) for e in ev] == [("added", "ui")]
    drain(c)
    assert c.get("/api/documents/1", headers=H).json()["state"] == "accepted"
    # the same bytes again, a type that is not accepted, and no file at all
    r = c.post("/upload", headers=H, files=[("file", ("again.pdf", pdf, "application/pdf")),
                                            ("file", ("x.txt", b"\x00\x01 not text \xff", "text/plain"))], follow_redirects=False)
    msg = location(r)
    assert "1+already+held" in msg and "not+taken%3A+x.txt" in msg
    assert location(c.post("/upload", headers=H, data={}, follow_redirects=False)).endswith("Choose+a+file+first.")
    assert len(c.get("/api/documents", headers=H).json()["documents"]) == 1
    assert "Choose a file first." in c.get("/?msg=Choose a file first.", headers=H).text


def test_a_person_edits_the_plan_from_its_page(year):
    c = year
    page = c.get("/plan", headers=H).text
    assert "Vermieter Muster" in page and "Monthly" in page and "Housing" in page and "next" in page
    assert c.get("/plan?all=1", headers=H).text.count('<details class="edit">') == len(c.get("/api/plan", headers=H).json()["plan"])
    rent = next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["counterparty"] == "Vermieter Muster")
    r = post(c, f"/plan/{rent['id']}", amount="900,50", cadence="quarterly", active="1")
    assert location(r).startswith("/plan?msg=Saved") and location(r).endswith(f"#p{rent['id']}")
    now = next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["id"] == rent["id"])
    assert now["amount"] == -90050 and now["cadence"] == "quarterly" and now["edited"] and now["active"]
    assert "your edit" in c.get("/plan", headers=H).text
    r = post(c, f"/plan/{rent['id']}", amount="900.50", cadence="monthly", active="0")
    assert location(r).startswith("/plan?all=1&msg=Saved"), "a paused payment is shown where it now stands"
    assert next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["id"] == rent["id"])["active"] is False
    assert "paused</span>" in c.get("/plan?all=1", headers=H).text and "Vermieter Muster" not in c.get("/plan", headers=H).text
    # a bad figure is a message and changes nothing
    r = post(c, f"/plan/{rent['id']}", amount="abc", cadence="monthly", active="1")
    assert "number+other+than+zero" in location(r)
    assert post(c, "/plan/999", amount="1", cadence="monthly", active="1").status_code == 303
    assert next(p for p in c.get("/api/plan", headers=H).json()["plan"] if p["id"] == rent["id"])["amount"] == -90050


def test_plan_projects_the_next_date_without_shifting_the_month_end(client, monkeypatch):
    c = client
    c.conn.execute("INSERT INTO fin_account (id, name, kind, created_at) VALUES (1, 'Fixture account', 'bank', 0)")
    c.conn.execute("""INSERT INTO recurring
        (id, account_id, key, sign, counterparty, grp, amount_cents, cadence, first_on, last_on, next_on, created_at)
        VALUES (1, 1, 'active', -1, 'Fixture payment', 'housing', -662466, 'monthly',
                '2025-03-31', '2026-01-31', '2026-02-28', 0),
               (2, 1, 'ended', -1, 'Ended payment', 'housing', -100, 'monthly',
                '2025-03-31', '2026-01-31', '2026-02-28', 0)""")
    c.conn.execute("UPDATE recurring SET ended_on = '2026-02-28' WHERE id = 2")
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 3, 10))
    plans = {p["id"]: p for p in c.get("/api/plan", headers=H).json()["plan"]}
    assert plans[1]["next_on"] == "2026-03-31" and plans[2]["next_on"] is None
    page = c.get("/plan?all=1", headers=H).text
    assert "31.03.2026" in page and "28.02.2026" not in page and "−6.624,66\u00a0€" in page
    updated = c.put("/api/plan/1", headers=H, json={"amount": "12.34"})
    assert updated.status_code == 200 and updated.json()["next_on"] == "2026-03-31"


def test_search_shows_bookings_and_a_category_change_makes_a_rule(year):
    c = year
    page = c.get("/search?q=Backerei", headers=H).text
    assert "Nothing matches" in page
    page = c.get("/search?q=B%C3%A4ckerei", headers=H).text
    assert "Bäckerei Korn" in page and "<select" not in page
    tid = int(re.search(r'<li id="t(\d+)"', page).group(1))
    assert f'href="/transactions/{tid}?q=B%C3%A4ckerei"' in page
    one = c.get(f"/transactions/{tid}?q=B%C3%A4ckerei", headers=H).text
    assert 'class="autosubmit"' in one and "correction in passing" in one and f'href="/search?q=B%C3%A4ckerei#t{tid}"' in one
    assert not [r for r in c.get("/api/rules", headers=H).json()["rules"] if "korn" in r["key"]]
    r = post(c, f"/transactions/{tid}/category", q="Bäckerei", category="living.groceries")
    loc = location(r)
    assert loc.startswith("/search?q=B%C3%A4ckerei&msg=") and loc.endswith(f"#t{tid}")
    t = next(x for x in c.get("/api/transactions?q=B%C3%A4ckerei", headers=H).json()["transactions"] if x["id"] == tid)
    assert t["category"] == "living.groceries"
    rule = [x for x in c.get("/api/rules", headers=H).json()["rules"] if x["category"] == "living.groceries" and "korn" in x["key"]]
    assert len(rule) == 1 and rule[0]["active"]
    assert "later payments of Bäckerei Korn" in c.get(loc, headers=H).text.replace("&#x27;", "'")
    # an unknown category changes nothing and says so
    assert "known+category" in location(post(c, f"/transactions/{tid}/category", q="", category="nope"))
    assert c.get("/search", headers=H).text.count('<li id="t') == 60                 # no query: the newest
    assert location(post(c, "/transactions/99999/category", category="living.groceries")).startswith("/search?msg=")


def test_a_booking_has_a_page_of_its_own(year):
    c = year
    r = c.get("/transactions/1", headers=H, follow_redirects=False)
    assert r.status_code == 200 and "/search?q=" in r.text and 'action="/transactions/1/category"' in r.text and r.text.count("<h1") == 1
    assert c.get("/transactions/99999", headers=H).status_code == 404


def test_empty_household_pages_say_what_to_do(client):
    c = client
    assert all("Nothing here yet" in c.get(p, headers=H).text and "Upload a document" in c.get(p, headers=H).text for p in ("/", "/papers"))
    assert "No investments yet" in c.get("/portfolio", headers=H).text
    assert "Nothing recurring found yet" in c.get("/plan", headers=H).text
    assert "No bookings yet" in c.get("/search", headers=H).text


def test_mounted_pages_use_the_base_path(mounted):
    t = mounted.get("/hmfin/", headers=H).text
    assert 'href="/hmfin/plan"' in t and 'action="/hmfin/upload"' in t and "/hmfin/static/app.css?v=" in t
    r = mounted.post("/hmfin/upload", headers=H, data={}, follow_redirects=False)
    assert r.headers["location"].startswith("/hmfin/papers?msg=")


def test_search_takes_words_in_any_order_and_an_amount_range(year):
    from hmfin import store, web
    c = year
    conn = c.app.state.conn
    one = store.transactions(conn, "Bäckerei Korn")
    assert one and store.transactions(conn, "Korn Bäckerei") == one
    some = store.transactions(conn, "", least=2000, most=10000, limit=1000)
    assert some and all(2000 <= abs(r["amount"]) <= 10000 for r in some)
    least, most = web.AMOUNT_STOPS.index(20), web.AMOUNT_STOPS.index(100)
    page = c.get(f"/search?least={least}&most={most}", headers=H).text
    assert 'type="range" name="least"' in page and f'value="{least}"' in page and "Nothing matches" not in page
    # A category set from a narrowed list comes back to the same list.
    tid = int(re.search(r'<li id="t(\d+)"', page).group(1))
    loc = location(post(c, f"/transactions/{tid}/category", least=str(least), most=str(most), category="living.groceries"))
    assert loc.startswith(f"/search?least={least}&most={most}&msg=")


def test_the_flow_chart_keeps_the_largest_month_as_its_scale():
    from hmfin import web
    cash = {"lines": [{"key": "in", "currency": "EUR", "points": [["2023-12", 3_020_000]]},
                      {"key": "out", "currency": "EUR", "points": [["2023-09", -2_149_900]]}]}
    assert web.flow_peak(cash) == 3_500_000
    assert web.flow_peak({"lines": []}) == 0


def test_the_document_page_shows_the_first_page_and_opens_the_file(year):
    c = year
    page = c.get("/documents/1", headers=H).text
    assert 'src="/api/documents/1/first-page"' in page and page.count(">Open the file<") == 1
    r = c.get("/api/documents/1/first-page", headers=H)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:3] == b"\xff\xd8\xff"
    assert c.get("/api/documents/1/first-page").status_code in (401, 403)
    did = up(c, b"Payment schedule\n<b>first</b> rate 100 EUR on 1 March", "note.txt", mime="text/plain").json()["from"]["uri"].rsplit("/", 1)[1]
    text = c.get(f"/documents/{did}", headers=H).text
    assert "&lt;b&gt;first&lt;/b&gt;" in text and "first-page\"" in text
    assert c.get(f"/api/documents/{did}/first-page", headers=H).status_code == 404


def test_a_picture_is_drawn_upright_and_small():
    import io

    from hmfin import reader
    from PIL import Image
    exif = Image.Exif()
    exif[0x0112] = 6                                             # a phone held upright: rotate by 90 degrees
    buf = io.BytesIO()
    Image.new("RGB", (4000, 3000), "white").save(buf, "JPEG", exif=exif)
    img = Image.open(io.BytesIO(reader.first_page(buf.getvalue(), "image/jpeg")))
    assert img.height == reader.MAX_SIDE and img.width < img.height
    for mime in ("image/png", "application/pdf"):
        with pytest.raises(reader.Unreadable):
            reader.first_page(b"not one", mime)


def test_a_document_being_read_refreshes_until_it_is_read(year):
    c = year
    assert 'id="wait"' not in c.get("/documents/1", headers=H).text
    c.conn.execute("UPDATE document SET state = 'reading' WHERE id = 1")
    page = c.get("/documents/1", headers=H).text
    assert 'data-state="reading"' in page and ">Refresh</a>" in page and 'href="/documents/1"' in page


def test_next_goes_round_the_waiting_documents_then_down_the_list(year):
    from hmfin import store
    conn = year.conn
    assert [store.next_document(conn, d) for d in (6, 2, 1)] == [5, 1, None]     # nothing waits
    conn.execute("UPDATE proposal SET state = 'open' WHERE document_id IN (2, 5)")
    conn.execute("UPDATE document SET state = 'proposed' WHERE id IN (2, 5)")
    assert [store.next_document(conn, d) for d in (6, 5, 4, 2, 1)] == [5, 2, 2, 5, 5]
    assert '<a class="btn btn-quiet" href="/documents/2">Next ›</a>' in year.get("/documents/5", headers=H).text


def test_the_sections_share_one_header(year):
    for path, on in (("/", "Accounts"), ("/portfolio", "Invest"), ("/plan", "Plan"), ("/papers", "Papers"), ("/tax", "Papers")):
        t = year.get(path, headers=H).text
        assert "<h1>HMFin</h1>" in t and t.count("<h1") == 1 and f'aria-current="page">{on}</a>' in t, path
        assert 'class="b findbtn"' in t and "data-upload" in t and 'id="quick"' in t, path
    for path in ("/documents/1", "/about", "/missing", "/papers/new", "/transactions/1"):
        t = year.get(path, headers=H).text
        assert 'class="b back"' in t and 'class="pill"' not in t and t.count("<h1") == 1, path


def test_papers_by_kind_sender_and_page(year, monkeypatch):
    from hmfin import web
    c = year
    c.conn.execute("UPDATE document SET kind = 'invoice', counterparty = 'City water', doc_date = '2026-02-03' WHERE id = 2")
    t = c.get("/papers?kind=invoice", headers=H).text
    assert t.count('class="row-link" href="/documents/') == 1 and "City water" in t and "Invoices, newest first" in t and 'class="dot"' in t
    t = c.get("/papers?order=sender", headers=H).text
    assert t.index('data-context="City water"') < t.index('data-context="No sender"')
    monkeypatch.setattr(web, "PAPERS", 2)
    t = c.get("/papers", headers=H).text
    assert t.count('class="row-link" href="/documents/') == 2 and 'href="/papers?after=2"' in t
    assert c.get("/papers?after=2", headers=H).text.count('class="row-link" href="/documents/') == 2


def test_search_finds_papers_with_payments(year):
    c = year
    c.conn.execute("UPDATE document SET kind = 'invoice', counterparty = 'City water', doc_date = '2026-02-03' WHERE id = 2")
    t = c.get("/search?q=water+city", headers=H).text
    assert "Papers, 1" in t and 'href="/documents/2"' in t
    assert "Papers, 1" not in c.get("/search?q=water+city&least=3", headers=H).text, "an amount limit is about payments"


def test_the_plan_adds_up_to_a_month(year):
    t = year.get("/plan", headers=H).text
    want = sum(round(x["amount"] / {"monthly": 1, "quarterly": 3, "yearly": 12}[x["cadence"]])
               for x in year.get("/api/plan", headers=H).json()["plan"] if x["active"] and not x["ended_on"])
    from hmfin import web
    assert web.eur(want) in t.split('class="sums"')[1].split("</dl>")[0]
