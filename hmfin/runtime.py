"""Instance settings, pulled from HMC (hmkit contract/spec.md §4 App state, 2.0; hmfin#32).

HMC is the one store: the document declares
`settings` (hmfin/settings.py), HMC's Settings page edits them, and this module holds the copy
`hmfin/hmstate.py` keeps current by a long poll. Nothing here writes a value and nothing reaches
the database: a secret lives in memory only (spec §4, "never in its database, a log or a
backup"). Until 1.00.0 the values lived in a `settings` table with an owner flag per key, so a
value could be edited here OR in HMC and the two agreed. With one store there is nothing to agree.

`on_change(fn)` registers `fn(before, after)`, called on the poll thread after a new copy
arrives: what a save used to do at once (a new jurisdiction's categories) now follows HMC's save.
`on_first(fn)` registers `fn()`, called once when the first copy arrives. The app serves before
it (hmkit 6.16.2: HMC reads the document from the running app, so waiting for HMC first was a
deadlock, hmtrip 2.42.0), so what needs HMC's values at start, seeding the jurisdiction's rows,
runs then rather than at import.

The 1.x `settings` table was handed over to HMC once (`app/import`, 1.00.0); contract 2.0 removed
that route, so the hand-over went with it (2.00.0). The table is no longer read here.
"""
from __future__ import annotations

import os
from typing import Any

from . import hmstate, mount

STATE = None
_hooks: list = []
_first: list = []


class _Pulled(hmstate.AppState):
    def refresh(self, wait=0):
        # Not on the first copy: that is a start, not a change.
        before, first = dict(self.settings), self.version is None
        changed = super().refresh(wait)
        if changed:
            calls = [(fn, ()) for fn in _first] if first else \
                [(fn, (before, dict(self.settings))) for fn in _hooks]
            if first:
                print(f"[settings] first copy from HMC, {len(self.settings)} key(s)", flush=True)
            for fn, args in calls:
                try:
                    fn(*args)
                except Exception as e:      # a reaction failing must not stop the poll
                    print(f"[settings] hook failed: {type(e).__name__}", flush=True)
        return changed


class Fixed:
    """A copy that never changes: the tests' stand-in for HMC (`use`)."""
    def __init__(self, values: dict, people: list | None = None):
        self.settings, self.people, self.version = dict(values), list(people or []), "fixed"

    def stop(self):
        pass


def use(values: dict | None = None, people: list | None = None) -> None:
    """Tests only: hold `values` as HMC's copy."""
    global STATE
    STATE = Fixed(values or {}, people)


def reset() -> None:
    """Tests only: forget the copy, the hooks and any poll thread."""
    global STATE
    if STATE is not None:
        STATE.stop()
    STATE = None
    _hooks.clear()
    _first.clear()


def start() -> None:
    """The first copy and then the long poll, on a thread (hmstate.AppState.start): returns at
    once, every value at its default until the copy. Call it after the hooks are registered.
    Without HMFIN_HMC_URL and HMFIN_HMC_APP_KEY hmfin refuses to start: it runs only under HMC."""
    global STATE
    if STATE is not None:
        return
    STATE = _Pulled(os.environ.get("HMFIN_HMC_URL"), os.environ.get("HMFIN_HMC_APP_KEY"), mount.NAME)
    STATE.start()


def stop() -> None:
    if STATE is not None:
        STATE.stop()


def on_change(fn) -> None:
    _hooks.append(fn)


def on_first(fn) -> None:
    _first.append(fn)


def value(key: str) -> Any:
    """The typed value HMC holds (its default when nothing is set), None when unset."""
    return STATE.settings.get(key) if STATE is not None else None


def copied() -> bool:
    """True once the first copy from HMC is held."""
    return STATE is not None and STATE.version is not None


def display(handle: str | None) -> str:
    """A person's display name from HMC's people, else the handle itself (what the menu's first line shows)."""
    people = (getattr(STATE, "people", None) or []) if STATE is not None else []
    p = next((p for p in people if p.get("handle") == handle), None) if handle else None
    return (p or {}).get("display") or handle or ""


def is_admin(handle: str | None) -> bool:
    """HMC's people carry each person's level for this app (contract 2.0 app/state): the account
    menu offers App settings, HMC's page for hmfin, to an admin only (hmkit 7.04.0)."""
    people = (getattr(STATE, "people", None) or []) if STATE is not None else []
    return any(p.get("handle") == handle and p.get("level") == "admin" for p in people) if handle else False
