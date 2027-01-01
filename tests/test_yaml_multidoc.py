"""YAML streams with several documents load as a list instead of PyYAML's "expected a single document" (#32)."""
import json

import pytest

from latheport.assurance import Report
from latheport.converters import data
from latheport.errors import ConversionError
from latheport.pipeline import convert


def test_two_documents_become_a_list_of_two(tmp_path):
    src = tmp_path / "m.yaml"
    src.write_text("name: first\n---\nname: second\n", encoding="utf-8")
    out = convert(src, "json", out_dir=tmp_path / "out")
    assert json.loads(out.read_text(encoding="utf-8")) == [{"name": "first"}, {"name": "second"}]


def test_three_documents_keep_their_order():
    docs = data._load_yaml("a: 1\n---\na: 2\n---\na: 3\n")
    assert docs == [{"a": 1}, {"a": 2}, {"a": 3}]


def test_control_a_single_document_stays_a_mapping(tmp_path):
    src = tmp_path / "s.yaml"
    src.write_text("name: first\n", encoding="utf-8")
    out = convert(src, "json", out_dir=tmp_path / "out")
    assert json.loads(out.read_text(encoding="utf-8")) == {"name": "first"}
    assert data._load_yaml("name: first\n") == {"name": "first"}
    assert data._load_yaml("") is None


def test_the_alias_bomb_guard_still_covers_every_document(tmp_path):
    lines, prev = ['a: &a ["x","x","x","x","x","x","x","x","x","x"]'], "a"
    for i in range(1, 7):
        name = chr(ord("a") + i)
        lines.append(f"{name}: &{name} [" + ",".join(f"*{prev}" for _ in range(10)) + "]")
        prev = name
    src = tmp_path / "bomb.yaml"
    src.write_text("ok: 1\n---\n" + "\n".join(lines), encoding="utf-8")
    with pytest.raises(ConversionError, match="aliases expand to 12,345,688 values"):
        convert(src, "json", out_dir=tmp_path / "out", report=Report())


def test_the_limit_counts_all_documents_together():
    row = "a: &a [" + ",".join("x" * 1 for _ in range(300)) + "]\nb: [" + ",".join("*a" for _ in range(300)) + "]\n"
    assert len(data._load_yaml(row)["b"]) == 300  # one such document is fine
    with pytest.raises(ConversionError, match="too many to convert"):
        data._load_yaml("---\n".join([row] * 40))


def test_a_separator_with_nothing_after_it_is_not_a_document():
    assert data._load_yaml("---\na: 1\n---\n") == {"a": 1}
    assert data._load_yaml("a: 1\n---\n---\nb: 2\n") == [{"a": 1}, {"b": 2}]
    assert data._load_yaml("a: 1\n---\nnull\n") == [{"a": 1}, None]
