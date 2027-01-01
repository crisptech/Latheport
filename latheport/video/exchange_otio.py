"""OpenTimelineIO files (.otio, JSON): reading and writing one sequence (see exchange.py). Only the format's public schema is
used, not the library.

Written: Timeline.1 (name, tracks), Stack.1 (the tracks and the sequence's markers), Track.1 (kind "Video" or "Audio",
"enabled" false for a hidden track), Clip.2 (source_range, one media reference, "enabled"), Gap.1, Transition.1 (in_offset and
out_offset around the cut, "SMPTE_Dissolve" or "SMPTE_Wipe"), Marker.2 and RationalTime.1 {rate, value}. Read: those, with
Clip.1 and its media_reference too; a child of any other kind is left out.

This module's own conventions:
- A clip's source_range starts at the first picture it shows in its file, and lasts as long as the clip does on the track.
  A speed is a LinearTimeWarp.1 effect with its time_scalar (below 0: backwards), so the file's content it uses is the
  duration times the scalar.
- What OpenTimelineIO has no place for goes under metadata "latheport": the picture size and sound rate on the timeline, a
  track's solo, locked, level and pan, a clip's stream and group (clips with one group number belong together), a transition's
  angle and a marker's exact colour.
- Where a time in a file isn't a whole frame of the sequence it is rounded.
"""

from __future__ import annotations

import json
import math
from fractions import Fraction

from . import sequence as seq
from .exchange_base import (
    CARRIED,
    COLOURS,
    Notes,
    check_path,
    colour_name,
    first_seconds,
    from_url,
    is_constant,
    lost,
    media_frames,
    rate_from_number,
    sequence_notes,
    speed_from,
    speed_of,
    to_url,
    total_from,
)
from .files import MAX_CLIPS, MAX_FRAMES, MAX_TRACKS
from .sequence import Clip, Join, Marker, Project, Sequence, Track

WHERE = "an OpenTimelineIO file"
NS = "latheport"
KEY = "DEFAULT_MEDIA"


# ---- writing

def _rt(frames: float, rate: float) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": rate, "value": float(frames)}


def _range(start: float, duration: float, rate: float) -> dict:
    return {"OTIO_SCHEMA": "TimeRange.1", "start_time": _rt(start, rate), "duration": _rt(duration, rate)}


def write(s: Sequence, notes: Notes) -> str:
    rate = float(s.rate)
    sequence_notes(s, notes, WHERE)
    tracks = []
    for t in s.tracks:
        if any(c.kind == seq.SEQUENCE for c in t.clips):
            notes.add("Nested sequences are not part of an OpenTimelineIO file.")
        clips = [c for c in t.clips if c.kind in CARRIED]
        by_id = {c.id: c for c in clips}
        after = {j.left: j for j in t.joins if j.left in by_id and j.right in by_id and by_id[j.left].end == by_id[j.right].at}
        kids: list[dict] = []
        pos = 0
        for c in clips:
            lost(c, notes, WHERE)
            if c.at > pos:
                kids.append({"OTIO_SCHEMA": "Gap.1", "name": "", "source_range": _range(0, c.at - pos, rate), "metadata": {}})
            kids.append(_clip(c, s.rate, rate, notes))
            pos = c.end
            j = after.get(c.id)
            if j:
                if j.kind not in ("dissolve", "wipe"):
                    notes.add(f'The transition "{j.kind}" is written as a dissolve.')
                kids.append({"OTIO_SCHEMA": "Transition.1", "name": "", "transition_type": "SMPTE_Wipe" if j.kind == "wipe" else "SMPTE_Dissolve",
                             "in_offset": _rt(j.before, rate), "out_offset": _rt(j.after, rate),
                             "metadata": {NS: {"angle": j.angle} if j.kind == "wipe" and j.angle else {}}})
        ours = {k: v for k, v in (("solo", t.solo), ("locked", t.locked), ("level", t.level), ("pan", t.pan)) if v}
        tracks.append({"OTIO_SCHEMA": "Track.1", "name": t.name, "kind": "Video" if t.kind == seq.VIDEO else "Audio", "enabled": not t.hidden,
                       "source_range": None, "metadata": {NS: ours} if ours else {}, "children": kids})
    markers = [{"OTIO_SCHEMA": "Marker.2", "name": m.text, "color": colour_name(m.colour), "marked_range": _range(m.at, 0, rate),
                "metadata": {NS: {"colour": m.colour}}} for m in s.markers]
    top = {"OTIO_SCHEMA": "Timeline.1", "name": s.name, "global_start_time": _rt(0, rate),
           "metadata": {NS: {"width": s.width, "height": s.height, "sound_rate": s.sound_rate}},
           "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "source_range": None, "metadata": {}, "enabled": True,
                      "markers": markers, "children": tracks}}
    return json.dumps(top, indent=2, ensure_ascii=False, allow_nan=False)


def _clip(c: Clip, seq_rate: Fraction, rate: float, notes: Notes) -> dict:
    speed = speed_of(c, seq_rate)
    if not is_constant(c):
        notes.add("A speed that changes over time is written as one speed.")
    first = round(first_seconds(c, seq_rate) * seq_rate)
    if c.source:
        ref = {"OTIO_SCHEMA": "ExternalReference.1", "target_url": to_url(check_path(c.source), "otio")}
        if media := media_frames(c, seq_rate):
            ref["available_range"] = _range(0, media, rate)
    else:
        ref = {"OTIO_SCHEMA": "MissingReference.1"}
    ours = {k: v for k, v in (("stream", c.stream), ("group", c.group)) if v}
    d = {"OTIO_SCHEMA": "Clip.2", "name": c.name, "source_range": _range(first, c.length, rate), "enabled": not c.off,
         "media_references": {KEY: ref}, "active_media_reference_key": KEY, "metadata": {NS: ours} if ours else {},
         "effects": [], "markers": []}
    if speed != 1:
        d["effects"].append({"OTIO_SCHEMA": "LinearTimeWarp.1", "name": "", "effect_name": "LinearTimeWarp", "time_scalar": float(speed), "metadata": {}})
    return d


# ---- reading

def _bad(text: str):
    raise ValueError(text)


def _dict(v: object, what: str) -> dict:
    if not isinstance(v, dict):
        _bad(f"{what} isn't an object.")
    return v


def _list(v: object, what: str, most: int) -> list:
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > most:
        _bad(f"{what} isn't a list, or is too long.")
    return v


def _number(v: object) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or abs(v) > 1e12:
        _bad("A number in this file isn't one that can be used.")
    return float(v)


def _meta(d: dict) -> dict:
    m = d.get("metadata")
    ours = m.get(NS) if isinstance(m, dict) else None
    return ours if isinstance(ours, dict) else {}


def _int(v: object, lo: int, hi: int, default: int) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default


class _Reader:
    def __init__(self, rate: Fraction | None, notes: Notes):
        self.rate, self.notes = rate, notes

    def seconds(self, rt: object) -> Fraction:
        d = _dict(rt, "A time")
        value, rate = _number(d.get("value")), rate_from_number(_number(d.get("rate")))
        return Fraction(value) / rate

    def frames(self, rt: object) -> int:
        f = self.seconds(rt) * self.rate
        if abs(f - round(f)) > Fraction(1, 1000):
            self.notes.add("Some times were rounded to whole frames.")
        if abs(f) > MAX_FRAMES:
            _bad("A time in this file is past the longest a project can be.")
        return round(f)


def _first_rate(children: list) -> Fraction | None:
    for t in children:
        for ch in _list(t.get("children") if isinstance(t, dict) else None, "A track", MAX_CLIPS):
            sr = ch.get("source_range") if isinstance(ch, dict) else None
            if isinstance(sr, dict) and isinstance(sr.get("duration"), dict) and "rate" in sr["duration"]:
                return rate_from_number(_number(sr["duration"]["rate"]))
    return None


def read(text: str, notes: Notes) -> Project:
    try:
        top = json.loads(text, parse_constant=lambda n: _bad("A number in this file isn't one that can be used."))
    except RecursionError as e:
        raise ValueError("This file is nested too deeply.") from e
    top = _dict(top, "The file")
    if not str(top.get("OTIO_SCHEMA", "")).startswith("Timeline."):
        _bad("This isn't an OpenTimelineIO timeline.")
    stack = _dict(top.get("tracks"), "The tracks")
    kids = _list(stack.get("children"), "The tracks", MAX_TRACKS)
    start = top.get("global_start_time")
    rate = rate_from_number(_number(start["rate"])) if isinstance(start, dict) and "rate" in start else _first_rate(kids)
    if rate is None:
        rate = Fraction(24)
        notes.add("The frame rate isn't in the file, so 24 was assumed.")
    rd = _Reader(rate, notes)
    ours = _meta(top)
    groups: dict[int, int] = {}
    total = 0
    tracks: list[Track] = []
    for t in kids:
        t = _dict(t, "A track")
        kind = {"Video": seq.VIDEO, "Audio": seq.SOUND}.get(t.get("kind"))
        if not str(t.get("OTIO_SCHEMA", "")).startswith("Track.") or kind is None:
            notes.add("Something in the tracks that isn't a video or sound track was left out.")
            continue
        items: list[tuple] = []
        pos = 0
        for ch in _list(t.get("children"), "A track", MAX_CLIPS):
            total += 1
            if total > MAX_CLIPS:
                _bad("This file has too many clips.")
            kind_of = str(_dict(ch, "A clip").get("OTIO_SCHEMA", "")).split(".")[0]
            if kind_of == "Transition":
                tt = str(ch.get("transition_type", ""))
                before, after = rd.frames(ch.get("in_offset")), rd.frames(ch.get("out_offset"))
                if "dissolve" not in tt.lower() and "wipe" not in tt.lower():
                    notes.add("A transition other than a dissolve or a wipe was read as a dissolve.")
                items.append(("join", before, after, "wipe" if "wipe" in tt.lower() else "dissolve", _meta(ch).get("angle", 0.0)))
            elif kind_of in ("Clip", "Gap"):
                c = _item(rd, ch, kind_of, pos, groups)
                items.append((kind_of.lower(), c))
                pos += c if kind_of == "Gap" else c.length
            else:
                notes.add("Something in a track that isn't a clip, gap or transition was left out.")
        tracks.append(_track(t, kind, items, notes))
    markers = []
    for m in _list(stack.get("markers"), "The markers", 200_000):
        m = _dict(m, "A marker")
        if isinstance(m.get("marked_range"), dict) and (at := rd.frames(m["marked_range"].get("start_time"))) >= 0:
            exact = _meta(m).get("colour")
            colour = exact if isinstance(exact, str) and len(exact) <= 64 else COLOURS.get(str(m.get("color", "")).upper(), COLOURS["YELLOW"])
            markers.append(Marker(at, str(m.get("name", ""))[:10_000], colour))
    kw: dict = {}
    for name, lo, hi in (("width", 1, 32768), ("height", 1, 32768), ("sound_rate", 1000, 768000)):
        if _int(ours.get(name), lo, hi, 0):
            kw[name] = ours[name]
            notes.sized = notes.sized or name == "width"
    if isinstance(top.get("name"), str) and top["name"]:
        kw["name"] = top["name"][:1000]
    s = Sequence(rate=rate, tracks=tuple(tracks), markers=tuple(markers), **kw)
    return Project((s,), s.id)


def _item(rd: _Reader, d: dict, kind: str, pos: int, groups: dict[int, int]):
    sr = d.get("source_range")
    if kind == "Gap":
        n = rd.frames(_dict(sr, "A gap's range").get("duration"))
        if n < 0:
            _bad("A gap has a negative length.")
        return n
    refs, key = d.get("media_references"), d.get("active_media_reference_key")
    ref = _dict(refs, "The media references").get(key) if isinstance(refs, dict) else d.get("media_reference")
    ref = ref if isinstance(ref, dict) else {}
    if sr is None:
        sr = ref.get("available_range")
    sr = _dict(sr, "A clip's range")
    length = rd.frames(sr.get("duration"))
    if length < 1:
        _bad("A clip has no length.")
    speed = 1.0
    for fx in _list(d.get("effects"), "A clip's effects", 1000):
        if isinstance(fx, dict) and str(fx.get("OTIO_SCHEMA", "")).startswith("LinearTimeWarp"):
            speed = speed_from(_number(fx.get("time_scalar", 1.0)))
        else:
            rd.notes.add("Effects other than speed were not read.")
    first = rd.seconds(sr.get("start_time"))
    url = ref.get("target_url")
    source = from_url(url) if isinstance(url, str) else ""
    ours = _meta(d)
    group = ours.get("group")
    kw: dict = {}
    if isinstance(group, int) and not isinstance(group, bool) and group > 0:
        kw["group"] = groups.setdefault(group, seq.new_id())
    stream = _int(ours.get("stream"), 0, 1000, 0)
    if stream:
        kw["stream"] = stream
    media = ref.get("available_range")
    if isinstance(media, dict) and isinstance(media.get("duration"), dict):
        end = rd.frames(media["duration"]) + round(rd.seconds(media.get("start_time") or {"value": 0, "rate": 24}) * rd.rate)
        kw["total"] = total_from(end, first * rd.rate, Fraction(speed), length)
    return Clip(pos, length, source=check_path(source), start=float(first), speed=speed, name=str(d.get("name") or "")[:1000],
                off=d.get("enabled") is False, **kw)


def _track(t: dict, kind: str, items: list[tuple], notes: Notes) -> Track:
    clips, joins = [], []
    for i, it in enumerate(items):
        if it[0] == "clip":
            clips.append(it[1])
        elif it[0] == "join":
            a = items[i - 1] if i else None
            b = items[i + 1] if i + 1 < len(items) else None
            if not (a and b and a[0] == "clip" and b[0] == "clip"):
                notes.add("A transition that isn't between two clips was left out.")
                continue
            before, after = min(it[1], a[1].length), min(it[2], b[1].length)
            if (before, after) != (it[1], it[2]):
                notes.add("A transition longer than its clip was made shorter.")
            angle = it[4] if isinstance(it[4], int | float) and not isinstance(it[4], bool) and abs(it[4]) <= 36000 else 0.0
            if before + after > 0 and math.isfinite(angle):
                joins.append(Join(a[1].id, b[1].id, max(before, 0), max(after, 0), it[3], float(angle)))
    ours = _meta(t)
    kw: dict = {}
    for name, lo, hi in (("level", -60.0, 12.0), ("pan", -100.0, 100.0)):
        if isinstance(ours.get(name), int | float) and not isinstance(ours.get(name), bool) and lo <= ours[name] <= hi:
            kw[name] = float(ours[name])
    for name in ("solo", "locked"):
        kw[name] = ours.get(name) is True
    return Track(kind, str(t.get("name") or "")[:1000], tuple(clips), tuple(joins), hidden=t.get("enabled") is False, **kw)
