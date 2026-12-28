"""Widgets (contract 2.22 §11, hmfin/widgets.py): the month's spend and the plan, `private`, checked
by hmcontract's own validator against the invented rows of test_series."""
import datetime as dt
import sys
from pathlib import Path

from conftest import auth
from test_series import _rows

from hmfin import budget, i18n, widgets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
from hmcontract import widgets_errors  # noqa: E402

T = i18n.translator("en")
FEB = dt.date(2026, 2, 20)


def test_the_months_figures_are_months_own_and_private(client, monkeypatch):
    monkeypatch.setattr(budget, "today", lambda: FEB)
    _rows(client.conn)
    assert client.get("/.well-known/hm-app.json").json()["widgets"] == "api/hm/widgets"
    body = client.get("/api/hm/widgets", headers=auth("anna")).json()
    assert widgets_errors(body) == []
    month = client.get("/api/hm/months/2026-02", headers=auth("anna")).json()
    c = body["cards"][0]
    assert (c["id"], c["sensitivity"], c["uri"]) == ("month-spend", "private", "hm://hmfin/month/2026-02")
    assert c["data"]["value"].replace(" ", "") == str(round(month["out"]))
    assert c["data"]["trend"] == [1280, 1250]   # January, February: no month before the first booking
    assert len(body["cards"]) == 1, "no plan, no plan card"


def test_the_plan_card_is_the_spend_against_what_is_due(client):
    _rows(client.conn)
    client.conn.execute("INSERT INTO recurring (account_id, key, sign, counterparty, grp, cadence, amount_cents, first_on, "
                        "last_on, next_on, created_at) VALUES (1, 'rent', -1, 'Rent', 'housing', 'monthly', -120000, "
                        "'2026-01-03', '2026-02-03', '2026-03-03', 0)")
    body = widgets.cards(client.conn, T, FEB)
    assert widgets_errors(body) == []
    plan = body["cards"][1]
    assert plan["template"] == "progress" and plan["sensitivity"] == "private"
    assert (plan["data"]["value"], plan["data"]["max"]) == (1250, 1200)


def test_no_booking_no_card(client):
    assert widgets.cards(client.conn, T, FEB) == {"cards": []}
