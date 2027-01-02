"""JSON has no non-finite numbers: write null and name the fields that changed."""

import json
import plistlib

import pytest

from latheport.assurance import Report
from latheport.pipeline import convert


def _reject(constant):
    raise AssertionError(f"Non-JSON number: {constant}")


def _read(path, fmt):
    text = path.read_text(encoding="utf-8")
    if fmt == "jsonl":
        return [json.loads(line, parse_constant=_reject) for line in text.split("\n") if line]
    return json.loads(text, parse_constant=_reject)


def _convert(tmp_path, suffix, source, fmt):
    src = tmp_path / f"source.{suffix}"
    src.write_bytes(source.encode("utf-8") if isinstance(source, str) else source)
    report = Report()
    out = convert(src, fmt, out_dir=tmp_path / "out", report=report)
    return _read(out, fmt), report.notes


@pytest.mark.parametrize("fmt", ["json", "jsonl"])
def test_toml_nonfinite_numbers_become_null(tmp_path, fmt):
    source = '''missing = nan
high = +inf
low = -inf
plain = 1.5
text = "NaN"
day = 2026-12-01
items = [nan, 3.0, +inf]
[nested]
reading = -nan
'''
    got, notes = _convert(tmp_path, "toml", source, fmt)
    expected = {"missing": None, "high": None, "low": None, "plain": 1.5, "text": "NaN", "day": "2026-12-01",
                "items": [None, 3.0, None], "nested": {"reading": None}}
    assert got == ([expected] if fmt == "jsonl" else expected)
    assert notes == ["NaN and infinities were written as null: missing, high, low, items, nested.reading"]


def test_jsonl_normalizes_only_the_records_it_writes(tmp_path):
    source = "[[readings]]\nvalue = inf\n[[readings]]\nvalue = 2.0\n[[unused]]\nother = nan\n"
    got, notes = _convert(tmp_path, "toml", source, "jsonl")
    assert got == [{"value": None}, {"value": 2.0}]
    assert notes == ["JSONL holds one table: only the first sheet (or table) is kept",
                     "NaN and infinities were written as null: value"]


@pytest.mark.parametrize("fmt", ["json", "jsonl"])
def test_finite_toml_numbers_and_text_are_unchanged(tmp_path, fmt):
    got, notes = _convert(tmp_path, "toml", 'value = -1.5\nwhole = 8\nword = "Infinity"\nflag = true\n', fmt)
    expected = {"value": -1.5, "whole": 8, "word": "Infinity", "flag": True}
    assert got == ([expected] if fmt == "jsonl" else expected)
    assert notes == []


@pytest.mark.parametrize("fmt", ["json", "jsonl"])
def test_yaml_nonfinite_scalar_becomes_null(tmp_path, fmt):
    got, notes = _convert(tmp_path, "yaml", ".nan\n", fmt)
    assert got == ([None] if fmt == "jsonl" else None)
    assert notes == ["NaN and infinities were written as null: value"]


@pytest.mark.parametrize("fmt", ["json", "jsonl"])
def test_plist_binary_nonfinite_and_existing_conversion_notes(tmp_path, fmt):
    got, notes = _convert(tmp_path, "plist", plistlib.dumps({"reading": float("inf"), "data": b"\x01\x02"}), fmt)
    expected = {"reading": None, "data": "AQI="}
    assert got == ([expected] if fmt == "jsonl" else expected)
    assert notes == ["Binary data was written as base64 text: data", "NaN and infinities were written as null: reading"]


def test_yaml_nonfinite_mapping_keys_keep_their_json_names(tmp_path):
    got, notes = _convert(tmp_path, "yaml", '.nan: first\n.inf: second\n-.inf: third\n', "json")
    assert got == {"NaN": "first", "Infinity": "second", "-Infinity": "third"}
    assert notes == []


def test_yaml_ordered_map_nonfinite_values_become_null(tmp_path):
    got, notes = _convert(tmp_path, "yaml", '!!omap\n- first: .inf\n- next: 1.5\n', "json")
    assert got == [["first", None], ["next", 1.5]]
    assert notes == ["NaN and infinities were written as null: value"]


@pytest.mark.parametrize("source", ['.inf: first\n"Infinity": second\n', '"Infinity": first\n.inf: second\n'])
def test_yaml_mapping_key_collision_keeps_last_value_as_before(tmp_path, source):
    got, notes = _convert(tmp_path, "yaml", source, "json")
    assert got == {"Infinity": "second"}
    assert notes == []
