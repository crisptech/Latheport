"""A YAML value keeps the kind it was written as: only true and false are booleans, so a country code `NO`,
the word `yes` and a switch written `on` stay text instead of becoming true or false, and a number written
with a leading zero (`010`) stays as written instead of turning into octal 8 or losing its zero. Each test
here reads YAML the way the converter does (through `data.load`) or converts it (through `pipeline.convert`),
so it fails if the YAML 1.1 rules come back. The round-trip tests at the end also check what the converter
writes: YAML it makes has to read back as it went in, here and in a tool that still reads YAML 1.1."""

from __future__ import annotations

import json
import math

import yaml

from latheport import pipeline
from latheport.converters import data


def read(tmp_path, text: str):
    src = tmp_path / "in.yaml"
    src.write_text(text, encoding="utf-8")
    return data.load(src, "yaml")


def test_words_yaml_1_1_read_as_booleans_stay_text(tmp_path):
    got = read(tmp_path, "country: NO\nlang: no\nyes_please: yes\nswitch_on: on\nswitch_off: off\n"
                          "short_n: N\nshort_y: Y\n")
    assert got == {"country": "NO", "lang": "no", "yes_please": "yes", "switch_on": "on",
                   "switch_off": "off", "short_n": "N", "short_y": "Y"}


def test_true_and_false_are_still_booleans(tmp_path):
    got = read(tmp_path, "a: true\nb: True\nc: TRUE\nd: false\ne: False\nf: FALSE\n")
    assert got == {"a": True, "b": True, "c": True, "d": False, "e": False, "f": False}


def test_a_number_with_a_leading_zero_is_left_as_written(tmp_path):
    """010 is a zip code or a room number far more often than it is octal, and 8 lost both the digits."""
    got = read(tmp_path, "zip: 010\nzeros: 00\nroom: '010'\nplain: 10\nzero: 0\n")
    assert got == {"zip": "010", "zeros": "00", "room": "010", "plain": 10, "zero": 0}


def test_octal_is_written_0o_and_other_bases_keep_yaml_1_2s_forms(tmp_path):
    got = read(tmp_path, "octal: 0o10\nhex: 0x10\nbinary: 0b10\nnegative: -10\nplus: +10\n")
    assert got == {"octal": 8, "hex": 16, "binary": 2, "negative": -10, "plus": 10}


def test_numbers_yaml_1_1_only_read_are_text(tmp_path):
    """1_000 and 1:30 are YAML 1.1's spellings (1000, and ninety by base sixty); YAML 1.2 has neither."""
    got = read(tmp_path, "underscored: 1_000\nsexagesimal: 1:30\ntime: 12:30:00\n")
    assert got == {"underscored": "1_000", "sexagesimal": "1:30", "time": "12:30:00"}


def test_floats_are_read_with_or_without_a_dot_and_exponent(tmp_path):
    got = read(tmp_path, "a: 1.5\nb: .5\nc: 1.\nd: 1e3\ne: -1.2e-3\nf: .inf\n")
    assert got == {"a": 1.5, "b": 0.5, "c": 1.0, "d": 1000.0, "e": -0.0012, "f": float("inf")}


def test_a_number_too_big_for_a_float_stays_the_text_it_was_written_as(tmp_path):
    """1e400 overflows a float to infinity and the value written is lost, so YAML 1.1 left it as text;
    the 1.2 reader has to do the same, for negative and positive exponents alike."""
    got = read(tmp_path, "code: 1e400\nsha: 9e99999\nneg: -1e400\nplus: +9e99999\ndotted: 1.0e400\n")
    assert got == {"code": "1e400", "sha": "9e99999", "neg": "-1e400", "plus": "+9e99999",
                   "dotted": "1.0e400"}


def test_a_written_infinity_or_nan_is_still_a_float(tmp_path):
    """Only a number that overflowed stays text; .inf and .nan were written as floats on purpose."""
    got = read(tmp_path, "a: .inf\nb: +.Inf\nc: -.INF\nd: .nan\n")
    assert math.isinf(got["a"]) and got["a"] > 0
    assert math.isinf(got["b"]) and got["b"] > 0
    assert math.isinf(got["c"]) and got["c"] < 0
    assert math.isnan(got["d"])


def test_converting_an_overflowing_number_to_json_keeps_the_text(tmp_path):
    """The values stay JSON strings, so the JSON can be parsed and nothing becomes Infinity."""
    src = tmp_path / "a.yaml"
    src.write_text("code: 1e400\nsha: 9e99999\nneg: -1e400\n", encoding="utf-8")
    out = pipeline.convert(src, "json", out_dir=tmp_path / "out")
    text = out.read_text(encoding="utf-8-sig")
    assert "Infinity" not in text
    assert json.loads(text) == {"code": "1e400", "sha": "9e99999", "neg": "-1e400"}


def test_quoted_values_read_the_same_as_before(tmp_path):
    """The control: quoting was the only way to keep NO and 010 before, and it still works."""
    got = read(tmp_path, "country: 'NO'\nzip: '010'\nflag: 'true'\n")
    assert got == {"country": "NO", "zip": "010", "flag": "true"}


def test_converting_to_json_keeps_the_country_and_the_code(tmp_path):
    src = tmp_path / "n.yaml"
    src.write_text("country: NO\nlang: no\noctalish: 010\nquoted: 'NO'\nflag: true\n", encoding="utf-8")
    out = pipeline.convert(src, "json", out_dir=tmp_path / "out")
    got = json.loads(out.read_text(encoding="utf-8-sig"))
    assert got == {"country": "NO", "lang": "no", "octalish": "010", "quoted": "NO", "flag": True}


def test_yaml_written_by_latheport_reads_back_as_it_went_in(tmp_path):
    """A string that YAML 1.1 or YAML 1.2 would read as something else is quoted on the way out, so anyone's
    YAML keeps it: 1.1 alone quoted only NO and 010, and the 1.2 reader took 1e3 for 1000.0 and 0o10 for 8."""
    vals = {"a": "1e3", "b": "0o10", "c": "1.5e3", "d": "1E5", "k": "-1e-3", "f": "NO", "g": "010",
            "m": "1e400", "n": "9e99999"}
    src = tmp_path / "in.json"
    src.write_text(json.dumps(vals), encoding="utf-8")
    out = pipeline.convert(src, "yaml", out_dir=tmp_path / "out")
    back = data.load(out, "yaml")
    assert {k: (v, back[k]) for k, v in vals.items() if back[k] != v} == {}
    assert back == vals
    # quoted for YAML 1.1 as well, so a tool that still reads 1.1 sees the same values
    assert yaml.safe_load(out.read_text(encoding="utf-8")) == vals


def test_yaml_written_by_latheport_keeps_a_boolean(tmp_path):
    src = tmp_path / "in.json"
    src.write_text(json.dumps({"country": "NO", "zip": "010", "flag": True}), encoding="utf-8")
    out = pipeline.convert(src, "yaml", out_dir=tmp_path / "out")
    assert data.load(out, "yaml") == {"country": "NO", "zip": "010", "flag": True}
