# ruff: noqa: DTZ001, ISC004 - Excel cells hold naive datetimes, and the raw SpreadsheetML rows are long
# string pieces joined on purpose
"""Makes the generated .xlsx set for the openpyxl removal (run with the project venv: gen_set.py OUTDIR).

Part by openpyxl (the independent maker), part as raw SpreadsheetML written by hand, so that cached formula values,
numbers stored as "1.0" or "1E3", error cells, inline strings, the 1904 system and sheets with no dimension tag are
all in the set (openpyxl writes none of those)."""

import datetime as dt
import sys
import zipfile
from pathlib import Path

from openpyxl import Workbook

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def by_openpyxl(out: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Types"
    ws.append(["kind", "value", "note"])
    rows = [
        ("int", 42, "plain"), ("negative int", -7, ""), ("float", 3.14159, ""), ("float .1", 0.1, ""),
        ("whole float", 5.0, "written 5"), ("big int", 2 ** 60, "past 2**53"), ("15 digits", 123456789012345, ""),
        ("huge float", 1.5e20, ""), ("tiny float", 1.5e-9, ""), ("true", True, ""), ("false", False, ""),
        ("string", "hello", ""), ("unicode", "café 中文 \U0001f600", ""), ("leading space", "  pad", ""),
        ("newline", "a\nb", ""), ("empty string", "", ""), ("numeric text", "007", ""), ("long", "x" * 5000, ""),
        ("date", dt.date(2026, 12, 13), ""), ("datetime", dt.datetime(2026, 12, 13, 8, 30, 15), ""),
        ("midnight dt", dt.datetime(2026, 1, 1, 0, 0, 0), ""), ("ancient", dt.datetime(1900, 3, 1), ""),
        ("time", dt.time(8, 30, 15), ""), ("noon", dt.time(12, 0), ""), ("elapsed", dt.timedelta(hours=30, minutes=5), ""),
        ("blank", None, "next is none"),
    ]
    for r in rows:
        ws.append(list(r))
    ws["B30"], ws["C30"] = 0.256, "percent"
    ws["B30"].number_format = "0%"
    ws["B31"], ws["C31"] = 1234.5, "currency"
    ws["B31"].number_format = '"$"#,##0.00'
    ws["B32"], ws["C32"] = 1234.5, "euro"
    ws["B32"].number_format = '[$€-407] #,##0.00'
    ws["B33"], ws["C33"] = 46000.5, "number as date fmt"
    ws["B33"].number_format = "yyyy-mm-dd hh:mm"
    ws["B34"], ws["C34"] = 0.75, "time fmt h:mm"
    ws["B34"].number_format = "h:mm"
    ws["B35"], ws["C35"] = 1.5, "elapsed fmt [h]:mm"
    ws["B35"].number_format = "[h]:mm"
    ws["B36"], ws["C36"] = 7, "int with 0.00"
    ws["B36"].number_format = "0.00"
    ws["B37"], ws["C37"] = 45000, "int as date"
    ws["B37"].number_format = "d-mmm-yy"
    ws["B38"], ws["C38"] = 0.5, "fraction"
    ws["B38"].number_format = "# ?/?"
    ws["B39"], ws["C39"] = 1e6, "scientific"
    ws["B39"].number_format = "0.00E+00"
    ws["B40"], ws["C40"] = 12345, "text fmt"
    ws["B40"].number_format = "@"
    ws["B41"], ws["C41"] = 3, "mm:ss"
    ws["B41"].number_format = "mm:ss"
    ws["B42"], ws["C42"] = 0.04, "am/pm"
    ws["B42"].number_format = "h:mm AM/PM"
    wb.save(out / "types.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Gaps"
    ws["B2"], ws["C2"], ws["E2"] = "name", "qty", "last"
    ws["B3"], ws["C3"], ws["E3"] = "a", 1, "x"
    ws["B5"], ws["E5"] = "c", "z"
    ws["B8"], ws["C8"] = "d", 4
    ws["G10"] = "far"
    wb.save(out / "gaps.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Merged"
    ws.append(["group", "a", "b"])
    ws.append(["g1", 1, 2])
    ws.append([None, 3, 4])
    ws.merge_cells("A2:A3")
    ws.merge_cells("B5:C6")
    ws["B5"] = "wide"
    ws.append([])
    wb.save(out / "merged.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "One"
    ws.append(["id", "name"])
    ws.append([1, "x"])
    w2 = wb.create_sheet("Two words")
    w2.append(["a", "b", "a"])
    w2.append([1, 2, 3])
    w3 = wb.create_sheet("Hidden")
    w3.append(["h"])
    w3.append([9])
    w3.sheet_state = "hidden"
    w4 = wb.create_sheet("E" * 31)
    w4.append(["k"])
    w4.append(["v"])
    wb.create_sheet("Empty")
    w6 = wb.create_sheet("Unicode é中")
    w6.append(["é", "中", None])
    w6.append(["a", "b", "c"])
    wb.save(out / "several.xlsx")

    wb = Workbook()
    wb.active.title = "Only"
    wb.save(out / "emptybook.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Header holes"
    ws.append([None, "b", None, 5, ""])
    ws.append([1, 2, 3, 4, 5])
    ws.append(["dup", "dup", "dup", "x", "x"])
    wb.save(out / "headers.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Big"
    ws.append(["id", "name", "score", "when", "flag", "text"])
    base = dt.datetime(2026, 1, 1)
    for i in range(50_000):
        ws.append([i, f"name {i}", i * 0.37, base + dt.timedelta(minutes=i), i % 2 == 0, f"line {i % 977} é"])
    wb.save(out / "big50k.xlsx")

    wb = Workbook()
    ws = wb.active
    ws.title = "Small"
    ws.append(["id", "name", "price"])
    for i in range(20):
        ws.append([i, f"item {i}", i * 1.25])
    wb.save(out / "small.xlsx")


def dimension(data: str) -> str:
    """The <dimension> element a real writer puts first: the used range of the cell references in data."""
    import re

    from openpyxl.utils import column_index_from_string, get_column_letter
    refs = re.findall(r'<c r="([A-Z]+)(\d+)"', data)
    if not refs:
        return ""
    cols = [column_index_from_string(c) for c, _ in refs]
    rows = [int(r) for _, r in refs]
    return f'<dimension ref="{get_column_letter(min(cols))}{min(rows)}:{get_column_letter(max(cols))}{max(rows)}"/>'


def raw(out: Path, name: str, sheets: list[tuple[str, str]], styles: str, date1904: bool = False,
        shared: list[str] | None = None, dim: bool = True) -> None:
    """sheets: (name, <sheetData> xml); styles: the cellXfs xml inside (xf 0 is General, then as given)."""
    sst = shared or []
    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/'
        'package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.'
        'relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml"'
        ' ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-'
                  'officedocument.spreadsheetml.worksheet+xml"/>' for i in range(1, len(sheets) + 1))
        + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.'
        'styles+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="{NS}" xmlns:r="{RNS}">'
        + ('<workbookPr date1904="1"/>' if date1904 else "") + "<sheets>"
        + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, (n, _) in enumerate(sheets, 1))
        + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.'
        'openxmlformats.org/package/2006/relationships">'
        + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
                  f'worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1))
        + f'<Relationship Id="rId{len(sheets) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/styles" Target="styles.xml"/>'
        f'<Relationship Id="rId{len(sheets) + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
        'relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
        "xl/styles.xml": f'<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="{NS}"><numFmts count="3">'
        '<numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd"/><numFmt numFmtId="165" formatCode="[h]:mm:ss"/>'
        '<numFmt numFmtId="166" formatCode="0.0%"/></numFmts><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts><fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
        '</fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs>'
        f"<cellXfs>{styles}</cellXfs></styleSheet>",
        "xl/sharedStrings.xml": f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="{NS}">'
        + "".join(f'<si><t xml:space="preserve">{s}</t></si>' for s in sst) + "</sst>",
    }
    for i, (_, data) in enumerate(sheets, 1):
        parts[f"xl/worksheets/sheet{i}.xml"] = (f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="{NS}">'
                                                f"{dimension(data) if dim else ''}<sheetData>{data}</sheetData></worksheet>")
    with zipfile.ZipFile(out / name, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in parts.items():
            z.writestr(k, v)


# xf ids: 0 General, 1 date (14), 2 yyyy-mm-dd (164), 3 time h:mm (20), 4 [h]:mm:ss (165), 5 percent 0% (9),
# 6 0.00 (2), 7 datetime (22), 8 text (49), 9 0.0% (166), 10 h:mm:ss AM/PM (19)
XFS = "".join(f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
              for n in (0, 14, 164, 20, 165, 9, 2, 22, 49, 166, 19))


def raws(out: Path) -> None:
    rows_formula = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>3</v></c><c r="B2"><v>3</v></c><c r="C2"><f>1+2</f><v>3</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>4</v></c><c r="B3"><v>1.5</v></c><c r="C3"><f>B3*2</f><v>3</v></c></row>'
        '<row r="4"><c r="A4" t="s"><v>5</v></c><c r="B4" t="str"><f>"a"&amp;"b"</f><v>ab</v></c><c r="C4" t="b"><f>1=1</f>'
        '<v>1</v></c></row>'
        '<row r="5"><c r="A5" t="s"><v>6</v></c><c r="B5" t="e"><f>1/0</f><v>#DIV/0!</v></c><c r="C5" t="e"><v>#N/A</v></c></row>'
        '<row r="6"><c r="A6" t="s"><v>7</v></c><c r="B6"><f>SUM(B2:B3)</f></c><c r="C6"><f>NOW()</f><v>46000.25</v></c></row>'
        '<row r="7"><c r="A7" t="s"><v>8</v></c><c r="B7" s="2"><f>DATE(2026,1,2)</f><v>46024</v></c></row>')
    raw(out, "formulas.xlsx", [("Cached", rows_formula)], XFS,
        shared=["label", "num", "formula", "sum", "half", "text and bool", "errors", "no cached value", "date formula"])

    nums = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        + "".join(f'<row r="{i}"><c r="A{i}" t="s"><v>{i}</v></c><c r="B{i}"{s}><v>{v}</v></c></row>'
                  for i, (v, s) in enumerate([
                      ("1", ""), ("1.0", ""), ("1E3", ""), ("1e3", ""), ("-0", ""), ("0.1", ""), ("100000000000000000000", ""),
                      ("12345678901234567890", ""), ("9007199254740993", ""), ("1.7976931348623157E308", ""),
                      ("2.5E-5", ""), ("46000", ' s="1"'), ("46000.0", ' s="1"'), ("46000.75", ' s="2"'),
                      ("0.5", ' s="3"'), ("0.5", ' s="10"'), ("1.5", ' s="4"'), ("0.25", ' s="5"'), ("0.123", ' s="9"'),
                      ("46000.5", ' s="7"'), ("0", ' s="1"'), ("0", ' s="3"'), ("-1", ' s="1"'), ("60", ' s="1"'),
                      ("59", ' s="1"'), ("61", ' s="1"'), ("3000000", ' s="1"'), ("2958465", ' s="1"'),
                      ("1", ' s="8"'), ("12", ' s="6"'), ("1", ' s="3"'), ("2", ' s="4"')], 2)))
    raw(out, "numbers.xlsx", [("Numbers", nums)], XFS, shared=[f"row {i}" for i in range(40)])

    raw(out, "date1904.xlsx", [("D", '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                                     '<row r="2"><c r="A2"><v>1000</v></c><c r="B2" s="1"><v>1000</v></c></row>'
                                     '<row r="3"><c r="A3" s="1"><v>0</v></c><c r="B3" s="7"><v>40000.5</v></c></row>')],
        XFS, date1904=True, shared=["plain", "date"])

    strings = (
        '<row r="1"><c r="A1" t="inlineStr"><is><t>inline</t></is></c><c r="B1" t="inlineStr"><is><r><t>rich </t></r>'
        '<r><t>text</t></r></is></c><c r="C1" t="s"><v>0</v></c></row>'
        '<row r="2"><c r="A2" t="str"><v></v></c><c r="B2" t="s"><v>1</v></c><c r="C2" t="s"><v>2</v></c></row>'
        '<row r="3"><c r="A3" t="d"><v>2026-03-04T05:06:07</v></c><c r="B3" t="d"><v>2026-03-04</v></c>'
        '<c r="C3" t="b"><v>0</v></c></row>'
        '<row r="4"><c r="A4" t="s"><v>3</v></c><c r="B4" t="s"><v>4</v></c></row>')
    raw(out, "strings.xlsx", [("S", strings)], XFS, shared=["shared é", "  spaced  ", "a\nb", "_x0041_ escaped", "&lt;tag&gt; &amp;"])

    nodim = ('<row r="2"><c r="B2" t="s"><v>0</v></c><c r="D2" t="s"><v>1</v></c></row>'
             '<row r="4"><c r="B4"><v>1</v></c><c r="D4"><v>2</v></c><c r="F4"><v>3</v></c></row>')
    raw(out, "nodim.xlsx", [("N", nodim), ("Second", '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                                                   '<row r="2"><c r="A2"><v>1</v></c></row>')], XFS, shared=["h1", "h2"], dim=False)

    raw(out, "trailing.xlsx", [("T", '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1"/>'
                                     '<c r="D1"/></row><row r="2"><c r="A2"><v>1</v></c><c r="B2"><v>2</v></c>'
                                     '<c r="C2"/><c r="D2" s="1"/></row>')], XFS, shared=["a", "b"])


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    by_openpyxl(out)
    raws(out)
    print(sorted(p.name for p in out.iterdir()))
