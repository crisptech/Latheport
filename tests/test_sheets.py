"""Spreadsheets into xlsx, ods and csv through officeport's workbook model (M16 16d-1): the route is officeport's,
the cells come out, what is left out is named in the report, and a file officeport refuses is refused with a
sentence saying why (LibreOffice is no longer used, 16n)."""

import csv
import datetime as dt
import importlib.util
import io
import struct
import zipfile
from pathlib import Path

import pytest

from latheport import registry
from latheport.assurance import Report
from latheport.converters import sheets
from latheport.errors import ConversionError
from latheport.pipeline import convert

openpyxl = pytest.importorskip("openpyxl")

PAIRS = sorted((s, d) for s, outs in sheets.PAIRS.items() for d in outs)


def _book():
    book = openpyxl.Workbook()
    ws = book.active
    ws.title = "Prices"
    ws.append(["Item", "Price", "Day"])
    ws.append(["Crème brûlée", 4.5, dt.datetime(2024, 2, 29)])  # noqa: DTZ001 - sheet dates have no zone
    ws.append(["Total", "=SUM(B2:B2)"])
    ws["B2"].number_format = "0.00"
    ws["C2"].number_format = "yyyy-mm-dd"
    ws["A1"].font = openpyxl.styles.Font(bold=True)
    ws.merge_cells("A5:B6")
    ws["A5"] = "merged"
    book.create_sheet("Second")["A1"] = "second sheet"
    return book


def _xlsbmake():
    import officeport
    path = Path(officeport.__file__).resolve().parents[2] / "tests" / "xlsbmake.py"
    if not path.exists():
        pytest.skip("officeport's tests (xlsbmake.py) are not beside its package")
    spec = importlib.util.spec_from_file_location("xlsbmake", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dbf() -> bytes:
    fields = [("ITEM", "C", 14, 0), ("PRICE", "N", 8, 2), ("DAY", "D", 8, 0)]
    head = struct.pack("<BBBBIHH", 3, 124, 1, 1, 1, 32 + 32 * len(fields) + 1, 1 + 30) + b"\0" * 17 + b"\x57\0\0"
    for name, typ, flen, dec in fields:
        head += name.encode().ljust(11, b"\0") + typ.encode() + b"\0" * 4 + bytes([flen, dec]) + b"\0" * 14
    rec = b" " + "Crème brûlée".encode("cp1252").ljust(14) + b"    4.50" + b"20240229"
    return head + b"\r" + rec + b"\x1a"


def _source(tmp_path: Path, fmt: str) -> Path:
    path = tmp_path / f"prices.{fmt}"
    if fmt in ("xlsx", "xlsm", "xltx"):
        _book().save(tmp_path / "base.xlsx")
        with zipfile.ZipFile(tmp_path / "base.xlsx") as zin, zipfile.ZipFile(path, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename == "[Content_Types].xml" and fmt != "xlsx":
                    kind = ("sheet.macroEnabled.main+xml" if fmt == "xlsm"
                            else "spreadsheetml.template.main+xml")
                    data = data.replace(b"spreadsheetml.sheet.main+xml", kind.encode())
                    if fmt == "xlsm":
                        data = data.replace(b"application/vnd.openxmlformats-officedocument.sheet.macroEnabled",
                                            b"application/vnd.ms-excel.sheet.macroEnabled")
                zout.writestr(item, data)
            if fmt == "xlsm":
                zout.writestr("xl/vbaProject.bin", b"\xd0\xcf\x11\xe0" + b"\0" * 508)
    elif fmt == "xlsb":
        _xlsbmake().write(_book(), path, {("Prices", "B3"): 4.5})
    elif fmt == "ods":
        from officeport import sheet
        _book().save(tmp_path / "base.xlsx")
        sheet.write(sheet.read(tmp_path / "base.xlsx"), path)
    elif fmt == "csv":
        path.write_text("Item,Price,Day\r\nCrème brûlée,4.5,2024-02-29\r\n", encoding="utf-8")
    elif fmt == "dbf":
        path.write_bytes(_dbf())
    elif fmt == "xls":  # made by officeport's tests/xlsmake.py ([MS-XLS] records)
        path.write_bytes((Path(__file__).parent / "data" / "prices.xls").read_bytes())
    return path


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_the_route_is_officeport(src, dst):
    route = registry.find_route(src, dst)
    assert [e.func for e in route.edges] == [sheets.sheet_convert], str(route)
    assert route.edges[0].engine is None


def _rows(out: Path, fmt: str) -> list[list]:
    if fmt == "csv":
        text = out.read_bytes().decode("utf-8-sig")
        return [row for row in csv.reader(io.StringIO(text))]
    if fmt == "xlsx":
        ws = openpyxl.load_workbook(out).worksheets[0]
        return [[c.value for c in row] for row in ws.iter_rows()]
    from officeport import sheet  # an ods: read back by the model, then as plain values
    s = sheet.read(out).sheets[0]
    return [[(s.cell(r, c).value if s.cell(r, c) else None) for c in range(3)] for r in range(s.extent()[0])]


@pytest.mark.parametrize(("src", "dst"), PAIRS)
def test_the_cells_come_out(tmp_path, src, dst):
    out = convert(_source(tmp_path, src), dst, out_dir=tmp_path / "out", src_fmt=src)
    rows = _rows(out, dst)
    flat = [str(v) for row in rows for v in row if v is not None]
    assert "Crème brûlée" in flat
    assert any(v in ("4.5", "4.50") for v in flat), flat
    assert any(v.startswith("2024-02-29") for v in flat), flat
    if src not in ("csv", "dbf"):
        if dst == "xlsx":
            assert rows[2][1] == "=SUM(B2:B2)"
            assert [str(r) for r in openpyxl.load_workbook(out).worksheets[0].merged_cells.ranges] == ["A5:B6"]
        elif dst == "csv" and src == "xlsb":  # openpyxl keeps no results; the xlsb is given one
            assert rows[2][:2] == ["Total", "4.5"]  # a formula's value


def test_what_is_left_out_is_named_in_the_report(tmp_path):
    report = Report()
    convert(_source(tmp_path, "xlsm"), "csv", out_dir=tmp_path / "out", src_fmt="xlsm", report=report)
    assert "Macros (VBA) left out" in report.notes, report.notes
    assert "CSV holds one sheet: the first is kept, the others are left out" in report.notes, report.notes


@pytest.mark.parametrize("dst", ["xlsx", "ods", "csv"])
def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, dst):
    from officeport import OfficeportError, sheet

    def refuse(*a, **k):
        raise OfficeportError("The workbook is damaged (BadZipFile)")

    monkeypatch.setattr(sheet, "read", refuse)
    with pytest.raises(ConversionError) as caught:
        convert(_source(tmp_path, "xlsb"), dst, out_dir=tmp_path / "out", src_fmt="xlsb")
    assert str(caught.value) == "Couldn't read this Excel binary file: the workbook is damaged (BadZipFile)"


def test_a_damaged_file_gives_officeports_reason(tmp_path):
    src = _source(tmp_path, "xlsx")
    src.write_bytes(src.read_bytes()[:400])
    with pytest.raises(ConversionError, match="^Couldn't read this Excel file: "):
        convert(src, "ods", src_fmt="xlsx", out_dir=tmp_path / "out")


def test_a_big_ods_is_read_by_officeport(tmp_path):
    # until 16n an .ods over 24 MB of XML went to LibreOffice when it was installed; now every size is officeport's
    assert not hasattr(sheets, "ODS_BIG")
    out = convert(_source(tmp_path, "ods"), "csv", out_dir=tmp_path / "out", src_fmt="ods")
    assert "Crème brûlée" in out.read_bytes().decode("utf-8-sig")


def test_officeport_not_loading_says_so(monkeypatch, tmp_path):
    import sys
    for name in [m for m in sys.modules if m == "officeport" or m.startswith("officeport.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "officeport", None)
    with pytest.raises(ConversionError, match="Spreadsheets aren't available"):
        convert(_source(tmp_path, "xlsx"), "ods", out_dir=tmp_path / "out", src_fmt="xlsx")
