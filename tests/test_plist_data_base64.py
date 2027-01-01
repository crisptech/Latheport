"""A property list's <data> is bytes: the text targets write them as base64, with a note."""

import contextlib
import json
import plistlib
import sqlite3

from latheport.assurance import Report
from latheport.pipeline import convert

BYTES = bytes([0, 1, 255, 16])
BASE64 = "AAH/EA=="


def _convert(tmp_path, data, fmt):
    src = tmp_path / "icon.plist"
    src.write_bytes(plistlib.dumps(data))
    report = Report()
    dst = convert(src, fmt, out_dir=tmp_path / fmt, report=report)
    return dst, report


def _base64_notes(report):
    return [note for note in report.notes if "base64" in note]


def test_plist_data_to_json_is_base64_text(tmp_path):
    dst, report = _convert(tmp_path, {"icon": BYTES, "name": "x"}, "json")

    assert json.loads(dst.read_text(encoding="utf-8-sig"))["icon"] == BASE64
    notes = _base64_notes(report)
    assert len(notes) == 1 and notes[0].endswith(": icon")


def test_plist_data_to_yaml_is_base64_text(tmp_path):
    dst, report = _convert(tmp_path, {"icon": BYTES, "name": "x"}, "yaml")

    text = dst.read_text(encoding="utf-8-sig")
    assert "b'" not in text and f"icon: {BASE64}" in text
    assert len(_base64_notes(report)) == 1


def test_plist_string_to_json_is_unchanged(tmp_path):
    dst, report = _convert(tmp_path, {"name": "x"}, "json")

    assert json.loads(dst.read_text(encoding="utf-8-sig")) == {"name": "x"}
    assert _base64_notes(report) == []


def test_sqlite_keeps_the_bytes_themselves(tmp_path):
    dst, report = _convert(tmp_path, {"icon": BYTES, "name": "x", "parts": [BYTES]}, "sqlite")

    with contextlib.closing(sqlite3.connect(dst)) as con:
        assert con.execute("SELECT icon, name, parts FROM data").fetchall() == [(BYTES, "x", f'["{BASE64}"]')]
        assert {row[1]: row[2] for row in con.execute("PRAGMA table_info(data)")}["icon"] == "BLOB"
    notes = _base64_notes(report)
    assert len(notes) == 1 and notes[0].endswith(": parts")
