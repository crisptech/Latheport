"""GPX keeps heart rate, cadence, comments and symbols, and names what it can't hold (#44)."""
import csv
import io

from latheport.assurance import Report
from latheport.converters.maps import read_gpx, write_gpx
from latheport.pipeline import convert

NS = ('xmlns="http://www.topografix.com/GPX/1/1" '
      'xmlns:t="http://www.garmin.com/xmlschemas/TrackPointExtension/v1"')

TRACK = ('<wpt lat="1" lon="2"><ele>10</ele><name>Summit</name><cmt>Windy, bring a coat</cmt>'
         '<sym>Summit</sym></wpt>'
         '<trk><name>Run</name><trkseg><trkpt lat="1" lon="2"><ele>5</ele>'
         '<time>2024-01-01T00:00:00Z</time><extensions><t:TrackPointExtension>'
         '<t:hr>152</t:hr><t:cad>88</t:cad></t:TrackPointExtension></extensions></trkpt></trkseg></trk>')


def _gpx(body: str, ns: str = NS) -> bytes:
    return f'<gpx version="1.1" {ns}>{body}</gpx>'.encode()


def _to_csv(tmp_path, body: str, ns: str = NS):
    src = tmp_path / "in.gpx"
    src.write_bytes(_gpx(body, ns))
    report = Report()
    out = convert(src, "csv", out_dir=tmp_path / "out", report=report)
    return out.read_text(encoding="utf-8-sig"), report


def _rows(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text)))


def test_the_extension_columns_and_the_comment_reach_the_csv(tmp_path):
    text, report = _to_csv(tmp_path, TRACK)
    waypoint, track = _rows(text)
    assert (waypoint["description"], waypoint["symbol"]) == ("Windy, bring a coat", "Summit")
    assert (track["heart_rate"], track["cadence"]) == ("152", "88")
    assert report.notes == []


def test_desc_keeps_precedence_over_cmt_and_the_dropped_cmt_is_reported(tmp_path):
    text, report = _to_csv(tmp_path, '<wpt lat="1" lon="2"><desc>Ridge</desc><cmt>Windy</cmt></wpt>')
    assert _rows(text)[0]["description"] == "Ridge"
    assert any("cmt (1)" in n for n in report.notes)


def test_the_extension_is_found_by_namespace_not_by_prefix(tmp_path):
    ns = ('xmlns="http://www.topografix.com/GPX/1/1" '
          'xmlns:gpxx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1"')
    body = ('<trk><trkseg><trkpt lat="1" lon="2"><extensions><gpxx:TrackPointExtension>'
            '<gpxx:hr>140</gpxx:hr></gpxx:TrackPointExtension></extensions></trkpt></trkseg></trk>')
    text, _ = _to_csv(tmp_path, body, ns)
    assert _rows(text)[0]["heart_rate"] == "140"


def test_a_points_cadence_wins_over_its_segments(tmp_path):
    body = ('<trk><trkseg><extensions><t:TrackPointExtension><t:cad>70</t:cad></t:TrackPointExtension>'
            '</extensions><trkpt lat="1" lon="2"><extensions><t:TrackPointExtension><t:cad>88</t:cad>'
            '</t:TrackPointExtension></extensions></trkpt><trkpt lat="1" lon="3"/></trkseg></trk>')
    text, _ = _to_csv(tmp_path, body)
    assert [r["cadence"] for r in _rows(text)] == ["88", "70"]


def test_what_the_extensions_hold_is_one_note_for_the_whole_file(tmp_path):
    body = ('<wpt lat="1" lon="2"><type>peak</type></wpt><trk><trkseg>'
            + "".join(f'<trkpt lat="1" lon="{lon}"><extensions><power>25{i}</power></extensions></trkpt>'
                      for i, lon in enumerate((2, 3, 4)))
            + '</trkseg></trk>')
    _, report = _to_csv(tmp_path, body)
    assert len(report.notes) == 1
    assert "type (1)" in report.notes[0] and "power (3)" in report.notes[0]


def test_a_track_with_none_of_these_fields_is_not_changed(tmp_path):
    body = ('<wpt lat="1" lon="2"><name>Summit</name></wpt><trk><name>Run</name><trkseg>'
            '<trkpt lat="1" lon="2"><ele>5</ele><time>2024-01-01T00:00:00Z</time></trkpt></trkseg></trk>')
    text, report = _to_csv(tmp_path, body)
    assert text.splitlines()[0] == "type,name,segment,latitude,longitude,elevation,time,description"
    assert report.notes == []


def test_gpx_to_gpx_keeps_the_extension_and_the_symbol():
    once = write_gpx(read_gpx(_gpx(TRACK)))
    back = read_gpx(once)
    assert (back.points[0].sym, back.points[0].desc) == ("Summit", "Windy, bring a coat")
    point = back.lines[0].segments[0][0]
    assert (point.hr, point.cad) == ("152", "88")


def test_map_files_without_a_place_for_them_say_so(tmp_path):
    source = tmp_path / "ride.gpx"
    source.write_bytes(_gpx('<wpt lat="1" lon="2"><name>Hut</name><sym>Lodge</sym></wpt>'
                            '<trk><trkseg><trkpt lat="1" lon="2"><extensions><t:TrackPointExtension>'
                            '<t:hr>120</t:hr></t:TrackPointExtension></extensions></trkpt>'
                            '<trkpt lat="1.1" lon="2"/></trkseg></trk>'))
    for fmt in ("kml", "kmz", "geojson"):
        report = Report()
        convert(source, fmt, out_dir=tmp_path / fmt, report=report)
        assert [n for n in report.notes if "symbols, heart rate" in n], (fmt, report.notes)
    report = Report()
    convert(source, "csv", out_dir=tmp_path / "csv", report=report)  # CONTROL: a table has columns for them
    assert not [n for n in report.notes if "no place" in n]
