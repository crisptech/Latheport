import json
import xml.etree.ElementTree as ET

from latheport.assurance import Report
from latheport.pipeline import convert


def _convert_json(tmp_path, data):
    src = tmp_path / "source.json"
    src.write_text(json.dumps(data), encoding="utf-8")
    report = Report()
    dst = convert(src, "xml", out_dir=tmp_path / "out", report=report)
    return ET.parse(dst).getroot(), report


def test_json_to_xml_reports_renamed_keys(tmp_path):
    root, report = _convert_json(tmp_path, {"order": {"first name": "Ann", "2nd": "x"}})

    assert root.findtext("first_name") == "Ann"
    assert root.findtext("_2nd") == "x"
    assert any("renam" in note.lower() for note in report.notes)


def test_json_to_xml_keeps_empty_list_as_an_empty_element(tmp_path):
    root, _ = _convert_json(tmp_path, {"order": {"tags": []}})

    tags = root.find("tags")
    assert tags is not None
    assert tags.text is None and len(tags) == 0


def test_json_to_xml_drops_invalid_characters_and_reports_the_loss(tmp_path):
    root, report = _convert_json(tmp_path, {"order": {"@id": "a\u0001b", "#text": "x\u0000y\té"}})

    assert root.attrib["id"] == "ab"
    assert root.text == "xy\té"
    assert any("character" in note.lower() for note in report.notes)
    assert not report.warnings


def test_json_to_xml_preserves_normal_names_and_values(tmp_path):
    root, report = _convert_json(tmp_path, {"order": {"lines": ["only one", "two"], "ok": True}})

    assert [element.text for element in root.findall("lines")] == ["only one", "two"]
    assert root.findtext("ok") == "true"
    assert not report.notes
