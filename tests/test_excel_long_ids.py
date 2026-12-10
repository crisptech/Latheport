"""A whole number too long for a double is written to Excel as text, so its digits survive (issue #21)."""

import json

import pytest
from openpyxl import load_workbook

from latheport.assurance import Report
from latheport.pipeline import convert


def _cell(tmp_path, value):
    src = tmp_path / "source.json"
    src.write_text(json.dumps([{"id": value}]), encoding="utf-8")
    report = Report()
    dst = convert(src, "xlsx", out_dir=tmp_path / "out", report=report)
    return load_workbook(dst).active.cell(2, 1).value, report


@pytest.mark.parametrize("value", [12345678901234567, 10 ** 15, -(10 ** 15) - 1])
def test_a_whole_number_too_long_for_a_double_reads_back_digit_for_digit(tmp_path, value):
    cell, report = _cell(tmp_path, value)

    assert isinstance(cell, str) and cell == str(value)
    assert "stored as text" in " ".join(report.notes) and report.notes[0].endswith(": id")


@pytest.mark.parametrize("value", [1234, 999999999999999])
def test_a_whole_number_that_fits_stays_a_number(tmp_path, value):
    cell, report = _cell(tmp_path, value)

    assert isinstance(cell, int) and cell == value
    assert not any("stored as text" in note for note in report.notes)
