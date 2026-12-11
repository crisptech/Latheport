"""A comic's ComicInfo.xml reaches its PDF's document details: the title, the writer as the author, the series as
the subject. The control is a comic without one, whose PDF has no title — so the details can't be passing by being
made up from the file's name. The pages themselves are checked too: the details are added after the PDF is written."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from latheport import Report, pipeline

INFO = ("<?xml version='1.0' encoding='utf-8'?><ComicInfo><Title>The Long Night</Title>"
        "<Series>Night Watch</Series><Number>3</Number><Writer>A. Writer</Writer></ComicInfo>")


def _comic(path: Path, info: str | None) -> Path:
    """A one-page CBZ, with a ComicInfo.xml when info is given."""
    page = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(page, "PNG")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("001.png", page.getvalue())
        if info is not None:
            z.writestr("ComicInfo.xml", info)
    return path


def _pdf(tmp_path: Path, info: str | None) -> tuple[Path, Report]:
    report = Report()
    return pipeline.convert(_comic(tmp_path / "comic.cbz", info), "pdf", out_dir=tmp_path / "out", report=report), report


def _details(path: Path) -> dict[str, str]:
    """The PDF's document details, as PDFium reads them."""
    import pypdfium2 as pdfium
    d = pdfium.PdfDocument(str(path))
    try:
        return d.get_metadata_dict()
    finally:
        d.close()


def test_the_title_series_and_writer_reach_the_pdf(tmp_path):
    out, _report = _pdf(tmp_path, INFO)
    meta = _details(out)
    assert meta["Title"] == "The Long Night"
    assert meta["Author"] == "A. Writer"
    assert meta["Subject"] == "Night Watch"


def test_another_reader_sees_the_same_details(tmp_path):
    """PyMuPDF is a reader of its own: what it reads is what the file says, not what PDFium remembers writing."""
    import pymupdf
    out, _report = _pdf(tmp_path, INFO)
    with pymupdf.open(out) as doc:
        meta = doc.metadata
    assert (meta["title"], meta["author"], meta["subject"]) == ("The Long Night", "A. Writer", "Night Watch")


def test_a_comic_without_comicinfo_gives_a_pdf_without_a_title(tmp_path):
    """The control: no ComicInfo.xml, no details — not the file's name standing in for a title."""
    out, _report = _pdf(tmp_path, None)
    meta = _details(out)
    assert meta["Title"] == ""
    assert meta["Author"] == ""


def test_a_series_without_a_title_names_the_pdf_after_the_series(tmp_path):
    """The way the same comic reads as an ebook: a series and a number, no title of its own."""
    out, _report = _pdf(tmp_path, "<ComicInfo><Series>Night Watch</Series><Number>3</Number></ComicInfo>")
    assert _details(out)["Title"] == "Night Watch 3"


def test_a_title_outside_ascii_survives(tmp_path):
    out, _report = _pdf(tmp_path, "<ComicInfo><Title>한밤의 감시</Title><Writer>이 작가</Writer></ComicInfo>")
    meta = _details(out)
    assert meta["Title"] == "한밤의 감시"
    assert meta["Author"] == "이 작가"


def test_the_pages_are_untouched_by_the_details(tmp_path):
    """The details go in after the pages are written: the page is still there, at its own size."""
    import pypdfium2 as pdfium
    out, _report = _pdf(tmp_path, INFO)
    d = pdfium.PdfDocument(str(out))
    try:
        assert len(d) == 1
        width, height = d[0].get_size()
    finally:
        d.close()
    assert (round(width), round(height)) == (19, 29)  # 40 x 60 pixels at 150 dpi


@pytest.mark.parametrize("info", ["<ComicInfo><Title>", "not xml at all"])
def test_comicinfo_that_cant_be_read_leaves_the_pdf_without_a_title(tmp_path, info):
    out, report = _pdf(tmp_path, info)
    assert _details(out)["Title"] == ""
    assert any("ComicInfo.xml" in n for n in report.notes)
