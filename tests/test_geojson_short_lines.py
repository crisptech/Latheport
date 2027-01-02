"""A route or track part becomes a GeoJSON line only if it has at least two positions."""

import json

import pytest

from latheport.assurance import Report, Unreadable, inspect
from latheport.cli import main
from latheport.errors import ConversionError
from latheport.pipeline import convert


def _gpx(tmp_path, features):
    src = tmp_path / "map.gpx"
    src.write_text('<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">'
                   + features + '</gpx>', encoding="utf-8")
    return src


def _geojson(tmp_path, features):
    src = _gpx(tmp_path, features)
    report = Report()
    out = convert(src, "geojson", out_dir=tmp_path / "out", report=report)
    return json.loads(out.read_text(encoding="utf-8"))["features"], report


def _note(report, phrase):
    return next(n for n in report.notes if phrase in n.lower())


def test_a_one_point_route_becomes_a_named_point(tmp_path):
    features, report = _geojson(tmp_path, '<rte><name>Ridge</name><desc>Take water</desc>'
                               '<rtept lat="1" lon="2"><ele>3.5</ele><time>2026-01-01T00:00:00Z</time></rtept></rte>')
    point, = features
    assert point["geometry"] == {"type": "Point", "coordinates": [2, 1, 3.5]}
    assert point["properties"]["name"] == "Ridge"
    assert point["properties"]["desc"] == "Take water"
    assert point["properties"]["time"] == "2026-01-01T00:00:00Z"
    assert "coordTimes" not in point["properties"]
    assert not report.warnings
    assert set(_note(report, "one point").affects) == {"places", "tracks"}
    checks = {c.name: c for c in report.checks}
    assert (checks["Places"].before, checks["Places"].after, checks["Places"].state) == (0, 1, "expected")
    assert (checks["Tracks"].before, checks["Tracks"].after, checks["Tracks"].state) == (1, 0, "expected")


def test_mixed_track_parts_keep_all_points_and_times(tmp_path):
    features, report = _geojson(tmp_path, '<wpt lat="0" lon="0"><name>Hut</name></wpt>'
        '<trk><name>Walk</name><desc>Path</desc><trkseg/>'
        '<trkseg><trkpt lat="1" lon="2"><ele>0</ele><time>t1</time></trkpt></trkseg>'
        '<trkseg><trkpt lat="3" lon="4"><time>t2</time></trkpt><trkpt lat="5" lon="6"/></trkseg>'
        '<trkseg><trkpt lat="7" lon="8"><time>t3</time></trkpt></trkseg>'
        '<trkseg><trkpt lat="9" lon="10"/><trkpt lat="11" lon="12"><time>t4</time></trkpt></trkseg></trk>')
    points = [f for f in features if f["geometry"]["type"] == "Point"]
    assert len(points) == 3
    assert points[0]["properties"] == {"name": "Hut"}
    promoted = points[1:]
    assert [f["geometry"]["coordinates"] for f in promoted] == [[2, 1, 0], [8, 7]]
    assert [f["properties"]["time"] for f in promoted] == ["t1", "t3"]
    assert all(f["properties"]["name"] == "Walk" and f["properties"]["desc"] == "Path" for f in promoted)
    line, = [f for f in features if f["geometry"]["type"] != "Point"]
    assert line["geometry"] == {"type": "MultiLineString",
                                "coordinates": [[[4, 3], [6, 5]], [[10, 9], [12, 11]]]}
    assert line["properties"]["coordTimes"] == [["t2", ""], ["", "t4"]]
    assert not report.warnings
    assert _note(report, "one point").affects == ("places",)
    assert not _note(report, "without points").affects


def test_a_track_of_singletons_keeps_separate_points(tmp_path):
    features, report = _geojson(tmp_path, '<trk><trkseg><trkpt lat="1" lon="2"><name>First</name>'
        '<desc>Water</desc><time>t1</time></trkpt></trkseg><trkseg><trkpt lat="3" lon="4"><name>Second</name>'
        '<time>t2</time></trkpt></trkseg></trk>')
    assert [f["geometry"] for f in features] == [
        {"type": "Point", "coordinates": [2, 1]}, {"type": "Point", "coordinates": [4, 3]}]
    assert [f["properties"]["name"] for f in features] == ["First", "Second"]
    assert features[0]["properties"]["desc"] == "Water"
    assert [f["properties"]["time"] for f in features] == ["t1", "t2"]
    assert not report.warnings


def test_empty_parts_are_left_out_with_a_note(tmp_path):
    features, report = _geojson(tmp_path, '<wpt lat="0" lon="0"/><rte><name>Empty</name></rte>'
        '<trk><name>Empty track</name><trkseg/></trk>'
        '<rte><name>Normal</name><rtept lat="1" lon="2"/><rtept lat="3" lon="4"/></rte>')
    assert [f["geometry"] for f in features] == [
        {"type": "Point", "coordinates": [0, 0]},
        {"type": "LineString", "coordinates": [[2, 1], [4, 3]]}]
    assert _note(report, "without points").affects == ("tracks",)
    assert not report.warnings


def test_two_point_routes_and_waypoints_are_unchanged(tmp_path):
    features, report = _geojson(tmp_path, '<wpt lat="0" lon="0"><name>Hut</name></wpt>'
        '<rte><name>Normal</name><rtept lat="1" lon="2"/><rtept lat="3" lon="4"/></rte>')
    assert features == [
        {"type": "Feature", "properties": {"name": "Hut"}, "geometry": {"type": "Point", "coordinates": [0, 0]}},
        {"type": "Feature", "properties": {"name": "Normal", "kind": "route"},
         "geometry": {"type": "LineString", "coordinates": [[2, 1], [4, 3]]}}]
    assert not report.warnings
    assert not report.notes


def test_cli_reports_single_point_fallback(tmp_path, capsys):
    src = _gpx(tmp_path, '<rte><name>R</name><rtept lat="1" lon="2"/></rte>')
    out = tmp_path / "out"
    assert main([str(src), "--to", "geojson", "-o", str(out), "--json"]) == 0
    feature, = json.loads((out / "map.geojson").read_text(encoding="utf-8"))["features"]
    assert feature["geometry"] == {"type": "Point", "coordinates": [2, 1]}
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any("one point" in n.lower() for m in messages for n in (m.get("notes") or []))


def test_other_map_formats_do_not_change_shape(tmp_path):
    src = _gpx(tmp_path, '<trk><name>Walk</name><trkseg/><trkseg><trkpt lat="1" lon="2"/></trkseg></trk>')
    report = Report()
    out = convert(src, "kml", out_dir=tmp_path / "out", report=report)
    assert "<LineString>" in out.read_text(encoding="utf-8")
    assert not any("one point" in n.lower() or "without points" in n.lower() for n in report.notes)


def test_empty_geojson_output_is_valid_and_reported_as_empty(tmp_path):
    features, report = _geojson(tmp_path, '<rte/><trk><trkseg/></trk>')
    assert features == []
    assert not report.warnings
    assert _note(report, "without points").affects == ("tracks",)
    tracks = next(c for c in report.checks if c.name == "Tracks")
    assert (tracks.before, tracks.after, tracks.state) == (2, 0, "expected")


def test_an_empty_map_still_cannot_be_converted_to_another_format(tmp_path):
    src = tmp_path / "empty.geojson"
    src.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    with pytest.raises(ConversionError, match="No places or tracks"):
        convert(src, "kml", report=Report(), out_dir=tmp_path / "out")


@pytest.mark.parametrize("text", ['{"type":"FeatureCollection","features":null}',
                                  '{"type":"FeatureCollection","features":[{"type":"bogus"}]}'])
def test_malformed_empty_geojson_is_not_measured_as_a_valid_empty_collection(tmp_path, text):
    src = tmp_path / "bad.geojson"
    src.write_text(text, encoding="utf-8")
    with pytest.raises(Unreadable):
        inspect(src, "geojson")
