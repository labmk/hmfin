"""Contract 2.0: HMFin declares the phone's Scan quick action, and the scanned bill
the phone sends (one PDF, hint `invoice`) is taken like any other upload."""
import datetime as dt
import sys
from pathlib import Path

from conftest import up

import fake

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract  # noqa: E402


def test_the_document_declares_a_scan_mount_check_accepts(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert doc["ingest"]["scan"] == {"label": "Scan to HMFin"}    # no hint: the reader classifies
    assert doc["contract"] == "2.37" and doc["ai"]["reads"] == "finance" and not hmcontract.routing_doc_errors(doc)


def test_a_scanned_bill_is_taken_with_its_hint(client):
    r = up(client, fake.invoice(dt.date(2026, 12, 15)), "scan.pdf", hint="invoice")
    assert r.status_code == 201, r.text


def test_a_scan_without_a_hint_is_taken_and_left_to_the_reader(client):
    """The declaration names no hint (hmfin#25): the reader decides what a scan is."""
    r = up(client, fake.statement(2026, 11), "scan.pdf")
    assert r.status_code == 201, r.text
    did = int(r.json()["from"]["uri"].rsplit("/", 1)[-1])
    assert client.app.state.conn.execute("SELECT hint FROM document WHERE id = ?", (did,)).fetchone()[0] is None


def _blank_pdf(width_pt: float, height_pt: float) -> bytes:
    from fpdf import FPDF
    pdf = FPDF(unit="pt", format=(width_pt, height_pt))
    pdf.add_page()
    return bytes(pdf.output())


def _side(png: bytes) -> tuple[int, int]:
    import io
    from PIL import Image
    with Image.open(io.BytesIO(png)) as img:
        return img.size


def test_a_phone_scan_with_a_huge_page_renders_within_the_budget():
    """A phone scan declares one point per camera pixel (2026-11-28: 2720 x 3627 pt killed the pod)."""
    from hmfin import reader
    (png,) = reader.pdf_pages(_blank_pdf(2720, 3627))
    assert max(_side(png)) <= reader.MAX_SIDE


def test_an_a4_page_still_renders_at_150_dpi():
    from hmfin import reader
    (png,) = reader.pdf_pages(_blank_pdf(595.28, 841.89))
    assert max(_side(png)) == 1754
