"""Staged files (contract spec.md §16 "Staged files"): a document added on a phone without a
connection reaches hmfin in two steps, each repeatable on its own.

The phone puts the bytes under a UUID it chose (`put`); then New document names that UUID (`take`, and
`attach` in the write that records the document). A repeat of the PUT with the same bytes is the same
stage, other bytes under that UUID are 409. A stage is the person's: (sub, id) is the key. The bytes
wait under `<data>/stages` until the document holds its own copy; the row stays with `attached`
naming it, so a phone asking after a lost reply learns where its file went. An unattached stage is
kept `DAYS` from its last PUT and swept before the next one.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import sqlite3
import time
from pathlib import Path

from . import errors
from .db import tx

DAYS = 7
UUID = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


def path_of(data_dir: Path, row) -> Path:
    """The person is hashed: a `sub` is HMC's word, never a folder name to trust."""
    return Path(data_dir) / "stages" / hashlib.sha256(row["sub"].encode()).hexdigest()[:24] / row["id"]


def _expires(row) -> int:
    return row["put_at"] + DAYS * 86400


def _expired(row) -> bool:
    return row["attached"] is None and _expires(row) <= time.time()


def view(row) -> dict:
    return {"id": row["id"], "sha256": row["sha256"], "bytes": row["bytes"], "mime": row["mime"], "name": row["name"],
            "expires": dt.datetime.fromtimestamp(_expires(row), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "attached": row["attached"]}


def _row(conn: sqlite3.Connection, sub: str, uid: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM stage WHERE sub = ? AND id = ?", (sub, uid)).fetchone()


def _drop(conn: sqlite3.Connection, data_dir: Path, row) -> None:
    conn.execute("DELETE FROM stage WHERE sub = ? AND id = ? AND attached IS NULL", (row["sub"], row["id"]))
    path_of(data_dir, row).unlink(missing_ok=True)


def sweep(conn: sqlite3.Connection, data_dir: Path) -> int:
    gone = conn.execute("SELECT * FROM stage WHERE attached IS NULL AND put_at <= ?",
                        (int(time.time()) - DAYS * 86400,)).fetchall()
    for r in gone:
        _drop(conn, data_dir, r)
    return len(gone)


def put(conn: sqlite3.Connection, data_dir: Path, sub: str, uid: str, data: bytes, sha, mime: str,
        name: str) -> tuple[int, dict]:
    """`PUT <stage>/<uuid>`: 201 stored, 200 the same bytes again, 409 other bytes."""
    uid = uid.lower()
    if not UUID.match(uid):
        return 400, {"error": "not a UUID"}
    if sha != hashlib.sha256(data).hexdigest():
        return 400, {"error": "sha256: required, lowercase hex of the bytes"}
    sweep(conn, data_dir)
    path = path_of(data_dir, {"sub": sub, "id": uid})
    have = _row(conn, sub, uid)
    if have is None:   # the bytes first: a row never names a file that is not there
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{uid}.{time.time_ns()}.part")
        tmp.write_bytes(data)
        tmp.replace(path)
        conn.execute("INSERT INTO stage (sub, id, sha256, bytes, mime, name, put_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (sub, uid, sha, len(data), mime[:100], name[:200], int(time.time())))
        return 201, view(_row(conn, sub, uid))
    if have["sha256"] != sha:
        return 409, {"error": "that UUID holds other bytes", "stage": view(have)}
    if have["attached"] is None:   # kept from the last PUT (§16 Retention)
        conn.execute("UPDATE stage SET put_at = ? WHERE sub = ? AND id = ?", (int(time.time()), sub, uid))
    return 200, view(_row(conn, sub, uid))


def get(conn: sqlite3.Connection, sub: str, uid: str) -> tuple[int, dict]:
    row = _row(conn, sub, uid.lower())
    if row is None:
        return 404, {"error": "no such stage"}
    return (410, {"error": "the stage expired"}) if _expired(row) else (200, view(row))


def delete(conn: sqlite3.Connection, data_dir: Path, sub: str, uid: str) -> tuple[int, dict | None]:
    """204 removed or already gone; 409 attached: only an action on the item removes it."""
    row = _row(conn, sub, uid.lower())
    if row is not None and row["attached"] is not None:
        return 409, {"error": "already attached", "stage": view(row)}
    if row is not None:
        _drop(conn, data_dir, row)
    return 204, None


def take(conn: sqlite3.Connection, data_dir: Path, sub: str, uid, accepts: tuple, max_bytes: int):
    """The stage a `file` input names (§13), before anything is written: (200, row, bytes), or
    (status, refusal, None). A refusal leaves the stage as it was."""
    row = _row(conn, sub, uid.lower()) if isinstance(uid, str) else None
    if row is None:
        return 400, {"error": "unknown stage", "stage": uid if isinstance(uid, str) else None}, None
    if row["attached"] is not None:
        return 409, {"error": "already attached by another operation", "stage": row["id"]}, None
    if _expired(row):
        return 410, {"error": "the stage expired", "stage": row["id"]}, None
    if row["mime"] not in accepts:
        return 400, {"error": f"{row['mime'] or 'no type'} is not accepted", "stage": row["id"]}, None
    if row["bytes"] > max_bytes:
        return 400, {"error": "over max_bytes", "stage": row["id"]}, None
    try:
        return 200, row, path_of(data_dir, row).read_bytes()
    except FileNotFoundError:
        return 410, {"error": "the stage's bytes are gone", "stage": row["id"]}, None


def attach(conn: sqlite3.Connection, row, uri: str) -> None:
    """Inside the action's own write. Another operation that got here first keeps the stage."""
    if not conn.execute("UPDATE stage SET attached = ? WHERE sub = ? AND id = ? AND attached IS NULL",
                        (uri, row["sub"], row["id"])).rowcount:
        raise errors.Conflict("already attached by another operation")


def release(data_dir: Path, row) -> None:
    """After the write: the document holds its own copy now."""
    path_of(data_dir, row).unlink(missing_ok=True)
