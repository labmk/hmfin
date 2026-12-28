"""Loans and mortgages (hmfin#3): an invented mortgage, its schedule against a reference calculation
to the cent, special repayments, the plan entry and the reminder six months before the fixed rate ends."""
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal

import pytest
from conftest import auth

from hmfin import budget, errors, loans

H = auth("anna")
TERMS = {"name": "House", "lender": "Musterbank AG", "kind": "mortgage", "principal_cents": 30_000_000,
         "rate_milli": 3450, "instalment_cents": 150_000, "first_on": "2026-02-28", "fixed_until": "2036-01-31"}


def reference(principal, rate_pct, instalment, months, extras=None):
    """The textbook annuity loop in Decimal euros, rounded half up per month: the bank's Tilgungsplan."""
    left, out = Decimal(principal) / 100, []
    r = Decimal(rate_pct) / 100 / 12
    for k in range(months):
        i = (left * r).quantize(Decimal("0.01"), ROUND_HALF_UP)
        p = min(Decimal(instalment) / 100 - i, left)
        left -= p
        left -= min(Decimal((extras or {}).get(k, 0)) / 100, left)
        out.append((int(i * 100), int(p * 100), int(left * 100)))
        if not left:
            break
    return out


def test_the_first_two_months_by_hand():
    rows = loans.schedule(TERMS)
    # 300,000.00 x 3.45 % / 12 = 862.50 interest, 637.50 repaid
    assert rows[0] == {"on": "2026-02-28", "interest": 86250, "principal": 63750, "extra": 0, "remaining": 29_936_250}
    # 299,362.50 x 0.2875 % = 860.6671875 -> 860.67
    assert rows[1]["interest"] == 86067 and rows[1]["remaining"] == 29_872_317
    assert rows[1]["on"] == "2026-03-28"   # a month on from the 28th


def test_the_whole_schedule_matches_the_reference_to_the_cent():
    rows = loans.schedule(TERMS)
    ref = reference(TERMS["principal_cents"], "3.45", TERMS["instalment_cents"], 1200)
    assert [(r["interest"], r["principal"], r["remaining"]) for r in rows] == ref
    assert rows[-1]["remaining"] == 0 and rows[-1]["principal"] < 150_000 - rows[-1]["interest"]
    assert sum(r["principal"] for r in rows) == TERMS["principal_cents"]


def test_a_special_repayment_lowers_the_balance_after_its_instalment():
    extra = [{"on_date": "2027-01-15", "amount_cents": 1_000_000}]   # 10,000.00 between two instalments
    rows = loans.schedule(TERMS, extra)
    k = next(i for i, r in enumerate(rows) if r["extra"])
    assert rows[k]["on"] == "2027-01-28" and rows[k]["extra"] == 1_000_000
    ref = reference(TERMS["principal_cents"], "3.45", TERMS["instalment_cents"], 1200, {k: 1_000_000})
    assert [(r["interest"], r["principal"], r["remaining"]) for r in rows] == ref
    assert len(rows) < len(loans.schedule(TERMS))


def test_terms_that_never_pay_off_are_refused():
    with pytest.raises(errors.Invalid):
        loans.schedule({**TERMS, "instalment_cents": 86250})   # exactly the first month's interest


def test_the_api_plans_the_instalment_and_warns_six_months_ahead(client, monkeypatch):
    c = client
    c.conn.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (1, 'Giro', 'bank', 'EUR', 0)")
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 6, 1))
    r = c.post("/api/loans", headers=H, json={**TERMS, "account_id": 1})
    assert r.status_code == 201, r.text
    lid = r.json()["id"]
    assert r.json()["remaining_today"] == loans.schedule(TERMS)[3]["remaining"]   # Feb, Mar, Apr, May paid
    plan = c.get("/api/plan", headers=H).json()["plan"]
    assert [(p["counterparty"], p["amount"], p["cadence"], p["group"], p["edited"]) for p in plan] == \
        [("Musterbank AG", -150_000, "monthly", "mortgage", True)]
    up = c.get("/api/series/upcoming", headers=H).json()
    assert up["from"] == "2026-06-01" and up["lines"][0]["key"] == "mortgage"
    assert [v for _, v in up["lines"][0]["points"]] == [-150_000] * 12
    june = c.get("/api/months/2026-06", headers=H).json()
    assert {g["group"]: g["planned"]["out"] for g in june["groups"]}["mortgage"] == 150_000

    x = c.post(f"/api/loans/{lid}/extras", headers=H, json={"on_date": "2027-01-15", "amount_cents": 1_000_000})
    assert x.status_code == 200 and x.json()["extras"][0]["amount_cents"] == 1_000_000
    end = x.json()["remaining_at_fixed_end"]

    def items(day):
        monkeypatch.setattr(budget, "today", lambda: day)
        return [i for i in c.get("/api/attention", headers=H).json()["items"] if i["id"].startswith("loan:")]
    assert items(dt.date(2035, 7, 30)) == []
    got = items(dt.date(2035, 7, 31))            # six months before 2036-01-31
    assert got[0]["id"] == f"loan:{lid}" and f"{end // 100:,}.{end % 100:02d} EUR" in got[0]["text"]
    assert f"loan:{lid}" in c.get("/api/hm/badge", headers=H).json()["items"]   # HMC's tile counts it
    assert items(dt.date(2036, 2, 1)) == []

    assert c.post("/api/loans", headers=H, json={**TERMS, "instalment_cents": 100}).status_code == 400
    assert c.post("/api/loans", headers=H, json={**TERMS, "first_on": "soon"}).status_code == 400
    assert c.post("/api/loans", headers=auth("stranger"), json=TERMS).status_code == 403
    assert c.delete(f"/api/loans/{lid}", headers=H).status_code == 204
    assert c.get(f"/api/loans/{lid}", headers=H).status_code == 404


def test_the_plan_page_adds_a_payment_and_a_loan(client, monkeypatch):
    import re
    c = client
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 6, 1))
    c.conn.execute("INSERT INTO fin_account (id, name, kind, currency, created_at) VALUES (1, 'Giro', 'bank', 'EUR', 0)")
    post = lambda path, **f: c.post(path, headers=H, data=f, follow_redirects=False)  # noqa: E731
    r = post("/plan", counterparty="Hausrat Versicherung", amount="240,00", cadence="yearly", first_on="01.09.2026",
             group="housing", account_id="1")
    assert r.status_code == 303 and "msg=Added" in r.headers["location"]
    p = c.get("/api/plan", headers=H).json()["plan"][0]
    assert (p["amount"], p["cadence"], p["next_on"], p["edited"]) == (-24000, "yearly", "2026-09-01", True)
    assert "planned" in str(c.get("/api/months/2026-09", headers=H).json()["groups"])

    r = post("/loans", name="House", lender="Musterbank AG", principal="300.000,00", rate="3,45", instalment="1500",
             first_on="28022026", fixed_until="31.01.2036", account_id="1", kind="mortgage")
    assert r.status_code == 303 and r.headers["location"].endswith("/loans/1")
    assert c.get("/api/loans/1", headers=H).json()["rate_milli"] == 3450
    page = c.get("/loans/1", headers=H).text
    assert "<th scope=\"row\">2026</th>" in page and "Left at its end" in page
    assert not re.search(r"<style|\sstyle\s*=", page, re.I)
    plan = c.get("/plan", headers=H).text
    assert 'href="/loans/1"' in plan or "/loans/1" in plan
    assert post("/loans/1/extras", on_date="15/01/2027", amount="10000").status_code == 303
    assert c.get("/api/loans/1", headers=H).json()["extras"][0]["amount_cents"] == 1_000_000
    bad = post("/loans", name="X", lender="Y", principal="100", rate="abc", instalment="10", first_on="2026-01-01")
    assert "msg=" in bad.headers["location"]
    assert post("/loans/1/delete").status_code == 303 and c.get("/loans/1", headers=H).status_code == 404
    for path in ("/plan", "/loans", "/loans/1/extras", "/loans/1/delete"):
        assert c.post(path, headers=auth("stranger")).status_code == 403
