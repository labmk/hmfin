"""A reading goes through HMC's AI gateway (contract 2.19): the purpose and the document's hash
go to HMC, which answers the model's output; without the gateway nothing is read."""
from hmfin import hmai, models


class Gate:
    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def run(self, purpose, input, job, rung="basic"):
        self.calls.append((purpose, job, input["format"], len(input["images"])))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_a_reading_names_its_purpose_and_document_to_hmc(monkeypatch):
    gate = Gate({"output": '{"kind": "invoice"}', "model": "anthropic/m", "usage": {"in": 10, "out": 3}})
    models._GATE[:] = [gate]
    value, use = {"backend": "anthropic", "model": "m", "purpose": "vision.extract"}, {}
    assert models._generate(value, "read it", [b"png"], use, job="doc:ab") == {"kind": "invoice"}
    assert gate.calls == [("vision.extract", "doc:ab", "json", 1)]
    assert use == {"calls": 1, "tokens_in": 10, "tokens_out": 3, "rung": None, "next": None,   # an answer with no ladder
                   "attempts": [{"rung": None, "model": "anthropic/m", "outcome": "ok", "why": ""}]}


def test_an_unusable_answer_fails_the_reading_with_hmcs_reason():
    models._GATE[:] = [Gate(hmai.Unusable("anthropic/m: cut at the output limit"))]
    try:
        models._generate({"backend": "anthropic", "model": "m", "purpose": "text.extract"}, "p", None, job="doc:x")
    except models.Unavailable as e:
        assert str(e) == "anthropic/m: cut at the output limit"
    else:
        raise AssertionError("no error")


def test_without_the_gateway_nothing_is_read():
    models._GATE[:] = [None]
    try:
        models._generate({"backend": "anthropic", "model": "m", "purpose": "text.extract"}, "p", None)
    except models.Unavailable as e:
        assert "not configured" in str(e)
    else:
        raise AssertionError("no error")
