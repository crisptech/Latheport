"""How a picture moves from frame to frame, for holding a shaky shot still and for masks that follow what they cover.

About 150 corners are followed from picture to picture (pixport.follow); a move, turn and change of
size that most of them agree on is the camera's (corners on somebody walking by are outvoted). `path` follows the whole
picture of a file and gives a note that goes into the clip's data ("steady"); `steadying` turns that note into the matrix
that holds a frame still, as smooth as asked, with the picture just large enough that no edge shows. `follow` follows what
is inside a mask and gives the mask's keyframes."""

from __future__ import annotations

import base64
import math
import zlib
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import lru_cache
from typing import Any

import numpy as np
from pixport.follow import Pyramid

from . import sequence as seq

WIDE = 480  # pixels the long side is looked at
UNIT = 1 / 200_000
LONGEST = 60_000  # frames of one clip that are looked at
THREADS = 4


class Stopped(Exception):
    pass


# ---- pictures

def frames(path: str, size: tuple[float, float], fps: float, first: int, last: int) -> Iterator[np.ndarray]:
    """The file's frames from `first` to before `last`, as it is shown, small and grey (0 to 255)."""
    from reelport.stage import Stage

    from .picture import Painter
    k = min(1.0, WIDE / max(size))
    w, h = max(64, round(size[0] * k / 2) * 2), max(64, round(size[1] * k / 2) * 2)
    stage = Stage(w, h)
    try:
        painter = Painter(stage)
        c = seq.Clip(0, max(1, last), seq.FILE, path, total=max(1, last))
        s = seq.Sequence("", w, h, fps, tracks=(seq.Track(clips=(c,)),))
        p = seq.Project((s,), s.id)
        for f in range(first, last):
            painter.draw(p, s, f)
            if path in painter.broken:
                raise ValueError(painter.broken[path])
            a = np.frombuffer(stage.read(), np.uint8).reshape(h, w, 4).astype(np.float32)
            yield a[..., 0] * 0.0722 + a[..., 1] * 0.7152 + a[..., 2] * 0.2126
    finally:
        stage.close()


@lru_cache(512)
def _guesses(n: int) -> np.ndarray:
    rng = np.random.default_rng(n)
    return np.array([rng.choice(n, 2, replace=False) for _ in range(60)])


def agreed(a: np.ndarray, b: np.ndarray, like: int = 4) -> tuple[np.ndarray, np.ndarray] | None:
    """The move, turn and size (p, q, x, y: x' = p x - q y + x0, y' = q x + p y + y0) most points agree on, and which do.
    `like` 2: a move alone. None: too few points."""
    n = len(a)
    if n < (3 if like == 4 else 1):
        return None
    if like == 2 or n < 6:
        d = np.median(b - a, 0)
        near = np.hypot(*(b - a - d).T) < 1.5
        return (np.array([1.0, 0.0, *(b - a)[near].mean(0)]) if near.any() else np.array([1.0, 0.0, *d])), near
    # two points make a guess; the one the most others agree with wins (the first of equals): 60 guesses at once
    i, j = _guesses(n).T
    u, v = a[j] - a[i], b[j] - b[i]
    far = (u * u).sum(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        p, q = (u * v).sum(1) / far, (u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]) / far
    fine = (far >= 100) & (0.5 < np.hypot(p, q)) & (np.hypot(p, q) < 2)
    if not fine.any():
        return agreed(a, b, 2)
    p, q, i = p[fine], q[fine], i[fine]
    x0, y0 = b[i, 0] - (p * a[i, 0] - q * a[i, 1]), b[i, 1] - (q * a[i, 0] + p * a[i, 1])
    ax, ay = a[:, 0], a[:, 1]
    near_all = np.hypot(p[:, None] * ax - q[:, None] * ay + x0[:, None] - b[:, 0],
                        q[:, None] * ax + p[:, None] * ay + y0[:, None] - b[:, 1]) < 1.0
    counts = near_all.sum(1)
    best, most = near_all[int(counts.argmax())], int(counts.max())
    if most < 3:
        return agreed(a, b, 2)
    fit = None
    for _ in range(3):
        x, y = a[best].T
        o, e = np.ones_like(x), np.zeros_like(x)
        m = np.concatenate([np.stack([x, -y, o, e], 1), np.stack([y, x, e, o], 1)])
        fit = np.linalg.lstsq(m, np.concatenate(b[best].T), rcond=None)[0]
        off = np.hypot(fit[0] * a[:, 0] - fit[1] * a[:, 1] + fit[2] - b[:, 0], fit[1] * a[:, 0] + fit[0] * a[:, 1] + fit[3] - b[:, 1])
        near = off < max(0.35, min(1.0, 3 * float(np.median(off[best]))))
        if near.sum() < 3 or (near == best).all():
            break
        best = near
    return fit, best


def _matrix(f: np.ndarray) -> np.ndarray:
    return np.array([[f[0], -f[1], f[2]], [f[1], f[0], f[3]], [0.0, 0.0, 1.0]])


# ---- the camera

def _step(was: Pyramid, now: Pyramid) -> np.ndarray:
    """How the camera moved between two frames: across and down (in widths, at the middle), turn, log of the size."""
    at = was.corners()
    to, ok = was.follow(now, at)
    got = agreed(at[ok], to[ok])
    if got is None or got[1].sum() < max(4, 0.12 * len(at)):
        return np.zeros(4)  # a cut, or nothing to hold on to
    h, w = was.shape
    (p, q, _, _), mid = got[0], _matrix(got[0]) @ (w / 2 - 0.5, h / 2 - 0.5, 1.0)
    return np.array([(mid[0] - (w / 2 - 0.5)) / w, (mid[1] - (h / 2 - 0.5)) / w, math.atan2(q, p), math.log(math.hypot(p, q))])


def path(file: str, size: tuple[float, float], fps: float, first: int, last: int, progress: Callable[[float], None] | None = None,
         stopped: Callable[[], bool] | None = None, pictures: Iterator[np.ndarray] | None = None) -> str:
    """Follows the camera through a file's frames and gives a note of its path (for a clip's data)."""
    out, todo = [np.zeros(4)], deque()
    was = None
    total = max(1, last - first)
    with ThreadPoolExecutor(THREADS, "motion") as pool:
        for k, a in enumerate(pictures if pictures is not None else frames(file, size, fps, first, last)):
            if stopped and stopped():
                raise Stopped
            now = pool.submit(Pyramid, a)
            if was is not None:
                todo.append(pool.submit(lambda a, b: _step(a.result(), b.result()), was, now))
            was = now
            while len(todo) > THREADS * 2:
                out.append(out[-1] + todo.popleft().result())
            if progress and not k % 10:
                progress(k / total)
        for x in todo:
            out.append(out[-1] + x.result())
    return note(np.array(out), fps, first)


def note(p: np.ndarray, fps: float, first: int) -> str:
    """The path as text: "1 fps first n" and then base64 of the deflated steps from frame to frame (int16, across all frames,
    then down, turn and log of the size), in units of 1 / 200,000: of the picture's width, or of a radian."""
    whole = np.rint(np.asarray(p, np.float64) / UNIT)  # the sums are rounded, not the steps, so errors don't add up
    steps = np.clip(np.diff(whole, axis=0, prepend=0.0), -32767, 32767).astype("<i2")
    return f"1 {fps:.6f} {first} {len(p)} " + base64.b64encode(zlib.compress(steps.T.tobytes(), 9)).decode()


@lru_cache(64)
def from_note(text: str) -> tuple[np.ndarray, float, int]:
    """(path, fps, first frame); ValueError when it isn't one."""
    try:
        kind, fps, first, n, body = text.split(" ")
        n = int(n)
        if kind != "1" or not 0 < n <= 10_000_000 or not 0 < float(fps) < 10000:
            raise ValueError
        z = zlib.decompressobj()
        raw = z.decompress(base64.b64decode(body, validate=True), n * 8 + 1)
        if not z.eof:
            raise ValueError
        return np.cumsum(np.frombuffer(raw, "<i2").reshape(4, n).T.astype(np.float64), 0) * UNIT, float(fps), int(first)
    except (ValueError, zlib.error) as e:
        raise ValueError("The note of a clip's movement can't be read.") from e


def steadied(c: seq.Clip, rate: Any, size: tuple[float, float], fps: float, progress: Callable[[float], None] | None = None,
             stopped: Callable[[], bool] | None = None) -> seq.Clip:
    """The clip with its camera's path in its data, so it can be held still."""
    if c.kind != seq.FILE:
        raise seq.CantDo("Only a video can be held still.")
    a, b = sorted((c.source_time(c.at, rate), c.source_time(c.end, rate)))
    first, last = max(0, math.floor(a * fps) - round(fps)), math.ceil(b * fps) + 1
    if last - first > LONGEST:
        raise seq.CantDo("This clip is too long to be held still at once. Cut it into parts first.")
    return c.with_data(steady=path(c.source, size, fps, first, last, progress, stopped))


def smooth(p: np.ndarray, sigma: float) -> np.ndarray:
    """The path with everything quicker than about `sigma` frames taken out; at its ends it goes on as it was going."""
    if sigma < 0.3 or len(p) < 3:
        return p.copy()
    r = min(math.ceil(3 * sigma), 20000)
    g = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    g /= g.sum()
    n = len(p)
    i = np.arange(-r, n + r)
    # turned about the end points: a steady pan stays one right up to the cut
    back = np.where(i < 0, -i, np.where(i >= n, 2 * (n - 1) - i, i))
    back = np.clip(back, 0, n - 1)
    long = p[back]
    long = np.where((i < 0)[:, None], 2 * p[0] - long, np.where((i >= n)[:, None], 2 * p[-1] - long, long))
    size = len(long) + len(g) - 1
    f = 1 << math.ceil(math.log2(size))
    full = np.fft.irfft(np.fft.rfft(long, f, 0) * np.fft.rfft(g, f)[:, None], f, 0)
    return full[2 * r:2 * r + n]


def _hold(d: np.ndarray, aspect: float) -> np.ndarray:
    """n x 4 corrections (across, down, turn, log size, about the picture's middle) as n matrices on the picture's 0 to 1.
    `aspect`: width over height."""
    c, s = np.cos(d[:, 2]) * np.exp(d[:, 3]), np.sin(d[:, 2]) * np.exp(d[:, 3])
    m = np.zeros((len(d), 3, 3))
    m[:, 0, 0], m[:, 0, 1] = c, -s / aspect
    m[:, 1, 0], m[:, 1, 1] = s * aspect, c
    m[:, 0, 2] = 0.5 + d[:, 0] - 0.5 * m[:, 0, 0] - 0.5 * m[:, 0, 1]
    m[:, 1, 2] = 0.5 + d[:, 1] * aspect - 0.5 * m[:, 1, 0] - 0.5 * m[:, 1, 1]
    m[:, 2, 2] = 1
    return m


def _zoom(m: np.ndarray) -> float:
    """How much larger the held pictures must be, about the middle, so that the frame is always covered."""
    inv = np.linalg.inv(m)
    worst = 1.0
    for x, y in ((0, 0), (1, 0), (1, 1), (0, 1)):  # the frame's corners in the picture must stay inside it
        q = inv @ np.array([x, y, 1.0]) - 0.5
        mid = inv @ np.array([0.5, 0.5, 1.0]) - 0.5
        for k in (0, 1):
            # mid + (q - mid) / zoom inside -0.5 to 0.5
            d, o = q[:, k] - mid[:, k], mid[:, k]
            room = np.where(d > 0, 0.5 - o, 0.5 + o)
            worst = max(worst, float((np.abs(d) / np.maximum(room, 0.02)).max()))
    return worst


@lru_cache(64)
def _held(text: str, much: float, a: int, b: int, aspect: float) -> tuple[np.ndarray, int]:
    """A matrix for every frame from a to b of the file, with the enlargement in, and the first one's frame."""
    p, fps, first = from_note(text)
    lo, hi = min(max(a - first, 0), len(p) - 1), min(max(b - first, 1), len(p))
    p = p[lo:max(hi, lo + 1)]
    if much >= 100:  # like a tripod
        d = p.mean(0) - p
    else:
        d = smooth(p, fps * 0.05 * 60 ** (much / 100)) - p  # 0.05 to 3 seconds
    m = _hold(d, aspect)
    z = min(_zoom(m), 3.0)
    return np.array([[z, 0, 0.5 * (1 - z)], [0, z, 0.5 * (1 - z)], [0, 0, 1.0]]) @ m, first + lo


def steadying(text: str, much: float, aspect: float, t: float, a: float, b: float) -> np.ndarray:
    """The matrix on a picture's 0 to 1 that holds it still at the source's second `t`, for a clip that shows `a` to `b`."""
    _, fps, _ = from_note(text)
    m, first = _held(text, round(much, 2), math.floor(a * fps + 1e-3), math.ceil(b * fps - 1e-3), round(aspect, 5))
    return m[min(max(math.floor(t * fps + 1e-3) - first, 0), len(m) - 1)]


# ---- what is under a mask

def follow(c: seq.Clip, rate: Any, size: tuple[float, float], frame: int, progress: Callable[[float], None] | None = None,
           stopped: Callable[[], bool] | None = None, read: Callable[[int, int], Iterator[np.ndarray]] | None = None) -> seq.Clip:
    """The clip with keyframes that keep its mask on what it covers at `frame`, through the whole clip."""
    if not c.mask:
        raise seq.CantDo("Put a mask on the clip first.")
    if c.kind != seq.FILE:
        raise seq.CantDo("A mask follows what it covers in a video.")
    names = ("mask_x", "mask_y", "mask_w", "mask_h", "mask_turn")
    start = {n: c.value(n, frame) for n in names}
    n = c.length
    middle = frame - c.at
    read = read or _reader(c, rate, size)
    got: dict[int, np.ndarray] = {middle: np.eye(3)}
    shape = None
    for way, last in ((1, n), (-1, -1)):
        was = home = None
        total = np.eye(3)
        for k, a in zip(range(middle, last, way), read(middle, way), strict=False):
            if stopped and stopped():
                raise Stopped
            now = Pyramid(a)
            shape = now.shape
            if was is None:
                home, was = now, now
                first = _under(start, shape, np.eye(3))
                base = home.corners(first, (6, 6))
                if len(base) < 3:
                    raise seq.CantDo("There is too little detail under the mask to follow.")
                continue
            at = was.corners(_under(start, shape, total), (6, 6))
            to, ok = was.follow(now, at)
            fit = agreed(at[ok], to[ok])
            if fit is None or fit[1].sum() < 3:
                break  # lost: the mask stays where it was last
            total = _matrix(fit[0]) @ total
            # against the first picture again, so small errors don't add up
            guess = (np.c_[base, np.ones(len(base))] @ total.T)[:, :2]
            to, ok = home.follow(now, base, guess)
            ok &= np.hypot(*(to - guess).T) < 3
            if ok.sum() >= max(4, 0.4 * len(base)):
                fit = agreed(base[ok], to[ok])
                if fit is not None and fit[1].sum() >= max(4, 0.4 * len(base)):
                    total = _matrix(fit[0])
            got[k] = total
            was = now
            if progress and not k % 5:
                progress(len(got) / n)
    h, w = shape
    keys: dict[str, list[tuple[int, float]]] = {x: [] for x in names}
    for k in sorted(got):
        m = got[k]
        x, y, _ = m @ (start["mask_x"] / 100 * w - 0.5, start["mask_y"] / 100 * h - 0.5, 1.0)
        big, turn = math.hypot(m[0, 0], m[1, 0]), math.degrees(math.atan2(m[1, 0], m[0, 0]))
        for name, v in zip(names, ((x + 0.5) / w * 100, (y + 0.5) / h * 100, start["mask_w"] * big, start["mask_h"] * big, start["mask_turn"] + turn), strict=True):
            keys[name].append((k + c.skip, v))
    for name, off in zip(names, (0.06, 0.06, 0.2, 0.2, 0.2), strict=True):
        s = seq.SETTINGS[name]
        c = c.with_setting(name, tuple(seq.Key(at, min(max(v, s.low), s.high)) for at, v in fewer(keys[name], off)))
    return c


def framed(c: seq.Clip, s: seq.Sequence, size: tuple[float, float], frame: int, point: tuple[float, float], progress: Callable[[float], None] | None = None,
           stopped: Callable[[], bool] | None = None, read: Callable[[int, int], Iterator[np.ndarray]] | None = None) -> seq.Clip:
    """The clip, filling the frame, moved so that what is at `point` of its picture (0 to 1) at `frame` stays in view:
    still as long as it stays near the middle, else after it without haste, and never past the picture's edge."""
    from .picture import place
    w, h = size
    fit = min(s.width / w, s.height / h)
    fill = max(s.width / (w * fit), s.height / (h * fit)) * 100
    if isinstance(c.setting("scale"), tuple) or c.value("scale", frame) < fill:
        c = c.with_setting("scale", fill)
    c = c.with_setting("x", 0.0).with_setting("y", 0.0)
    tried = None
    for big in (16.0, 28.0, 45.0):  # a smooth thing needs more of what is around it
        mark = replace(c, mask="ellipse", mask_turned=False)
        for n, v in (("mask_x", point[0] * 100), ("mask_y", point[1] * 100), ("mask_w", big * min(1.0, h / w)), ("mask_h", big * min(1.0, w / h)), ("mask_turn", 0.0)):
            mark = mark.with_setting(n, v)
        try:
            tried = follow(mark, s.rate, size, frame, progress, stopped, read)
            break
        except seq.CantDo:
            continue
    if tried is None:
        raise seq.CantDo("There is too little detail there to follow.")
    at = np.arange(c.at, c.end)
    for axis, (name, long) in enumerate((("x", s.width), ("y", s.height))):
        where, low, high = np.zeros(len(at)), np.zeros(len(at)), np.zeros(len(at))
        for k, f in enumerate(at):
            m = place(c, f, size, s)
            box = m @ np.array([[0, 1, 0, 1], [0, 0, 1, 1], [1, 1, 1, 1]], float)
            where[k] = (m @ (tried.value("mask_x", f) / 100, tried.value("mask_y", f) / 100, 1.0))[axis]
            low[k], high[k] = long - box[axis].max(), -box[axis].min()  # the moves that leave no edge bare
        want = np.where(low > high, (low + high) / 2, np.clip(long / 2 - where, np.minimum(low, high), np.maximum(low, high)))
        rest = 0.12 * long
        if want.max() - want.min() <= 2 * rest:
            go = np.full(len(at), (want.max() + want.min()) / 2)
        else:
            go = want.copy()
            for _ in range(3):
                go = np.clip(smooth(go[:, None], 0.6 * float(s.rate))[:, 0], want - rest, want + rest)
            go = smooth(go[:, None], 0.25 * float(s.rate))[:, 0]
        go = np.where(low > high, (low + high) / 2, np.clip(go, np.minimum(low, high), np.maximum(low, high)))
        keys = fewer([(k + c.skip, float(v)) for k, v in enumerate(go)], 0.002 * long)
        c = c.with_setting(name, tuple(seq.Key(k, v) for k, v in keys) if len(keys) > 1 else keys[0][1])
    return c


def _reader(c: seq.Clip, rate: Any, size: tuple[float, float]) -> Callable[[int, int], Iterator[np.ndarray]]:
    """Reads the clip's own frames from one on, on or back, undressed."""
    def read(first: int, way: int) -> Iterator[np.ndarray]:
        from reelport.stage import Stage

        from .picture import Painter
        k = min(1.0, WIDE / max(size))
        w, h = max(64, round(size[0] * k / 2) * 2), max(64, round(size[1] * k / 2) * 2)
        stage = Stage(w, h)
        try:
            painter = Painter(stage)
            plain = replace(c, at=0, settings=(), blend="normal", look="", curves=(), key=None, mask="", off=False, data=())
            s = seq.Sequence("", w, h, rate, tracks=(seq.Track(clips=(plain,)),))
            p = seq.Project((s,), s.id)
            for f in range(first, c.length if way > 0 else -1, way):
                painter.draw(p, s, f)
                if c.source in painter.broken:
                    raise ValueError(painter.broken[c.source])
                a = np.frombuffer(stage.read(), np.uint8).reshape(h, w, 4).astype(np.float32)
                yield a[..., 0] * 0.0722 + a[..., 1] * 0.7152 + a[..., 2] * 0.2126
        finally:
            stage.close()
    return read


def _under(start: dict[str, float], shape: tuple[int, int], m: np.ndarray) -> np.ndarray:
    """Which pixels the mask covers once its first place has moved by `m`."""
    h, w = shape
    inv = np.linalg.inv(m)
    y, x = np.mgrid[0:h, 0:w]
    u, v = inv[0, 0] * x + inv[0, 1] * y + inv[0, 2], inv[1, 0] * x + inv[1, 1] * y + inv[1, 2]
    u, v = u + 0.5 - start["mask_x"] / 100 * w, v + 0.5 - start["mask_y"] / 100 * h
    a = math.radians(start["mask_turn"])
    u, v = u * math.cos(a) + v * math.sin(a), v * math.cos(a) - u * math.sin(a)
    return (np.abs(u) <= max(start["mask_w"] / 200 * w, 8)) & (np.abs(v) <= max(start["mask_h"] / 200 * h, 8))


def fewer(points: list[tuple[int, float]], off: float) -> list[tuple[int, float]]:
    """The points that are needed so that straight lines between them stay within `off` of all (Douglas and Peucker)."""
    if len(points) < 3:
        return points if len(points) < 2 or abs(points[0][1] - points[1][1]) > off else points[:1]
    keep, todo = {0, len(points) - 1}, [(0, len(points) - 1)]
    x, y = np.array([p[0] for p in points], float), np.array([p[1] for p in points], float)
    while todo:
        a, b = todo.pop()
        if b - a < 2:
            continue
        d = np.abs(y[a + 1:b] - (y[a] + (y[b] - y[a]) * (x[a + 1:b] - x[a]) / (x[b] - x[a])))
        k = int(d.argmax())
        if d[k] > off:
            keep.add(a + 1 + k)
            todo += [(a, a + 1 + k), (a + 1 + k, b)]
    out = [points[k] for k in sorted(keep)]
    return out[:1] if len(out) == 2 and abs(out[0][1] - out[1][1]) <= off else out
