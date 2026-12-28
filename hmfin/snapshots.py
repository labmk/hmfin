"""`admin.backup`: a WAL-safe snapshot of the database on request (hmkit contract/spec.md §8,
contract 1.3; blocks/backup.md).

**What a snapshot is.** `hmfin.db` through SQLite's online backup API, as one `.db` file. Not the
originals under `files/`: under HMC, zerobyte reads `/data` (the documents included) right after
the 201, so copying them here would back every file up twice. A plain `cp` of a WAL database
opens fine and misses the last commits, which is why the copy is made by SQLite itself.

**On request, never on a timer.** HMC calls `POST`, then runs zerobyte, in that order; by hand,
`python -m hmfin.snapshots snapshot` takes the same copy. HMFin has no schedule of its own and
the contract retires them.

**Written aside, fsynced, renamed.** HMC starts zerobyte on the 201, so a 201 for a half-written
file is a corrupt backup with a success recorded against it. The temporary name starts with a dot
and never matches `NAME_RE`. The copy is switched out of WAL mode before it is closed, so it is
one self-contained file with no `-wal` or `-shm` beside it for a restore to leave in `backups/`.

**A name that is unique, listable and never reused** (blocks/backup.md, from hmtree 2.12.0): the
trigger is in the name (a `.db` has no manifest to carry it), a second snapshot in the same
second takes `-2`, the pattern matches the suffix, the next suffix is one past the highest present
(never a freed one), and the list sorts by mtime, not by name.

**Retention is short and the app's**: the newest `keep()` (default 3), deleted after a successful
snapshot, never before. A `migration` snapshot, taken before a pending schema migration, is
outside the count: it is the rollback for one upgrade.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

KEEP_DEFAULT = 3
TRIGGERS = ("hmc", "admin", "cli", "migration")
NAME_RE = re.compile(r"^hmfin-\d{8}-\d{6}(?:-\d+)?-(hmc|admin|cli|migration)\.db$")

# ONE SNAPSHOT AT A TIME. HMC's nightly call, the CLI and a migration can meet; the second gets
# a 409 (contract §8) instead of a file written beside one.
_running = threading.Lock()


class Busy(Exception):
    """Another snapshot is being written."""


def snapshot_dir(data_dir: str | Path) -> Path:
    """`/data/backups` in the container, which is the declared `storage.snapshots`: it lies inside
    `storage.data`, so HMC mounts it over its parent and the snapshot travels with its data."""
    return Path(os.environ.get("HMFIN_BACKUP_DIR") or Path(data_dir) / "backups").absolute()


def keep() -> int:
    try:
        return max(1, int(os.environ.get("HMFIN_BACKUP_KEEP", KEEP_DEFAULT)))
    except ValueError:
        return KEEP_DEFAULT


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _next_name(folder: Path, stamp: str, trigger: str) -> str:
    taken = [int(m.group(1) or 1) for m in
             (re.match(rf"^hmfin-{stamp}(?:-(\d+))?-(?:{'|'.join(TRIGGERS)})\.db$", n)
              for n in os.listdir(folder)) if m]
    return f"hmfin-{stamp}-{max(taken) + 1}-{trigger}.db" if taken else f"hmfin-{stamp}-{trigger}.db"


def create(data_dir: str | Path, trigger: str) -> dict:
    """Take one snapshot of `<data_dir>/hmfin.db`. Raises `Busy` while another is being written."""
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown trigger {trigger!r}")
    if not _running.acquire(blocking=False):
        raise Busy("a snapshot is already being written")
    try:
        # Its own connection: the app's is shared with the request threads and the worker.
        src = sqlite3.connect(str(Path(data_dir) / "hmfin.db"))
        try:
            return _write(src, data_dir, trigger)
        finally:
            src.close()
    finally:
        _running.release()


def _write(src: sqlite3.Connection, data_dir: str | Path, trigger: str) -> dict:
    folder = snapshot_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    name = _next_name(folder, time.strftime("%Y%m%d-%H%M%S", time.gmtime()), trigger)
    path, tmp = folder / name, folder / f".writing-{name}"
    try:
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        finally:
            dst.close()
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        _fsync_dir(folder)
    finally:
        tmp.unlink(missing_ok=True)
    st = path.stat()
    prune(data_dir)
    return {"id": name, "created": int(st.st_mtime), "bytes": st.st_size, "trigger": trigger}


def listing(data_dir: str | Path) -> list[dict]:
    """Newest first, by mtime: `-10` sorts before `-9` as text."""
    folder = snapshot_dir(data_dir)
    if not folder.is_dir():
        return []
    out = []
    for n in os.listdir(folder):
        m = NAME_RE.match(n)
        if not m:
            continue
        try:
            st = (folder / n).stat()
        except OSError:
            continue
        out.append((st.st_mtime_ns, len(n), n,
                    {"id": n, "created": int(st.st_mtime), "bytes": st.st_size, "trigger": m.group(1)}))
    out.sort(key=lambda r: r[:3], reverse=True)
    return [r[3] for r in out]


def prune(data_dir: str | Path) -> int:
    """Keep the newest `keep()` routine snapshots; `migration` ones are outside the count.
    Returns how many went."""
    removed = 0
    for s in [s for s in listing(data_dir) if s["trigger"] != "migration"][keep():]:
        try:
            (snapshot_dir(data_dir) / s["id"]).unlink()
            removed += 1
        except OSError:
            pass
    return removed


def path_of(data_dir: str | Path, snap_id: str) -> Path | None:
    """The id comes from a URL: matching the generated-name pattern is what stops
    `../../etc/passwd`."""
    if not NAME_RE.match(snap_id or ""):
        return None
    p = snapshot_dir(data_dir) / snap_id
    return p if p.is_file() else None


def before_migration(conn: sqlite3.Connection, db_file: str | Path) -> None:
    """The rollback for one upgrade: called by `db.connect` when a database that already holds a
    schema is about to be migrated. Waits for a running snapshot rather than skipping, because
    this one is not optional, and copies from the connection about to migrate."""
    with _running:
        _write(conn, Path(db_file).absolute().parent, "migration")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["snapshot"]:
        print("usage: python -m hmfin.snapshots snapshot", file=sys.stderr)
        return 2
    data = Path(os.environ.get("HMFIN_DATA", "/data"))
    # A snapshot of a database the app never created reads as a backup and holds nothing.
    if not (data / "hmfin.db").is_file():
        print(f"no database at {data / 'hmfin.db'}; is HMFIN_DATA set?", file=sys.stderr)
        return 1
    try:
        r = create(data, "cli")
    except Busy as e:
        print(str(e), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error) as e:
        print(f"snapshot failed: {e}", file=sys.stderr)
        return 1
    print(json.dumps(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
