"""OpenDocument text and RTF to PDF through officeport's own readers, and .docm / .dotx to .docx as a package rewrite
(M16 16c-2): the pages come out searchable; a kind won on the held-out documents (PAGES_MOVED) has cost 1, the
others cost 2 (LibreOffice is no longer used, 16n); a file officeport refuses, or an officeport that can't load, is
refused with a sentence; a .docm keeps every part byte for byte but its macro project."""

import builtins
import zipfile
from pathlib import Path

import pytest

from latheport import pdfium, registry
from latheport.assurance import Report
from latheport.converters import wordpages
from latheport.pipeline import convert

from .test_wordpages import TYPES, _word

NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
      'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
      'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
      'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"')


def _odt(path: Path) -> Path:
    styles = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-styles {NS}><office:automatic-styles>'
              '<style:page-layout style:name="pm1"><style:page-layout-properties fo:page-width="8.5in" '
              'fo:page-height="11in" fo:margin="1in"/></style:page-layout></office:automatic-styles><office:master-styles>'
              '<style:master-page style:name="Standard" style:page-layout-name="pm1"/></office:master-styles>'
              '</office:document-styles>')
    content = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {NS}><office:body><office:text>'
               '<text:p>Quarterly report for the board</text:p><text:p>Second paragraph, page one.</text:p>'
               '</office:text></office:body></office:document-content>')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", content)
        z.writestr("styles.xml", styles)
    return path


def _rtf(path: Path) -> Path:
    path.write_bytes(b"{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0\\fswiss Arial;}}\\pard Quarterly report for the board\\par"
                     b"\\pard Second paragraph, page one.\\par}")
    return path


def _doc(path: Path) -> Path:
    # a Word 97-2003 file made by officeport's test writer (tests/docmake.py there), from the specification
    path.write_bytes((Path(__file__).parent / "data" / "report.doc").read_bytes())
    return path


def _hangul(path: Path) -> Path:
    # Hangul files made by officeport's test writer (tests/hwpmake.py there, from Hancom's documents; the maker is
    # work/m16/hwp/makefix.py)
    path.write_bytes((Path(__file__).parent / "data" / f"report{path.suffix}").read_bytes())
    return path


def _wordperfect(path: Path) -> Path:
    # a WordPerfect 6+ file made by officeport's test writer (tests/wpdmake.py there, from Corel's layouts; the maker
    # is work/m16/wpd/makefix.py)
    path.write_bytes((Path(__file__).parent / "data" / "report.wpd").read_bytes())
    return path


MAKE = {"odt": _odt, "rtf": _rtf, "doc": _doc, "dot": _doc, "hwp": _hangul, "hwpx": _hangul, "wpd": _wordperfect}
MOVED = {"rtf", "hwp", "hwpx"}  # the held-out results (CHANGELOG), pinned here: moving a route is a decision


@pytest.mark.parametrize("src", sorted(wordpages.PAGES))
def test_odt_and_rtf_go_to_pdf_through_officeport(tmp_path, src):
    assert [e.func for e in registry.find_route(src, "pdf").edges] == [wordpages.word_to_pdf]
    out = convert(MAKE[src](tmp_path / f"report.{src}"), "pdf", out_dir=tmp_path / "out", src_fmt=src)
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        assert len(doc) == 1
        text = doc[0].get_textpage().get_text_range()
    assert "Quarterly report for the board" in text and "Second paragraph, page one." in text


def test_word_97_files_have_an_officeport_route(tmp_path):
    # before M16 16f every .doc edge needed LibreOffice, which 2.0 no longer uses
    for src in ("doc", "dot"):
        assert src in wordpages.PAGES and src not in wordpages.PAGES_MOVED
        assert [e.func for e in registry.find_route(src, "pdf").edges] == [wordpages.word_to_pdf]
        assert all(e.engine is None for e in registry.find_route(src, "pdf").edges)


def test_hangul_files_are_known_by_their_contents_and_go_through_officeport(tmp_path):
    # M16 16j: before it .hwp went only to LibreOffice, which opened none of the 63 Hangul files measured, and .hwpx
    # was not a known format
    from latheport.signatures import sniff
    for src in ("hwp", "hwpx"):
        path = _hangul(tmp_path / f"a.{src}")
        renamed = path.rename(tmp_path / f"a{src}.bin")
        assert sniff(renamed) == src
        assert [e.func for e in registry.find_route(src, "pdf").edges] == [wordpages.word_to_pdf]


@pytest.mark.parametrize("src", sorted(wordpages.PAGES))
def test_every_kind_goes_through_officeport_at_the_cost_its_verdict_gave(src):
    route = registry.find_route(src, "pdf")
    assert [e.func for e in route.edges] == [wordpages.word_to_pdf], str(route)
    assert wordpages.PAGES_MOVED == MOVED
    assert route.edges[0].cost == (1 if src in MOVED else 2), str(route)


@pytest.mark.parametrize("src", sorted(wordpages.PAGES))
def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, src):
    import officeport

    from latheport.errors import ConversionError
    from latheport.formats import label

    def refuse(*a, **k):
        raise officeport.OfficeportError("The document is encrypted (password protected)")

    monkeypatch.setattr(officeport, "convert", refuse)
    dst = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        wordpages.word_to_pdf(MAKE[src](tmp_path / f"a.{src}"), dst, src, "pdf")
    assert str(caught.value) == f"Couldn't read this {label(src)} file: the document is encrypted (password protected)"
    assert not dst.exists()


def test_a_broken_officeport_says_so(monkeypatch, tmp_path):
    """typeport.dll that can't load raises OSError on import, not ImportError: the guard takes any exception."""
    from latheport.errors import ConversionError
    real_import = builtins.__import__

    def broken(name, *a, **k):
        if name == "officeport":
            raise OSError("[WinError 126] typeport.dll could not be loaded")
        return real_import(name, *a, **k)

    odt, docm = _odt(tmp_path / "a.odt"), _word(tmp_path / "b.docm", "docm")
    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(ConversionError, match="^Word pages aren't available: .*typeport.dll"):
        wordpages.word_to_pdf(odt, tmp_path / "a.pdf", "odt", "pdf")
    with pytest.raises(ConversionError, match="^Word files can't be rewritten: .*typeport.dll"):
        wordpages.word_to_docx(docm, tmp_path / "b.docx", "docm", "docx")


@pytest.mark.parametrize("src", sorted(wordpages.REWRITTEN))
def test_docm_and_dotx_to_docx_are_a_package_rewrite(tmp_path, src):
    assert [e.func for e in registry.find_route(src, "docx").edges] == [wordpages.word_to_docx]
    source = _word(tmp_path / f"a.{src}", src)
    report = Report()
    out = convert(source, "docx", out_dir=tmp_path / "out", src_fmt=src, report=report)
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(out) as b:
        kept = {n: a.read(n) for n in a.namelist() if n not in ("[Content_Types].xml", "word/vbaProject.bin")}
        assert {n: b.read(n) for n in b.namelist() if n != "[Content_Types].xml"} == kept
        types = b.read("[Content_Types].xml").decode()
    assert TYPES["docx"] in types and TYPES[src] not in types
    assert ("Macros left out (1 part)" in report.notes) == (src == "docm"), report.notes


def test_a_package_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    from latheport.errors import ConversionError

    def refuse(*a, **k):
        raise officeport.OfficeportError("Not a Word document (no main document part)")

    monkeypatch.setattr(officeport, "to_docx", refuse)
    with pytest.raises(ConversionError) as caught:
        wordpages.word_to_docx(_word(tmp_path / "a.dotx", "dotx"), tmp_path / "a.docx", "dotx", "docx")
    assert str(caught.value) == "Couldn't read this Word template file: not a Word document (no main document part)"


TEXT_OUT = ("docx", "odt", "rtf", "txt")


def _words(out: Path, fmt: str) -> str:
    if fmt == "txt":
        return out.read_text(encoding="utf-8")
    import officeport
    from officeport import txtwrite
    return txtwrite.text(officeport.read_document(out, fmt))


@pytest.mark.parametrize("dst", TEXT_OUT)
@pytest.mark.parametrize("src", ["hwp", "hwpx"])
def test_hangul_to_word_kinds_and_text_goes_through_officeport(tmp_path, src, dst):
    # M16 16k: before it these went to LibreOffice, which made none of them from the 23 held-out files
    route = registry.find_route(src, dst)
    assert [e.func for e in route.edges] == [wordpages.word_kinds] and route.edges[0].cost == 1, str(route)
    out = convert(MAKE[src](tmp_path / f"report.{src}"), dst, out_dir=tmp_path / "out", src_fmt=src)
    text = _words(out, dst)
    assert "Quarterly report for the board" in text and "Second paragraph, page one." in text


@pytest.mark.parametrize("dst", ("pdf", *TEXT_OUT))
def test_wordperfect_goes_through_officeport(tmp_path, dst):
    # M16 16k: no WordPerfect-made truth, so the pair kept cost 2 (LibreOffice was first until 2.0 took it out)
    route = registry.find_route("wpd", dst)
    assert [e.func for e in route.edges] == [wordpages.word_to_pdf if dst == "pdf" else wordpages.word_kinds]
    assert route.edges[0].cost == 2
    out = convert(_wordperfect(tmp_path / "report.wpd"), dst, out_dir=tmp_path / "out", src_fmt="wpd")
    if dst == "pdf":
        with pdfium.opened(out.read_bytes(), out.name) as doc:
            text = doc[0].get_textpage().get_text_range()
    else:
        text = _words(out, dst)
    assert "Quarterly report for the board" in text and "Second paragraph, page one." in text


def test_wordperfect_is_known_by_its_contents(tmp_path):
    from latheport.signatures import sniff
    path = _wordperfect(tmp_path / "a.wpd").rename(tmp_path / "a.bin")
    assert sniff(path) == "wpd"


def test_what_the_wordperfect_reader_leaves_out_is_in_the_report(monkeypatch, tmp_path):
    import officeport
    real = officeport.write_document

    def write(*a, **k):
        report = real(*a, **k)
        report["not_read"] = {"Headers and footers": 2}
        return report

    monkeypatch.setattr(officeport, "write_document", write)
    report = Report()
    convert(_wordperfect(tmp_path / "r.wpd"), "txt", out_dir=tmp_path / "out", src_fmt="wpd", report=report)
    assert "Not read yet: Headers and footers (2)" in report.notes, report.notes
