from xml.etree import ElementTree as ET

import pytest

from latheport.converters import maps

KML = "http://www.opengis.net/kml/2.2"
GX = "http://www.google.com/kml/ext/2.2"
NS = {"kml": KML, "gx": GX, "gpx": "http://www.topografix.com/GPX/1/1"}
TIMES = [
    "2026-06-01T10:00:00.123Z",
    "2026-06-01T11:02:00+01:00",
    "2026-06-01T10:03:00Z",
    "2026-06-01T10:04:00Z",
]


@pytest.fixture
def timed_gpx(tmp_path):
    path = tmp_path / "timed.gpx"
    path.write_text(f"""\
<gpx xmlns="{NS['gpx']}" version="1.1" creator="test">
  <wpt lat="51.1" lon="-0.1"><time>{TIMES[0]}</time><name>Waypoint</name></wpt>
  <rte><name>Route</name><rtept lat="51.1" lon="-0.1"/><rtept lat="51.2" lon="-0.2"/></rte>
  <trk><name>Track</name><trkseg>
    <trkpt lat="51.1" lon="-0.1"><ele>123.5</ele><time>{TIMES[1]}</time></trkpt>
    <trkpt lat="51.2" lon="-0.2"><time>{TIMES[2]}</time></trkpt>
    <trkpt lat="51.3" lon="-0.3"><ele>0</ele><time>{TIMES[3]}</time></trkpt>
  </trkseg></trk>
</gpx>
""", encoding="utf-8")
    return path


def _gpx_times(data):
    return [time.text for time in ET.fromstring(data).findall(".//gpx:time", NS)]


def test_kml_round_trip_keeps_times(timed_gpx):
    kml = maps.write_kml(maps.read_gpx(timed_gpx.read_bytes()))
    restored = maps.read_kml(kml)
    assert _gpx_times(maps.write_gpx(restored)) == TIMES
    assert [p.ele for p in restored.lines[1].segments[0]] == [123.5, None, 0]

    root = ET.fromstring(kml)
    track = root.find(".//gx:Track", NS)
    assert [child.tag for child in track] == [f"{{{KML}}}when"] * 3 + [f"{{{GX}}}coord"] * 3
    assert len(root.findall(".//kml:LineString", NS)) == 1  # The untimed route.


def test_kmz_round_trip_keeps_times(tmp_path, timed_gpx):
    kmz = tmp_path / "timed.kmz"
    restored = tmp_path / "restored.gpx"
    maps.map_convert(timed_gpx, kmz, "gpx", "kmz")
    maps.map_convert(kmz, restored, "kmz", "gpx")
    assert _gpx_times(restored.read_bytes()) == TIMES


def test_timed_segments_form_one_multitrack():
    segments = [[maps.Point(51.1, -0.1, time=t)] for t in TIMES]
    kml = maps.write_kml(maps.Map(lines=[maps.Line("Walk", segments=segments)]))
    root = ET.fromstring(kml)
    tracks = root.findall(".//gx:MultiTrack/gx:Track", NS)
    assert [track.findtext("kml:when", namespaces=NS) for track in tracks] == TIMES
    assert maps.read_kml(kml).lines[0].segments == segments


def test_mixed_segments_keep_their_order_and_geometry():
    timed = [maps.Point(51.1, -0.1, time=TIMES[0]), maps.Point(51.2, -0.2, time=TIMES[1])]
    untimed = [maps.Point(51.3, -0.3), maps.Point(51.4, -0.4)]
    partial = [maps.Point(51.5, -0.5, time=TIMES[2]), maps.Point(51.6, -0.6)]
    kml = maps.write_kml(maps.Map(lines=[maps.Line(segments=[untimed, timed, partial])]))
    group = ET.fromstring(kml).find(".//kml:MultiGeometry", NS)
    assert [child.tag for child in group] == [f"{{{KML}}}LineString", f"{{{GX}}}Track", f"{{{KML}}}LineString"]
    restored = maps.read_kml(kml).lines[0].segments
    assert restored[:2] == [untimed, timed]
    assert restored[2] == [maps.Point(p.lat, p.lon) for p in partial]


def test_untimed_track_and_non_track_lines_keep_static_geometries():
    untimed = [maps.Point(51.1, -0.1), maps.Point(51.2, -0.2)]
    timed = [maps.Point(51.1, -0.1, time=t) for t in TIMES]
    lines = [
        maps.Line("Untimed", segments=[untimed]),
        maps.Line("Route", kind="route", segments=[timed]),
        maps.Line("Area", kind="area", segments=[timed]),
    ]
    root = ET.fromstring(maps.write_kml(maps.Map(lines=lines)))
    assert len(root.findall(".//kml:LineString", NS)) == 2
    assert len(root.findall(".//kml:Polygon", NS)) == 1
    assert root.find(".//gx:Track", NS) is None


def test_point_uses_placemark_timespan_begin_when_no_timestamp():
    kml = f"""\
<kml xmlns="{KML}"><Document>
  <Placemark>
    <TimeSpan><begin>{TIMES[0]}</begin><end>{TIMES[1]}</end></TimeSpan>
    <MultiGeometry><Point><coordinates>-0.1,51.1</coordinates></Point></MultiGeometry>
  </Placemark>
  <Placemark><Point><coordinates>-0.2,51.2</coordinates></Point></Placemark>
</Document></kml>
""".encode()
    assert [point.time for point in maps.read_kml(kml).points] == [TIMES[0], ""]
