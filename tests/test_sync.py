"""The carried copy (contract 2.25 §16: hmfin/carried.py, stage.py, idempotency.py, sync.py): the walk
and its paging, what moves an item, a restore, the write headers and the staged files. Invented data."""
import datetime as dt
import hashlib
import json
import sqlite3
import time
import uuid

import pytest
from conftest import AUD, JWKS, auth
from fastapi.testclient import TestClient
from test_series import _rows

from hmfin import budget, carried, db, news, stage, views
from hmfin.main import create_app

H = auth("anna")
PDF = b"%PDF-1.4 invented one"


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 3, 20))


def walk(client, since=None, limit=3):
    params, out = {"limit": limit} | ({} if since is None else {"since": since}), []
    while True:
        r = client.get("/api/hm/sync", params=params, headers=H)
        assert r.status_code == 200, r.text
        body = r.json()
        out += body["changes"]
        if body["next"] is None:
            return body["as_of"], out
        params = {"after": body["next"], "limit": limit}


def moved(changes) -> dict:
    return {c["uri"].removeprefix("hm://hmfin/"): c for c in changes}


def staged(client, data=PDF, uid=None, sub="anna", mime="application/pdf"):
    uid = uid or str(uuid.uuid4())
    return uid, client.put(f"/api/hm/stage/{uid}", headers=auth(sub), files={"file": ("bill.pdf", data, mime)},
                           data={"sha256": hashlib.sha256(data).hexdigest()})


def _topic(n: int = 0) -> dict:
    return {"schema": "hm-news/1", "topic": f"hm://hmnews/topic/{n + 1}", "kind": "finance", "headline": f"Rates {n}",
            "summary": "Invented.", "language": "en", "machine_written": True, "published": 1_770_000_000 + n,
            "sources": [{"title": "A", "url": "https://example.org/a", "feed": "Example"}]}


def test_declared(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert doc["sync"] == carried.declaration() and set(doc["sync"]["kinds"]) == set(doc["entities"])
    assert client.get("/api/hm/sync").status_code == 401


def test_a_snapshot_holds_every_item_as_its_detail_path_answers_it(client):
    _rows(client.conn)
    _, changes = walk(client)
    got = moved(changes)
    assert len(got) == len(changes) == 7 + 3 + 1
    paths = {"month": "months", "txn": "bookings", "document": "documents"}
    for u, c in got.items():
        kind, id_ = u.split("/")
        assert client.get(f"/api/hm/{paths[kind]}/{id_}", headers=H).json() == c["item"], u


def test_changes_carry_only_what_moved(client):
    _rows(client.conn)
    at, _ = walk(client)
    assert walk(client, at) == (at, [])
    client.conn.execute("UPDATE txn SET amount_cents = -8060 WHERE id = 3")
    at, changes = walk(client, at)
    assert set(moved(changes)) == {"txn/3", "month/2026-01"}   # January's sums follow; its balance is the statement's
    client.conn.execute("INSERT INTO category (slug, name, source) VALUES ('groceries', 'Food', 'household')")
    at, changes = walk(client, at)
    assert moved(changes)["txn/3"]["item"]["category"] == "Food" and len(changes) == 1
    client.conn.execute("UPDATE category SET name = 'Meals' WHERE slug = 'groceries'")
    at, changes = walk(client, at)
    assert moved(changes)["txn/3"]["item"]["category"] == "Meals" and len(changes) == 1
    client.conn.execute("UPDATE fin_account SET name = 'Visa' WHERE id = 2")
    at, changes = walk(client, at)
    assert set(moved(changes)) == {"txn/7"}
    client.conn.execute("DELETE FROM item_tag")
    client.conn.execute("DELETE FROM txn WHERE booking_date < '2026-02-01'")
    _, changes = walk(client, at)
    gone = {u for u, c in moved(changes).items() if c.get("deleted")}
    assert gone == {"txn/1", "txn/2", "txn/3", "month/2026-01"}
    assert not any(c.get("deleted") for c in walk(client)[1])   # a snapshot has no tombstones


def test_malformed_queries_are_400_and_an_unknown_cursor_410(client):
    _rows(client.conn)
    at, _ = walk(client)
    for bad in ({"since": "x"}, {"after": "1.2"}, {"limit": "0"}, {"limit": "501"}):
        assert client.get("/api/hm/sync", params=bad, headers=H).status_code == 400, bad
    assert client.get("/api/hm/sync", params={"since": at + 1}, headers=H).status_code == 410


def test_after_a_restore_an_earlier_cursor_is_410_whatever_was_written_since(client, tmp_path):
    _rows(client.conn)
    kept, _ = walk(client)
    client.conn.execute("VACUUM INTO ?", (str(tmp_path / "copy.db"),))
    client.conn.execute("UPDATE txn SET purpose = 'later' WHERE id = 1")
    lost, _ = walk(client, kept)
    time.sleep(0.05)
    other = tmp_path / "restored"
    other.mkdir()
    (tmp_path / "copy.db").rename(other / "hmfin.db")
    with TestClient(create_app(other, JWKS, AUD, worker=False)) as c:
        c.conn = c.app.state.conn
        assert c.get("/api/hm/sync", params={"since": lost}, headers=H).status_code == 410
        c.conn.execute("UPDATE txn SET purpose = 'after' WHERE id = 2")
        at, changes = walk(c, kept)   # the copy already knew this one
        assert set(moved(changes)) == {"txn/2"} and at > lost
        assert c.get("/api/hm/sync", params={"since": lost}, headers=H).status_code == 410


def _counted(monkeypatch) -> list:
    asked, real = [], views.item
    monkeypatch.setattr(views, "item", lambda *a, **k: asked.append(a[1]) or real(*a, **k))
    return asked


def test_the_months_are_computed_once_until_something_they_read_moves(client, monkeypatch):
    _rows(client.conn)
    asked = _counted(monkeypatch)
    at, _ = walk(client, limit=200)
    listed = client.get("/api/hm/months", headers=H).json()["items"]
    first = len(asked)
    at, changes = walk(client, at)
    assert client.get("/api/hm/months", headers=H).json()["items"] == listed and changes == []
    client.conn.execute("UPDATE txn SET amount_cents = amount_cents WHERE id = 3")
    client.conn.execute("UPDATE document SET error = error")
    assert walk(client, at) == (at, []) and len(asked) == first
    client.conn.execute("UPDATE txn SET amount_cents = -8060 WHERE id = 3")
    assert client.get("/api/hm/months", headers=H).json()["items"] != listed and len(asked) > first
    first = len(asked)
    monkeypatch.setattr(budget, "today", lambda: dt.date(2026, 4, 1))
    assert "month/2026-04" in moved(walk(client, at)[1]) and len(asked) > first


def test_every_table_the_months_read_is_counted(client):
    _rows(client.conn)
    read = set()
    client.conn.set_authorizer(lambda op, a, b, c, d: (read.add(a) if op == sqlite3.SQLITE_READ else None) or sqlite3.SQLITE_OK)
    try:
        views._months.clear()
        views.months(client.conn, budget.today())
    finally:
        client.conn.set_authorizer(None)
    assert read - {"month_moves", "sqlite_master"} <= set(carried.MONTH_READS)
    assert {"txn", "recurring", "document", "trade"} <= read


def test_a_restart_moves_nothing(client):
    _rows(client.conn)
    at, _ = walk(client)
    assert carried.install(client.conn) == 0 and walk(client, at)[1] == []


def test_items_from_before_the_log_are_backfilled(client):
    _rows(client.conn)
    client.conn.execute("DELETE FROM sync_log")
    assert carried.install(client.conn) == 8


def test_new_document_from_a_stage(client):
    uid, r = staged(client)
    assert r.status_code == 201 and r.json()["attached"] is None and r.json()["mime"] == "application/pdf"
    assert staged(client, uid=uid)[1].status_code == 200
    assert staged(client, b"%PDF-1.4 other", uid)[1].status_code == 409
    assert client.get(f"/api/hm/stage/{uid}", headers=auth("ben")).status_code == 404
    r = client.post("/api/hm/items/document", headers=H, json={"file": uid})
    assert r.status_code == 201, r.text
    did = r.json()["id"]
    assert r.headers["location"] == f"hm://hmfin/document/{did}" and r.headers["etag"]
    change = moved(walk(client)[1])[f"document/{did}"]
    assert change["item"] == r.json() and r.headers["etag"] == f'"{change["rev"]}"'
    (res,) = change["resources"]
    assert res["sha256"] == hashlib.sha256(PDF).hexdigest() and res["optional"] is False
    assert client.get("/" + res["path"], headers=H).content == PDF
    assert client.get(f"/api/hm/stage/{uid}", headers=H).json()["attached"] == f"hm://hmfin/document/{did}"
    assert client.delete(f"/api/hm/stage/{uid}", headers=H).status_code == 409
    again = client.post("/api/hm/items/document", headers=H, json={"file": uid})
    assert again.status_code == 409 and again.json()["stage"] == uid
    twin, _ = staged(client)   # the same bytes under another stage are the document already held
    assert client.post("/api/hm/items/document", headers=H, json={"file": twin}).json()["id"] == did
    assert not [p for p in (client.data_dir / "stages").rglob("*") if p.is_file()]


def test_stage_refusals_write_nothing(client):
    new = lambda uid: client.post("/api/hm/items/document", headers=H, json={"file": uid})  # noqa: E731
    assert new(str(uuid.uuid4())).status_code == 400 and new(None).status_code == 400
    odd, r = staged(client, b"PK\x03\x04", mime="application/zip")
    assert r.status_code == 201 and new(odd).status_code == 400
    old, _ = staged(client)
    client.conn.execute("UPDATE stage SET put_at = put_at - ?", (stage.DAYS * 86400 + 1,))
    assert new(old).status_code == 410 and client.get(f"/api/hm/stage/{old}", headers=H).status_code == 410
    assert client.put(f"/api/hm/stage/{uuid.uuid4()}", headers=H, files={"file": ("a", PDF)},
                      data={"sha256": "0" * 64}).status_code == 400
    assert client.conn.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 0
    fresh, _ = staged(client)
    assert client.delete(f"/api/hm/stage/{fresh}", headers=H).status_code == 204
    assert client.get(f"/api/hm/stage/{fresh}", headers=H).status_code == 404


def test_if_match_on_a_category(client):
    _rows(client.conn)
    rev = moved(walk(client)[1])["txn/7"]["rev"]
    path, first = "/api/hm/items/txn/7", {**H, "If-Match": f'"{rev}"'}
    r = client.patch(path, headers=first, json={"category": "Groceries"})
    assert r.status_code == 200 and r.json()["category"] == "Groceries" and r.headers["etag"] != f'"{rev}"'
    r = client.patch(path, headers=first, json={"category": "Rent"})
    assert r.status_code == 412 and r.json()["current"]["category"] == "Groceries"
    assert r.headers["etag"] == f'"{r.json()["rev"]}"'
    assert client.patch(path, headers={**H, "If-Match": "7"}, json={"category": "Rent"}).status_code == 400
    assert client.patch(path, headers=H, json={"category": "nothing"}).status_code == 400
    for missing in ("999", "x", "007"):
        assert client.patch(f"/api/hm/items/txn/{missing}", headers=first, json={"category": "Rent"}).status_code == 404
    entity = next(e for e in client.get("/api/hm/views", headers=H).json()["entities"] if e["kind"] == "txn")
    assert "Groceries" in entity["actions"][0]["form"][0]["choices"]


def test_deletes_leave_tombstones(client):
    note, _ = news.file_note(client.conn, "anna", news.parse(json.dumps(_topic()).encode()))
    uid, _ = staged(client)
    did = client.post("/api/hm/items/document", headers=H, json={"file": uid}).json()["id"]
    for kind, id_ in (("watch", note["id"]), ("document", did)):
        r = client.delete(f"/api/hm/items/{kind}/{id_}", headers=H)
        assert r.status_code == 204 and r.headers["etag"]
        r = client.delete(f"/api/hm/items/{kind}/{id_}", headers={**H, "If-Match": '"1"'})
        assert r.status_code == 410 and r.json()["tombstone"]["uri"] == f"hm://hmfin/{kind}/{id_}"
        assert client.delete(f"/api/hm/items/{kind}/{id_}", headers=H).status_code == 404


def test_a_repeated_operation_runs_once(client):
    uid, _ = staged(client)
    key = {**H, "Idempotency-Key": str(uuid.uuid4())}
    one = client.post("/api/hm/items/document", headers=key, json={"file": uid})
    two = client.post("/api/hm/items/document", headers=key, json={"file": uid})
    assert (one.status_code, one.json(), one.headers["etag"], one.headers["location"]) == \
        (two.status_code, two.json(), two.headers["etag"], two.headers["location"]) and one.status_code == 201
    other, _ = staged(client, b"%PDF-1.4 invented two")
    assert client.post("/api/hm/items/document", headers=key, json={"file": other}).status_code == 409
    assert client.post("/api/hm/items/document", headers={**auth("ben"), "Idempotency-Key": key["Idempotency-Key"]},
                       json={"file": other}).status_code == 400   # ben's own key, and not ben's stage
    assert client.post("/api/hm/items/document", headers={"Idempotency-Key": "k"}, json={"file": uid}).status_code == 401
    with db.connect(client.data_dir / "hmfin.db") as c:
        assert c.execute("SELECT COUNT(*) FROM document").fetchone()[0] == 1


def test_the_lists_page_and_filter(client):
    ids = []
    for n in range(3):
        uid, _ = staged(client, PDF + str(n).encode())
        ids.append(client.post("/api/hm/items/document", headers=H, json={"file": uid}).json()["id"])
        news.file_note(client.conn, "anna", news.parse(json.dumps(_topic(n)).encode()))
    for path in ("documents", "watch"):
        first = client.get(f"/api/hm/{path}?limit=2", headers=H).json()
        rest = client.get(f"/api/hm/{path}", params={"limit": 2, "after": first["next"]}, headers=H).json()
        assert len({i["id"] for i in first["items"] + rest["items"]}) == 3 and rest["next"] is None
        assert client.get(f"/api/hm/{path}?after=x", headers=H).status_code == 400
    assert len(client.get("/api/hm/documents?state=waiting", headers=H).json()["items"]) == 3
    assert client.get("/api/hm/documents?type=invoice", headers=H).json()["items"] == []
    assert client.get("/api/hm/documents?type=odd", headers=H).status_code == 400
