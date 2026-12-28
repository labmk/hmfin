"""The reading queue (docs/architecture.md, "Reading and acceptance"): one document at a time, oldest first, in a thread of its
own with its own SQLite connection.

A document goes waiting → reading → proposed, or → failed with the reason, or → discarded when the
reader says it is about no money (an ID, a school letter: `store.refuse` deletes its bytes); failed still gets an
empty proposal, so the person can fill it in by hand and nothing is lost. A proposal a model read is
then tried for auto-accept (`store.auto_accept`); backend `none` and a failed reading never are. A
statement file (CAMT.053, MT940, CSV) is parsed by `statements`, a bank's PDF in a known layout by `layouts`, with no model, and always tried. A document left in
`reading` by a restart is put back to `waiting` at start.
"""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

from . import db, layouts, models, portfolio, proposal, reader, settings, statements, store

log = logging.getLogger("hmfin.worker")
IDLE = 2.0   # s between looks at an empty queue


def read_one(conn, data_dir: Path) -> int | None:
    """Read the oldest waiting document; its id, or None when nothing waits for a model."""
    from . import readings   # which submits through this module's checks
    with db.tx(conn):
        row = readings.next_waiting(conn, data_dir)   # none an agent holds
        if not row:
            return None
        conn.execute("UPDATE document SET state = 'reading' WHERE id = ?", (row["id"],))
    did, hint, plug = row["id"], row["hint"], store.plugin(conn)
    try:
        data = (store.files_dir(data_dir) / row["sha256"]).read_bytes()
        # A bank's export, and a PDF in a layout known here, is parsed, not read: no model, any backend.
        # Ordinary text shares MT940's text/plain and is told apart by its bytes, as the ingest did.
        exported = row["mime"] in statements.MIMES and statements.detect(data) == row["mime"]
        raw = (statements.parse(data, row["mime"]) if exported else
               layouts.parse(reader.pdf_text(data, None) or "") if readings.by_code(conn, data_dir, row) else None)
        if raw:
            prop = store.categorise(conn, proposal.normalise(raw, plug, raw.get("kind") or "statement"))
            store.set_proposal(conn, did, prop, statements.LABEL.get(row["mime"], layouts.LABEL), "proposed")
            try:
                store.auto_accept(conn, did)
            except Exception:
                log.exception("document %s: auto-accept", did)
            return did
        text = images = None
        if row["mime"] == "application/pdf":
            text = reader.pdf_text(data)
            if text is None:
                images = reader.pdf_pages(data)
        elif row["mime"] == "text/plain":
            text = reader.plain_text(data)
            if text is None:
                raise reader.Unreadable("not readable UTF-8 text")
        else:
            images = [data]
        name = "text.extract" if text is not None else "vision.extract"
        value = models.purpose(conn, name)
        if value.get("backend", "none") == "none":
            store.set_proposal(conn, did, proposal.empty(hint), None, "proposed")
            return did
        job, use = f"doc:{row['sha256']}", {}   # `use` keeps which models read it (models._through_hmc)
        raw = models.extract(value, plug, hint, text=text, images=images, use=use, job=job)
        if text is not None and empty_statement(raw):
            # A bank may draw its bookings under a text layer of only letterhead and small print: the
            # text says "statement" and holds nothing to read, so the pages are looked at instead.
            vision = models.purpose(conn, "vision.extract")
            if vision.get("backend", "none") != "none":
                _rejected(use, "nothing read: no bookings, no balances")
                value, text, images = vision, None, reader.pdf_pages(data)
                raw = models.extract(value, plug, hint, images=images, use=use, job=job)
        if isinstance(raw, dict) and raw.get("kind") == proposal.NOT_FINANCE:
            store.refuse(conn, data_dir, did, models.label(value))
            return did
        prop = printed(proposal.normalise(raw, plug, hint), text)
        picture = row["mime"].startswith("image/")
        while (bad := misread(conn, prop, picture)) and use.get("next"):
            # The reading fails a check that only a misread breaks: the next rung of HMC's model
            # ladder reads it again, with no person, until the checks pass or the ladder ends.
            _rejected(use, "; ".join(c["detail"] for c in bad))
            try:
                again = models.extract(value, plug, hint, text=text, images=images, use=use, job=job, rung="next")
            except models.Unavailable as e:   # the reading so far stands and goes to a person
                log.warning("document %s: the next rung did not read it: %s", did, e)
                break
            if isinstance(again, dict) and again.get("kind") == proposal.NOT_FINANCE:
                break   # discarding deletes the bytes: not on a climbed reading's word alone
            raw, prop = again, printed(proposal.normalise(again, plug, hint), text)
        store.set_proposal(conn, did, prop, trail(use) or models.label(value), "proposed")
        try:   # a statement that checks out, and an item with a date and an amount, need no screen
            store.auto_accept(conn, did)
        except Exception:   # the proposal is safe and waits for a person: never mark it failed for this
            log.exception("document %s: auto-accept", did)
    except (reader.Unreadable, models.Unavailable, OSError) as e:
        log.warning("document %s not read: %s", did, e)
        store.set_proposal(conn, did, proposal.empty(hint), None, "failed", str(e)[:300])
    except Exception as e:   # a bug here must not leave the document in `reading` for good
        log.exception("document %s", did)
        store.set_proposal(conn, did, proposal.empty(hint), None, "failed", f"internal error: {type(e).__name__}")
    return did


MISREAD = ("account", "rows", "balance", "trades", "positions", "lots", "awards", "total", "date", "amount")
# A letter that is about money but carries none of its own (kind `other`) has no date or amount to
# misread; a better model would still find none, and each climb is a metered call.
NO_FIGURES = ("other",)


def misread(conn, data: dict, picture: bool = False) -> list[dict]:
    """The failed checks (store.auto_accept's, run without accepting) that mean the model misread the
    document. `continuity` and `accept` depend on other documents, which a better reading cannot change.
    A `picture` read as bookings with neither balance is a screenshot of an account's list, which
    shows none: a better model finds none either. One balance of the two, or no rows, is a misread."""
    checks = (store.statement_checks(conn, data) if data["kind"] == "statement" else
              store.broker_checks(data) if store.is_broker(data) else store.item_checks(data))
    skip = ("date", "amount") if data["kind"] in NO_FIGURES else ()
    if picture and data["kind"] == "statement" and data["transactions"]:
        balances = data.get("balances") or {}
        if balances.get("opening") is None and balances.get("closing") is None:
            skip = ("balance",)
    return [c for c in checks if not c["ok"] and c["name"] in MISREAD and c["name"] not in skip]


def printed(data: dict, text: str | None) -> dict:
    return printed_isins(printed_balances(data, text), text)


def printed_isins(data: dict, text: str | None) -> dict:
    """An ISIN the text does not print was not read but known: it becomes the model's guess, which a
    person confirms (portfolio.security), however sure the model wrote it. One failing its check digit
    is a misread where the text prints a real one, and stays for the checks to refuse."""
    if text is None or data["kind"] != "broker_statement" or len(text) >= reader.MAX_TEXT:
        return data
    flat = re.sub(r"\s", "", text).upper()
    prints = any(portfolio.valid_isin(m) for m in re.findall(r"(?=([A-Z]{2}[A-Z0-9]{9}\d))", flat))

    def own(x: dict) -> dict:
        real = portfolio.valid_isin(x["isin"])
        if not x["isin"] or x["isin"] in flat or (prints and not real):
            return x
        return {**x, "isin": None, "guess": x["isin"] if real else None}
    return {**data, **{k: [own(x) for x in data.get(k) or []] for k in ("trades", "positions", "lots", "awards")}}


def printed_balances(data: dict, text: str | None) -> dict:
    """The proposal without an opening or closing balance its text does not print: such a balance was
    not read. A model that left out rows has reported a closing that made the rest add up, and the
    statement accepted itself with bookings missing. Zero stays: a new account's opening is often
    only implied. A reading of page images has no text to hold it against."""
    if text is None or data["kind"] != "statement" or len(text) >= reader.MAX_TEXT:
        return data
    flat = re.sub(r"[\s'\u2019]", "", text)
    balances = {}
    for k, v in (data.get("balances") or {}).items():
        cents = abs(proposal.cents(v)) if v else 0
        whole = f"{cents // 100:,}".replace(",", "[.,]?")
        balances[k] = v if not cents or re.search(rf"{whole}[.,]{cents % 100:02d}", flat) else None
    return {**data, "balances": balances}


def _rejected(use: dict, why: str) -> None:
    """The answers that read the document so far (one per run of a long one) are marked as rejected,
    and say why; an earlier rejection keeps its own reason."""
    use["attempts"] = [{**a, "outcome": "rejected", "why": why} if a.get("outcome") == "ok" else a
                       for a in use.get("attempts", [])]


def trail(use: dict) -> str | None:
    """The proposal's `model` text when HMC's ladder was used: each model that read the document, in
    order, and what became of its reading, the accepted one last. One answer is just its model (None
    here: the caller's label); the runs of one document read by one model count as one."""
    out = []
    for a in use.get("attempts", []):
        step = f"{a.get('rung')} {a.get('model')}: " + ("read" if a.get("outcome") == "ok" else
                                                        str(a.get("why") or a.get("outcome"))[:80])
        if not out or out[-1] != step:
            out.append(step)
    return " · ".join(out) if len(out) > 1 else None


def empty_statement(raw) -> bool:
    """A reading that says statement and found neither a booking nor a balance."""
    if not isinstance(raw, dict) or raw.get("kind") != "statement":
        return False
    bal = raw.get("balances") if isinstance(raw.get("balances"), dict) else {}
    return not raw.get("transactions") and bal.get("opening") is None and bal.get("closing") is None


class Worker:
    def __init__(self, path: Path, data_dir: Path):
        self.path, self.data_dir = path, data_dir
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        conn = db.connect(self.path)
        conn.execute("UPDATE document SET state = 'waiting' WHERE state = 'reading'")
        self._thread = threading.Thread(target=self._loop, args=(conn,), name="hmfin-worker", daemon=True)
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _loop(self, conn) -> None:
        try:
            store.retry_waiting(conn)   # a release may have changed what a check asks
        except Exception:
            log.exception("retry waiting")
        while not self._stop.is_set():
            try:
                if read_one(conn, self.data_dir) is not None:
                    continue
            except Exception:   # one bad document must never stop the queue
                log.exception("worker")
            self._wake.wait(IDLE)
            self._wake.clear()
