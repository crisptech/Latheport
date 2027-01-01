"""Spreadsheets to PDF through officeport (M16 16d-2): every kind prints as searchable pages, what is not laid out
yet is named in the report, a file officeport refuses is refused with a sentence, and a build whose officeport can't
load says so. Kinds in sheets.PDF_MOVED have cost 1, the others cost 2 (LibreOffice is no longer used, 16n)."""

import sys

import pytest

from latheport import pdfium, registry
from latheport.assurance import Report
from latheport.converters import sheets
from latheport.errors import ConversionError
from latheport.pipeline import convert
from tests.test_sheets import _source

pytest.importorskip("openpyxl")

KINDS = sorted(sheets.PDF_KINDS)


@pytest.mark.parametrize("src", KINDS)
def test_the_route_is_officeport_at_the_cost_its_verdict_gave(src):
    route = registry.find_route(src, "pdf")
    assert [e.func for e in route.edges] == [sheets.sheet_to_pdf], str(route)
    assert route.edges[0].cost == (1 if src in sheets.PDF_MOVED else 2)


@pytest.mark.parametrize("src", KINDS)
def test_the_pages_come_out_searchable(tmp_path, src):
    out = convert(_source(tmp_path, src), "pdf", out_dir=tmp_path / "out", src_fmt=src)
    with pdfium.opened(out.read_bytes(), out.name) as doc:
        text = "".join(doc[k].get_textpage().get_text_range() for k in range(len(doc)))
    assert "Crème brûlée" in text, text
    assert ("4.50" if src != "csv" else "4.5") in text, text
    if src in ("xlsx", "xlsm", "xltx", "xlsb", "ods"):
        # the date fills a column 64 pixels wide: shown, or as #### when the application finds it too wide
        assert ("2024-02-29" in text or "####" in text) and "merged" in text and "second sheet" in text, text


def test_what_is_not_laid_out_is_named_in_the_report(tmp_path):
    import openpyxl
    from openpyxl.formatting.rule import CellIsRule, IconSetRule
    book = openpyxl.Workbook()
    ws = book.active
    ws["A1"] = 5
    ws.conditional_formatting.add("A1", IconSetRule("3Arrows", "percent", [0, 67]))  # one step short: can't be drawn
    ws.conditional_formatting.add("A1", CellIsRule(operator="greaterThan", formula=["1"], fill=openpyxl.styles.PatternFill("solid", fgColor="FF0000")))
    ws["B1"].font = openpyxl.styles.Font(name="No Such Font Here")
    ws["B1"] = "text"
    book.save(tmp_path / "rules.xlsx")
    report = Report()
    convert(tmp_path / "rules.xlsx", "pdf", out_dir=tmp_path / "out", src_fmt="xlsx", report=report)
    said = [n for n in report.notes if "onditional formatting" in n]  # the highlight is drawn, the arrows are not
    assert said == ["Conditional formatting rules of type iconSet left out (1)"], report.notes
    assert any(n.startswith("Font not on this system: No Such Font Here") for n in report.notes), report.notes


@pytest.mark.parametrize("src", KINDS)
def test_a_file_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path, src):
    import officeport

    from latheport.formats import label

    def refuse(*a, **k):
        raise officeport.OfficeportError("The workbook has too many cells")

    monkeypatch.setattr(officeport, "convert_workbook", refuse)
    out = tmp_path / "out.pdf"
    with pytest.raises(ConversionError) as caught:
        sheets.sheet_to_pdf(_source(tmp_path, src), out, src, "pdf")
    name = label(src) if label(src).endswith("table") else f"{label(src)} file"
    assert str(caught.value) == f"Couldn't read this {name}: the workbook has too many cells"
    assert not out.exists()


def test_a_damaged_file_gives_officeports_reason(tmp_path):
    src = _source(tmp_path, "xlsx")
    src.write_bytes(src.read_bytes()[:300])
    with pytest.raises(ConversionError, match="^Couldn't read this Excel file: "):
        convert(src, "pdf", src_fmt="xlsx", out_dir=tmp_path / "out")


def test_officeport_not_loading_says_so(monkeypatch, tmp_path):
    src = _source(tmp_path, "csv")
    monkeypatch.setitem(sys.modules, "officeport", None)
    with pytest.raises(ConversionError, match="Spreadsheet pages aren't available"):
        convert(src, "pdf", out_dir=tmp_path / "out", src_fmt="csv")
