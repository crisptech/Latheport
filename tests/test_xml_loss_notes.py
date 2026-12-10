"""Report when XML's grouped data representation loses ordering (#24)."""

import json

import pytest

from latheport.assurance import Report
from latheport.pipeline import convert


@pytest.mark.parametrize(("xml", "expected", "note"), [
    ("<r><a>1</a><b>x</b><a>2</a></r>", {"r": {"a": ["1", "2"], "b": "x"}},
     "Interleaved XML children were grouped by name; their order was not kept"),
    ("<p>Hello <b>big</b> world</p>", {"p": {"b": "big", "#text": "Hello world"}},
     "Text after XML children was moved into the element's text"),
    ("<r><a>1</a><a>2</a>\n <b>x</b></r>", {"r": {"a": ["1", "2"], "b": "x"}}, None),
    ("<p>Hello <b>big</b></p>", {"p": {"b": "big", "#text": "Hello"}}, None),
])
def test_xml_loss_notes(tmp_path, xml, expected, note):
    src = tmp_path / "source.xml"
    src.write_text(xml, encoding="utf-8")
    report = Report()
    result = convert(src, "json", out_dir=tmp_path / "output", report=report)

    assert json.loads(result.read_text(encoding="utf-8")) == expected
    assert report.notes == ([note] if note else [])
