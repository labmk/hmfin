"""The investment tracker (hmfin#2): an invented depot's year, read from a broker statement, held
by average cost, valued at the statement's prices, checked against its positions."""
import datetime as dt

import fake
import pytest
from conftest import auth, drain, up

from hmfin import budget, portfolio, proposal

H = auth("anna")


def test_isin_check_digit():
    assert portfolio.valid_isin("DE0005140008") and portfolio.valid_isin("US0378331005")
    assert not portfolio.valid_isin("DE0005140009") and not portfolio.valid_isin("DE000514000")
    assert portfolio.valid_isin(fake.FUND_A) and portfolio.valid_isin(fake.FUND_B)


def test_a_year_of_trades_by_hand_figures(modelled, monkeypatch):
    c = modelled
    monkeypatch.setattr(budget, "today", lambda: dt.date(2027, 1, 5))
    up(c, fake.broker(), "depot-2026.pdf")
    assert drain(c) == 1
    d = c.get("/api/documents/1", headers=H).json()
    assert d["state"] == "accepted" and d["accepted_by"] == "auto", d["checks"]

    p = c.get("/api/portfolio", headers=H).json()
    a = next(h for h in p["holdings"] if h["isin"] == fake.FUND_A)
    # bought 10 for 1,005.00 and 5 for 555.00: 15 at 1,560.00; sold 6: 1,560.00 x 6/15 = 624.00 leaves
    assert (a["quantity"], a["cost_cents"]) == ("9", 93600)
    assert a["realised_cents"] == 720_00 - 5_00 - 624_00                  # 91.00
    assert (a["price_e4"], a["price_on"], a["price_source"]) == (1_255_000, "2026-12-31", "statement")
    assert a["value_cents"] == 112950 and a["unrealised_cents"] == 112950 - 93600
    assert (a["dividends_cents"], a["tax_cents"], a["fees_cents"]) == (1234, 1325, 1500)
    b = next(h for h in p["holdings"] if h["isin"] == fake.FUND_B)
    assert b["quantity"] == "20.5" and b["value_cents"] == 102090            # 20.5 x 49.80
    assert p["value_cents"] == 112950 + 102090 and p["unpriced"] == []
    assert p["years"] == [{"year": "2026", "currency": "EUR", "realised": 9100, "dividends": 1234, "interest": 0,
                           "fees": 1500, "tax": 1325}]
    assert [i for i in c.get("/api/attention", headers=H).json()["items"] if i["id"].startswith(("position", "short"))] == []

    # mid-year the price is the trade's own
    mid = portfolio.holdings(c.conn, dt.date(2026, 5, 1))
    assert mid[0]["price_source"] == "trade" and mid[0]["price_e4"] == 1_100_000 and mid[0]["quantity"] == "15"


def test_the_same_trades_again_are_not_stored_twice(modelled):
    c = modelled
    up(c, fake.broker(), "depot.pdf")
    up(c, fake.broker(positions=[]), "umsaetze.pdf")
    drain(c)
    assert len(c.get("/api/portfolio/trades", headers=H).json()["trades"]) == len(fake.TRADES)


def test_a_position_the_trades_do_not_explain_needs_attention(modelled):
    c = modelled
    up(c, fake.broker(positions=[("2026-12-31", fake.FUND_A, "Welt Aktien Fonds", "10", "125.50"), fake.POSITIONS[1]]),
       "d.pdf")
    drain(c)
    items = c.get("/api/attention", headers=H).json()["items"]
    miss = [i for i in items if i["id"].startswith("position:")]
    assert len(miss) == 1 and "holds 10" in miss[0]["text"] and "add up to 9" in miss[0]["text"]
    assert miss[0]["id"] in c.get("/api/hm/badge", headers=H).json()["items"]


def test_a_misread_isin_waits_for_a_person(modelled):
    c = modelled
    bad = [("2026-02-10", "buy", fake.FUND_A[:-1] + str((int(fake.FUND_A[-1]) + 1) % 10), "X", "1", "10.00", "0", "0")]
    up(c, fake.broker(trades=bad, positions=[]), "d.pdf")
    drain(c)
    d = c.get("/api/documents/1", headers=H).json()
    assert d["state"] == "proposed" and [x["name"] for x in d["checks"] if not x["ok"]] == ["trades"]
    assert c.get("/api/portfolio", headers=H).json()["holdings"] == []


def test_typed_in_trades_and_prices(client):
    c = client
    r = c.post("/api/portfolio/trades", headers=H, json={"depot": "Depot 9", "institution": "Broker", "isin": fake.FUND_B,
                                                         "name": "Anleihen Fonds", "on_date": "2026-03-01", "kind": "buy",
                                                         "quantity": "3.125", "amount_cents": 15000, "fee_cents": 100})
    assert r.status_code == 201, r.text
    assert c.post("/api/portfolio/trades", headers=H, json={**r.json(), "depot": "Depot 9", "institution": "Broker",
                                                            "quantity": "3.125"}).status_code in (201, 409)
    assert c.post("/api/portfolio/prices", headers=H, json={"isin": fake.FUND_B, "on_date": "2026-03-05",
                                                            "price": "50.10"}).status_code == 201
    h = portfolio.holdings(c.conn, dt.date(2026, 3, 31))[0]
    assert (h["price_source"], h["value_cents"]) == ("manual", 15656)        # 3.125 x 50.10 = 156.5625
    for bad in ({"isin": "DE0005140009"}, {"kind": "swap"}, {"quantity": "-1"}, {"amount_cents": "x"}):
        body = {"depot": "Depot 9", "isin": fake.FUND_B, "on_date": "2026-03-01", "kind": "buy", "quantity": "1",
                "amount_cents": 100, **bad}
        assert c.post("/api/portfolio/trades", headers=H, json=body).status_code == 400, bad
    assert c.post("/api/portfolio/prices", headers=H, json={"isin": fake.FUND_A, "on_date": "2026-03-05",
                                                            "price": "1"}).status_code == 400
    assert c.post("/api/portfolio/trades", headers=auth("stranger"), json={}).status_code == 403
    tid = c.get("/api/portfolio/trades", headers=H).json()["trades"][0]["id"]
    assert c.delete(f"/api/portfolio/trades/{tid}", headers=H).status_code == 204


def test_net_worth_is_accounts_plus_depots_minus_loans(client, monkeypatch):
    c = client
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 3, 20))
    up(c, fake.camt(2026, 2), "feb.xml", mime="application/xml")
    drain(c)
    c.post("/api/portfolio/trades", headers=H, json={"depot": "Depot 9", "isin": fake.FUND_A, "on_date": "2026-02-10",
                                                     "kind": "buy", "quantity": "10", "amount_cents": 100000})
    c.post("/api/loans", headers=H, json={"name": "Car", "lender": "Bank", "kind": "loan", "principal_cents": 1_000_000,
                                          "rate_milli": 0, "instalment_cents": 100_000, "first_on": "2026-03-01"})
    s = c.get("/api/series/networth?from=2026-02&to=2026-03", headers=H).json()
    pts = {line["key"]: dict(line["points"]) for line in s["lines"]}
    feb_cash = int(fake.balance(2026, dt.date(2026, 3, 1), False) * 100)
    assert pts["accounts"]["2026-02"] == feb_cash
    assert pts["depots"] == {"2026-02": 100000, "2026-03": 100000}
    assert pts["loans"] == {"2026-02": -1_000_000, "2026-03": -900_000}
    assert pts["net"]["2026-02"] == feb_cash + 100000 - 1_000_000
    pf = c.get("/api/series/portfolio?from=2026-01&to=2026-03", headers=H).json()
    assert pf["lines"][0]["points"] == [["2026-02", 100000], ["2026-03", 100000]]


@pytest.mark.parametrize("q,p,cents", [("1", "0.0001", 0), ("3", "33.3333", 10000), ("0.000001", "1000000", 100)])
def test_value_rounds_half_up(q, p, cents):
    assert portfolio.value_cents(portfolio.micro(q), portfolio.e4(p)) == cents


def test_the_portfolio_page_and_its_forms(modelled, monkeypatch):
    import re
    c = modelled
    monkeypatch.setattr(budget, "today", lambda: dt.date(2027, 1, 5))
    up(c, fake.broker(), "depot.pdf")
    drain(c)
    page = c.get("/portfolio", headers=H).text
    assert "Welt Aktien Fonds" in page and "1.129,50" in page and "125,50\u00a0€" in page and "depot statement" in page
    assert "<th scope=\"row\">2026</th>" in page and 'href="/documents/1"' in page
    assert not re.search(r"<style|\sstyle\s*=", page, re.I)
    post = lambda path, **f: c.post(path, headers=H, data=f, follow_redirects=False)  # noqa: E731
    r = post("/portfolio/trades", account_id="", depot="Depot 9", institution="Broker", kind="buy", isin=fake.FUND_B,
             name="Anleihen Fonds", on_date="02.01.2027", quantity="2,5", amount="125,00", fee="", tax="")
    assert r.status_code == 303 and "Trade+added" in r.headers["location"], r.headers["location"]
    assert post("/portfolio/prices", isin=fake.FUND_B, on_date="04.01.2027", price="51,20").status_code == 303
    h = [x for x in portfolio.holdings(c.conn, dt.date(2027, 1, 5)) if x["account"] == "Depot 9"][0]
    assert (h["quantity"], h["price_e4"], h["price_source"]) == ("2.5", 512000, "manual")
    bad = post("/portfolio/trades", kind="buy", isin="DE0005140009", depot="X", on_date="01.01.2027", amount="1")
    assert "not+a+valid+ISIN" in bad.headers["location"]
    tid = portfolio.trades(c.conn)[0]["id"]
    assert post(f"/portfolio/trades/{tid}/delete").status_code == 303
    trends = c.get("/trends", headers=H).text
    assert "Net worth" not in trends and 'href="/portfolio"' in trends
    for path in ("/portfolio/trades", "/portfolio/prices", f"/portfolio/trades/{tid}/delete"):
        assert c.post(path, headers=auth("stranger")).status_code == 403


def _venue_files(trades: dict[str, list[dict]], down: tuple[str, ...] = ()):
    """A stand-in for Deutsche Börse's file service: an index per venue and one invented daily file."""
    import gzip, io, json
    def get(url):
        venue = next(v for v in ("DETR", "DFRA") if v in url)
        if venue in down:
            raise OSError("venue down")
        if url.endswith("-posttrade"):
            return io.BytesIO(json.dumps({"CurrentFiles": [f"{venue}-posttrade-2026-12-04T22_00.json.gz",
                                                            f"{venue}-posttrade-daily-2026-12-03.json.gz",
                                                            f"{venue}-posttrade-daily-2026-12-04.json.gz"]}).encode())
        assert url.endswith(f"{venue}-posttrade-daily-2026-12-04.json.gz"), url
        lines = [json.dumps({"instrumentIdentificationCode": t["isin"], "price": t["price"],
                             "priceCurrency": t.get("cur", "EUR"), "priceNotation": t.get("notation", "MONE"),
                             "tradingDateAndTime": f"2026-12-04T{t['at']}Z", "quantity": 1}) for t in trades.get(venue, [])]
        return io.BytesIO(gzip.compress("\n".join(lines).encode()))
    return get


def test_exchange_prices_last_trade_held_only(client, monkeypatch):
    """hmfin#2: Xetra's last trade per held ISIN; Frankfurt only for what Xetra lacks; another
    currency, a percentage price and a security nobody holds are ignored."""
    from hmfin import prices
    c = client
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 12, 6))
    for isin in (fake.FUND_A, fake.FUND_B):
        assert c.post("/api/portfolio/trades", headers=H, json={"depot": "Depot 9", "institution": "Broker", "isin": isin,
                      "name": "Fonds", "on_date": "2026-03-01", "kind": "buy", "quantity": "2",
                      "amount_cents": 10000}).status_code == 201
    get = _venue_files({"DETR": [{"isin": fake.FUND_A, "price": 51.5, "at": "16:29:59.9"},
                                 {"isin": fake.FUND_A, "price": 50.0, "at": "09:00:00.0"},
                                 {"isin": fake.FUND_B, "price": 9.0, "at": "17:00:00.0", "cur": "USD"},
                                 {"isin": fake.FUND_B, "price": 99.5, "at": "17:01:00.0", "notation": "PERC"},
                                 {"isin": "DE0005140008", "price": 1.0, "at": "17:00:00.0"}],
                        "DFRA": [{"isin": fake.FUND_A, "price": 1.0, "at": "20:00:00.0"},
                                 {"isin": fake.FUND_B, "price": 42.25, "at": "19:00:00.0"}]})
    r = prices.fetch(c.conn, get)
    assert [(p["isin"], p["price_e4"], p["venue"]) for p in r["priced"]] == sorted(
        [(fake.FUND_A, 515000, "Xetra"), (fake.FUND_B, 422500, "Börse Frankfurt")])
    assert r["missing"] == [] and r["held"] == 2
    a = next(h for h in portfolio.holdings(c.conn, dt.date(2026, 12, 6)) if h["isin"] == fake.FUND_A)
    assert (a["price_source"], a["price_on"], a["value_cents"]) == ("exchange", "2026-12-04", 10300)
    assert c.post("/api/portfolio/prices", headers=H, json={"isin": fake.FUND_A, "on_date": "2026-12-04",
                                                            "price": "50"}).status_code == 201
    a = next(h for h in portfolio.holdings(c.conn, dt.date(2026, 12, 6)) if h["isin"] == fake.FUND_A)
    assert a["price_source"] == "manual"      # a typed-in price of the same day outranks the exchange


def test_exchange_prices_survive_a_venue_down(client, monkeypatch):
    from hmfin import prices
    c = client
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 12, 6))
    assert c.post("/api/portfolio/trades", headers=H, json={"depot": "Depot 9", "institution": "Broker",
                  "isin": fake.FUND_A, "name": "Fonds", "on_date": "2026-03-01", "kind": "buy", "quantity": "1",
                  "amount_cents": 5000}).status_code == 201
    r = prices.fetch(c.conn, _venue_files({"DFRA": [{"isin": fake.FUND_A, "price": 7, "at": "12:00:00.0"}]}, down=("DETR",)))
    assert r["venues"][0] == {"venue": "Xetra", "error": "OSError"} and r["priced"][0]["venue"] == "Börse Frankfurt"
    assert prices.fetch(c.conn, _venue_files({}, down=("DETR", "DFRA")))["missing"] == [fake.FUND_A]
    c.app.state.prices.last = r
    assert c.get("/api/portfolio/prices/fetch", headers=H).json()["last"]["priced"][0]["isin"] == fake.FUND_A
    assert c.post("/api/portfolio/prices/fetch", headers=H).status_code == 202
    page = c.get("/portfolio", headers=H).text
    assert "Fetch exchange prices" in page and "1 of 1 held securities priced" in page and "Not reached: Xetra" in page


def test_awards_are_promised_units_and_no_holding(client):
    """A plan statement's restricted units count in the total it prints and nowhere else; the units sold to cover
    the tax of a vesting are a buy and a sell of the same quantity, and leave the units kept a lot of their own."""
    from hmfin import store
    share = {"isin": fake.FUND_A, "name": "Musterwerk AG", "currency": "EUR"}
    raw = {"kind": "broker_statement", "account": {"name": "Plan 778899", "holder": "Anna Beispiel", "kind": "depot"},
           "period": {"from": "2025-01-01", "to": "2025-12-31"}, "total": "1500.00", "confidence": {},
           "trades": [{**share, "on_date": "2025-11-18", "kind": "buy", "quantity": "8", "amount": "80.00", "fee": "0", "tax": "0"},
                      {**share, "on_date": "2025-11-18", "kind": "sell", "quantity": "8", "amount": "72.00", "fee": "0", "tax": "0"}],
           "positions": [{**share, "on_date": "2025-12-31", "quantity": "10", "price": "100.00", "value": "1000.00"}],
           "lots": [{**share, "on_date": "2025-11-18", "quantity": "10", "price": "10.00"}],
           "awards": [{**share, "granted_on": "2024-11-18", "vests_on": "2026-11-18", "quantity": "5", "value": "500.00"}]}
    prop = proposal.normalise(raw, store.plugin(client.conn), "broker")
    assert all(c["ok"] for c in store.broker_checks(prop)), store.broker_checks(prop)
    assert not all(c["ok"] for c in store.broker_checks({**prop, "awards": []}))   # the total then lacks them
    up(client, b"%PDF-1.4 plan", "plan.pdf")
    store.set_proposal(client.conn, 1, prop, "agent", "proposed")
    assert store.auto_accept(client.conn, 1)
    held = client.conn.execute("SELECT kind, SUM(quantity_micro) FROM trade GROUP BY kind ORDER BY kind").fetchall()
    assert [tuple(r) for r in held] == [("buy", 18_000_000), ("sell", 8_000_000)]
    st, = portfolio.statements(client.conn)
    assert st["ok"] and st["closing_micro"] == 10_000_000
    aw, = portfolio.awards(client.conn)
    assert aw["quantity_micro"] == 5_000_000 and aw["value_cents"] == 50000 and aw["vests_on"] == "2026-11-18"
    assert "Not yours yet" in client.get("/portfolio", headers=auth("anna")).text
    assert client.conn.execute("SELECT holder FROM fin_account").fetchone()[0] == "Anna Beispiel"
