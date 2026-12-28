"""Tax return preparation (hmfin#1): the year's tagged items, per section of the return.

A section (jurisdictions/<code>.py `SECTIONS`) is fed by one tax tag. Its lines are the
transactions and the documents carrying that tag in the year, each linked to the document it came
from; its figure is their sum in the section's direction, and where the law derives an amount from
it (the §35a credit) that amount too. hmfin prepares figures to copy; it submits nothing.

- **A document and the payment of it are one line.** An invoice tagged `de:haushaltsnah` and the
  transfer that paid it, tagged too, would otherwise count twice: a tagged document is attached to
  a tagged transaction of the same section with the same amount within `MATCH_DAYS`, and counts on
  its own only when none is found (paid in cash, or the statement is not in yet).
- **A payslip is never a line.** It explains the salary credit (store.link_payments); the yearly
  certificate carries the figures the return needs, so a payslip takes no tag.
- **Candidates are offered, never counted.** Untagged transactions in a section's categories are
  listed once a year to be tagged in one pass (docs/architecture.md, "Reading and acceptance").
- **Anlage KAP** adds the portfolio's year (hmfin#2): realised gains, dividends, interest and the
  tax withheld, as a cross-check of the bank's certificate.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re

from . import errors, portfolio
from .store import plugin, uri

MATCH_DAYS = 60
_YEAR = re.compile(r"^\d{4}$")


def _year(y) -> str:
    if not _YEAR.match(str(y)):
        raise errors.Invalid("the year is four digits")
    return str(y)


def _section(conn, slug: str) -> dict:
    s = next((x for x in getattr(plugin(conn), "SECTIONS", []) if x["slug"] == slug), None)
    if not s:
        raise errors.NotFound(f"no section {slug}")
    return s


def _tagged_txns(conn, tag: str, year: str) -> list[dict]:
    rows = conn.execute(
        "SELECT t.* FROM txn t JOIN item_tag it ON it.item_kind = 'txn' AND it.item_id = t.id "
        "JOIN tag g ON g.id = it.tag_id WHERE g.slug = ? AND t.status = 'booked' AND substr(t.booking_date, 1, 4) = ? "
        "ORDER BY t.booking_date, t.id", (tag, year)).fetchall()
    out = []
    for r in rows:
        docs = [d[0] for d in conn.execute("SELECT document_id FROM txn_source WHERE txn_id = ? ORDER BY document_id",
                                           (r["id"],))]
        out.append({"kind": "txn", "id": r["id"], "date": r["booking_date"], "amount": r["amount_cents"],
                    "currency": r["currency"], "counterparty": r["counterparty"], "purpose": r["purpose"],
                    "documents": docs})
    return out


def _tagged_docs(conn, tag: str, year: str) -> list[dict]:
    rows = conn.execute(
        "SELECT d.* FROM document d JOIN item_tag it ON it.item_kind = 'document' AND it.item_id = d.id "
        "JOIN tag g ON g.id = it.tag_id WHERE g.slug = ? AND d.state = 'accepted' AND d.kind != 'payslip' "
        "AND d.amount_cents IS NOT NULL "
        "AND substr(COALESCE(d.doc_date, ''), 1, 4) = ? ORDER BY d.doc_date, d.id", (tag, year)).fetchall()
    return [{"kind": "document", "id": r["id"], "date": r["doc_date"], "amount": r["amount_cents"],
             "currency": r["currency"] or "EUR", "counterparty": r["counterparty"] or r["filename"], "purpose": "",
             "documents": [r["id"]], "txn": r["txn_id"]} for r in rows]


def _attach(lines: list[dict], docs: list[dict]) -> list[dict]:
    """Each document onto the payment of it (the booking it is linked to, else one that fits), or a line
    of its own. Never onto another document: two children's bills of one month cost the same."""
    paid, taken = {ln["id"]: ln for ln in lines}, set()
    for d in docs:
        day = dt.date.fromisoformat(d["date"])
        hit = paid.get(d["txn"]) or (None if d["txn"] else next(
            (ln for ln in paid.values() if ln["id"] not in taken and ln["amount"] == d["amount"]
             and ln["currency"] == d["currency"]
             and abs((dt.date.fromisoformat(ln["date"]) - day).days) <= MATCH_DAYS), None))
        if hit:
            taken.add(hit["id"])
            if d["id"] not in hit["documents"]:
                hit["documents"] = hit["documents"] + [d["id"]]
        else:
            lines.append(d)
    return sorted(lines, key=lambda x: (x["date"], x["kind"], x["id"]))


def _figure(sec: dict, lines: list[dict]) -> dict:
    """paid (positive), received (positive), the section's figure in its direction, and what the
    law derives from it."""
    paid = -sum(x["amount"] for x in lines if x["amount"] < 0)
    received = sum(x["amount"] for x in lines if x["amount"] > 0)
    if sec["direction"] == "out":
        total = paid if sec.get("paid_only") else paid - received
    elif sec["direction"] == "in":
        total = received - paid
    else:
        total = received - paid
    out = {"paid": paid, "received": received, "total": total}
    if sec.get("rate"):
        derived = (max(total, 0) * sec["rate"] + 50) // 100
        out["derived"] = min(derived, sec["cap"]) if sec.get("cap") else derived
    return out


def section(conn, sec: dict, year: str) -> dict:
    lines = _attach(_tagged_txns(conn, sec["tag"], year), _tagged_docs(conn, sec["tag"], year))
    lines = [x for x in lines if x["currency"] == "EUR"] + [x for x in lines if x["currency"] != "EUR"]
    eur = [x for x in lines if x["currency"] == "EUR"]
    out = {k: sec.get(k) for k in ("slug", "form", "label", "tag", "direction", "rate", "cap", "note")}
    out.update(_figure(sec, eur), lines=lines, other_currency=len(lines) - len(eur))
    if sec.get("portfolio"):
        y = next((v for v in portfolio.years(conn) if v["year"] == year and v["currency"] == "EUR"), None)
        out["portfolio"] = y
        if y:
            out["total"] += y["realised"] + y["dividends"] + y["interest"]
    return out


def year(conn, y) -> dict:
    """The whole return for one year: every section with its lines and figure, and the
    candidates still untagged."""
    y = _year(y)
    secs = getattr(plugin(conn), "SECTIONS", [])
    return {"year": y, "sections": [section(conn, s, y) for s in secs], "candidates": candidates(conn, y)}


def candidates(conn, y: str) -> list[dict]:
    """Untagged booked transactions of the year in a section's categories, with the section they
    would go to: offered to tag, not counted."""
    secs = getattr(plugin(conn), "SECTIONS", [])
    where = {c: s["slug"] for s in secs for c in s["categories"]}
    if not where:
        return []
    marks = ",".join("?" * len(where))
    rows = conn.execute(
        f"SELECT t.* FROM txn t WHERE t.status = 'booked' AND substr(t.booking_date, 1, 4) = ? AND t.category IN ({marks}) "
        "AND NOT EXISTS (SELECT 1 FROM item_tag it JOIN tag g ON g.id = it.tag_id WHERE it.item_kind = 'txn' "
        "AND it.item_id = t.id AND g.slug IN (" + ",".join("?" * len(secs)) + ")) "
        # its bill stands in a section already
        "AND NOT EXISTS (SELECT 1 FROM document d JOIN item_tag it ON it.item_kind = 'document' AND it.item_id = d.id "
        "JOIN tag g ON g.id = it.tag_id WHERE d.txn_id = t.id AND g.slug IN (" + ",".join("?" * len(secs)) + ")) "
        "ORDER BY t.booking_date, t.id",
        [y, *where, *[s["tag"] for s in secs] * 2]).fetchall()
    return [{"id": r["id"], "date": r["booking_date"], "amount": r["amount_cents"], "counterparty": r["counterparty"],
             "purpose": r["purpose"], "category": r["category"], "section": where[r["category"]]} for r in rows]


def set_tag(conn, sub: str, kind: str, item_id: int, slug: str, on: bool) -> None:
    """Put an item into a section (its tag) or take it out. A person's tag, never the model's."""
    if kind not in ("txn", "document"):
        raise errors.Invalid("kind is txn or document", key="err.tax_kind")
    sec = _section(conn, slug)
    table = "txn" if kind == "txn" else "document"
    row = conn.execute(f"SELECT {'NULL' if kind == 'txn' else 'kind'} FROM {table} WHERE id = ?", (item_id,)).fetchone()
    if not row:
        raise errors.NotFound(f"no such {kind}")
    if on and row[0] == "payslip":
        raise errors.Invalid("a payslip is not a tax item: the salary credit or the yearly certificate is",
                             key="err.payslip_untaxed")
    t = conn.execute("SELECT id FROM tag WHERE slug = ?", (sec["tag"],)).fetchone()
    if on:
        conn.execute("INSERT INTO item_tag (tag_id, item_kind, item_id, set_by, by_model) VALUES (?, ?, ?, ?, 0) "
                     "ON CONFLICT (tag_id, item_kind, item_id) DO UPDATE SET set_by = excluded.set_by, by_model = 0", (t[0], kind, item_id, sub))
    else:
        conn.execute("DELETE FROM item_tag WHERE tag_id = ? AND item_kind = ? AND item_id = ?", (t[0], kind, item_id))


def years_held(conn) -> list[str]:
    """The years with a booking or a document, newest first."""
    rows = conn.execute("SELECT DISTINCT substr(booking_date, 1, 4) FROM txn UNION "
                        "SELECT DISTINCT substr(doc_date, 1, 4) FROM document WHERE doc_date IS NOT NULL UNION "
                        "SELECT DISTINCT substr(on_date, 1, 4) FROM trade").fetchall()
    return sorted({r[0] for r in rows if r[0] and _YEAR.match(r[0])}, reverse=True)


def csv_text(conn, y) -> str:
    """The year as CSV, one line per item, the figures last: for the person's own records or an
    adviser. Amounts in euro with a dot, so a spreadsheet in any locale reads them."""
    r = year(conn, y)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["section", "form", "date", "counterparty", "purpose", "amount_eur", "documents"])
    for s in r["sections"]:
        for x in s["lines"]:
            w.writerow([s["slug"], s["form"], x["date"], x["counterparty"], x["purpose"],
                        f"{x['amount'] / 100:.2f}" if x["currency"] == "EUR" else f"{x['amount'] / 100:.2f} {x['currency']}",
                        " ".join(uri("document", d) for d in x["documents"])])
    w.writerow([])
    w.writerow(["section", "form", "paid_eur", "received_eur", "figure_eur", "derived_eur"])
    for s in r["sections"]:
        w.writerow([s["slug"], s["form"], f"{s['paid'] / 100:.2f}", f"{s['received'] / 100:.2f}",
                    f"{s['total'] / 100:.2f}", f"{s['derived'] / 100:.2f}" if "derived" in s else ""])
    return buf.getvalue()


def series_lines(conn, lo: str, hi: str) -> list[dict]:
    """hmfin#1 series `tax`: per section, its figure per year of the window."""
    out = []
    ys = [str(y) for y in range(int(lo[:4]), int(hi[:4]) + 1)]
    secs = getattr(plugin(conn), "SECTIONS", [])
    figures = {y: {s["slug"]: s["total"] for s in year(conn, y)["sections"]} for y in ys}
    for s in secs:
        pts = [[y, figures[y][s["slug"]]] for y in ys]
        if any(v for _, v in pts):
            out.append({"key": s["slug"], "currency": "EUR", "points": pts})
    return out
