"""Word documents to PDF through officeport (no LibreOffice): .docx, .docm (its macros never run or kept) and .dotx
templates laid out as pages, with real text, fonts embedded as subsets, pictures, tables, headers and footers,
footnotes, lists, charts drawn from their cached values, preset shapes and right-to-left paragraphs. What a
document needs that officeport doesn't lay out yet is named in the conversion report with how often it occurs.
A file officeport refuses is refused with a sentence saying why (errors.unreadable). LibreOffice is not used since
16n: PAGES_MOVED and KINDS_MOVED keep the held-out verdicts against it, and a kind outside them keeps cost 2
(LibreOffice's route was 1), so no other route moved when LibreOffice went.

Measured against Word's own PDFs and LibreOffice in M16 16c, on 26 documents rules were tuned on and on a held-out
set of 30 that was only scored (officeport's benchmarks/scoring.py; numbers in the CHANGELOG). On the held-out set
officeport is closer to Word than LibreOffice on all seven measures (page count, lines, page breaks, line distance
median and 95th percentile, page pictures and their worst quarter). Its text finds 99.0 % of Word's words against
LibreOffice's 99.3 %: pdfium joins a few words across line ends and footers, and Word's Arabic text layer has
kashida letters.

M16 16c-2 adds OpenDocument text (.odt) and RTF to PDF on officeport's own readers of those formats, measured the same
way on .odt and .rtf files LibreOffice made from the same Word documents (benchmarks/scorecard/m16_wordkinds.py). A
kind in PAGES_MOVED goes through officeport even when LibreOffice is installed; the others go through LibreOffice
when it is installed and through officeport when it is not (cost 2 against LibreOffice's 1, as 16d-2's spreadsheets).
RTF moved: on the 30 held-out documents officeport is closer to Word than LibreOffice on all seven measures. ODT did
not: it wins on the tuning set but on the held-out set it loses on five of the seven (lines 71.7 % against 74.7 %),
so LibreOffice keeps it when it is installed. And .docm and .dotx to .docx are a package rewrite: every part kept
byte for byte, the macro project left out, the main part's content type a document's, so the pages can't change.

M16 16c-3 adds Word documents (and .docm, .dotx) to OpenDocument text and OpenDocument text to Word, written by
officeport from its document model (officeport.write_document). Measured the same way, each output rendered by
officeport and by LibreOffice: on the 30 held-out documents LibreOffice's own conversions are closer to Word's pages
under both renderers (odt to docx: 60.6 % of Word's lines against 68.6 % rendered by officeport, 48.9 % against
73.2 % rendered by LibreOffice), so KINDS_MOVED is empty and these go through officeport only when LibreOffice is
not installed (cost 2). The same holds for RTF written from Word documents and OpenDocument text, and for RTF written
as .docx and .odt: officeport's .docx made from an .rtf is closer to Word's pages under both renderers, but keeps fewer
headings, links, list items and notes than LibreOffice's, so it stays behind LibreOffice too.

M16 16f adds Word 97-2003 documents (.doc, .dot) to PDF on officeport's own reader of the binary format. Before it,
every .doc route needed LibreOffice, so without LibreOffice a .doc could not be converted at all. It goes through
LibreOffice when that is installed and through officeport when it is not (cost 2), because on the held-out documents
LibreOffice is still closer to Word's pages (numbers in the CHANGELOG).

M16 16f-2 adds Word 97-2003 documents (.doc, .dot) to Word documents (.docx), written from the document model the .doc
reader fills (officeport.write_document). Without LibreOffice a .doc could not be converted to .docx at all; with it
installed LibreOffice keeps these (cost 2), as the other written pairs: KINDS_MOVED stays empty.

M24 taught the writer what those measurements missed: heading styles, links, shapes, text boxes, WordArt and charts,
right-to-left tables, and what LibreOffice has to be told in an .odt to space letters and lines as Word does (numbers
in the CHANGELOG). LibreOffice is no longer used at run time (16n), so the costs above decide nothing any more.

M16 16j adds Hangul documents (.hwp HWP 5, and .hwpx) to PDF on officeport's own reader, which keeps where Hancom's
layout put each line, page and column. The LibreOffice on the measuring PC opens none of them (0 of 23 held-out and
0 of 40 text-set files), so they go through officeport at cost 1.

M16 16k adds Hangul documents to Word (.docx), OpenDocument text, RTF and plain text, written from the same document
model (officeport.write_document): LibreOffice made none of them from the 23 held-out files, so these pairs go
through officeport at cost 1 too. And WordPerfect 6 and later documents (.wpd) are read as text and tables by
officeport's own reader, to PDF, Word, OpenDocument text, RTF and plain text. With no WordPerfect-made PDFs nothing
can show that it beats LibreOffice, so LibreOffice keeps .wpd when it is installed (cost 2); before, a .wpd could not
be converted without LibreOffice. Password-protected files and WordPerfect 4.2 and earlier are refused.

WordPerfect 5.0 and 5.1 documents (.wpd, .wp5, .w51), which LibreOffice converted at run time until 16n and the
16k reader refused, are read by officeport's own 5.x reader (from WordPerfect Corporation's 5.1 Developer's
Toolkit), on the same routes as WordPerfect 6."""

from pathlib import Path

from ..errors import ConversionError, unreadable
from ..losses import loss
from ..registry import converter, note

WORD = {"docx", "docm", "dotx"}
PAGES = {"odt", "rtf", "doc", "dot", "hwp", "hwpx", "wpd"}  # OpenDocument text, RTF, Word 97-2003, Hangul and
# WordPerfect laid out by officeport's own readers
PAGES_MOVED = {"rtf", "hwp", "hwpx"}  # won or tied LibreOffice on every held-out measure (16c-2, 16j); odt didn't
REWRITTEN = {"docm", "dotx"}  # into .docx as a package rewrite
KINDS = {("docx", "odt"), ("docm", "odt"), ("dotx", "odt"), ("odt", "docx"),  # written from the document model
         ("docx", "rtf"), ("docm", "rtf"), ("dotx", "rtf"), ("odt", "rtf"), ("rtf", "docx"), ("rtf", "odt"),
         ("doc", "docx"), ("dot", "docx")}  # Word 97-2003 into .docx (M16 16f-2)
TEXT_KINDS = {"hwp", "hwpx", "wpd"}  # Hangul and WordPerfect into Word, OpenDocument text, RTF and plain text (16k)
KINDS |= {(src, dst) for src in TEXT_KINDS for dst in ("docx", "odt", "rtf", "txt")}
# None won or tied LibreOffice on every held-out measure (16c-3). rtf -> docx won every look measure under both
# renderers but keeps fewer headings, links, list items and notes than LibreOffice's own .docx, so it stays behind.
# Hangul is the exception (16k): LibreOffice made no .docx, .odt, .rtf or .txt from any of the 23 held-out files.
KINDS_MOVED: set = {(src, dst) for src in ("hwp", "hwpx") for dst in ("docx", "odt", "rtf", "txt")}
# Without LibreOffice these pairs went through HTML (bookport) or through PDF rebuilt as text, which reflow the page:
# on the held-out documents those old routes find 5 to 13 % of Word's lines in place, the writer 39 to 61 %. What the
# writer doesn't keep is said in the conversion report. Headings, links, shapes and charts are kept since M24.
_WRITTEN = [loss("Comments are left out, tracked changes come out as if accepted, and a table of contents and other "
                 "fields (but page numbers and links) become plain text", weight=0)]
_WRITTEN_RTF = [*_WRITTEN, loss("Charts become drawings: sharp at any size, but their numbers can't be edited", weight=0)]


def _report(report: dict) -> None:
    for family, used in report.get("fonts_missing", {}).items():
        note(f"Font not on this system: {family} ({used} used instead)")
    for name, count in report.get("unsupported", {}).items():
        note(f"Not laid out yet: {name} ({count})")


@converter(inputs=WORD, outputs={"pdf"})
def word_to_pdf(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Word pages aren't available: {exc}") from None
    try:
        report = officeport.convert(src, dst, kind=src_fmt)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    _report(report)


for _src in sorted(PAGES):
    converter(inputs={_src}, outputs={"pdf"}, cost=1 if _src in PAGES_MOVED else 2)(word_to_pdf)


# Plain text to PDF (M16 16n): the text as a Word document, a paragraph a line as it is (tabs and leading spaces
# kept), in Courier New 10 pt (the metrics of the Liberation Mono LibreOffice set it in) with 2 cm margins on the
# user's usual paper (Letter or A4, as LibreOffice picks by locale), laid out by officeport. Scored against LibreOffice's PDFs of 8 text files of different shapes
# (work/m16/txtpdf): every word and line start kept, as LibreOffice, where the old route (bookport's book layout,
# still the route for HTML) joined wrapped lines and lost letters outside its font.
_TEXT_DOCX = {
    "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.'
    'openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxml'
    'formats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override '
    'PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.'
    'document.main+xml"/></Types>',
    "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.'
    'openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
    'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
}
_TEXT_RUN = ('<w:rPr><w:rFonts w:ascii="Courier New" w:hAnsi="Courier New" w:eastAsia="Courier New" '
             'w:cs="Courier New"/><w:sz w:val="20"/><w:szCs w:val="20"/></w:rPr>')
_TEXT_PARA = '<w:pPr><w:spacing w:before="0" w:after="0" w:line="240" w:lineRule="auto"/></w:pPr>'
_NOT_XML = dict.fromkeys(c for c in range(32) if c not in (9, 10, 13))  # control characters XML can't hold
# Where Letter is the usual paper (CLDR's paperSize data); everywhere else A4, as LibreOffice chooses by locale.
_LETTER_REGIONS = frozenset({"US", "CA", "MX", "PH", "CL", "CO", "VE", "PR", "GT", "SV", "NI", "CR", "PA", "DO",
                             "BZ"})


def _letter_paper() -> bool:
    """Whether this user's usual paper is Letter: Windows' own regional setting, else the locale's region."""
    import os
    import sys
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(8)
            # LOCALE_NAME_USER_DEFAULT (None), LOCALE_IPAPERSIZE: "1" Letter, "5" Legal, "8" A3, "9" A4
            if ctypes.windll.kernel32.GetLocaleInfoEx(None, 0x100A, buf, len(buf)):
                return buf.value in ("1", "5")
        except (OSError, AttributeError):
            pass
    for var in ("LC_ALL", "LC_PAPER", "LANG"):
        value = os.environ.get(var, "")
        if value and value not in ("C", "POSIX"):
            region = value.split(".")[0].split("@")[0].partition("_")[2].upper()
            return region in _LETTER_REGIONS
    return False


def _text_docx(text: str, dst: Path) -> None:
    import zipfile
    from xml.sax.saxutils import escape
    lines = text.translate(_NOT_XML).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    paras = []
    for line in lines:
        runs = "<w:tab/>".join(f'<w:t xml:space="preserve">{escape(part)}</w:t>' for part in line.rstrip().split("\t"))
        paras.append(f"<w:p>{_TEXT_PARA}<w:r>{_TEXT_RUN}{runs}</w:r></w:p>")
    w, h = (12240, 15840) if _letter_paper() else (11906, 16838)  # twips: Letter, A4
    body = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxml'
            f'formats.org/wordprocessingml/2006/main"><w:body>{"".join(paras) or "<w:p/>"}<w:sectPr><w:pgSz '
            f'w:w="{w}" w:h="{h}"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" '
            'w:header="0" w:footer="0" w:gutter="0"/></w:sectPr></w:body></w:document>')
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        for name, part in _TEXT_DOCX.items():
            z.writestr(name, part)
        z.writestr("word/document.xml", body)


@converter(inputs={"txt"}, outputs={"pdf"})
def text_to_pdf(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    from ..textfile import read_text
    page = dst.with_name(f"{dst.stem}-text.docx")
    _text_docx(read_text(src), page)
    try:
        word_to_pdf(page, dst, "docx", "pdf")
    finally:
        page.unlink(missing_ok=True)


@converter(inputs=REWRITTEN, outputs={"docx"})
def word_to_docx(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport
    except Exception as exc:  # noqa: BLE001 - as above
        raise ConversionError(f"Word files can't be rewritten: {exc}") from None
    try:
        report = officeport.to_docx(src, dst)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    if report.get("removed") and src_fmt == "docm":
        count = len(report["removed"])
        note(f"Macros left out ({count} part{'' if count == 1 else 's'})")


def word_kinds(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport
    except Exception as exc:  # noqa: BLE001 - as above
        raise ConversionError(f"Word and OpenDocument files can't be written: {exc}") from None
    try:
        report = officeport.write_document(src, dst, kind=src_fmt, into=dst_fmt)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    for name, count in report.get("not_written", {}).items():
        note(f"Not written yet: {name} ({count})")
    if src_fmt in TEXT_KINDS:  # what these readers leave out (the others' readers keep what their writers can)
        for name, count in report.get("not_read", {}).items():
            note(f"Not read yet: {name} ({count})")


for _src, _dst in sorted(KINDS):
    converter(inputs={_src}, outputs={_dst}, cost=1 if (_src, _dst) in KINDS_MOVED else 2,
              notes=lambda s, d, o: _WRITTEN_RTF if d == "rtf" else _WRITTEN)(word_kinds)
