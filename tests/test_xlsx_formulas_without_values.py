"""A formula cell with no saved result is written as its formula text, and a note says how many
such cells there were (issue #27). A workbook whose formulas do have saved results keeps using
them, byte for byte, and a sheet without formulas is not touched."""

import re
import zipfile

from openpyxl import Workbook

from latheport import assurance, pipeline
from latheport.converters.data import load

ROWS = [["a", "b", "total"], [1, 2, "=A2+B2"], [3, 4, 7]]

_CELL = re.compile(r'(<c r="(?P<ref>[A-Z]+[0-9]+)"[^>]*>)(?P<formula><f>.*?</f>)(?:<v>.*?</v>|<v ?/>)?(</c>)')


def _book(path, rows=ROWS):
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet"
    for row in rows:
        ws.append(row)
    wb.save(path)
    return path


def _with_saved_results(path, values):
    """Put the result Excel would have saved in a formula cell: openpyxl writes an empty <v>."""
    entries = []
    with zipfile.ZipFile(path) as source:
        for item in source.infolist():
            blob = source.read(item.filename)
            if b"<f>" in blob:
                def saved(match):
                    ref = match.group("ref")
                    if ref not in values:
                        return match.group(0)
                    return f'{match.group(1)}{match.group("formula")}<v>{values[ref]}</v>{match.group(4)}'

                blob = _CELL.sub(saved, blob.decode("utf-8")).encode("utf-8")
            entries.append((item, blob))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target:
        for item, blob in entries:
            target.writestr(item, blob)
    return path


def _csv(tmp_path, source):
    report = assurance.Report()
    out = pipeline.convert(source, "csv", out_dir=tmp_path / "out", report=report)
    return out, report


def test_a_formula_with_no_saved_result_is_written_as_its_text(tmp_path):
    source = _book(tmp_path / "source.xlsx")

    out, report = _csv(tmp_path, source)

    rows = out.read_text(encoding="utf-8-sig").splitlines()
    assert rows[1].split(",") == ["1", "2", "=A2+B2"]
    assert rows[2].split(",") == ["3", "4", "7"]  # CONTROL: a typed number in the same column
    assert "1 formula had no saved result: its text is written instead" in report.notes


def test_the_note_counts_every_formula_without_a_saved_result(tmp_path):
    rows = [["a", "b", "total", "gap"], [1, 2, "=A2+B2", "=A2-B2"], [3, 4, 7, 11]]
    source = _book(tmp_path / "source.xlsx", rows)

    out, report = _csv(tmp_path, source)

    line = out.read_text(encoding="utf-8-sig").splitlines()[1]
    assert line.split(",") == ["1", "2", "=A2+B2", "=A2-B2"]
    assert "2 formulas had no saved result: their text is written instead" in report.notes


def test_an_empty_cell_that_is_not_a_formula_stays_empty(tmp_path):
    source = _book(tmp_path / "source.xlsx", [["a", "b", "total"], [1, None, "=A2+B2"], [3, 4, 7]])

    out, report = _csv(tmp_path, source)

    assert out.read_text(encoding="utf-8-sig").splitlines()[1].split(",") == ["1", "", "=A2+B2"]
    assert "1 formula had no saved result: its text is written instead" in report.notes


def test_a_saved_result_is_used_and_the_output_is_unchanged(tmp_path):
    source = _with_saved_results(_book(tmp_path / "source.xlsx"), {"C2": 3})

    out, report = _csv(tmp_path, source)

    assert out.read_bytes() == b"\xef\xbb\xbfa,b,total\r\n1,2,3\r\n3,4,7\r\n"
    assert not [line for line in report.notes if "had no saved result" in line]


def test_a_sheet_without_formulas_is_not_changed(tmp_path):
    source = _book(tmp_path / "source.xlsx", [["a", "b"], [1, 2], [3, 4]])

    out, report = _csv(tmp_path, source)

    assert out.read_bytes() == b"\xef\xbb\xbfa,b\r\n1,2\r\n3,4\r\n"
    assert not [line for line in report.notes if "had no saved result" in line]


def test_a_saved_empty_text_is_a_result(tmp_path):
    """=IF(A2>0,"","x") saves an empty text: the cell was worked out, and there is nothing in it."""
    source = _with_saved_results(_book(tmp_path / "source.xlsx"), {"C2": ""})
    with zipfile.ZipFile(source) as z:
        parts = {i.filename: z.read(i.filename) for i in z.infolist()}
    sheet = "xl/worksheets/sheet1.xml"
    parts[sheet] = re.sub(rb'<c r="C2"[^>]*>', b'<c r="C2" t="str">', parts[sheet])
    with zipfile.ZipFile(source, "w") as z:
        for name, blob in parts.items():
            z.writestr(name, blob)

    out, report = _csv(tmp_path, source)

    assert out.read_text(encoding="utf-8-sig").splitlines()[1] == "1,2,"
    assert not [line for line in report.notes if "had no saved result" in line]


def test_saved_and_unsaved_formulas_in_several_sheets_are_told_apart(tmp_path):
    wb = Workbook()
    for title in ("First & last", "Second"):
        ws = wb.active if title != "Second" else wb.create_sheet(title)
        ws.title = title
        for row in (["a", "b"], [1, '=IF(A2>0,"","x")'], [2, "=A3*2"]):
            ws.append(row)
    wb.save(tmp_path / "source.xlsx")
    with zipfile.ZipFile(tmp_path / "source.xlsx") as z:
        parts = {i.filename: z.read(i.filename) for i in z.infolist()}
    second = "xl/worksheets/sheet2.xml"
    parts[second] = parts[second].replace(b'<c r="B2">', b'<c r="B2" t="str">')
    with zipfile.ZipFile(tmp_path / "source.xlsx", "w") as z:
        for name, blob in parts.items():
            z.writestr(name, blob)

    sheets = load(tmp_path / "source.xlsx", "xlsx")

    assert [r["b"] for r in sheets["First & last"]] == ['=IF(A2>0,"","x")', "=A3*2"]
    assert [r["b"] for r in sheets["Second"]] == [None, "=A3*2"]
