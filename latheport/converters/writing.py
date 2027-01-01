"""Markup languages and scanned books via bookport (no Pandoc, no DjVuLibre): LaTeX,
reStructuredText, Org, AsciiDoc, MediaWiki, Typst, DocBook, man pages and Textile to and from
Markdown, HTML, Word, OpenDocument and EPUB; Markdown and HTML to Word and OpenDocument; DjVu to PDF
(searchable) and to text; Windows metafiles (EMF, EMF+, WMF) to PDF, SVG and PNG.

A document may pull in pictures, included files and a bibliography only from its own folder or one
level up (bookport.limits.safe_path); anything else is left out and the report says so. Text
outputs that refer to pictures come back as a folder: the document and an images folder."""

from pathlib import Path

from ..errors import ConversionError, unreadable
from ..losses import loss
from ..registry import converter, note

MARKUP = {"tex", "rst", "org", "adoc", "wiki", "typ", "dbk", "man", "textile"}
HUB = {"md", "html", "docx", "odt", "epub"}
TEXT_OUT = MARKUP  # end results written as text: their pictures go beside them, in a folder


def _read(src: Path, fmt: str):
    import bookport
    try:
        book = bookport.read(src, fmt)
    except bookport.BookportError as exc:
        raise ConversionError(str(exc)) from None
    for line in getattr(book, "lost", ()):
        note(line)
    return book


def _write(book, dst: Path, fmt: str) -> Path:
    import bookport
    from bookport.registry import write_options
    if fmt not in TEXT_OUT or not book.images() or "pictures" not in write_options(fmt):
        try:
            book.write(dst, fmt)
        except bookport.BookportError as exc:
            raise ConversionError(str(exc)) from None
        return dst
    work = dst.parent / "_doc"
    work.mkdir()
    try:
        book.write(work / dst.name, fmt, pictures=True)
    except bookport.BookportError as exc:
        raise ConversionError(str(exc)) from None
    files = list(work.iterdir())
    if len(files) == 1:
        files[0].rename(dst)
        return dst
    folder = dst.parent / f"{dst.stem} ({fmt})"
    work.rename(folder)
    note(f"{fmt.upper()} is text: its pictures are in an images folder beside it")
    return folder


def _notes(src: str, dst: str, opts: dict) -> list:
    if dst == "man":
        return [loss("man pages hold text only: pictures are left out", "pictures", weight=0)]
    return []


# a markup language is where a route ends (it may be a folder with pictures): never a step on the way
@converter(inputs=MARKUP, outputs=HUB, notes=_notes)
@converter(inputs=MARKUP | HUB, outputs=MARKUP, notes=_notes, terminal=True)
@converter(inputs={"md", "html"}, outputs={"docx", "odt"})
def markup_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> Path:
    return _write(_read(src, src_fmt), dst, dst_fmt)


# Word, OpenDocument, RTF, plain text, HTML and Markdown among each other, and PDF to Word and OpenDocument: bookport
# reads and writes them; a file bookport can't read is refused with a sentence saying why (errors.unreadable).
# Measured against LibreOffice in M16 16a (benchmarks/scorecard/m16_measure.py).
PAGES = {
    "docx": {"txt"},
    "docm": {"txt"},
    "dotx": {"txt"},
    "odt": {"txt", "html", "md"},
    "rtf": {"txt", "html", "md"},
    "txt": {"docx", "odt", "rtf", "html", "md"},
    "html": {"rtf"},
    "md": {"rtf", "txt"},
}
# Word, OpenDocument and RTF into each other are officeport's (wordpages.py, 16c): bookport keeps the words, tables
# and links but reflows the page (fonts, headers and footers, text boxes, page numbers go). Out of them into text, HTML or Markdown, and into them from plain text, there is no page to keep. A .docm
# or .dotx into .docx is a package rewrite through officeport since 16c-2 (wordpages.py), not a bookport route.
WORD_KINDS_KEPT = {"docx": {"odt", "rtf"}, "docm": {"odt", "rtf"}, "dotx": {"odt", "rtf"},
                   "odt": {"docx", "rtf"}, "rtf": {"docx", "odt"}}
_READ_AS = {"docm": "docx", "dotx": "docx"}  # a Word file with macros, or a template: the same zip (macros left out)
_PDF_REBUILT = [loss("The PDF is rebuilt as editable text: the layout may shift", weight=0)]


def _plain_text(src: Path, step: Path):
    """A text file as a document, line by line as it is (LibreOffice's way): bookport's own text reader is for books
    (it joins wrapped lines, finds chapters and reads Markdown), which a .txt turned into a Word file shouldn't get."""
    import html

    import bookport

    from ..textfile import read_text
    lines = read_text(src).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    paras = []
    for line in lines:
        text = html.escape(line.rstrip().expandtabs(4))
        lead = len(text) - len(text.lstrip(" "))
        paras.append(f"<p>{'&#160;' * lead}{text.lstrip(' ')}</p>")
    page = step / "_text.html"
    page.write_text(f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{html.escape(src.stem)}</title></head>'
                    f"<body>{''.join(paras)}</body></html>", encoding="utf-8")
    try:
        return bookport.read(page, "html", follow_links=False)
    finally:
        page.unlink()


def _page_read(src: Path, src_fmt: str, step: Path):
    import bookport
    if src_fmt == "txt":
        return _plain_text(src, step)
    if src_fmt == "html":  # this one page: an HTML file's links to other pages stay links
        book = bookport.read(src, "html", follow_links=False)
    else:
        book = bookport.read(src, _READ_AS.get(src_fmt, src_fmt))
    for line in getattr(book, "lost", ()):
        note(line)
    return book


def page_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    import bookport
    try:
        book = _page_read(src, src_fmt, dst.parent)
        book.write(dst, dst_fmt)
    except bookport.BookportError as exc:
        if src_fmt == "md":
            raise ConversionError(str(exc)) from None
        raise unreadable(src_fmt, exc) from None


for _src, _outs in PAGES.items():
    converter(inputs={_src}, outputs=_outs)(page_convert)
# an ODT made from a PDF is an end result; routes onward take the DOCX
converter(inputs={"pdf"}, outputs={"docx"}, cost=2, first_only=True, notes=lambda s, d, o: _PDF_REBUILT)(page_convert)
converter(inputs={"pdf"}, outputs={"odt"}, cost=2, terminal=True, notes=lambda s, d, o: _PDF_REBUILT)(page_convert)


# Windows metafiles: bookport draws them (its own EMF, EMF+ and WMF reader, M16 16b): PDF and SVG keep the shapes and
# the text as text; PNG is that PDF drawn by PDFium. A file bookport refuses is refused with a sentence saying why
# (measured in benchmarks/scorecard/m16_meta.py).
METAFILE = {"emf", "wmf"}
METAFILE_DPI = 150  # PNG: as PDF pages are drawn as pictures (pdf.PDF_DPI)
_METAFILE_NOTES = ("Records not drawn", "EMF+ records not drawn", "Fonts not on this system")


def _metafile_options(src: str, dst: str) -> tuple:
    return ("dpi",) if dst == "png" else ()


@converter(inputs=METAFILE, outputs={"png", "svg"}, options=_metafile_options)
@converter(inputs=METAFILE, outputs={"pdf"}, terminal=True)
def metafile_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    import bookport
    from bookport import metafile

    from ..registry import option
    lines: list[str] = []
    try:
        if dst_fmt == "svg":
            metafile.to_svg(src, dst, lines)
        elif dst_fmt == "pdf":
            metafile.to_pdf(src, dst, lines)
        else:
            _metafile_png(metafile.to_pdf(src, None, lines), dst, int(option("dpi", METAFILE_DPI)))
    except bookport.BookportError as exc:
        raise unreadable(src_fmt, exc) from None
    for line in lines:  # what wasn't drawn; the counts of what was drawn another way stay out of the report
        if line.startswith(_METAFILE_NOTES) or " left out" in line:
            note(line)


def _metafile_png(pdf: bytes, dst: Path, dpi: int) -> None:
    from .. import pdfium
    with pdfium.opened(pdf, dst.name) as doc:
        pdfium.render(doc[0], dpi / 72).save(dst, "PNG", dpi=(dpi, dpi))


@converter(inputs={"djvu"}, outputs={"pdf"})
@converter(inputs={"djvu"}, outputs={"txt"}, terminal=True)
def djvu_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    import bookport
    from bookport import djvu
    try:
        if dst_fmt == "pdf":
            djvu.to_pdf(src, dst)
            return
        text = djvu.to_text(src)
    except bookport.BookportError as exc:
        raise ConversionError(str(exc)) from None
    if not text.strip():
        raise ConversionError("This DjVu file has no text layer (it was scanned without OCR)")
    dst.write_text(text, encoding="utf-8")
