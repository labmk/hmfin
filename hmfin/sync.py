"""The routes of the carried copy: the walk, the staged files, the two lists only a native client
reads, and the actions its outbox sends (carried.py, stage.py, idempotency.py).

Each runs on a connection of its own (`own`): a walk must not read inside a write another request has
open on the shared one.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from . import carried, errors, news, reader, stage, store, views


def routes(r: APIRouter, person, own, data_dir, json_write, wake) -> None:

    @r.get("/api/hm/sync")
    def walk(since: str | None = None, after: str | None = None, limit: str = "200", _: str = Depends(person)):
        with own() as conn:
            status, body = carried.walk(conn, data_dir, since, after, limit)
        return JSONResponse(body, status_code=status)

    # --- the lists ---------------------------------------------------------------------------

    @r.get("/api/hm/documents")
    def documents(state: str | None = None, type: str | None = None, after: str | None = None,
                  limit: int = views.TXN_PAGE, _: str = Depends(person)):
        with own() as conn:
            return views.document_page(conn, data_dir, state, type, after, limit)

    @r.get("/api/hm/watch")
    def watch(after: str | None = None, limit: int = views.TXN_PAGE, _: str = Depends(person)):
        with own() as conn:
            return views.watch_page(conn, after, limit)

    def one(kind: str, id_: str) -> dict:
        with own() as conn:
            found = views.some(conn, data_dir, kind, [id_])
        if not found:
            raise errors.NotFound()
        return found[0]

    @r.get("/api/hm/documents/{did}")
    def document_one(did: str, _: str = Depends(person)):
        return one("document", did)

    @r.get("/api/hm/watch/{nid}")
    def watch_one(nid: str, _: str = Depends(person)):
        return one("watch", nid)

    # --- staged files ------------------------------------------------------------------------

    @r.put("/api/hm/stage/{uid}")
    async def stage_put(uid: str, request: Request, sub: str = Depends(person)):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return JSONResponse({"error": "multipart/form-data only"}, status_code=415)
        if int(request.headers.get("content-length") or 0) > reader.MAX_BYTES + 64 * 1024:
            return JSONResponse({"error": "too_large"}, status_code=413)
        form = await request.form(max_part_size=reader.MAX_BYTES + 1)
        f = form.get("file")
        if f is None or isinstance(f, str):
            raise errors.Invalid("no file")
        data = await f.read()
        if len(data) > reader.MAX_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        with own() as conn:
            status, body = stage.put(conn, data_dir, sub, uid, data, form.get("sha256"),
                                     reader.mime_of(f.content_type, data),
                                     str(form.get("filename") or f.filename or "document"))
        return JSONResponse(body, status_code=status)

    @r.get("/api/hm/stage/{uid}")
    def stage_get(uid: str, sub: str = Depends(person)):
        with own() as conn:
            status, body = stage.get(conn, sub, uid)
        return JSONResponse(body, status_code=status)

    @r.delete("/api/hm/stage/{uid}")
    def stage_delete(uid: str, sub: str = Depends(person)):
        with own() as conn:
            status, body = stage.delete(conn, data_dir, sub, uid)
        return Response(status_code=204) if body is None else JSONResponse(body, status_code=status)

    # --- the actions -------------------------------------------------------------------------

    async def form(request: Request, key: str):
        """The one key each form has."""
        json_write(request)
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) != {key}:
            raise errors.Invalid(f"a JSON object with {key}")
        return body[key]

    @r.post("/api/hm/items/document")
    async def document_new(request: Request, sub: str = Depends(person)):
        """New document: the staged file becomes a document in the write that marks the stage attached.
        The same bytes again are the document already held, as on every other way in."""
        uid = await form(request, "file")
        with own() as conn:
            status, row, data = stage.take(conn, data_dir, sub, uid, reader.ACCEPTS, reader.MAX_BYTES)
            if data is None:
                return JSONResponse(row, status_code=status)
            doc, dup = store.add_document(conn, data_dir, sub, data, row["name"], row["mime"], None, "ui",
                                          lambda uri: stage.attach(conn, row, uri))
            stage.release(data_dir, row)
            item = views.some(conn, data_dir, "document", [str(doc["id"])])[0]
            head = carried.etag(conn, "document", doc["id"])
        if not dup:
            wake()
        return JSONResponse(item, status_code=201, headers={**head, "Location": store.uri("document", doc["id"])})

    @r.patch("/api/hm/items/txn/{tid}")
    async def txn_category(tid: str, request: Request, sub: str = Depends(person)):
        """Change category: the correction in passing of the Search page, rule included."""
        name = await form(request, "category")
        with own() as conn:
            refused = carried.guard(conn, data_dir, request.headers.get("if-match"), "txn", tid)
            if refused is not None:
                return refused
            store.set_category(conn, sub, int(tid), views.categories(conn).get(name) if isinstance(name, str) else None)
            return JSONResponse(views.some(conn, data_dir, "txn", [tid])[0], headers=carried.etag(conn, "txn", tid))

    def remove(request: Request, kind: str, id_: str, act) -> Response:
        with own() as conn:
            refused = carried.guard(conn, data_dir, request.headers.get("if-match"), kind, id_)
            if refused is not None:
                return refused
            act(conn)
            return Response(status_code=204, headers=carried.etag(conn, kind, id_))

    @r.delete("/api/hm/items/document/{did}")
    def document_delete(did: str, request: Request, sub: str = Depends(person)):
        return remove(request, "document", did, lambda c: store.remove_document(c, data_dir, sub, int(did), "ui"))

    @r.delete("/api/hm/items/watch/{nid}")
    def watch_delete(nid: str, request: Request, _: str = Depends(person)):
        return remove(request, "watch", nid, lambda c: news.remove_note(c, int(nid)))
