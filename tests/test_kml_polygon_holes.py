"""Polygon holes survive KML and GeoJSON (#43): innerBoundaryIs rings are carried, not filled in."""
import json
import re

from latheport.converters.maps import read_geojson, read_kml, write_geojson, write_kml

OUTER = "0,0 10,0 10,10 0,10 0,0"
INNER = "2,2 4,2 4,4 2,4 2,2"
INNER_RING = [[2.0, 2.0], [4.0, 2.0], [4.0, 4.0], [2.0, 4.0], [2.0, 2.0]]


def _boundary(tag: str, coordinates: str) -> str:
    return f"<{tag}><LinearRing><coordinates>{coordinates}</coordinates></LinearRing></{tag}>"


def _polygon(inner: str = "") -> str:
    return "<Polygon>" + _boundary("outerBoundaryIs", OUTER) + (
        _boundary("innerBoundaryIs", inner) if inner else "") + "</Polygon>"


def _kml(*polygons: str) -> bytes:
    geometry = polygons[0] if len(polygons) == 1 else "<MultiGeometry>" + "".join(polygons) + "</MultiGeometry>"
    return ('<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><name>Lake</name>'
            f"{geometry}</Placemark></Document></kml>").encode()


def _geojson(geometry: dict) -> bytes:
    return json.dumps({"type": "Feature", "properties": {"name": "Lake"},
                       "geometry": geometry}).encode()


def _polygon_rings(data: bytes) -> list[list[list]]:
    geometry = json.loads(data)["features"][0]["geometry"]
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    return polygons


def _ring_text(kml: bytes, tag: str) -> str:
    boundary = re.search(rf"<{tag}>(.*?)</{tag}>", kml.decode(), re.DOTALL).group(1)
    return re.search(r"<coordinates>(.*?)</coordinates>", boundary, re.DOTALL).group(1).strip()


def test_a_kml_hole_reaches_geojson_as_a_second_ring():
    polygons = _polygon_rings(write_geojson(read_kml(_kml(_polygon(INNER)))))
    assert polygons == [[[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]], INNER_RING]]


def test_a_geojson_hole_reaches_kml_as_inner_boundary_is():
    kml = write_kml(read_geojson(_geojson({"type": "Polygon", "coordinates": [
        [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]], INNER_RING]})))
    assert kml.decode().count("<innerBoundaryIs>") == 1
    assert _ring_text(kml, "innerBoundaryIs").split() == [
        "2.0000000,2.0000000", "4.0000000,2.0000000", "4.0000000,4.0000000",
        "2.0000000,4.0000000", "2.0000000,2.0000000"]


def test_kml_to_geojson_to_kml_keeps_two_rings():
    geojson = write_geojson(read_kml(_kml(_polygon(INNER))))
    kml = write_kml(read_geojson(geojson))
    assert len(_polygon_rings(geojson)[0]) == 2
    assert kml.decode().count("<outerBoundaryIs>") == 1
    assert kml.decode().count("<innerBoundaryIs>") == 1
    assert _ring_text(kml, "outerBoundaryIs").split()[0] == "0.0000000,0.0000000"
    assert _ring_text(kml, "innerBoundaryIs").split()[0] == "2.0000000,2.0000000"


def test_control_a_polygon_without_a_hole_keeps_one_ring():
    geojson = write_geojson(read_kml(_kml(_polygon())))
    assert len(_polygon_rings(geojson)[0]) == 1
    assert b"<innerBoundaryIs>" not in write_kml(read_geojson(geojson))


def test_a_hole_is_closed_once_when_written():
    open_ring = [[2.0, 2.0], [4.0, 2.0], [4.0, 4.0], [2.0, 4.0]]
    feature = {"type": "Polygon", "coordinates": [
        [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]], open_ring]}
    data = write_geojson(read_geojson(_geojson(feature)))
    assert _polygon_rings(data)[0][1] == INNER_RING
    positions = _ring_text(write_kml(read_geojson(_geojson(feature))), "innerBoundaryIs").split()
    assert len(positions) == 5 and positions[0] == positions[-1]


def test_each_polygon_in_a_multigeometry_keeps_its_own_hole():
    geojson = write_geojson(read_kml(_kml(_polygon(INNER), _polygon())))
    assert [len(polygon) for polygon in _polygon_rings(geojson)] == [2, 1]
    kml = write_kml(read_geojson(geojson))
    assert kml.decode().count("<outerBoundaryIs>") == 2
    assert kml.decode().count("<innerBoundaryIs>") == 1


def test_a_hole_without_points_is_left_out():
    m = read_kml(_kml(_polygon(" ")))
    assert [len(polygon) for polygon in _polygon_rings(write_geojson(m))] == [1]
    assert b"<innerBoundaryIs>" not in write_kml(m)
