"""Excel 97-2003 workbooks (.xls) into .xlsx through officeport (M16 16f-2): officeport reads the BIFF8 workbook and
writes the .xlsx (cost 2, as when LibreOffice was still first; it is no longer used, 16n); a file officeport refuses,
or an officeport that can't load, is refused with a sentence."""

import builtins

import pytest

from latheport import registry
from latheport.converters import sheets
from latheport.errors import ConversionError
from latheport.pipeline import convert
from tests.test_sheets import _source

pytest.importorskip("openpyxl")


def test_the_pair_is_the_one_measured_against_the_old_route():
    # 16f-2: before it this pair had no route without LibreOffice; pinned
    assert sheets.XLS_KINDS == {("xls", "xlsx")}


def test_officeport_is_the_route_at_cost_2():
    route = registry.find_route("xls", "xlsx")
    assert [e.func for e in route.edges] == [sheets.sheet_convert]
    assert [e.cost for e in route.edges] == [2]


def test_the_xlsx_made_from_an_xls_holds_its_cells(tmp_path):
    import openpyxl
    out = convert(_source(tmp_path, "xls"), "xlsx", out_dir=tmp_path / "out", src_fmt="xls")
    assert out.suffix == ".xlsx"
    ws = openpyxl.load_workbook(out).active
    values = [c.value for row in ws.iter_rows() for c in row if c.value is not None]
    assert "Crème brûlée" in values and 4.5 in values


def test_what_the_conversion_does_not_carry_over_is_in_the_report():
    lost = [x.text for e in registry.find_route("xls", "xlsx").edges for x in e.losses()]
    assert lost == ["Macros and form controls are left out"]  # formulas, pictures and charts are kept


def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    from officeport import OfficeportError, sheet

    def refuse(*a, **k):
        raise OfficeportError("The workbook is encrypted (password protected)")

    monkeypatch.setattr(sheet, "read", refuse)
    out = tmp_path / "out.xlsx"
    with pytest.raises(ConversionError) as caught:
        sheets.sheet_convert(_source(tmp_path, "xls"), out, "xls", "xlsx")
    assert str(caught.value) == "Couldn't read this Excel 97-2003 file: the workbook is encrypted (password protected)"
    assert not out.exists()


def test_a_refused_file_says_why(monkeypatch, tmp_path):
    bad = tmp_path / "bad.xls"
    bad.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100)
    with pytest.raises(ConversionError, match="^Couldn't read this Excel 97-2003 file: "):
        convert(bad, "xlsx", out_dir=tmp_path / "out", src_fmt="xls")


def test_an_officeport_that_cannot_load_says_so(monkeypatch, tmp_path):
    real_import = builtins.__import__

    def broken(name, *a, **k):
        if name == "officeport":
            raise OSError("[WinError 126] typeport.dll could not be loaded")
        return real_import(name, *a, **k)

    source = _source(tmp_path, "xls")
    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(ConversionError, match="^Spreadsheets aren't available: .*typeport.dll"):
        sheets.sheet_convert(source, tmp_path / "a.xlsx", "xls", "xlsx")
