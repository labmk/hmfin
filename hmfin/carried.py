"""The carried copy (contract spec.md §16, 2.25): a phone keeps the household's months, bookings,
documents and watch notes and works without a connection (docs/architecture.md, "The carried copy").

**One revision log** (`sync_log`), a row per item, `<kind>/<id>`; the uri is drawn when it is
answered, because the app's name is the install's. Everyone enabled for hmfin sees the one record, so
every row is everyone's and `scope` never changes.

- **Bookings, documents, watch notes**: triggers (`TRIGGERS`) on the columns their items read
  (views.py), each only when a value really changed. A category's name or group and an account's label
  are part of the items that name them, so a change there moves those too. The worker, HMC's routing
  and the web move the log without remembering to.
- **Months** are sums over bookings, balances, depots and loans, so no trigger can tell which one moved.
  A walk's first page compares each with the hash its row holds (`months`). They are computed again
  only when a table they read was written (`MONTH_READS`, counted in `month_moves`) or the day changed.
- **A restore** puts the files back with the app stopped, so nothing here is told of it. Two facts
  stand in: a cursor this database never handed out (`sync_cursor`) is 410, and every start moves the
  counter to the clock (`install`), so a revision number is never used again for something else.
- **Resources**: a document's original, never optional (§16).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
import time
from pathlib import Path

from fastapi.responses import JSONResponse

from . import budget, errors, store, views
from .db import tx

KINDS = ["month", "txn", "document", "watch"]
SYNC_MAX = 500


def declaration() -> dict:
    """hm-app.json `sync`."""
    return {"url": "api/hm/sync", "kinds": KINDS, "stage": "api/hm/stage"}


# --- the triggers ---------------------------------------------------------------------------------

COLUMNS = {
    "txn": ("account_id", "booking_date", "amount_cents", "currency", "counterparty", "purpose", "reference",
            "category", "status"),
    "document": ("sha256", "filename", "mime", "size", "kind", "state", "error", "added_at", "period_from",
                 "period_to", "doc_date", "amount_cents", "currency", "counterparty", "category", "due_on",
                 "account_id"),
    "watch_note": ("topic", "kind", "headline", "summary", "language", "machine_written", "published", "sources"),
}
KIND = {"txn": "txn", "document": "document", "watch_note": "watch"}

# The tables views.months reads; a test holds this list against what SQLite says it reads.
MONTH_READS = ("txn", "category", "recurring", "fin_account", "document", "loan", "loan_extra", "security", "trade",
               "position", "price")


def _bump(kind: str, rows: str, deleted: int = 0) -> str:
    """The next revision for the items `rows` selects (an `id` column). Delete and insert, never INSERT
    OR REPLACE: inside a trigger the conflict clause of the statement that fired it wins."""
    return (f"DELETE FROM sync_log WHERE uri IN (SELECT '{kind}/' || id FROM ({rows})); "
            f"INSERT INTO sync_log (uri, deleted, at) SELECT '{kind}/' || id, {deleted}, "
            f"CAST(strftime('%s', 'now') AS INTEGER) FROM ({rows}) ORDER BY id;")


def _changed(cols: tuple) -> str:
    return " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in cols)


def _month_triggers(conn: sqlite3.Connection) -> dict[str, str]:
    out, count = {}, "BEGIN UPDATE month_moves SET n = n + 1; END"
    for table in MONTH_READS:
        # A document counts by what its item shows: reading one writes its progress many times.
        cols = COLUMNS["document"] if table == "document" else tuple(
            r["name"] for r in conn.execute(f"PRAGMA table_info({table})"))
        out[f"month_{table}_ai"] = f"AFTER INSERT ON {table} {count}"
        out[f"month_{table}_au"] = f"AFTER UPDATE ON {table} WHEN {_changed(cols)} {count}"
        out[f"month_{table}_ad"] = f"AFTER DELETE ON {table} {count}"
    return out


def _triggers() -> dict[str, str]:
    out = {}
    for table, cols in COLUMNS.items():
        kind = KIND[table]
        out[f"sync_{table}_ai"] = f"AFTER INSERT ON {table} BEGIN {_bump(kind, 'SELECT NEW.id AS id')} END"
        out[f"sync_{table}_au"] = (f"AFTER UPDATE OF {', '.join(cols)} ON {table} WHEN {_changed(cols)} "
                                   f"BEGIN {_bump(kind, 'SELECT NEW.id AS id')} END")
        out[f"sync_{table}_ad"] = f"AFTER DELETE ON {table} BEGIN {_bump(kind, 'SELECT OLD.id AS id', 1)} END"
    named = "".join(_bump(k, f"SELECT id FROM {k} WHERE category = NEW.slug") for k in ("txn", "document"))
    held = "".join(_bump(k, f"SELECT id FROM {k} WHERE account_id = NEW.id") for k in ("txn", "document"))
    out["sync_category_ai"] = f"AFTER INSERT ON category BEGIN {named} END"
    out["sync_category_au"] = (f"AFTER UPDATE OF name, grp ON category WHEN {_changed(('name', 'grp'))} "
                               f"BEGIN {named} END")
    label = ("name", "institution", "iban", "holder", "kind")   # what store.account_label reads
    out["sync_account_au"] = f"AFTER UPDATE OF {', '.join(label)} ON fin_account WHEN {_changed(label)} BEGIN {held} END"
    return out


TRIGGERS = _triggers()


def install(conn: sqlite3.Connection) -> int:
    """(Re)create the triggers, then give every item made before them its first row. At every start
    (main.create_app), outside db.MIGRATIONS, which splits a script on its semicolons. Answers the rows added."""
    added = 0
    with tx(conn):
        # Milliseconds: the counter falls behind the clock again long before the next start.
        now = int(time.time() * 1000)
        if not conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'sync_log'", (now,)).rowcount:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('sync_log', ?)", (now,))
        for name, body in (TRIGGERS | _month_triggers(conn)).items():
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
            conn.execute(f"CREATE TRIGGER {name} {body}")
        for table, kind in KIND.items():
            added += conn.execute(
                f"INSERT INTO sync_log (uri, deleted, at) SELECT '{kind}/' || id, 0, ? FROM {table} WHERE NOT EXISTS "
                f"(SELECT 1 FROM sync_log WHERE uri = '{kind}/' || {table}.id) ORDER BY id", (int(time.time()),)).rowcount
    return added


def touch(conn: sqlite3.Connection, kind: str) -> None:
    """Move every item of `kind`: another jurisdiction regroups the bookings with no row changing."""
    with tx(conn):
        for stmt in _bump(kind, f"SELECT id FROM {kind}").split(";"):
            if stmt.strip():
                conn.execute(stmt)


# --- months ---------------------------------------------------------------------------------------

def months(conn: sqlite3.Connection, today: dt.date | None = None) -> None:
    """Bring the months in the log up to date: new and changed take a revision, one before the first
    booking left takes a tombstone."""
    now = {m["id"]: hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()
           for m in views.months(conn, today or budget.today())}
    held = {r["uri"].split("/", 1)[1]: r["hash"] for r in conn.execute(
        "SELECT uri, hash FROM sync_log WHERE uri LIKE 'month/%' AND deleted = 0")}
    moved = [(ym, h) for ym, h in sorted(now.items()) if held.get(ym) != h] + [(ym, None) for ym in held if ym not in now]
    if not moved:
        return
    with tx(conn):
        for ym, h in moved:
            conn.execute("DELETE FROM sync_log WHERE uri = ?", (f"month/{ym}",))
            conn.execute("INSERT INTO sync_log (uri, deleted, at, hash) VALUES (?, ?, ?, ?)",
                         (f"month/{ym}", int(h is None), int(time.time()), h))


# --- the walk -------------------------------------------------------------------------------------

def scope() -> str:
    return hashlib.sha256(b"household").hexdigest()[:32]


def _num(v: str | None, name: str) -> int | None:
    if v is None:
        return None
    if not (v.isascii() and v.isdigit() and len(v) < 19):
        raise ValueError(f"malformed {name}")
    return int(v)


def _cursor(v: str) -> tuple[int, int, int | None]:
    parts = v.split(".")
    if len(parts) != 3 or not parts[0] or not parts[1]:
        raise ValueError("malformed after")
    return _num(parts[0], "after"), _num(parts[1], "after"), _num(parts[2] or None, "after")


def walk(conn: sqlite3.Connection, data_dir: Path, since: str | None, after: str | None, limit: str) -> tuple[int, dict]:
    """(status, body) of `GET <sync>` (§16), on a connection of the caller's own. The cursor carries the
    walk's `as_of`, the last revision read and `since`. Tombstones are kept for good, so only a cursor
    from before a restore is 410."""
    try:
        n = _num(limit, "limit")
        if not 1 <= n <= SYNC_MAX:
            raise ValueError(f"limit: 1 to {SYNC_MAX}")
        as_of, last, since_n = _cursor(after) if after is not None else (None, 0, _num(since, "since"))
    except ValueError as e:
        return 400, {"error": str(e)}
    if after is None:
        months(conn)
        conn.execute("INSERT OR IGNORE INTO sync_cursor SELECT COALESCE(MAX(rev), 0) FROM sync_log")
    conn.execute("BEGIN")   # the log and the items it names are read from one moment
    try:
        if as_of is None:
            as_of = conn.execute("SELECT MAX(as_of) FROM sync_cursor").fetchone()[0]
        for c in (as_of, since_n):
            if c and not conn.execute("SELECT 1 FROM sync_cursor WHERE as_of = ?", (c,)).fetchone():
                return 410, {"error": "a cursor this log never handed out: walk a snapshot"}
        rows = conn.execute("SELECT * FROM sync_log WHERE rev <= ? AND rev > ?"
                            + (" AND deleted = 0" if since_n is None else "") + " ORDER BY rev LIMIT ?",
                            (as_of, max(last, since_n or 0), n + 1)).fetchall()
        more, rows = len(rows) > n, rows[:n]
        ids: dict[str, list[str]] = {}
        for r in rows:
            if not r["deleted"]:
                kind, id_ = r["uri"].split("/", 1)
                ids.setdefault(kind, []).append(id_)
        items = {f"{kind}/{i['id']}": i for kind, want in ids.items() for i in views.some(conn, data_dir, kind, want)}
        changes = []
        for r in rows:
            u = store.uri(*r["uri"].split("/", 1))
            if r["deleted"]:
                changes.append({"uri": u, "rev": r["rev"], "deleted": True})
            elif r["uri"] in items:
                item = items[r["uri"]]
                changes.append({"uri": u, "rev": r["rev"], "item": item, "resources": resources(conn, item)})
    finally:
        conn.execute("COMMIT")
    return 200, {"as_of": as_of, "scope": scope(), "changes": changes,
                 "next": f"{as_of}.{rows[-1]['rev']}.{'' if since_n is None else since_n}" if more else None}


def resources(conn: sqlite3.Connection, item: dict) -> list[dict]:
    """A document's original while its bytes are held (store.refuse deletes those of a file about no money)."""
    f = item.get("file")
    if not f:
        return []
    sha = conn.execute("SELECT sha256 FROM document WHERE id = ?", (int(item["id"]),)).fetchone()[0]
    return [{"path": f["path"], "sha256": sha, "bytes": f["bytes"], "mime": f["mime"], "optional": False}]


# --- the write headers ----------------------------------------------------------------------------

def rev(conn: sqlite3.Connection, kind: str, id_) -> int | None:
    r = conn.execute("SELECT rev FROM sync_log WHERE uri = ?", (f"{kind}/{id_}",)).fetchone()
    return r and r[0]


def etag(conn: sqlite3.Connection, kind: str, id_) -> dict:
    return {"ETag": f'"{rev(conn, kind, id_)}"'}


def guard(conn: sqlite3.Connection, data_dir: Path, header: str | None, kind: str, id_: str) -> JSONResponse | None:
    """`If-Match` of an edit or a delete (§16 Writes): None to go on, else the refusal, nothing written.
    An item that never was is errors.NotFound, with or without the header."""
    want = None
    if header is not None:
        v = header.strip()
        if not (len(v) > 2 and v[0] == v[-1] == '"' and v[1:-1].isascii() and v[1:-1].isdigit()):
            return JSONResponse({"error": 'If-Match: a quoted revision, "<rev>"'}, status_code=400)
        want = int(v[1:-1])
        gone = conn.execute("SELECT rev FROM sync_log WHERE uri = ? AND deleted = 1", (f"{kind}/{id_}",)).fetchone()
        if gone:
            stone = {"uri": store.uri(kind, id_), "rev": gone[0], "deleted": True}
            return JSONResponse({"error": "deleted since it was read", "tombstone": stone}, status_code=410)
    now = views.some(conn, data_dir, kind, [id_])
    if not now:
        raise errors.NotFound()
    at = rev(conn, kind, id_)
    if want is None or want == at:
        return None
    return JSONResponse({"error": "changed since it was read", "rev": at, "current": now[0]}, status_code=412,
                        headers={"ETag": f'"{at}"'})
