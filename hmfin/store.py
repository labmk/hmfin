"""The household record: documents in, proposals accepted, transactions stored once.

One household, one record (docs/architecture.md, "Interfaces"): every enabled person sees every row, and
each row keeps who added it and who accepted it. So a duplicate is a duplicate for the household,
not per person; HMC's receipt for it names the item already held (spec.md §11).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode

from . import budget, errors, i18n, loans, mount, portfolio, proposal, settings
from .db import tx
from .jurisdictions import get as plugin_of

_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")   # spec.md §11, the id of a uri
AUTO = "auto"   # who accepted a statement or an item that passed its checks (docs/architecture.md, "Reading and acceptance")
BATCH_GAP = 600   # s: uploads by one person this close together are one batch (docs/architecture.md, "Data model")


def uri(kind: str, id_: int) -> str:
    return f"hm://{mount.NAME}/{kind}/{id_}"


def parse_uri(value: str) -> tuple[str, int | str]:
    """`hm://<app>/<kind>/<id>` → (kind, id); 400 for anything else, including another app's."""
    parts = (value or "").split("/")
    if len(parts) != 5 or parts[:3] != ["hm:", "", mount.NAME] or not _ID.match(parts[4]):
        raise errors.Invalid(f"not an hm://{mount.NAME} uri")
    if parts[3] == "month" and _MONTH.match(parts[4]):
        return "month", parts[4]
    if parts[3] not in ("document", "txn", "watch") or not parts[4].isdigit():
        raise errors.NotFound()   # well formed, but no item of ours: unknown, the same 404 as gone
    return parts[3], int(parts[4])


def plugin(conn: sqlite3.Connection):
    return plugin_of(settings.value(settings.JURISDICTION))


def day(iso: str | None) -> str:
    """Day-first, as every date the household reads (hmkit blocks/i18n.md)."""
    if not iso:
        return ""
    y, m, d = iso[:10].split("-")
    return f"{d}.{m}.{y}"


def money(cents_: int | None, currency: str | None = "EUR") -> str:
    if cents_ is None:
        return ""
    sign = "-" if cents_ < 0 else ""
    return f"{sign}{abs(cents_) // 100}.{abs(cents_) % 100:02d} {currency or 'EUR'}"


# --- categories and tags from the plugin ------------------------------------------------------

def seed_plugin(conn: sqlite3.Connection) -> None:
    """The plugin's categories and tax tags as rows, so a household's own sit beside them."""
    p = plugin(conn)
    with tx(conn):
        for slug, name, parent in p.CATEGORIES:
            conn.execute("INSERT INTO category (slug, name, parent, source, grp) VALUES (?, ?, ?, 'plugin', ?) "
                         "ON CONFLICT(slug) DO UPDATE SET name = excluded.name, parent = excluded.parent, "
                         "grp = excluded.grp", (slug, name, parent, p.GROUP.get(slug, "other")))
        for slug, name, _ in p.TAX_TAGS:
            conn.execute("INSERT INTO tag (slug, name, source) VALUES (?, ?, 'plugin') "
                         "ON CONFLICT(slug) DO UPDATE SET name = excluded.name", (slug, name))
    budget.recompute(conn)   # a release may group a category, or tell a recurring payment, otherwise


# --- documents --------------------------------------------------------------------------------

def files_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _event(conn, type_: str, sha: str | None, u: str, label: str, person: str, via: str) -> None:
    conn.execute("INSERT INTO events (at, type, sha256, uri, label, person, via) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (int(time.time()), type_, sha, u, label, person, via))


def named(t, prefix: str, slug: str, default: str) -> str:
    """A group's or category's name in the reader's language. A slug with no entry (a household's own
    category, another country's group) keeps the name it was stored with."""
    try:
        return t(f"{prefix}.{slug}")
    except KeyError:
        return default


def doc_label(row, t=None, *, account: str | None = None) -> str:
    if row["kind"] == "statement":
        who = account or row["counterparty"]
        if row["period_from"]:
            t = t or i18n.translator("en")
            period = t("doc.statement_period", a=day(row["period_from"]), b=day(row["period_to"]))
            return f"{who} · {period}" if who else period
        if who:
            return f"{who} · {day(row['doc_date']) or row['filename']}"
    if row["counterparty"] and row["doc_date"]:
        return f"{row['counterparty']}, {day(row['doc_date'])}"
    return row["filename"]


def add_document(conn: sqlite3.Connection, data_dir: Path, sub: str, data: bytes, filename: str,
                 mime: str, hint: str | None, via: str, within=None) -> tuple[sqlite3.Row, bool]:
    """Store the bytes and queue the document; (row, duplicate). `within(uri)` runs in the same write
    (a staged file is marked attached there, stage.py)."""
    sha = hashlib.sha256(data).hexdigest()
    old = conn.execute("SELECT * FROM document WHERE sha256 = ?", (sha,)).fetchone()
    if old:
        if within:
            with tx(conn):
                within(uri("document", old["id"]))
        return old, True
    path = files_dir(data_dir) / sha
    if not path.exists():
        tmp = path.with_suffix(".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    now = int(time.time())
    with tx(conn):
        last = conn.execute("SELECT batch FROM document WHERE added_by = ? AND added_at >= ? "
                            "ORDER BY id DESC LIMIT 1", (sub, now - BATCH_GAP)).fetchone()
        cur = conn.execute(
            "INSERT INTO document (sha256, filename, mime, size, hint, kind, batch, added_by, via, "
            "added_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)",
            (sha, filename[:200] or sha[:12], mime, len(data), hint,
             proposal.HINTS.get(hint or "", "other"), sub, via, now, now))
        did = cur.lastrowid
        conn.execute("UPDATE document SET batch = ? WHERE id = ?", (last["batch"] if last else did, did))
        row = conn.execute("SELECT * FROM document WHERE id = ?", (did,)).fetchone()
        _event(conn, "added", sha, uri("document", did), doc_label(row), sub, via)
        if within:
            within(uri("document", did))
    return row, False


def document(conn: sqlite3.Connection, did: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM document WHERE id = ?", (did,)).fetchone()
    if not row:
        raise errors.NotFound()
    return row


PICTURED = ("application/pdf", "image/jpeg", "image/png")   # what reader.first_page draws


def next_document(conn: sqlite3.Connection, did: int) -> int | None:
    """Where the Document page's Next goes: the next older document that waits for a person, from the
    newest again after the oldest; with none waiting, the next older document."""
    row = conn.execute("SELECT d.id FROM document d JOIN proposal p ON p.document_id = d.id AND p.state = 'open' "
                       "WHERE d.state IN ('proposed', 'failed') AND d.id <> ? ORDER BY d.id > ?, d.id DESC LIMIT 1",
                       (did, did)).fetchone()
    row = row or conn.execute("SELECT id FROM document WHERE id < ? ORDER BY id DESC LIMIT 1", (did,)).fetchone()
    return row[0] if row else None


def doc_json(conn: sqlite3.Connection, row) -> dict:
    p = conn.execute("SELECT * FROM proposal WHERE document_id = ?", (row["id"],)).fetchone()
    return {
        "id": row["id"], "uri": uri("document", row["id"]), "label": doc_label(row),
        "filename": row["filename"], "mime": row["mime"], "size": row["size"],
        "kind": row["kind"], "state": row["state"], "error": row["error"], "batch": row["batch"],
        "added_by": row["added_by"], "added_at": row["added_at"], "accepted_by": row["accepted_by"],
        "period": {"from": row["period_from"], "to": row["period_to"]} if row["period_from"] else None,
        "date": row["doc_date"], "amount": row["amount_cents"], "currency": row["currency"],
        "counterparty": row["counterparty"], "category": row["category"], "due_on": row["due_on"], "txn": row["txn_id"],
        "payslip": None if row["kind"] != "payslip" else {
            "gross": row["gross_cents"], "tax": row["tax_cents"], "social": row["social_cents"], "txn": row["txn_id"]},
        "proposal": None if not p else {"id": p["id"], "state": p["state"], "model": p["model"],
                                       "data": json.loads(p["data"])},
        "checks": json.loads(p["checks"]) if p and p["checks"] else None,
    }


DOC_WORDS = ("statement", "invoice", "contract", "payslip", "tax_notice", "broker_statement", "other")   # named by doc.kind.*


def find_documents(conn: sqlite3.Connection, q: str, t=None, limit: int = 30) -> list[sqlite3.Row]:
    """Documents, newest first, with every word of `q` in the title, filename, sender or kind."""
    words, out = q.casefold().split(), []
    labels = account_labels(conn)
    for d in conn.execute("SELECT * FROM document WHERE state != 'discarded' ORDER BY COALESCE(doc_date, period_to, '') DESC, id DESC"):
        kind = t("doc.kind." + d["kind"]) if t and d["kind"] in DOC_WORDS else d["kind"] or ""
        hay = " ".join((doc_label(d, t, account=labels.get(d["account_id"])), d["filename"], d["counterparty"] or "", kind)).casefold()
        if all(w in hay for w in words):
            out.append(d)
            if len(out) == limit:
                break
    return out


def documents(conn: sqlite3.Connection, state: str | None = None, batch: int | None = None) -> list[dict]:
    q, args = "SELECT * FROM document WHERE 1", []
    if state:
        q += " AND state = ?"
        args.append(state)
    if batch is not None:
        q += " AND batch = ?"
        args.append(batch)
    return [doc_json(conn, r) for r in conn.execute(q + " ORDER BY id DESC LIMIT 500", args)]


def set_proposal(conn: sqlite3.Connection, did: int, data: dict, model: str | None,
                 state: str, error: str | None = None) -> None:
    """The worker's result: the proposal, and the document's state (proposed or failed)."""
    now = int(time.time())
    with tx(conn):
        conn.execute("INSERT INTO proposal (document_id, data, model, created_at) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(document_id) DO UPDATE SET data = excluded.data, model = excluded.model",
                     (did, json.dumps(data), model, now))
        conn.execute("UPDATE document SET state = ?, error = ?, kind = ?, updated_at = ? WHERE id = ?",
                     (state, error, data["kind"], now, did))


def refuse(conn: sqlite3.Connection, data_dir: Path, did: int, model: str | None) -> None:
    """A document the reader found to be about no money (docs/architecture.md, "Reading and acceptance"):
    discarded with nothing read kept, and its bytes deleted. The row stays, so the same file sent
    again is a duplicate and is not read a second time."""
    row = document(conn, did)
    now = int(time.time())
    with tx(conn):
        conn.execute("INSERT INTO proposal (document_id, data, model, state, created_at, decided_by, decided_at) "
                     "VALUES (?, ?, ?, 'discarded', ?, ?, ?) ON CONFLICT(document_id) DO UPDATE SET "
                     "data = excluded.data, model = excluded.model, state = 'discarded', "
                     "decided_by = excluded.decided_by, decided_at = excluded.decided_at",
                     (did, json.dumps(proposal.empty(None)), model, now, AUTO, now))
        conn.execute("UPDATE document SET state = 'discarded', kind = 'other', error = ?, updated_at = ? WHERE id = ?",
                     ("not a finance document", now, did))
        # Before the commit: the revision it brings must already read as a document without a file (carried.py).
        (files_dir(data_dir) / row["sha256"]).unlink(missing_ok=True)


def read_again(conn: sqlite3.Connection, pid: int) -> None:
    """An open proposal's document back in the queue, as if it had just arrived. The reading it has
    stays until the worker writes the new one. A person asked, so it is no longer the agent's alone, nor code's."""
    with tx(conn):
        conn.execute("UPDATE document SET state = 'waiting', by_agent = 0, by_code = 0, error = NULL, updated_at = ? "
                     "WHERE id = (SELECT document_id FROM proposal WHERE id = ?)", (int(time.time()), pid))


def remove_document(conn: sqlite3.Connection, data_dir: Path, sub: str, did: int, via: str) -> None:
    """Undo (spec.md §11 `DELETE <resolve>`), or a person's delete. A transaction another
    document still holds stays (`txn_source`); one only this document held goes with it."""
    row = document(conn, did)
    with tx(conn):
        tids = [r[0] for r in conn.execute("SELECT txn_id FROM txn_source WHERE document_id = ?", (did,))]
        conn.execute("DELETE FROM txn_source WHERE document_id = ?", (did,))
        for t in tids:
            if not conn.execute("SELECT 1 FROM txn_source WHERE txn_id = ?", (t,)).fetchone():
                _drop_txn(conn, t)
        conn.execute("DELETE FROM item_tag WHERE item_kind = 'document' AND item_id = ?", (did,))
        conn.execute("DELETE FROM document WHERE id = ?", (did,))
        _event(conn, "removed", row["sha256"], uri("document", did), doc_label(row), sub, via)
    budget.recompute(conn)   # the history changed, so what recurs may have
    try:
        (files_dir(data_dir) / row["sha256"]).unlink()
    except FileNotFoundError:
        pass


# --- accepting ----------------------------------------------------------------------------------

def _find_account(conn, acc: dict | None) -> int | None:
    """The account a statement names, if it is already held: by IBAN, else by name and institution.
    A depot is its number alone: the bank behind one is renamed or replaced (FinTech Group, flatex,
    flatexDEGIRO), and each name made a new depot holding the same shares again."""
    if not acc or not (acc.get("iban") or acc.get("name")):
        raise errors.Invalid("a statement needs the account it is about: an IBAN or a name")
    if acc.get("iban"):
        r = conn.execute("SELECT id FROM fin_account WHERE iban = ?", (acc["iban"],)).fetchone()
    elif acc.get("kind") == "depot" and (number := depot_number(acc["name"])):
        r = next((x for x in conn.execute("SELECT id, name FROM fin_account WHERE kind = 'depot' ORDER BY id")
                  if depot_number(x["name"]) == number), None)
    else:
        r = conn.execute("SELECT id FROM fin_account WHERE iban IS NULL AND name = ? AND institution = ?",
                         (acc["name"], acc.get("institution") or "")).fetchone()
    return r[0] if r else None


def depot_number(name: str | None) -> str | None:
    """The number in a depot's name ("Depot 0000123" is 0000123), None when it has none."""
    found = re.findall(r"\d{5,}", name or "")
    return found[-1] if found else None


def _account(conn, acc: dict | None) -> int:
    found = _find_account(conn, acc)
    if found:
        if acc.get("holder"):
            conn.execute("UPDATE fin_account SET holder = ? WHERE id = ? AND holder = ''", (acc["holder"], found))
        return found
    return conn.execute(
        "INSERT INTO fin_account (name, kind, institution, iban, holder, currency, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (acc.get("name") or acc["iban"], acc.get("kind") or "bank", acc.get("institution") or "",
         acc.get("iban"), acc.get("holder") or "", acc.get("currency") or "EUR", int(time.time()))).lastrowid


def _tag(conn, kind: str, item_id: int, slugs: list[str], sub: str, by_model: bool) -> None:
    for s in slugs:
        t = conn.execute("SELECT id FROM tag WHERE slug = ?", (s,)).fetchone()
        if t:
            conn.execute("INSERT OR IGNORE INTO item_tag (tag_id, item_kind, item_id, set_by, by_model) "
                         "VALUES (?, ?, ?, ?, ?)", (t[0], kind, item_id, sub, int(by_model)))


# Names that carry other people's sales: what one booking through them was says nothing about the next.
_CARRIERS = re.compile(r"^(?:visa )?(?:paypal|issuer|first data|adyen|klarna|sumup|hobex|concardis|global collect|ppro)\b")


def categorise(conn: sqlite3.Connection, data: dict) -> dict:
    """The rows code read (an export, a PDF of layouts.py) with a category and tax tags where they have none:
    what most earlier bookings of the same payee carry, else what the country's words say (plugin.WORDS).
    A person's rule still outranks it on accept."""
    if all(r["category"] for r in data["transactions"]):
        return data
    wanted = {proposal.counterparty_key(r["counterparty"]) for r in data["transactions"]}
    seen: dict[str, dict[str, list[int]]] = {}
    for t in conn.execute("SELECT id, counterparty, category FROM txn WHERE category IS NOT NULL AND category != 'other'"):
        if (key := proposal.counterparty_key(t["counterparty"])) in wanted and key and not _CARRIERS.match(key):
            seen.setdefault(key, {}).setdefault(t["category"], []).append(t["id"])
    learned = {}
    for key, by in seen.items():
        cat, ids = max(by.items(), key=lambda x: len(x[1]))
        marks = ",".join("?" * len(ids[-200:]))
        tags = [r[0] for r in conn.execute(
            f"SELECT t.slug FROM item_tag i JOIN tag t ON t.id = i.tag_id WHERE i.item_kind = 'txn' AND i.item_id IN ({marks}) "
            "GROUP BY t.slug HAVING COUNT(*) * 2 > ?", (*ids[-200:], len(ids[-200:])))]
        learned[key] = (cat, tags)
    rows = []
    for r in data["transactions"]:
        if not r["category"]:
            says = f"{r['counterparty'] or ''} {r['purpose'] or ''}".casefold()
            cat, tags = learned.get(proposal.counterparty_key(r["counterparty"])) or (
                next((c for c, words in plugin(conn).WORDS if re.search(words, says)), None), [])
            r = {**r, "category": cat, "tags": r["tags"] or tags}
        rows.append(r)
    return {**data, "transactions": rows}


NEAR = 4   # days a picture may date a booking off the day the statement books it


def _full(data: dict) -> bool:
    """A statement that proves its own completeness: a period, both balances, and rows that make up the
    difference between them. A picture of an account's list has none of it."""
    bal, per = data.get("balances") or {}, data.get("period") or {}
    if not (bal.get("opening") and bal.get("closing") and per.get("from") and per.get("to")):
        return False
    return proposal.cents(bal["opening"]) + sum(proposal.cents(r["amount"]) for r in data["transactions"]) == proposal.cents(bal["closing"])


# A booking no complete statement stands behind: only pictures, or exports without balances, showed it.
_LOOSE = ("EXISTS (SELECT 1 FROM txn_source s WHERE s.txn_id = t.id) AND NOT EXISTS (SELECT 1 FROM txn_source s "
          "JOIN document d ON d.id = s.document_id WHERE s.txn_id = t.id AND d.opening_cents IS NOT NULL AND d.closing_cents IS NOT NULL)")


def _held_rows(conn, acc: int, data: dict) -> tuple[list[int | None], list[int]]:
    """Which booking already held each row of a statement is, by position, when their texts cannot tell: its
    id, None for a new one, 0 for one not to be stored; and the held bookings the statement disproves.

    - The same statement as another file (one period, both balances alike) is that one's bookings.
    - A complete statement is the truth for its days: a loose booking in them is the row of its amount on
      its day, else within `NEAR` days, or it never happened (a picture's row read twice).
    - A picture's row is a held booking of its day and amount. In days a complete statement covers, it adds none."""
    rows, per = data["transactions"], data.get("period") or {}
    out: list[int | None] = [None] * len(rows)
    days = sorted(r["booking_date"] for r in rows)
    lo, hi = per.get("from") or (days[0] if days else None), per.get("to") or (days[-1] if days else None)
    if not lo or not hi:
        return out, []
    ord_ = lambda d: dt.date.fromisoformat(d).toordinal()   # noqa: E731

    def match(held: list, far: int, alike: bool = False) -> set[int]:
        used: set[int] = set()
        for reach in dict.fromkeys((0, far)):
            for i, r in enumerate(rows):
                if out[i] is not None:
                    continue
                near = [h for h in held if h["id"] not in used and h["amount_cents"] == proposal.cents(r["amount"])
                        and abs(ord_(h["booking_date"]) - ord_(r["booking_date"])) <= reach
                        and (not alike or _alike(h["counterparty"], r["counterparty"]))]
                if near:
                    best = min(near, key=lambda h: (abs(ord_(h["booking_date"]) - ord_(r["booking_date"])),
                                                    not _alike(h["counterparty"], r["counterparty"]), h["id"]))
                    out[i] = best["id"]
                    used.add(best["id"])
        return used
    if _full(data):
        bal = data["balances"]
        same = conn.execute("SELECT id FROM document WHERE kind = 'statement' AND state = 'accepted' AND account_id = ? AND "
                            "period_from = ? AND period_to = ? AND opening_cents = ? AND closing_cents = ?",
                            (acc, lo, hi, _cents(bal["opening"]), _cents(bal["closing"]))).fetchone()
        if same:
            match(conn.execute("SELECT t.* FROM txn t JOIN txn_source s ON s.txn_id = t.id WHERE s.document_id = ? ORDER BY t.id",
                               (same["id"],)).fetchall(), NEAR)
            return [x or 0 for x in out], []
        loose = conn.execute(f"SELECT t.* FROM txn t WHERE t.account_id = ? AND t.booking_date BETWEEN ? AND ? AND {_LOOSE} "
                             "ORDER BY t.id", (acc, lo, hi)).fetchall()
        used = match(loose, NEAR)
        return out, [t["id"] for t in loose if t["id"] not in used]
    spans = conn.execute("SELECT period_from, period_to FROM document WHERE kind = 'statement' AND state = 'accepted' AND account_id = ? "
                         "AND opening_cents IS NOT NULL AND closing_cents IS NOT NULL AND period_to >= ? AND period_from <= ?",
                         (acc, lo, hi)).fetchall()
    held = conn.execute("SELECT t.* FROM txn t WHERE t.account_id = ? AND t.booking_date BETWEEN ? AND ? ORDER BY t.id",
                        (acc, lo, hi)).fetchall()
    match(held, 0, alike=True)
    for i, r in enumerate(rows):
        if out[i] is None and any(s["period_from"] <= r["booking_date"] <= s["period_to"] for s in spans):
            out[i] = 0   # covered: the statement does not have it
    return out, []


def _alike(a: str | None, b: str | None) -> bool:
    """Two prints of one payee begin with the same word ("VAG", "VAG Verkehrs-AG"); an unnamed one may be any."""
    x, y = proposal.counterparty_key(a).split(), proposal.counterparty_key(b).split()
    return not x or not y or x[0] == y[0]


def _drop_txn(conn, tid: int) -> None:
    conn.execute("UPDATE document SET txn_id = NULL WHERE txn_id = ?", (tid,))
    conn.execute("DELETE FROM item_tag WHERE item_kind = 'txn' AND item_id = ?", (tid,))
    conn.execute("DELETE FROM txn WHERE id = ?", (tid,))


def accept(conn: sqlite3.Connection, sub: str, pid: int, edited: dict | None = None) -> dict:
    """Accept one proposal, as the person sees it or with their edit. A statement stores each of
    its transactions once; any other kind sets the document's facts and its reminders."""
    p = conn.execute("SELECT * FROM proposal WHERE id = ?", (pid,)).fetchone()
    if not p:
        raise errors.NotFound()
    if p["state"] != "open":
        raise errors.Conflict(f"this proposal is already {p['state']}")
    doc = document(conn, p["document_id"])
    if doc["state"] in ("waiting", "reading"):
        raise errors.Conflict("the document is still being read", key="err.still_reading")
    data = proposal.normalise(edited, plugin(conn), doc["hint"]) if edited is not None else json.loads(p["data"])
    by_model = edited is None and p["model"] is not None
    now = int(time.time())
    stored = already = replaced = 0
    with tx(conn):
        if data["kind"] == "statement":
            bad = [i + 1 for i, r in enumerate(data["transactions"]) if not (r["booking_date"] and r["amount"])]
            if bad:
                raise errors.Invalid(f"rows {', '.join(map(str, bad))} need a booking date and an amount",
                                     key="err.rows_incomplete", rows=", ".join(map(str, bad)))
            acc = _account(conn, data["account"])
            # A person's correction outranks the model's guess (docs/architecture.md, "Reading and acceptance").
            rules = {x["key"]: x["category"] for x in conn.execute("SELECT key, category FROM rule WHERE active = 1")}
            seen: dict[str, int] = {}
            full = _full(data)
            same, gone = _held_rows(conn, acc, data)
            for tid in gone:
                _drop_txn(conn, tid)
            replaced = len(gone)
            for r, held in zip(data["transactions"], same):
                rkey = proposal.counterparty_key(r["counterparty"])
                category = rules.get(rkey) or r["category"]
                base = proposal.dedup_key(acc, r)
                seen[base] = seen.get(base, 0) + 1   # the n-th identical line of this statement
                key = f"{base}#{seen[base]}"
                if held is not None:
                    already += 1
                    if held and full and not conn.execute("SELECT 1 FROM txn WHERE dedup_key = ? AND id != ?", (key, held)).fetchone():
                        # the statement's own words and day in place of the picture's; a category stays
                        conn.execute("UPDATE txn SET booking_date = ?, value_date = ?, counterparty = ?, purpose = ?, reference = ?, "
                                     "category = COALESCE(category, ?), dedup_key = ? WHERE id = ?",
                                     (r["booking_date"], r["value_date"], r["counterparty"] or "", r["purpose"] or "",
                                      r["reference"] or "", category, key, held))
                    if held:
                        conn.execute("INSERT OR IGNORE INTO txn_source (txn_id, document_id) VALUES (?, ?)", (held, doc["id"]))
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO txn (account_id, booking_date, value_date, amount_cents, currency, "
                    "counterparty, purpose, reference, category, dedup_key, accepted_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (acc, r["booking_date"], r["value_date"], proposal.cents(r["amount"]),
                     (data["account"] or {}).get("currency") or "EUR", r["counterparty"] or "",
                     r["purpose"] or "", r["reference"] or "", category, key, sub, now))
                if cur.rowcount:
                    stored += 1
                    if rkey in rules:
                        conn.execute("UPDATE rule SET hits = hits + 1 WHERE key = ?", (rkey,))
                    tid = cur.lastrowid
                    _tag(conn, "txn", tid, r["tags"], sub, by_model)
                else:
                    already += 1
                    tid = conn.execute("SELECT id FROM txn WHERE dedup_key = ?", (key,)).fetchone()[0]
                conn.execute("INSERT OR IGNORE INTO txn_source (txn_id, document_id) VALUES (?, ?)",
                             (tid, doc["id"]))
            per = data["period"] or {}
            days = sorted(r["booking_date"] for r in data["transactions"])
            bal = data.get("balances") or {}
            conn.execute("UPDATE document SET period_from = ?, period_to = ?, account_id = ?, opening_cents = ?, "
                         "closing_cents = ? WHERE id = ?",
                         (per.get("from") or (days[0] if days else None), per.get("to") or (days[-1] if days else None),
                          acc, _cents(bal.get("opening")), _cents(bal.get("closing")), doc["id"]))
        elif is_broker(data):
            stored, already = _accept_broker(conn, sub, doc["id"], data)
        else:
            it = data["item"] or {}
            conn.execute(
                "UPDATE document SET doc_date = ?, amount_cents = ?, currency = ?, counterparty = ?, "
                "category = ?, due_on = ? WHERE id = ?",
                (it.get("date"), proposal.cents(it["amount"]) if it.get("amount") else None,
                 it.get("currency"), it.get("counterparty"), it.get("category"), it.get("due_on"), doc["id"]))
            _tag(conn, "document", doc["id"], it.get("tags") or [], sub, by_model)
            pay = (data.get("payslip") or {}) if data["kind"] == "payslip" else {}
            conn.execute("UPDATE document SET gross_cents = ?, tax_cents = ?, social_cents = ?, txn_id = NULL "
                         "WHERE id = ?", (*(proposal.cents(pay[k]) if pay.get(k) else None
                                            for k in ("gross", "tax", "social")), doc["id"]))
            who = it.get("counterparty") or doc["filename"]
            # A paper from the archive needs no reminder: what fell due long ago was paid or settled then.
            if it.get("due_on") and it["due_on"] >= (dt.date.today() - dt.timedelta(days=BILL_DAYS[1])).isoformat():
                amount = f" {money(proposal.cents(it['amount']), it.get('currency'))}" if it.get("amount") else ""
                conn.execute("INSERT INTO reminder (kind, on_date, text, document_id, created_at) "
                             "VALUES ('due', ?, ?, ?, ?)", (it["due_on"], f"Pay {who}{amount}", doc["id"], now))
            c = it.get("contract")
            if c:
                cid = conn.execute(
                    "INSERT INTO contract (counterparty, kind, start_on, end_on, notice_days, document_id, "
                    "added_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (who, c["kind"], c["start_on"], c["end_on"], c["notice_days"], doc["id"], sub, now)).lastrowid
                if c["end_on"]:
                    if c["notice_days"]:
                        notice = (dt.date.fromisoformat(c["end_on"]) - dt.timedelta(days=c["notice_days"])).isoformat()
                        conn.execute("INSERT INTO reminder (kind, on_date, text, contract_id, created_at) "
                                     "VALUES ('notice', ?, ?, ?, ?)",
                                     (notice, f"Last day to cancel {who}", cid, now))
                    conn.execute("INSERT INTO reminder (kind, on_date, text, contract_id, created_at) "
                                 "VALUES ('contract_end', ?, ?, ?, ?)", (c["end_on"], f"{who} ends", cid, now))
        conn.execute("UPDATE proposal SET state = 'accepted', data = ?, decided_by = ?, decided_at = ? WHERE id = ?",
                     (json.dumps(data), sub, now, pid))
        conn.execute("UPDATE document SET state = 'accepted', kind = ?, error = NULL, accepted_by = ?, "
                     "accepted_at = ?, updated_at = ? WHERE id = ?", (data["kind"], sub, now, now, doc["id"]))
        if data["kind"] in ("statement", "payslip", "invoice", "tax_notice"):
            link_payments(conn)
    if data["kind"] == "statement":
        budget.recompute(conn)   # the plan follows the history (docs/architecture.md, "Reading and acceptance")
    return {"document": doc["id"], "stored": stored, "already": already, "replaced": replaced}


# A salary is paid around the payslip's date: late in the month it covers, or early in the next. A bill
# is paid from shortly before its date (a debit announced with it) to well after it is due.
PAYSLIP_DAYS = 20
BILL_DAYS = (10, 60)
# Words many names share, so they say nothing about who was paid.
_PLAIN = {"gmbh", "bank", "aktiengesellschaft", "nuernberg", "germany", "deutschland", "deutsche", "international", "europe", "service", "online"}


def _names(*texts: str | None) -> set[str]:
    t = " ".join(x or "" for x in texts).casefold()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        t = t.replace(a, b)
    return {w for w in re.findall(r"[^\W\d_]{4,}", t)} - _PLAIN


def link_payments(conn: sqlite3.Connection) -> None:
    """Each accepted payslip, bill and tax notice onto the booking that paid it: the same amount, no other
    paper's, the nearest day first. A payslip's credit lies within `PAYSLIP_DAYS` of its date; a bill's
    or a notice's within `BILL_DAYS` before its date and after its due day, and a bill's booking names who
    sent it. One whose statement is not in yet waits for it. The link only explains the booking: nothing
    is counted twice. A paid bill's reminder is done."""
    for d in conn.execute("SELECT id, kind, doc_date, due_on, amount_cents, counterparty FROM document WHERE "
                          "kind IN ('payslip', 'invoice', 'tax_notice') AND state = 'accepted' AND txn_id IS NULL "
                          "AND doc_date IS NOT NULL AND (amount_cents > 0 OR kind != 'payslip') AND amount_cents != 0 "
                          "ORDER BY doc_date, id").fetchall():
        before, after = (PAYSLIP_DAYS, PAYSLIP_DAYS) if d["kind"] == "payslip" else BILL_DAYS
        until = max(d["doc_date"], d["due_on"] or "") if d["kind"] != "payslip" else d["doc_date"]
        for t in conn.execute(
                "SELECT id, counterparty, purpose FROM txn t WHERE t.amount_cents = ? AND t.status = 'booked' "
                "AND t.booking_date BETWEEN date(?, ?) AND date(?, ?) "
                "AND NOT EXISTS (SELECT 1 FROM document x WHERE x.txn_id = t.id) "
                "ORDER BY abs(julianday(t.booking_date) - julianday(?)), t.id",
                (d["amount_cents"], d["doc_date"], f"-{before} days", until, f"+{after} days", d["doc_date"])).fetchall():
            if d["kind"] == "invoice" and not _names(d["counterparty"]) & _names(t["counterparty"], t["purpose"]):
                continue
            conn.execute("UPDATE document SET txn_id = ? WHERE id = ?", (t["id"], d["id"]))
            conn.execute("UPDATE reminder SET done_by = ?, done_at = ? WHERE document_id = ? AND kind = 'due' "
                         "AND done_at IS NULL", (AUTO, int(time.time()), d["id"]))
            break


def is_broker(data: dict) -> bool:
    return data["kind"] == "broker_statement" and bool(
        data.get("trades") or data.get("positions") or data.get("lots"))


def _trade_row(t: dict) -> dict:
    return {"on_date": t["on_date"], "kind": t["kind"], "isin": t["isin"], "name": t.get("name"),
            "quantity_micro": portfolio.micro(t["quantity"]) if t.get("quantity") else 0,
            "amount_cents": _cents(t.get("amount")) or 0, "fee_cents": _cents(t.get("fee")) or 0,
            "tax_cents": _cents(t.get("tax")) or 0}


def _position_ok(p: dict) -> bool:
    return bool(not portfolio.named(p) and p.get("on_date") and p.get("quantity"))


def _award_ok(a: dict) -> bool:
    return bool(not portfolio.named(a) and a.get("quantity"))


def _lot_ok(x: dict) -> bool:
    return _position_ok(x) and bool(x.get("price")) and portfolio.micro(x["quantity"]) > 0


def _accept_broker(conn, sub: str, did: int, data: dict) -> tuple[int, int]:
    """hmfin#2: a broker's document. Its trades are stored once (portfolio.trade_key), its lots as the
    buys not held yet (portfolio.add_lots), its positions become the day's price and the quantity the
    trades are checked against. The depot is found or created like a bank account, by name and institution."""
    acc = _account(conn, {**(data["account"] or {}), "kind": "depot"})
    stored = already = 0
    for i, t in enumerate(data.get("trades") or []):
        row = _trade_row(t)
        bad = portfolio.check_trade(row)
        if bad:
            raise errors.Invalid(f"trade {i + 1}: {bad}")
        _, new = portfolio.add_trade(conn, acc, row, sub, did, t.get("name"), t.get("currency"), t.get("guess"))
        stored += new
        already += not new
    lots = data.get("lots") or []
    for i, x in enumerate(lots):
        if not _lot_ok(x):
            raise errors.Invalid(f"purchase {i + 1}: a share, a day, a quantity and a price")
    new, held = portfolio.add_lots(conn, acc, [
        {**x, "guess": x.get("guess"), "quantity_micro": portfolio.micro(x["quantity"]), "price_e4": portfolio.e4(x["price"])}
        for x in lots], sub, did)
    stored, already = stored + new, already + held
    for i, p in enumerate(data.get("positions") or []):
        if not _position_ok(p):
            raise errors.Invalid(f"position {i + 1}: a share, a day and a quantity")
        q = portfolio.micro(p["quantity"])
        sec = portfolio.security(conn, p["isin"], p.get("name"), p.get("currency"), p.get("guess"))
        price = portfolio.e4(p["price"]) if p.get("price") else (
            portfolio.per_unit(_cents(p["value"]), q) if p.get("value") and q else None)
        if price is not None:
            portfolio.set_price(conn, sec, p["on_date"], price, "statement", did)
        portfolio.add_position(conn, did, acc, sec, p["on_date"], q)
    on = max([p["on_date"] for p in data.get("positions") or []], default=None) or (data.get("period") or {}).get("to")
    for i, a in enumerate(data.get("awards") or []):
        if not _award_ok(a) or not on:
            raise errors.Invalid(f"award {i + 1}: a share and a quantity")
        sec = portfolio.security(conn, a["isin"], a.get("name"), a.get("currency"), a.get("guess"))
        conn.execute("INSERT INTO award (document_id, account_id, security_id, on_date, granted_on, vests_on, quantity_micro) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (did, acc, sec, on, a["granted_on"], a["vests_on"], portfolio.micro(a["quantity"])))
    days = sorted([t["on_date"] for t in data.get("trades") or [] if t.get("on_date")]
                  + [p["on_date"] for p in data.get("positions") or [] if p.get("on_date")])
    per = data.get("period") or {}
    conn.execute("UPDATE document SET account_id = ?, doc_date = ?, counterparty = ?, period_from = ?, period_to = ? "
                 "WHERE id = ?", (acc, days[-1] if days else None, (data["account"] or {}).get("institution"),
                                  per.get("from"), per.get("to"), did))
    return stored, already


def broker_checks(data: dict) -> list[dict]:
    """A broker's document accepts itself when it names its depot and every row is whole: a share (a
    printed ISIN keeps its check digit; without one a name is enough), a day, a kind, an amount and,
    to buy or sell, a quantity; and when the purchases it lists add up to the holdings it states."""
    acc = data["account"] or {}
    out = [_check("account", bool(acc.get("name") or acc.get("iban")),
                  "names its depot" if acc.get("name") or acc.get("iban") else "names no depot")]
    trades, positions = data.get("trades") or [], data.get("positions") or []
    bad = [f"{i + 1} ({e})" for i, t in enumerate(trades)
           if (e := portfolio.check_trade(_trade_row(t)) or (None if t.get("amount") else "no amount"))]
    out.append(_check("trades", not bad, f"trades {', '.join(bad)}" if bad else f"{len(trades)} trades, each whole"))
    badp = [str(i + 1) for i, p in enumerate(positions) if not _position_ok(p)]
    if "lots" not in data:
        # Read before a holding without an ISIN was kept: it may state holdings this reading lacks.
        out.append(_check("positions", False, "read by an earlier version, which left out holdings without an ISIN: read it again"))
    else:
        out.append(_check("positions", not badp, f"positions {', '.join(badp)} lack a name or a valid ISIN, a day or a quantity"
                          if badp else f"{len(positions)} positions, each whole"))
    if data.get("lots"):
        out.append(_lots_check(data["lots"], [] if badp else positions))
    awards = data.get("awards") or []
    if awards:
        bada = [str(i + 1) for i, a in enumerate(awards) if not _award_ok(a)]
        out.append(_check("awards", not bada, f"awards {', '.join(bada)} lack a share or a quantity" if bada
                          else f"{len(awards)} awards not handed over yet, each whole"))
    if data.get("total") and positions and not badp:
        out.append(_total_check(data["total"], positions, awards))
    return out


def _total_check(total: str, positions: list[dict], awards: list[dict]) -> dict:
    """The holdings are worth what the paper prints for them together, with or without the awards. Plans left out of a holding are
    seen only here: the purchases read still add up to the holding read. A hundredth is rounding."""
    want = _cents(total)
    got = sum(_cents(p["value"]) if p.get("value") else
              portfolio.value_cents(portfolio.micro(p["quantity"]), portfolio.e4(p["price"]) if p.get("price") else 0)
              for p in positions)
    ok = any(abs(x - want) * 100 <= want for x in (got, got + sum(_cents(a.get("value")) or 0 for a in awards)))
    return _check("total", ok, "the holdings are worth the total printed" if ok else
                  f"the holdings are worth {got / 100:.2f}, the paper prints {want / 100:.2f} for all of them")


def _lots_check(lots: list[dict], positions: list[dict]) -> dict:
    bad = [str(i + 1) for i, x in enumerate(lots) if not _lot_ok(x)]
    if bad:
        return _check("lots", False, f"purchases {', '.join(bad)} lack a share, a day, a quantity or a price")
    share = lambda x: x["isin"] or portfolio.name_key(x["name"])   # noqa: E731
    sums: dict[str, int] = {}
    for x in lots:
        sums[share(x)] = sums.get(share(x), 0) + portfolio.micro(x["quantity"])
    stated = {share(p): portfolio.micro(p["quantity"]) for p in positions}
    off = [f"{x['name'] or x['isin']}: the purchases add up to {portfolio.qty_text(sums[k])}, the holdings say "
           + (portfolio.qty_text(stated[k]) if k in stated else "nothing")
           for k, x in {share(x): x for x in lots}.items() if sums[k] != stated.get(k)]
    return _check("lots", not off, "; ".join(off) if off else f"{len(lots)} purchases add up to the holdings")


def _cents(amount: str | None) -> int | None:
    return proposal.cents(amount) if amount else None


# --- accepting without a screen -----------------------------------------------------------------

def _check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def statement_checks(conn: sqlite3.Connection, data: dict) -> list[dict]:
    """The checks a statement passes to be accepted without a person (docs/architecture.md, "Reading and acceptance"): the account is known or new, every row has a date and an amount, opening plus the
    rows is the closing balance to the cent, and the opening is where the account's previous
    statement left off. All of them are listed, passed or not, so the screen can say what was seen."""
    out = []
    acc = data["account"] or {}
    if not (acc.get("iban") or acc.get("name")):
        out.append(_check("account", False, "the statement names no account: no IBAN, no name"))
        acc_id = None
    elif acc.get("iban") and not proposal.iban_ok(acc["iban"]):
        out.append(_check("account", False, "the IBAN's check digits fail: a digit was misread"))
        acc_id = None
    else:
        acc_id = _find_account(conn, acc)
        out.append(_check("account", True, "a known account (IBAN match)" if acc_id else "the account's first statement"))
    rows = data["transactions"]
    bad = [str(i + 1) for i, r in enumerate(rows) if not (r["booking_date"] and r["amount"])]
    out.append(_check("rows", not bad, f"rows {', '.join(bad)} lack a booking date or an amount" if bad
                      else f"{len(rows)} rows, each with a date and an amount"))
    bal = data.get("balances") or {}
    opening, closing = _cents(bal.get("opening")), _cents(bal.get("closing"))
    cur = (data["account"] or {}).get("currency") or "EUR"
    if opening is None or closing is None or bad:
        out.append(_check("balance", False, "the opening or the closing balance was not read" if not bad
                          else "the rows cannot be added up"))
    else:
        total = sum(proposal.cents(r["amount"]) for r in rows)
        out.append(_check("balance", opening + total == closing,
                          f"opening {money(opening, cur)} plus rows {money(total, cur)} is {money(opening + total, cur)}, "
                          f"the statement says closing {money(closing, cur)}" if opening + total != closing
                          else "opening plus rows equals closing"))
    out.append(_continuity(conn, data, acc_id, opening, cur))
    return out


def _continuity(conn, data: dict, acc_id: int | None, opening: int | None, cur: str) -> dict:
    """This statement's opening against what the account's previous accepted statement says the
    balance was at that day, when the two meet or overlap; after a gap there is nothing to compare,
    and the check passes. Where the two overlap (a statement running a few days into the next
    month), that is the previous opening plus its rows booked before this one starts."""
    if acc_id is None:
        return _check("continuity", True, "no earlier statement for this account")
    held = conn.execute("SELECT COUNT(*) FROM document WHERE kind = 'statement' AND state = 'accepted' "
                        "AND account_id = ? AND opening_cents IS NOT NULL", (acc_id,)).fetchone()[0]
    if not held:
        return _check("continuity", True, "no earlier statement for this account")
    per = data["period"] or {}
    days = sorted(r["booking_date"] for r in data["transactions"] if r["booking_date"])
    start = per.get("from") or (days[0] if days else None)
    if not start:
        return _check("continuity", False, "the statement has no period, so it cannot be placed after the previous one")
    prev = conn.execute("SELECT * FROM document WHERE kind = 'statement' AND state = 'accepted' AND account_id = ? "
                        "AND opening_cents IS NOT NULL AND period_from < ? ORDER BY period_from DESC, id DESC LIMIT 1",
                        (acc_id, start)).fetchone()
    if not prev:
        return _check("continuity", True, "no earlier statement for this account")
    if opening is None:
        return _check("continuity", False, "the opening balance was not read")
    if prev["period_to"] and (dt.date.fromisoformat(prev["period_to"]) + dt.timedelta(days=1)).isoformat() < start:
        # A gap: the statements between were never sent ("continuity cannot be
        # reached ... saldo from the statement is a single source of truth"). This one's own balances
        # stand; the days between are a gap on the balance line.
        return _check("continuity", True, f"no statement covers {day(prev['period_to'])} to {day(start)}: "
                                          "this one's balances stand on their own")
    if prev["closing_cents"] is not None and (not prev["period_to"] or prev["period_to"] < start):
        expect, how = prev["closing_cents"], f"the previous statement closed at {{}} on {day(prev['period_to'])}"
    else:
        total = conn.execute("SELECT COALESCE(SUM(t.amount_cents), 0) FROM txn t JOIN txn_source s ON s.txn_id = t.id "
                             "WHERE s.document_id = ? AND t.booking_date < ?", (prev["id"], start)).fetchone()[0]
        expect, how = prev["opening_cents"] + total, f"the previous statement, overlapping, puts the balance at {{}} on {day(start)}"
    ok = expect == opening
    if not ok and opening == 0 and (data["account"] or {}).get("kind") == "card":
        return _check("continuity", True, "a card's statement opens at zero: the bank account settled the previous one")
    return _check("continuity", ok, "opening follows the previous statement" if ok
                  else f"opening is {money(opening, cur)} but " + how.format(money(expect, cur)))


def item_checks(data: dict) -> list[dict]:
    it = data["item"] or {}
    amount = it.get("amount")
    if not amount:
        why = "no amount was read"
    elif data["kind"] == "invoice" and proposal.cents(amount) > 0:
        # An invoice is a bill the household pays; one it issued itself is accepted by hand.
        why = "an invoice is money out, but the amount read is positive"
    else:
        why = None
    return [_check("date", bool(it.get("date")), "has a date" if it.get("date") else "no date was read"),
            _check("amount", why is None, why or "has an amount")]


def auto_accept(conn: sqlite3.Connection, did: int, _again: bool = True) -> bool:
    """Accept the document's proposal on its own when its checks pass (actor `auto`); else keep it
    `proposed` with the checks stored, so the person is told which one failed. True when accepted.
    A statement accepted may be the one a waiting statement was missing, so those are tried again."""
    p = conn.execute("SELECT p.* FROM proposal p JOIN document d ON d.id = p.document_id "
                     "WHERE p.document_id = ? AND p.state = 'open' AND d.state = 'proposed'", (did,)).fetchone()
    if not p:
        return False
    data = json.loads(p["data"])
    checks = (statement_checks(conn, data) if data["kind"] == "statement" else
              broker_checks(data) if is_broker(data) else item_checks(data))
    ok = all(c["ok"] for c in checks)
    if ok:
        try:
            done = accept(conn, AUTO, p["id"])
            if done["replaced"]:
                checks.append(_check("pictures", True, f"{done['replaced']} bookings that only a picture showed were not in this statement and are gone"))
        except (errors.Invalid, errors.Conflict) as e:
            ok = False
            checks.append(_check("accept", False, str(e)))
    with tx(conn):
        conn.execute("UPDATE proposal SET checks = ? WHERE id = ?", (json.dumps(checks), p["id"]))
    if ok and _again:
        again = True
        while again:
            waiting = [r[0] for r in conn.execute(
                "SELECT d.id FROM document d JOIN proposal p ON p.document_id = d.id WHERE p.state = 'open' "
                "AND d.state = 'proposed' AND d.kind = 'statement' AND p.checks IS NOT NULL ORDER BY d.id")]
            again = any([auto_accept(conn, w, False) for w in waiting])
    return ok


def retry_waiting(conn: sqlite3.Connection) -> None:
    """Every open proposal checked again: after a person accepted the statement one was missing, and
    once at start, when a release changed what a check asks."""
    for (w,) in conn.execute("SELECT d.id FROM document d JOIN proposal p ON p.document_id = d.id "
                             "WHERE p.state = 'open' AND d.state = 'proposed' ORDER BY d.id").fetchall():
        auto_accept(conn, w, False)


def accept_batch(conn: sqlite3.Connection, sub: str, batch: int) -> dict:
    """Every open proposal of one upload batch, as proposed (docs/architecture.md, "Reading and acceptance"). One that
    cannot be accepted as it stands (a statement with no account) is left open and named."""
    pids = [r[0] for r in conn.execute(
        "SELECT p.id FROM proposal p JOIN document d ON d.id = p.document_id "
        "WHERE d.batch = ? AND p.state = 'open' AND d.state IN ('proposed', 'failed') ORDER BY d.id", (batch,))]
    if not pids and not conn.execute("SELECT 1 FROM document WHERE batch = ?", (batch,)).fetchone():
        raise errors.NotFound()
    out = {"accepted": [], "left": [], "stored": 0, "already": 0}
    for pid in pids:
        try:
            r = accept(conn, sub, pid)
        except (errors.Invalid, errors.Conflict) as e:
            out["left"].append({"proposal": pid, "reason": str(e)})
            continue
        out["accepted"].append(r["document"])
        out["stored"] += r["stored"]
        out["already"] += r["already"]
    return out


def discard(conn: sqlite3.Connection, sub: str, pid: int) -> None:
    p = conn.execute("SELECT * FROM proposal WHERE id = ?", (pid,)).fetchone()
    if not p:
        raise errors.NotFound()
    if p["state"] != "open":
        raise errors.Conflict(f"this proposal is already {p['state']}")
    now = int(time.time())
    with tx(conn):
        conn.execute("UPDATE proposal SET state = 'discarded', decided_by = ?, decided_at = ? WHERE id = ?",
                     (sub, now, pid))
        conn.execute("UPDATE document SET state = 'discarded', updated_at = ? WHERE id = ?", (now, p["document_id"]))


# --- reading the record -------------------------------------------------------------------------

def txn_label(r) -> str:
    return f"{day(r['booking_date'])} {r['counterparty'] or r['purpose'][:40]} {money(r['amount_cents'], r['currency'])}".strip()


def txn_json(conn, r) -> dict:
    tags = [t[0] for t in conn.execute("SELECT t.slug FROM item_tag i JOIN tag t ON t.id = i.tag_id "
                                        "WHERE i.item_kind = 'txn' AND i.item_id = ?", (r["id"],))]
    docs = [d[0] for d in conn.execute("SELECT document_id FROM txn_source WHERE txn_id = ?1 "
                                       "UNION SELECT id FROM document WHERE txn_id = ?1", (r["id"],))]
    return {"id": r["id"], "uri": uri("txn", r["id"]), "account": r["account_id"],
            "booking_date": r["booking_date"], "value_date": r["value_date"], "amount": r["amount_cents"],
            "currency": r["currency"], "counterparty": r["counterparty"], "purpose": r["purpose"],
            "reference": r["reference"], "category": r["category"], "status": r["status"],
            "tags": tags, "documents": docs, "accepted_by": r["accepted_by"]}


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def transactions(conn: sqlite3.Connection, q: str = "", account: int | None = None,
                 since: str | None = None, until: str | None = None, limit: int = 200,
                 least: int | None = None, most: int | None = None, accounts: list[int] | None = None,
                 way: str | None = None, group: str | None = None) -> list[dict]:
    """Bookings, newest first. Every word of `q` is found in one of the texts, in any order;
    `least` and `most` bound the amount in cents whichever way the money went. `accounts`, `way`
    (in or out) and `group` (a budget group) are what a Trends bar stands for: with one of them only
    booked money counts, as on the chart."""
    sql, args = "SELECT * FROM txn t WHERE 1", []
    if accounts is not None or way or group:
        sql += " AND status = 'booked'"
    if accounts is not None:
        sql += f" AND account_id IN ({','.join('?' * len(accounts)) or 'NULL'})"
        args += list(accounts)
    if way or group:
        sql += budget.COUNTED
    if way:
        sql += " AND amount_cents < 0" if way == "out" else " AND amount_cents >= 0"
    if group:
        # as series.group: a category without a group the plugin knows, or no category, is "other"
        named_ = [g for g, _ in plugin(conn).GROUPS if g != "other"]
        inner = "SELECT slug FROM category WHERE grp = ?" if group != "other" else \
            f"SELECT slug FROM category WHERE grp IN ({','.join('?' * len(named_))})"
        sql += (f" AND category IN ({inner})" if group != "other"
                else f" AND (category IS NULL OR category NOT IN ({inner}))")
        args += [group] if group != "other" else named_
    for word in q.split():
        sql += (" AND (counterparty LIKE ? ESCAPE '\\' OR purpose LIKE ? ESCAPE '\\' "
                "OR reference LIKE ? ESCAPE '\\' OR category LIKE ? ESCAPE '\\')")
        args += [_like(word)] * 4
    if least is not None:
        sql += " AND ABS(amount_cents) >= ?"
        args.append(least)
    if most is not None:
        sql += " AND ABS(amount_cents) <= ?"
        args.append(most)
    if account is not None:
        sql += " AND account_id = ?"
        args.append(account)
    if since:
        sql += " AND booking_date >= ?"
        args.append(since)
    if until:
        sql += " AND booking_date <= ?"
        args.append(until)
    sql += " ORDER BY booking_date DESC, id DESC LIMIT ?"
    args.append(max(1, min(limit, 1000)))
    return [txn_json(conn, r) for r in conn.execute(sql, args)]


def accounts_list(conn: sqlite3.Connection) -> list[dict]:
    short = short_names(accounts(conn))
    return [dict(r) | {"balance_seen": r["total"], "short": short[r["id"]]} for r in conn.execute(
        "SELECT a.*, COALESCE(SUM(t.amount_cents), 0) AS total, COUNT(t.id) AS n FROM fin_account a "
        "LEFT JOIN txn t ON t.account_id = a.id GROUP BY a.id ORDER BY a.name")]


# --- what an account is for ------------------------------------------------------------------------

ROLES = ("spending", "credit", "investment")
# Words in an account's name that make it a savings account whatever its bookings say.
SAVINGS = re.compile(r"extra|tagesgeld|festgeld|spar|savings|depot|invest", re.I)


def guess_role(a: dict) -> str:
    """What an account is for, from its kind, its name and its bookings, while nobody has said
    (`fin_account.role` null). A loan is credit, a depot an investment. A bank account is for
    spending when it pays out at least twice a month on average over the months it has bookings:
    a household's current account does, a savings account takes in more than it pays out, and an
    account that does neither is still read as spending, the safe side for Trends to show."""
    if a["kind"] in ("loan", "mortgage"):
        return "credit"
    if a["kind"] == "depot" or SAVINGS.search(a["name"] or ""):
        return "investment"
    if a["kind"] != "bank" or not a["n"]:
        return "spending"
    months = len(range_months(a["first"][:7], a["last"][:7]))
    if a["n_out"] >= 2 * months:
        return "spending"
    return "investment" if a["n_in"] > a["n_out"] else "spending"


def range_months(lo: str, hi: str) -> list[str]:
    y, m = int(lo[:4]), int(lo[5:7])
    out = []
    while f"{y:04d}-{m:02d}" <= hi:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def accounts(conn: sqlite3.Connection) -> list[dict]:
    """Every account with its bookings counted, its documents counted and its role: the one set, or
    the guess (`guessed` true)."""
    out = []
    for r in conn.execute(
            "SELECT a.*, COUNT(t.id) AS n, COALESCE(SUM(t.amount_cents > 0), 0) AS n_in, "
            "COALESCE(SUM(t.amount_cents < 0), 0) AS n_out, MIN(t.booking_date) AS first, MAX(t.booking_date) AS last, "
            "(SELECT COUNT(*) FROM document d WHERE d.account_id = a.id) AS docs, "
            "(SELECT COUNT(*) FROM trade x WHERE x.account_id = a.id) AS n_trades "
            "FROM fin_account a LEFT JOIN txn t ON t.account_id = a.id AND t.status = 'booked' "
            "GROUP BY a.id ORDER BY a.id"):
        a = dict(r)
        a["guessed"] = a["role"] is None
        a["role"] = a["role"] or guess_role(a)
        out.append(a)
    return out


def set_role(conn: sqlite3.Connection, aid: int, role: str) -> None:
    if role not in ROLES:
        raise errors.Invalid(f"role must be one of {', '.join(ROLES)}")
    with tx(conn):
        if not conn.execute("UPDATE fin_account SET role = ? WHERE id = ?", (role, aid)).rowcount:
            raise errors.NotFound()


SHORT_MAX = 24   # a chip's width


def set_short(conn: sqlite3.Connection, aid: int, name: str) -> None:
    """The account's short name, for everyone. Empty, or the name the rule gives, returns to the rule.
    Refused when another account is called that: a chip and a legend could not tell the two apart."""
    name = " ".join("".join(c if c.isprintable() else " " for c in name).split())
    if len(name) > SHORT_MAX:
        raise errors.Invalid(f"a short name has at most {SHORT_MAX} characters")
    with tx(conn):
        accts = accounts(conn)
        if aid not in {a["id"] for a in accts}:
            raise errors.NotFound()
        if name == ruled_names(accts)[aid]:
            name = ""
        if name and name.casefold() in {n.casefold() for i, n in short_names(accts).items() if i != aid}:
            raise errors.Invalid(f"another account is called {name}")
        conn.execute("UPDATE fin_account SET short_name = ? WHERE id = ?", (name or None, aid))


def set_closed(conn: sqlite3.Connection, aid: int, day: str) -> None:
    """The day the account was closed (YYYY-MM-DD), or empty: it is open. No statement is expected after it."""
    if day:
        try:
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or dt.date.fromisoformat(day) > budget.today():
                raise ValueError
        except ValueError:
            raise errors.Invalid("the closing date is a day up to today, as YYYY-MM-DD") from None
    with tx(conn):
        last = conn.execute("SELECT MAX(booking_date) FROM txn WHERE account_id = ? AND status = 'booked'", (aid,)).fetchone()[0]
        if day and last and day < last:
            raise errors.Invalid(f"the account has a booking on {last}, after that day")
        if not conn.execute("UPDATE fin_account SET closed_on = ? WHERE id = ?", (day or None, aid)).rowcount:
            raise errors.NotFound()


def remove_account(conn: sqlite3.Connection, aid: int) -> None:
    """An account that holds nothing: a misread made it, and nothing points at it."""
    with tx(conn):
        if any(conn.execute(f"SELECT 1 FROM {t} WHERE account_id = ?", (aid,)).fetchone()
               for t in ("txn", "document", "trade", "position", "award")):
            raise errors.Invalid("the account holds bookings or documents")
        conn.execute("DELETE FROM recurring WHERE account_id = ?", (aid,))   # derived from bookings it has none of
        if not conn.execute("DELETE FROM fin_account WHERE id = ?", (aid,)).rowcount:
            raise errors.NotFound()


def shown_accounts(conn: sqlite3.Connection, sub: str, accts: list[dict] | None = None) -> set[int]:
    """The accounts Trends draws for a person: the spending ones, then each one they switched."""
    accts = accts if accts is not None else accounts(conn)
    chosen = dict(conn.execute("SELECT account_id, shown FROM account_view WHERE sub = ?", (sub,)).fetchall())
    return {a["id"] for a in accts if chosen.get(a["id"], a["role"] == "spending")}


LEGAL = re.compile(r"\b(AG|eG|GmbH|SE|KGaA|plc|N\.?V\.?|S\.?A\.?)\b\.?|\bPrivat-.*$", re.I)


PLAN = re.compile(r"^[A-ZÄÖÜ]{3,}\b")
TITLE = re.compile(r"^(?:(?:Herrn?|Frau|Dr\.|Prof\.|Mr|Mrs|Ms)\s+)+", re.I)


def own_number(a: dict) -> str:
    """The number printed for an account that has no IBAN: a depot's, or the last digits of a card's."""
    if a.get("kind") == "card":
        return next(iter(re.findall(r"\d{4,}$", (a.get("name") or "").strip())), "")
    return (depot_number(a.get("name")) if a.get("kind") == "depot" else "") or ""


def plan_name(a: dict) -> str:
    """What tells an account without a number from its twin: the plan's abbreviation, when its name starts
    with one ("BSAV - Beitragsorientierte ..." is BSAV), and the holder's first name."""
    plan = PLAN.match(a.get("name") or "")
    who = (a.get("holder") or "").strip()
    who = TITLE.sub("", who.split(",", 1)[1].strip() if "," in who else who)
    return " ".join(x for x in (plan and plan[0], next(iter(who.split()), "")) if x)


def account_label(a: dict) -> str:
    """<bank> <account number>: the bank without its legal form, and the account number a German IBAN
    carries (its last ten digits without leading zeros), or the IBAN's tail elsewhere, or a depot's or
    card's number. Without a number, the bank with the plan and the holder's first name; without a bank,
    the account's own name."""
    bank = " ".join(LEGAL.sub("", a.get("institution") or "").split()[:2])
    iban = (a.get("iban") or "").replace(" ", "")
    number = (iban[12:].lstrip("0") if iban[:2] == "DE" and len(iban) == 22 else iban[-8:]) if iban else own_number(a)
    return " ".join(x for x in (bank, number or (bank and plan_name(a))) if x) or a.get("name") or ""


def account_labels(conn: sqlite3.Connection) -> dict[int, str]:
    return {row["id"]: account_label(dict(row)) for row in conn.execute("SELECT * FROM fin_account")}


def account_short(a: dict) -> str:
    """A chip's name, by one rule (docs/user.md, "How accounts are named"): the bank in one word (VR-Bank
    Nord is VR, Musterbank is Muster, Deutsche Bank is DE) and the last four digits of the IBAN, or of a
    depot's or card's number. Without a number, the plan's abbreviation, or else the bank, and the holder's
    first name. An account of neither has its own name."""
    word = next(iter((a.get("institution") or "").split()), "")
    bank = re.sub(r"(?<=\w{5})bank$", "", word.split("-")[0] if len(word.split("-")[0]) > 1 else word)
    bank = "DE" if bank.lower() == "deutsche" else bank
    tail = (a.get("iban") or own_number(a)).replace(" ", "")[-4:]
    if bank and not tail:
        plan = plan_name(a)
        return (plan if PLAN.match(a.get("name") or "") else f"{bank} {plan}").strip()
    return " ".join(x for x in (bank, tail) if x) or a.get("name") or ""


def short_names(accts: list[dict]) -> dict[int, str]:
    """{account id: its short name}: the one a person set (`set_short`), else the rule's. Give it every
    account, not the shown ones: a twin left out would change the other's name."""
    return {**ruled_names(accts), **{a["id"]: a["short_name"] for a in accts if a.get("short_name")}}


def ruled_names(accts: list[dict]) -> dict[int, str]:
    """{account id: account_short}. Two accounts of one bank can end in the same four digits (a loan in
    two parts): those also show the first digit of the account number they differ in, "VR 5…0123"."""
    out = {a["id"]: account_short(a) for a in accts}
    for name in {n for n in out.values() if list(out.values()).count(n) > 1}:
        twins = {a["id"]: (a.get("iban") or "").replace(" ", "") for a in accts if out[a["id"]] == name}
        at = next((i for i, c in enumerate(zip(*twins.values())) if i > 3 and len(set(c)) == len(twins)), None)
        for aid, iban in twins.items():
            if at is not None:
                out[aid] = f"{name[:-4]}{iban[at]}…{name[-4:]}"
    return out


def completeness(conn: sqlite3.Connection, accts: list[dict], today: dt.date) -> list[dict]:
    """Per account with bookings or statements, every month from its first to this one: "ok" when its
    accepted statements cover each day of the month (up to today), "gap" when a day is uncovered.
    A permitted gap counts as covered (`series.covered`). A closed account is counted up to the day
    it was closed, and its years end there."""
    from .series import _gaps, counted_to, covered, months
    out, short = [], short_names(accts)
    for a in accts:
        if not a["n"] and not a["docs"]:
            continue
        have = covered(conn, a["id"])
        first = min([f for f, _ in have] + [a["first"] or today.isoformat()])
        upto = min(today, dt.date.fromisoformat(counted_to(a["closed_on"], a["last"]) or today.isoformat()))
        state = {}
        for ym in months(first[:7], f"{upto:%Y-%m}"):
            end = min(budget.add_months(dt.date.fromisoformat(ym + "-01"), 1) - dt.timedelta(days=1), upto)
            state[ym] = "gap" if _gaps(have, ym + "-01", end.isoformat()) else "ok"
        out.append({"id": a["id"], "short": short[a["id"]], "label": account_label(a), "role": a["role"], "months": state,
                    "closed_on": a["closed_on"], "years": list(range(int(first[:4]), max(upto.year, int(first[:4])) + 1))})
    return out


def months_missing(rows: list[dict]) -> int:
    return sum(v == "gap" for r in rows for v in r["months"].values())


def toggle_account(conn: sqlite3.Connection, sub: str, aid: int) -> None:
    show_account(conn, sub, aid, aid not in shown_accounts(conn, sub))


def invest_accounts(conn: sqlite3.Connection, sub: str, accts: list[dict]) -> set[int]:
    """The accounts the Investments page counts for a person: every one it has a chip for, less those left out."""
    off = {r[0] for r in conn.execute("SELECT account_id FROM invest_hidden WHERE sub = ?", (sub,))}
    return {a["id"] for a in accts if is_investment(a) and a["id"] not in off}


def first_year(conn: sqlite3.Connection, today: dt.date) -> int:
    """The year of the oldest booking or trade: where the time range picker's years start."""
    got = conn.execute("SELECT MIN(d) FROM (SELECT MIN(booking_date) AS d FROM txn UNION ALL SELECT MIN(on_date) FROM trade)").fetchone()[0]
    return min(int(got[:4]), today.year) if got else today.year


def is_investment(a: dict) -> bool:
    return a["role"] == "investment" and bool(a["n"] or a["n_trades"])


def toggle_invest(conn: sqlite3.Connection, sub: str, aid: int) -> None:
    with tx(conn):
        if conn.execute("DELETE FROM invest_hidden WHERE sub = ? AND account_id = ?", (sub, aid)).rowcount:
            return
        if not conn.execute("SELECT 1 FROM fin_account WHERE id = ?", (aid,)).fetchone():
            raise errors.NotFound()
        conn.execute("INSERT INTO invest_hidden (sub, account_id) VALUES (?, ?)", (sub, aid))


def show_invest(conn: sqlite3.Connection, sub: str, aid: int, shown) -> None:
    """Investments counts the account for this person or leaves it out: the state itself, so asking twice
    changes nothing."""
    if not isinstance(shown, bool):
        raise errors.Invalid("shown is true or false")
    if not any(a["id"] == aid and is_investment(a) for a in accounts(conn)):
        raise errors.NotFound()
    if (aid in {r[0] for r in conn.execute("SELECT account_id FROM invest_hidden WHERE sub = ?", (sub,))}) == shown:
        toggle_invest(conn, sub, aid)


def invest_chips(conn: sqlite3.Connection, sub: str) -> list[dict]:
    """The accounts Investments has a chip for, as `trends_accounts` answers them."""
    accts = accounts(conn)
    shown, short = invest_accounts(conn, sub, accts), short_names(accts)
    return [{"id": a["id"], "short": short[a["id"]], "name": account_label(a), "kind": a["kind"], "currency": a["currency"],
             "shown": a["id"] in shown} for a in accts if is_investment(a)]


def show_account(conn: sqlite3.Connection, sub: str, aid: int, shown) -> None:
    """Trends shows the account to this person or leaves it out: the state itself, so asking twice
    changes nothing."""
    if not isinstance(shown, bool):
        raise errors.Invalid("shown is true or false")
    with tx(conn):
        if not conn.execute("SELECT 1 FROM fin_account WHERE id = ?", (aid,)).fetchone():
            raise errors.NotFound()
        conn.execute("INSERT INTO account_view (sub, account_id, shown) VALUES (?, ?, ?) ON CONFLICT (sub, account_id) "
                     "DO UPDATE SET shown = excluded.shown", (sub, aid, int(shown)))


def trends_accounts(conn: sqlite3.Connection, sub: str) -> list[dict]:
    """Every account for Trends' chips. The web draws a chip for those with bookings only."""
    accts = accounts(conn)
    shown, short = shown_accounts(conn, sub, accts), short_names(accts)
    return [{"id": a["id"], "short": short[a["id"]], "name": account_label(a), "role": a["role"], "currency": a["currency"],
             "bookings": a["n"] > 0, "shown": a["id"] in shown} for a in accts]


def search(conn: sqlite3.Connection, q: str, limit: int) -> list[dict]:
    """spec.md §11 `search`: matches only, never a guess. Documents by name and sender, then
    transactions by counterparty, purpose and reference."""
    like, rows = _like(q), []
    for r in conn.execute("SELECT * FROM document WHERE filename LIKE ? ESCAPE '\\' OR counterparty LIKE ? "
                          "ESCAPE '\\' ORDER BY id DESC LIMIT ?", (like, like, limit)):
        rows.append({"from": {"app": mount.NAME, "uri": uri("document", r["id"]), "label": doc_label(r)}})
    for r in conn.execute("SELECT * FROM txn WHERE counterparty LIKE ? ESCAPE '\\' OR purpose LIKE ? ESCAPE '\\' "
                          "OR reference LIKE ? ESCAPE '\\' ORDER BY booking_date DESC LIMIT ?",
                          (like, like, like, limit)):
        rows.append({"from": {"app": mount.NAME, "uri": uri("txn", r["id"]), "label": txn_label(r)},
                     "snippet": r["purpose"][:120]})
    return rows[:limit]


def resolve(conn: sqlite3.Connection, value: str) -> dict:
    kind, id_ = parse_uri(value)
    if kind == "month":   # the Month page; a month with no booking is still a month
        return {"uri": value, "label": id_, "url": f"?m={id_}", "kind": "month"}
    if kind == "document":
        r = document(conn, id_)
        return {"uri": value, "label": doc_label(r), "url": f"documents/{id_}", "kind": "document"}
    if kind == "watch":   # a note of the watch list (news.py), shown on the Month page
        r = conn.execute("SELECT headline FROM watch_note WHERE id = ?", (id_,)).fetchone()
        if not r:
            raise errors.NotFound()
        return {"uri": value, "label": r["headline"], "url": f"#watch-{id_}", "kind": "watch"}
    r = conn.execute("SELECT * FROM txn WHERE id = ?", (id_,)).fetchone()
    if not r:
        raise errors.NotFound()
    return {"uri": value, "label": txn_label(r), "url": f"transactions/{id_}", "kind": "txn"}


# --- counterparty rules -------------------------------------------------------------------------

def rule_json(r) -> dict:
    return {"id": r["id"], "key": r["key"], "category": r["category"], "source": r["source"],
            "hits": r["hits"], "active": bool(r["active"])}


def set_category(conn: sqlite3.Connection, sub: str, tid: int, slug) -> dict:
    """A correction made in passing (docs/architecture.md, "Reading and acceptance"): this row's category, and a
    rule so every later row of the same counterparty gets it. Rows already stored stay as they
    are: the person edits the plan, not the transactions."""
    if not isinstance(slug, str) or not conn.execute("SELECT 1 FROM category WHERE slug = ?", (slug,)).fetchone():
        raise errors.Invalid("category is the slug of a known category", key="err.category")
    r = conn.execute("SELECT * FROM txn WHERE id = ?", (tid,)).fetchone()
    if not r:
        raise errors.NotFound()
    key, now, rule = proposal.counterparty_key(r["counterparty"]), int(time.time()), None
    with tx(conn):
        conn.execute("UPDATE txn SET category = ? WHERE id = ?", (slug, tid))
        if key:
            conn.execute("INSERT INTO rule (key, category, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET category = excluded.category, active = 1, "
                         "updated_at = excluded.updated_at", (key, slug, sub, now, now))
            rule = rule_json(conn.execute("SELECT * FROM rule WHERE key = ?", (key,)).fetchone())
    budget.recompute(conn)   # a recurring payment's group follows its category
    return {"transaction": txn_json(conn, conn.execute("SELECT * FROM txn WHERE id = ?", (tid,)).fetchone()),
            "rule": rule}


def rules(conn: sqlite3.Connection) -> list[dict]:
    return [rule_json(r) for r in conn.execute("SELECT * FROM rule ORDER BY key")]


def rule_active(conn: sqlite3.Connection, rid: int, active) -> dict:
    if not isinstance(active, bool):
        raise errors.Invalid("active is true or false")
    with tx(conn):
        cur = conn.execute("UPDATE rule SET active = ?, updated_at = ? WHERE id = ?", (int(active), int(time.time()), rid))
        if not cur.rowcount:
            raise errors.NotFound()
    return rule_json(conn.execute("SELECT * FROM rule WHERE id = ?", (rid,)).fetchone())


def rule_delete(conn: sqlite3.Connection, rid: int) -> None:
    with tx(conn):
        if not conn.execute("DELETE FROM rule WHERE id = ?", (rid,)).rowcount:
            raise errors.NotFound()


# --- the plan and the month ---------------------------------------------------------------------

recurring = budget.recompute   # detect again from the booked history; run after every accept


def plan(conn: sqlite3.Connection) -> list[dict]:
    return budget.plan(conn)


def plan_edit(conn: sqlite3.Connection, pid: int, body: dict) -> dict:
    """A person edits the plan: the amount (the sign stays the payment's own), the cadence, or
    whether it counts. Any edit makes the row theirs: recomputation keeps it."""
    r = conn.execute("SELECT * FROM recurring WHERE id = ?", (pid,)).fetchone()
    if not r:
        raise errors.NotFound()
    known = {"amount", "cadence", "active"}
    if not body or set(body) - known:
        raise errors.Invalid("expected amount, cadence and/or active")
    amount, cadence, active = r["amount_cents"], r["cadence"], r["active"]
    if "amount" in body:
        a = proposal._amount(body["amount"])
        if a is None or not proposal.cents(a):
            raise errors.Invalid("amount is a number other than zero", key="err.amount_nonzero")
        amount = abs(proposal.cents(a)) * r["sign"]
    if "cadence" in body:
        if body["cadence"] not in budget.STEP:
            raise errors.Invalid(f"cadence is one of {', '.join(budget.STEP)}")
        cadence = body["cadence"]
    if "active" in body:
        if not isinstance(body["active"], bool):
            raise errors.Invalid("active is true or false")
        active = int(body["active"])
    nxt = budget.next_after(dt.date.fromisoformat(r["last_on"]), cadence).isoformat()
    with tx(conn):
        conn.execute("UPDATE recurring SET amount_cents = ?, cadence = ?, active = ?, next_on = ?, ended_on = NULL, edited = 1 "
                     "WHERE id = ?", (amount, cadence, active, nxt, pid))
    return budget.plan_json(conn.execute("SELECT * FROM recurring WHERE id = ?", (pid,)).fetchone())


_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def month(conn: sqlite3.Connection, ym: str, today: dt.date | None = None) -> dict:
    """docs/architecture.md, "Reading and acceptance": the month's actual and planned money per group, where it
    ends, and what falls due in the next two weeks (recurring payments and reminders)."""
    if not _MONTH.match(ym or "") or ym < "0001-01":
        raise errors.Invalid("the month is YYYY-MM")
    today = today or budget.today()
    out = budget.month(conn, ym, settings.value(settings.JURISDICTION), today)
    soon = (today + dt.timedelta(days=budget.DUE_DAYS)).isoformat()
    due = budget.due(conn, today)
    due += [{"kind": "reminder", "id": r["id"], "on": r["on_date"], "text": r["text"], "amount": None, "group": None}
            for r in reminders(conn, today, open_only=True) if r["on_date"] <= soon]
    out["due"] = sorted(due, key=lambda x: x["on"])
    return out


SPAN_MAX = 360   # months one range may cover


def span_check(lo: str, hi: str) -> None:
    if not (_MONTH.match(lo or "") and _MONTH.match(hi or "")) or lo < "0001-01" or lo > hi:
        raise errors.Invalid("the range is YYYY-MM to a later YYYY-MM")
    if (int(hi[:4]) - int(lo[:4])) * 12 + int(hi[5:7]) - int(lo[5:7]) >= SPAN_MAX:
        raise errors.Invalid(f"a range is at most {SPAN_MAX} months")


def span(conn: sqlite3.Connection, lo: str, hi: str, today: dt.date | None = None) -> dict:
    """The time range picker's months `lo`..`hi` (YYYY-MM) as one: `month` added up, and what falls due
    in the next two weeks when the range holds today."""
    span_check(lo, hi)
    if lo == hi:
        return {**month(conn, lo, today), "from": lo, "to": hi}
    today = today or budget.today()
    out = budget.span(conn, lo, hi, settings.value(settings.JURISDICTION), today)
    out["due"] = month(conn, f"{today:%Y-%m}", today)["due"] if lo <= f"{today:%Y-%m}" <= hi else []
    return out


# --- what waits for the person ------------------------------------------------------------------

def reminders(conn: sqlite3.Connection, today: dt.date | None = None, open_only: bool = True) -> list[dict]:
    today = today or dt.date.today()
    horizon = (today + dt.timedelta(days=settings.value(settings.REMIND_DAYS))).isoformat()
    sql = "SELECT * FROM reminder"
    args: list = []
    if open_only:
        sql += " WHERE done_at IS NULL AND on_date <= ?"
        args.append(horizon)
    return [dict(r) for r in conn.execute(sql + " ORDER BY on_date", args)]


def reminder_done(conn: sqlite3.Connection, sub: str, rid: int) -> None:
    with tx(conn):
        cur = conn.execute("UPDATE reminder SET done_by = ?, done_at = ? WHERE id = ? AND done_at IS NULL",
                           (sub, int(time.time()), rid))
        if not cur.rowcount and not conn.execute("SELECT 1 FROM reminder WHERE id = ?", (rid,)).fetchone():
            raise errors.NotFound()


def attention_url(conn: sqlite3.Connection, item: str) -> str | None:
    """The page an `attention` item is about, relative to the app's root; `/...` is a page of HMC's."""
    kind, _, rest = item.partition(":")
    if kind == "deviation":   # the group's payments of that month, in every account, as the plan counts them
        ym, _, grp = rest.partition(":")
        return "search?" + urlencode({"from": ym, "to": ym, "way": "out", "group": grp})
    if kind == "loan":
        return f"loans/{int(rest)}"
    if kind in ("position", "short"):
        return "portfolio#statements"
    if kind == "security":   # HMC draws the app's settings; this is their page for the menu node
        return f"/_hmc/registry/{mount.NAME}/menu/securities"
    table = "proposal" if kind == "proposal" else "reminder"
    row = conn.execute(f"SELECT document_id FROM {table} WHERE id = ?", (int(rest),)).fetchone()
    return f"documents/{row[0]}" if row and row[0] else None


def attention(conn: sqlite3.Connection, today: dt.date | None = None, t=None) -> list[dict]:
    """What is waiting for the person, with the words for it: `badge` is these ids. A proposal waiting
    to be accepted (a failed reading included: it waits to be filled by hand; a statement whose
    checks failed names the check), a reminder inside `remind_days` that nobody marked done, and a
    group that spends past its plan this month. A document still being read is not yet anyone's
    to act on."""
    today = today or budget.today()
    t = t or i18n.translator("en")   # the page asks in the reader's language, the API and the badge without
    out = []
    for r in conn.execute("SELECT p.id, p.checks, d.* FROM proposal p JOIN document d ON d.id = p.document_id "
                          "WHERE p.state = 'open' AND d.state IN ('proposed', 'failed') ORDER BY p.id"):
        failed = [c for c in json.loads(r["checks"] or "[]") if not c["ok"]]
        # the check's detail is stored English text (the checks are kept as they were run); its name is not
        text = (t("attn.check_" + ("statement" if r["kind"] == "statement" else "document"),
                  name=named(t, "checkw", failed[0]["name"], failed[0]["name"]), detail=failed[0]["detail"]) if failed
                else t("attn.waits", label=doc_label(r, t)))
        out.append({"id": f"proposal:{r['id']}", "text": text})
    out += [{"id": f"reminder:{r['id']}", "text": r["text"]} for r in reminders(conn, today)]
    ym = f"{today:%Y-%m}"
    m = budget.month(conn, ym, settings.value(settings.JURISDICTION), today)
    out += loans.attention(conn, today, t)
    out += portfolio.attention(conn, today, t)
    out += [{"id": f"deviation:{ym}:{d['group']}",
             "text": t("attn.deviation", name=named(t, "group", d["group"], d["name"]), actual=money(d["actual"]),
                       planned=money(d["planned"]))} for d in m["deviations"]]
    return out[:5000]


def badge(conn: sqlite3.Connection, today: dt.date | None = None) -> list[str]:
    """spec.md §11 `badge`: the ids of `attention`."""
    return [i["id"] for i in attention(conn, today)]


def work(conn: sqlite3.Connection, t=None) -> list[dict]:
    """hmkit's work strip: the reading in progress as one bar. The batch runs from the oldest document
    still waiting or being read, so documents read before it stay out of the count; two reads, no lock.
    Empty when nothing waits, which hides the bar."""
    t = t or i18n.translator("en")
    m = conn.execute("SELECT MIN(id) FROM document WHERE state IN ('waiting', 'reading')").fetchone()[0]
    if m is None:
        return []
    total, left = conn.execute("SELECT COUNT(*), COALESCE(SUM(state IN ('waiting', 'reading')), 0) "
                               "FROM document WHERE id >= ?", (m,)).fetchone()
    held = not conn.execute("SELECT 1 FROM document WHERE state = 'reading' OR (state = 'waiting' AND NOT by_agent AND ?) "
                            "LIMIT 1", (settings.value(settings.READ_BY) != "agent",)).fetchone()
    return [{"label": t("work.agent" if held else "work.reading"), "done": total - left, "total": total, "href": "/_hmc/routing/activity"}]


def events(conn: sqlite3.Connection, after: str | None, limit: int) -> dict:
    """spec.md §11 `events`. The cursor is the last id; every event is kept (a household's
    uploads are few), so no cursor is ever too old."""
    if after is None or after == "":
        start = 0
    elif after.isdigit():
        start = int(after)
        top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        if start > top:
            raise errors.Invalid("a cursor this app never issued")
    else:
        raise errors.Invalid("a cursor this app never issued")
    rows = conn.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?",
                        (start, max(1, min(limit, 1000)))).fetchall()
    return {"events": [{"id": str(r["id"]), "at": r["at"], "type": r["type"], "sha256": r["sha256"],
                        "from": {"app": mount.NAME, "uri": r["uri"], "label": r["label"]},
                        "person": r["person"], "via": r["via"]} for r in rows],
            "cursor": str(rows[-1]["id"] if rows else start)}
