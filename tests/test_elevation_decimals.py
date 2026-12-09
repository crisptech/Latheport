"""Elevations are written as plain decimals, with every digit of the number that went in.

Issue #40: `1234.567` came out `1234.57`, `123456.5` came out `123456`, and `0.00001234` came out
`1.234e-05` (not a valid GPX elevation), because both writers formatted with `:g`.
"""

import xml.etree.ElementTree as ET
import zipfile

import pytest

from latheport.assurance import Report
from latheport.pipeline import convert

GPX_NS = "http://www.topografix.com/GPX/1/1"
KML_NS = "http://www.opengis.net/kml/2.2"

# The three from the issue, and the one that was already written right before the fix.
CASES = ["1234.567", "123456.5", "0.00001234", "-1234.567", "0.1", "123456789.123"]
CONTROL = ["123.4", "12", "0", "-3.5"]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _gpx(ele: str, timed: bool = False) -> bytes:
    when = "<time>2026-12-06T10:00:00Z</time>" if timed else ""
    return (
        f'<gpx version="1.1" xmlns="{GPX_NS}">'
        f'<wpt lat="51.5" lon="-0.12"><ele>{ele}</ele><name>W</name></wpt>'
        f'<rte><name>R</name><rtept lat="51.5" lon="-0.12"><ele>{ele}</ele>{when}</rtept></rte>'
        f'<trk><name>T</name><trkseg><trkpt lat="51.5" lon="-0.12"><ele>{ele}</ele>{when}</trkpt></trkseg></trk>'
        "</gpx>"
    ).encode()


def _kml(ele: str) -> bytes:
    return (
        f'<kml xmlns="{KML_NS}"><Document>'
        f'<Placemark><name>P</name><Point><coordinates>-0.12,51.5,{ele}</coordinates></Point></Placemark>'
        f'<Placemark><name>L</name><LineString><coordinates>-0.12,51.5,{ele} -0.13,51.6,{ele}'
        f"</coordinates></LineString></Placemark>"
        "</Document></kml>"
    ).encode()


def _kml_elevations(text: str) -> list[str]:
    """Every elevation written in a KML document: the third field of each coordinate."""
    found = []
    for el in ET.fromstring(text).iter():
        name = _local(el.tag)
        if name == "coordinates":
            found += [tuple_.split(",")[2] for tuple_ in (el.text or "").split()]
        elif name == "coord":  # gx:Track writes "lon lat alt", space separated
            found.append((el.text or "").split()[2])
    return found


def _gpx_elevations(text: str) -> list[str]:
    return [el.text or "" for el in ET.fromstring(text).iter() if _local(el.tag) == "ele"]


@pytest.mark.parametrize("ele", CASES)
def test_kml_elevation_is_plain_decimal(tmp_path, ele):
    src = tmp_path / "in.gpx"
    src.write_bytes(_gpx(ele))
    out = convert(src, "kml", out_dir=tmp_path / "out", report=Report())
    written = _kml_elevations(out.read_text(encoding="utf-8-sig"))
    assert written == [ele] * 3  # waypoint, route point, track point
    assert not any("e" in value or "E" in value for value in written)


@pytest.mark.parametrize("ele", CASES)
def test_gpx_elevation_is_plain_decimal(tmp_path, ele):
    src = tmp_path / "in.kml"
    src.write_bytes(_kml(ele))
    out = convert(src, "gpx", out_dir=tmp_path / "out", report=Report())
    written = _gpx_elevations(out.read_text(encoding="utf-8-sig"))
    assert written == [ele] * 3  # waypoint, route point, track point
    assert not any("e" in value or "E" in value for value in written)


@pytest.mark.parametrize("ele", CASES)
def test_timed_track_elevation_is_plain_decimal(tmp_path, ele):
    """A track with a time at every point becomes a gx:Track, whose altitude had its own format."""
    src = tmp_path / "timed.gpx"
    src.write_bytes(_gpx(ele, timed=True))
    out = convert(src, "kml", out_dir=tmp_path / "out", report=Report())
    written = _kml_elevations(out.read_text(encoding="utf-8-sig"))
    assert written == [ele] * 3
    assert not any("e" in value or "E" in value for value in written)


@pytest.mark.parametrize("ele", CASES)
def test_kmz_elevation_is_plain_decimal(tmp_path, ele):
    src = tmp_path / "in.gpx"
    src.write_bytes(_gpx(ele))
    out = convert(src, "kmz", out_dir=tmp_path / "out", report=Report())
    with zipfile.ZipFile(out) as z:
        written = _kml_elevations(z.read("doc.kml").decode("utf-8"))
    assert written == [ele] * 3


@pytest.mark.parametrize("ele", CASES)
def test_elevation_reads_back_equal(tmp_path, ele):
    """What went in comes back the same, through KML and back to GPX."""
    src = tmp_path / "in.gpx"
    src.write_bytes(_gpx(ele))
    kml = convert(src, "kml", out_dir=tmp_path / "kml", report=Report())
    back = convert(kml, "gpx", out_dir=tmp_path / "back", report=Report())
    assert {float(value) for value in _gpx_elevations(back.read_text(encoding="utf-8-sig"))} == {float(ele)}


@pytest.mark.parametrize("ele", CONTROL)
def test_control_elevation_already_written_right(tmp_path, ele):
    """The control: these were written as they are before the fix, and must stay so. `:g` dropped a
    needless '.0', and the fix must not start writing one where the number has no fraction."""
    src = tmp_path / "in.gpx"
    src.write_bytes(_gpx(ele))
    kml = convert(src, "kml", out_dir=tmp_path / "kml", report=Report())
    assert _kml_elevations(kml.read_text(encoding="utf-8-sig")) == [ele] * 3
    back = convert(kml, "gpx", out_dir=tmp_path / "gpx", report=Report())
    assert _gpx_elevations(back.read_text(encoding="utf-8-sig")) == [ele] * 3
