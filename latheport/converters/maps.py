"""GPS and map files: GPX, KML, KMZ and GeoJSON to each other, and a table of points (CSV).
Standard library only: everything is read into one small model of waypoints and lines."""

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from ..errors import ConversionError
from ..losses import loss
from ..registry import converter, expect, note
from ..safety import read_capped
from ..textfile import decode

MAPS = {"gpx", "kml", "kmz", "geojson"}


@dataclass
class Point:
    lat: float
    lon: float
    ele: float | None = None
    time: str = ""  # ISO 8601, as the file had it
    name: str = ""
    desc: str = ""
    sym: str = ""  # GPX <sym>
    hr: str = ""   # GPX heart rate, from the Garmin TrackPoint extension
    cad: str = ""  # GPX cadence: the point's own, else its segment's


@dataclass
class Line:
    name: str = ""
    kind: str = "track"  # track, route, or area (a closed outline)
    segments: list[list[Point]] = field(default_factory=list)
    desc: str = ""
    # Per segment, the rings cut out of it: an area's first ring is its outline and these sit inside.
    # One entry per segment, in the same order, so the two lists can't drift apart.
    holes: list[list[list[Point]]] = field(default_factory=list)


def _add_ring(line: Line, pts: list[Point], holes: list[list[Point]] | None = None) -> None:
    """Append a ring and the rings inside it, keeping Line.holes lined up with Line.segments."""
    line.segments.append(pts)
    line.holes.append([hole for hole in holes or () if hole])


@dataclass
class Map:
    name: str = ""
    points: list[Point] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    empty_track_parts: bool = False  # GPX leaves these out of segments; GeoJSON says so


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(el, name: str):
    return next((c for c in el if _local(c.tag) == name), None)


def _children(el, name: str):
    return [c for c in el if _local(c.tag) == name]


def _text(el, name: str) -> str:
    c = _child(el, name)
    return (c.text or "").strip() if c is not None else ""


def _float(s) -> float | None:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def _decimal(value: float) -> str:
    """A number as plain decimal digits: no exponent, and no digit dropped or invented.

    `:g` kept six significant digits, so an elevation of 1234.567 was written as 1234.57 and 0.00001234
    as 1.234e-05, which GPX and KML readers needn't accept. repr() gives the shortest text that reads
    back as the same number, except that it turns to an exponent where that is shorter; Decimal spells
    those out in full.
    """
    text = repr(float(value))
    if "e" in text:
        text = format(Decimal(text), "f")
    return text.removesuffix(".0")


def _parse_xml(data: bytes):
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ConversionError(f"This file isn't valid XML: {exc}") from None


# ---- GPX

# The Garmin TrackPoint extension. Exporters vary the prefix (gpxtpx:, gpxx:, a default one), never the URI,
# so heart rate and cadence are found by the namespace they are in, not by the name they are written with.
GPX_TPX = "http://www.garmin.com/xmlschemas/TrackPointExtension/v1"
_TPX_TAG = "{http://www.garmin.com/xmlschemas/TrackPointExtension/"
_TPX_HELD = ("hr", "cad")
_GPX_HELD = "coordinates, elevation, name, description, time, symbol, heart rate and cadence"


def _all_points(m: Map):
    yield from m.points
    for line in m.lines:
        for seg in line.segments:
            yield from seg


def _tpx_values(el) -> dict[str, str]:
    """The heart rate and cadence in this element's <extensions> (a track point's or a segment's)."""
    ext = _child(el, "extensions")
    if ext is None:
        return {}
    return {_local(e.tag): (e.text or "").strip() for e in ext.iter()
            if e.tag.startswith(_TPX_TAG) and _local(e.tag) in _TPX_HELD and (e.text or "").strip()}


def _gpx_left_out(skipped: dict[str, int], el) -> None:
    """Count the extension elements the model can't hold, so one note can name them for the whole file."""
    ext = _child(el, "extensions")
    if ext is None:
        return
    for e in ext.iter():
        name = _local(e.tag)
        if e is ext or len(e) or name == "TrackPointExtension":
            continue
        if name in _TPX_HELD and e.tag.startswith(_TPX_TAG):
            continue
        skipped[name] = skipped.get(name, 0) + 1


def _gpx_left_out_note(counts: dict[str, int]) -> str:
    shown = sorted(counts)
    rest = f" and {len(shown) - 5} more" if len(shown) > 5 else ""
    named = ", ".join(f"{name} ({counts[name]})" for name in shown[:5])
    return f"GPX elements other than {_GPX_HELD} are left out: {named}{rest}"


def _gpx_point(el, skipped: dict[str, int], cad: str = "") -> Point | None:
    lat, lon = _float(el.get("lat")), _float(el.get("lon"))
    if lat is None or lon is None:
        return None
    desc, cmt = _text(el, "desc"), _text(el, "cmt")
    if cmt and desc:  # <cmt> is the description only when there is no <desc>
        skipped["cmt"] = skipped.get("cmt", 0) + 1
    if _text(el, "type"):
        skipped["type"] = skipped.get("type", 0) + 1
    tpx = _tpx_values(el)
    _gpx_left_out(skipped, el)
    return Point(lat, lon, _float(_text(el, "ele")), _text(el, "time"), _text(el, "name"),
                 desc or cmt, _text(el, "sym"), tpx.get("hr", ""), tpx.get("cad") or cad)


def read_gpx(data: bytes) -> Map:
    root = _parse_xml(data)
    if _local(root.tag) != "gpx":
        raise ConversionError("Not a GPX file")
    meta = _child(root, "metadata")
    m = Map(_text(meta, "name") if meta is not None else "")
    skipped: dict[str, int] = {}
    m.points = [p for p in (_gpx_point(el, skipped) for el in _children(root, "wpt")) if p]
    for rte in _children(root, "rte"):
        pts = [p for p in (_gpx_point(el, skipped) for el in _children(rte, "rtept")) if p]
        m.lines.append(Line(_text(rte, "name"), "route", [pts], _text(rte, "desc")))
    for trk in _children(root, "trk"):
        segs = []
        for seg in _children(trk, "trkseg"):
            seg_cad = _tpx_values(seg).get("cad", "")  # a point's own cadence wins over its segment's
            _gpx_left_out(skipped, seg)
            segs.append([p for p in (_gpx_point(el, skipped, seg_cad) for el in _children(seg, "trkpt")) if p])
        if any(not s for s in segs):
            m.empty_track_parts = True
        m.lines.append(Line(_text(trk, "name"), "track", [s for s in segs if s], _text(trk, "desc")))
    if skipped:
        note(_gpx_left_out_note(skipped))
    return m


def _closed(seg: list[Point]) -> bool:
    """Whether a ring already ends on its first corner. Coordinates only: the two ends of a ring can differ
    in name or time and still be the same corner."""
    first, last = seg[0], seg[-1]
    return (first.lat, first.lon, first.ele) == (last.lat, last.lon, last.ele)


def _ring(seg: list[Point]) -> list[Point]:
    """A ring closed with exactly one closing position."""
    return seg if _closed(seg) else seg + seg[:1]


def _polygons(line: Line) -> list[tuple[list[Point], list[list[Point]]]]:
    """Each segment that has points, with the holes inside it. An area's segments are polygons:
    the segment is the outline and its holes are the rings cut out of it. Other kinds have none."""
    return [(seg, line.holes[i] if i < len(line.holes) else [])
            for i, seg in enumerate(line.segments) if seg]


def write_gpx(m: Map) -> bytes:
    ns = "http://www.topografix.com/GPX/1/1"
    root = ET.Element("gpx", {"version": "1.1", "creator": "Latheport", "xmlns": ns})
    if any(p.hr or p.cad for p in _all_points(m)):
        root.set("xmlns:gpxtpx", GPX_TPX)
    if m.name:
        ET.SubElement(ET.SubElement(root, "metadata"), "name").text = m.name

    def point(parent, tag: str, p: Point) -> None:
        el = ET.SubElement(parent, tag, {"lat": f"{p.lat:.7f}", "lon": f"{p.lon:.7f}"})
        if p.ele is not None:
            ET.SubElement(el, "ele").text = _decimal(p.ele)
        if p.time:
            ET.SubElement(el, "time").text = p.time
        if p.name:
            ET.SubElement(el, "name").text = p.name
        if p.desc:
            ET.SubElement(el, "desc").text = p.desc
        if p.sym:
            ET.SubElement(el, "sym").text = p.sym
        if p.hr or p.cad:
            ext = ET.SubElement(el, "extensions")
            tpx = ET.SubElement(ext, "gpxtpx:TrackPointExtension")
            if p.hr:
                ET.SubElement(tpx, "gpxtpx:hr").text = p.hr
            if p.cad:
                ET.SubElement(tpx, "gpxtpx:cad").text = p.cad

    for p in m.points:
        point(root, "wpt", p)
    for line in m.lines:
        if line.kind == "route":
            rte = ET.SubElement(root, "rte")
            if line.name:
                ET.SubElement(rte, "name").text = line.name
            if line.desc:  # GPX 1.1 puts name, cmt, desc in that order
                ET.SubElement(rte, "desc").text = line.desc
            for p in (p for seg in line.segments for p in seg):
                point(rte, "rtept", p)
        else:  # tracks, and outlines drawn as a track
            trk = ET.SubElement(root, "trk")
            if line.name:
                ET.SubElement(trk, "name").text = line.name
            if line.desc:
                ET.SubElement(trk, "desc").text = line.desc
            for seg in line.segments:
                s = ET.SubElement(trk, "trkseg")
                for p in seg:
                    point(s, "trkpt", p)
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


# ---- KML / KMZ

def _kml_coords(text: str) -> list[Point]:
    pts = []
    for tup in re.sub(r"\s*,\s*", ",", text or "").split():
        parts = tup.split(",")
        lon, lat = _float(parts[0]), _float(parts[1]) if len(parts) > 1 else None
        if lon is not None and lat is not None:
            pts.append(Point(lat, lon, _float(parts[2]) if len(parts) > 2 else None))
    return pts


def _kml_geometries(el, name: str, desc: str, m: Map, point_time: str, line: Line | None = None) -> None:
    for g in el:
        tag = _local(g.tag)
        if tag == "Point":
            for p in _kml_coords(_text(g, "coordinates"))[:1]:
                p.name, p.desc, p.time = name, desc, point_time
                m.points.append(p)
        elif tag in ("LineString", "LinearRing", "Polygon", "Track"):
            if line is None:
                line = Line(name, "track", [], desc)
                m.lines.append(line)
            if tag == "LineString":
                _add_ring(line, _kml_coords(_text(g, "coordinates")))
            elif tag == "LinearRing":
                line.kind = "area"
                _add_ring(line, _kml_coords(_text(g, "coordinates")))
            elif tag == "Polygon":
                line.kind = "area"
                outer = _child(g, "outerBoundaryIs")
                ring = _child(outer, "LinearRing") if outer is not None else None
                if ring is not None:
                    holes = []
                    for inner in _children(g, "innerBoundaryIs"):
                        inner_ring = _child(inner, "LinearRing")
                        if inner_ring is not None:
                            holes.append(_kml_coords(_text(inner_ring, "coordinates")))
                    _add_ring(line, _kml_coords(_text(ring, "coordinates")), holes)
            else:  # gx:Track: <when> times and <gx:coord> "lon lat alt" in step
                whens = [(w.text or "").strip() for w in _children(g, "when")]
                pts = []
                for i, c in enumerate(_children(g, "coord")):
                    parts = (c.text or "").split()
                    if len(parts) >= 2:
                        pts.append(Point(float(parts[1]), float(parts[0]),
                                         _float(parts[2]) if len(parts) > 2 else None,
                                         whens[i] if i < len(whens) else ""))
                _add_ring(line, pts)
        elif tag in ("MultiGeometry", "MultiTrack"):
            _kml_geometries(g, name, desc, m, point_time, line)


def read_kml(data: bytes) -> Map:
    root = _parse_xml(data)
    if _local(root.tag) != "kml":
        raise ConversionError("Not a KML file")
    doc = next((e for e in root.iter() if _local(e.tag) in ("Document", "Folder")), root)
    m = Map(_text(doc, "name"))
    for pm in (e for e in root.iter() if _local(e.tag) == "Placemark"):
        stamp = _child(pm, "TimeStamp")
        span = _child(pm, "TimeSpan")
        point_time = _text(stamp, "when") if stamp is not None else ""
        if not point_time and span is not None:
            point_time = _text(span, "begin")
        _kml_geometries(pm, _text(pm, "name"), _text(pm, "description"), m, point_time)
    m.lines = [line for line in m.lines if any(line.segments)]
    return m


def write_kml(m: Map) -> bytes:
    root = ET.Element("kml", {"xmlns": "http://www.opengis.net/kml/2.2"})
    doc = ET.SubElement(root, "Document")
    ET.SubElement(doc, "name").text = m.name or "Latheport"
    style = ET.SubElement(doc, "Style", {"id": "line"})
    ls = ET.SubElement(style, "LineStyle")
    ET.SubElement(ls, "color").text = "ff0000ff"  # aabbggrr: red
    ET.SubElement(ls, "width").text = "3"
    ET.SubElement(ET.SubElement(style, "PolyStyle"), "color").text = "400000ff"

    def coords(pts: list[Point]) -> str:
        return " ".join(f"{p.lon:.7f},{p.lat:.7f}" + (f",{_decimal(p.ele)}" if p.ele is not None else "")
                        for p in pts)

    def timed_track(parent, pts: list[Point]) -> None:
        root.set("xmlns:gx", "http://www.google.com/kml/ext/2.2")
        track = ET.SubElement(parent, "gx:Track")
        for p in pts:
            ET.SubElement(track, "when").text = p.time
        for p in pts:
            coord = f"{p.lon:.7f} {p.lat:.7f}"
            if p.ele is not None:
                coord += f" {_decimal(p.ele)}"
            ET.SubElement(track, "gx:coord").text = coord

    def placemark(name: str, desc: str):
        pm = ET.SubElement(doc, "Placemark")
        if name:
            ET.SubElement(pm, "name").text = name
        if desc:
            ET.SubElement(pm, "description").text = desc
        return pm

    for p in m.points:
        pm = placemark(p.name, p.desc)
        if p.time:
            ET.SubElement(ET.SubElement(pm, "TimeStamp"), "when").text = p.time
        ET.SubElement(ET.SubElement(pm, "Point"), "coordinates").text = coords([p])
    for line in m.lines:
        pm = placemark(line.name, line.desc)
        ET.SubElement(pm, "styleUrl").text = "#line"
        polys = _polygons(line)
        timed = [line.kind == "track" and all(p.time for p in seg) for seg, _ in polys]
        parent = pm
        if len(polys) > 1:
            parent = ET.SubElement(pm, "gx:MultiTrack" if all(timed) else "MultiGeometry")
        for (seg, holes), is_timed in zip(polys, timed):
            if is_timed:
                timed_track(parent, seg)
            elif line.kind == "area":
                polygon = ET.SubElement(parent, "Polygon")
                ring = ET.SubElement(ET.SubElement(polygon, "outerBoundaryIs"), "LinearRing")
                ET.SubElement(ring, "coordinates").text = coords(_ring(seg))
                for hole in holes:
                    inner = ET.SubElement(ET.SubElement(polygon, "innerBoundaryIs"), "LinearRing")
                    ET.SubElement(inner, "coordinates").text = coords(_ring(hole))
            else:
                ET.SubElement(ET.SubElement(parent, "LineString"), "coordinates").text = coords(seg)
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def read_kmz(src: Path) -> Map:
    try:
        with zipfile.ZipFile(src) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".kml")]
            if not names:
                raise ConversionError("No KML inside this KMZ")
            main = "doc.kml" if "doc.kml" in names else names[0]
            with z.open(main) as f:
                return read_kml(read_capped(f, src.name))
    except (zipfile.BadZipFile, EOFError, zlib.error) as exc:
        raise ConversionError(f"Not a KMZ file: {exc}") from None


# ---- GeoJSON

def _gj_text(value) -> str:
    """A GeoJSON property as text: null reads as absent, and a list or object as its JSON."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


# the properties the map model holds itself; the rest are reported as left out
_GJ_HELD = frozenset({"name", "desc", "description", "time", "coordTimes", "times"})


def _gj_left_out_note(keys: set[str]) -> str:
    shown = sorted(keys)
    rest = f" and {len(shown) - 5} more" if len(shown) > 5 else ""
    return "GeoJSON properties other than name, description and time are left out: " + ", ".join(shown[:5]) + rest


def _gj_points(coords, times=None) -> list[Point]:
    pts = []
    for i, c in enumerate(coords or []):
        if isinstance(c, (list, tuple)) and len(c) >= 2:
            pts.append(Point(float(c[1]), float(c[0]), _float(c[2]) if len(c) > 2 else None,
                             _gj_text(times[i]) if times and i < len(times) else ""))
    return pts


def read_geojson(data: bytes) -> Map:
    try:
        obj = json.loads(decode(data))
    except ValueError as exc:
        raise ConversionError(f"Not a GeoJSON file: {exc}") from None
    try:
        return _geojson_map(obj)
    except (AttributeError, TypeError, ValueError, IndexError) as exc:
        raise ConversionError(f"This GeoJSON doesn't follow the GeoJSON layout ({exc})") from None


def _geojson_map(obj) -> Map:
    m = Map(_gj_text(obj.get("name")) if isinstance(obj, dict) else "")
    features = obj.get("features", []) if obj.get("type") == "FeatureCollection" else [obj]
    left_out: set[str] = set()
    for f in features:
        if not isinstance(f, dict):
            continue
        props = (f.get("properties") or {}) if f.get("type") == "Feature" else {}
        geom = f.get("geometry") if f.get("type") == "Feature" else f
        name, desc = _gj_text(props.get("name")), _gj_text(props.get("desc")) or _gj_text(props.get("description"))
        left_out |= {k for k in props if k not in _GJ_HELD}
        times = props.get("coordTimes") or props.get("times")
        geoms = geom.get("geometries", []) if geom and geom.get("type") == "GeometryCollection" else [geom]
        line = None
        for g in (g for g in geoms if isinstance(g, dict)):
            kind, c = g.get("type"), g.get("coordinates")
            if kind in ("Point", "MultiPoint"):
                for p in _gj_points([c] if kind == "Point" else c):
                    p.name, p.desc, p.time = name, desc, _gj_text(props.get("time"))
                    m.points.append(p)
                continue
            if line is None:
                line = Line(name, "track", [], desc)
                m.lines.append(line)
            if kind == "LineString":
                _add_ring(line, _gj_points(c, times))
            elif kind == "MultiLineString":
                for i, seg in enumerate(c or []):
                    seg_times = times[i] if times and i < len(times) and isinstance(times[i], list) else None
                    _add_ring(line, _gj_points(seg, seg_times))
            elif kind in ("Polygon", "MultiPolygon"):
                line.kind = "area"
                for poly in ([c] if kind == "Polygon" else c or []):
                    if poly:
                        _add_ring(line, _gj_points(poly[0]),
                                  [_gj_points(h) for h in poly[1:] if h])
    m.lines = [line for line in m.lines if any(line.segments)]
    if left_out:
        note(_gj_left_out_note(left_out))
    return m


def write_geojson(m: Map) -> bytes:
    def pos(p: Point) -> list:
        return [round(p.lon, 7), round(p.lat, 7)] + ([p.ele] if p.ele is not None else [])

    features = []
    for p in m.points:
        props = {k: v for k, v in (("name", p.name), ("desc", p.desc), ("time", p.time)) if v}
        features.append({"type": "Feature", "properties": props, "geometry": {"type": "Point", "coordinates": pos(p)}})
    single_points = point_lines = empty_lines = 0
    empty_parts = m.empty_track_parts
    for line in m.lines:
        polys = _polygons(line)
        props = {k: v for k, v in (("name", line.name), ("desc", line.desc)) if v}
        props["kind"] = line.kind
        segs = [seg for seg, _ in polys]
        if line.kind != "area":
            # GeoJSON requires at least two positions in each LineString, including a MultiLineString's parts.
            empty_parts |= not line.segments or any(not seg for seg in line.segments)
            singles = [seg[0] for seg in segs if len(seg) == 1]
            segs = [seg for seg in segs if len(seg) >= 2]
            for p in singles:
                pp = {k: v for k, v in (("name", line.name or p.name), ("desc", line.desc or p.desc),
                                        ("time", p.time)) if v}
                pp["kind"] = line.kind
                features.append({"type": "Feature", "properties": pp,
                                 "geometry": {"type": "Point", "coordinates": pos(p)}})
            single_points += len(singles)
            if not segs:
                if singles:
                    point_lines += 1
                else:
                    empty_lines += 1
                continue
        if line.kind == "area":
            coordinates = [[[pos(p) for p in _ring(seg)],
                            *([pos(p) for p in _ring(hole)] for hole in holes)]
                           for seg, holes in polys]
            geom = {"type": "MultiPolygon" if len(polys) > 1 else "Polygon",
                    "coordinates": coordinates if len(polys) > 1 else (coordinates[0] if coordinates else [])}
        elif len(segs) == 1:
            geom = {"type": "LineString", "coordinates": [pos(p) for p in segs[0]]}
            if any(p.time for p in segs[0]):
                props["coordTimes"] = [p.time for p in segs[0]]
        else:
            geom = {"type": "MultiLineString", "coordinates": [[pos(p) for p in s] for s in segs]}
            if any(p.time for s in segs for p in s):
                props["coordTimes"] = [[p.time for p in s] for s in segs]
        features.append({"type": "Feature", "properties": props, "geometry": geom})
    if single_points:
        why = "Routes or track parts with only one point were written as points."
        note(why, affects=("places", "tracks") if point_lines else ("places",))
        expect("places", len(m.points) + single_points, why)
    if empty_parts:
        note("Routes or track parts without points were left out.", affects=("tracks",) if empty_lines else ())
    if point_lines or empty_lines:
        why = ("One-point routes or tracks became points, and empty routes or tracks were left out."
               if point_lines and empty_lines else "One-point routes or tracks became points."
               if point_lines else "Empty routes or tracks were left out.")
        expect("tracks", len(m.lines) - point_lines - empty_lines, why)
    fc: dict = {"type": "FeatureCollection"}
    if m.name:
        fc["name"] = m.name
    fc["features"] = features
    return (json.dumps(fc, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


# ---- table of points

def write_csv(m: Map) -> bytes:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    pts = list(_all_points(m))
    extra = [(label, attr) for label, attr in (("symbol", "sym"), ("heart_rate", "hr"), ("cadence", "cad"))
             if any(getattr(p, attr) for p in pts)]
    w.writerow(["type", "name", "segment", "latitude", "longitude", "elevation", "time", "description"]
               + [label for label, _ in extra])

    def row(kind: str, name: str, segment, p: Point, desc: str) -> list:
        head = [kind, name, segment, p.lat, p.lon, "" if p.ele is None else p.ele, p.time, desc]
        return head + [getattr(p, attr) for _, attr in extra]

    for p in m.points:
        w.writerow(row("waypoint", p.name, "", p, p.desc))
    for line in m.lines:
        for i, seg in enumerate(line.segments, 1):
            for p in seg:
                w.writerow(row(line.kind, line.name, i, p, line.desc))
    return out.getvalue().encode("utf-8")


def read_map(src: Path, fmt: str) -> Map:
    if fmt == "kmz":
        m = read_kmz(src)
    else:
        m = {"gpx": read_gpx, "kml": read_kml, "geojson": read_geojson}[fmt](src.read_bytes())
    if not m.points and not m.lines:
        raise ConversionError("No places or tracks found in this file")
    return m


@converter(inputs=MAPS, outputs=MAPS | {"csv"},
           notes=lambda s, d, o: [loss("Map styles and folders (colors, icons, grouping) are left out", weight=0)]
           if s in ("kml", "kmz") else [])
def map_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    m = read_map(src, src_fmt)
    if dst_fmt not in ("gpx", "csv"):
        held = [label for label, attr in (("symbols", "sym"), ("heart rate", "hr"), ("cadence", "cad"))
                if any(getattr(p, attr) for p in _all_points(m))]
        if held:
            note(f"{dst_fmt.upper()} has no place for these, so they are left out: {', '.join(held)}")
    if dst_fmt == "kmz":
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("doc.kml", write_kml(m))
        return
    dst.write_bytes({"gpx": write_gpx, "kml": write_kml, "geojson": write_geojson, "csv": write_csv}[dst_fmt](m))
