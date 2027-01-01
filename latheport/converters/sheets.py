"""Spreadsheets into each other through officeport's workbook model (no LibreOffice): Excel workbooks (.xlsx,
.xlsm with its macros left out, .xltx templates, .xlsb binary workbooks), OpenDocument spreadsheets, CSV and dBASE
tables into .xlsx, .ods and .csv (.xlsm and .xltx into .xlsx are packages.py's rewrite first). Cells keep their values, types, formulas with their results, number formats,
fonts, fills, borders, alignment, merged ranges, column widths, row heights, hidden rows, columns and sheets, frozen
panes and defined names. A file officeport refuses is refused with a sentence saying why (errors.unreadable).

Measured against LibreOffice in M16 16d-1 (benchmarks/scorecard/m16_sheets.py makes the test set,
m16_sheetscore.py measures)."""

from pathlib import Path

from ..errors import ConversionError, unreadable
from ..losses import loss
from ..registry import converter, note

# The pairs that moved: each won or tied LibreOffice on content, time and memory, and on the look except where a
# reason is written here (16d-1, work/m16/results-16d1.md):
# - xlsm and xltx -> xlsx moved again (2026-12-08) to packages.py, a package rewrite that keeps every part (charts and
#   pictures too); this model is its fallback. Through the model they scored 0.985 against 1.000 (LibreOffice lays
#   out an xlsx 0.25 pt lower when its docProps/app.xml doesn't name Microsoft Excel).
# - csv and dbf: their look is LibreOffice's own reading of the file (no widths, fonts or page in the source), so
#   it is shown and not judged.
PAIRS = {
    "csv": {"ods"},
    "dbf": {"csv", "ods", "xlsx"},
    "ods": {"csv", "xlsx"},
    "xlsb": {"csv", "ods", "xlsx"},
    "xlsm": {"csv", "ods"},  # into xlsx: packages.py
    "xlsx": {"ods"},
    "xltx": {"csv", "ods"},  # into xlsx: packages.py
}


def _read(src: Path, src_fmt: str):
    from officeport import sheet
    if src_fmt == "csv":
        from officeport.sheet import textsheet

        from ..textfile import read_text
        return textsheet.read(src, text=read_text(src))
    return sheet.read(src, src_fmt)


def sheet_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        from officeport import (  # loads typeport.dll: a build without it raises here
            OfficeportError,
            sheet,
        )
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Spreadsheets aren't available: {exc}") from None
    try:
        wb = _read(src, src_fmt)
        sheet.write(wb, dst, dst_fmt)
    except OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    for line in wb.lost:
        note(line)
    if dst_fmt == "csv" and len(wb.sheets) > 1:
        note("CSV holds one sheet: the first is kept, the others are left out")


for _src, _outs in PAIRS.items():
    converter(inputs={_src}, outputs=_outs)(sheet_convert)


# Spreadsheets to PDF (M16 16d-2): officeport prints the workbook model the way a spreadsheet application does (page
# setup, print areas and titles, breaks, scaling and fit to pages, headers and footers, number formats as shown,
# text running over, merged cells, pictures, charts, right-to-left sheets), with real text and fonts as subsets.
# Judged against Excel's own PDFs (benchmarks/scorecard/m16_sheetpages.py). A kind in PDF_MOVED won or tied
# LibreOffice on every held-out measure (cost 1); the others lost some and kept cost 2, which LibreOffice's route
# beat until 2.0 took LibreOffice out (16n): the cost stays so no other route moves. See work/m16/progress-16d2.md.
# Excel 97-2003 (.xls, M16 16f): officeport.sheet.xls reads the BIFF8 workbook.
PDF_KINDS = {"csv", "dbf", "ods", "xls", "xlsb", "xlsm", "xlsx", "xltx"}
PDF_MOVED: set = set()


def sheet_to_pdf(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    try:
        import officeport  # loads typeport.dll: a build without it, or a broken one, raises here
    except Exception as exc:  # noqa: BLE001 - typeport's own error or an OSError, before officeport can say
        raise ConversionError(f"Spreadsheet pages aren't available: {exc}") from None
    try:
        wb = _read(src, src_fmt)
        report = officeport.convert_workbook(wb, dst, src, src_fmt, src.name)
    except officeport.OfficeportError as exc:
        dst.unlink(missing_ok=True)
        raise unreadable(src_fmt, exc) from None
    for family, used in report.get("fonts_missing", {}).items():
        note(f"Font not on this system: {family} ({used} used instead)")
    for name, count in report.get("unsupported", {}).items():
        said = name.endswith("left out") or " kept as " in name  # a sentence of its own already
        note(f"{name} ({count})" if said else f"Not laid out yet: {name} ({count})")


for _src in sorted(PDF_KINDS):
    converter(inputs={_src}, outputs={"pdf"}, cost=1 if _src in PDF_MOVED else 2)(sheet_to_pdf)


# Excel 97-2003 into .xlsx (M16 16f-2): officeport.sheet.xls reads the BIFF8 workbook, the model's writer saves the
# .xlsx (cost 2, as when LibreOffice was still first). What the reader does not carry over yet is said in the
# conversion report.
XLS_KINDS = {("xls", "xlsx")}
_XLS_WRITTEN = [loss("Macros and form controls are left out", weight=0)]
for _src, _dst in sorted(XLS_KINDS):
    converter(inputs={_src}, outputs={_dst}, cost=2, notes=lambda s, d, o: _XLS_WRITTEN)(sheet_convert)
