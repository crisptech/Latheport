"""Excel's first-line separator hint is not CSV data."""

import json

import pytest

from latheport.pipeline import convert


@pytest.mark.parametrize("text,encoding,expected", [
    pytest.param(
        "sep=;\r\nname;price\r\npen;1,5\r\n", "utf-8",
        [{"name": "pen", "price": "1,5"}],
        id="semicolon",
    ),
    pytest.param(
        "sep=\t\nname\tcity\nZoë\tZürich\n", "utf-8-sig",
        [{"name": "Zoë", "city": "Zürich"}],
        id="actual-tab-with-bom",
    ),
    pytest.param(
        "sep=^\nname^value\npen^3\n", "utf-8",
        [{"name": "pen", "value": "3"}],
        id="explicit-single-character",
    ),
    pytest.param(
        'sep=;\r\nname;note\r\npen;"one;two\r\nsep=,\r\nthree"\r\n', "utf-8",
        [{"name": "pen", "note": "one;two\r\nsep=,\r\nthree"}],
        id="quoted-multiline",
    ),
    pytest.param(
        "sep,name\nleft,right\n", "utf-8",
        [{"sep": "left", "name": "right"}],
        id="normal-sep-header",
    ),
    pytest.param(
        "sep=;extra,name\nleft,right\n", "utf-8",
        [{"sep=;extra": "left", "name": "right"}],
        id="longer-header-not-a-hint",
    ),
    pytest.param(
        '"sep=;",name\nleft,right\n', "utf-8",
        [{"sep=;": "left", "name": "right"}],
        id="quoted-header-not-a-hint",
    ),
    pytest.param(
        "value\nsep=;\nother\n", "utf-8",
        [{"value": "sep=;"}, {"value": "other"}],
        id="later-line-not-a-hint",
    ),
])


def test_excel_csv_separator_line(tmp_path, text, encoding, expected):
    source = tmp_path / "input.csv"
    source.write_bytes(text.encode(encoding))
    output = convert(source, "json", out_dir=tmp_path / "out")
    assert json.loads(output.read_text(encoding="utf-8")) == expected
