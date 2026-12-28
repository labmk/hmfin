"""A reading whose checks say the model misread it is read again by the next rung of HMC's model
ladder (contract 2.20), with no person; the document page names every model that read it."""
import io
import json

import fake
import pytest
from PIL import Image
from conftest import OLLAMA, auth, drain, up
from hmfin import models, runtime

H = auth("anna")
MODELS = {"basic": "ollama/small", "advanced": "anthropic/big", "best": "anthropic/bigger"}
RUNGS = ("basic", "advanced", "best")


def reading(closing: float) -> dict:
    """A statement of one booking: opening 100, a payment of 10, so it balances at 90."""
    return {"kind": "statement", "account": {"name": "Girokonto", "institution": "Musterbank AG",
                                            "iban": fake.IBAN, "kind": "bank"},
            "period": {"from": "2026-11-01", "to": "2026-11-30"}, "balances": {"opening": 100, "closing": closing},
            "transactions": [{"booking_date": "2026-11-05", "amount": -10, "counterparty": "Kiosk"}],
            "item": None, "confidence": {"kind": 0.9}}


class Ladder:
    """HMC's gateway: each call is answered by the rung it names (`next` is one above the last
    answer), with the reading the test holds for that rung; `top` is the highest rung there is."""
    def __init__(self, readings: dict, top: str = "best"):
        self.readings, self.top, self.rungs, self.last = readings, top, [], -1

    def run(self, purpose, input, job, rung="basic"):
        self.rungs.append(rung)
        at = self.last + 1 if rung == "next" else RUNGS.index(rung)
        self.last = at
        name = RUNGS[at]
        nxt = RUNGS[at + 1] if at < RUNGS.index(self.top) else None
        return {"output": json.dumps(self.readings[name]), "model": MODELS[name], "usage": {"in": 1, "out": 1},
                "rung": name, "next": nxt,
                "attempts": [{"rung": name, "model": MODELS[name], "outcome": "ok", "why": ""}], "skipped": []}


def read_statement(client, gate, closing: str = "90.00"):
    models._GATE[:] = [gate]
    runtime.use({"ai_text": OLLAMA, "ai_vision": OLLAMA})
    up(client, fake._pdf(["Musterbank AG  Kontoauszug", f"IBAN {fake.IBAN}", "Zeitraum 01.11.2026 - 30.11.2026",
                          "Anfangssaldo: 100.00 EUR", f"Endsaldo: {closing} EUR", "05.11.2026 Kiosk -10.00",
                          "Bitte pruefen Sie die Buchungen und melden Sie Einwaende unverzueglich."]), "a.pdf")
    drain(client)
    return client.get("/api/documents/1", headers=H).json()


def test_a_reading_that_misses_its_balance_is_read_by_the_next_rung_and_accepted(client):
    gate = Ladder({"basic": reading(150), "advanced": reading(90)})
    d = read_statement(client, gate)
    assert gate.rungs == ["basic", "next"]
    assert d["state"] == "accepted" and d["accepted_by"] == "auto"
    seen = d["proposal"]["model"]
    assert seen.startswith("basic ollama/small: the opening or the closing balance was not read") and seen.endswith(" · advanced anthropic/big: read")
    page = client.get("/documents/1", headers=H).text
    assert "Read by" in page and "ollama/small" in page and "anthropic/big" in page


def test_a_reading_at_the_top_of_the_ladder_waits_for_a_person(client):
    gate = Ladder({"basic": reading(150)}, top="basic")   # `next` is null: nothing above basic
    d = read_statement(client, gate)
    assert gate.rungs == ["basic"]
    assert d["state"] == "proposed" and [c["name"] for c in d["checks"] if not c["ok"]] == ["balance"]
    assert d["proposal"]["model"] == "ollama/qwen2.5:7b-instruct"   # one reading: the label, as without a ladder


def test_a_closing_the_statement_does_not_print_is_not_accepted(client):
    """The model left a booking out and reported the closing its own rows add up to."""
    d = read_statement(client, Ladder({"basic": reading(90)}, top="basic"), closing="75.00")
    assert d["state"] == "proposed" and [c["name"] for c in d["checks"] if not c["ok"]] == ["balance"]


def test_a_climb_that_cannot_be_read_keeps_the_reading_for_a_person(client):
    class Down(Ladder):
        def run(self, purpose, input, job, rung="basic"):
            if rung == "next":
                from hmfin import hmai
                raise hmai.LadderEnd("no rung left", {"error": "ladder_end", "skipped": []})
            return super().run(purpose, input, job, rung)
    d = read_statement(client, Down({"basic": reading(150)}))
    assert d["state"] == "proposed" and [c["name"] for c in d["checks"] if not c["ok"]] == ["balance"]


def test_the_runs_of_one_document_start_at_the_rung_the_first_answered_from(monkeypatch):
    gate = Ladder({r: {"kind": "statement", "transactions": []} for r in RUNGS})
    gate.last = 0   # the job has been read at basic: `next` answers from advanced
    models._GATE[:] = [gate]
    monkeypatch.setattr(models, "prompt", lambda *a, **k: "p")
    text = "\n\f\n".join("x" * 1900 for _ in range(10))
    models.extract({"backend": "ollama", "model": "m", "purpose": "text.extract"}, None, None, text=text,
                   rung="next")   # no `use` given: extract keeps its own
    assert gate.rungs[0] == "next" and len(gate.rungs) > 2
    assert set(gate.rungs[1:]) == {"advanced"}


def test_a_letter_with_no_date_or_amount_is_not_read_again(client):
    """Kind `other` has nothing to misread: the check fails, a person looks, and no climb is paid for."""
    letter = {"kind": "other", "item": None, "confidence": {"kind": 0.9}}
    gate = Ladder({"basic": letter, "advanced": letter})
    d = read_statement(client, gate)
    assert gate.rungs == ["basic"]
    assert d["state"] == "proposed" and {c["name"] for c in d["checks"] if not c["ok"]} == {"date", "amount"}


def invoice(amount: float) -> dict:
    return {"kind": "invoice", "item": {"date": "2026-11-20", "amount": amount, "currency": "EUR",
                                         "counterparty": "Handwerker Beispiel GmbH"}, "confidence": {"kind": 0.9}}


def test_an_invoice_read_as_money_in_is_read_again_and_accepted_as_money_out(client):
    gate = Ladder({"basic": invoice(89), "advanced": invoice(-89)})
    d = read_statement(client, gate)
    assert gate.rungs == ["basic", "next"]
    assert d["state"] == "accepted" and d["amount"] == -8900


def test_an_invoice_still_positive_at_the_top_waits_for_a_person(client):
    d = read_statement(client, Ladder({"basic": invoice(89)}, top="basic"))
    assert d["state"] == "proposed" and [c["name"] for c in d["checks"] if not c["ok"]] == ["amount"]


def read_picture(client, gate):
    models._GATE[:] = [gate]
    runtime.use({"ai_text": OLLAMA, "ai_vision": OLLAMA})
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), "white").save(buf, "PNG")
    up(client, buf.getvalue(), "list.png", mime="image/png")
    drain(client)
    return client.get("/api/documents/1", headers=H).json()


def test_a_picture_of_bookings_without_balances_goes_to_a_person_at_once(client):
    shot = {**reading(90), "balances": {"opening": None, "closing": None}}
    gate = Ladder({r: shot for r in RUNGS})
    d = read_picture(client, gate)
    assert gate.rungs == ["basic"]
    assert d["state"] == "proposed" and "balance" in [c["name"] for c in d["checks"] if not c["ok"]]


@pytest.mark.parametrize("wrong", [
    {"balances": {"opening": 100, "closing": None}},
    {"balances": {"opening": None, "closing": None}, "transactions": []},
    {"balances": {"opening": 100, "closing": 150}}])
def test_a_picture_misread_in_any_other_way_is_still_read_again(client, wrong):
    gate = Ladder({"basic": {**reading(90), **wrong}, "advanced": reading(90)})
    d = read_picture(client, gate)
    assert gate.rungs == ["basic", "next"]
    assert d["state"] == "accepted"
