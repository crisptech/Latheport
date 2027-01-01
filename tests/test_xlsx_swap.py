"""data.py reads and writes .xlsx with officeport, and openpyxl is gone from the app.

openpyxl stays in the dev extra as the second opinion: it makes some of the files read here and reads back every
file written here, so the two sides are never one library's view of itself."""

import ast
import datetime as dt
import sys
import types
import zipfile
from pathlib import Path

import pytest

from latheport.converters import data

openpyxl = pytest.importorskip("openpyxl")

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def raw_xlsx(path: Path, sheet_data: str, shared: tuple = (), dimension: str = "") -> Path:
    """A one-sheet workbook written by hand (openpyxl writes no cached formula values). Cell styles: 1 is a date,
    2 a time of day, 3 an elapsed time, 4 a percentage."""
    parts = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
        'content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName='
        '"/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.'
        'styles+xml"/><Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-'
        'officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
        "_rels/.rels": f'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
        f'relationships"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml": f'<?xml version="1.0"?><workbook xmlns="{NS}" xmlns:r="{RNS}"><sheets><sheet name="Cached" '
        'sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
        f'package/2006/relationships"><Relationship Id="rId1" Type="{REL}/worksheet" Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{REL}/styles" Target="styles.xml"/><Relationship Id="rId3" '
        f'Type="{REL}/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
        "xl/styles.xml": f'<?xml version="1.0"?><styleSheet xmlns="{NS}"><numFmts count="1"><numFmt numFmtId="165" '
        'formatCode="[h]:mm:ss"/></numFmts><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/>'
        '</fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs>'
        + "".join(f'<xf numFmtId="{n}" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>' for n in (0, 22, 20, 165, 9))
        + "</cellXfs></styleSheet>",
        "xl/sharedStrings.xml": f'<?xml version="1.0"?><sst xmlns="{NS}">'
        + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>",
        "xl/worksheets/sheet1.xml": f'<?xml version="1.0"?><worksheet xmlns="{NS}">{dimension}<sheetData>{sheet_data}'
        "</sheetData></worksheet>",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in parts.items():
            z.writestr(name, body)
    return path


def typed(rows) -> list:
    """Values with their types, so 1 and 1.0 and True are told apart (they compare equal in Python)."""
    return [{k: (type(v).__name__, v) for k, v in r.items()} for r in rows]


# ---- reading: what each kind of cell comes out as

KINDS = [
    ("int", 42, ("int", 42)), ("negative", -7, ("int", -7)), ("float", 3.14159, ("float", 3.14159)),
    ("whole float", 5.0, ("int", 5)), ("big float", 1.5e20, ("float", 1.5e20)), ("true", True, ("bool", True)),
    ("false", False, ("bool", False)), ("text", "café 中文", ("str", "café 中文")),
    ("padded", "  pad  ", ("str", "  pad  ")), ("number text", "007", ("str", "007")),
    ("date", dt.date(2026, 12, 13), ("str", "2026-12-13T00:00:00")),
    ("datetime", dt.datetime(2026, 12, 13, 8, 30, 15), ("str", "2026-12-13T08:30:15")),  # noqa: DTZ001
    ("time", dt.time(8, 30, 15), ("str", "08:30:15")),
    ("elapsed", dt.timedelta(hours=30, minutes=5), ("timedelta", dt.timedelta(hours=30, minutes=5))),
    ("blank", None, ("NoneType", None)),
]


def kinds_book(tmp_path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Kinds"
    ws.append(["kind", "value"])
    for label, value, _ in KINDS:
        ws.append([label, value])
    ws.append(["percent", 0.256])
    ws.cell(ws.max_row, 2).number_format = "0%"
    ws.append(["currency", 1234.5])
    ws.cell(ws.max_row, 2).number_format = '"$"#,##0.00'
    wb.save(tmp_path / "kinds.xlsx")
    return tmp_path / "kinds.xlsx"


def check_kinds(mod, tmp_path: Path) -> None:
    got = {r["kind"]: r["value"] for r in mod.load(kinds_book(tmp_path), "xlsx")}
    for label, _, (kind, value) in KINDS:
        assert (type(got[label]).__name__, got[label]) == (kind, value), label
    assert got["percent"] == 0.256 and got["currency"] == 1234.5


def test_each_kind_of_cell_comes_out_as_its_python_value(tmp_path):
    check_kinds(data, tmp_path)


def test_openpyxl_reads_the_same_rows(tmp_path):
    """The second opinion: openpyxl's own read-only reading of the file, run through the same table step."""
    book = kinds_book(tmp_path)
    wb = openpyxl.load_workbook(book, read_only=True, data_only=True)
    theirs = data._rows_to_records(list(wb.worksheets[0].iter_rows(values_only=True)))
    wb.close()
    assert typed(data.load(book, "xlsx")) == typed(theirs)


def test_a_formula_comes_out_as_its_stored_result(tmp_path):
    rows = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><f>1+2</f><v>3</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3"><f>B2/2</f><v>1.5</v></c></row>'
        '<row r="4"><c r="A4" t="s"><v>4</v></c><c r="B4" t="str"><f>"a"&amp;"b"</f><v>ab</v></c></row>'
        '<row r="5"><c r="A5" t="s"><v>5</v></c><c r="B5" t="b"><f>1=1</f><v>1</v></c></row>'
        '<row r="6"><c r="A6" t="s"><v>6</v></c><c r="B6" t="e"><f>1/0</f><v>#DIV/0!</v></c></row>'
        '<row r="7"><c r="A7" t="s"><v>7</v></c><c r="B7"><f>NOW()</f></c></row>'
        '<row r="8"><c r="A8" t="s"><v>8</v></c><c r="B8" s="1"><f>DATE(2026,1,2)</f><v>46024.5</v></c></row>')
    book = raw_xlsx(tmp_path / "f.xlsx", rows, ("what", "value", "sum", "half", "text", "bool", "error", "none", "date"),
                    '<dimension ref="A1:B8"/>')
    got = {r["what"]: r["value"] for r in data.load(book, "xlsx")}
    assert {k: (type(v).__name__, v) for k, v in got.items()} == {
        "sum": ("int", 3), "half": ("float", 1.5), "text": ("str", "ab"), "bool": ("bool", True),
        "error": ("str", "#DIV/0!"), "none": ("NoneType", None), "date": ("str", "2026-01-02T12:00:00")}


def test_times_under_a_day_and_elapsed_times_keep_their_kind(tmp_path):
    rows = ('<row r="1"><c r="A1" t="s"><v>0</v></c></row><row r="2"><c r="A2" s="1"><v>1000.5</v></c></row>'
            '<row r="3"><c r="A3" s="2"><v>0.75</v></c></row><row r="4"><c r="A4" s="3"><v>1.5</v></c></row>'
            '<row r="5"><c r="A5" s="2"><v>1.5</v></c></row>')
    book = raw_xlsx(tmp_path / "t.xlsx", rows, ("when",), '<dimension ref="A1:A5"/>')
    assert [r["when"] for r in data.load(book, "xlsx")] == [
        "1902-09-26T12:00:00", "18:00:00", dt.timedelta(days=1, hours=12), "1900-01-01T12:00:00"]


def test_gaps_and_repeated_headers_give_the_same_records(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Gaps"
    ws["B2"], ws["C2"], ws["D2"], ws["F2"] = "name", None, "name", "last"
    ws["B3"], ws["D3"], ws["F3"] = "a", 1, "x"
    ws["B6"], ws["F6"] = "d", "z"
    wb.save(tmp_path / "g.xlsx")
    assert data.load(tmp_path / "g.xlsx", "xlsx") == [
        {"column1": None, "name": "a", "column3": None, "name 2": 1, "column5": None, "last": "x"},
        {"column1": None, "name": "d", "column3": None, "name 2": None, "column5": None, "last": "z"}]


def test_several_sheets_come_as_a_dict_and_one_as_a_list(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.title = "One"
    wb.active.append(["id", "name"])
    wb.active.append([1, "x"])
    wb.create_sheet("Two words").append(["a"])
    wb.create_sheet("Empty")
    hidden = wb.create_sheet("Hidden")
    hidden.append(["h"])
    hidden.append([9])
    hidden.sheet_state = "hidden"
    wb.save(tmp_path / "s.xlsx")
    assert data.load(tmp_path / "s.xlsx", "xlsx") == {
        "One": [{"id": 1, "name": "x"}], "Two words": [], "Empty": [], "Hidden": [{"h": 9}]}
    solo = openpyxl.Workbook()
    solo.active.append(["k"])
    solo.active.append(["v"])
    solo.save(tmp_path / "solo.xlsx")
    assert data.load(tmp_path / "solo.xlsx", "xlsx") == [{"k": "v"}]


def test_damaged_workbooks_are_refused_in_words(tmp_path):
    book = kinds_book(tmp_path)
    whole = book.read_bytes()
    from latheport.errors import ConversionError
    for name, body in (("cut.xlsx", whole[:len(whole) // 2]), ("junk.xlsx", bytes(range(256)) * 40), ("empty.xlsx", b"")):
        (tmp_path / name).write_bytes(body)
        with pytest.raises(ConversionError):
            data.load(tmp_path / name, "xlsx")


# ---- writing: read back by openpyxl, then by officeport again

RECORDS = [
    {"id": 1, "name": "café", "score": 0.1, "ok": True, "note": None, "big": 123456789012345, "when": dt.date(2026, 1, 2)},
    {"id": 2, "name": "  pad  ", "score": 3.0, "ok": False, "note": "", "big": 1.5e20,
     "when": dt.datetime(2026, 1, 2, 3, 4, 5)},  # noqa: DTZ001
    {"id": 3, "name": "a\nb", "score": -0.5, "ok": None, "note": "x" * 40000, "big": 0, "when": dt.timedelta(hours=26)},
]


def written_back(tmp_path: Path, payload, name="out.xlsx"):
    out = tmp_path / name
    data.dump(payload, out, "xlsx")
    wb = openpyxl.load_workbook(out)
    rows = {ws.title: [list(r) for r in ws.iter_rows(values_only=True)] for ws in wb.worksheets}
    wb.close()
    return out, rows


def test_written_values_read_back_with_their_types(tmp_path):
    out, rows = written_back(tmp_path, RECORDS)
    assert list(rows) == ["Sheet1"]
    head, *body = rows["Sheet1"]
    assert head == ["id", "name", "score", "ok", "note", "big", "when"]
    assert body[0] == [1, "café", 0.1, True, None, 123456789012345, "2026-01-02"]
    assert body[1][:6] == [2, "  pad  ", 3, False, None, 1.5e20]
    assert body[1][6] == "2026-01-02T03:04:05"
    assert [type(v).__name__ for v in body[0]] == ["int", "str", "float", "bool", "NoneType", "int", "str"]
    assert type(body[1][2]).__name__ == "int" and type(body[1][5]).__name__ == "float"  # 3.0 is stored as 3
    assert body[2][1:6] == ["a\nb", -0.5, None, "x" * 32767, 0]  # a cell holds 32,767 characters, no more
    assert body[2][6] == dt.timedelta(hours=26)
    assert data.load(out, "xlsx")[0]["name"] == "café"  # and officeport reads its own file


def test_numbers_keep_sixteen_digits_and_nan_is_empty(tmp_path):
    _, rows = written_back(tmp_path, [{"v": 0.1 + 0.2}, {"v": 2 ** 60}, {"v": float("nan")}, {"v": float("inf")},
                                      {"v": 1e15}, {"v": 1e16}])
    assert [r[0] for r in rows["Sheet1"][1:]] == [0.3, str(2 ** 60), None, None, 1000000000000000, 1e16]  # Excel would
    # round the whole number, so it is text with every digit


def test_sheets_get_names_excel_takes(tmp_path):
    _, rows = written_back(tmp_path, {"E" * 40: [{"x": 1}], "F": [{"x": 2}]})
    assert list(rows) == ["E" * 31, "F"]
    _, rows = written_back(tmp_path, {"Data": [{"x": 1}], "data": [{"x": 2}], "DATA": [{"x": 3}]})
    assert list(rows) == ["Data", "data (2)", "DATA (3)"]
    _, rows = written_back(tmp_path, {1: [{"x": 1}], 2: [{"x": 2}]})
    assert list(rows) == ["1", "2"]
    for bad, name in (("2020/21", "2020_21"), ("a:b", "a_b")):
        _, rows = written_back(tmp_path, {bad: [{"x": 1}], "b": [{"x": 2}]})
        assert list(rows) == [name, "b"]
    with pytest.raises(Exception, match="cannot be used in worksheets"):
        data.dump([{"v": "a\x01b"}], tmp_path / "bad.xlsx", "xlsx")


def test_a_text_that_starts_with_an_equals_sign_stays_text(tmp_path):
    out, rows = written_back(tmp_path, [{"v": "=1+1"}, {"v": "=HYPERLINK(\"http://example.com\")"}])
    assert [r[0] for r in rows["Sheet1"][1:]] == ["=1+1", "=HYPERLINK(\"http://example.com\")"]
    with zipfile.ZipFile(out) as z:
        assert b"<f>" not in z.read("xl/worksheets/sheet1.xml")  # no formula is written from a record's text
    assert [r["v"] for r in data.load(out, "xlsx")] == ["=1+1", "=HYPERLINK(\"http://example.com\")"]


def test_a_table_goes_through_every_route_and_back(tmp_path):
    src = tmp_path / "t.json"
    src.write_text('[{"a": 1, "b": "x", "c": 2.5, "d": true}, {"a": 2, "b": "y", "c": null, "d": false}]', encoding="utf-8")
    xlsx = tmp_path / "t.xlsx"
    data.data_convert(src, xlsx, "json", "xlsx")
    for fmt, want in (("csv", "a,b,c,d\r\n1,x,2.5,True\r\n2,y,,False\r\n"),
                      ("tsv", "a\tb\tc\td\r\n1\tx\t2.5\tTrue\r\n2\ty\t\tFalse\r\n")):
        out = tmp_path / f"t.{fmt}"
        data.data_convert(xlsx, out, "xlsx", fmt)
        assert out.read_bytes().decode("utf-8-sig") == want
    back = tmp_path / "back.json"
    data.data_convert(xlsx, back, "xlsx", "json")
    assert back.read_text(encoding="utf-8") == (
        '[\n  {\n    "a": 1,\n    "b": "x",\n    "c": 2.5,\n    "d": true\n  },\n'
        '  {\n    "a": 2,\n    "b": "y",\n    "c": null,\n    "d": false\n  }\n]\n')


# ---- openpyxl is not used

def scan(root: Path) -> list[str]:
    """Files under root that import openpyxl, read from the source so a path no test runs counts too."""
    found = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "openpyxl" for a in node.names):
                found.append(path.name)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "openpyxl":
                found.append(path.name)
    return found


def test_nothing_in_latheport_imports_openpyxl():
    assert scan(Path(data.__file__).parents[1]) == []


def test_xlsx_reads_and_writes_work_with_openpyxl_unimportable(tmp_path, monkeypatch):
    """None in sys.modules makes any `import openpyxl` raise (a spy on __import__ would miss it once PySide6 has
    replaced __import__ with its own). The files are made first, with openpyxl, then it is taken away."""
    book = kinds_book(tmp_path)
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(ImportError):
        import openpyxl as _  # noqa: F401  (the stand-in works)
    rows = data.load(book, "xlsx")
    assert rows[0]["kind"] == "int" and rows[0]["value"] == 42
    data.dump(RECORDS, tmp_path / "w.xlsx", "xlsx")
    data.dump({"a": [{"x": 1}], "b": [{"x": 2}]}, tmp_path / "w2.xlsx", "xlsx")
    assert data.load(tmp_path / "w.xlsx", "xlsx")[0]["id"] == 1
    assert list(data.load(tmp_path / "w2.xlsx", "xlsx")) == ["a", "b"]


# ---- the checks above can fail

def mutated(tmp_path: Path, old: str, new: str):
    """A copy of data.py with one thing changed, loaded as a module beside the real one."""
    src = Path(data.__file__).read_text(encoding="utf-8")
    assert src.count(old) == 1, old
    mod = types.ModuleType("latheport.converters._data_mutant")
    mod.__package__ = "latheport.converters"
    mod.__file__ = str(tmp_path / "_data_mutant.py")
    exec(compile(src.replace(old, new), mod.__file__, "exec"), mod.__dict__)  # noqa: S102
    return mod


def test_dates_read_as_strings_fail_the_kinds_check(tmp_path):
    bad = mutated(tmp_path, "v = _from_serial(datetime_to_serial(v, wb.date1904), wb.date1904)", "v = str(v)")
    with pytest.raises(AssertionError):
        check_kinds(bad, tmp_path)
    check_kinds(data, tmp_path)  # the real one passes the same check


def test_an_openpyxl_import_put_back_fails_the_scan(tmp_path):
    root = tmp_path / "pkg"
    root.mkdir()
    src = Path(data.__file__).read_text(encoding="utf-8")
    (root / "data.py").write_text(src.replace("    from officeport import OfficeportError, sheet\n    from officeport.sheet.model "
                                              "import datetime_to_serial", "    from openpyxl import load_workbook\n"
                                              "    from officeport import OfficeportError, sheet\n    from officeport.sheet.model "
                                              "import datetime_to_serial", 1), encoding="utf-8")
    assert scan(root) == ["data.py"]
    (root / "data.py").write_text(src, encoding="utf-8")
    assert scan(root) == []
