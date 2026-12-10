"""A formula cell with no saved result is written as its formula text, and a note says how many
such cells there were (issue #27). A workbook whose formulas do have saved results keeps using
them, byte for byte, and a sheet without formulas is not touched."""

import re
import zipfile

from openpyxl import Workbook

from latheport import assurance, pipeline
from latheport.converters import data

ROWS = [["a", "b", "total"], [1, 2, "=A2+B2"], [3, 4, 7]]

_CELL = re.compile(r'(<c r="(?P<ref>[A-Z]+[0-9]+)"[^>]*>)(?P<formula><f>.*?</f>)(?:<v>.*?</v>)?(</c>)')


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


def test_the_second_read_happens_only_for_a_workbook_with_an_empty_cell(tmp_path, monkeypatch):
    reads = []
    second_pass = data._formula_text_where_empty
    monkeypatch.setattr(
        data, "_formula_text_where_empty",
        lambda path, sheets: reads.append(path) or second_pass(path, sheets),
    )

    saved = _with_saved_results(_book(tmp_path / "saved.xlsx"), {"C2": 3})
    data.load(saved, "xlsx")
    assert reads == []

    unsaved = _book(tmp_path / "unsaved.xlsx")
    data.load(unsaved, "xlsx")
    assert reads == [unsaved]
