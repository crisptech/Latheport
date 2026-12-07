import json

from latheport.converters.maps import read_geojson, read_gpx, write_geojson, write_gpx


def test_write_geojson_preserves_map_name():
    gpx = (
        b'<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        b"<metadata><name>My Hike</name></metadata>"
        b'<wpt lat="1" lon="2"/>'
        b"</gpx>"
    )
    m = read_gpx(gpx)
    raw = write_geojson(m)
    fc = json.loads(raw)
    assert fc.get("name") == "My Hike"

    roundtrip = read_gpx(write_gpx(read_geojson(raw)))
    assert roundtrip.name == "My Hike"


def test_write_geojson_omits_empty_name():
    gpx = (
        b'<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">'
        b'<wpt lat="1" lon="2"/>'
        b"</gpx>"
    )
    fc = json.loads(write_geojson(read_gpx(gpx)))
    assert "name" not in fc
