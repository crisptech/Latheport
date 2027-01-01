"""Finding things in files: the cuts in a video, the silences in sound, and how strong a picture's noise is.

Cuts. Every frame is looked at small (64 x 36, colour). Two frames across a cut differ in what is where (the mean distance
of their pixels) and in which colours there are (the distance of their colour histograms): a fast pan has only the first, a
change of light mostly the second. Their geometric mean is compared with the same number over the frames around it, so a
shaky or busy scene needs a bigger jump than a calm one. A light that goes on or off leaves everything where it was. A flash is no cut: what comes after it is like what was before.
Slow dissolves are not looked for.

Silences. The level of every 10 ms is compared with one threshold that lies between the recording's own background noise and
its own loud parts, so a hiss or a quiet speaker needs no setting."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from fractions import Fraction

import numpy as np

from . import sequence as seq
from .motion import Stopped

WIDE, HIGH = 64, 36
NEAR = 10  # frames on each side a difference is compared with
TIMES = 4.0  # how many times the usual difference around it a cut is
LEAST = 0.085  # and the least it is
SAME = 0.8  # how alike two pictures are that show the same in another light
APART = 3.5  # dB between a background and what is said over it, at the least
OVER, SHARE = 2.0, 0.4  # silence reaches up to this many dB, or this share of the way, over the background
STEP = 0.01  # seconds


def looked_at(c: seq.Clip, rate: Fraction, fps: float) -> list[int]:
    """The clip's frames that show another frame of its file than the one before."""
    out, was = [], None
    for f in range(c.length):
        now = math.floor(c.source_time(c.at + f, rate) * fps + 1e-4)
        if now != was:
            out.append(f)
            was = now
    return out


def pictures(c: seq.Clip, rate: Fraction, at: Iterable[int]) -> Iterator[np.ndarray]:
    """These of the clip's frames as its file has them, small: (36, 64, 3), 0 to 1."""
    from reelport.stage import Stage

    from .picture import Painter
    stage = Stage(WIDE * 2, HIGH * 2)
    try:
        painter = Painter(stage)
        plain = replace(c, at=0, settings=(), blend="normal", look="", curves=(), key=None, mask="", off=False, data=())
        s = seq.Sequence("", WIDE * 2, HIGH * 2, rate, tracks=(seq.Track(clips=(plain,)),))
        p = seq.Project((s,), s.id)
        for f in at:
            painter.draw(p, s, f)
            if c.source in painter.broken:
                raise ValueError(painter.broken[c.source])
            a = np.frombuffer(stage.read(), np.uint8).reshape(HIGH * 2, WIDE * 2, 4)[..., :3].astype(np.float32)
            yield a.reshape(HIGH, 2, WIDE, 2, 3).mean((1, 3)) / 255
    finally:
        stage.close()


def _colours(a: np.ndarray) -> np.ndarray:
    """A histogram of 8 x 8 x 8 colours, each pixel shared among its neighbours."""
    x = np.clip(a.reshape(-1, 3) * 8 - 0.5, 0, 7)
    i = np.minimum(x.astype(int), 6)
    f = x - i
    out = np.zeros(512)
    for k in range(8):
        on = np.array([k >> 2 & 1, k >> 1 & 1, k & 1])
        w = np.where(on, f, 1 - f).prod(1)
        out += np.bincount(((i + on) * (64, 8, 1)).sum(1), w, 512)
    return np.sqrt(out / len(x))


def _apart(a: tuple[np.ndarray, np.ndarray], b: tuple[np.ndarray, np.ndarray]) -> float:
    what = float(np.abs(a[0] - b[0]).mean())
    which = float(np.sqrt(max(0.0, 1 - float(a[1] @ b[1]))))  # Hellinger's distance
    return float(np.sqrt(what * which))


def _alike(a: np.ndarray, b: np.ndarray) -> float:
    """How much b is a under another light: their correlation, the best of b moved by up to 2 pixels."""
    a, best = a.mean(2), 0.0
    b = b.mean(2)
    mid = a[2:-2, 2:-2] - a[2:-2, 2:-2].mean()
    for y in range(5):
        for x in range(5):
            c = b[y:y + HIGH - 4, x:x + WIDE - 4]
            c = c - c.mean()
            best = max(best, float((mid * c).sum() / np.sqrt((mid * mid).sum() * (c * c).sum() + 1e-9)))
    return best


def cuts(shots: Iterator[np.ndarray], total: int = 0, progress: Callable[[float], None] | None = None, stopped: Callable[[], bool] | None = None) -> list[int]:
    """The numbers of the frames a new scene begins with, counted from the first one given."""
    last: list[tuple[np.ndarray, np.ndarray]] = []
    lit = set()  # frames that show what was there before, in another light
    one, over = [0.0], [[1.0] * 4]  # how far each frame is from the one before, and from those 2 to 5 before
    for k, a in enumerate(shots):
        if stopped and stopped():
            raise Stopped
        now = a, _colours(a)
        if last:
            one.append(_apart(last[-1], now))
            if one[-1] > LEAST and _alike(last[-1][0], a) > SAME:
                lit.add(k)
            over.append([_apart(x, now) for x in reversed(last[:-1])] + [1.0] * (5 - len(last)))
        last = [*last[-4:], now]
        if progress and total and k % 16 == 0:
            progress(min(1.0, k / total))
    d = np.array(one)
    out: list[int] = []
    for f in np.flatnonzero(d > LEAST):
        f = int(f)
        a, b = max(0, f - NEAR), min(len(d), f + NEAR + 1)
        if f in lit or d[f] < d[max(0, f - 2):f + 3].max():
            continue  # the same change, a little earlier or later
        around = np.sort(np.concatenate((d[a:f], d[f + 1:b])))
        if not len(around) or d[f] < TIMES * float(around[:max(1, len(around) * 3 // 4)].mean()):
            continue
        # a flash: a frame or a few later it is as it was before
        if any(f + n < len(d) and over[f + n][n - 1] < 0.5 * d[f] for n in range(1, 5)) or \
           any(f - n >= 1 and d[f - n] > 0.5 * d[f] and over[f][n - 1] < 0.5 * d[f] for n in range(1, 5)):
            continue
        out.append(f)
    return out


# ---------------------------------------------------------------- noise

def noise(a: np.ndarray) -> float:
    """How strong a picture's noise is (its standard deviation; the picture from 0 to 1, height x width x colours). What is
    left of a Laplacian that cancels slopes and edges (Immerkaer 1996), in the calmest places of 16 x 16 that aren't flat."""
    a = a.astype(np.float32)
    b = a[1:-1, 1:-1] * 4 - 2 * (a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]) + a[:-2, :-2] + a[:-2, 2:] + a[2:, :-2] + a[2:, 2:]
    h, w = b.shape[0] // 16 * 16, b.shape[1] // 16 * 16
    if not h or not w:
        return 0.0
    x = b[:h, :w].reshape(h // 16, 16, w // 16, 16, -1).swapaxes(1, 2).reshape(-1, 256, b.shape[2] if b.ndim == 3 else 1)
    light = a[1:h + 1, 1:w + 1].reshape(h // 16, 16, w // 16, 16, -1).mean((1, 3)).reshape(len(x), -1)
    out = []
    for k in range(x.shape[2]):
        live = x[(light[:, k] > 0.06) & (light[:, k] < 0.94), :, k]  # near black and white noise is cut off
        spread = np.sqrt(np.square(live).mean(1)) / 6
        spread = np.sort(spread[spread > 0])
        if len(spread):
            out.append(float(spread[:max(1, len(spread) // 8)].mean()) * 1.06)  # the calmest are a little calmer than the rest
    return float(np.mean(out)) if out else 0.0


def much(noise: float) -> float:
    """How much to take out for this much noise: strong noise is told a little too low and wants up to a fifth more, while
    with little of it that would cost more detail than noise (tried on 24 photos)."""
    return noise * float(np.interp(noise, (0.01, 0.045), (1.0, 1.2)))


def noise_of(c: seq.Clip, rate: Fraction, size: tuple[int, int], frame: int) -> float:
    """The noise at one of the clip's frames, as the setting "clean" counts it."""
    from reelport.stage import Stage

    from .picture import Painter
    w, h = size
    stage = Stage(w, h)
    try:
        plain = replace(c, at=0, settings=(), blend="normal", look="", curves=(), key=None, mask="", off=False, data=())
        s = seq.Sequence("", w, h, rate, tracks=(seq.Track(clips=(plain,)),))
        Painter(stage).draw(seq.Project((s,), s.id), s, frame)
        a = np.frombuffer(stage.read(True), np.float16).reshape(h, w, 4)[..., :3]
        return round(min(much(noise(a)) * 1000, 100.0), 1)
    finally:
        stage.close()


# ---------------------------------------------------------------- silences

def levels(x: np.ndarray, rate: int) -> np.ndarray:
    """The level of every 10 ms in dB, the loudest channel's (frames, channels)."""
    n = max(1, round(rate * STEP))
    k = len(x) // n
    if not k:
        return np.zeros(0)
    p = np.square(np.asarray(x[:k * n], np.float64)).reshape(k, n, -1).mean(1).max(1)
    return 10 * np.log10(p + 1e-12)


def threshold(db: np.ndarray) -> float:
    """Between the background and what is said over it: Otsu's split of the levels, kept near the background's side."""
    live = np.clip(db[db > -100], -90, 0)
    if len(live) < 10:
        return -90.0
    h, edges = np.histogram(live, 180, (-90, 0))
    mid = (edges[:-1] + edges[1:]) / 2
    n, m = np.cumsum(h), np.cumsum(h * mid)
    with np.errstate(divide="ignore", invalid="ignore"):
        between = np.nan_to_num((m[-1] * n / n[-1] - m) ** 2 / (n * (n[-1] - n)))
    cut = mid[int(between.argmax())]
    low, high = live[live <= cut], live[live > cut]
    floor, top = float(np.median(low)), float(np.median(high)) if len(high) else 0.0
    own = float(floor - np.percentile(low, 5))  # how much the background itself goes up and down
    if not len(high) or top - floor < max(APART, 2 * own):
        return -90.0 if live.min() > -60 else float(min(live.max(), -60))  # one steady level: nothing is silent in it
    return floor + min(max(OVER, SHARE * (top - floor)), 0.7 * (top - floor))


def quiet(db: np.ndarray, least: float = 0.5, keep: float = 0.12, limit: float | None = None) -> list[tuple[float, float]]:
    """(from, until) in seconds of every silence of at least `least` seconds, `keep` left at each side of it. A click
    shorter than 40 ms doesn't end a silence."""
    limit = threshold(db) if limit is None else limit
    loud = np.concatenate(([False], db > limit, [False]))
    edges = np.flatnonzero(loud[1:] != loud[:-1])
    runs = [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2], strict=True) if (b - a) * STEP >= 0.04]
    out, at = [], 0
    for a, b in [*runs, (len(db), len(db))]:
        x = at * STEP + (keep if at else 0.0)
        y = a * STEP - (keep if a < len(db) else 0.0)
        if (a - at) * STEP >= least and y - x > 0.02:
            out.append((x, y))
        at = b
    return out
