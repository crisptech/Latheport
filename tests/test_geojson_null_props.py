"""GeoJSON: a null name or description reads as absent, and properties the map model can't hold are noted (#41)."""
import json

import pytest

from latheport.assurance import Report
from latheport.converters.maps import read_geojson
from latheport.pipeline import convert


def _collection(properties: dict) -> bytes:
    feature = {"type": "Feature", "properties": properties,
               "geometry": {"type": "Point", "coordinates": [2, 1]}}
    return json.dumps({"type": "FeatureCollection", "features": [feature]}).encode()


def test_a_null_name_and_description_read_as_absent():
    m = read_geojson(_collection({"name": None, "description": None}))
    assert (m.points[0].name, m.points[0].desc) == ("", "")


def test_a_null_description_falls_back_to_the_description_property():
    m = read_geojson(_collection({"name": "Cafe", "desc": None, "description": "Open late"}))
    assert (m.points[0].name, m.points[0].desc) == ("Cafe", "Open late")


def test_a_null_name_and_description_do_not_reach_gpx(tmp_path):
    src = tmp_path / "n.geojson"
    src.write_bytes(_collection({"name": None, "description": None}))
    text = convert(src, "gpx", out_dir=tmp_path / "out").read_text(encoding="utf-8")
    assert "None" not in text
    assert "<name>" not in text and "<desc>" not in text


def test_properties_the_maps_cannot_hold_are_reported(tmp_path):
    src = tmp_path / "p.geojson"
    src.write_bytes(_collection({"name": "Cafe", "population": 12345, "rating": 4.5,
                                 "marker-color": "#ff0000"}))
    report = Report()
    convert(src, "csv", out_dir=tmp_path / "out", report=report)
    line = next(n for n in report.notes if "left out" in n)
    assert all(k in line for k in ("population", "rating", "marker-color"))


def test_control_the_name_and_coordinates_still_come_through(tmp_path):
    src = tmp_path / "c.geojson"
    src.write_bytes(_collection({"name": "Cafe"}))
    out = convert(src, "csv", out_dir=tmp_path / "out")
    text = out.read_text(encoding="utf-8")
    assert "Cafe" in text and "2.0" in text


@pytest.mark.parametrize(("count", "expected"), [
    (0, []),
    (1, ["1 feature without a place was left out"]),
    (2, ["2 features without a place were left out"]),
])
def test_null_geometry_reports_the_number_of_features_left_out(tmp_path, count, expected):
    collection = json.loads(_collection({"name": "Cafe"}))
    for i in range(count):
        collection["features"].append({"type": "Feature", "properties": {"name": f"N{i}"}, "geometry": None})
    src = tmp_path / "places.geojson"
    src.write_text(json.dumps(collection), encoding="utf-8")
    report = Report()
    out = convert(src, "kml", out_dir=tmp_path / "out", report=report)
    assert "Cafe" in out.read_text(encoding="utf-8")
    assert [n for n in report.notes if "without a place" in n] == expected
