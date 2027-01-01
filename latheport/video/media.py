"""What a file is to the video editor: its pictures' size and rate, its sound tracks, how long it is."""

from __future__ import annotations

from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

from . import sequence as seq

USUAL = (Fraction(24000, 1001), Fraction(24), Fraction(25), Fraction(30000, 1001), Fraction(30), Fraction(48), Fraction(50), Fraction(60000, 1001),
         Fraction(60), Fraction(100), Fraction(120000, 1001), Fraction(120))
STILL_SECONDS = 5


@dataclass(frozen=True)
class About:
    path: str
    kind: str  # seq.FILE or seq.STILL
    seconds: float = 0.0
    width: int = 0  # as it is shown; 0: no pictures
    height: int = 0
    rate: Fraction = Fraction(0)
    sounds: tuple[tuple[int, str], ...] = ()  # (track id, what it is)
    slow: bool = False  # a jump in it takes long: its pictures come through FFmpeg, or are ProRes above HD

    def total(self, rate: Fraction) -> int:
        """Frames of a sequence it lasts (0: as long as one likes)."""
        return 0 if self.kind == seq.STILL else max(1, int(Fraction(self.seconds) * rate + Fraction(1, 20)))


def usual_rate(fps: float) -> Fraction:
    """The rate meant by a measured one: the nearest usual one within four ten-thousandths, else itself."""
    near = min(USUAL, key=lambda r: abs(float(r) - fps))
    return near if abs(float(near) - fps) < fps * 4e-4 else Fraction(fps).limit_denominator(1001)


def about(path: str) -> About:
    """ValueError, in words, for a file the editor can't use."""
    import reelport

    from .. import engines
    engines.to_reelport()
    name = Path(path).name
    if not Path(path).is_file():
        raise ValueError(f"{name} isn't there.")
    try:
        j = reelport.probe(path)
    except reelport.ReelportError:
        j = {"tracks": []}
    video = next((t for t in j["tracks"] if t["kind"] == "video" and t["playable"]), None)
    sounds = [t for t in j["tracks"] if t["kind"] == "sound" and t["playable"]]
    if video and video["ffmpeg"] and not sounds and j["duration"] * (video["fps"] or 25) < 1.5:
        video = None  # FFmpeg calls a picture a video of one frame
    if video or sounds:
        said = tuple((t["id"], "  ".join(x for x in (t["codec"], f"{t['channels']} ch", t["language"] if t["language"] != "und" else "", t["name"]) if x))
                     for t in sounds)
        out = About(path, seq.FILE, float(j["duration"]), sounds=said)
        if video:
            out = replace(out, width=video["display_width"], height=video["display_height"], rate=usual_rate(video["fps"] or 25.0), slow=bool(video["ffmpeg"]) or video["codec"] == "ProRes" and video["width"] * video["height"] > 1920 * 1200)
        return out
    if any(t["kind"] in ("video", "sound") for t in j["tracks"]) and not engines.find("ffmpeg"):
        raise ValueError(f"{name} needs FFmpeg, which isn't installed.")
    from .picture import still
    try:
        x = still(path)
    except Exception as e:
        raise ValueError(f"{name} isn't a video, sound or picture that can be read.") from e
    return About(path, seq.STILL, 0.0, x.shape[1], x.shape[0])


def clips(a: About, s: seq.Sequence, at: int) -> tuple[list[seq.Clip], list[seq.Clip]]:
    """A file as clips at a frame of the sequence: (its picture, its first sound), in one group."""
    n = a.total(s.rate) or round(STILL_SECONDS * s.rate)
    c = seq.Clip(at, n, a.kind, a.path, total=a.total(s.rate), name=Path(a.path).name, group=seq.new_id())
    return [c] if a.width else [], [replace(c, id=seq.new_id())] if a.sounds else []


def fitting(a: About) -> dict:
    """The size and rate of a sequence made for a file."""
    out: dict = {"width": a.width + a.width % 2, "height": a.height + a.height % 2} if a.width else {}
    if a.rate:
        out["rate"] = a.rate
    return out
