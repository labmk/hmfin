"""The text layer of a PDF whose fonts mislead a reader (Deutsche Bank, VR-Bank)."""
import io

from fpdf import FPDF
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from hmfin import reader

LINE = "Alter Saldo per 30.09.2020 EUR + 1.234,56 Neuer Saldo per 31.10.2020 EUR + 2.345,67 Seite 1 von 1"


def _pdf(cmap: list[tuple[int, int]], first: int = 34) -> bytes:
    """One page in a WinAnsi font with this ToUnicode map."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=8)
    pdf.cell(0, 8, LINE)
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(bytes(pdf.output()))))
    stream = DecodedStreamObject()
    pairs = "\n".join(f"<{a:04x}> <{b:04x}>" for a, b in cmap)
    stream.set_data(("begincmap\n1 begincodespacerange\n<0000> <ffff>\nendcodespacerange\n"
                     f"{len(cmap)} beginbfchar\n{pairs}\nendbfchar\nendcmap").encode())
    fonts = writer.pages[0]["/Resources"]["/Font"]
    for font in fonts.values():
        font.get_object().update(DictionaryObject({
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            NameObject("/FirstChar"): NumberObject(first), NameObject("/LastChar"): NumberObject(252),
            NameObject("/ToUnicode"): writer._add_object(stream)}))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_a_map_keyed_by_glyph_number_is_not_believed():
    data = _pdf([(g, g + 29) for g in range(5, 94)])
    assert "2020" not in PdfReader(io.BytesIO(data)).pages[0].extract_text()   # the cipher it prints
    assert LINE in reader.pdf_text(data)


def test_a_map_of_the_fonts_own_codes_is_kept():
    swapped = [(c, c) for c in range(34, 127) if c != ord("S")] + [(ord("S"), ord("Z"))]
    assert "Alter Zaldo" in reader.pdf_text(_pdf(swapped))


def test_pdfium_is_believed_when_it_reads_the_digits_pypdf_lost(monkeypatch):
    data = _pdf([(c, c) for c in range(34, 127)])
    monkeypatch.setattr(reader, "_pdfium_pages", lambda _: [LINE + " 11 22 33 44 55 66 77 88 99" * 5])
    assert "11 22" in reader.pdf_text(data)
    monkeypatch.setattr(reader, "_pdfium_pages", lambda _: ["nothing here"])
    assert LINE in reader.pdf_text(data)


def test_a_text_layer_of_one_glyph_a_line_is_read_by_pdfium(monkeypatch):
    """Equatex's depot statements: pypdf broke the line after every glyph."""
    data = _pdf([(c, c) for c in range(34, 127)])
    monkeypatch.setattr("pypdf._page.PageObject.extract_text", lambda self: "\n".join(LINE))
    assert LINE in reader.pdf_text(data)
