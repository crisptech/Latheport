"""JSON Lines record boundaries do not split Unicode characters inside strings."""

import json

import pytest

from latheport.assurance import Report
from latheport.errors import ConversionError
from latheport.pipeline import convert


@pytest.mark.parametrize("character", ["\u2028", "\u0085", "x"])
def test_jsonl_preserves_characters_inside_strings(tmp_path, character):
    records = [{"text": f"before{character}after"}, {"text": "second"}]
    source = tmp_path / "example.json"
    source.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")

    written = Report()
    jsonl = convert(source, "jsonl", out_dir=tmp_path / "jsonl", report=written)
    assert not written.warnings
    assert [json.loads(line) for line in jsonl.read_text(encoding="utf-8").split("\n") if line] == records

    read = Report()
    converted = convert(jsonl, "json", out_dir=tmp_path / "converted", report=read)
    assert not read.warnings
    assert json.loads(converted.read_text(encoding="utf-8")) == records


@pytest.mark.parametrize("line_ending", ["\n", "\r\n"])
@pytest.mark.parametrize("terminal_newline", [True, False])
def test_jsonl_accepts_ascii_line_endings_and_optional_final_newline(tmp_path, line_ending, terminal_newline):
    source = tmp_path / "example.jsonl"
    records = [{"text": "first"}, {"text": "second"}]
    text = line_ending.join(json.dumps(record) for record in records)
    source.write_bytes((text + (line_ending if terminal_newline else "")).encode("utf-8"))

    converted = convert(source, "json", out_dir=tmp_path / "converted")
    assert json.loads(converted.read_text(encoding="utf-8")) == records


@pytest.mark.parametrize("character", ["\u2028", "\u0085"])
def test_jsonl_does_not_treat_unicode_between_records_as_delimiter(tmp_path, character):
    source = tmp_path / "example.jsonl"
    source.write_text(f'{{"text":"first"}}{character}{{"text":"second"}}\n', encoding="utf-8")

    with pytest.raises(ConversionError, match="Extra data"):
        convert(source, "json", out_dir=tmp_path / "converted")
