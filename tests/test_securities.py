"""Shares and ISINs: a share is stored by the name its paper prints, its ISIN guessed or missing until a
person sets it in HMC's settings; and a depot statement listing its purchases read as an account of units."""
import datetime as dt
import sqlite3

import fake
import pytest
from conftest import auth, drain, up

from hmfin import budget, db, portfolio, store, worker

H, GOV = auth("anna"), {**auth("hmc"), "Content-Type": "application/json"}
DIV = [("2025-02-21", "dividend", "", fake.SHARE, "5.5", "5.00", "0", "1.32")]
SOLD = [("2026-05-04", "sell", "", fake.SHARE, "9.5", "430.00", "0", "0")]


def units(conn):
    return {h["name"]: h["quantity"] for h in portfolio.holdings(conn) if h["quantity_micro"]}


def rows(c):
    return c.get("/api/menu/securities", headers=GOV).json()["items"]


def waiting(c):
    return [i["text"] for i in c.get("/api/attention", headers=H).json()["items"] if i["id"].startswith("security:")]


def test_a_share_without_an_isin_is_stored_and_its_guess_confirmed(modelled):
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655", DIV, guess=fake.FUND_A), "plan-2025.pdf")
    drain(c)
    d = c.get("/api/documents/1", headers=H).json()
    assert d["state"] == "accepted", d["checks"]
    assert units(c.conn) == {fake.SHARE: "18.655"}
    h = portfolio.holdings(c.conn)[0]
    assert h["isin"] is None and h["price_source"] == "statement" and h["dividends_cents"] == 500
    assert h["cost_cents"] == 22000 + 35847 + 27000      # 7.155 x 50.10 = 358.4655
    # a guess is no ISIN: nothing is looked up by it
    from hmfin import prices
    assert prices.held(c.conn) == {}
    assert waiting(c) == [f"{fake.SHARE}: confirm its ISIN, {fake.FUND_A} is a guess"]
    page = c.get("/papers", headers=H).text
    assert 'href="/_hmc/registry/hmfin/menu/securities"' in page
    assert "no ISIN yet" in c.get("/portfolio", headers=H).text

    row = rows(c)[0]
    assert (row["title"], row["facts"]["isin"], row["actions"]) == (fake.SHARE, fake.FUND_A, ["confirm", "name"])
    assert c.get("/api/menu/securities", headers=H).status_code == 403
    assert c.post(f"/api/menu/securities/{row['id']}/isin", headers=H, json={"isin": fake.FUND_A}).status_code == 403
    assert c.post(f"/api/menu/securities/{row['id']}/isin", headers=GOV, json={"isin": "DE0005140009"}).status_code == 400
    assert c.post(f"/api/menu/securities/{row['id']}/isin", headers=GOV, json={"isin": fake.FUND_A}).status_code == 200
    assert waiting(c) == [] and prices.held(c.conn) == {fake.FUND_A: "EUR"}
    assert rows(c)[0]["actions"] == ["isin", "name"] and "note" not in rows(c)[0]


def test_an_isin_nobody_guessed_is_entered_and_a_renamed_share_is_still_found(modelled):
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655"), "plan-2025.pdf")
    drain(c)
    assert waiting(c) == [f"{fake.SHARE}: enter its ISIN"]
    row = rows(c)[0]
    assert row["facts"]["isin"] == "" and row["actions"] == ["isin", "name"]
    assert c.post(f"/api/menu/securities/{row['id']}/name", headers=GOV, json={"name": " "}).status_code == 400
    assert c.post(f"/api/menu/securities/{row['id']}/name", headers=GOV, json={"name": "My share"}).status_code == 200
    up(c, fake.plan(2026, fake.LOTS_2026, "12.155", SOLD), "plan-2026.pdf")
    drain(c)
    assert [r["title"] for r in rows(c)] == ["My share"] and units(c.conn) == {"My share": "12.155"}


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_the_next_statement_opens_where_the_last_one_closed(modelled, order):
    """2026 lists the kept purchases again, one of them partly sold: only what is new is stored."""
    c = modelled
    both = [(fake.plan(2025, fake.LOTS_2025, "18.655"), "plan-2025.pdf"),
            (fake.plan(2026, fake.LOTS_2026, "12.155", SOLD), "plan-2026.pdf")]
    for i in order:
        up(c, *both[i])
        drain(c)
    st = portfolio.statements(c.conn)
    q = [[portfolio.qty_text(s[k]) for k in ("opening_micro", "in_micro", "out_micro", "closing_micro")] for s in st]
    assert q == [["18.655", "3", "9.5", "12.155"], ["5.5", "13.155", "0", "18.655"]] and all(s["ok"] for s in st)
    assert not [i for i in portfolio.attention(c.conn, dt.date(2027, 1, 5)) if i["id"].startswith("position")]
    page = c.get("/portfolio", headers=H).text
    assert "Depot statements" in page and "does not add up" not in page and "adds up" in page


def test_a_sale_no_paper_told_is_missed_by_the_next_statement(modelled):
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655"), "plan-2025.pdf")
    up(c, fake.plan(2026, fake.LOTS_2026, "12.155"), "plan-2026.pdf")
    drain(c)
    assert [s["ok"] for s in portfolio.statements(c.conn)] == [False, True]
    assert any(i["id"].startswith("position:") for i in c.get("/api/attention", headers=H).json()["items"])


def test_a_left_out_purchase_waits_for_a_person(modelled):
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025[1:], "18.655"), "plan-2025.pdf")
    drain(c)
    d = c.get("/api/documents/1", headers=H).json()
    assert d["state"] == "proposed" and [x["detail"] for x in d["checks"] if not x["ok"]] == [
        f"{fake.SHARE}: the purchases add up to 13.155, the holdings say 18.655"]


def test_a_reading_from_before_holdings_without_an_isin_were_kept_does_not_accept_itself():
    old = {"kind": "broker_statement", "account": {"name": "1"}, "positions": [],
           "trades": [{"on_date": "2025-02-21", "kind": "dividend", "isin": None, "name": "X", "quantity": "1", "amount": "1.00"}]}
    assert [c["name"] for c in store.broker_checks(old) if not c["ok"]] == ["positions"]


def test_an_isin_the_paper_does_not_print_is_a_guess():
    def read(isin, text):
        return worker.printed_isins({"kind": "broker_statement", "trades": [], "lots": [], "positions": [
            {"isin": isin, "guess": None}]}, text)["positions"][0]
    assert read(fake.FUND_A, f"ISIN {fake.FUND_A[:4]} {fake.FUND_A[4:]}") == {"isin": fake.FUND_A, "guess": None}
    assert read(fake.FUND_A, "no number here") == {"isin": None, "guess": fake.FUND_A}
    assert read("DE0005140009", "no number here") == {"isin": None, "guess": None}
    assert read("DE0005140009", "ISIN DE0005140008")["isin"] == "DE0005140009"      # a misread, for the checks


def test_the_isin_of_a_share_already_known_joins_the_two(modelled):
    c = modelled
    up(c, fake.broker(), "depot.pdf")
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655"), "plan-2025.pdf")
    drain(c)
    new = next(r for r in rows(c) if r["title"] == fake.SHARE)
    before = c.conn.execute("SELECT COUNT(*) FROM trade").fetchone()[0]
    assert c.post(f"/api/menu/securities/{new['id']}/isin", headers=GOV, json={"isin": fake.FUND_A}).status_code == 200
    assert len(rows(c)) == 2 and c.conn.execute("SELECT COUNT(*) FROM trade").fetchone()[0] == before
    assert portfolio.security(c.conn, None, fake.SHARE) == portfolio.security(c.conn, fake.FUND_A, None)
    assert c.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_only_an_unused_share_is_removed(modelled):
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655"), "plan-2025.pdf")
    drain(c)
    sid = rows(c)[0]["id"]
    assert c.post(f"/api/menu/securities/{sid}/remove", headers=GOV, json={"confirm": "remove"}).status_code == 409
    c.delete("/api/documents/1", headers=H)
    assert "remove" in rows(c)[0]["actions"]
    assert waiting(c) == []
    assert c.post(f"/api/menu/securities/{sid}/remove", headers=GOV, json={"confirm": "remove"}).status_code == 200
    assert rows(c) == []


def test_trades_stored_by_isin_survive_the_upgrade(tmp_path):
    conn = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    full, db.MIGRATIONS[:] = list(db.MIGRATIONS), db.MIGRATIONS[:10]
    try:
        db.migrate(conn)
    finally:
        db.MIGRATIONS[:] = full
    conn.execute("INSERT INTO fin_account (id, name, kind, created_at) VALUES (4, 'D', 'depot', 0)")
    conn.execute("INSERT INTO security (isin, name) VALUES (?, 'Welt Fonds')", (fake.FUND_A,))
    conn.execute("INSERT INTO trade (account_id, isin, on_date, kind, quantity_micro, amount_cents, dedup_key, added_by, created_at) "
                 "VALUES (4, ?, '2026-01-02', 'buy', 2000000, 5000, 'old', 'anna', 0)", (fake.FUND_A,))
    conn.execute("INSERT INTO price (isin, on_date, price_e4, source) VALUES (?, '2026-01-03', 300000, 'manual')", (fake.FUND_A,))
    db.migrate(conn)
    h = portfolio.holdings(conn)[0]
    assert (h["isin"], h["quantity"], h["value_cents"], h["cost_cents"]) == (fake.FUND_A, "2", 6000, 5000)
    t = {"isin": fake.FUND_A, "on_date": "2026-01-02", "kind": "buy", "quantity_micro": 2000000, "amount_cents": 5000}
    assert portfolio.add_trade(conn, 4, t, "anna")[1] is False       # the duplicate rule still knows it
    assert portfolio.security(conn, None, "welt  fonds") == h["security"]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_bank_behind_a_depot_changes_its_name_and_the_depot_stays_one(modelled):
    """And a share printed under a plan's name, guessed as the ISIN a person confirmed, is that share."""
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655", guess=fake.FUND_A, bank="Alte Broker AG"), "plan-2025.pdf")
    drain(c)
    c.post(f"/api/menu/securities/{rows(c)[0]['id']}/isin", headers=GOV, json={"isin": fake.FUND_A})
    up(c, fake.plan(2026, fake.LOTS_2026, "12.155", SOLD[:0], guess=fake.FUND_A, bank="Neue Bank SE", share="PLAN_2026"),
       "plan-2026.pdf")
    drain(c)
    assert c.conn.execute("SELECT COUNT(*) FROM fin_account WHERE kind = 'depot'").fetchone()[0] == 1
    assert [r["title"] for r in rows(c)] == [fake.SHARE] and waiting(c) == []


def test_holdings_worth_less_than_the_total_printed_wait(modelled):
    c = modelled
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655", worth="820.82"), "plan-2025.pdf")      # 18.655 x 44.00
    up(c, fake.plan(2026, fake.LOTS_2026, "12.155", worth="3000.00"), "plan-2026.pdf")
    drain(c)
    assert c.get("/api/documents/1", headers=H).json()["state"] == "accepted"
    d = c.get("/api/documents/2", headers=H).json()
    assert d["state"] == "proposed" and [x["detail"] for x in d["checks"] if not x["ok"]] == [
        "the holdings are worth 534.82, the paper prints 3000.00 for all of them"]


def test_investments_draws_the_depot_and_its_chip_leaves_it_out(modelled, monkeypatch):
    c = modelled
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 12, 31))
    up(c, fake.plan(2025, fake.LOTS_2025, "18.655"), "plan-2025.pdf")
    up(c, fake.plan(2026, fake.LOTS_2026, "12.155", SOLD), "plan-2026.pdf")
    drain(c)
    page = c.get("/portfolio", headers=H).text
    chip = f'>Beispiel {fake.DEPOT[-4:]}</button>'
    assert 'aria-current="page">Invest</a>' in page and chip in page and 'aria-pressed="true"' in page
    assert "<polyline" in page and "534,82" in page.split("</figure>")[0]     # the legend: 12.155 x 44.00
    assert "A line can stay flat until a newer price is recorded." in page
    assert "In and out" not in page
    at = [page.index(x) for x in ("<h2>Value", "<h2>Held", 'id="worth"', 'id="statements"', 'id="per-year"', 'id="trades"')]
    assert at == sorted(at) and "<h2>" not in page[at[2]:]       # below what is held there are folds only
    chips = c.get("/api/invest/accounts", headers=H).json()
    assert [(a["id"], a["short"], a["shown"]) for a in chips["accounts"]] == [(1, f"Beispiel {fake.DEPOT[-4:]}", True)] and chips["since"] == 2024
    line = c.get("/api/series/value?from=2026-01&to=2026-12&accounts=1", headers=H).json()["lines"][0]
    assert line["name"] == chips["accounts"][0]["short"] and line["points"][-1][1] == 53482
    assert c.get("/api/series/value?accounts=", headers=H).json()["lines"] == []
    below = c.get("/api/portfolio?accounts=1", headers=H).json()
    assert below["value_cents"] == 53482 and len(below["statements"]) == 2 and below["awards"] == []
    assert c.get("/api/portfolio?accounts=", headers=H).json()["holdings"] == [] == c.get("/api/portfolio/trades?accounts=", headers=H).json()["trades"]
    for _ in range(2):      # the state itself: asking twice changes nothing
        assert c.put("/api/invest/accounts/1", headers=H, json={"shown": False}).json()["shown"] is False
    assert c.put("/api/invest/accounts/1", headers=H, json={"shown": True}).json()["shown"] is True
    assert c.put("/api/invest/accounts/1", headers=H, json={"shown": 1}).status_code == 400
    assert c.put("/api/invest/accounts/99", headers=H, json={"shown": True}).status_code == 404
    assert c.put("/api/invest/accounts/1", headers=auth("stranger"), json={"shown": True}).status_code == 403
    r = c.post("/portfolio/accounts/1", headers=H, data={"q": "r=3m"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/portfolio?r=3m"
    page = c.get("/portfolio", headers=H).text
    assert 'aria-pressed="false"' in page and "<polyline" not in page and "Depot statements" not in page
    assert 'aria-pressed="true"' in c.get("/portfolio", headers=auth("ben")).text


def test_two_threads_do_not_share_one_connection(modelled):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(lambda _: id(c.conn._own.conn) if c.conn.execute("SELECT 1") else 0, range(8))) \
            if (c := modelled) else []
    assert id(c.conn._own.conn) not in ids


def test_a_bonus_bought_and_sold_within_the_period_hides_no_lot_of_its_day(modelled):
    c = modelled
    up(c, fake.plan(2025, [("2025-09-14", "3.922", "37.92"), ("2025-09-14", "25.95", "38.23")], "29.872",
                    [("2025-09-14", "buy", "", fake.SHARE, "7.785", "0.00", "0", "0"),
                     ("2025-09-17", "sell", "", fake.SHARE, "7.785", "297.39", "4.74", "142.82")]), "plan-2025.pdf")
    drain(c)
    s = portfolio.statements(c.conn)[0]
    assert (s["in_micro"], s["out_micro"], s["closing_micro"], s["ok"]) == (37_657_000, 7_785_000, 29_872_000, True)
