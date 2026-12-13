"""A comic's ComicInfo.xml reaches the PDF's document details: its title — or the series and number it
has instead — the writer as the author and the series as the subject. A comic without one gives a PDF
without a title, and a ComicInfo.xml over 4 MB is left unread. The details are read back with PyMuPDF
and with PDFium, readers of their own, so the claim can't drift from what the writer does."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from PIL import Image

from latheport import Report, pipeline

INFO = ("<ComicInfo><Title>The Long Night</Title><Series>Night Watch</Series>"
        "<Writer>A. Writer</Writer></ComicInfo>")
KOREAN = "<ComicInfo><Title>밤의 긴 여정</Title><Writer>김 작가</Writer></ComicInfo>"
NAMESPACED = ('<ComicInfo xmlns="http://comicrack.cyolito.com/ComicInfo"><Title>The Long Night</Title>'
              "<Writer>A. Writer</Writer></ComicInfo>")
SERIES_ONLY = ("<ComicInfo><Series>Night Watch</Series><Number>3</Number>"
               "<Writer>A. Writer</Writer></ComicInfo>")
# a ComicInfo.xml past the 4 MB one may be
BIG = "<ComicInfo><Title>The Long Night</Title><Summary>" + "x" * (4 << 20) + "</Summary></ComicInfo>"


def _comic(folder: Path, info: str | None, name: str = "c.cbz") -> Path:
    """One PNG page, and ComicInfo.xml when info is given."""
    page = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(page, "PNG")
    path = folder / name
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("001.png", page.getvalue())
        if info is not None:
            archive.writestr("ComicInfo.xml", info)
    return path


def _as_pdf(src: Path, folder: Path) -> Path:
    return pipeline.convert(src, "pdf", out_dir=folder / "out", report=Report())


def _mupdf_details(path: Path) -> dict:
    import pymupdf

    with pymupdf.open(path) as doc:
        return doc.metadata


def _pdfium_details(path: Path, key: str) -> str:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        return doc.get_metadata_value(key) or ""
    finally:
        doc.close()


def test_comic_info_reaches_the_pdf_details(tmp_path):
    pdf = _as_pdf(_comic(tmp_path, INFO), tmp_path)
    details = _mupdf_details(pdf)
    assert details["title"] == "The Long Night"
    assert details["author"] == "A. Writer"
    assert details["subject"] == "Night Watch"
    # PDFium reads the same details, and still reads the page the comic had
    assert _pdfium_details(pdf, "Title") == "The Long Night"
    assert _pdfium_details(pdf, "Author") == "A. Writer"
    assert _pdfium_details(pdf, "Subject") == "Night Watch"
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf))
    try:
        assert len(doc) == 1
    finally:
        doc.close()


def test_a_comic_without_comic_info_has_no_title(tmp_path):
    """CONTROL: without ComicInfo.xml nothing names a title, so the PDF has none."""
    pdf = _as_pdf(_comic(tmp_path, None), tmp_path)
    assert not _mupdf_details(pdf)["title"]
    assert not _pdfium_details(pdf, "Title")


def test_a_title_outside_ascii_survives(tmp_path):
    """The details are PDF text strings: Korean needs UTF-16 in the file, not a mangled literal."""
    pdf = _as_pdf(_comic(tmp_path, KOREAN), tmp_path)
    assert _pdfium_details(pdf, "Title") == "밤의 긴 여정"
    assert _pdfium_details(pdf, "Author") == "김 작가"


def test_a_namespaced_comic_info_is_read(tmp_path):
    pdf = _as_pdf(_comic(tmp_path, NAMESPACED), tmp_path)
    assert _pdfium_details(pdf, "Title") == "The Long Night"


def test_a_series_and_number_name_a_pdf_without_a_title(tmp_path):
    """A comic with no title of its own is named after its series, as bookport reads the same comic."""
    pdf = _as_pdf(_comic(tmp_path, SERIES_ONLY), tmp_path)
    assert _mupdf_details(pdf)["title"] == "Night Watch 3"
    assert _pdfium_details(pdf, "Title") == "Night Watch 3"
    assert _pdfium_details(pdf, "Subject") == "Night Watch"
    assert _pdfium_details(pdf, "Author") == "A. Writer"


def test_a_series_without_a_number_names_the_pdf_after_the_series(tmp_path):
    pdf = _as_pdf(_comic(tmp_path, "<ComicInfo><Series>Night Watch</Series></ComicInfo>"), tmp_path)
    assert _pdfium_details(pdf, "Title") == "Night Watch"


def test_a_comic_info_over_4_mb_is_not_read(tmp_path):
    """A ComicInfo.xml is a few kilobytes: a giant one is left unread, and the comic still converts."""
    report = Report()
    pdf = pipeline.convert(_comic(tmp_path, BIG), "pdf", out_dir=tmp_path / "out", report=report)
    assert not _pdfium_details(pdf, "Title")
    assert any("4 MB" in line for line in report.notes)


def test_an_unreadable_comic_info_is_noted(tmp_path):
    """Damaged XML is not a reason to lose the comic: it converts, and says why the details are missing."""
    report = Report()
    pdf = pipeline.convert(_comic(tmp_path, "<ComicInfo><Title>oops"), "pdf", out_dir=tmp_path / "out",
                          report=report)
    assert not _pdfium_details(pdf, "Title")
    assert any("ComicInfo.xml" in line for line in report.notes)
