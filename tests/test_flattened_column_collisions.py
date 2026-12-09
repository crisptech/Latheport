import csv
import json

import pytest

from latheport.pipeline import convert


@pytest.mark.parametrize("fmt, delimiter", [("csv", ","), ("tsv", "\t")])
@pytest.mark.parametrize(
    "data, expected",
    [
        ([{"a": {"b": 1}, "a.b": 2}], [{"a.b": "1", "a.b 2": "2"}]),
        ([{"a.b": 2, "a": {"b": 1}}], [{"a.b": "2", "a.b 2": "1"}]),
        ([{"a": {"b": 1}, "a.b": 2, "a.b 2": 3}],
         [{"a.b": "1", "a.b 2": "2", "a.b 2 2": "3"}]),
        ([{"a": {"b": {"c": 1}, "b.c": 2}, "a.b.c": 3}],
         [{"a.b.c": "1", "a.b.c 2": "2", "a.b.c 3": "3"}]),
        ([{"a": {"b": 1}, "c": 2}], [{"a.b": "1", "c": "2"}]),
        ([{"a": {"b": 1}, "a.b": 2}, {"a.b": 3, "a": {"b": 4}}, {"a.b": 5}],
         [{"a.b": "1", "a.b 2": "2"}, {"a.b": "4", "a.b 2": "3"},
          {"a.b": "", "a.b 2": "5"}]),
        ([{"a": {"b": 1}}, {"a.b": 2}],
         [{"a.b": "1", "a.b 2": ""}, {"a.b": "", "a.b 2": "2"}]),
    ],
)
def test_flattened_columns_keep_values(tmp_path, fmt, delimiter, data, expected):
    source = tmp_path / "source.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    target = convert(source, fmt, out_dir=tmp_path / "out")
    with target.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.DictReader(stream, delimiter=delimiter)) == expected




@pytest.mark.parametrize("fmt", ["xlsx", "sqlite"])
def test_other_tables_keep_colliding_paths(tmp_path, fmt):
    source = tmp_path / "source.json"
    source.write_text(json.dumps([
        {"a": {"b": 1}, "a.b": 2},
        {"a.b": 3, "a": {"b": 4}},
        {"a.b": 5},
    ]), encoding="utf-8")
    target = convert(source, fmt, out_dir=tmp_path / "out")
    if fmt == "xlsx":
        from openpyxl import load_workbook

        book = load_workbook(target, read_only=True)
        try:
            rows = list(book.active.values)
        finally:
            book.close()
    else:
        import sqlite3

        con = sqlite3.connect(target)
        try:
            cursor = con.execute("SELECT * FROM data")
            rows = [tuple(d[0] for d in cursor.description), *cursor.fetchall()]
        finally:
            con.close()
    assert rows == [("a.b", "a.b 2"), (1, 2), (4, 3), (None, 5)]


def test_ini_section_keeps_colliding_paths(tmp_path):
    from configparser import ConfigParser

    source = tmp_path / "source.json"
    source.write_text(json.dumps({"section": {"a": {"b": 1}, "a.b": 2}}),
                      encoding="utf-8")
    target = convert(source, "ini", out_dir=tmp_path / "out")
    config = ConfigParser()
    config.read(target, encoding="utf-8")
    assert dict(config["section"]) == {"a.b": "1", "a.b 2": "2"}


def test_existing_numbered_header_is_not_overwritten(tmp_path):
    source = tmp_path / "source.json"
    source.write_text(json.dumps([{"a.b 2": 3, "a": {"b": 1}, "a.b": 2}]),
                      encoding="utf-8")
    target = convert(source, "csv", out_dir=tmp_path / "out")
    with target.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.DictReader(stream)) == [{"a.b 2": "3", "a.b": "1", "a.b 3": "2"}]
