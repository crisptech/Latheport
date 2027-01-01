"""A CSV cell reads in Excel as it did in the CSV, and a number stays a number (#28).

`3.10` and `10.50` are prices and version numbers: as 3.1 and 10.5 they say something else, and as text a column of
prices no longer adds up. So they are numbers shown with the CSV's decimals.
"""

import openpyxl
import pytest

from latheport.pipeline import convert


def _cells(tmp_path, csv_text):
    src = tmp_path / "source.csv"
    src.write_text(csv_text, encoding="utf-8", newline="")
    out = convert(src, "xlsx", out_dir=tmp_path / "out")
    sheet = openpyxl.load_workbook(out, data_only=True).worksheets[0]
    return {c.column_letter: (c.value, c.data_type, c.number_format) for c in sheet[2]}


@pytest.mark.parametrize("text, value, shown", [("3.10", 3.1, "0.00"), ("10.50", 10.5, "0.00"), ("2.0", 2, "0.0"),
                                                ("-7.000", -7, "0.000"), ("0.00001", 0.00001, "0.00000"), ("0.0", 0, "0.0")])


def test_a_number_keeps_the_decimals_it_was_written_with(tmp_path, text, value, shown):
    cells = _cells(tmp_path, f"id,price\n1,{text}\n")

    assert cells["B"] == (value, "n", shown)


def test_a_number_that_reads_back_the_same_has_no_format_of_its_own(tmp_path):
    cells = _cells(tmp_path, "count,ratio,total\n42,3.5,1000\n")

    assert cells["A"] == (42, "n", "General")
    assert cells["B"] == (3.5, "n", "General")
    assert cells["C"] == (1000, "n", "General")


def test_codes_and_numbers_with_more_digits_than_excel_keeps_stay_text(tmp_path):
    cells = _cells(tmp_path, "zip,id,long\n007,12345678901234567890,0.12345678901234567\n")

    assert cells["A"][:2] == ("007", "s")
    assert cells["B"][:2] == ("12345678901234567890", "s")
    assert cells["C"][:2] == ("0.12345678901234567", "s")
