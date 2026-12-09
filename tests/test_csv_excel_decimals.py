"""A CSV cell that reads back differently as a number stays text.

`3.10` and `10.50` are prices and version numbers: turning them into 3.1 and
10.5 changes what the cell says, with no note and no way back (#28). The cell
becomes a number only when that number prints the same text.
"""

import openpyxl

from latheport.pipeline import convert


def _cells(tmp_path, csv_text):
    src = tmp_path / "source.csv"
    src.write_text(csv_text, encoding="utf-8", newline="")
    out = convert(src, "xlsx", out_dir=tmp_path / "out")
    sheet = openpyxl.load_workbook(out, data_only=True).worksheets[0]
    return {c.column_letter: (c.value, c.data_type) for c in sheet[2]}


def test_a_price_keeps_its_trailing_zero(tmp_path):
    cells = _cells(tmp_path, "id,price,version\n1,3.10,10.50\n")

    assert cells["B"] == ("3.10", "s")
    assert cells["C"] == ("10.50", "s")


def test_a_number_that_reads_back_the_same_stays_a_number(tmp_path):
    cells = _cells(tmp_path, "count,ratio,total\n42,3.5,1000\n")

    assert cells["A"] == (42, "n")
    assert cells["B"] == (3.5, "n")
    assert cells["C"] == (1000, "n")


def test_the_leading_zero_rule_is_unchanged(tmp_path):
    cells = _cells(tmp_path, "zip,id\n007,12345678901234567890\n")

    assert cells["A"] == ("007", "s")
    assert cells["B"] == ("12345678901234567890", "s")
