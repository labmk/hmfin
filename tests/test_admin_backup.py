"""admin.backup (hmkit contract/spec.md §8, contract 1.3).

HMC's own token (`sub: "hmc"`) may take a snapshot; an admin (the `apps` claim) may; a member never. The snapshot is the database through SQLite's backup API, written aside
and renamed before the 201, and named so that a same-second second one is listed, pruned and
fetchable (hmkit blocks/backup.md).
"""
import sqlite3
import time

import pytest
from conftest import auth

from hmfin import db, snapshots

URL = "/api/admin/hmc/backup"


def take(c, sub="boss"):
    return c.post(URL, headers=auth(sub), json={})


def test_the_document_declares_backup_and_storage(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert doc["admin"]["backup"] == "api/admin/hmc/backup"
    assert doc["storage"] == {"data": "/data", "snapshots": "/data/backups"}


def test_anonymous_is_refused(client):
    assert client.get(URL).status_code == 401
    assert client.post(URL, json={}).status_code == 401


def test_a_member_is_refused(client):
    assert client.get(URL, headers=auth("anna")).status_code == 403
    assert take(client, "anna").status_code == 403
    assert client.get(f"{URL}/hmfin-20260101-000000-admin.db", headers=auth("anna")).status_code == 403
    assert snapshots.listing(client.data_dir) == []


def test_an_admin_takes_a_snapshot_that_is_on_disk_and_readable(client):
    client.conn.execute("INSERT INTO fin_account (name, created_at) VALUES ('Giro', 0)")  # newest commit, in the WAL
    r = take(client)
    assert r.status_code == 201
    snap = r.json()
    assert snap["trigger"] == "admin" and snap["bytes"] > 0 and snapshots.NAME_RE.match(snap["id"])
    # Beside the database, and nothing half-written or WAL-sidecar left behind.
    assert sorted(p.name for p in (client.data_dir / "backups").iterdir()) == [snap["id"]]
    copy = sqlite3.connect(f"file:{client.data_dir / 'backups' / snap['id']}?mode=ro&immutable=1", uri=True)
    assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert copy.execute("SELECT name FROM fin_account").fetchall() == [("Giro",)]
    copy.close()
    assert client.get(URL, headers=auth("boss")).json() == {"keep": 3, "snapshots": [snap]}


def test_the_governor_snapshots(client):
    gov = auth("hmc")
    assert client.get(URL, headers=gov).json() == {"keep": 3, "snapshots": []}
    r = client.post(URL, headers=gov, json={})
    assert r.status_code == 201 and r.json()["trigger"] == "hmc"
    assert client.get(URL, headers=gov).json()["snapshots"] == [r.json()]


def test_a_write_needs_json(client):
    for ctype in ("text/plain", "multipart/form-data; boundary=x"):
        r = client.post(URL, headers={**auth("boss"), "Content-Type": ctype}, content=b"{}")
        assert r.status_code == 415
    r = client.post(URL, headers={**auth("boss"), "Content-Type": "application/json; charset=utf-8"}, content=b"{}")
    assert r.status_code == 201
    assert snapshots.listing(client.data_dir)[0]["id"] == r.json()["id"]
    assert len(snapshots.listing(client.data_dir)) == 1   # the 415s took none


def test_a_second_snapshot_while_one_runs_is_409(client):
    assert snapshots._running.acquire(blocking=False)
    try:
        r = take(client)
        assert r.status_code == 409 and r.json()["error"] == "conflict"
    finally:
        snapshots._running.release()
    assert take(client).status_code == 201


def test_download_is_an_attachment(client):
    snap = take(client).json()
    r = client.get(f"{URL}/{snap['id']}", headers=auth("boss"))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert "attachment" in r.headers["content-disposition"] and snap["id"] in r.headers["content-disposition"]
    assert r.content[:16] == b"SQLite format 3\x00"
    assert len(r.content) == snap["bytes"]


def test_an_unknown_or_hostile_id_is_404(client):
    h = auth("boss")
    (client.data_dir / "secret.db").write_bytes(b"x")
    assert client.get(f"{URL}/hmfin-20260101-000000-hmc.db", headers=h).status_code == 404
    for bad in ("..%2Fsecret.db", "..%2F..%2Fetc%2Fpasswd", "hmfin.db", ".writing-x", "%2e%2e%2fsecret.db"):
        assert client.get(f"{URL}/{bad}", headers=h).status_code == 404, bad
    assert snapshots.path_of(client.data_dir, "../secret.db") is None
    assert snapshots.path_of(client.data_dir, "") is None


def test_the_route_is_under_the_base_path(mounted):
    assert mounted.get("/hmfin" + URL, headers=auth("boss")).status_code == 200
    assert mounted.get(URL, headers=auth("boss")).status_code == 404


def test_same_second_names_are_listed_and_a_freed_suffix_is_not_reused(client, monkeypatch):
    monkeypatch.setenv("HMFIN_BACKUP_KEEP", "2")
    monkeypatch.setattr(snapshots.time, "strftime", lambda *_a: "20261009-120000")
    ids = []
    for t in ("cli", "hmc", "admin"):
        ids.append(snapshots.create(client.data_dir, t)["id"])
        time.sleep(0.01)                     # distinct mtimes
    assert ids == ["hmfin-20261009-120000-cli.db", "hmfin-20261009-120000-2-hmc.db",
                   "hmfin-20261009-120000-3-admin.db"]
    # keep 2: the first went, the newest two are listed newest first, with their triggers.
    assert [(s["id"], s["trigger"]) for s in snapshots.listing(client.data_dir)] == [
        (ids[2], "admin"), (ids[1], "hmc")]
    nxt = snapshots.create(client.data_dir, "cli")["id"]
    assert nxt == "hmfin-20261009-120000-4-cli.db"
    assert [s["id"] for s in snapshots.listing(client.data_dir)] == [nxt, ids[2]]


def test_retention_keeps_three_and_prunes_after_the_new_one(client):
    ids = []
    for _ in range(5):
        ids.append(take(client).json()["id"])
        time.sleep(0.01)
    assert [s["id"] for s in client.get(URL, headers=auth("boss")).json()["snapshots"]] == ids[:1:-1]
    assert sorted(p.name for p in (client.data_dir / "backups").iterdir()) == sorted(ids[2:])


def test_a_failed_snapshot_deletes_nothing(client, monkeypatch):
    for _ in range(3):
        take(client)
        time.sleep(0.01)
    before = snapshots.listing(client.data_dir)

    def boom(*_a):
        raise sqlite3.OperationalError("disk full")
    monkeypatch.setattr(snapshots, "_write", boom)
    assert take(client).status_code == 500
    assert snapshots.listing(client.data_dir) == before


def test_a_migration_snapshot_is_outside_the_count(tmp_path, monkeypatch):
    monkeypatch.setenv("HMFIN_BACKUP_KEEP", "1")
    path = tmp_path / "hmfin.db"
    db.connect(path).close()                 # a database at the current schema
    assert snapshots.listing(tmp_path) == []   # a fresh database took no snapshot
    # A pending migration: the code knows one more schema than the database.
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + ["CREATE TABLE later (n INTEGER)"])
    db.connect(path).close()
    got = snapshots.listing(tmp_path)
    assert [s["trigger"] for s in got] == ["migration"]
    # The snapshot holds the schema as it was before the upgrade.
    old = sqlite3.connect(f"file:{tmp_path / 'backups' / got[0]['id']}?mode=ro&immutable=1", uri=True)
    assert old.execute("SELECT name FROM sqlite_master WHERE name = 'later'").fetchone() is None
    assert old.execute("SELECT COUNT(*) FROM migrations").fetchone()[0] == len(db.MIGRATIONS) - 1
    old.close()
    for _ in range(2):
        time.sleep(0.01)
        snapshots.create(tmp_path, "cli")
    assert sorted(s["trigger"] for s in snapshots.listing(tmp_path)) == ["cli", "migration"]
    db.connect(path).close()                 # nothing pending now: no second migration snapshot
    assert sorted(s["trigger"] for s in snapshots.listing(tmp_path)) == ["cli", "migration"]


def test_the_cli(client, monkeypatch, capsys):
    monkeypatch.setenv("HMFIN_DATA", str(client.data_dir))
    assert snapshots.main(["snapshot"]) == 0
    out = capsys.readouterr().out
    import json
    r = json.loads(out)
    assert r["trigger"] == "cli" and snapshots.path_of(client.data_dir, r["id"])
    assert snapshots.main([]) == 2
    monkeypatch.setenv("HMFIN_DATA", str(client.data_dir / "nowhere"))
    assert snapshots.main(["snapshot"]) == 1
