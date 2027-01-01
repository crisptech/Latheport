""".pptm, .potx and .ppsx to .pptx and .xlsm and .xltx to .xlsx as a package rewrite through officeport (packages.py):
the route is officeport's ahead of the workbook model; every part is kept byte for byte but the macro project (a
workbook's chart too, which the model left out); a workbook officeport refuses goes to the workbook model, a
presentation is refused with a sentence (LibreOffice is no longer used, 16n)."""

import builtins
import zipfile

import openpyxl
import pytest
from openpyxl.chart import BarChart, Reference

from latheport import registry
from latheport.assurance import Report
from latheport.converters import packages, sheets
from latheport.errors import ConversionError
from latheport.pipeline import convert

RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
VBA_REL = "http://schemas.microsoft.com/office/2006/relationships/vbaProject"
MAIN = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    "pptm": "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml",
    "potx": "application/vnd.openxmlformats-officedocument.presentationml.template.main+xml",
    "ppsx": "application/vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    "xlsm": "application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    "xltx": "application/vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml",
}
VBA_PART = {"pptm": "ppt/vbaProject.bin", "xlsm": "xl/vbaProject.bin"}


def _presentation(path, kind):
    macro = kind == "pptm"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="xml" ContentType="application/xml"/><Default Extension="rels" ContentType='
                   '"application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="bin" ContentType='
                   f'"application/vnd.ms-office.vbaProject"/><Override PartName="/ppt/presentation.xml" ContentType='
                   f'"{MAIN[kind]}"/></Types>')
        z.writestr("_rels/.rels", f'<Relationships xmlns="{RELS_NS}"><Relationship Id="rId1" Type="http://schemas.'
                   'openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
                   '</Relationships>')
        z.writestr("ppt/presentation.xml", '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/'
                   '2006/main"/>')
        z.writestr("ppt/_rels/presentation.xml.rels", f'<Relationships xmlns="{RELS_NS}">'
                   + (f'<Relationship Id="rId9" Type="{VBA_REL}" Target="vbaProject.bin"/>' if macro else "")
                   + "</Relationships>")
        if macro:
            z.writestr("ppt/vbaProject.bin", b"no code")
    return path


def _workbook(tmp_path, kind):
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in (("Item", "Price"), ("Crème brûlée", 4.5), ("Total", "=SUM(B2:B2)")):
        ws.append(row)
    ws.merge_cells("A5:B6")
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=2))
    ws.add_chart(chart, "D2")
    plain = tmp_path / "plain.xlsx"
    wb.save(plain)
    out = tmp_path / f"a.{kind}"
    with zipfile.ZipFile(plain) as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "[Content_Types].xml":
                data = data.replace(MAIN["xlsx"].encode(), MAIN[kind].encode())
                data = data.replace(b"</Types>", b'<Default Extension="bin" ContentType="application/vnd.ms-office.'
                                    b'vbaProject"/></Types>')
            if info.filename == "xl/_rels/workbook.xml.rels" and kind == "xlsm":
                data = data.replace(b"</Relationships>", f'<Relationship Id="rId99" Type="{VBA_REL}" '
                                    'Target="vbaProject.bin"/></Relationships>'.encode())
            zout.writestr(info, data)
        if kind == "xlsm":
            zout.writestr("xl/vbaProject.bin", b"no code")
    return out


def _source(tmp_path, kind):
    return _workbook(tmp_path, kind) if kind.startswith("x") else _presentation(tmp_path / f"a.{kind}", kind)


@pytest.mark.parametrize(("src", "dst"), sorted(packages.REWRITES.items()))
def test_the_route_is_officeports_rewrite(src, dst):
    route = registry.find_route(src, dst)
    assert [e.func for e in route.edges] == [packages.office_rewrite], str(route)
    assert route.edges[0].engine is None


@pytest.mark.parametrize(("src", "dst"), sorted(packages.REWRITES.items()))
def test_every_part_is_kept_but_the_macro_project(tmp_path, src, dst):
    source = _source(tmp_path, src)
    report = Report()
    out = convert(source, dst, out_dir=tmp_path / "out", src_fmt=src, report=report)
    with zipfile.ZipFile(source) as a, zipfile.ZipFile(out) as b:
        changed = ("[Content_Types].xml", "ppt/_rels/presentation.xml.rels", "xl/_rels/workbook.xml.rels")
        kept = {n: a.read(n) for n in a.namelist() if n not in changed and n != VBA_PART.get(src)}
        assert {n: b.read(n) for n in b.namelist() if n not in changed} == kept
        types = b.read("[Content_Types].xml").decode()
    assert MAIN[dst] in types and MAIN[src] not in types and "vbaProject" not in types
    assert ("Macros left out (1 part)" in report.notes) == (src in VBA_PART), report.notes
    if dst == "xlsx":
        ws = openpyxl.load_workbook(out).worksheets[0]
        assert ws["B3"].value == "=SUM(B2:B2)" and [str(r) for r in ws.merged_cells.ranges] == ["A5:B6"]
        assert ws._charts or any(n.startswith("xl/charts/") for n in zipfile.ZipFile(out).namelist())


def test_a_workbook_officeport_refuses_goes_through_the_workbook_model(monkeypatch, tmp_path):
    import officeport
    asked = []

    def refuse(*a, **k):
        raise officeport.OfficeportError("not an Excel package")

    def model(s, d, sf, df):
        asked.append((s.suffix, df))
        d.write_bytes(b"PK made by the model")

    monkeypatch.setattr(officeport, "to_xlsx", refuse)
    monkeypatch.setattr(sheets, "sheet_convert", model)
    packages.office_rewrite(_source(tmp_path, "xlsm"), tmp_path / "a.xlsx", "xlsm", "xlsx")
    assert asked == [(".xlsm", "xlsx")]


def test_a_presentation_officeport_refuses_is_refused_with_a_sentence(monkeypatch, tmp_path):
    import officeport

    def refuse(*a, **k):
        raise officeport.OfficeportError("Not a PowerPoint package")

    monkeypatch.setattr(officeport, "to_pptx", refuse)
    out = tmp_path / "a.pptx"
    with pytest.raises(ConversionError) as caught:
        packages.office_rewrite(_source(tmp_path, "potx"), out, "potx", "pptx")
    assert str(caught.value) == "Couldn't read this PowerPoint template file: not a PowerPoint package"
    assert not out.exists()


def test_a_broken_officeport_says_so(monkeypatch, tmp_path):
    real_import = builtins.__import__

    def broken(name, *a, **k):
        if name == "officeport":
            raise OSError("[WinError 126] typeport.dll could not be loaded")
        return real_import(name, *a, **k)

    src = _source(tmp_path, "pptm")
    monkeypatch.setattr(builtins, "__import__", broken)
    with pytest.raises(ConversionError, match="^Office files can't be rewritten: .*typeport.dll"):
        packages.office_rewrite(src, tmp_path / "a.pptx", "pptm", "pptx")


def test_a_damaged_presentation_gives_officeports_reason(tmp_path):
    src = tmp_path / "a.ppsx"
    src.write_bytes(b"PK\x03\x04 broken")
    with pytest.raises(ConversionError, match="^Couldn't read this PowerPoint show file: .*PowerPoint"):
        convert(src, "pptx", src_fmt="ppsx", out_dir=tmp_path / "out")
