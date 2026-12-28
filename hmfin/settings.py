"""Instance settings: what the document declares and how the app reads HMC's copy (hmkit
contract/spec.md §1 `settings`, §4 App state, §10).

HMC stores the values and edits them on its Settings page; the app only reads them
(hmfin/runtime.py). There is no write path here: no table, no owner flag, no PUT.

A reader never trusts the copy to be well formed or present: until the first copy arrives, and for
a value HMC holds that this code does not accept, it answers the declared default, so the queue and
the pages work from the first request.
"""
from __future__ import annotations

from typing import Any

from . import runtime
from .jurisdictions import PLUGINS

BACKENDS = ("none", "onnx", "ollama", "openai", "anthropic", "gemini")  # spec.md §10
CHOICES = ["ollama", "openai", "anthropic", "gemini"]  # the backends HMFin implements
# purpose -> (key, label). docs/architecture.md, "Reading and acceptance": a PDF with a text layer is read by text.extract, a scan or
# a page without one by vision.extract. HMC's Models section picks backend and model per purpose.
PURPOSES = {
    "text.extract": ("ai_text", "Reading statements and invoices (text)"),
    "vision.extract": ("ai_vision", "Reading scans and photographed documents"),
}
OFF = {"backend": "none"}  # until HMC holds a model, a document is stored and its proposal is empty

REMIND_DAYS = "remind_days"
REMIND_MIN, REMIND_MAX, REMIND_DEFAULT = 1, 90, 14
GAP_DAYS = "gap_days"
GAP_MIN, GAP_MAX, GAP_DEFAULT = 0, 31, 5
JURISDICTION = "jurisdiction"
READ_BY = "read_by"   # who reads what needs a model: HMC's models, or an agent over MCP (readings.py)


def items() -> list[dict]:
    """The `settings` array of the document: hm-settings/1 items."""
    s = [{"key": REMIND_DAYS, "layer": "instance", "type": "int", "default": REMIND_DEFAULT,
          "label": "Remind before (days)", "group": "reminders",
          "help": f"How many days before a due date or a contract's notice date it counts as waiting, "
                  f"{REMIND_MIN} to {REMIND_MAX}."},
         {"key": GAP_DAYS, "layer": "instance", "type": "int", "default": GAP_DEFAULT,
          "label": "Permitted gap between statements (days)", "group": "accounts",
          "help": f"Days without a statement that still count as covered, {GAP_MIN} to {GAP_MAX}, when one "
                  "statement's closing balance is exactly the next one's opening balance. 0 permits none."},
         {"key": JURISDICTION, "layer": "instance", "type": "enum", "default": "de",
          "choices": sorted(PLUGINS), "choices_labels": {k: p.NAME for k, p in PLUGINS.items()},
          "label": "Tax country", "group": "tax",
          "help": "Which country's categories and tax tags the model proposes."}]
    s.append({"key": READ_BY, "layer": "instance", "type": "enum", "default": "model",
              "choices": ["model", "agent"],
              "choices_labels": {"model": "The AI models set in HMC", "agent": "An agent, over MCP"},
              "label": "Who reads new documents", "group": "ai",
              "help": "Choose the agent before a large import: documents then wait for it and no AI call is made. "
                      "Changing back sends everything still waiting to the AI models."})
    for p, (key, label) in PURPOSES.items():
        s.append({"key": key, "layer": "instance", "type": "purpose", "ref": f"ai/{p}",
                  "choices": CHOICES, "default": OFF, "label": label, "group": "ai"})
    return s


def declared() -> dict[str, dict]:
    return {s["key"]: s for s in items()}


def _purpose_ok(v: Any) -> bool:
    if not isinstance(v, dict) or set(v) - {"backend", "model", "endpoint"}:
        return False
    b = v.get("backend")
    if b == "none":
        return v.get("model") is None
    return b in CHOICES and isinstance(v.get("model"), str) and bool(v["model"])


def value(key: str) -> Any:
    """HMC's value for a declared key, or its default (None for the secret) when HMC holds none."""
    s = declared()[key]
    v = runtime.value(key)
    t = s["type"]
    if t == "secret":
        return v if isinstance(v, str) and v else None
    if t == "int":
        lo, hi = (GAP_MIN, GAP_MAX) if key == GAP_DAYS else (REMIND_MIN, REMIND_MAX)
        ok = type(v) is int and lo <= v <= hi
    elif t == "enum":
        ok = v in s["choices"]
    else:
        ok = _purpose_ok(v)
    return v if ok else s.get("default")
