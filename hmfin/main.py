"""HMFin's HTTP surface.

Every route except health, the contract document and static files authenticates itself with an
hm-access/1 token, from `Authorization: Bearer` or HMC's `hm_access` cookie. Never move this into
the reverse proxy: a Cloudflare Tunnel delivers WAN traffic on localhost, past Traefik (hmkit
blocks/architecture.md).

The app answers at `/` and at `/<name>` mounted (HMFIN_BASE_PATH, hmfin/mount.py); every route is registered
under that base. hmfin runs only under HMC (hmfin#32, contract 2.0): identity and level come from
HMC's token (its `apps` claim, read on every request), settings from HMC's copy (hmfin/runtime.py).
It keeps no account, credential or session of its own.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (budget, carried, db, errors, hmstate, i18n, idempotency, loans, mount, news, portfolio, prices, proposal, reader, readings, runtime, series, settings, snapshots,
               sso, stage, statements, store, sync, tax, views, web, widgets)
from .worker import Worker

log = logging.getLogger("hmfin.main")
VERSION = web.VERSION   # read once, in web.py: About and the contract state the same number
CONTRACT = "2.37"
ACCEPTS = reader.ACCEPTS
HINTS = sorted(proposal.HINTS)
MAX_BYTES = reader.MAX_BYTES


class NoGrant(Exception):
    """A valid person token without this app in its `apps` claim (hmkit governance.md, hmkit#540)."""


REGRANT = "hm_regrant"


class SignedOut(Exception):
    """No valid hm-access/1 token on the request (a person's answer is 401 or HMC's sign-in)."""


def create_app(data_dir: str | Path | None = None, jwks: dict | None = None, aud: str | None = None,
               base_path: str | None = None, worker: bool | None = None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("HMFIN_DATA", "/data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    if jwks is None and os.environ.get("HMFIN_HMC_JWKS"):
        jwks = json.loads(os.environ["HMFIN_HMC_JWKS"])
    aud = aud or os.environ.get("HMFIN_HMC_AUD")
    base = mount.BASE if base_path is None else base_path.rstrip("/")
    if base not in ("", f"/{mount.NAME}"):
        raise SystemExit(f"the base path must be empty or /{mount.NAME}")
    # hmfin runs only under HMC (hmfin#32): without its keys nobody could sign in and without its app
    # key there are no settings, so it refuses to start rather than serve a page nobody can open.
    if not jwks or not aud:
        raise SystemExit("HMFIN_HMC_JWKS and HMFIN_HMC_AUD are required: hmfin runs only under HMC")
    db_path = data_dir / "hmfin.db"
    conn = db.PerThread(db_path)
    # The signing key of the removed `hmadmin` session (1.x): a secret with nothing left to sign.
    (data_dir / "local.key").unlink(missing_ok=True)
    store.seed_plugin(conn)
    carried.install(conn)
    stage.sweep(conn, data_dir)
    if worker is None:
        worker = os.environ.get("HMFIN_WORKER", "1") != "0"
    loop = Worker(db_path, data_dir) if worker else None
    fetcher = prices.Fetcher(db_path)   # started with the worker; tests drive run_once

    def first_copy() -> None:
        """HMC's values have arrived: seed the jurisdiction's rows."""
        c = db.connect(db_path)   # the poll thread's own connection
        try:
            store.seed_plugin(c)
        finally:
            c.close()

    def changed(before: dict, after: dict) -> None:
        """A new jurisdiction brings its categories and tax tags (what the old PUT did at once)."""
        if before.get(settings.JURISDICTION) != after.get(settings.JURISDICTION):
            c = db.connect(db_path)
            try:
                store.seed_plugin(c)
                carried.touch(c, "txn")
            finally:
                c.close()

    @contextmanager
    def own():
        """A connection of the caller's own (sync.py, idempotency.py)."""
        c = db.connect(db_path)
        try:
            yield c
        finally:
            c.close()

    runtime.on_first(first_copy)
    runtime.on_change(changed)

    @asynccontextmanager
    async def lifespan(_):
        runtime.start()
        if loop:
            loop.start()
            fetcher.start()
        yield
        if loop:
            loop.stop()
            fetcher.stop()
        runtime.stop()

    app = FastAPI(title="HMFin", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.conn = conn
    app.state.data_dir = data_dir
    app.state.worker = loop
    app.state.prices = fetcher
    r = APIRouter()

    def sign_in(request: Request, governor_ok: bool = False) -> tuple[str, str | None]:
        """The caller's `sub` and level. HMC's token is the only way in, from `Authorization: Bearer`
        or the `hm_access` cookie; the level is its `apps` claim, read on every request, so a change
        in HMC reaches the next one. No token is 401; a token without an hmfin entry is 403. The
        governor's token (sub "hmc") is no person, so it passes only where a route says so."""
        tok = sso.token_of(request)
        if not tok:
            raise SignedOut("sign in through HMC")
        verdict, claims = sso.verify(tok, jwks, aud, int(time.time()))
        if verdict != "valid":
            raise SignedOut(f"token {verdict}")
        sub = claims["sub"]
        if sub == sso.GOVERNOR_SUB:
            if governor_ok:
                return sub, None
            raise HTTPException(403, "the governor's token is not a person's")
        level = hmstate.level(claims, mount.NAME)
        if level is None:
            raise NoGrant(f"HMC has not given you access to {mount.NAME}")
        return sub, level

    def person(request: Request) -> str:
        return sign_in(request)[0]

    def governor(request: Request) -> str:
        """`events`: the governor's token only (spec.md §11); a person's is 403."""
        if sign_in(request, governor_ok=True)[0] != sso.GOVERNOR_SUB:
            raise HTTPException(403, "the governor's token is needed")
        return sso.GOVERNOR_SUB

    def backup_caller(request: Request) -> str:
        """`admin.backup`: an admin's token, or the governor's own (spec.md §8): the nightly run has
        no person behind it."""
        sub, level = sign_in(request, governor_ok=True)
        if sub != sso.GOVERNOR_SUB and level != "admin":
            raise HTTPException(403, "admins only")
        return sub

    def account_ids(v: str | None) -> frozenset | None:
        """`accounts=1,3` as a set. Absent is every account; empty is none."""
        if v is None:
            return None
        ids = [x.strip() for x in v.split(",")] if v.strip() else []
        if not all(x.isascii() and x.isdigit() for x in ids):
            raise errors.Invalid("accounts are numbers, separated by commas")
        return frozenset(map(int, ids))

    def json_write(request: Request) -> None:
        """A cross-site form cannot send this, which is the CSRF guard of every JSON write."""
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Content-Type must be application/json")

    @app.exception_handler(NoGrant)
    async def _no_grant(request: Request, e: NoGrant):
        """The `apps` claim is as old as `hm_access` (15 min), so a grant made after it was minted
        is missing. A browser page drops the token and goes through HMC sign-in once, which mints
        one with the current grants; the `hm_regrant` marker makes a second refusal the 403, never
        a loop. API, fetch, bearer and form callers keep the plain 403."""
        path = request.scope["path"]
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        page = (request.method in ("GET", "HEAD") and not path.startswith(f"{base}/api/")
                and "text/html" in request.headers.get("accept", "")
                and not request.headers.get("authorization", "").startswith("Bearer "))
        if page and REGRANT not in request.cookies:
            here = path + ("?" + request.url.query if request.url.query else "")
            resp = RedirectResponse("/_hmc/login?next=" + quote(here, safe="/"), 303)
            resp.set_cookie(REGRANT, "1", max_age=60, path=f"{base}/", httponly=True, secure=secure,
                            samesite="lax")
            resp.delete_cookie("hm_access", path="/", secure=secure, httponly=True, samesite="lax")
            return resp
        resp = JSONResponse({"detail": str(e)}, status_code=403)
        resp.delete_cookie(REGRANT, path=f"{base}/", secure=secure, httponly=True, samesite="lax")
        return resp

    @app.exception_handler(SignedOut)
    async def _signed_out(request: Request, e: SignedOut):
        """Browser pages offer HMC sign-in without following a redirect. API and fetch
        callers keep JSON; a form keeps its session-expired page so typed work is not lost."""
        path = request.scope["path"]
        if path.startswith(f"{base}/api/") or (
            request.method in ("GET", "HEAD") and "text/html" not in request.headers.get("accept", "")
        ):
            return JSONResponse({"detail": str(e)}, status_code=401)
        if request.method in ("GET", "HEAD"):
            here = path + ("?" + request.url.query if request.url.query else "")
            return web.signed_out(web.translate(request), base, here)
        back = request.headers.get("referer") or f"{base}/"
        t = web.translate(request)
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{html.escape(mount.DISPLAY)}</title><p>{t('expired.text')}</p>"
            f"<p><a href=\"/_hmc/login?next={html.escape(quote(back, safe='/:?=&'))}\">{t('expired.signin')}</a>"
            f" · <a href=\"{html.escape(back)}\">{t('expired.back')}</a></p>", status_code=401,
            headers={"Vary": "Accept-Language"})

    @app.exception_handler(errors.NotFound)
    async def _nf(_, __):
        return JSONResponse({"error": "not_found"}, status_code=404)

    @app.exception_handler(errors.Invalid)
    async def _inv(_, e):
        return JSONResponse({"error": "invalid", "message": str(e)}, status_code=400)

    @app.exception_handler(errors.Conflict)
    async def _cf(_, e):
        return JSONResponse({"error": "conflict", "message": str(e)}, status_code=409)

    @r.get("/healthz")
    def healthz():
        conn.execute("SELECT count(*) FROM document").fetchone()
        return {"ok": True, "version": VERSION}

    @r.get("/.well-known/hm-app.json")
    def contract():
        return {
            "contract": CONTRACT,
            "profile": ["birth_date"],
            "app": mount.NAME,
            "name": "HMFin",
            "version": VERSION,
            "base_path": base or "/",
            "icon": web.ICON,
            "health": "healthz",
            "managed_by": "hmc",
            "anonymous": False,
            "sso": {"accepts": "hm-access/1"},
            # Container paths (spec.md §8). Snapshots lie inside data: HMC mounts the inner one over its parent.
            "storage": {"data": "/data", "snapshots": "/data/backups"},
            # Contract 2.0+ (hmfin#32; 2.2 adds `place` to menu nodes and settings, hmfin sets none): HMC stores the values and the app pulls them; no admin.schema, .config or .users.
            "settings": settings.items(),
            "admin": {"backup": "api/admin/hmc/backup"},
            "ai": {"purposes": list(settings.PURPOSES), "gateway": True,
                   "reads": "finance"},     # HMC's Automatic then takes the model tested on statements (2.37)
            "entities": ["document", "txn", "month", "watch"],
            # The household's months as totals and the bookings behind them (hmfin/views.py):
            # HMCrunchy's finance comparison reads the months through HMC's relay, the phone both.
            "views": "api/hm/views",
            # What a phone keeps whole and works on without a connection (hmfin/carried.py).
            "sync": carried.declaration(),
            # The phone's Scan quick action; it sends one PDF. No hint (hmfin#25,
            # 2026-11-28): a scan is a receipt or a statement as often as a bill, and "the person said
            # it is an invoice" in the prompt turned every one into an invoice; the reader decides.
            "ingest": {"url": "api/hm/ingest", "accepts": [*ACCEPTS, news.MEDIA_TYPE], "hints": HINTS,
                       "max_bytes": MAX_BYTES, "resumable": False,
                       "scan": {"label": f"Scan to {mount.DISPLAY}"}},
            "resolve": "api/hm/resolve",
            "search": "api/hm/search",
            "events": "api/hm/events",
            "badge": "api/hm/badge",
            # This month for HMC's home and lock screens, `private` (hmfin/widgets.py).
            "widgets": "api/hm/widgets",
            # HMC → Apps → HMFin: the accounts, each with what it is for (spec.md §4 Menu, *An app's own nodes*).
            "menu": "api/menu",
            # Documents an outside agent reads in place of a model call (hmfin/readings.py).
            "readings": "api/hm/readings",
        }

    @r.get("/api/version")
    def version(_: str = Depends(person)):
        return {"app": mount.NAME, "version": VERSION}

    def take(sub: str, data: bytes, mime: str, name: str, hint: str | None, via: str):
        """The one way bytes become a document, whether HMC sent them (`ingest`) or a person chose
        the file on the Month page (`ui`): stored once by hash, queued for reading, the reader woken."""
        row, dup = store.add_document(conn, data_dir, sub, data, name, mime, hint, via)
        if loop and not dup:
            loop.wake()
        return row, dup

    # --- routing (spec.md §11) ---------------------------------------------------------------

    @r.post("/api/hm/ingest")
    async def ingest(request: Request, sub: str = Depends(person)):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return JSONResponse({"error": "unsupported", "message": "multipart/form-data only"}, status_code=415)
        if int(request.headers.get("content-length") or 0) > MAX_BYTES + 64 * 1024:
            return JSONResponse({"error": "too_large"}, status_code=413)
        form = await request.form(max_part_size=MAX_BYTES + 1)
        f = form.get("file")
        if f is None or isinstance(f, str):
            raise errors.Invalid("no file")
        data = await f.read()
        if len(data) > MAX_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        hint = form.get("hint") or None
        if hint is not None and hint not in HINTS:
            raise errors.Invalid(f"hint is one of {', '.join(HINTS)}")
        want = form.get("sha256")
        if want and want != hashlib.sha256(data).hexdigest():
            raise errors.Invalid("sha256 does not match the bytes")
        if form.get("into"):
            raise errors.Invalid(f"{mount.NAME} files nothing into an item")
        mime = reader.mime_of(f.content_type, data)
        if mime == news.MEDIA_TYPE:
            # A routed news topic (contract 2.6): a note for the watch list, never a document, a
            # reading or a model call. An equal or older copy of a topic held is the duplicate.
            note, stored = news.file_note(conn, sub, news.parse(data))
            body = {"from": {"app": mount.NAME, "uri": store.uri("watch", note["id"]), "label": note["headline"]},
                    "duplicate": not stored}
            return JSONResponse(body, status_code=201 if stored else 200)
        if mime not in ACCEPTS:
            return JSONResponse({"error": "unsupported", "message": f"{mime or 'no type'} is not accepted"},
                                status_code=415)
        name = str(form.get("filename") or f.filename or "")
        row, dup = take(sub, data, mime, name, hint, "ingest")
        body = {"from": {"app": mount.NAME, "uri": store.uri("document", row["id"]), "label": store.doc_label(row)},
                "duplicate": dup}
        return JSONResponse(body, status_code=200 if dup else 201)

    @r.get("/api/hm/views")
    def views_doc(_: str = Depends(person)):
        return views.doc(conn)

    @r.get("/api/hm/months")
    def months_list(after: str | None = None, limit: int = views.PAGE, _: str = Depends(person)):
        with own() as c:   # never inside a write open on the shared one
            return views.page(c, after, limit)

    @r.get("/api/hm/months/{ym}")
    def months_one(ym: str, _: str = Depends(person)):
        return views.get(conn, ym)

    @r.get("/api/hm/bookings")
    def bookings_list(request: Request, month: str | None = None, way: str | None = None, group: str | None = None,
                      after: str | None = None, limit: int = views.TXN_PAGE, _: str = Depends(person)):
        q = request.query_params   # `from` is no Python name
        return views.txn_page(conn, month, way, group, after, limit, q.get("from"), q.get("to"), account_ids(q.get("accounts")))

    @r.get("/api/hm/bookings/{tid}")
    def bookings_one(tid: str, _: str = Depends(person)):
        return views.txn(conn, tid)

    @r.get("/api/hm/resolve")
    def resolve_get(uri: str = "", _: str = Depends(person)):
        return store.resolve(conn, uri)

    @r.delete("/api/hm/resolve")
    def resolve_delete(uri: str = "", sub: str = Depends(person)):
        kind, id_ = store.parse_uri(uri)
        if kind == "watch":
            news.remove_note(conn, id_)
            return Response(status_code=204)
        if kind != "document":
            return JSONResponse({"error": "forbidden", "message": "a transaction goes with its documents"},
                                status_code=403)
        store.remove_document(conn, data_dir, sub, id_, "ingest")
        return Response(status_code=204)

    @r.get("/api/hm/search")
    def search(q: str = "", limit: int = 20, _: str = Depends(person)):
        if not q.strip():
            raise errors.Invalid("q is empty")
        return {"rows": store.search(conn, q.strip(), max(1, min(limit, 50))), "partial": False}

    @r.get("/api/hm/events")
    def events(after: str | None = None, limit: int = 200, _: str = Depends(governor)):
        return store.events(conn, after, limit)

    @r.get("/api/hm/badge")
    def badge(_: str = Depends(person)):
        return {"items": store.badge(conn)}

    @r.get("/api/hm/widgets")
    def widget_cards(request: Request, _: str = Depends(person)):
        return widgets.cards(conn, web.translate(request))

    @r.get("/api/menu")
    def menu(_: str = Depends(governor)):
        roles = [{"key": "role", "type": "enum", "label": "What it is for", "choices": list(store.ROLES),
                  "help": "Trends shows spending accounts unless a person picks otherwise."}]
        # `short` is one inline field (contract 2.10): the name shown is the field itself
        short = [{"key": "short", "type": "string", "label": "Short name",
                  "help": "On chips, legends and lists. Empty: named by the bank and the last digits."}]
        closed = [{"key": "closed", "type": "date", "label": "Closed on",
                   "help": "No statement is expected after this day. Empty: the account is open."}]
        return {"children": [{
            "id": "accounts", "title": {"en": "Accounts"}, "kind": "resource", "list": "api/menu/accounts",
            "actions": [
                {"id": "short", "label": {"en": "Save short name"}, "method": "POST",
                 "path": "api/menu/accounts/{id}/short", "form": short},
                {"id": "closed", "label": {"en": "Save closing date"}, "method": "POST",
                 "path": "api/menu/accounts/{id}/closed", "form": closed},
                {"id": "role", "label": {"en": "What it is for"}, "method": "POST", "path": "api/menu/accounts/{id}/role",
                 "form": roles},
                {"id": "remove", "label": {"en": "Remove"}, "method": "POST", "path": "api/menu/accounts/{id}/remove",
                 "confirm": {"word": "remove", "label": {"en": "The account holds no booking and no document."}}}]},
            {"id": "securities", "title": {"en": "Shares and ISINs"}, "kind": "resource", "list": "api/menu/securities",
             # Confirm and Save ISIN are one inline field each (contract 2.10): a row offers one of them.
             "actions": [
                 {"id": "confirm", "label": {"en": "Confirm"}, "method": "POST", "path": "api/menu/securities/{id}/isin",
                  "form": [{"key": "isin", "type": "string", "label": "ISIN"}]},
                 {"id": "isin", "label": {"en": "Save ISIN"}, "method": "POST", "path": "api/menu/securities/{id}/isin",
                  "form": [{"key": "isin", "type": "string", "label": "ISIN"}]},
                 {"id": "name", "label": {"en": "Rename"}, "method": "POST", "path": "api/menu/securities/{id}/name",
                  "form": [{"key": "name", "type": "string", "label": "New name"}]},
                 {"id": "remove", "label": {"en": "Remove"}, "method": "POST", "path": "api/menu/securities/{id}/remove",
                  "confirm": {"word": "remove", "label": {"en": "No trade and no statement names this share."}}}]}]}

    @r.get("/api/menu/accounts")
    def menu_accounts(_: str = Depends(governor)):
        """Every account: its bank and owner on the second line, what it is for (guessed until set),
        its bookings. Remove is offered only for one that holds nothing."""
        items, accts = [], store.accounts(conn)
        names = store.short_names(accts)
        for a in accts:
            items.append({
                "id": str(a["id"]), "title": a["name"],
                "note": " · ".join(x for x in (a["institution"], a["holder"]) if x),
                "facts": {"short": names[a["id"]], "role": a["role"] + (" (guessed)" if a["guessed"] else ""), "kind": a["kind"],
                          "closed": a["closed_on"] or "", "iban": a["iban"] or "", "currency": a["currency"],
                          "bookings": str(a["n"]) + (f" ({a['first']} to {a['last']})" if a["n"] else ""),
                          "documents": str(a["docs"])},
                "actions": ["short", "closed", "role"] + ([] if a["n"] or a["docs"] else ["remove"])})
        return {"items": items}

    @r.post("/api/menu/accounts/{aid}/{what}")
    async def menu_account(aid: int, what: str, request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request, empty_ok=True)
        if what == "role":
            store.set_role(conn, aid, str(body.get("role", "")))
        elif what == "short":
            store.set_short(conn, aid, str(body.get("short") or ""))
        elif what == "closed":
            store.set_closed(conn, aid, str(body.get("closed") or ""))
        elif what == "remove":
            store.remove_account(conn, aid)
        else:
            raise HTTPException(404)
        return {"ok": True}

    # --- readings by an agent (spec.md §11 `readings`) ----------------------------------------

    @r.get("/api/hm/readings")
    def readings_list(_: str = Depends(governor)):
        return readings.listing(conn, data_dir)

    @r.get("/api/hm/readings/instructions")
    def readings_how(_: str = Depends(governor)):
        return readings.instructions(conn)

    @r.post("/api/hm/readings/hand")
    async def readings_hand(request: Request, name: str = "", person: str = "", _: str = Depends(governor)):
        """A file handed in by an agent (contract 2.33). Raw bytes, so no form of a foreign page reaches it."""
        if not name.strip() or not person.strip():
            raise errors.Invalid("name and person are needed")
        if int(request.headers.get("content-length") or 0) > MAX_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_BYTES:
                return JSONResponse({"error": "too_large"}, status_code=413)
        if not data:
            raise errors.Invalid("no file")
        mime = reader.mime_of(request.headers.get("content-type"), data)
        if mime not in ACCEPTS:
            return JSONResponse({"error": "unsupported", "message": f"{mime or 'no type'} is not accepted"},
                                status_code=415)
        got = readings.hand(conn, data_dir, person.strip(), data, mime, name.strip())
        if loop and "lease" not in got:
            loop.wake()   # a bank's export is parsed at once
        return JSONResponse(got, status_code=200 if got["duplicate"] else 201)

    @r.post("/api/hm/readings/{did}/{what}")
    def readings_act(did: int, what: str, request: Request, _: str = Depends(governor), body: dict = Body(default={})):
        json_write(request)
        if what == "take":
            got = readings.take(conn, data_dir, did, body)
        elif what == "submit":
            got = readings.submit(conn, data_dir, did, body)
            app.state.prices.wake()
        elif what == "release":
            readings.release(conn, did, body.get("lease"))
            if loop:
                loop.wake()
            got = None
        else:
            raise HTTPException(404)
        log.info("reading %s of document %s by %s", what, did,
                 re.sub(r"[^\w.:@-]", "", request.headers.get("x-hm-actor", ""))[:60] or "unnamed")
        return Response(status_code=204) if got is None else got

    @r.get("/api/menu/securities")
    def menu_securities(_: str = Depends(governor)):
        """Every share known, those waiting for an ISIN first. A model's guess stands in the field to
        be confirmed; Remove is offered only for a share no trade and no statement names."""
        return {"items": [{
            "id": str(s["id"]), "title": s["name"],
            "facts": {"isin": s["isin"] or s["guess"] or "", "currency": s["currency"]},
            **({} if s["isin"] else {"note": "Guessed from the name, please check" if s["guess"] else "Enter its ISIN"}),
            "actions": ["isin" if s["isin"] or not s["guess"] else "confirm", "name"] + ([] if s["used"] else ["remove"])}
            for s in portfolio.securities(conn)]}

    @r.post("/api/menu/securities/{sid}/{what}")
    async def menu_security(sid: int, what: str, request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request, empty_ok=True)
        if what == "isin":
            portfolio.set_isin(conn, sid, str(body.get("isin", "")))
            app.state.prices.wake()   # its exchange price can be looked up from now on
        elif what == "name":
            portfolio.rename(conn, sid, str(body.get("name", "")))
        elif what == "remove":
            portfolio.remove_security(conn, sid)
        else:
            raise HTTPException(404)
        return {"ok": True}

    @r.get("/api/hm/work")
    def work(request: Request, _: str = Depends(person)):
        lang = i18n.pick(request.headers.get("accept-language"))
        return {"work": store.work(conn, i18n.translator(lang))}

    # --- the app's own API, for its screens --------------------------------------------------

    @r.get("/api/documents")
    def documents(state: str | None = None, batch: int | None = None, _: str = Depends(person)):
        return {"documents": store.documents(conn, state, batch)}

    @r.get("/api/documents/{did}")
    def document(did: int, _: str = Depends(person)):
        return store.doc_json(conn, store.document(conn, did))

    @r.get("/api/documents/{did}/file")
    def document_file(did: int, _: str = Depends(person)):
        row = store.document(conn, did)
        # The original as stored; ASCII-only name in the header (hmkit blocks/data.md, latin-1).
        safe = "".join(c if c.isascii() and (c.isalnum() or c in "._-") else "_" for c in row["filename"]) or "document"
        # A statement file is downloaded, never shown: XML on HMC's origin could carry a script.
        # (Not `sandbox` on a PDF: Chrome then refuses to show it.)
        head = {"Content-Disposition": f'inline; filename="{safe}"', "X-Content-Type-Options": "nosniff"}
        if row["mime"] in statements.MIMES:
            head = {"Content-Disposition": f'attachment; filename="{safe}"', "Content-Security-Policy": "sandbox",
                    "X-Content-Type-Options": "nosniff"}
        path = store.files_dir(data_dir) / row["sha256"]
        if not path.exists():   # a document refused as no finance keeps its row, not its bytes
            raise errors.NotFound()
        return FileResponse(path, media_type=row["mime"], headers=head)

    @r.get("/api/documents/{did}/first-page")
    def document_first_page(did: int, _: str = Depends(person)):
        row = store.document(conn, did)
        path = store.files_dir(data_dir) / row["sha256"]
        if row["mime"] not in store.PICTURED or not path.exists():
            raise errors.NotFound()
        try:
            jpeg = reader.first_page(path.read_bytes(), row["mime"])
        except reader.Unreadable:
            raise errors.NotFound() from None
        # A document's bytes never change; the page is reloaded while it is being read.
        return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @r.delete("/api/documents/{did}")
    def document_delete(did: int, sub: str = Depends(person)):
        store.remove_document(conn, data_dir, sub, did, "ui")
        return Response(status_code=204)

    @r.post("/api/proposals/{pid}/accept")
    async def proposal_accept(pid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        body = await _json(request, empty_ok=True)
        return store.accept(conn, sub, pid, body.get("data"))

    @r.post("/api/proposals/{pid}/discard")
    def proposal_discard(pid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        store.discard(conn, sub, pid)
        return {"ok": True}

    @r.post("/api/batches/{batch}/accept")
    def batch_accept(batch: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        return store.accept_batch(conn, sub, batch)

    @r.get("/api/transactions")
    def transactions(q: str = "", account: int | None = None, since: str | None = None,
                     until: str | None = None, limit: int = 200, _: str = Depends(person)):
        return {"transactions": store.transactions(conn, q.strip(), account, since, until, limit)}

    @r.put("/api/transactions/{tid}")
    async def transaction_category(tid: int, request: Request, sub: str = Depends(person)):
        """A correction in passing: this row's category and a counterparty rule for the next ones."""
        json_write(request)
        body = await _json(request)
        return store.set_category(conn, sub, tid, body.get("category"))

    @r.get("/api/rules")
    def rules(_: str = Depends(person)):
        return {"rules": store.rules(conn)}

    @r.put("/api/rules/{rid}")
    async def rule_put(rid: int, request: Request, _: str = Depends(person)):
        json_write(request)
        return store.rule_active(conn, rid, (await _json(request)).get("active"))

    @r.delete("/api/rules/{rid}")
    def rule_delete(rid: int, _: str = Depends(person)):
        store.rule_delete(conn, rid)
        return Response(status_code=204)

    @r.get("/api/plan")
    def plan(_: str = Depends(person)):
        return {"plan": store.plan(conn)}

    @r.put("/api/plan/{pid}")
    async def plan_put(pid: int, request: Request, _: str = Depends(person)):
        json_write(request)
        return store.plan_edit(conn, pid, await _json(request))

    @r.get("/api/months/{ym}")
    def month(ym: str, _: str = Depends(person)):
        return store.month(conn, ym)

    @r.get("/api/series/{name}")
    def series_of(name: str, request: Request, _: str = Depends(person)):
        """docs/architecture.md, "Interfaces": one chart series, behind the person's own sign-in. A `group`
        line also carries the group's name in the reader's language."""
        q = request.query_params
        try:
            account = int(q["account"]) if q.get("account") else None
        except ValueError:
            raise errors.Invalid("account is a number") from None
        got = series.get(conn, name, q.get("from"), q.get("to"), account, q.get("category"), q.get("tag"),
                         budget.today(), account_ids(q.get("accounts")))
        if name == "group":
            t, names = i18n.translator(i18n.pick(request.headers.get("accept-language"))), dict(store.plugin(conn).GROUPS)
            for line in got["lines"]:
                line["name"] = store.named(t, "group", line["key"], names.get(line["key"], line["key"]))
        if name in ("balance", "value"):   # the chips' names, for a client's legend
            short = store.short_names(store.accounts(conn))
            for line in got["lines"]:
                line["name"] = short[line["account"]]
        return JSONResponse(got, headers={"Vary": "Accept-Language"})

    @r.get("/api/trends/accounts")
    def trends_accounts(sub: str = Depends(person)):
        """The accounts Trends offers, and which of them this person shows."""
        return {"accounts": store.trends_accounts(conn, sub), "since": store.first_year(conn, budget.today())}

    @r.put("/api/trends/accounts/{aid}")
    async def trends_account_put(aid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        store.show_account(conn, sub, aid, (await _json(request)).get("shown"))
        return next(a for a in store.trends_accounts(conn, sub) if a["id"] == aid)

    @r.get("/api/trends/completeness")
    def trends_completeness(_: str = Depends(person)):
        """The Data completeness fold: per account each month "ok" or "gap", and how many are missing."""
        rows = store.completeness(conn, store.accounts(conn), budget.today())
        return {"accounts": rows, "missing": store.months_missing(rows)}

    @r.get("/api/invest/accounts")
    def invest_accounts(sub: str = Depends(person)):
        """The accounts Investments offers, and which of them this person counts there."""
        return {"accounts": store.invest_chips(conn, sub), "since": store.first_year(conn, budget.today())}

    @r.put("/api/invest/accounts/{aid}")
    async def invest_account_put(aid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        store.show_invest(conn, sub, aid, (await _json(request)).get("shown"))
        return next(a for a in store.invest_chips(conn, sub) if a["id"] == aid)

    @r.get("/api/loans")
    def loans_list(_: str = Depends(person)):
        return {"loans": loans.all_loans(conn)}

    @r.post("/api/loans", status_code=201)
    async def loans_add(request: Request, sub: str = Depends(person)):
        json_write(request)
        return loans.add(conn, await _json(request), sub)

    @r.get("/api/loans/{lid}")
    def loans_get(lid: int, _: str = Depends(person)):
        return loans.get(conn, lid)

    @r.post("/api/loans/{lid}/extras")
    async def loans_extra(lid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        return loans.add_extra(conn, lid, await _json(request), sub)

    @r.delete("/api/loans/{lid}")
    def loans_remove(lid: int, _: str = Depends(person)):
        loans.remove(conn, lid)
        return Response(status_code=204)

    @r.get("/api/portfolio")
    def portfolio_get(request: Request, _: str = Depends(person)):
        """What Investments shows below its chart; `accounts` narrows it to the pressed chips."""
        only = account_ids(request.query_params.get("accounts"))
        return {**portfolio.summary(conn, budget.today(), only), "awards": portfolio.awards(conn, only),
                "statements": portfolio.statements(conn, only)}

    @r.get("/api/portfolio/trades")
    def portfolio_trades(request: Request, isin: str = "", _: str = Depends(person)):
        return {"trades": portfolio.trades(conn, isin or None, account_ids(request.query_params.get("accounts")))}

    @r.get("/api/portfolio/securities")
    def portfolio_securities(_: str = Depends(person)):
        """Every share known, to pick one a price is typed for."""
        return {"securities": [dict(s) for s in conn.execute("SELECT id, isin, name, currency FROM security ORDER BY name")]}

    @r.post("/api/portfolio/trades", status_code=201)
    async def portfolio_trade_add(request: Request, sub: str = Depends(person)):
        json_write(request)
        return portfolio.typed_trade(conn, await _json(request), sub)

    @r.delete("/api/portfolio/trades/{tid}")
    def portfolio_trade_remove(tid: int, _: str = Depends(person)):
        portfolio.remove_trade(conn, tid)
        return Response(status_code=204)

    @r.post("/api/portfolio/prices", status_code=201)
    async def portfolio_price_add(request: Request, _: str = Depends(person)):
        json_write(request)
        return portfolio.typed_price(conn, await _json(request))

    @r.get("/api/portfolio/prices/fetch")
    def portfolio_fetch_state(_: str = Depends(person)):
        return {"running": fetcher.running, "last": fetcher.last}

    @r.post("/api/portfolio/prices/fetch", status_code=202)
    def portfolio_fetch(_: str = Depends(person)):
        """hmfin#2: fetch exchange prices now; the report arrives on the GET."""
        fetcher.wake()
        return {"running": True, "last": fetcher.last}

    @r.get("/api/tax/{year}")
    def tax_year(year: str, _: str = Depends(person)):
        return tax.year(conn, year)

    @r.get("/api/tax/{year}/csv")
    def tax_csv(year: str, _: str = Depends(person)):
        body = tax.csv_text(conn, year)
        return Response(body, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{mount.NAME}-tax-{int(year)}.csv"'})

    @r.put("/api/tax/items")
    async def tax_item(request: Request, sub: str = Depends(person)):
        """Put a transaction or a document into a return section, or (`on`: false) take it out."""
        json_write(request)
        body = await _json(request)
        try:
            item = int(body.get("id"))
        except (TypeError, ValueError):
            raise errors.Invalid("id is a number") from None
        with db.tx(conn):
            tax.set_tag(conn, sub, body.get("kind") or "", item, body.get("section") or "", body.get("on", True) is not False)
        return Response(status_code=204)

    @r.get("/api/attention")
    def attention(request: Request, _: str = Depends(person)):
        """`badge`, with the words for each item in the reader's language, and the page it is about: `url`
        is under this app, or starts with `/` for a page of HMC's, or is null."""
        t = i18n.translator(i18n.pick(request.headers.get("accept-language")))
        return JSONResponse({"items": [{**it, "url": store.attention_url(conn, it["id"])} for it in store.attention(conn, None, t)]},
                            headers={"Vary": "Accept-Language"})

    @r.get("/api/accounts")
    def fin_accounts(_: str = Depends(person)):
        return {"accounts": store.accounts_list(conn)}

    @r.get("/api/reminders")
    def reminders(all: bool = False, _: str = Depends(person)):
        return {"reminders": store.reminders(conn, open_only=not all)}

    @r.post("/api/reminders/{rid}/done")
    def reminder_done(rid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        store.reminder_done(conn, sub, rid)
        return {"ok": True}

    @r.get("/api/categories")
    def categories(_: str = Depends(person)):
        return {"categories": [dict(c) for c in conn.execute(
                    "SELECT slug, name, parent, source, COALESCE(grp, 'other') AS \"group\" FROM category ORDER BY slug")],
                "groups": [{"slug": g, "name": n} for g, n in store.plugin(conn).GROUPS],
                "tags": [dict(t) for t in conn.execute("SELECT slug, name, source FROM tag ORDER BY slug")]}

    # --- admin.backup (spec.md §8) -----------------------------------------------------------
    # HMC POSTs, then runs zerobyte over /data, in that order. No restore route by design: HMC puts
    # the directory back before the first start.

    @r.get("/api/admin/hmc/backup")
    def backup_list(_: str = Depends(backup_caller)):
        return {"keep": snapshots.keep(), "snapshots": snapshots.listing(data_dir)}

    @r.post("/api/admin/hmc/backup", status_code=201)
    def backup_take(request: Request, sub: str = Depends(backup_caller)):
        """201 only once the file is complete on disk (written aside, fsynced, renamed): HMC starts
        zerobyte on this response."""
        json_write(request)
        try:
            return snapshots.create(data_dir, "hmc" if sub == sso.GOVERNOR_SUB else "admin")
        except snapshots.Busy as e:
            raise errors.Conflict(str(e))
        except (OSError, sqlite3.Error):
            return JSONResponse({"error": "snapshot_failed", "message": "the snapshot could not be written"},
                                status_code=500)

    @r.get("/api/admin/hmc/backup/{snap_id}")
    def backup_get(snap_id: str, _: str = Depends(backup_caller)):
        path = snapshots.path_of(data_dir, snap_id)
        if path is None:
            raise errors.NotFound()
        return FileResponse(path, filename=snap_id, media_type="application/octet-stream")

    sync.routes(r, person, own, data_dir, json_write, loop.wake if loop else lambda: None)

    def caller(request: Request) -> str | None:
        try:
            return person(request)
        except (SignedOut, NoGrant, HTTPException):
            return None

    app.add_middleware(idempotency.Idempotency, base=base, own=own, person=caller)
    web.routes(r, base, person, take)
    app.include_router(r, prefix=base)
    app.mount(f"{base}/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    web.headers(app)
    return app


async def _json(request: Request, empty_ok: bool = False) -> dict:
    raw = await request.body()
    if not raw and empty_ok:
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        raise errors.Invalid("the body must be JSON")
    if not isinstance(body, dict):
        raise errors.Invalid("the body must be a JSON object")
    return body
