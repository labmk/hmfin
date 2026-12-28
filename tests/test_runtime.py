"""HMC holds hmfin's settings and hmfin pulls them (hmkit contract/spec.md §4 App state, 2.0;
hmfin#32). The client itself (hmfin/hmstate.py) is hmkit's, tested there against mock-hmc; here
are hmfin's readers of the copy and its ongoing startup and change hooks."""
from __future__ import annotations

import time

import pytest

from hmfin import runtime, settings


@pytest.fixture(autouse=True)
def _restore():
    runtime.reset()
    yield
    runtime.reset()


def test_readers_take_hmcs_copy_and_fall_back_to_the_declared_default():
    runtime.use({})   # before the first copy, or a key HMC holds nothing for
    assert settings.value("remind_days") == 14 and settings.value("jurisdiction") == "de"
    assert settings.value("ai_text") == {"backend": "none"}
    runtime.use({"remind_days": 30, "jurisdiction": "de", "ai_text": {"backend": "ollama", "model": "m", "endpoint": None}})
    assert settings.value("remind_days") == 30
    assert settings.value("ai_text")["backend"] == "ollama"


def test_a_value_the_code_does_not_accept_reads_as_the_default():
    runtime.use({"gap_days": 32})
    assert settings.value("gap_days") == 5
    runtime.use({"gap_days": 0})
    assert settings.value("gap_days") == 0      # 0 is a choice, not a missing value
    runtime.use({"remind_days": 0, "jurisdiction": "fr", "ai_text": {"backend": "openai"},
                 "ai_vision": {"backend": "ollama", "model": "m", "x": 1}})
    assert settings.value("remind_days") == 14 and settings.value("jurisdiction") == "de"
    assert settings.value("ai_text") == {"backend": "none"} and settings.value("ai_vision") == {"backend": "none"}


def test_the_declared_items_are_the_ones_admin_schema_served():
    assert [(s["key"], s["type"], s.get("ref")) for s in settings.items()] == [
        ("remind_days", "int", None), ("gap_days", "int", None), ("jurisdiction", "enum", None), ("read_by", "enum", None), ("ai_text", "purpose", "ai/text.extract"),
        ("ai_vision", "purpose", "ai/vision.extract")]


def test_the_first_copy_is_a_start_not_a_change(monkeypatch):
    seen, firsts = [], []
    monkeypatch.setattr(runtime, "_hooks", [lambda b, a: seen.append((b, a))])
    monkeypatch.setattr(runtime, "_first", [lambda: firsts.append(1)])
    st = runtime._Pulled("http://hmc.invalid", "hma_" + "k" * 43, "hmfin")
    answers = iter([(200, {"version": "1", "settings": {"x": 1}, "people": []}),
                    (200, {"version": "2", "settings": {"x": 2}, "people": []})])
    monkeypatch.setattr(st, "_call", lambda *a, **k: next(answers))
    st.refresh()
    assert seen == [] and firsts == [1] and not runtime.copied()
    st.refresh(wait=5)
    assert seen == [({"x": 1}, {"x": 2})] and firsts == [1]


def test_without_hmc_the_app_refuses_to_start(monkeypatch):
    monkeypatch.delenv("HMFIN_HMC_URL", raising=False)
    monkeypatch.delenv("HMFIN_HMC_APP_KEY", raising=False)
    with pytest.raises(RuntimeError):
        runtime.start()


def test_start_serves_without_waiting_for_hmc(monkeypatch):
    """HMC reads the document from the running app at every Update and answers app/state only
    once it declares settings: waiting for HMC first never came up (hmkit 6.16.2)."""
    monkeypatch.setenv("HMFIN_HMC_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("HMFIN_HMC_APP_KEY", "hma_" + "k" * 43)
    t0 = time.monotonic()
    runtime.start()
    assert time.monotonic() - t0 < 1 and not runtime.STATE.ready.is_set() and not runtime.copied()
    assert settings.value("remind_days") == 14
