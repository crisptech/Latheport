"""Final Cut Pro 7 XML ("xmeml" version 4 or 5, the files Premiere Pro and DaVinci Resolve read and write): reading and writing
one sequence and the sequences inside it (see exchange.py).

Carried: tracks (their name is not, xmeml has none), clips with their place (start, end) and the part of their file they show
(in, out), gaps, dissolves and wipes (`transitionitem`), markers, clip names and files (`pathurl`, a `file://localhost/C%3A/...`
URL), a clip's `enabled`, the picture size and rate (timebase, with ntsc TRUE meaning 1000/1001) and sound rate, and sequences
inside sequences. Effects: Basic Motion (scale, rotation, centre), Opacity, Audio Levels (a gain, which is dB here) with their
keyframes, and Time Remap for one speed (a percent, with a `reverse` flag). Links (`link`) between a clip's picture and its
sound become one `Clip.group`.

How it is read: a file is described once, by its `id`, and then only referred to as `<file id="..."/>`; the same goes for
sequences. A `start` or `end` of -1 at a transition is the cut, worked out from the transition and its alignment. Sub-frame
`ticks` are ignored. Anything else in the file is skipped.

This module's own conventions: a keyframe's `when` counts frames from the clip's first picture on the track; a centre is a
fraction of the picture's size; a clip that plays backwards has `in` before `out`, and shows its `out` - 1 first.

The XML is read with expat directly: a document type may be there, but declarations in it (entities) are refused, so nothing
is fetched and nothing grows; the depth, the number of elements and the size of the text are limited.
"""

from __future__ import annotations

import itertools
import math
import os
import re
from dataclasses import replace
from fractions import Fraction
from xml.parsers import expat
from xml.sax.saxutils import escape

from . import sequence as seq
from .exchange_base import (
    CARRIED,
    Notes,
    check_path,
    first_seconds,
    from_url,
    is_constant,
    lost,
    media_frames,
    sequence_notes,
    speed_from,
    speed_of,
    to_url,
    total_from,
)
from .files import MAX_FRAMES, MAX_KEYS, MAX_SEQUENCES, MAX_TRACKS
from .sequence import Clip, Join, Key, Marker, Project, Sequence, Track

WHERE = "Final Cut Pro XML"
MAX_ELEMENTS = 2_000_000
MAX_NODE_DEPTH = 400
MAX_TEXT = 1_000_000
MAX_NESTING = 16


# ---- the document

class Node:
    __slots__ = ("attrs", "kids", "tag", "text")

    def __init__(self, tag: str, attrs: dict[str, str]):
        self.tag, self.attrs, self.text, self.kids = tag, attrs, "", []

    def child(self, tag: str) -> Node | None:
        return next((k for k in self.kids if k.tag == tag), None)

    def all(self, tag: str) -> list[Node]:
        return [k for k in self.kids if k.tag == tag]

    def at(self, *path: str) -> Node | None:
        n: Node | None = self
        for p in path:
            n = n.child(p) if n else None
        return n

    def say(self, tag: str, default: str = "") -> str:
        k = self.child(tag)
        return k.text.strip() if k else default


def _refuse(*_args: object) -> None:
    raise ValueError("This XML has declarations in its document type, which are not read.")


def parse(data: bytes) -> Node:
    """The document as a tree of Nodes, or ValueError."""
    p = expat.ParserCreate()
    p.buffer_text = True
    p.EntityDeclHandler = _refuse
    p.StartDoctypeDeclHandler = lambda name, sysid, pubid, internal: _refuse() if internal else None
    stack: list[Node] = []
    done: list[Node] = []
    count = [0]

    def start(tag: str, attrs: dict) -> None:
        count[0] += 1
        if count[0] > MAX_ELEMENTS or len(stack) >= MAX_NODE_DEPTH:
            raise ValueError("This XML file is too big or nested too deeply.")
        n = Node(tag, attrs)
        if stack:
            stack[-1].kids.append(n)
        stack.append(n)

    def end(_tag: str) -> None:
        done.append(stack.pop())

    def text(t: str) -> None:
        if stack and len(stack[-1].text) < MAX_TEXT:
            stack[-1].text += t
            if len(stack[-1].text) >= MAX_TEXT:
                raise ValueError("A piece of text in this XML file is too long.")

    p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, text
    try:
        p.Parse(data, True)
    except expat.ExpatError as e:
        raise ValueError("This isn't a well-formed XML file.") from e
    if not done:
        raise ValueError("This XML file is empty.")
    return done[-1]


def _int(text: str, what: str, lo: int = -1) -> int:
    t = text.strip()
    if not re.match(r"^-?\d{1,12}(\.0*)?$", t) or not lo <= int(float(t)) <= MAX_FRAMES:
        raise ValueError(f"{what} isn't a whole number of frames that can be used.")
    return int(float(t))


def _float(text: str) -> float:
    try:
        x = float(text.strip())
    except ValueError:
        raise ValueError("A number in this XML file isn't one.") from None
    if not math.isfinite(x) or abs(x) > 1e12:
        raise ValueError("A number in this XML file isn't one that can be used.")
    return x


def _flag(text: str) -> bool | None:
    t = text.strip().lower()
    return True if t in ("true", "1") else False if t in ("false", "0") else None


# ---- reading

def rate_of(n: Node | None) -> Fraction | None:
    """A `rate` element: timebase and ntsc."""
    if n is None:
        return None
    tb = _int(n.say("timebase"), "A timebase", 1)
    if not 1 <= tb <= 1000:
        raise ValueError("A timebase isn't one that can be used.")
    return Fraction(tb * 1000, 1001) if _flag(n.say("ntsc")) else Fraction(tb)


class _Missing(ValueError):
    """A sequence that is referred to and not in the file."""


def _walk(root: Node):
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.kids))


class _Reader:
    def __init__(self, root: Node, notes: Notes):
        self.notes = notes
        self.files: dict[str, Node] = {}
        self.defs: dict[str, Node] = {}
        for n in _walk(root):
            if n.tag == "file" and n.kids and n.attrs.get("id") and n.attrs["id"] not in self.files:
                self.files[n.attrs["id"]] = n
            elif n.tag == "sequence" and n.kids and n.attrs.get("id") and n.attrs["id"] not in self.defs:
                self.defs[n.attrs["id"]] = n
        self.made: dict[str, Sequence] = {}
        self.sequences: list[Sequence] = []
        self.busy: list[str] = []
        self.size: tuple[int, int] | None = None  # the first file's picture size

    def top(self, root: Node) -> list[Node]:
        out, stack = [], [root]
        while stack:
            n = stack.pop(0)
            for k in n.kids:
                if k.tag == "sequence":
                    out.append(k)
                elif k.tag in ("project", "children", "bin"):
                    stack.append(k)
        return out

    def sequence(self, n: Node) -> Sequence:
        xid = n.attrs.get("id", "")
        if xid in self.made:
            return self.made[xid]
        if not n.kids:  # only a reference
            if xid in self.busy:
                raise ValueError("A sequence is inside itself.")
            n = self.defs.get(xid)
            if n is None:
                raise _Missing("A clip uses a sequence that isn't in the file.")
        if xid and xid in self.busy or len(self.busy) >= MAX_NESTING:
            raise ValueError("A sequence is inside itself, or nested too deeply.")
        if len(self.sequences) >= MAX_SEQUENCES:
            raise ValueError("This file has too many sequences.")
        self.busy.append(xid)
        try:
            s = self._sequence(n)
        finally:
            self.busy.pop()
        if xid:
            self.made[xid] = s
        self.sequences.append(s)
        return s

    def _sequence(self, n: Node) -> Sequence:
        rate = rate_of(n.child("rate")) or _fallback(self.notes)
        media = n.child("media")
        kw: dict = {}
        if (sample := n.at("media", "video", "format", "samplecharacteristics")) is not None:
            w, h = _int(sample.say("width", "0"), "A width", 0), _int(sample.say("height", "0"), "A height", 0)
            if 1 <= w <= 32768 and 1 <= h <= 32768:
                kw["width"], kw["height"] = w, h
                self.notes.sized = True
        if (sample := n.at("media", "audio", "format", "samplecharacteristics")) is not None:
            sr = _int(sample.say("samplerate", "0"), "A sound rate", 0)
            if 1000 <= sr <= 768000:
                kw["sound_rate"] = sr
        if n.say("name"):
            kw["name"] = n.say("name")[:1000]
        w, h = kw.get("width", 1920), kw.get("height", 1080)
        tracks: list[Track] = []
        ids: dict[str, int] = {}  # clipitem ids to the clips' numbers
        links: list[tuple[int, list[str]]] = []
        for kind, tag in ((seq.VIDEO, "video"), (seq.SOUND, "audio")):
            for t in (media.at(tag).all("track") if media is not None and media.child(tag) is not None else []):
                if len(tracks) >= MAX_TRACKS:
                    raise ValueError("This file has too many tracks.")
                tracks.append(self._track(t, kind, rate, w, h, ids, links))
        groups = _groups(ids, links)
        if groups:
            tracks = [replace(t, clips=tuple(replace(c, group=groups[c.id]) if c.id in groups else c for c in t.clips)) for t in tracks]
        if "width" not in kw and self.size:
            kw["width"], kw["height"] = self.size
            self.notes.sized = True
        markers = []
        for m in n.all("marker"):
            at = _int(m.say("in", "-1"), "A marker's place")
            if at >= 0:
                markers.append(Marker(at, (m.say("name") or m.say("comment"))[:10_000]))
        return Sequence(rate=rate, tracks=tuple(tracks), markers=tuple(markers), **kw)

    def _track(self, t: Node, kind: str, rate: Fraction, w: int, h: int, ids: dict[str, int], links: list) -> Track:
        items = [k for k in t.kids if k.tag in ("clipitem", "transitionitem")]
        raw = [self._clipitem(k, rate, w, h) if k.tag == "clipitem" else self._transition(k) for k in items]
        for i, r in enumerate(raw):  # a start or end of -1 is where the transition at it puts the cut
            if r["kind"] != "clip":
                continue
            for edge, other in (("start", i - 1), ("end", i + 1)):
                if r[edge] < 0:
                    near = raw[other] if 0 <= other < len(raw) and raw[other]["kind"] == "transition" else None
                    if near is None:
                        raise ValueError("A clip has no start or end.")
                    r[edge] = near["cut"]
        clips: list[Clip] = []
        joins: list[Join] = []
        for i, r in enumerate(raw):
            if r["kind"] == "clip":
                length = r["end"] - r["start"]
                if length < 1 or r["start"] < 0:
                    raise ValueError("A clip has no length, or starts before the start.")
                c = Clip(r["start"], length, **r["kw"])
                if r["id"] and r["id"] not in ids:
                    ids[r["id"]] = c.id
                links.append((c.id, r["links"]))
                clips.append(c)
                r["clip"] = c
        for a, b in itertools.pairwise(sorted(clips, key=lambda c: c.at)):
            if b.at < a.end:
                raise ValueError("Two clips on a track overlap.")
        for i, r in enumerate(raw):
            if r["kind"] == "transition":
                a = raw[i - 1] if i else None
                b = raw[i + 1] if i + 1 < len(raw) else None
                if not (a and b and a["kind"] == b["kind"] == "clip" and a["clip"].end == b["clip"].at):
                    self.notes.add("A fade from or to black, or a transition that isn't between two clips, was left out.")
                    continue
                cut = a["clip"].end
                before, after = max(0, min(cut - r["start"], a["clip"].length)), max(0, min(r["end"] - cut, b["clip"].length))
                if before + after:
                    joins.append(Join(a["clip"].id, b["clip"].id, before, after, r["how"], r["angle"]))
        return Track(kind, "", tuple(sorted(clips, key=lambda c: c.at)), tuple(joins), hidden=_flag(t.say("enabled", "true")) is False, locked=_flag(t.say("locked")) is True)

    def _transition(self, k: Node) -> dict:
        start, end = _int(k.say("start", "-1"), "A transition's start"), _int(k.say("end", "-1"), "A transition's end")
        if start < 0 or end <= start:
            raise ValueError("A transition has no usable start and end.")
        al = k.say("alignment", "center").lower()
        cut = start if al in ("start", "start-black") else end if al in ("end", "end-black") else (start + end) // 2
        e = k.child("effect")
        name = (e.say("effectid") + " " + e.say("name")).lower() if e is not None else ""
        how = "wipe" if "wipe" in name else "dissolve"
        if how == "dissolve" and "dissolve" not in name and "fade" not in name:
            self.notes.add("A transition other than a dissolve or a wipe was read as a dissolve.")
        angle = 0.0
        for p in (e.all("parameter") if e is not None else []):
            if p.say("parameterid") == "angle":
                angle = max(-36000.0, min(36000.0, _float(p.say("value", "0"))))
        return {"kind": "transition", "start": start, "end": end, "cut": cut, "how": how, "angle": angle}

    def _clipitem(self, k: Node, rate: Fraction, w: int, h: int) -> dict:
        start, end = _int(k.say("start", "-1"), "A clip's start"), _int(k.say("end", "-1"), "A clip's end")
        first_in, last_out = _int(k.say("in", "-1"), "A clip's in"), _int(k.say("out", "-1"), "A clip's out")
        kw: dict = {}
        if k.say("name"):
            kw["name"] = k.say("name")[:1000]
        if _flag(k.say("enabled", "true")) is False:
            kw["off"] = True
        crate = rate_of(k.child("rate"))
        fnode = k.child("file")
        inner = k.child("sequence")
        info: Node | None = None
        if fnode is not None:
            info = fnode if fnode.kids else self.files.get(fnode.attrs.get("id", ""))
            if info is None:
                self.notes.add("A clip's file is not described in the file, so it was left without one.")
            else:
                crate = crate or rate_of(info.child("rate"))
        crate = crate or rate
        n_in = max(first_in, 0)
        if inner is not None:
            try:
                kw.update(kind=seq.SEQUENCE, source=str(self.sequence(inner).id), skip=round(Fraction(n_in) / crate * rate))
            except _Missing:
                self.notes.add("A nested sequence isn't in the file, so its clip has no file.")
        else:
            kw["source"] = check_path(from_url(info.say("pathurl"))) if info is not None and info.say("pathurl") else ""
            self._size(info)
        speed, reverse, remap = 1.0, False, False
        settings: dict[str, seq.Value] = {}
        for f in k.all("filter"):
            e = f.child("effect")
            if e is None:
                continue
            ident = (e.say("effectid") or e.say("name")).lower()
            ident = {"basic motion": "basic", "audio levels": "audiolevels", "time remap": "timeremap"}.get(ident, ident)  # an export with no effect id
            params = {p.say("parameterid"): p for p in e.all("parameter")}
            if ident == "timeremap":
                remap = True
                if "speed" in params:
                    pct = self._value(params["speed"])
                    speed = speed_from(abs(pct[0].value if isinstance(pct, tuple) else pct) / 100)
                reverse = "reverse" in params and _flag(params["reverse"].say("value")) is True
                if "variablespeed" in params and _flag(params["variablespeed"].say("value")):
                    self.notes.add("A speed that changes over time was read as one speed.")
            elif ident == "basic":
                if "scale" in params:
                    settings["scale"] = self._value(params["scale"])
                if "rotation" in params:
                    settings["turn"] = self._value(params["rotation"])
                if "center" in params:
                    settings["x"], settings["y"] = self._centre(params["center"], w, h)
            elif ident == "opacity" and "opacity" in params:
                settings["opacity"] = self._value(params["opacity"])
            elif ident == "audiolevels" and "level" in params:
                settings["level"] = self._value(params["level"], _db)
            else:
                self.notes.add("Effects other than motion, opacity, audio levels and speed were not read.")
        length = end - start
        if inner is None:
            if not remap and first_in >= 0 and last_out > first_in and start >= 0 and end >= 0 and length > 0:
                ratio = (last_out - first_in) / length
                if abs((last_out - first_in) - length) > 1:
                    speed = speed_from(ratio)
            first = max(first_in, 0)
            if reverse:
                speed = -speed
                first = last_out - 1 if last_out > 0 else first
            kw["start"] = float(Fraction(first) / crate)
            if speed != 1.0:
                kw["speed"] = speed
            if (stream := k.at("sourcetrack", "trackindex")) is not None and 1 <= (n_s := _int(stream.text, "A track number", 1)) <= 1000:
                kw["stream"] = n_s - 1
            if info is not None and info.say("duration"):
                frate = rate_of(info.child("rate")) or crate
                media = round(Fraction(_int(info.say("duration"), "A file's duration")) / frate * rate)
                kw["total"] = total_from(media, Fraction(kw["start"]).limit_denominator(1 << 20) * rate, Fraction(speed), max(length, 1))
        clip = Clip(0, 1, **kw)
        for name, v in settings.items():  # a key's frame counts from the first picture shown; the clip's content starts `skip` before it
            clip = clip.with_setting(name, tuple(replace(k, at=k.at + clip.skip) for k in v) if isinstance(v, tuple) else v)
        kw = {f: getattr(clip, f) for f in ("kind", "source", "skip", "start", "speed", "total", "name", "off", "stream", "settings")}
        link_ids = [r.say("linkclipref") for r in k.all("link") if r.say("linkclipref")]
        return {"kind": "clip", "start": start, "end": end, "kw": kw, "id": k.attrs.get("id", ""), "links": link_ids}

    def _size(self, info: Node | None) -> None:
        if self.size is None and info is not None and (s := info.at("media", "video", "samplecharacteristics")) is not None:
            w, h = _int(s.say("width", "0"), "A width", 0), _int(s.say("height", "0"), "A height", 0)
            if 1 <= w <= 32768 and 1 <= h <= 32768:
                self.size = (w, h)

    def _value(self, p: Node, conv=float) -> seq.Value:
        keys = p.all("keyframe")
        if not keys:
            return conv(_float(p.say("value", "0")))
        return _tidy_keys([Key(_when(kf), conv(_float(kf.say("value", "0"))), self._how(kf)) for kf in keys[:MAX_KEYS]])

    def _how(self, kf: Node) -> str:
        name = kf.at("interpolation", "name")
        t = name.text.strip().lower() if name is not None else "linear"
        if t in ("hold", "constant"):
            return seq.HOLD
        if t in ("linear", ""):
            return seq.LINEAR
        self.notes.add("Smooth easing was read as the editor's ease.")
        return "ease"

    def _centre(self, p: Node, w: int, h: int) -> tuple[seq.Value, seq.Value]:
        keys = p.all("keyframe")
        if not keys:
            v = p.child("value")
            return (round(_float(v.say("horiz", "0")) * w, 6), round(_float(v.say("vert", "0")) * h, 6)) if v is not None else (0.0, 0.0)
        xs, ys = [], []
        for kf in keys[:MAX_KEYS]:
            v, at = kf.child("value"), _when(kf)
            if v is None:
                continue
            how = self._how(kf)
            xs.append(Key(at, round(_float(v.say("horiz", "0")) * w, 6), how))
            ys.append(Key(at, round(_float(v.say("vert", "0")) * h, 6), how))
        return (_tidy_keys(xs), _tidy_keys(ys)) if xs else (0.0, 0.0)


def _when(kf: Node) -> int:
    at = round(_float(kf.say("when", "0")))
    if abs(at) > MAX_FRAMES:
        raise ValueError("A keyframe is past the longest a project can be.")
    return at


def _db(gain: float) -> float:
    return round(20 * math.log10(max(gain, 1e-6)), 6)


def _tidy_keys(keys: list[Key]) -> tuple[Key, ...] | float:
    """Keys in order with one to a frame; what lies before the first frame is folded into a key at 0."""
    seen: dict[int, Key] = {}
    for k in keys:
        seen.setdefault(k.at, k)
    ordered = [seen[a] for a in sorted(seen)]
    if ordered[0].at < 0:
        later = [k for k in ordered if k.at >= 0]
        if not later:
            return ordered[-1].value
        if later[0].at > 0:
            nearest = [k for k in ordered if k.at < 0][-1]
            later.insert(0, Key(0, seq.value_at(tuple(ordered), 0), nearest.how))
        ordered = later
    return tuple(ordered)


def _fallback(notes: Notes) -> Fraction:
    notes.add("A sequence has no frame rate, so 30 was assumed.")
    return Fraction(30)


def _groups(ids: dict[str, int], links: list[tuple[int, list[str]]]) -> dict[int, int]:
    """One group number for each set of clips that link to one another."""
    parent: dict[int, int] = {}

    def find(a: int) -> int:
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for me, refs in links:
        for r in refs:
            if r in ids and ids[r] != me:
                parent[find(me)] = find(ids[r])
    roots: dict[int, list[int]] = {}
    for a in list(parent):
        roots.setdefault(find(a), []).append(a)
    out: dict[int, int] = {}
    for members in roots.values():
        if len(members) > 1:
            g = seq.new_id()
            out.update({m: g for m in members})
    return out


def read(data: bytes, notes: Notes) -> Project:
    root = parse(data)
    if root.tag != "xmeml":
        raise ValueError("This isn't a Final Cut Pro XML file.")
    if not re.match(r"^[1-5]$", root.attrs.get("version", "").strip()):
        raise ValueError("This is a version of Final Cut Pro XML that isn't read (4 and 5 are).")
    rd = _Reader(root, notes)
    tops = rd.top(root)
    if not tops:
        raise ValueError("There is no sequence in this file.")
    first = rd.sequence(tops[0])
    for t in tops[1:]:
        rd.sequence(t)
    return Project(tuple(rd.sequences), first.id)


# ---- writing

def _text(v: object) -> str:
    return escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(v)))


def _num(x: float) -> str:
    return repr(round(float(x), 10))


class _Writer:
    def __init__(self, project: Project, notes: Notes):
        self.project, self.notes = project, notes
        self.file_ids: dict[str, str] = {}
        self.seq_ids: dict[int, str] = {}
        self.clip_ids: dict[int, str] = {}
        self.links: dict[int, list] = {}  # a clip's number to everything it is linked with, itself too
        self.cut: dict[int, int] = {}
        self.busy: list[int] = []
        self.out: list[str] = []

    def put(self, depth: int, text: str) -> None:
        self.out.append("  " * depth + text)

    def rate(self, depth: int, rate: Fraction) -> None:
        tb = max(1, round(rate))
        ntsc = rate == Fraction(tb * 1000, 1001)
        if not ntsc and rate != tb:
            self.notes.add("The frame rate was rounded to whole frames.")
        self.put(depth, f"<rate><timebase>{tb}</timebase><ntsc>{'TRUE' if ntsc else 'FALSE'}</ntsc></rate>")

    def sequence(self, s: Sequence, depth: int) -> None:
        if s.id in self.seq_ids:
            self.put(depth, f'<sequence id="{self.seq_ids[s.id]}"/>')
            return
        self.seq_ids[s.id] = f"sequence-{len(self.seq_ids) + 1}"
        self.busy.append(s.id)
        d = depth + 1
        self.put(depth, f'<sequence id="{self.seq_ids[s.id]}">')
        self.put(d, f"<duration>{s.end}</duration>")
        self.rate(d, s.rate)
        self.put(d, f"<name>{_text(s.name)}</name>")
        self.put(d, "<media>")
        sound = [t for t in s.tracks if t.kind == seq.SOUND]
        video = [t for t in s.tracks if t.kind == seq.VIDEO]
        self.put(d + 1, "<video>")
        self.put(d + 2, "<format><samplecharacteristics>")
        self.rate(d + 3, s.rate)
        self.put(d + 3, f"<width>{s.width}</width><height>{s.height}</height><anamorphic>FALSE</anamorphic>"
                        "<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>")
        self.put(d + 2, "</samplecharacteristics></format>")
        for t in video:
            self.track(s, t, d + 2)
        self.put(d + 1, "</video>")
        self.put(d + 1, "<audio>")
        self.put(d + 2, f"<format><samplecharacteristics><depth>16</depth><samplerate>{s.sound_rate}</samplerate></samplecharacteristics></format>")
        for t in sound:
            self.track(s, t, d + 2)
        self.put(d + 1, "</audio>")
        self.put(d, "</media>")
        for m in s.markers:
            if m.colour != Marker.colour:
                self.notes.add("Marker colours are not part of Final Cut Pro XML.")
            self.put(d, f"<marker><name>{_text(m.text)}</name><comment></comment><in>{m.at}</in><out>-1</out></marker>")
        self.put(depth, "</sequence>")
        self.busy.pop()

    def track(self, s: Sequence, t: Track, depth: int) -> None:
        self.put(depth, "<track>")
        d = depth + 1
        clips = [c for c in t.clips if c.kind in CARRIED or c.kind == seq.SEQUENCE]
        by_id = {c.id: c for c in clips}
        after = {j.left: j for j in t.joins if j.left in by_id and j.right in by_id and by_id[j.left].end == by_id[j.right].at}
        for c in clips:
            self.clipitem(s, t, c, d)
            j = after.get(c.id)
            if j:
                self.transition(j, d, s.rate, t.kind)
        self.put(d, f"<enabled>{'FALSE' if t.hidden else 'TRUE'}</enabled>")
        self.put(d, f"<locked>{'TRUE' if t.locked else 'FALSE'}</locked>")
        self.put(depth, "</track>")

    def transition(self, j: Join, depth: int, rate: Fraction, kind: str) -> None:
        if j.kind not in ("dissolve", "wipe"):
            self.notes.add(f'The transition "{j.kind}" is written as a dissolve.')
        cut = self.cut[j.left]
        al = "start" if j.before == 0 else "end" if j.after == 0 else "center"
        wipe = j.kind == "wipe"
        name, ident, cat = ("Wipe", "wipe", "Wipe") if wipe else ("Cross Dissolve", "Cross Dissolve", "Dissolve")
        self.put(depth, f"<transitionitem><start>{cut - j.before}</start><end>{cut + j.after}</end><alignment>{al}</alignment>")
        self.rate(depth + 1, rate)
        self.put(depth + 1, f"<effect><name>{name}</name><effectid>{ident}</effectid><effectcategory>{cat}</effectcategory>"
                            f"<effecttype>transition</effecttype><mediatype>{'video' if kind == seq.VIDEO else 'audio'}</mediatype>")
        if wipe and j.angle:
            self.put(depth + 2, f"<parameter><parameterid>angle</parameterid><name>Angle</name><value>{_num(j.angle)}</value></parameter>")
        self.put(depth + 1, "</effect>")
        self.put(depth, "</transitionitem>")

    def param(self, depth: int, ident: str, name: str, v: seq.Value, skip: int, lo: float, hi: float, conv=lambda x: x) -> None:
        if isinstance(v, tuple):
            body = "".join(f"<keyframe><when>{k.at - skip}</when><value>{_num(conv(k.value))}</value>{self.how(k.how)}</keyframe>" for k in v)
            self.put(depth, f"<parameter><parameterid>{ident}</parameterid><name>{name}</name><valuemin>{lo:g}</valuemin><valuemax>{hi:g}</valuemax>{body}</parameter>")
        else:
            self.put(depth, f"<parameter><parameterid>{ident}</parameterid><name>{name}</name><valuemin>{lo:g}</valuemin>"
                            f"<valuemax>{hi:g}</valuemax><value>{_num(conv(v))}</value></parameter>")

    def how(self, how: object) -> str:
        name = "linear" if how == seq.LINEAR else "hold" if how == seq.HOLD else "bezier"
        if name == "bezier":
            self.notes.add("Easing is written as a smooth curve, without its exact shape.")
        return f"<interpolation><name>{name}</name></interpolation>"

    def effect(self, depth: int, name: str, ident: str, cat: str, media: str, body: list) -> None:
        """A filter; each part of `body` is a parameter's arguments, or the text of one."""
        self.put(depth, f"<filter><effect><name>{name}</name><effectid>{ident}</effectid><effectcategory>{cat}</effectcategory>"
                        f"<effecttype>{cat}</effecttype><mediatype>{media}</mediatype>")
        for args in body:
            if isinstance(args, str):
                self.put(depth + 1, args)
            else:
                self.param(depth + 1, *args)
        self.put(depth, "</effect></filter>")

    def clipitem(self, s: Sequence, t: Track, c: Clip, depth: int) -> None:
        rate = s.rate
        nested = c.kind == seq.SEQUENCE
        inner = self.project.find(int(c.source)) if nested and c.source.isdigit() else None
        if nested and (inner is None or inner.id in self.busy or len(self.busy) >= MAX_NESTING):
            self.notes.add("A nested sequence that is missing, or inside itself, was left out.")
            return
        lost(c, self.notes, WHERE, ("scale", "turn", "x", "y", "opacity") if t.kind == seq.VIDEO else ("level",))
        speed = Fraction(1) if nested else speed_of(c, rate)
        if not nested and not is_constant(c):
            self.notes.add("A speed that changes over time is written as one speed.")
        f0 = c.skip if nested else round(first_seconds(c, rate) * rate)
        n = c.length if nested else max(1, round(c.length * abs(speed)))
        s_in, s_out = (f0, f0 + n) if speed >= 0 else (f0 + 1 - n, f0 + 1)
        if s_in < 0:
            self.notes.add("A clip that starts before the start of its file was left out.")
            return
        d = depth + 1
        self.put(depth, f'<clipitem id="{self.clip_ids[c.id]}">')
        self.put(d, f"<name>{_text(c.name)}</name><enabled>{'FALSE' if c.off else 'TRUE'}</enabled>")
        if not nested and (m := media_frames(c, rate)):
            self.put(d, f"<duration>{m}</duration>")
        self.rate(d, rate)
        self.put(d, f"<start>{c.at}</start><end>{c.end}</end><in>{s_in}</in><out>{s_out}</out>")
        if nested:
            self.sequence(inner, d)
        else:
            self.file(c, d)
        if t.kind == seq.SOUND:
            self.put(d, f"<sourcetrack><mediatype>audio</mediatype><trackindex>{c.stream + 1}</trackindex></sourcetrack>")
        pairs = dict(c.settings)
        if speed != 1:
            self.effect(d, "Time Remap", "timeremap", "motion", "video", [
                "<parameter><parameterid>variablespeed</parameterid><name>variablespeed</name><value>FALSE</value></parameter>",
                ("speed", "speed", float(abs(speed)) * 100, 0, -100000, 100000),
                f"<parameter><parameterid>reverse</parameterid><name>reverse</name><value>{'TRUE' if speed < 0 else 'FALSE'}</value></parameter>"])
        if t.kind == seq.VIDEO:
            body: list = [(ident, label, pairs[name], c.skip, lo, hi)
                          for name, ident, label, lo, hi in (("scale", "scale", "Scale", 0, 1000), ("turn", "rotation", "Rotation", -36000, 36000)) if name in pairs]
            if "x" in pairs or "y" in pairs:
                body.append(self.centre(pairs, c.skip, s.width, s.height))
            if body:
                self.effect(d, "Basic Motion", "basic", "motion", "video", body)
            if "opacity" in pairs:
                self.effect(d, "Opacity", "opacity", "motion", "video", [("opacity", "opacity", pairs["opacity"], c.skip, 0, 100)])
        elif "level" in pairs:
            self.effect(d, "Audio Levels", "audiolevels", "audiolevels", "audio", [("level", "Level", pairs["level"], c.skip, 0, 3.98109, _gain)])
        for g in self.links.get(c.id, []):
            self.put(d, f"<link><linkclipref>{self.clip_ids[g[0]]}</linkclipref><mediatype>{g[1]}</mediatype>"
                        f"<trackindex>{g[2]}</trackindex><clipindex>{g[3]}</clipindex></link>")
        self.put(depth, "</clipitem>")

    def centre(self, pairs: dict, skip: int, w: int, h: int) -> str:
        x, y = pairs.get("x", 0.0), pairs.get("y", 0.0)
        frames = sorted({k.at for v in (x, y) if isinstance(v, tuple) for k in v})
        head = "<parameter><parameterid>center</parameterid><name>Center</name>"
        if not frames:
            return f"{head}<value><horiz>{_num(x / w)}</horiz><vert>{_num(y / h)}</vert></value></parameter>"
        how = {k.at: k.how for v in (y, x) if isinstance(v, tuple) for k in v}
        if isinstance(x, tuple) and isinstance(y, tuple) and [(k.at, k.how) for k in x] != [(k.at, k.how) for k in y]:
            self.notes.add("A centre's across and down keys are written together, at the same frames and with the same easing.")
        body = "".join(f"<keyframe><when>{f - skip}</when><value><horiz>{_num(seq.value_at(x, f) / w)}</horiz><vert>{_num(seq.value_at(y, f) / h)}</vert>"
                       f"</value>{self.how(how[f])}</keyframe>" for f in frames)
        return f"{head}{body}</parameter>"

    def file(self, c: Clip, depth: int) -> None:
        if not c.source:
            return
        if c.source in self.file_ids:
            self.put(depth, f'<file id="{self.file_ids[c.source]}"/>')
            return
        fid = self.file_ids[c.source] = f"file-{len(self.file_ids) + 1}"
        base = os.path.basename(c.source.replace("\\", "/")) or c.source
        self.put(depth, f'<file id="{fid}"><name>{_text(base)}</name><pathurl>{_text(to_url(check_path(c.source), "xml"))}</pathurl></file>')


def _gain(db: float) -> float:
    return 10 ** (db / 20)


def write(project: Project, s: Sequence, notes: Notes) -> str:
    sequence_notes(s, notes, WHERE)
    w = _Writer(project, notes)
    _index(project, s, w, set())
    w.out += ['<?xml version="1.0" encoding="UTF-8"?>', "<!DOCTYPE xmeml>", '<xmeml version="4">']
    w.sequence(s, 1)
    w.out.append("</xmeml>")
    return "\n".join(w.out) + "\n"


def _index(project: Project, s: Sequence, w: _Writer, seen: set[int]) -> None:
    """Gives every clip its xml id, and finds the links and the cut of each clip, in this sequence and those inside it."""
    if s.id in seen:
        return
    seen.add(s.id)
    video = [t for t in s.tracks if t.kind == seq.VIDEO]
    sound = [t for t in s.tracks if t.kind == seq.SOUND]
    where: dict[int, list] = {}
    for kind, group in (("video", video), ("audio", sound)):
        for ti, t in enumerate(group, 1):
            for ci, c in enumerate(t.clips, 1):
                w.clip_ids[c.id] = f"clipitem-{len(w.clip_ids) + 1}"
                w.cut[c.id] = c.end
                if c.group:
                    where.setdefault(c.group, []).append((c.id, kind, ti, ci))
                if c.kind == seq.SEQUENCE and c.source.isdigit() and (inner := project.find(int(c.source))):
                    _index(project, inner, w, seen)
    for members in where.values():
        if len(members) > 1:
            w.links.update({m[0]: members for m in members})
