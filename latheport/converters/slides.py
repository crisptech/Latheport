"""PowerPoint presentations to PDF through officeport (M16 16e): .pptx, .pptm (its macros never run or kept), .potx
templates and .ppsx slide shows printed one page per shown slide at the slide's size, with real text, fonts embedded
as subsets, the masters' and layouts' placeholders and text styles, theme colours and fonts, preset and custom
shapes, gradients, pictures (SVG ones in vector), tables with their styles, charts and SmartArt drawn from the
pictures PowerPoint saves with them. What a deck needs that officeport doesn't draw yet is named in the conversion
report with how often it occurs. A file officeport refuses is refused with a sentence saying why (errors.unreadable).
LibreOffice is not used since 16n: the *_MOVED sets below keep the held-out verdicts against it, and a kind outside
its set keeps cost 2 (LibreOffice's route was 1), so no other route moved when LibreOffice went.

Judged against PowerPoint's own PDFs of public decks (officeport's benchmarks/scoring.py, the M4 scale): rules were
tuned on 25 decks and scored on a held-out set (work/m16/progress-16e.md). A kind in SLIDES_MOVED goes through
officeport even when LibreOffice is installed; the others would go through LibreOffice when it is installed and
through officeport when it is not (cost 2 against LibreOffice's 1, as 16d-2's spreadsheets). All four moved (one reader for the four package kinds): on the 28 held-out decks whose PDFs PowerPoint
saved itself, officeport wins or ties LibreOffice on every measure: page count 28 of 28 (tie), lines in place 88.5 %
against 84.2 %, slide starts 94.7 against 93.1 %, distance median of decks 1.06 pt against 3.56, p95 25.6 against
36.3, slide pictures 0.791 against 0.705 (worst quarter 0.628 against 0.546), PowerPoint's words found 99.1 against
97.4 %.

OpenDocument presentations (.odp, M16 16e-2) go the same way: officeport's ODF reader fills the same slide model, so
the drawing below it is shared. They have their own sets (ODP, ODP_MOVED) because their tests build a different
package. Judged on the 28 held-out decks saved by LibreOffice as .odp and scored against PowerPoint's PDFs of the
originals (LibreOffice reading a file it wrote itself), officeport wins or ties on every measure: page count 28 of
28 (tie), lines in place 87.6 % against 84.9 %, slide starts 94.4 against 93.6 %, distance median of decks 1.50 pt
against 3.00, p95 27.6 against 36.3, slide pictures 0.751 against 0.703 (worst quarter 0.551 against 0.545),
PowerPoint's words found 99.0 against 97.6 % (work/m16/progress-16e2.md), so .odp moved too.

OpenDocument drawings (.odg, M16 16h) are the same file with a drawing body (office:drawing, each page at its own
size): the same reader draws them. LibreOffice Draw is the program that writes them, so its own PDF is the truth and
officeport can only match it: .odg is not in ODG_MOVED, it was the route when LibreOffice was missing (cost 2)
(work/m16/progress-16h.md).

PowerPoint 97-2003 decks (.ppt, .pps; a .pot is detected as a .ppt; M16 16f) go the same way through officeport's
binary reader ([MS-PPT], [MS-ODRAW]), which fills the same slide model. Scored once on held-out decks against
PowerPoint's PDFs: on the 28 decks LibreOffice saved as .ppt officeport wins or ties every measure (lines in place 81.9 %
against 80.9 %, slide pictures 0.732 against 0.656), but on the 5 decks PowerPoint saved it loses lines in place (82.0
against 84.3 %), slide starts (98.0 against 100 %) and the worst quarter of slide pictures (0.583 against 0.602), so
.ppt is not in PPT_MOVED: LibreOffice first, officeport when it is missing (work/m16/progress-16f.md).

Visio drawings (.vsdx, M16 16g) go the same way through officeport's Visio reader ([MS-VSDX]): pages at their own
sizes with their background pages, shapes with their masters, styles and theme, geometry, lines and arrowheads,
fills, text blocks, groups and pictures, all written into the same slide model. Before, a .vsdx had no route at all
without LibreOffice. Visio's own PDFs of public drawings are scarce (3 found: 2 to tune on, 1 held out); on the held-out
one officeport wins every measure (lines in place 84.1 % against LibreOffice's 73.9 %, page picture 0.733 against
0.686), but against Visio's 100-pixel previews of 38 more held-out drawings LibreOffice scores higher (SSIM 0.328
against 0.220), so .vsdx is not in VSDX_MOVED: LibreOffice first, officeport when it is missing
(work/m16/progress-16g.md).

Every kind above except .odp is also written as an OpenDocument presentation (.odp, M16 16i) by officeport's .odp
writer (officeport.write_slides), from the same slide model: masters and layouts as master pages, shapes with their
paths, text with paragraph, text and list styles, pictures, tables, charts, backgrounds and notes. Scored once on
the held-out decks: our .odp drawn by LibreOffice against PowerPoint's PDFs, with LibreOffice's own conversion drawn
the same way as the bar. On the 28 PowerPoint files it ties lines in place (84.9 %) and wins p95 (33.0 against 36.3)
and words (98.4 against 97.6 %), but loses slide starts (92.3 against 93.6 %), the median (3.003 against 2.998),
slide pictures (0.685 against 0.686) and their worst quarter (0.515 against 0.531); on the 28 .ppt copies it loses
lines, starts, median and p95. Drawn by officeport's own reader it wins every measure on both sets, every file opens
in LibreOffice without a repair and reads back with its slides, text and pictures, but the gate is every measure
under LibreOffice, so ODP_WRITTEN_MOVED stays empty: LibreOffice first, officeport when it is missing (cost 2;
before, these pairs had no route without LibreOffice) (work/m16/progress-16i.md).

PowerPoint 97-2003 decks, OpenDocument presentations and drawings and Visio drawings (PPTX_WRITTEN) are written as
PowerPoint presentations (.pptx, M16 16o) by officeport's .pptx writer: the slide model is already PresentationML,
so each slide goes into a fresh package with its layout, master and theme, every part in the schema's order and
reached from a relationship, pictures, tables, charts (an .odp chart object's values as a chart part) and speaker
notes. The PresentationML kinds keep their package rewrite (packages.py). Scored once on held-out decks against
PowerPoint's PDFs of the originals, our .pptx drawn by officeport and by LibreOffice against LibreOffice's own
conversion drawn the same way: on 28 .ppt copies drawn by LibreOffice it is ahead on the median distance (3.71
against 4.12 pt) and level on pages and pictures (0.650 against 0.649) but behind on lines (80.4 against 80.6 %),
starts and words; on 28 .odp copies drawn by LibreOffice it is ahead on lines (85.3 against 83.9 %), p95 and words
(97.64 against 97.55 %) but behind on starts, the median and pictures (0.666 against 0.682). officeport draws our .pptx
exactly as it draws the source, so most of each gap is how the two programs read the source. Every file passes the
package checker (officeport.pptxwrite.check), opens in LibreOffice without a repair and reads back with its slides,
text and pictures. Not every measure won or tied, so PPTX_WRITTEN_MOVED stays empty (cost 2); before 16o these pairs
were formats.NOT_YET sentences (work/m16/progress-16o.md)."""

from pathlib import Path

from ..errors import ConversionError, unreadable
from ..losses import loss
from ..registry import converter, note

SLIDES = {"pptx", "pptm", "potx", "ppsx"}
SLIDES_MOVED = {"pptx", "pptm", "potx", "ppsx"}  # won or tied LibreOffice on every held-out measure (16e)
ODP = {"odp"}
ODP_MOVED = {"odp"}  # won or tied LibreOffice on every held-out measure (16e-2)
ODG = {"odg"}  # OpenDocument drawings: the .odp reader with the drawing body (16h)
ODG_MOVED: set = set()  # not moved: LibreOffice Draw writes these, so its own PDF is the truth and can only be matched
PPT = {"ppt", "pps"}  # PowerPoint 97-2003 (a .pot is read as a .ppt), officeport's binary reader (16f)
PPT_MOVED: set = set()  # not moved: it lost held-out measures to LibreOffice (16f)
VSDX = {"vsdx"}  # Visio drawings, officeport's Visio reader (16g)
VSDX_MOVED: set = set()  # not moved: Visio's previews of the held-out drawings favour LibreOffice (16g)
ODP_WRITTEN = {"pptx", "pptm", "potx", "ppsx", "ppt", "pps", "vsdx", "odg"}  # written as .odp by officeport (16i)
ODP_WRITTEN_MOVED: set = set()  # not moved: drawn by LibreOffice it lost held-out measures to LibreOffice's own (16i)
PPTX_WRITTEN = {"ppt", "pps", "odp", "odg", "vsdx"}  # written as .pptx by officeport (16o); the PresentationML kinds
# go to .pptx as a package rewrite (packages.py)
PPTX_WRITTEN_MOVED: set = set()  # set by 16o's held-out verdict


def _report(report: dict) -> None:
    for family, used in report.get("fonts_missing", {}).items():
        note(f"Font not on this system: {family} ({used} used instead)")
    for name, count in report.get("unsupported", {}).items():
        note(f"Not drawn yet: {name} ({count})")


def slides_to_pdf(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Slide pages aren't available: {exc}") from None
    try:
        report = officeport.convert_slides(src, dst, src_fmt)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    _report(report)


for _src in sorted(SLIDES | ODP | ODG | PPT | VSDX):
    converter(inputs={_src}, outputs={"pdf"},
              cost=1 if _src in SLIDES_MOVED | ODP_MOVED | ODG_MOVED | PPT_MOVED | VSDX_MOVED else 2)(slides_to_pdf)


DRAWN_PAGE_COST = 4  # dearer than odg -> pdf -> png (3): a drawing to a picture keeps every page that way


def drawing_to_png(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    """The first page of a drawing as one PNG, so the picture can go on to formats a PDF's pages can't reach in the
    three kinds a route may cross (video, EXR, HDR, JXL). officeport draws the page into a PDF and PDFium renders it
    the way pdf.pages_to_images does; a drawing to PNG itself still goes through the PDF, with every page."""
    from .. import pdfium
    from . import pdf
    pages = dst.with_name(f"{dst.stem}-pages.pdf")
    slides_to_pdf(src, pages, src_fmt, "pdf")
    with pdfium.opened(pages) as doc:
        if len(doc) > 1:
            note(f"Only the first of {len(doc)} pages is drawn", ("pages",))
        pdf._save_page(doc[0], dst, "png")


for _src in sorted(ODG | VSDX):
    converter(inputs={_src}, outputs={"png"}, cost=DRAWN_PAGE_COST,
              notes=lambda s, d, o: [loss("Only the first page is drawn", "pages", affects=("pages",))])(drawing_to_png)


def slides_to_odp(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Writing OpenDocument presentations isn't available: {exc}") from None
    try:
        report = officeport.write_slides(src, dst, src_fmt, dst_fmt)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    for name, count in report.get("not_written", {}).items():
        note(f"Not written yet: {name} ({count})")


for _src in sorted(ODP_WRITTEN):
    converter(inputs={_src}, outputs={"odp"}, cost=1 if _src in ODP_WRITTEN_MOVED else 2)(slides_to_odp)


def slides_to_pptx(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Writing PowerPoint presentations isn't available: {exc}") from None
    try:
        report = officeport.write_slides(src, dst, src_fmt, "pptx")
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    for name, count in report.get("not_written", {}).items():
        note(f"Not written yet: {name} ({count})")


for _src in sorted(PPTX_WRITTEN):
    converter(inputs={_src}, outputs={"pptx"}, cost=1 if _src in PPTX_WRITTEN_MOVED else 2)(slides_to_pptx)
