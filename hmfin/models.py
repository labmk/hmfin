"""The model calls, through the purposes (hmkit contract/spec.md §10).

HMFin asks for a purpose, never a model. Each call goes through HMC's AI gateway (contract 2.19,
`hmfin/hmai.py`): HMC picks the model, holds the key, climbs its ladder (2.20) and meters the call, so
Settings › AI tokens shows what hmfin's reading cost. HMFin holds no provider key and no provider code
(contract 2.21). HMC's Models section holds each purpose's `{backend, model, endpoint}` and hmfin pulls
it (hmfin/settings.py, hmfin/runtime.py) to know whether a purpose is off and how much of a document
one call holds; `none` is the default and means a document is stored with an empty proposal a person
fills by hand (docs/architecture.md, "Reading and acceptance").

Two purposes: `text.extract` for a PDF that has a text layer, `vision.extract` for a scan or a
photographed page. Both answer the same JSON, which `hmfin/proposal.py` checks and normalises;
nothing a model says is stored as fact until a person accepts it.

"""
from __future__ import annotations

import json
import sqlite3

from . import hmai, mount, reader, settings

# A cloud model holds a whole statement in one call; Ollama's window holds two pages (reader.PART_CHARS).
PART_CLOUD = 30_000
CLOUD = ("openai", "anthropic", "gemini")
# What a reading of the first pages makes worth reading on: the rest of a long statement's bookings.
# Any other kind is read from its first pages alone.
LISTS = ("statement", "broker_statement")


class Unavailable(Exception):
    """The model did not answer, or answered something that is not what was asked."""


_GATE: list = []   # the gateway client, made on first use from HMFIN_HMC_URL and HMFIN_HMC_APP_KEY


def gateway():
    if not _GATE:
        try:
            _GATE.append(hmai.from_env("HMFIN"))
        except KeyError:
            _GATE.append(None)
    return _GATE[0]


def purpose(conn: sqlite3.Connection, name: str) -> dict:
    """The purpose's value, its name under `purpose`."""
    return {**settings.value(settings.PURPOSES[name][0]), "purpose": name}


def label(value: dict) -> str | None:
    """`<backend>/<model>`, the id a note carries; None when the purpose is off."""
    return None if value.get("backend", "none") == "none" else f"{value['backend']}/{value['model']}"


def used(conn: sqlite3.Connection) -> dict:
    """Which model each purpose used, for the plan and the report (journey.md §3)."""
    return {p: label(purpose(conn, p)) for p in settings.PURPOSES}


def _through_hmc(value: dict, prompt: str, images: list[bytes] | None, job: str, use: dict | None,
                 rung: str = "basic") -> dict:
    """The call through HMC's gateway, the parsed object.
    `rung` is where HMC starts on its model ladder (contract 2.20); `use` also keeps what HMC says
    of it: `attempts` (every rung tried, in order), `rung` (the one that answered) and `next` (the
    rung a further call would start at, None at the top), for the caller that climbs."""
    gate = gateway()
    if gate is None:
        raise Unavailable("HMC's AI gateway is not configured: HMFIN_HMC_URL or HMFIN_HMC_APP_KEY is not set")
    try:
        r = gate.run(value["purpose"], {"prompt": prompt, "images": images or [], "format": "json"}, job=job, rung=rung)
    except hmai.Unavailable as e:
        _tried(use, e.body.get("attempts"))
        raise Unavailable(f"{label(value)} did not answer: {e}") from None
    except hmai.Error as e:   # unusable, the purpose off, no rung left (LadderEnd), or the key refused
        _tried(use, e.body.get("attempts"))
        raise Unavailable(str(e)) from None
    if use is not None:
        _tried(use, r.get("attempts") or [{"rung": r.get("rung"), "model": r.get("model"), "outcome": "ok", "why": ""}])
        use["rung"] = r.get("rung")
        use["next"] = r.get("next")
        use["calls"] = use.get("calls", 0) + 1
        use["tokens_in"] = use.get("tokens_in", 0) + int(r["usage"].get("in") or 0)
        use["tokens_out"] = use.get("tokens_out", 0) + int(r["usage"].get("out") or 0)
    try:
        got = json.loads(r["output"])
    except ValueError:
        raise Unavailable(f"{r['model']} answered something that is not JSON") from None
    if not isinstance(got, dict):
        raise Unavailable(f"{r['model']} answered something that is not a JSON object")
    return got


def _tried(use: dict | None, attempts: list | None) -> None:
    if use is not None and attempts:
        use["attempts"] = use.get("attempts", []) + list(attempts)


def _generate(value: dict, prompt: str, images: list[bytes] | None,
              use: dict | None = None, job: str = "", rung: str = "basic") -> dict:
    """One call asking for JSON through HMC's gateway, starting at `rung`; the parsed object. `use`
    adds up what the call took (see `_through_hmc`)."""
    return _through_hmc(value, prompt, images, job or mount.NAME, use, rung)


PROMPT = """You read one household finance document and answer one JSON object, nothing else.
{country}
The person said the document is: {hint}.

Answer this shape. Use null for anything the document does not show; never invent a value.
{{
  "kind": one of "statement", "invoice", "contract", "payslip", "tax_notice", "broker_statement", "other",
          or "not_finance" for a document about no money at all: a passport, an ID card, a residence
          permit, a driving licence, a certificate, a medical or school letter; answer only this field then,
  "account": for a statement, the account it is about: {{"name", "holder", "institution", "iban", "number",
             "bank_code", "kind": one of "bank", "card", "depot", "loan", "mortgage", "currency"}}:
             "name" is the account's product name or number as printed, never the holder's name;
             "holder" the person or persons the account belongs to, as printed;
             "number" the account number and "bank_code" the bank code (BLZ) when printed, digits only;
             for a broker_statement the depot, its number as printed for "name" and "kind" "depot"; else null,
  "period": for a statement or a broker_statement covering a period {{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}}, else null,
  "balances": for a statement {{"opening": signed number, "closing": signed number}}: the balance of the
             account at the start and at the end of the statement, in the account's currency, a credit
             balance positive and an overdraft negative, else null,
  "transactions": for a statement, every booking line in order: [{{"booking_date": "YYYY-MM-DD",
             "value_date": "YYYY-MM-DD", "amount": signed number, money in positive and money out
             negative, "counterparty", "purpose", "reference", "category", "tags": [tag]}}], else [],
  "item": for any other kind: {{"date": "YYYY-MM-DD", "amount": signed number as for a
             transaction, "currency", "counterparty", "category", "tags": [tag], "due_on":
             "YYYY-MM-DD", "contract": {{"kind": one of "subscription", "insurance", "loan",
             "mortgage", "utility", "other", "start_on", "end_on", "notice_days": whole days}} or
             null}}, else null; for an invoice the amount is what the household pays, negative; for a
             payslip the amount is the net pay paid out, positive, and the
             tags are [],
  "payslip": for a payslip {{"gross": the gross pay, "tax": Lohnsteuer, Solidaritätszuschlag and
             Kirchensteuer together, "social": the employee's social insurance together}}, each
             positive, else null,
  For every row of trades, positions, lots and awards: "isin" is the ISIN as printed, else null. When none is
  printed, "isin_guess" is the ISIN you know this security by, null when you are not sure. "name" is the
  security's name as printed, the same words in every row about it, never the name of a plan or programme,
  nor a word like "Shares" alone; when only such words are printed, the name you know the security by.
  "trades": for a broker_statement (a Wertpapierabrechnung, a Dividendengutschrift, an Ertragsabrechnung,
             or the bookings of a depot statement): [{{"on_date": "YYYY-MM-DD", "kind": one of "buy",
             "sell", "dividend", "interest", "fee", "isin", "name", "quantity": number of units,
             "amount": the Kurswert or the gross income, unsigned, "fee": Provision and Spesen
             together, unsigned, "tax": Kapitalertragsteuer, Solidaritätszuschlag and Kirchensteuer
             withheld together, positive, a refund negative, "currency", "isin_guess"}}], else [];
             a transfer between plans or depots is no trade; a purchase listed under lots is not repeated here,
             but one the statement lists with nothing left of it (bought and sold again, or sold since) is a
             "buy" here when its day lies in the statement's period, its amount the units times the cost basis;
             listed a second time with units left, it only moved to another plan and is no trade;
             a sell-to-cover (STC) prints the units that vested in all and the units left after it: a "sell" of
             the difference at the sale price, and a "buy" of the same units and day at the cost basis of the units
             kept, both with "tax" 0, as the tax it pays is wage tax and stands on the payslip,
  "positions": for a broker_statement that lists holdings (a Depotauszug, a plan statement): one row per
             security, its total over all plans, locked shares too, but no awards: [{{"on_date": "YYYY-MM-DD",
             the day the statement states the holdings for, "isin", "name", "quantity", "price": per unit,
             "value": Kurswert of the position, "currency", "isin_guess"}}], else [],
  "lots": for a broker_statement that lists the holdings purchase by purchase (allocation date and cost
             basis), every line of every plan with units left, none left out: [{{"on_date": "YYYY-MM-DD", the day it was
             bought or allocated, "isin", "name", "quantity", "price": cost basis per unit, "currency",
             "isin_guess"}}], else [],
  "awards": for a broker_statement that lists units promised and not handed over yet (Restricted stock units,
             unvested stock awards, options), which are under neither positions nor lots: [{{"granted_on":
             "YYYY-MM-DD", "vests_on": "YYYY-MM-DD" or null, "isin", "name": the share's name, "quantity",
             "value": as printed, "currency", "isin_guess"}}], else [],
  "total": for a broker_statement that lists holdings, the printed value of all of them together, awards
             included when the paper adds them in, else null,
  "confidence": {{"kind", "amounts", "dates", "category"}}: each 0 to 1, how sure you are
}}

category is one of: {categories}
A tag is one of these tax tags, only where it clearly applies: {tags}
"""


def prompt(plugin, hint: str | None, text: str | None, pages: tuple[int, int, int] | None = None) -> str:
    """`pages` (first, last, of) when the text is one run of a longer document's pages."""
    out = PROMPT.format(country=plugin.PROMPT, hint=hint or "not said",
                        categories=", ".join(c[0] for c in plugin.CATEGORIES),
                        tags=", ".join(t[0] for t in plugin.TAX_TAGS))
    if pages is not None:
        out += (f"\nThese are pages {pages[0]} to {pages[1]} of {pages[2]}; the other pages are read "
                "separately. Answer only what these pages show: a balance or a period printed elsewhere is null.\n")
    if text is not None:
        out += "\nThe document's text:\n" + text
    return out


def _merge(into: dict, more: dict) -> None:
    """A later run of pages added to the reading so far: its rows after the earlier ones, what the
    earlier pages left out filled in, the closing balance the last page printing one shows."""
    for k in ("transactions", "trades", "positions", "lots", "awards"):
        if isinstance(more.get(k), list):
            into[k] = (into.get(k) if isinstance(into.get(k), list) else []) + more[k]
    for k in ("account", "period"):
        if not into.get(k) and more.get(k):
            into[k] = more[k]
    was, add = into.get("period"), more.get("period")
    if isinstance(was, dict) and isinstance(add, dict) and add.get("to"):
        into["period"] = {**was, "to": add["to"]}
    was, add = into.get("balances"), more.get("balances")
    if isinstance(add, dict):
        bal = dict(was) if isinstance(was, dict) else {}
        if bal.get("opening") is None:
            bal["opening"] = add.get("opening")
        if add.get("closing") is not None:
            bal["closing"] = add["closing"]
        into["balances"] = bal
    if isinstance(into.get("confidence"), dict) and isinstance(more.get("confidence"), dict):
        for k, v in more["confidence"].items():
            if isinstance(v, (int, float)) and isinstance(into["confidence"].get(k), (int, float)):
                into["confidence"][k] = min(into["confidence"][k], v)


def extract(value: dict, plugin, hint: str | None, text: str | None = None,
            images: list[bytes] | None = None, use: dict | None = None, job: str = "",
            rung: str = "basic") -> dict:
    """The model's raw reading of one document: `text` for text.extract, `images` (rendered pages)
    for vision.extract. A text longer than one call holds is read in runs of pages (reader.parts):
    the first run says what the document is, and only a statement's further runs are read and merged.
    `rung` is where the first call starts on HMC's model ladder; every further run of the same
    document starts at the rung the first one was answered from (`use["rung"]`), so one reading is
    one model, not a mix of two that each saw half of it.
    Raises Unavailable; the caller marks the document failed with the reason."""
    use = {} if use is None else use
    use.pop("rung", None)   # what the first call below answers, not an earlier reading's
    if text is None:
        return _generate(value, prompt(plugin, hint, None), images, use, job=job, rung=rung)
    runs = reader.parts(text, PART_CLOUD if value.get("backend") in CLOUD else reader.PART_CHARS)
    if len(runs) == 1:
        return _generate(value, prompt(plugin, hint, text), None, use, job=job, rung=rung)
    of = runs[-1][1]
    got = _generate(value, prompt(plugin, hint, runs[0][2], (runs[0][0], runs[0][1], of)), None, use,
                    job=job, rung=rung)
    if got.get("kind") not in LISTS:
        return got
    same = use.get("rung") or rung
    for a, z, run in runs[1:]:
        _merge(got, _generate(value, prompt(plugin, hint, run, (a, z, of)), None, use, job=job, rung=same))
    return got
