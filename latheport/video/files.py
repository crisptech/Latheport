"""A video project on disk: one JSON file (UTF-8, extension .lpvideo) that anyone can read and edit by hand.

    {"format": "latheport-video", "version": 1,
     "active": 4,                          the sequence on show (its id), left out when 0
     "files": ["clips/a.mp4"],             everything brought in, used or not
     "absolute": {"clips/a.mp4": "C:\\\\Films\\\\clips\\\\a.mp4"},
     "sequences": [{"id": 4, "name": ..., "width": ..., "height": ..., "rate": "24000/1001", "sound_rate": ...,
                    "tracks": [{"id": 5, "kind": "video", "name": ..., "hidden": ..., "solo": ..., "locked": ...,
                                "level": ..., "pan": ..., "rack": [{"kind": "reverb", "decay_s": 1.5, ...}],
                                "clips": [{"id": 6, "at": 0, "length": 48, "kind": "file", "source": "clips/a.mp4",
                                           "skip": ..., "start": ..., "speed": ..., "total": ..., "name": ...,
                                           "group": ..., "settings": {"opacity": 50.0, "x": [[0, 0.0], [24, 100.0, "ease"]]},
                                           "blend": ..., "look": ..., "curves": {"rgb": [[0, 0], [1, 1]]},
                                           "key": [r, g, b], "mask": ..., "mask_turned": ..., "data": {...},
                                           "off": ..., "stream": ...}],
                                "joins": [{"left": 6, "right": 7, "before": 12, "after": 12, "kind": ..., "angle": ...,
                                           "soft": ...}]}],
                    "markers": [{"at": 10, "text": ..., "colour": ...}]}]}

- Only what differs from the model's default is written; "id" and a clip's "at" and "length" always are. A missing key
  means the default, an unknown key is ignored.
- A rate is a string: "30" or "24000/1001". A setting (or a clip's "speed") is a number, or a list of keys
  [frame, value] or [frame, value, how], where `how` is "linear" (left out), "hold", "ease", "ease-in", "ease-out" or
  four numbers (a Bezier's handles); frames of keys count content frames, as in the model.
- A file's path is written relative to the project file, with forward slashes, when it is on the same drive, and its
  full path is kept in "absolute". Opening takes the relative one when that file exists, else the full one, so a folder
  with the project and its media can be moved. A file that is missing still opens.
- "curves" and "data" are objects whose order is kept; a list in "data" is read as a tuple.

Everything read is checked: a file that is wrong in any way gives a ValueError with a short sentence and nothing else
happens. Writing is atomic: the new file is made beside the old one and put in its place, so a failure leaves the old
one as it was and no part file behind.
"""

from __future__ import annotations

import itertools
import json
import math
import os
import re
from dataclasses import MISSING, fields
from fractions import Fraction
from pathlib import Path

from ..sound import effects, rack  # noqa: F401 - effects puts its kinds in rack.KINDS
from . import sequence as seq
from .sequence import Clip, Join, Key, Marker, Project, Sequence, Track

FORMAT, VERSION = "latheport-video", 1
EXTENSION = ".lpvideo"
MAX_CLIPS, MAX_TRACKS, MAX_SEQUENCES, MAX_MARKERS, MAX_FILES = 200_000, 2_000, 2_000, 200_000, 200_000
MAX_FRAMES = 10_000_000  # about 92 hours at 30 frames a second
MAX_SPEED_KEY = 1_000_000  # a speed that changes is summed frame by frame, so its keys can't be far out
MAX_KEYS = 10_000
MAX_ID = 10 ** 15
MAX_DEPTH = 16  # sequences inside sequences
MAX_BYTES = 128 << 20
CHANGES = ("", "dissolve", "wipe", "push", "slide", "black", "white", "circle", "clock", "doors")
MASKS = ("", "ellipse", "rectangle")
_RATE = re.compile(r"^(\d{1,9})(?:/(\d{1,9}))?$")
_SEQ_ID = re.compile(r"^\d{1,15}$")


# ---- writing

def _plain(v: object) -> object:
    """A value as JSON holds it."""
    if isinstance(v, Fraction):
        return str(v)
    if isinstance(v, Key):
        return [v.at, v.value] if v.how == seq.LINEAR else [v.at, v.value, _plain(v.how)]
    if isinstance(v, tuple | list):
        return [_plain(x) for x in v]
    return v


def _pairs(v: tuple) -> dict:
    return {n: _plain(x) for n, x in v}


def _dump(o: object, special: dict | None = None) -> dict:
    """The fields of a model object that are not their default, its id first."""
    out = {"id": o.id} if hasattr(o, "id") else {}
    for f in fields(o):
        v = getattr(o, f.name)
        if f.name == "id" or f.name not in ("at", "length") and f.default is not MISSING and v == f.default:
            continue
        out[f.name] = special[f.name](v) if special and f.name in special else _plain(v)
    return out


class _Paths:
    """Paths as the file writes them: relative to the project file where that can be, the full path kept aside."""

    def __init__(self, folder: str, project: Project):
        self.folder, self.absolute = folder, {}
        every = list(project.files)
        for s in project.sequences:
            for _, c in s.clips():
                every += [c.look, c.source if c.kind in (seq.FILE, seq.STILL) else ""]
        self.plain = {p for p in every if p and not os.path.isabs(p)}

    def of(self, p: str) -> str:
        if not p or not os.path.isabs(p):
            return p
        try:
            rel = os.path.relpath(p, self.folder).replace(os.sep, "/")
        except ValueError:  # another drive
            return p
        if rel in self.plain or self.absolute.get(rel, p) != p:
            return p
        self.absolute[rel] = p
        return rel


def _clip_out(c: Clip, paths: _Paths) -> dict:
    special = {"settings": _pairs, "curves": _pairs, "data": _pairs, "look": paths.of}
    if c.kind in (seq.FILE, seq.STILL):
        special["source"] = paths.of
    return _dump(c, special)


def _track_out(t: Track, paths: _Paths) -> dict:
    return _dump(t, {"clips": lambda cs: [_clip_out(c, paths) for c in cs], "joins": lambda js: [_dump(j) for j in js], "rack": rack.to_data})


def to_data(project: Project, folder: str) -> dict:
    """The project as the plain lists and numbers of the file; `folder` is where the file is."""
    paths = _Paths(folder, project)
    sequences = [_dump(s, {"tracks": lambda ts: [_track_out(t, paths) for t in ts], "markers": lambda ms: [_dump(m) for m in ms]})
                 for s in project.sequences]
    out: dict = {"format": FORMAT, "version": VERSION}
    if project.active:
        out["active"] = project.active
    if project.files:
        out["files"] = [paths.of(p) for p in project.files]
    if paths.absolute:
        out["absolute"] = paths.absolute
    out["sequences"] = sequences
    return out


def save(project: Project, path: Path) -> None:
    """Writes the project to `path`, all at once or not at all: what is there stays if anything goes wrong, and a project
    that could not be opened again is not written."""
    path = Path(path)
    folder = os.path.dirname(os.path.abspath(path))
    try:
        text = json.dumps(to_data(project, folder), indent=1, ensure_ascii=False, allow_nan=False)
        data = text.encode("utf-8")
    except (TypeError, AttributeError, RecursionError, ValueError) as e:  # a number that is not one, text that is not text
        raise ValueError("This project has something in it that can't be written.") from e
    from_data(json.loads(text), folder, bump=False)
    write_atomic(path, data)


def write_atomic(path: Path, data: bytes) -> None:
    """Puts a file in place all at once: written and flushed beside it first, then renamed over it."""
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    try:
        with open(part, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


# ---- reading

def _bad(text: str):
    raise ValueError(text)


def _obj(v: object, what: str) -> dict:
    if not isinstance(v, dict):
        _bad(f"{what} is not an object.")
    return v


def _list(v: object, what: str, most: int) -> list:
    if not isinstance(v, list):
        _bad(f"{what} is not a list.")
    if len(v) > most:
        _bad(f"{what} has more than {most} entries.")
    return v


def _int(v: object, what: str, lo: int = 0, hi: int = MAX_FRAMES) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        _bad(f"{what} must be a whole number from {lo} to {hi}.")
    return v


def _num(v: object, what: str, lo: float = -1e9, hi: float = 1e9) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(v) or not lo <= v <= hi:
        _bad(f"{what} must be a number from {lo:g} to {hi:g}.")
    return float(v)


def _str(v: object, what: str, most: int = 1000) -> str:
    if not isinstance(v, str) or len(v) > most or v != v.encode("utf-8", "replace").decode("utf-8"):
        _bad(f"{what} must be text of at most {most} characters.")
    return v


def _bool(v: object, what: str) -> bool:
    if not isinstance(v, bool):
        _bad(f"{what} must be true or false.")
    return v


def _one(v: object, what: str, allowed: tuple[str, ...]) -> str:
    if v not in allowed:
        _bad(f"{what} is not one of {', '.join(repr(a) for a in allowed if a)}.")
    return v


def _rate(v: object) -> Fraction:
    m = _RATE.match(v) if isinstance(v, str) else None
    r = Fraction(int(m[1]), int(m[2] or 1)) if m and int(m[2] or 1) else None
    if r is None or not 1 <= r <= 1000:
        _bad("A rate must be a string like \"30\" or \"24000/1001\", from 1 to 1000.")
    return r


def _how(v: object) -> str | tuple[float, float, float, float]:
    if isinstance(v, str):
        return _one(v, "A key's way on", (seq.LINEAR, seq.HOLD, *seq.EASES))
    if isinstance(v, list) and len(v) == 4:
        return tuple(_num(x, "A Bezier handle", -100, 100) for x in v)
    return _bad("A key's way on must be a name or four numbers.")


def _value(v: object, what: str, lo: float, hi: float, last: int = MAX_FRAMES, speed: bool = False) -> seq.Value:
    """A number or keys, each within the range."""
    def one(x: object) -> float:
        n = _num(x, what, -hi if speed else lo, hi)
        if speed and not 0.01 <= abs(n) <= hi:
            _bad(f"{what} must be 1 % to 10000 %, forwards or backwards.")
        return n
    if not isinstance(v, list):
        return one(v)
    keys: list[Key] = []
    for k in _list(v, what, MAX_KEYS):
        k = _list(k, "A key", 3)
        if len(k) < 2:
            _bad("A key needs a frame and a value.")
        at = _int(k[0], "A key's frame", -last, last)
        if keys and at <= keys[-1].at:
            _bad("Keys must go in order, one to a frame.")
        keys.append(Key(at, one(k[1]), _how(k[2]) if len(k) == 3 else seq.LINEAR))
    if not keys:
        _bad(f"{what} has no keys.")
    return tuple(keys)


class _Count:
    def __init__(self) -> None:
        self.clips = self.tracks = self.markers = 0

    def add(self, what: str, n: int, most: int) -> None:
        setattr(self, what, getattr(self, what) + n)
        if getattr(self, what) > most:
            _bad(f"A project can have at most {most} {what}.")


def _path(v: object, what: str, absolute: dict[str, str], folder: str) -> str:
    s = _str(v, what, 4096)
    if any(ord(c) < 32 for c in s):
        _bad(f"{what} has an odd character.")
    full = absolute.get(s)
    if full is None:
        return s
    near = os.path.normpath(os.path.join(folder, s))
    if os.path.isfile(near):
        return full if os.path.normcase(os.path.normpath(full)) == os.path.normcase(near) else near
    return full


def _data(v: object, depth: int = 0) -> object:
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return _int(v, "A title's number", -MAX_ID, MAX_ID)
    if isinstance(v, float):
        return _num(v, "A title's number", -1e12, 1e12)
    if isinstance(v, str):
        return _str(v, "A title's text", 1_000_000)
    if isinstance(v, list) and depth < 4:
        return tuple(_data(x, depth + 1) for x in _list(v, "A list in a title", 10_000))
    return _bad("A clip's data holds something that isn't text, a number or a short list.")


def _clip_in(d: object, n: _Count, absolute: dict[str, str], folder: str) -> Clip:
    d = _obj(d, "A clip")
    n.add("clips", 1, MAX_CLIPS)
    kw: dict = {"id": _int(d.get("id"), "A clip's id", 0, MAX_ID), "at": _int(d.get("at"), "A clip's place"),
                "length": _int(d.get("length"), "A clip's length", 1)}
    kind = kw["kind"] = _one(d.get("kind", seq.FILE), "A clip's kind", seq.KINDS)
    if kind == seq.SEQUENCE and "source" not in d:
        _bad("A clip of a sequence has to say which.")
    if "source" in d:
        if kind in (seq.FILE, seq.STILL):
            kw["source"] = _path(d["source"], "A clip's file", absolute, folder)
        elif kind == seq.SEQUENCE:
            kw["source"] = _str(d["source"], "A clip's sequence")
            if not _SEQ_ID.match(kw["source"]):
                _bad("A clip's sequence must be a sequence's number.")
        else:
            kw["source"] = _str(d["source"], "A clip's source")
    for name, lo, hi in (("skip", 0, MAX_FRAMES), ("total", 0, MAX_FRAMES), ("group", 0, MAX_ID), ("stream", 0, 1000)):
        if name in d:
            kw[name] = _int(d[name], f"A clip's {name}", lo, hi)
    if "start" in d:
        kw["start"] = _num(d["start"], "A clip's start")
    if "speed" in d:
        kw["speed"] = _value(d["speed"], "A clip's speed", -100, 100, MAX_SPEED_KEY, speed=True)
    for name in ("name", "blend"):
        if name in d:
            kw[name] = _str(d[name], f"A clip's {name}")
    if "look" in d:
        kw["look"] = _path(d["look"], "A clip's look", absolute, folder)
    for name in ("mask_turned", "off"):
        if name in d:
            kw[name] = _bool(d[name], f"A clip's {name}")
    if "mask" in d:
        kw["mask"] = _one(d["mask"], "A clip's mask", MASKS)
    if d.get("key") is not None:
        k = _list(d["key"], "A clip's key colour", 3)
        if len(k) != 3:
            _bad("A clip's key colour needs three numbers.")
        kw["key"] = tuple(_num(x, "A key colour", -1000, 1000) for x in k)
    if "settings" in d:
        s = _obj(d["settings"], "A clip's settings")
        for name in s:
            if name not in seq.SETTINGS:
                _bad(f"There is no setting called {name[:40]!r}.")
        kw["settings"] = tuple((name, _value(v, f"The setting {name}", seq.SETTINGS[name].low, seq.SETTINGS[name].high))
                               for name, v in s.items())
    if "curves" in d:
        c = _obj(d["curves"], "A clip's curves")
        if len(c) > 20:
            _bad("A clip has too many curves.")
        kw["curves"] = tuple((_str(name, "A curve's name", 40),
                              tuple(tuple(_num(x, "A curve's point", 0, 1) for x in _pair(p)) for p in _list(pts, "A curve", 1000)))
                             for name, pts in c.items())
    if "data" in d:
        c = _obj(d["data"], "A clip's data")
        if len(c) > 200:
            _bad("A clip has too much data.")
        kw["data"] = tuple((_str(name, "A data name", 100), _data(v)) for name, v in c.items())
    return Clip(**kw)


def _pair(p: object) -> list:
    if not isinstance(p, list) or len(p) != 2:
        _bad("A curve's point needs two numbers.")
    return p


def _join_in(d: object, ids: set[int]) -> Join:
    d = _obj(d, "A transition")
    kw: dict = {"left": _int(d.get("left"), "A transition's clip", 0, MAX_ID), "right": _int(d.get("right"), "A transition's clip", 0, MAX_ID),
                "before": _int(d.get("before"), "A transition's length"), "after": _int(d.get("after"), "A transition's length")}
    if kw["left"] not in ids or kw["right"] not in ids or kw["left"] == kw["right"]:
        _bad("A transition is over clips that aren't on its track.")
    if kw["before"] + kw["after"] < 1:
        _bad("A transition has no length.")
    if "kind" in d:
        kw["kind"] = _one(d["kind"], "A transition's kind", CHANGES)
    for name in ("angle", "soft"):
        if name in d:
            kw[name] = _num(d[name], f"A transition's {name}", -36000, 36000)
    return Join(**kw)


def _track_in(d: object, n: _Count, absolute: dict[str, str], folder: str) -> Track:
    d = _obj(d, "A track")
    n.add("tracks", 1, MAX_TRACKS)
    kw: dict = {"id": _int(d.get("id"), "A track's id", 0, MAX_ID)}
    if "kind" in d:
        kw["kind"] = _one(d["kind"], "A track's kind", (seq.VIDEO, seq.SOUND))
    if "name" in d:
        kw["name"] = _str(d["name"], "A track's name")
    for name in ("hidden", "solo", "locked"):
        if name in d:
            kw[name] = _bool(d[name], f"A track's {name}")
    for name, s in (("level", seq.SETTINGS["level"]), ("pan", seq.SETTINGS["pan"])):
        if name in d:
            kw[name] = _num(d[name], f"A track's {name}", s.low, s.high)
    if "rack" in d:
        try:
            kw["rack"] = rack.from_data([dict(_obj(x, "An effect")) for x in _list(d["rack"], "A track's effects", rack.MOST)])
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError("A track's effects aren't what Latheport knows.") from e
    clips = tuple(_clip_in(c, n, absolute, folder) for c in _list(d.get("clips", []), "A track's clips", MAX_CLIPS))
    for a, b in itertools.pairwise(clips):
        if b.at < a.end:
            _bad("Two clips on a track overlap or are out of order.")
    kw["clips"] = clips
    ids = {c.id for c in clips}
    if len(ids) != len(clips):
        _bad("Two clips on a track have the same number.")
    kw["joins"] = tuple(_join_in(j, ids) for j in _list(d.get("joins", []), "A track's transitions", MAX_CLIPS))
    return Track(**kw)


def _sequence_in(d: object, n: _Count, absolute: dict[str, str], folder: str) -> Sequence:
    d = _obj(d, "A sequence")
    kw: dict = {"id": _int(d.get("id"), "A sequence's id", 0, MAX_ID)}
    if "name" in d:
        kw["name"] = _str(d["name"], "A sequence's name")
    for name in ("width", "height"):
        if name in d:
            kw[name] = _int(d[name], f"A sequence's {name}", 1, 32768)
    if "sound_rate" in d:
        kw["sound_rate"] = _int(d["sound_rate"], "A sequence's sound rate", 1000, 768000)
    if "rate" in d:
        kw["rate"] = _rate(d["rate"])
    kw["tracks"] = tuple(_track_in(t, n, absolute, folder) for t in _list(d.get("tracks", []), "A sequence's tracks", MAX_TRACKS))
    markers = _list(d.get("markers", []), "A sequence's markers", MAX_MARKERS)
    n.add("markers", len(markers), MAX_MARKERS)
    kw["markers"] = tuple(_marker_in(m) for m in markers)
    s = Sequence(**kw)
    if len({t.id for t in s.tracks}) != len(s.tracks) or len({c.id for _, c in s.clips()}) != _n_clips(s):
        _bad("Two tracks or two clips in a sequence have the same number.")
    return s


def _n_clips(s: Sequence) -> int:
    return sum(len(t.clips) for t in s.tracks)


def _marker_in(d: object) -> Marker:
    d = _obj(d, "A marker")
    kw: dict = {"at": _int(d.get("at"), "A marker's place")}
    for name in ("text", "colour"):
        if name in d:
            kw[name] = _str(d[name], f"A marker's {name}", 10_000 if name == "text" else 64)
    return Marker(**kw)


def _check_nesting(p: Project) -> None:
    """No sequence holds itself, however many sequences between, and none is nested too deep."""
    inner = {s.id: sorted({int(c.source) for _, c in s.clips() if c.kind == seq.SEQUENCE}) for s in p.sequences}
    height: dict[int, int] = {}

    def walk(sid: int, above: tuple[int, ...]) -> int:
        if sid in above:
            _bad("A sequence is inside itself.")
        if len(above) > MAX_DEPTH:
            _bad(f"Sequences are nested more than {MAX_DEPTH} deep.")
        if sid not in height:
            height[sid] = 1 + max((walk(x, (*above, sid)) for x in inner.get(sid, ())), default=0)
        return height[sid]

    for sid in inner:
        walk(sid, ())


def from_data(data: object, folder: str, bump: bool = True) -> Project:
    """The project in a loaded JSON value; `folder` is where the file is (for the relative paths)."""
    data = _obj(data, "The file")
    if data.get("format") != FORMAT or isinstance(data.get("version"), bool) or not isinstance(data.get("version"), int):
        _bad("This is not a Latheport video project.")
    if data["version"] > VERSION:
        _bad("This project was made by a newer Latheport.")
    if data["version"] < 1:
        _bad("This is not a Latheport video project.")
    absolute = _obj(data.get("absolute", {}), "The list of full paths")
    if len(absolute) > MAX_FILES:
        _bad("Too many files.")
    absolute = {_str(k, "A path", 4096): _str(v, "A path", 4096) for k, v in absolute.items()}
    n = _Count()
    sequences = tuple(_sequence_in(s, n, absolute, folder) for s in _list(data.get("sequences", []), "The sequences", MAX_SEQUENCES))
    if len({s.id for s in sequences}) != len(sequences):
        _bad("Two sequences have the same number.")
    files = tuple(_path(f, "A file", absolute, folder) for f in _list(data.get("files", []), "The files", MAX_FILES))
    p = Project(sequences, _int(data.get("active", 0), "The active sequence", 0, MAX_ID), files)
    _check_nesting(p)
    if bump:
        top = max([p.active, *(s.id for s in sequences), *(t.id for s in sequences for t in s.tracks),
                   *(c.id for s in sequences for _, c in s.clips()), *(c.group for s in sequences for _, c in s.clips())])
        seq.ids_after(top)
    return p


def _no_constants(name: str):
    raise ValueError(f"{name} is not a number")


def load(path: Path) -> Project:
    """Opens a project file. Raises ValueError, in a short sentence, when it is wrong in any way (OSError when it can't
    be read at all); the ids the project holds are not given out again."""
    path = Path(path)
    if path.stat().st_size > MAX_BYTES:
        _bad("This project file is too big.")
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8-sig"), parse_constant=_no_constants)
    except (ValueError, RecursionError) as e:  # a bad byte, a bad bracket, NaN, a number of too many digits, nesting too deep
        raise ValueError("This is not a Latheport video project.") from e
    try:
        return from_data(data, os.path.dirname(os.path.abspath(path)))
    except RecursionError as e:
        raise ValueError("This project is nested too deeply.") from e
