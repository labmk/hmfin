"""The watch list: news topics HMC routes here (docs/architecture.md, "Watch list"; hmkit contract
spec.md §11 "The news carrier", `hm-news/1`).

A topic arrives through `ingest` as a file of media type `application/vnd.hm.news+json`: headline,
summary and source links. It is filed as a note keyed on its `topic` uri; a later `published` of the
same topic replaces the note, an equal or older one changes nothing. No model reads it, and it is
never a `document` or a proposal: it is a note to read, not a paper to book. Never an article's
text: the carrier holds none and the note keeps only what the carrier limits allow.

The check below is the same as hmkit's `news_errors` (tools/hmcontract.py); that file does not ship
in the image, and tests/test_news_ingest.py holds the two to the same verdicts.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time

from . import errors
from .db import tx

MEDIA_TYPE = "application/vnd.hm.news+json"
MAX_BYTES = 64 * 1024   # spec.md §11: a file over it is no hm-news/1
_URI = re.compile(r"^hm://([a-z][a-z0-9]{1,23})/([a-z][a-z0-9_-]{0,31})/([A-Za-z0-9._-]{1,64})$")
_LANG = re.compile(r"^[a-z]{2}$")
_WORD = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_HTTP = re.compile(r"https?://[^\s]{1,2000}")


def errors_of(doc) -> list[str]:
    if not isinstance(doc, dict):
        return ["$: expected an object"]
    errs = []
    if doc.get("schema") != "hm-news/1":
        errs.append("$.schema: expected hm-news/1")
    if not isinstance(doc.get("topic"), str) or not _URI.match(doc["topic"]):
        errs.append("$.topic: expected an hm:// uri")
    for k, hi in (("headline", 200), ("summary", 1200)):
        if not isinstance(doc.get(k), str) or not 1 <= len(doc[k]) <= hi:
            errs.append(f"$.{k}: expected a string of 1 to {hi} characters")
    if not isinstance(doc.get("language"), str) or not _LANG.match(doc["language"]):
        errs.append("$.language: expected a language code")
    if doc.get("machine_written") not in (True, False):
        errs.append("$.machine_written: expected a boolean")
    if type(doc.get("published")) is not int or doc["published"] < 0:
        errs.append("$.published: expected unix seconds")
    if "kind" in doc and not (isinstance(doc["kind"], str) and _WORD.match(doc["kind"])):
        errs.append("$.kind: expected a lowercase kind word")
    if doc.get("where") is not None and not (isinstance(doc["where"], str) and 1 <= len(doc["where"]) <= 100):
        errs.append("$.where: expected null or a string of at most 100 characters")
    for k, n, hi in (("facts", 6, 400), ("who", 5, 100)):
        v = doc.get(k, [])
        if not isinstance(v, list) or len(v) > n or any(not isinstance(x, str) or not 1 <= len(x) <= hi for x in v):
            errs.append(f"$.{k}: expected at most {n} strings of at most {hi} characters")
    src = doc.get("sources")
    if not isinstance(src, list) or not 1 <= len(src) <= 20:
        return errs + ["$.sources: expected 1 to 20 sources"]
    for i, x in enumerate(src):
        at = f"$.sources[{i}]"
        if not isinstance(x, dict) or set(x) != {"title", "url", "feed"}:
            errs.append(f"{at}: expected exactly title, url and feed")
            continue
        if not isinstance(x["url"], str) or not _HTTP.fullmatch(x["url"]):
            errs.append(f"{at}.url: expected an http(s) address")
        for k in ("title", "feed"):
            if not isinstance(x[k], str) or len(x[k]) > 200:
                errs.append(f"{at}.{k}: expected a string of at most 200 characters")
    return errs


def parse(data: bytes) -> dict:
    """The carrier's document, or errors.Invalid naming what is wrong (a 400, nothing stored)."""
    if len(data) > MAX_BYTES:
        raise errors.Invalid("an hm-news/1 file is at most 64 KiB")
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise errors.Invalid("not hm-news/1: the file is not UTF-8 JSON") from None
    bad = errors_of(doc)
    if bad:
        raise errors.Invalid("not hm-news/1: " + "; ".join(bad[:5]))
    return doc


def file_note(conn: sqlite3.Connection, sub: str, doc: dict) -> tuple[sqlite3.Row, bool]:
    """File a checked carrier; (row, stored). `stored` is False when the note held for the topic is
    as new or newer, so a retry or an old copy changes nothing."""
    now = int(time.time())
    with tx(conn):
        old = conn.execute("SELECT * FROM watch_note WHERE topic = ?", (doc["topic"],)).fetchone()
        if old and old["published"] >= doc["published"]:
            return old, False
        cols = (doc.get("kind") or "other", doc["headline"], doc["summary"], doc["language"],
                int(doc["machine_written"]), doc["published"],
                json.dumps([{"title": s["title"], "url": s["url"], "feed": s["feed"]} for s in doc["sources"]],
                           ensure_ascii=False))
        if old:
            conn.execute("UPDATE watch_note SET kind = ?, headline = ?, summary = ?, language = ?, "
                         "machine_written = ?, published = ?, sources = ?, added_by = ?, updated_at = ? WHERE id = ?",
                         (*cols, sub, now, old["id"]))
            nid = old["id"]
        else:
            nid = conn.execute("INSERT INTO watch_note (topic, kind, headline, summary, language, machine_written, "
                               "published, sources, added_by, created_at, updated_at) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (doc["topic"], *cols, sub, now, now)).lastrowid
        return conn.execute("SELECT * FROM watch_note WHERE id = ?", (nid,)).fetchone(), True


def notes(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    """The watch list, newest first."""
    return [{**dict(r), "sources": json.loads(r["sources"]), "machine_written": bool(r["machine_written"])}
            for r in conn.execute("SELECT * FROM watch_note ORDER BY published DESC, id DESC LIMIT ?", (limit,))]


def remove_note(conn: sqlite3.Connection, nid) -> None:
    """HMC's undo of a routed copy; the topic returns with its next digest."""
    if not conn.execute("DELETE FROM watch_note WHERE id = ?", (nid,)).rowcount:
        raise errors.NotFound()
