"""What the readers and writers of the interchange files (exchange.py) have in common: rates, timecode, file URLs, the list
of what could not be carried over, and how a clip of the model looks in the files' terms (a first picture in the source and
a constant speed)."""

from __future__ import annotations

import math
import re
from fractions import Fraction
from urllib.parse import quote, unquote

from . import sequence as seq
from .sequence import Clip, Sequence

NTSC_24, NTSC_30, NTSC_60 = Fraction(24000, 1001), Fraction(30000, 1001), Fraction(60000, 1001)
DROP_RATES = (NTSC_30, NTSC_60)
KNOWN_RATES = (NTSC_24, Fraction(24), Fraction(25), NTSC_30, Fraction(30), Fraction(48), Fraction(50), NTSC_60, Fraction(60))
CARRIED = (seq.FILE, seq.STILL)  # what an EDL or an OpenTimelineIO file can hold of a clip: a file's picture or sound
MAX_PATH = 4096


class Notes(list):
    """Short sentences on what could not be carried over, each once. A reader also says whether the file gave a picture size."""

    sized = False

    def add(self, text: str) -> None:
        if text not in self:
            self.append(text)


# ---- rates

def rate_from_number(x: object) -> Fraction:
    """A rate as a file writes it (24, 23.976, 29.97 or an exact fraction) as the exact rate."""
    if isinstance(x, bool) or not isinstance(x, int | float | Fraction) or not math.isfinite(x) or not 0 < x <= 1000:
        raise ValueError("The frame rate isn't one that can be used.")
    if isinstance(x, int | Fraction):
        return Fraction(x)
    for k in KNOWN_RATES:
        if abs(x - float(k)) < 5e-4:
            return k
    return Fraction(x).limit_denominator(1001)


def timebase(rate: Fraction) -> int:
    """Frames counted a second in timecode: the rate rounded."""
    return max(1, round(rate))


def seconds_to_frames(seconds: Fraction, rate: Fraction) -> int:
    return round(seconds * rate)


def frames_to_seconds(frames: int, rate: Fraction) -> float:
    return float(Fraction(frames) / rate)


# ---- timecode (SMPTE 12M: at 29.97 the numbers 0 and 1 of every minute are skipped, except every tenth minute; at 59.94
# four numbers)

TC_PATTERN = r"\d\d[:;.]\d\d[:;.]\d\d[:;.]\d\d"
_TC = re.compile(r"^(\d\d)[:;.](\d\d)[:;.](\d\d)([:;.])(\d\d)$")


def _drops(rate: Fraction) -> int:
    return 2 if rate == NTSC_30 else 4 if rate == NTSC_60 else 0


def frames_to_tc(n: int, rate: Fraction, drop: bool = False) -> str:
    if n < 0:
        raise ValueError("A time is before the start.")
    if drop and rate not in DROP_RATES:
        raise ValueError("Drop-frame needs 29.97 or 59.94.")
    tb = timebase(rate)
    if drop:
        d = _drops(rate)
        per_min, per_10 = tb * 60 - d, tb * 600 - 9 * d
        tens, rest = divmod(n, per_10)
        n += 9 * d * tens + (d * ((rest - d) // per_min) if rest >= d else 0)
    hh = n // (tb * 3600)
    if hh >= 100:
        raise ValueError("A time is past 99 hours.")
    return f"{hh:02d}:{n // (tb * 60) % 60:02d}:{n // tb % 60:02d}{';' if drop else ':'}{n % tb:02d}"


def tc_to_frames(tc: str, rate: Fraction, drop: bool | None = None) -> int:
    """A timecode as a frame count; `drop` None takes it from the mark before the frames. A drop-frame number that doesn't
    exist is refused."""
    m = _TC.match(tc.strip())
    if not m:
        raise ValueError(f"{tc[:30]!r} is not a timecode.")
    hh, mm, ss, sep, ff = int(m[1]), int(m[2]), int(m[3]), m[4], int(m[5])
    drop = sep in ";." if drop is None else drop
    tb = timebase(rate)
    if mm > 59 or ss > 59 or ff >= tb:
        raise ValueError(f"{tc!r} is not a time at {tb} frames a second.")
    n = tb * 3600 * hh + tb * 60 * mm + tb * ss + ff
    if drop:
        if rate not in DROP_RATES:
            raise ValueError("Drop-frame needs 29.97 or 59.94.")
        d = _drops(rate)
        if ss == 0 and ff < d and mm % 10:
            raise ValueError(f"{tc!r} doesn't exist in drop-frame.")
        minutes = 60 * hh + mm
        n -= d * (minutes - minutes // 10)
    return n


def hour(rate: Fraction, drop: bool) -> int:
    """01:00:00:00, where an edit decision list puts the start of a programme."""
    return tc_to_frames("01:00:00;00" if drop else "01:00:00:00", rate, drop)


# ---- file URLs

_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(?://|/)")


def check_path(p: str) -> str:
    if len(p) > MAX_PATH or any(ord(c) < 32 for c in p):
        raise ValueError("A file name is too long or has an odd character.")
    return p


def to_url(path: str, style: str = "xml") -> str:
    """A file's path as a URL, the way the programs write it: file://localhost/C%3A/dir/a%20b.mov in Final Cut Pro XML, and
    file:///C:/dir/a%20b.mov elsewhere. Windows drive paths, network shares (\\\\host\\share) and plain paths are all kept."""
    p = path.strip()
    if not p:
        return ""
    if p.startswith(("\\\\", "//")):
        host, _, rest = p.replace("\\", "/").lstrip("/").partition("/")
        return f"file://{quote(host)}/{quote(rest, safe='/')}"
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if m:
        rest = quote(m[2].replace("\\", "/"), safe="/")
        return f"file://localhost/{m[1]}%3A/{rest}" if style == "xml" else f"file:///{m[1]}:/{rest}"
    if p.startswith("/"):
        return ("file://localhost" if style == "xml" else "file://") + quote(p, safe="/")
    return quote(p.replace("\\", "/"), safe="/")


def from_url(url: str, quoted: bool = True) -> str:
    """The path in a file URL (a drive path comes back with backslashes, a network share as \\\\host\\share\\...). Anything
    else is taken as a path, with %20 and the like undone when `quoted`."""
    return check_path(_path_of(check_path(url.strip()), quoted))


def _path_of(u: str, quoted: bool) -> str:
    if u[:5].lower() == "file:":
        rest = u[5:]
        host = ""
        if rest.startswith("//"):
            host, slash, rest = rest[2:].partition("/")
            rest = slash + rest
        path, host = unquote(rest), unquote(host)
        m = re.match(r"^/?([A-Za-z])[:|](?:/(.*))?$", path)
        if m and host.lower() in ("", "localhost"):
            return f"{m[1]}:\\" + (m[2] or "").replace("/", "\\")
        if host.lower() not in ("", "localhost"):
            return "\\\\" + host + path.replace("/", "\\")
        return path
    if _SCHEME.match(u):
        return u
    return unquote(u) if quoted else u


# ---- marker colours

COLOURS = {"RED": "#E04040", "GREEN": "#40C060", "BLUE": "#4080E0", "CYAN": "#40C0D0", "MAGENTA": "#D050C0", "YELLOW": "#E0A030",
           "WHITE": "#FFFFFF", "BLACK": "#000000"}


def colour_name(hexa: str) -> str:
    m = re.match(r"^#([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})([0-9A-Fa-f]{2})$", hexa)
    if not m:
        return "YELLOW"
    rgb = [int(x, 16) for x in m.groups()]
    return min(COLOURS, key=lambda n: sum((a - int(COLOURS[n][1 + 2 * i:3 + 2 * i], 16)) ** 2 for i, a in enumerate(rgb)))


# ---- a clip as the files see it

def is_constant(c: Clip) -> bool:
    return not isinstance(c.speed, tuple)


def first_seconds(c: Clip, rate: Fraction) -> Fraction:
    """The second of the source at the clip's first frame."""
    if is_constant(c):
        return Fraction(c.start) + c.skip * Fraction(c.speed) / rate
    return Fraction(c.source_time(c.at, rate)).limit_denominator(1 << 20)


def speed_of(c: Clip, rate: Fraction) -> Fraction:
    """The clip's speed as one number (a speed that changes gives the mean over the clip); below 0: backwards."""
    if is_constant(c):
        return Fraction(c.speed)
    gone = Fraction(c.source_time(c.end, rate)) - Fraction(c.source_time(c.at, rate))
    s = (gone * rate / c.length).limit_denominator(10 ** 6)
    return s if s else Fraction(1)


def speed_from(x: float) -> float:
    """A speed read from a file, rounded to what a person typed and held to what the editor allows."""
    x = round(x, 9)
    return math.copysign(min(max(abs(x), 0.01), 100.0), x or 1.0)


def kept_settings(c: Clip, names: tuple[str, ...]) -> dict[str, seq.Value]:
    return {n: v for n, v in c.settings if n in names}


def lost(c: Clip, notes: Notes, where: str, carried: tuple[str, ...] = ()) -> None:
    """Says what of a clip the file named `where` can't hold: its colour and the like."""
    for n, _ in c.settings:
        if n not in carried:
            s = seq.SETTINGS[n]
            some = any(seq.SETTINGS[x].group == s.group for x in carried)
            notes.add(f'The setting "{s.text}" is not part of {where}.' if some else f"{s.group} settings are not part of {where}.")
    if c.look or c.curves:
        notes.add(f"Colour looks and curves are not part of {where}.")
    if c.blend != "normal":
        notes.add(f"Blend modes are not part of {where}.")
    if c.key:
        notes.add(f"Green screen settings are not part of {where}.")
    if c.mask:
        notes.add(f"Masks are not part of {where}.")


def sequence_notes(s: Sequence, notes: Notes, where: str) -> None:
    if any(t.level or t.pan or t.solo for t in s.tracks):
        notes.add(f"Track levels, pans and solo are not part of {where}.")
    if any(fx.on for t in s.tracks for fx in t.rack):
        notes.add(f"Effects on tracks are not part of {where}.")
    if any(c.kind in (seq.TITLE, seq.COLOUR, seq.ADJUST) for _, c in s.clips()):
        notes.add(f"Titles, colour clips and adjustment layers are not part of {where}.")


def media_frames(c: Clip, rate: Fraction) -> int:
    """How many frames of its file a clip's content reaches (counted from the file's start); 0 when the clip's end is unknown."""
    if not c.total or not is_constant(c):
        return 0
    s = Fraction(c.start)
    return max(0, round(max(s, s + c.total * Fraction(c.speed) / rate) * rate))


def total_from(media: int, first: Fraction, speed: Fraction, length: int) -> int:
    """The content frames a clip has from its first picture on, given where its file ends (0 when that is less than it shows)."""
    if media <= 0:
        return 0
    total = int((media - first) / abs(speed)) if speed > 0 else int(first / abs(speed)) + 1
    return total if total >= length else 0
