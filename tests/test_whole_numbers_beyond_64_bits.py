import json
import plistlib
import sqlite3

import pytest

from latheport.assurance import Report
from latheport.pipeline import convert

BIG = 123456789012345678901234567890


def _convert(tmp_path, data, fmt):
    src = tmp_path / "source.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    report = Report()
    dst = convert(src, fmt, out_dir=tmp_path / "out", report=report)
    return dst, report


def _rows(path, table="data"):
    con = sqlite3.connect(path)
    try:
        cur = con.execute(f'SELECT * FROM "{table}"')
        names = [c[0] for c in cur.description]
        return [dict(zip(names, row)) for row in cur]
    finally:
        con.close()


def _column_types(path, table="data"):
    con = sqlite3.connect(path)
    try:
        return {row[1]: row[2] for row in con.execute(f'PRAGMA table_info("{table}")')}
    finally:
        con.close()


def test_json_to_plist_stores_a_number_beyond_64_bits_as_text(tmp_path):
    dst, report = _convert(tmp_path, {"n": BIG, "small": 5}, "plist")

    assert plistlib.loads(dst.read_bytes()) == {"n": str(BIG), "small": 5}
    notes = [note for note in report.notes if "stored as text" in note]
    assert len(notes) == 1 and notes[0].endswith(": n")


def test_json_to_plist_names_nested_fields_once(tmp_path):
    data = {"order": {"id": BIG, "lines": [{"sku": -BIG}, {"sku": -BIG - 1}]}, "ids": [BIG, 1]}
    dst, report = _convert(tmp_path, data, "plist")

    assert plistlib.loads(dst.read_bytes()) == {
        "order": {"id": str(BIG), "lines": [{"sku": str(-BIG)}, {"sku": str(-BIG - 1)}]},
        "ids": [str(BIG), 1],
    }
    notes = [note for note in report.notes if "stored as text" in note]
    assert len(notes) == 1 and notes[0].endswith(": order.id, order.lines.sku, ids")


@pytest.mark.parametrize("value", [2**64 - 1, -(2**63), 5, 0, True, 1.5])
def test_json_to_plist_keeps_numbers_a_property_list_can_hold(tmp_path, value):
    dst, report = _convert(tmp_path, {"n": value}, "plist")

    loaded = plistlib.loads(dst.read_bytes())["n"]
    assert loaded == value and type(loaded) is type(value)
    assert not any("stored as text" in note for note in report.notes)


@pytest.mark.parametrize("value", [2**64, -(2**63) - 1])
def test_json_to_plist_stores_the_first_number_out_of_range_as_text(tmp_path, value):
    dst, _ = _convert(tmp_path, {"n": value}, "plist")

    assert plistlib.loads(dst.read_bytes()) == {"n": str(value)}


def test_json_to_sqlite_stores_a_number_beyond_64_bits_as_text(tmp_path):
    dst, report = _convert(tmp_path, [{"n": BIG, "small": 5}, {"n": 7, "small": 6}], "sqlite")

    assert _rows(dst) == [{"n": str(BIG), "small": 5}, {"n": "7", "small": 6}]
    assert _column_types(dst) == {"n": "TEXT", "small": "INTEGER"}
    notes = [note for note in report.notes if "stored as text" in note]
    assert len(notes) == 1 and notes[0].endswith(": n")


def test_json_to_sqlite_keeps_the_digits_beside_decimal_numbers(tmp_path):
    dst, _ = _convert(tmp_path, [{"n": -BIG}, {"n": 1.5}], "sqlite")

    assert _rows(dst) == [{"n": str(-BIG)}, {"n": "1.5"}]


@pytest.mark.parametrize("value", [2**63 - 1, -(2**63), 5])
def test_json_to_sqlite_keeps_numbers_sqlite_can_hold(tmp_path, value):
    dst, report = _convert(tmp_path, [{"n": value}], "sqlite")

    assert _rows(dst) == [{"n": value}]
    assert _column_types(dst) == {"n": "INTEGER"}
    assert not any("stored as text" in note for note in report.notes)


@pytest.mark.parametrize("value", [2**63, -(2**63) - 1])
def test_json_to_sqlite_stores_the_first_number_out_of_range_as_text(tmp_path, value):
    dst, _ = _convert(tmp_path, [{"n": value}], "sqlite")

    assert _rows(dst) == [{"n": str(value)}]


def test_sqlite_text_number_reads_back_with_the_same_digits(tmp_path):
    dst, _ = _convert(tmp_path, [{"n": BIG}], "sqlite")
    back = convert(dst, "json", out_dir=tmp_path / "back", report=Report())

    assert json.loads(back.read_text(encoding="utf-8")) == [{"n": str(BIG)}]
