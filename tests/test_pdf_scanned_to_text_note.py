"""PDF to TXT: a scanned PDF has no text of its own, so the empty text file must say why and point at
*Make searchable*; a PDF with real text must keep its text and carry no such note. The control runs the
same route and the same check, so removing the note makes the scanned test fail and nothing else."""

from __future__ import annotations

from PIL import Image, ImageDraw

from latheport import Report, pipeline


def _scan(path, n: int = 1):
    """A PDF of n pages that are pictures only, the way a scanner app writes them."""
    pages = []
    for i in range(n):
        im = Image.new("RGB", (600, 800), (250, 250, 250))
        ImageDraw.Draw(im).text((50, 50), f"HELLO SCAN {i + 1}", fill=(0, 0, 0))
        pages.append(im)
    pages[0].save(path, "PDF", resolution=100, save_all=True, append_images=pages[1:])
    return path


def _text(path, n: int = 1):
    """A PDF of n pages with a real text layer, built by hand as the PDF tests do."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R >>",
            5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"}
    kids = []
    for i in range(n):
        page, content = 100 + i, 200 + i
        kids.append(b"%d 0 R" % page)
        objs[page] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents %d 0 R "
                      b"/Resources << /Font << /F1 5 0 R >> >> >>" % content)
        text = b"BT /F1 24 Tf 40 300 Td (Page %d) Tj ET" % (i + 1)
        objs[content] = b"<< /Length %d >>\nstream\n" % len(text) + text + b"\nendstream"
    objs[2] = b"<< /Type /Pages /Kids [" + b" ".join(kids) + b"] /Count %d >>" % n
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += b"%d 0 obj\n" % num + objs[num] + b"\nendobj\n"
    size = max(objs) + 1
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for num in range(1, size):
        out += b"%010d 00000 n \n" % offsets[num] if num in offsets else b"0000000000 65535 f \n"
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, start)
    path.write_bytes(bytes(out))
    return path


def _no_text_note(report: Report) -> str | None:
    """The note that says the PDF has no text layer, if any."""
    return next((n for n in report.notes if "no text of their own" in n), None)


def test_a_scanned_pdf_warns_and_points_at_make_searchable(tmp_path):
    src = _scan(tmp_path / "scan.pdf", 2)
    r = Report()
    out = pipeline.convert(src, "txt", out_dir=tmp_path / "out", report=r)
    assert out.read_text(encoding="utf-8").strip() == ""  # the empty file the issue reports
    note = _no_text_note(r)
    assert note is not None, r.notes
    assert "All 2 pages" in note and "Make searchable" in note and "OCR" in note, note


def test_a_pdf_with_text_gives_text_and_no_warning(tmp_path):
    src = _text(tmp_path / "text.pdf", 2)
    r = Report()
    out = pipeline.convert(src, "txt", out_dir=tmp_path / "out", report=r)
    assert out.read_text(encoding="utf-8") == "Page 1\n\nPage 2"
    assert _no_text_note(r) is None, r.notes


def test_a_page_without_text_among_pages_with_it_is_counted(tmp_path):
    from pypdfium2 import PdfDocument

    both = _text(tmp_path / "part.pdf")
    scan = _scan(tmp_path / "scan.pdf")
    with PdfDocument(str(both)) as doc:
        with PdfDocument(str(scan)) as extra:
            doc.import_pages(extra)
        doc.save(tmp_path / "mixed.pdf")
    r = Report()
    out = pipeline.convert(tmp_path / "mixed.pdf", "txt", out_dir=tmp_path / "out", report=r)
    assert "Page 1" in out.read_text(encoding="utf-8")
    note = _no_text_note(r)
    assert note is not None and note.startswith("1 of 2 pages"), r.notes


def test_a_blank_page_is_not_called_a_picture(tmp_path):
    from pypdfium2 import PdfDocument

    with PdfDocument(str(_text(tmp_path / "text.pdf"))) as doc:
        doc.new_page(300, 400)
        doc.save(tmp_path / "blank-last.pdf")
    r = Report()
    out = pipeline.convert(tmp_path / "blank-last.pdf", "txt", out_dir=tmp_path / "out", report=r)
    assert out.read_text(encoding="utf-8").strip() == "Page 1"
    assert not [n for n in r.notes if "Make searchable" in n], r.notes
