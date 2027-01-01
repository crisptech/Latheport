"""Word documents to PDF through officeport (M16 16c): the route is officeport's, a .docx, .docm and .dotx come out
as searchable pages, what is not laid out yet is named in the report, and a file officeport refuses is refused with
a sentence saying why (LibreOffice is no longer used, 16n)."""

import sys
import zipfile
from pathlib import Path

import pytest

from latheport import pdfium, registry
from latheport.assurance import Report
from latheport.converters import wordpages
from latheport.errors import ConversionError
from latheport.pipeline import convert

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
TYPES = {"docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
         "docm": "application/vnd.ms-word.document.macroEnabled.main+xml",
         "dotx": "application/vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml"}


def _word(path: Path, fmt: str = "docx", body: str = "") -> Path:
    paras = body or ('<w:p><w:r><w:t>Quarterly report for the board</w:t></w:r></w:p>'
                     '<w:p><w:r><w:t xml:space="preserve">Second paragraph, page one. </w:t></w:r></w:p>'
                     '<w:p><w:r><w:br w:type="page"/><w:t>Page two holds the annex.</w:t></w:r></w:p>')
    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
                               'package/2006/content-types"><Default Extension="rels" ContentType="application/'
                               'vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType='
                               f'"application/xml"/><Override PartName="/word/document.xml" ContentType="{TYPES[fmt]}"/>'
                               '</Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/'
                       'package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
                       'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}" '
                             'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
                             f'<w:body>{paras}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body></w:document>',
    }
    if fmt == "docm":
        parts["word/vbaProject.bin"] = b"\xd0\xcf\x11\xe0 not run, not kept"
    with zipfile.ZipFile(path, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)
    return path


@pytest.mark.parametrize("src", sorted(wordpages.WORD))
def test_the_route_is_officeport(src):
    route = registry.find_route(src, "pdf")
    assert [e.func for e in route.edges] == [wordpages.word_to_pdf], str(route)
    assert route.edges[0].engine is None


@pytest.mark.parametrize("src", sorted(wordpages.WORD))
def test_the_pages_come_out_searchable(tmp_path, src):
    out = convert(_word(tmp_path / f"report.{src}", src), "pdf", out_dir=tmp_path / "out", src_fmt=src)
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 2
        first = doc[0].get_textpage().get_text_range()
        second = doc[1].get_textpage().get_text_range()
    assert "Quarterly report for the board" in first and "Second paragraph, page one." in first
    assert "Page two holds the annex." in second


def test_what_is_not_laid_out_is_named_in_the_report(tmp_path):
    body = ('<w:p><w:r><w:ptab w:relativeTo="margin" w:alignment="right" w:leader="none"/></w:r></w:p>'
            '<w:p><w:r><w:rPr><w:rFonts w:ascii="No Such Font Here"/></w:rPr><w:t>text</w:t></w:r></w:p>')
    report = Report()
    convert(_word(tmp_path / "tab.docx", body=body), "pdf", out_dir=tmp_path / "out", src_fmt="docx", report=report)
    assert "Not laid out yet: alignment tab (ptab) (1)" in report.notes, report.notes
    assert any(n.startswith("Font not on this system: No Such Font Here") for n in report.notes), report.notes


@pytest.mark.parametrize("src", sorted(wordpages.WORD))
def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, src):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("The document is damaged (BadZipFile)")

    monkeypatch.setattr(officeport, "convert", refuse)
    with pytest.raises(ConversionError) as caught:
        convert(_word(tmp_path / f"a.{src}", src), "pdf", out_dir=tmp_path / "out", src_fmt=src)
    name = {"docx": "Word", "docm": "Word (macros)", "dotx": "Word template"}[src]
    assert str(caught.value) == f"Couldn't read this {name} file: the document is damaged (BadZipFile)"
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


def test_a_damaged_file_gives_officeports_reason(tmp_path):
    src = _word(tmp_path / "broken.docx")
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this Word file: "):
        convert(src, "pdf", src_fmt="docx", out_dir=tmp_path / "out")


def test_officeport_not_loading_says_so(monkeypatch, tmp_path):
    import sys
    monkeypatch.setitem(sys.modules, "officeport", None)
    with pytest.raises(ConversionError, match="Word pages aren't available"):
        convert(_word(tmp_path / "a.docx"), "pdf", out_dir=tmp_path / "out", src_fmt="docx")


# Plain text to PDF (16n): every line and its tabs kept, on the user's usual paper.
def test_text_becomes_pdf_with_every_line_kept(tmp_path):
    src = tmp_path / "notes.txt"
    src.write_text("First line of the notes\n\tIndented by a tab\nUnicode stays: \u00e9t\u00e9 \u65e5\u672c\n"
                   + "".join(f"Line {i}\n" for i in range(150)), encoding="utf-8")
    route = registry.find_route("txt", "pdf")
    assert [e.func for e in route.edges] == [wordpages.text_to_pdf], str(route)
    out = convert(src, "pdf", out_dir=tmp_path / "out", src_fmt="txt")
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) >= 2
        text = "".join(doc[i].get_textpage().get_text_range() for i in range(len(doc)))
    for want in ("First line of the notes", "Indented by a tab", "\u00e9t\u00e9", "Line 0", "Line 149"):
        assert want in text
    assert not list((tmp_path / "out").glob("*.docx"))  # the in-between page is cleaned up


@pytest.mark.parametrize(("letter", "size"), [(True, (612, 792)), (False, (595, 842))])
def test_text_pages_use_the_users_paper(tmp_path, monkeypatch, letter, size):
    monkeypatch.setattr(wordpages, "_letter_paper", lambda: letter)
    src = tmp_path / "a.txt"
    src.write_text("one line\n", encoding="utf-8")
    out = convert(src, "pdf", out_dir=tmp_path / "out", src_fmt="txt")
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        w, h = doc[0].get_size()
    assert (round(w), round(h)) == size


@pytest.mark.parametrize(("lang", "letter"), [("en_US.UTF-8", True), ("fr_CA.UTF-8", True), ("de_DE.UTF-8", False),
                                              ("en_GB", False), ("C", False)])
def test_paper_follows_the_locale_region_off_windows(monkeypatch, lang, letter):
    monkeypatch.setattr(sys, "platform", "linux")
    for var in ("LC_ALL", "LC_PAPER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", lang)
    assert wordpages._letter_paper() is letter
