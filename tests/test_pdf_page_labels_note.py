"""PDF to PDF keeps page labels, so the note must not say it drops them. The labels are built with PyMuPDF and read
back with PDFium, a reader of its own, after pages are chosen, turned round and split; the note's other half,
accessibility tags, is checked against the result too, so neither claim can drift from what the rewrite does."""

from __future__ import annotations

import re

import pytest

from latheport import Report, pipeline


def _labelled(path, n: int):
    """A PDF of n pages reading "Page 1" and so on, labelled i, ii, then 1, 2, 3, 4 (roman, then arabic)."""
    import pymupdf
    with pymupdf.open() as doc:
        for i in range(n):
            doc.new_page().insert_text((72, 72), f"Page {i + 1}")
        doc.set_page_labels([{"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
                             {"startpage": 2, "prefix": "", "style": "D", "firstpagenum": 1}])
        doc.save(path)
    return path


def _labels(path) -> list[str | None]:
    """Each page's label, as PDFium reads it."""
    import pypdfium2 as pdfium
    d = pdfium.PdfDocument(str(path))
    try:
        return [d.get_page_label(i) for i in range(len(d))]
    finally:
        d.close()


def _claims_labels_lost(notes: list[str]) -> bool:
    """Whether any note says page labels are dropped."""
    return any(re.search(r"page labels[^.)]*\b(aren't kept|are not kept|lost|dropped)\b", n, re.IGNORECASE)
               for n in notes)


def _tagged(path, n: int):
    """A PDF of n pages whose catalog is marked as tagged: /StructTreeRoot, /MarkInfo and a language."""
    objs = {1: b"<< /Type /Catalog /Pages 2 0 R /StructTreeRoot 7 0 R /MarkInfo << /Marked true >> /Lang (en-GB) >>",
            5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            7: b"<< /Type /StructTreeRoot /K [] >>"}
    kids = []
    for i in range(n):
        page, content = 100 + i, 200 + i
        kids.append(b"%d 0 R" % page)
        objs[page] = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 400] /Contents %d 0 R "
                      b"/Resources << /Font << /F1 5 0 R >> >> /StructParents 0 >>" % content)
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


def test_choosing_turning_and_splitting_keeps_page_labels_and_the_note_says_so(tmp_path):
    src = _labelled(tmp_path / "labels.pdf", 6)
    assert _labels(src) == ["i", "ii", "1", "2", "3", "4"]  # the labels the test means to follow
    reports = {name: Report() for name in ("chosen", "turned", "split")}
    chosen = pipeline.convert(src, "pdf", tmp_path / "chosen", options={"pages": "3-6"}, report=reports["chosen"])
    assert _labels(chosen) == ["1", "2", "3", "4"]
    turned = pipeline.convert(src, "pdf", tmp_path / "turned", options={"pages": "6-1"}, report=reports["turned"])
    assert _labels(turned) == ["4", "3", "2", "1", "ii", "i"]
    folder = pipeline.convert(src, "pdf", tmp_path / "split", options={"split": "2"}, report=reports["split"])
    assert [_labels(p) for p in sorted(folder.iterdir())] == [["i", "ii"], ["1", "2"], ["3", "4"]]
    for name, report in reports.items():
        assert not _claims_labels_lost(report.notes), (name, report.notes)  # kept, so the note can't say otherwise
        assert any(n.startswith("Accessibility tags aren't kept") and "page labels" in n for n in report.notes), \
            (name, report.notes)  # the half that is true is still said, page labels in its kept list


def test_the_note_names_only_tags_and_the_tags_really_go(tmp_path):
    src = _tagged(tmp_path / "tagged.pdf", 4)
    assert b"/StructTreeRoot" in src.read_bytes() and b"/MarkInfo" in src.read_bytes()  # a tagged PDF going in
    r = Report()
    out = pipeline.convert(src, "pdf", tmp_path / "out", options={"pages": "1-2"}, report=r)
    data = out.read_bytes()
    assert b"/StructTreeRoot" not in data and b"/MarkInfo" not in data  # untagged coming out, as the note says
    assert any(n.startswith("Accessibility tags aren't kept") for n in r.notes), r.notes


def test_a_page_label_compared_against_a_wrong_value_fails(tmp_path):
    src = _labelled(tmp_path / "labels.pdf", 6)
    out = pipeline.convert(src, "pdf", tmp_path / "out", options={"pages": "3-6"})
    assert _labels(out) == ["1", "2", "3", "4"]
    with pytest.raises(AssertionError):  # the control: the check above is one the wrong labels break
        assert _labels(out) == ["i", "1", "2", "3"]
