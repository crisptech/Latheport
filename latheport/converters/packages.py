"""PowerPoint and Excel files with macros, templates and slide shows rewritten as the plain document of their family
through officeport (no LibreOffice): .pptm, .potx and .ppsx as .pptx, .xlsm and .xltx as .xlsx. As 16c-2 did for
Word (wordpages.word_to_docx), it's a package rewrite: every part is kept byte for byte, the macro project and its
relationships and content types are left out, and the main part's content type becomes the plain document's. So
slides, charts, pictures, pivot tables and comments can't change; the workbook model the .xlsx came through before
(16d-1) left charts and pictures out.

A file officeport refuses goes, for a workbook, through the workbook model (sheets.sheet_convert, which says why
when it can't read it either); a presentation is refused with a sentence saying why (errors.unreadable)."""

from pathlib import Path

from ..errors import ConversionError, unreadable
from ..registry import converter, note

REWRITES = {"pptm": "pptx", "potx": "pptx", "ppsx": "pptx", "xlsm": "xlsx", "xltx": "xlsx"}


def _fallback(src: Path, dst: Path, src_fmt: str, dst_fmt: str, why: ConversionError) -> None:
    if dst_fmt == "xlsx":
        from .sheets import sheet_convert
        sheet_convert(src, dst, src_fmt, dst_fmt)
        return
    raise why from None


def office_rewrite(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        _fallback(src, dst, src_fmt, dst_fmt, ConversionError(f"Office files can't be rewritten: {exc}"))
        return
    try:
        report = (officeport.to_pptx if dst_fmt == "pptx" else officeport.to_xlsx)(src, dst)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        _fallback(src, dst, src_fmt, dst_fmt, unreadable(src_fmt, exc))
        return
    if report.get("removed") and src_fmt.endswith("m"):
        count = len(report["removed"])
        note(f"Macros left out ({count} part{'' if count == 1 else 's'})")


for _src, _dst in sorted(REWRITES.items()):
    converter(inputs={_src}, outputs={_dst})(office_rewrite)
