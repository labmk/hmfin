"""The `month` and `txn` entities (contract §13 views): the household's months as the Month page
shows them, for a generic client and for HMCrunchy's finance comparison, and the bookings behind
a month's totals for the phone's month detail.

**A month is its totals**: money in, out, left, out per budget group, and what the accounts,
depots and loans add up to at its end.

**A booking is a row of those totals.** `txn` lists exactly the bookings `budget.month` adds up:
every status, money in when the amount is above zero, a booking's group its category's (`other`
without one or with a group the plugin does not know). So the items of `?month=&way=&group=`
sum to the month's field of that way and group. The operator lifted the aggregates-only boundary
for the native month detail; the rows are read behind the person's own HMFin access, as Search is.

**The household's month, not one per account.** The plan proposed one entity per account; the
Month page, which a view must match (§13 `layouts`), is the household's, and groups come from the
jurisdiction plugin, a fixed list, so the fields are the same for every person and every month.

Amounts are euros with two decimals: the Month page is in euro, and a client draws a `number`
as it is. Net worth counts EUR only and is null for a month with no anchored balance.
"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

from . import budget, errors, i18n, reader, series, settings, store
from .jurisdictions import get as plugin_of

PATH, PAGE = "api/hm/months", 24
TXN, TXN_PAGE = "api/hm/bookings", 50
DOCUMENTS, WATCH = "api/hm/documents", "api/hm/watch"
DOC_KINDS = ("statement", "invoice", "contract", "payslip", "tax_notice", "broker_statement", "other")
DOC_STATES = ("waiting", "reading", "proposed", "accepted", "discarded", "failed")
DELETE = {"en": "Delete", "de": "Löschen", "ru": "Удалить"}
NET = ("accounts", "depots", "loans", "net")


def _groups() -> list[tuple[str, str]]:
    return [(g, n) for g, n in plugin_of(settings.value(settings.JURISDICTION)).GROUPS if g != "income"]


def doc(conn: sqlite3.Connection) -> dict:
    fields = [
        {"key": "title", "type": "text", "role": "title", "label": {"en": "Month", "ru": "Месяц"}},
        {"key": "month", "type": "date", "role": "date", "label": {"en": "From", "ru": "С"}},
        {"key": "left", "type": "number", "role": "subtitle", "label": {"en": "Left, €", "ru": "Остаток, €"}},
        {"key": "in", "type": "number", "label": {"en": "In, €", "ru": "Приход, €"}},
        {"key": "out", "type": "number", "label": {"en": "Out, €", "ru": "Расход, €"}},
        *({"key": f"out_{g}", "type": "number", "label": {"en": f"Out: {n}, €"}} for g, n in _groups()),
        *({"key": f"{k}_end", "type": "number", "label": {"en": f"{k.capitalize()} at month end, €"}} for k in NET),
    ]
    return {"schema": "hm-views/1", "entities": [{
        "kind": "month", "title": {"en": "Months", "ru": "Месяцы"}, "icon": "calendar",
        "list": {"path": PATH, "page": "cursor"}, "detail": {"path": PATH + "/{id}"},
        "fields": fields, "layouts": ["list"]}, _txn_entity(conn), _document_entity(), _watch_entity()]}


def _labels(key: str) -> dict[str, str]:
    return {language: table[key] for language, table in i18n.tables().items() if key in table}


def _category_input(conn: sqlite3.Connection) -> dict:
    by_name = categories(conn)
    labels = _labels("fact.category")
    choice_labels = {}
    for name, slug in by_name.items():
        names = _labels(f"cat.{slug}")
        if names.get("en") == name:
            choice_labels[name] = names
    return {"key": "category", "type": "enum", "label": labels["en"], "labels": labels,
            "choices": list(by_name), "choices_texts": choice_labels}


def _txn_entity(conn: sqlite3.Connection) -> dict:
    groups = [g for g, _ in plugin_of(settings.value(settings.JURISDICTION)).GROUPS]
    return {
        "kind": "txn", "title": {"en": "Bookings", "de": "Buchungen", "ru": "Операции"}, "icon": "list",
        "list": {"path": TXN, "page": "cursor", "filters": [{"key": "month"}, {"key": "way"}, {"key": "group"}]},
        "detail": {"path": TXN + "/{id}"}, "fields": [
            {"key": "title", "type": "text", "role": "title", "label": {"en": "Booking", "de": "Buchung", "ru": "Операция"}},
            {"key": "purpose", "type": "text", "role": "subtitle", "label": {"en": "Purpose", "de": "Zweck", "ru": "Назначение"}},
            {"key": "date", "type": "date", "role": "date", "label": {"en": "Booked", "de": "Gebucht", "ru": "Дата"}},
            {"key": "amount", "type": "number", "label": {"en": "Amount", "de": "Betrag", "ru": "Сумма"}},
            {"key": "currency", "type": "text", "label": {"en": "Currency", "de": "Währung", "ru": "Валюта"}},
            {"key": "account", "type": "text", "label": {"en": "Account", "de": "Konto", "ru": "Счёт"}},
            {"key": "category", "type": "text", "label": {"en": "Category", "de": "Kategorie", "ru": "Категория"}},
            {"key": "group", "type": "enum", "choices": groups, "label": {"en": "Group", "de": "Gruppe", "ru": "Группа"}},
            {"key": "way", "type": "enum", "choices": ["in", "out"], "label": {"en": "Way", "de": "Richtung", "ru": "Направление"}},
            {"key": "status", "type": "text", "label": {"en": "Status", "de": "Status", "ru": "Статус"}},
            {"key": "month", "type": "ref", "of": "month", "label": {"en": "Month", "de": "Monat", "ru": "Месяц"}}],
        "layouts": ["list"],
        # The names, not the slugs: the client prefills the form from the item's `category`.
        "actions": [{"id": "category", "method": "PATCH", "path": "api/hm/items/txn/{id}",
                     "label": {"en": "Change category", "de": "Kategorie ändern", "ru": "Сменить категорию"},
                     "form": [_category_input(conn)]}]}


def categories(conn: sqlite3.Connection) -> dict[str, str]:
    """`{name: slug}`, the names in order; of two categories with one name the older one."""
    out: dict[str, str] = {}
    for r in conn.execute("SELECT slug, name FROM category ORDER BY name, id"):
        out.setdefault(r["name"], r["slug"])
    return out


def _document_entity() -> dict:
    file_labels = _labels("fact.file")
    return {
        "kind": "document", "title": {"en": "Documents", "de": "Dokumente", "ru": "Документы"}, "icon": "document",
        "list": {"path": DOCUMENTS, "page": "cursor", "filters": [{"key": "state"}, {"key": "type"}]},
        "detail": {"path": DOCUMENTS + "/{id}"}, "fields": [
            {"key": "title", "type": "text", "role": "title", "label": {"en": "Document", "de": "Dokument", "ru": "Документ"}},
            {"key": "type", "type": "enum", "choices": list(DOC_KINDS), "role": "subtitle", "label": {"en": "Kind", "de": "Art", "ru": "Вид"}},
            {"key": "date", "type": "date", "role": "date", "label": {"en": "Date", "de": "Datum", "ru": "Дата"}},
            {"key": "state", "type": "enum", "choices": list(DOC_STATES), "label": {"en": "State", "de": "Stand", "ru": "Состояние"}},
            {"key": "problem", "type": "text", "label": {"en": "Problem", "de": "Problem", "ru": "Проблема"}},
            {"key": "counterparty", "type": "text", "label": {"en": "From", "de": "Von", "ru": "От"}},
            {"key": "amount", "type": "number", "label": {"en": "Amount", "de": "Betrag", "ru": "Сумма"}},
            {"key": "currency", "type": "text", "label": {"en": "Currency", "de": "Währung", "ru": "Валюта"}},
            {"key": "account", "type": "text", "label": {"en": "Account", "de": "Konto", "ru": "Счёт"}},
            {"key": "category", "type": "text", "label": {"en": "Category", "de": "Kategorie", "ru": "Категория"}},
            {"key": "from", "type": "date", "label": {"en": "Period from", "de": "Zeitraum von", "ru": "Период с"}},
            {"key": "to", "type": "date", "label": {"en": "Period to", "de": "Zeitraum bis", "ru": "Период по"}},
            {"key": "due", "type": "date", "label": {"en": "Due", "de": "Fällig", "ru": "Срок"}},
            {"key": "added", "type": "datetime", "label": {"en": "Added", "de": "Hinzugefügt", "ru": "Добавлен"}},
            {"key": "file", "type": "file", "label": {"en": "Original", "de": "Original", "ru": "Оригинал"}}],
        "layouts": ["list"],
        "actions": [
            {"id": "new", "method": "POST", "path": "api/hm/items/document",
             "label": {"en": "New document", "de": "Neues Dokument", "ru": "Новый документ"},
             "form": [{"key": "file", "type": "file", "label": file_labels["en"], "labels": file_labels,
                       "accepts": list(reader.ACCEPTS), "max_bytes": reader.MAX_BYTES}]},
            {"id": "delete", "method": "DELETE", "path": "api/hm/items/document/{id}", "label": DELETE}]}


def _watch_entity() -> dict:
    return {
        "kind": "watch", "title": {"en": "Watch", "de": "Beobachtet", "ru": "На заметку"}, "icon": "news",
        "list": {"path": WATCH, "page": "cursor"}, "detail": {"path": WATCH + "/{id}"}, "fields": [
            {"key": "title", "type": "text", "role": "title", "label": {"en": "Headline", "de": "Überschrift", "ru": "Заголовок"}},
            {"key": "published", "type": "datetime", "role": "date", "label": {"en": "Published", "de": "Veröffentlicht", "ru": "Опубликовано"}},
            {"key": "summary", "type": "text", "label": {"en": "Summary", "de": "Zusammenfassung", "ru": "Кратко"}},
            {"key": "machine", "type": "bool", "label": {"en": "Written by a model", "de": "Von einem Modell verfasst", "ru": "Написано моделью"}},
            {"key": "sources", "type": "uri", "many": True, "label": {"en": "Sources", "de": "Quellen", "ru": "Источники"}},
            {"key": "topic", "type": "uri", "label": {"en": "Topic", "de": "Thema", "ru": "Тема"}}],
        "layouts": ["list"],
        "actions": [{"id": "delete", "method": "DELETE", "path": "api/hm/items/watch/{id}", "label": DELETE}]}


_months: dict[str, tuple[tuple, list[dict]]] = {}   # by database file


def _euro(cents: int | None) -> float | None:
    return None if cents is None else round(cents / 100, 2)


def _span(conn: sqlite3.Connection, today: dt.date) -> list[str]:
    """Every month from the first booking to this one, newest first."""
    first = conn.execute("SELECT MIN(booking_date) FROM txn").fetchone()[0]
    return list(reversed(series.months(first or today.isoformat(), today.isoformat())))


def item(conn: sqlite3.Connection, ym: str, today: dt.date | None = None, net: dict | None = None) -> dict:
    today = today or budget.today()
    m = budget.month(conn, ym, settings.value(settings.JURISDICTION), today)
    a = m["actual"]
    out = {"id": ym, "title": ym, "month": ym + "-01",
           "in": _euro(a["in"]), "out": _euro(a["out"]), "left": _euro(a["left"])}
    for g in m["groups"]:
        if g["group"] != "income":
            out[f"out_{g['group']}"] = _euro(g["actual"]["out"])
    net = net if net is not None else _net(conn, ym, ym)
    for k in NET:
        out[f"{k}_end"] = _euro(net.get((ym, k)))
    return out


def _net(conn: sqlite3.Connection, lo: str, hi: str) -> dict:
    """`{(month, part): cents}` in EUR, from series.networth over the months asked."""
    lines = series.networth(conn, lo + "-01", series._bound(hi, True))
    return {(ym, ln["key"]): v for ln in lines if ln["currency"] == "EUR" for ym, v in ln["points"]}


def page(conn: sqlite3.Connection, after: str | None, limit: int, today: dt.date | None = None) -> dict:
    today = today or budget.today()
    span = _span(conn, today)
    start = span.index(after) + 1 if after in span else 0
    if after and after not in span:
        raise errors.Invalid("after is not a month of this list")
    chunk = span[start:start + max(1, min(limit, 100))]
    held = {m["id"]: m for m in months(conn, today)}
    return {"items": [held[ym] for ym in chunk if ym in held], "next": chunk[-1] if start + len(chunk) < len(span) else None}


def months(conn: sqlite3.Connection, today: dt.date) -> list[dict]:
    """Every month of the list at once, newest first. Kept in memory until a write to a table they read
    (carried.MONTH_READS), another day or another jurisdiction."""
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    # Counted before the sums are read: a write in between leaves an old count, so they are made again.
    key = (conn.execute("SELECT n FROM month_moves").fetchone()[0], today, settings.value(settings.JURISDICTION))
    held = _months.get(path)
    if held and held[0] == key:
        return held[1]
    span = _span(conn, today)
    net = _net(conn, span[-1], span[0])
    out = [item(conn, ym, today, net) for ym in span]
    if not conn.in_transaction:   # a count that is rolled back would name other rows the next time
        _months[path] = (key, out)
    return out


def get(conn: sqlite3.Connection, ym: str) -> dict:
    if not store._MONTH.match(ym or ""):
        raise errors.NotFound()
    return item(conn, ym)


_TXN_SQL = ("SELECT t.*, c.name AS cat_name, c.grp AS grp FROM txn t LEFT JOIN category c ON c.slug = t.category")


def _txn_item(r, groups: set[str], labels: dict) -> dict:
    g = r["grp"] if r["grp"] in groups else "other"
    return {"id": str(r["id"]), "title": r["counterparty"] or r["purpose"] or r["reference"] or "Booking",
            "purpose": r["purpose"] if r["counterparty"] else r["reference"], "date": r["booking_date"],
            "amount": _euro(r["amount_cents"]), "currency": r["currency"], "account": labels.get(r["account_id"]),
            "category": r["cat_name"] or r["category"], "group": g, "way": "in" if r["amount_cents"] > 0 else "out",
            "status": r["status"], "month": r["booking_date"][:7]}


def _context(conn: sqlite3.Connection) -> tuple[set[str], dict]:
    groups = {g for g, _ in plugin_of(settings.value(settings.JURISDICTION)).GROUPS}
    return groups, store.account_labels(conn)


def txn_page(conn: sqlite3.Connection, month: str | None, way: str | None, group: str | None,
             after: str | None, limit: int, frm: str | None = None, to: str | None = None,
             accounts: frozenset | None = None) -> dict:
    """Bookings newest first, narrowed by the month, way and group filters; `after` is the last id seen.
    `frm`, `to` (months, both included) and `accounts` are what a bar or a group on Trends covers: with
    one of them only booked money counts, as on the chart, and with a way or a group what counts as in or out."""
    groups, labels = _context(conn)
    if month is not None and not store._MONTH.match(month):
        raise errors.NotFound()
    if way is not None and way not in ("in", "out"):
        raise errors.Invalid("way is in or out")
    if group is not None and group not in groups:
        raise errors.Invalid("group is not a budget group")
    sql, args = _TXN_SQL + " WHERE 1", []
    if month:
        start = dt.date.fromisoformat(month + "-01")
        sql += " AND t.booking_date >= ? AND t.booking_date < ?"
        args += [start.isoformat(), budget.add_months(start, 1).isoformat()]
    if frm is not None or to is not None or accounts is not None:
        sql += " AND t.status = 'booked'"
    for v, op in ((frm, ">="), (to, "<=")):
        if v is not None:
            if not store._MONTH.match(v):
                raise errors.Invalid("from and to are months, YYYY-MM")
            sql += f" AND t.booking_date {op} ?"
            args.append(series._bound(v, op == "<="))
    if frm and to and frm > to:
        raise errors.Invalid("from is after to")
    if accounts is not None:
        sql += f" AND t.account_id IN ({','.join('?' * len(accounts)) or 'NULL'})"
        args += sorted(accounts)
    if way or group:
        sql += budget.COUNTED
    if way:
        sql += " AND t.amount_cents > 0" if way == "in" else " AND t.amount_cents <= 0"
    if group == "other":
        sql += f" AND (c.grp IS NULL OR c.grp NOT IN ({','.join('?' * len(groups))}) OR c.grp = 'other')"
        args += sorted(groups)
    elif group:
        sql += " AND c.grp = ?"
        args.append(group)
    if after is not None:
        at = conn.execute("SELECT booking_date FROM txn WHERE id = ?", (int(after),)).fetchone() if after.isdigit() else None
        if at is None:
            raise errors.Invalid("after is not a cursor of this list")
        sql += " AND (t.booking_date < ? OR (t.booking_date = ? AND t.id < ?))"
        args += [at[0], at[0], int(after)]
    n = max(1, min(limit, 100))
    rows = conn.execute(sql + " ORDER BY t.booking_date DESC, t.id DESC LIMIT ?", (*args, n + 1)).fetchall()
    items = [_txn_item(r, groups, labels) for r in rows[:n]]
    return {"items": items, "next": items[-1]["id"] if len(rows) > n else None}


def txn(conn: sqlite3.Connection, tid: str) -> dict:
    r = conn.execute(_TXN_SQL + " WHERE t.id = ?", (int(tid),)).fetchone() if tid.isdigit() else None
    if r is None:
        raise errors.NotFound()
    return _txn_item(r, *_context(conn))


# --- documents and watch notes: what the carried copy holds beside them (carried.py) ---------------

def _utc(at: int) -> str:
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _document_item(r, data_dir: Path, names: dict, labels: dict) -> dict:
    held = (store.files_dir(data_dir) / r["sha256"]).exists()   # store.refuse deletes a file about no money
    account = labels.get(r["account_id"])
    return {"id": str(r["id"]), "title": store.doc_label(r, account=account), "type": r["kind"], "date": r["doc_date"] or r["period_to"],
            "state": r["state"], "problem": r["error"], "counterparty": r["counterparty"],
            "amount": _euro(r["amount_cents"]), "currency": r["currency"], "account": account,
            "category": names.get(r["category"], r["category"]), "from": r["period_from"], "to": r["period_to"],
            "due": r["due_on"], "added": _utc(r["added_at"]),
            "file": {"path": f"api/documents/{r['id']}/file", "mime": r["mime"], "bytes": r["size"],
                     "name": r["filename"].replace("/", "_")} if held else None}


def _watch_item(r) -> dict:
    return {"id": str(r["id"]), "title": r["headline"], "published": _utc(r["published"]), "summary": r["summary"],
            "machine": bool(r["machine_written"]), "sources": [s["url"] for s in json.loads(r["sources"])],
            "topic": r["topic"]}


def _documents(conn: sqlite3.Connection, data_dir: Path, rows) -> list[dict]:
    names = dict(conn.execute("SELECT slug, name FROM category").fetchall())
    labels = store.account_labels(conn)
    return [_document_item(r, data_dir, names, labels) for r in rows]


def document_page(conn: sqlite3.Connection, data_dir: Path, state: str | None, kind: str | None, after: str | None,
                  limit: int) -> dict:
    """Documents, the latest added first, narrowed by state and kind; `after` is the last id seen."""
    sql, args = "SELECT * FROM document WHERE 1", []
    for col, v, known in (("state", state, DOC_STATES), ("kind", kind, DOC_KINDS)):
        if v is not None and v not in known:
            raise errors.Invalid(f"{col} is one of {', '.join(known)}")
        if v is not None:
            sql += f" AND {col} = ?"
            args.append(v)
    if after is not None:
        if not (after.isascii() and after.isdigit()):
            raise errors.Invalid("after is not a cursor of this list")
        sql += " AND id < ?"
        args.append(int(after))
    n = max(1, min(limit, 100))
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, n + 1)).fetchall()
    items = _documents(conn, data_dir, rows[:n])
    return {"items": items, "next": items[-1]["id"] if len(rows) > n else None}


def watch_page(conn: sqlite3.Connection, after: str | None, limit: int) -> dict:
    """The watch list, newest first."""
    sql, args = "SELECT * FROM watch_note", []
    if after is not None:
        at = after.split(".")
        if len(at) != 2 or not all(x.isascii() and x.isdigit() for x in at):
            raise errors.Invalid("after is not a cursor of this list")
        sql += " WHERE (published, id) < (?, ?)"
        args += [int(x) for x in at]
    n = max(1, min(limit, 100))
    rows = conn.execute(sql + " ORDER BY published DESC, id DESC LIMIT ?", (*args, n + 1)).fetchall()
    return {"items": [_watch_item(r) for r in rows[:n]],
            "next": f"{rows[n - 1]['published']}.{rows[n - 1]['id']}" if len(rows) > n else None}


def some(conn: sqlite3.Connection, data_dir: Path, kind: str, ids: list[str]) -> list[dict]:
    """The items of one kind by id, those that exist, each as its detail path answers it."""
    if kind == "month":
        ids = sorted(i for i in ids if store._MONTH.match(i))
        held = {m["id"]: m for m in months(conn, budget.today())} if ids else {}
        return [held.get(ym) or item(conn, ym) for ym in ids]
    want = [int(i) for i in ids if i.isascii() and i.isdigit() and len(i) < 19 and str(int(i)) == i]
    marks = ",".join("?" * len(want))
    if kind == "txn":
        ctx = _context(conn)
        return [_txn_item(r, *ctx) for r in conn.execute(f"{_TXN_SQL} WHERE t.id IN ({marks})", want)]
    if kind == "document":
        return _documents(conn, data_dir, conn.execute(f"SELECT * FROM document WHERE id IN ({marks})", want).fetchall())
    return [_watch_item(r) for r in conn.execute(f"SELECT * FROM watch_note WHERE id IN ({marks})", want)]
