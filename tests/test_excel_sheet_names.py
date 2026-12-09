"""JSON keys become sheet names: a key with a character Excel refuses still converts, and keys that
clean to the same name get a sheet each (issue #29)."""

import json

import pytest
from openpyxl import load_workbook

from latheport.assurance import Report
from latheport.pipeline import convert

REFUSED = ["/", ":", "?", "*", "[", "]", "\\"]


def _convert(tmp_path, data):
    src = tmp_path / "source.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    report = Report()
    dst = convert(src, "xlsx", out_dir=tmp_path / "out", report=report)
    return load_workbook(dst), report


@pytest.mark.parametrize("char", REFUSED)
def test_a_key_with_a_character_excel_refuses_still_becomes_a_sheet(tmp_path, char):
    wb, report = _convert(tmp_path, {f"Q1{char}Q2": [{"x": 1}], "other": [{"y": 2}]})

    assert wb.sheetnames == ["Q1_Q2", "other"]
    assert wb["Q1_Q2"]["A1"].value == "x"
    assert wb["other"]["A1"].value == "y"
    notice = " ".join(report.notes)
    assert f"Q1{char}Q2" in notice and "Q1_Q2" in notice


def test_a_key_excel_accepts_is_left_alone(tmp_path):
    wb, report = _convert(tmp_path, {"Q1-Q2": [{"x": 1}], "other": [{"y": 2}]})

    assert wb.sheetnames == ["Q1-Q2", "other"]
    assert not report.notes


def test_two_keys_that_clean_to_one_name_get_a_sheet_each(tmp_path):
    wb, report = _convert(tmp_path, {"Q1/Q2": [{"x": 1}], "Q1:Q2": [{"y": 2}]})

    assert wb.sheetnames == ["Q1_Q2", "Q1_Q2 (2)"]
    assert wb["Q1_Q2"]["A1"].value == "x"
    assert wb["Q1_Q2 (2)"]["A1"].value == "y"
    assert "Q1/Q2" in " ".join(report.notes) and "Q1:Q2" in " ".join(report.notes)
