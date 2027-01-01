"""What a sequence looks like at a frame, drawn on reelport's stage: the same for the window, stills and export.

A `Painter` holds the stage and everything on it: videos, opened when a clip needs them and kept for the next one that
shows the same file (a cut in a file just goes on), stills, titles, colour tables and masks. `draw(project, sequence, frame)`
works out the layers and draws them. Two clips in a transition and nested sequences are drawn on canvases of their own first;
an adjustment clip draws what is below it again through its colours. `prepare` brings the next clips to their first picture a
little at a time, so a cut costs no more than any other frame."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from .. import engines
from . import grade, motion
from . import sequence as seq
from . import titles as title

FILES_OPEN = 16  # decoders kept at most beyond those in the picture
TABLES, STILLS = 64, 48
CLEAR = (0.0, 0.0, 0.0, 0.0)
BLACK = (0.0, 0.0, 0.0, 1.0)
WEAK = 0.05  # a colour this near to grey is no screen's: what is taken out is measured as from one this strong


@dataclass
class _Open:
    number: int
    path: str
    info: Any
    last: float = -1.0  # the source's second it showed last
    used: int = 0
    cued: float | None = None
    copied: bool = False  # a smaller copy stands in for the file


def whole(w: float, h: float) -> tuple[float, ...]:
    """The place of a picture that fills w x h."""
    return (1 / w, 0.0, 0.0, 0.0, 1 / h, 0.0, 0.0, 0.0, 1.0)


def place(c: seq.Clip, frame: float, size: tuple[float, float], s: seq.Sequence, turned: int = 0) -> np.ndarray:
    """From a clip's picture (0 to 1, as it is shown, before any turn the file asks for is done) to the sequence's pixels:
    a 3 x 3 matrix. At 100 % a picture is as large as fits into the frame."""
    w, h = size
    fit = min(s.width / w, s.height / h)
    w, h = w * fit, h * fit
    ax, ay = c.value("anchor_x", frame) / 100, c.value("anchor_y", frame) / 100
    k = c.value("scale", frame) / 100
    sx, sy = k * c.value("stretch", frame) / 100, k
    a = math.radians(c.value("turn", frame))
    co, si = math.cos(a), math.sin(a)
    px = s.width / 2 + c.value("x", frame) + (ax - 0.5) * w
    py = s.height / 2 + c.value("y", frame) + (ay - 0.5) * h
    m = np.array([[co * sx * w, -si * sy * h, 0.0], [si * sx * w, co * sy * h, 0.0], [0.0, 0.0, 1.0]])
    m[0, 2] = px - m[0, 0] * ax - m[0, 1] * ay
    m[1, 2] = py - m[1, 0] * ax - m[1, 1] * ay
    return m @ _TURNS[turned % 360]


# from the stored picture's 0 to 1 to the one that is shown, turned counter-clockwise
_TURNS = {0: np.eye(3), 90: np.array([[0.0, 1, 0], [-1, 0, 1], [0, 0, 1]]), 180: np.array([[-1.0, 0, 1], [0, -1, 1], [0, 0, 1]]),
          270: np.array([[0.0, -1, 1], [1, 0, 0], [0, 0, 1]])}


def mask_shape(kind: str, soft: float, side: int = 512) -> np.ndarray:
    """A mask's picture: its alpha is 1 inside and falls off over `soft` (0 to 1 of its radius) towards its edge."""
    g = (np.arange(side) + 0.5) / side * 2 - 1
    x, y = np.meshgrid(np.abs(g), np.abs(g))
    far = np.hypot(x, y) if kind == "ellipse" else np.maximum(x, y)
    edge = max(soft, 2.0 / side)
    k = np.clip((1.0 - far) / edge, 0.0, 1.0)
    a = np.zeros((side, side, 4), np.uint8)
    a[:] = np.rint(255 * k * k * (3 - 2 * k))[..., None]
    return a


def _hue(c: np.ndarray) -> np.ndarray:
    """Brightness, Cb and Cr (BT.709) of colours from 0 to 1."""
    y = c @ np.array([0.2126, 0.7152, 0.0722])
    return np.stack([y, (c[..., 2] - y) / 1.8556, (c[..., 0] - y) / 1.5748], -1)


def screen_colour(pixels: np.ndarray, picked: tuple[float, float, float]) -> tuple[float, float, float]:
    """The mean of all in a picture (rows x columns x 3, 0 to 1) that is much like the colour clicked on: a green screen is
    never lit evenly, and the spot under the pointer may be its darkest."""
    step = max(1, int(math.sqrt(pixels.shape[0] * pixels.shape[1] / 40000)))
    c, v = pixels[::step, ::step].reshape(-1, 3), np.array(picked, float)
    hues = _hue(c)[:, 1:]
    for _ in range(30):
        at = _hue(v)[1:]
        strong = math.hypot(*at)
        alike = np.hypot(*(hues - at).T) < 0.35 * strong
        if strong < WEAK or not alike.any():
            break
        was, v = v, c[alike].mean(0)
        if np.abs(v - was).max() < 1e-4:
            break
    return float(v[0]), float(v[1]), float(v[2])


def _inverse(m: np.ndarray, k: float) -> tuple[float, ...]:
    """The stage's pixels, k for one of the sequence's, to the picture."""
    if abs(np.linalg.det(m)) < 1e-9:
        return (0.0, 0.0, -9.0, 0.0, 0.0, -9.0, 0.0, 0.0, 1.0)  # too small to see
    return tuple((np.linalg.inv(m) @ np.diag([1 / k, 1 / k, 1.0])).ravel())


class Painter:
    def __init__(self, stage: Any, load_still: Callable[[str], np.ndarray] | None = None):
        engines.to_reelport()
        self.stage = stage
        self.load_still = load_still or still
        self.swap: Callable[[str], str] = lambda path: path  # what is opened for a file: itself, or a smaller copy
        self.open: list[_Open] = []
        self.broken: dict[str, str] = {}  # files that couldn't be opened, and why
        self._tables: dict[tuple, int] = {}
        self._stills: dict[tuple, tuple[int, tuple[int, int]]] = {}
        self._canvases: dict[tuple[int, int], list[int]] = {}
        self._busy: list[tuple[tuple[int, int], int]] = []
        self._turn = 0
        self.scale = 1.0

    # ---- what is kept on the stage

    def _kept(self, box: dict, key: tuple, most: int, make: Callable[[], Any]) -> Any:
        got = box.pop(key, None)
        if got is None:
            got = make()
            while len(box) >= most:
                old = box.pop(next(iter(box)))
                self.stage.drop(old[0] if isinstance(old, tuple) else old)
        box[key] = got  # the newest last
        return got

    def forget(self, path: str) -> None:
        """A file changed: whatever was made from it is made again."""
        for o in [o for o in self.open if o.path == path]:
            self._close(o)
        for key in [k for k in self._stills if k[1] == path]:
            self.stage.drop(self._stills.pop(key)[0])
        self.broken.pop(path, None)

    def _close(self, o: _Open) -> None:
        self.open.remove(o)
        self.stage.drop(o.number)

    def info(self, path: str) -> Any:
        """reelport's ClipInfo of a video, or None when it can't be opened."""
        o = next((o for o in self.open if o.path == path), None) or self._open(path)
        return o.info if o else None

    def _open(self, path: str) -> _Open | None:
        if path in self.broken:
            return None
        n = None
        for what in dict.fromkeys((self.swap(path), path)):
            try:
                n = self.stage.clip(what)
                break
            except Exception as e:  # noqa: BLE001 - whatever is wrong with a file, the others still show
                why = str(e)
        if n is None:
            self.broken[path] = why
            return None
        o = _Open(n, path, self.stage.info(n), copied=what != path)
        self.open.append(o)
        return o

    def _video(self, path: str, t: float) -> _Open | None:
        """A decoder for the file that isn't in use in this picture: the one that gets to `t` soonest."""
        free = [o for o in self.open if o.path == path and o.used != self._turn]
        near = [o for o in free if o.cued == t or (o.cued is None and -1e-6 <= t - o.last < 1.0)]
        if near:
            return min(near, key=lambda o: (o.cued != t, t - o.last))
        idle = [o for o in free if o.cued is None]
        if idle:
            return max(idle, key=lambda o: o.used)
        o = self._open(path)
        if o and len(self.open) > FILES_OPEN:
            spare = [x for x in self.open if x.used < self._turn - 1 and x is not o and x.cued is None]
            if spare:
                self._close(min(spare, key=lambda x: x.used))
        return o

    def _table(self, c: seq.Clip, frame: float) -> int:
        values = {n: c.value(n, frame) for n, _ in c.settings if n in grade.NAMES}
        only, show = c.get("only"), bool(c.get("only_show"))
        if not grade.wanted(values, c.look, c.curves) and not (only and show):
            return 0
        if only:
            values |= {n: c.value(n, frame) for n in grade.RANGE}
        key = (tuple(sorted((n, round(v, 4)) for n, v in values.items())), c.look and (c.look, grade.stamp(c.look)), c.curves, only, show)

        def make() -> int:
            try:
                return self.stage.table(grade.table(values, c.look, c.curves, only, show))
            except (OSError, ValueError) as e:
                self.broken[c.look] = str(e)
                return self.stage.table(grade.table(values, "", c.curves, only, show))
        return self._kept(self._tables, key, TABLES, make)

    def _picture(self, c: seq.Clip, size: tuple[int, int]) -> tuple[int, tuple[int, int]] | None:
        """A still's or title's number on the stage and its size."""
        if c.kind == seq.TITLE:
            note = str(c.get("title", "[]"))
            return self._kept(self._stills, (c.kind, note, size), STILLS, lambda: (self.stage.still(title.picture(note, *size)), size))
        if c.source in self.broken:
            return None

        def make() -> tuple[int, tuple[int, int]]:
            a = self.load_still(c.source)
            return self.stage.still(a), (a.shape[1], a.shape[0])
        try:
            return self._kept(self._stills, (c.kind, c.source, grade.stamp(c.source)), STILLS, make)
        except Exception as e:  # noqa: BLE001 - a picture that can't be read leaves a hole, not a dead window
            self.broken[c.source] = str(e)
            return None

    def _canvas(self, w: int, h: int) -> int:
        free = self._canvases.setdefault((w, h), [])
        n = free.pop() if free else self.stage.canvas(w, h)
        self._busy.append(((w, h), n))
        return n

    # ---- drawing

    def draw(self, p: seq.Project, s: seq.Sequence, frame: int, scale: float = 1.0) -> None:
        """Draws the sequence at a frame on the stage, `scale` times its size (the stage is made that large)."""
        size = max(1, round(s.width * scale)), max(1, round(s.height * scale))
        if self.stage.size != size:
            self.stage.resize(*size)
        if scale != self.scale:
            self._drop_canvases()
            self.scale = scale
        self._turn += 1
        self._sequence(p, s, frame, 0, size, BLACK, ())
        for at, n in self._busy:
            self._canvases[at].append(n)
        self._busy.clear()

    def lines(self, lines: tuple, k: float) -> None:
        """Draws straight lines over the picture: ((x0, y0), (x1, y1), width, colour) in the sequence's pixels."""
        from reelport.stage import Layer
        out = []
        for (x0, y0), (x1, y1), wide, colour in lines:
            far = math.hypot(x1 - x0, y1 - y0)
            if far > 0 and wide > 0:
                nx, ny = -(y1 - y0) / far * wide, (x1 - x0) / far * wide
                m = np.array([[x1 - x0, nx, x0 - nx / 2], [y1 - y0, ny, y0 - ny / 2], [0.0, 0.0, 1.0]])
                out.append(Layer(colour=colour, place=_inverse(m, k)))
        self.stage.draw(out, None)

    def _drop_canvases(self) -> None:
        for free in self._canvases.values():
            for n in free:
                self.stage.drop(n)
        self._canvases.clear()

    def _sequence(self, p: seq.Project, s: seq.Sequence, frame: int, into: int, size: tuple[int, int], back: tuple | None,
                  inside: tuple[int, ...]) -> None:
        from reelport.stage import ITSELF, Layer
        k = size[0] / s.width
        layers: list[Any] = []
        tracks = [t for t in s.tracks if t.kind == seq.VIDEO]
        solo = any(t.solo for t in tracks)
        for t in tracks:
            if t.hidden or solo and not t.solo:
                continue
            j = t.join_at(frame)
            if j:
                join, a, b, far = j
                both = []
                for c in (a, b):
                    n = self._canvas(*size)
                    x = None if c.off else self._layer(p, s, replace(c, blend="normal"), frame, k, size, inside)
                    self.stage.draw([x] if x else [], CLEAR, n)
                    both.append(n)
                layers.append(Layer(both[0], place=whole(*size), second=both[1], change=join.kind, far=far, change_soft=join.soft,
                                    angle=math.radians(join.angle)))
                continue
            c = t.at(frame)
            if c is None or c.off:
                continue
            if c.kind == seq.ADJUST:
                table = self._table(c, frame)
                if table or c.blend != "normal":
                    self.stage.draw(layers, back, into)  # everything below, then that again through the colours
                    below = into
                    if into == 0:
                        below = self._canvas(*size)
                        self.stage.draw([Layer(ITSELF, place=whole(*size))], CLEAR, below)
                    else:
                        copy = self._canvas(*size)
                        self.stage.draw([Layer(into, place=whole(*size))], CLEAR, copy)
                        below = copy
                    x = Layer(below, place=whole(*size), table=table, opacity=c.value("opacity", frame) / 100, blend=c.blend)
                    layers, back = [self._masked(x, c, frame, np.diag([s.width, s.height, 1.0]), k)], None
                continue
            x = self._layer(p, s, c, frame, k, size, inside)
            if x:
                layers.append(x)
        self.stage.draw(layers, back, into)

    def _layer(self, p: seq.Project, s: seq.Sequence, c: seq.Clip, frame: int, k: float, size: tuple[int, int], inside: tuple[int, ...]) -> Any:
        """A clip as a layer of the stage; None when there is nothing to show."""
        from reelport.stage import Layer
        opacity = c.value("opacity", frame) / 100
        if opacity <= 0:
            return None
        x = Layer(opacity=opacity, blend=c.blend)
        noise = c.value("clean", frame) / 1000 if c.kind in (seq.FILE, seq.STILL) else 0.0
        if noise > 0:
            x.clean = noise
        turned, shown = 0, (float(s.width), float(s.height))
        if c.kind == seq.FILE:
            t = c.source_time(frame, s.rate)
            o = self._video(c.source, t)
            if o is None:
                return None
            o.used, o.last, o.cued = self._turn, t, None
            x.what, x.time = o.number, t
            if o.copied and noise > 0:
                x.clean = noise / 2  # half as large, its noise is about half as strong
            turned = o.info.rotation % 360
            shown = o.info.width * o.info.pixel, float(o.info.height)
            if turned % 180:
                shown = shown[1], shown[0]
        elif c.kind == seq.COLOUR:
            x.colour = (*(float(v) for v in c.get("colour", (0.0, 0.0, 0.0))), 1.0)
        elif c.kind == seq.SEQUENCE:
            inner = p.find(int(c.source))
            if inner is None or inner.id in inside or inner.id == s.id:
                return None
            q = k * min(s.width / inner.width, s.height / inner.height)
            n = self._canvas(max(1, round(inner.width * q)), max(1, round(inner.height * q)))
            t = math.floor(c.source_time(frame, s.rate) * float(inner.rate) + 1e-6)
            self._sequence(p, seq.camera(inner, c.get("camera")), t, n, (max(1, round(inner.width * q)), max(1, round(inner.height * q))), CLEAR, (*inside, s.id))
            x.what, shown = n, (float(inner.width), float(inner.height))
        else:
            got = self._picture(c, size)
            if got is None:
                return None
            x.what = got[0]
            if c.kind == seq.STILL:
                shown = float(got[1][0]), float(got[1][1])
        m = place(c, frame, shown, s)
        if c.kind == seq.FILE and (note := c.get("steady")) and (much := c.value("steady", frame)) > 0:
            m = m @ self._steady(note, much, c, frame, s, shown[0] / shown[1])
        x.place = _inverse(m @ _TURNS[turned], k)
        crop = [c.value(n, frame) / 100 for n in ("left", "top", "right", "bottom")]
        if any(crop):
            a = np.linalg.inv(_TURNS[turned]) @ np.array([[crop[0], 1 - crop[2]], [crop[1], 1 - crop[3]], [1.0, 1.0]])
            if crop[0] + crop[2] >= 1 or crop[1] + crop[3] >= 1:
                return None
            x.crop = (min(a[0]), min(a[1]), max(a[0]), max(a[1]))
        x.soft = c.value("soft", frame) * k
        x.table = self._table(c, frame)
        if c.key:
            x.key_light, cb, cr = (float(v) for v in _hue(np.array(c.key)))
            strong = max(math.hypot(cb, cr), WEAK)
            near, far = (c.value(n, frame) / 100 * strong for n in ("key_near", "key_far"))
            x.key = (cb, cr, near, max(far, near + 1e-3))
            x.spill = c.value("key_spill", frame) / 100
        return self._masked(x, c, frame, m, k)

    def _steady(self, note: str, much: float, c: seq.Clip, frame: int, s: seq.Sequence, aspect: float) -> np.ndarray:
        a, b = sorted((c.source_time(c.at, s.rate), c.source_time(c.end, s.rate)))
        try:
            return motion.steadying(note, much, aspect, c.source_time(frame, s.rate), a, b)
        except ValueError as e:
            self.broken[c.source] = str(e)
            return np.eye(3)

    def _masked(self, x: Any, c: seq.Clip, frame: int, m: np.ndarray, k: float) -> Any:
        """The layer with the clip's mask, which lies on its picture and moves with it."""
        if not c.mask:
            return x
        v = [c.value(f"mask_{n}", frame) / (1 if n == "turn" else 100) for n in ("x", "y", "w", "h", "turn", "soft")]
        soft = round(v[5], 3)
        n = self._kept(self._stills, ("mask", c.mask, soft), STILLS, lambda: (self.stage.still(mask_shape(c.mask, soft)), (512, 512)))[0]
        # the turn is in the picture's own shape, so a circle stays one
        w, h = math.hypot(m[0, 0], m[1, 0]), math.hypot(m[0, 1], m[1, 1])
        a = math.radians(v[4])
        co, si = math.cos(a), math.sin(a)
        shape = np.diag([1 / max(w, 1e-9), 1 / max(h, 1e-9), 1.0]) @ np.array([[co, -si, 0], [si, co, 0], [0, 0, 1.0]]) @ np.diag([v[2] * w, v[3] * h, 1.0])
        shape[0, 2], shape[1, 2] = 0, 0
        to = np.array([[1, 0, v[0]], [0, 1, v[1]], [0, 0, 1.0]]) @ shape @ np.array([[1, 0, -0.5], [0, 1, -0.5], [0, 0, 1.0]])
        x.mask, x.mask_turned = n, c.mask_turned
        x.mask_place = _inverse(m @ to, k)
        return x

    # ---- ahead of the play head

    def prepare(self, p: seq.Project, s: seq.Sequence, frame: int, ahead: float = 4.0, most: int = 2) -> bool:
        """Brings the videos that start within `ahead` seconds nearer to their first picture, by at most `most` decoded
        pictures: whether they are all there."""
        ready = True
        for c, rate, begin, wait in self._coming(p, s, frame, ahead, ()):
            at = c.source_time(begin, rate)
            if any(o.path == c.source and o.cued is None and o.used >= self._turn - 1 and abs(at - o.last - wait) < 1e-3 for o in self.open):
                continue  # the cut goes on in the file where the last clip ends
            o = next((o for o in self.open if o.path == c.source and o.cued == at), None)
            if o is None:
                o = self._video(c.source, at)
                if o is None:
                    continue
                o.cued = at
            if not self.stage.cue(o.number, at, most):
                ready = False
        return ready

    def _coming(self, p: seq.Project, s: seq.Sequence, frame: int, ahead: float, inside: tuple[int, ...]) -> Iterator[tuple[seq.Clip, Any, int, float]]:
        """The videos that come on within `ahead` seconds, also in nested sequences: (clip, its sequence's rate, the frame it
        comes on at, seconds until then)."""
        last = frame + math.ceil(ahead * s.rate)
        for t in s.tracks:
            if t.kind != seq.VIDEO or t.hidden:
                continue
            for c in t.clips:
                begin = c.at - next((j.before for j in t.joins if j.right == c.id), 0)
                if c.off or begin > last or c.end <= frame or c.kind not in (seq.FILE, seq.SEQUENCE):
                    continue
                wait = float((begin - frame) / s.rate)
                if c.kind == seq.FILE:
                    if begin > frame:
                        yield c, s.rate, begin, wait
                    continue
                inner = p.find(int(c.source))
                if inner is None or inner.id in inside or inner.id == s.id:
                    continue
                inner = seq.camera(inner, c.get("camera"))
                f = math.floor(c.source_time(max(begin, frame), s.rate) * float(inner.rate) + 1e-6)
                if begin > frame:  # what it shows when it comes on
                    for u in inner.tracks:
                        x = u.at(f) if u.kind == seq.VIDEO and not u.hidden else None
                        if x is not None and x.kind == seq.FILE and not x.off:
                            yield x, inner.rate, f, wait
                else:  # it is on: what comes on in it
                    yield from self._coming(p, inner, f, ahead, (*inside, s.id))


def still(path: str) -> np.ndarray:
    """A picture file as the stage takes it: float32 for deep ones, else 8 bits, blue first; multiplied by the alpha."""
    from pathlib import Path

    from ..photo import document
    x, _, _, linear = document.load(Path(path))
    if linear or x.dtype != np.uint8:
        f = x.astype(np.float32) / (1.0 if x.dtype.kind == "f" else np.iinfo(x.dtype).max)
        if linear:
            f[..., :3] = np.where(f[..., :3] <= 0.0031308, f[..., :3] * 12.92, 1.055 * np.maximum(f[..., :3], 1e-9) ** (1 / 2.4) - 0.055)
        f[..., :3] *= f[..., 3:]
        return np.ascontiguousarray(f)
    a = x[..., 3:].astype(np.uint16)
    out = np.empty_like(x)
    out[..., :3] = (x[..., 2::-1] * a + 127) // 255
    out[..., 3] = x[..., 3]
    return out
