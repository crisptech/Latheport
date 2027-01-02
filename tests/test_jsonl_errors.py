"""A bad JSON Lines record names its physical line and column in the file."""

import json

import pytest

from latheport.cli import main
from latheport.errors import ConversionError
from latheport.pipeline import convert


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("target", ["csv", "json"])
def test_jsonl_error_counts_blank_lines(tmp_path, ending, target):
    src = tmp_path / "bad.jsonl"
    text = ending.join(['{"text":"before\u2028after\u0085"}', "", "  \t", '  {"x": }', '{"x":2}'])
    src.write_bytes(text.encode("utf-8"))
    out = tmp_path / "out"

    with pytest.raises(ConversionError, match="Line 4 isn't JSON: Expecting value at column 9"):
        convert(src, target, out_dir=out)
    assert not list(out.glob("*"))



@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_jsonl_error_at_end_of_line(tmp_path, ending):
    src = tmp_path / "bad.jsonl"
    src.write_bytes(ending.join(['{"a": 1}', "{", ""]).encode("utf-8"))

    with pytest.raises(ConversionError,
                       match="Line 2 isn't JSON: Expecting property name enclosed in double quotes at column 2"):
        convert(src, "json", out_dir=tmp_path / "out")


def test_jsonl_error_reports_first_line(tmp_path):
    src = tmp_path / "bad.jsonl"
    src.write_text("not json", encoding="utf-8")

    with pytest.raises(ConversionError, match="Line 1 isn't JSON: Expecting value at column 1"):
        convert(src, "json", out_dir=tmp_path / "out")


def test_jsonl_error_in_cli_json_output(tmp_path, capsys):
    src = tmp_path / "bad.jsonl"
    src.write_bytes(b'{"a": 1}\n\nnot json\n')
    out = tmp_path / "out"

    assert main([str(src), "--to", "csv", "-o", str(out), "--json"]) == 1
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any("Line 3 isn't JSON: Expecting value at column 1" in message.get("error", "")
               for message in messages)
    assert not list(out.glob("*"))


def test_jsonl_accepts_valid_records_with_blank_lines(tmp_path):
    src = tmp_path / "valid.jsonl"
    src.write_bytes(b'\r\n{"a":1}\r\n \t\r\n{"a":2}')
    out = convert(src, "json", out_dir=tmp_path / "out")
    assert json.loads(out.read_text(encoding="utf-8")) == [{"a": 1}, {"a": 2}]


def test_multiline_json_error_unchanged(tmp_path):
    src = tmp_path / "bad.json"
    src.write_text('{"a": 1,\n"b": }', encoding="utf-8")

    with pytest.raises(ConversionError, match="Expecting value: line 2 column 6"):
        convert(src, "yaml", out_dir=tmp_path / "out")
