"""Sound repairs for the sound editor: clicks and pops, clipped peaks, and mains hum.

- `declick(tl, a, b, strength, ..., scratch)`: clicks (vinyl crackle, digital ticks) taken out of frames a..b.
- `declip(tl, a, b, ..., scratch)`: flat tops rebuilt as the peaks they were cut from.
- `dehum(tl, a, b, base, ..., scratch)`: the mains hum (50 or 60 Hz and its harmonics) measured and taken away;
  `find_hum(tl, a, b)` says what it would take out.

Each returns (first, last, source) like spectral.change: what to put in place of timeline frames first..last.

How the two interpolating repairs work (Godsill and Rayner, 1998, "Digital audio restoration"): a block of 2,048
frames around every 1,024 is fitted with an autoregressive (AR) model of order rate / 2000 (24 at 48 kHz) by the
autocorrelation method with a Hann window and Levinson's recursion, all blocks and channels at once. The model's
prediction error says where the sound is not what it was a moment ago: declick flags error samples beyond a number
of robust deviations (1.4826 times the median absolute error) of the block, forward and backward, and takes the
gap to run from the first forward flag to the last backward flag (a click is something that comes and goes: a
drum onset flags forward only and is left alone). Both repairs then fill a gap with the least-squares AR
interpolation: the samples that minimise the energy of the prediction error over the stretch they touch, which is
the linear system Q x = b with Q the Toeplitz matrix of the autocorrelation of the model's own filter. declip adds
the constraint that every rebuilt sample lies at least as far out as the clip level, by pinning the ones that would
not to the level and solving again. Gaps of one length are solved together as one batch. A frame that is not in a
gap keeps its bits.

dehum measures the strength and phase of every line of the hum each tenth of a second, evens the measures out over
as long as the hum holds still (chosen for each line by how well a stretch is told from its neighbours, with the
stretches where a note crosses it counting for little), and subtracts just that.

The sound is read and made in pieces of PIECE frames on THREADS threads and handed on in order, so memory stays
flat. declick and declip give the same bits whatever PIECE and THREADS are (each gap is decided from the frames
around it and the fixed 1,024-frame block grid, never from where a piece starts); dehum works on fixed groups of
blocks, so it does too.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np
from numpy.lib.stride_tricks import as_strided

from . import model
from .spectral import Reader

H = 1024  # frames a block's model is used on
FIT = 1536  # frames a block's model is fitted to (H, with a quarter of H on each side)
M = (FIT - H) // 2
PIECE = 1 << 19  # frames a thread works on at a time
THREADS = 8
FLOOR = 5e-5  # an error smaller than this (about -86 dB) is never a click
MIN_RUN = 3  # frames a flat top has at least
FLAT = 4e-6  # how far (of its size) one frame of a flat top may be from the next: a 30 Hz sine's round top is further
HUM_DB = 15.0  # a harmonic stands out by at least this much (dB over its surroundings)
HUM_FAINT = 10.5  # lines within 0.25 Hz of 50 or 60 Hz and its multiples count from here (dB): clean sound stays below
HUM_FLOOR = 1e-11  # power (-110 dB): lines below it, such as a clean tone's rounding to 16 bits, are nobody's hum
HUM_OFF_SECONDS = 1.5  # shorter selections take no hum off 50/60: a held note passes for it (6 of 2,000 at 1.3 s)
HUM_TOP = 1000.0  # harmonics are looked for up to here (Hz)
HUM_MORE = 400.0  # and up to here (Hz) even those that do not stand out are measured
BLOCK = 0.1  # seconds the hum is measured over at a time: every other harmonic of 50 and 60 Hz cancels out in it
GROUP = 100  # blocks a thread works on at a time
SPANS = (0.5, 1, 2, 4, 8, 16, 32, 64)  # seconds a line may be averaged over (and all of it)
HOLE = 2  # blocks either side that are left out when a block is told from its neighbours: a note rings on that long
QUIET = 64  # this many zeros in a row are digital silence
SUB = 128  # frames a click's surroundings are judged over
PINS = 12  # rounds of holding the samples that would come out too low at the level (and letting go of those that need not be)
ENERGY = 6.0  # a gap, once filled, may leave this many times the energy a model's own noise would
HANN = np.hanning(FIT)
SIDE = 256  # frames each side of a gap whose level is compared, from SKIP away (a click's tail is still there)
SKIP = 24
JUMP = 4.0  # a gap with this much more (or less) sound on one side than the other is a start or an end


def _order(rate: int) -> int:
    return int(min(max(round(rate / 2000), 8), 32))


def _in_order(work: Callable[[int], tuple], count: int, threads: int | None = None) -> Iterator[tuple]:
    """work(0), work(1)... made on THREADS threads and given in order, with few waiting (flat memory)."""
    threads = threads or THREADS
    with ThreadPoolExecutor(threads) as pool:
        waiting: deque[Future[tuple]] = deque()
        try:
            for i in range(count):
                waiting.append(pool.submit(work, i))
                if len(waiting) >= threads + 2:
                    yield waiting.popleft().result()
            while waiting:
                yield waiting.popleft().result()
        finally:
            for f in waiting:
                f.cancel()


def _scaled(progress: Callable[[float], None] | None, lo: float, hi: float) -> Callable[[float], None] | None:
    return None if progress is None else lambda f: progress(lo + (hi - lo) * min(max(f, 0.0), 1.0))


def _levinson(r: np.ndarray, p: int) -> np.ndarray:
    """(k, p + 1) prediction error filters (first coefficient 1) from (k, p + 1) autocorrelations, all at once."""
    a = np.zeros((len(r), p + 1))
    a[:, 0] = 1.0
    err = r[:, 0].copy()
    for i in range(1, p + 1):
        acc = r[:, i] + (a[:, 1:i] * r[:, i - 1:0:-1]).sum(axis=1)
        k = np.clip(-acc / np.maximum(err, 1e-300), -0.99999, 0.99999)
        prev = a[:, 1:i].copy()
        a[:, 1:i] = prev + k[:, None] * prev[:, ::-1]
        a[:, i] = k
        err = err * (1.0 - k * k)
    return a


def _fit(f: np.ndarray, p: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """For (k, FIT) windows: the model (k, p + 1), the autocorrelation of each model's filter (k, p + 2, the last
    column 0), each window's mean, and the windows with their mean taken off."""
    mu = np.median(f[:, ::8], axis=1)  # the level it is around: a click or two does not move it
    fz = f - mu[:, None]
    x = np.empty((len(f), FIT + p))
    x[:, FIT:] = 0.0
    np.multiply(fz, HANN, out=x[:, :FIT])
    lagged = as_strided(x, shape=(len(f), p + 1, FIT), strides=(x.strides[0], 8, 8))
    r = np.einsum("ki,kji->kj", x[:, :FIT], lagged)
    r[:, 0] = r[:, 0] * (1 + 1e-8) + 1e-14  # a little white noise: silence and pure tones stay solvable
    a = _levinson(r, p)
    rac = np.zeros((len(a), p + 2))
    for d in range(p + 1):
        rac[:, d] = (a[:, :p + 1 - d] * a[:, d:]).sum(axis=1)
    return a, rac, mu, fz


def _threshold(e: np.ndarray, x: np.ndarray, k: float, rho: float) -> tuple[np.ndarray, np.ndarray]:
    """(blocks, H) how far each error may go before it is a click: `k` robust deviations of the errors, or `rho` of
    the sound's own level, whichever is more, each taken as the largest of the 128 frames around and the 128 each
    side (so a sound that starts, loud on one side, is not a click against the quiet on the other). And (blocks, H)
    the robust deviation alone, the same way."""
    nb = len(e)
    sub = e.reshape(nb, H // SUB, SUB)
    dev = 1.4826 * np.partition(np.abs(sub), SUB // 2, axis=2)[:, :, SUB // 2]  # the median, near enough
    level = np.sqrt((x.reshape(nb, H // SUB, SUB) ** 2).mean(axis=2))
    near = []
    for v in (np.maximum(k * dev, rho * level), dev):
        pad = np.pad(v, ((0, 0), (1, 1)), "edge")
        near.append(np.repeat(np.maximum(np.maximum(pad[:, :-2], pad[:, 1:-1]), pad[:, 2:]), SUB, axis=1))
    return np.maximum(near[0], FLOOR), near[1]


def _groups(starts: np.ndarray, ends: np.ndarray, near: int) -> tuple[np.ndarray, np.ndarray]:
    """Sorted spans [start, end) with those closer than `near` frames to the one before joined into one."""
    if not len(starts):
        return starts, ends
    reach = np.maximum.accumulate(ends)
    first = np.flatnonzero(np.concatenate([[True], starts[1:] - reach[:-1] > near]))
    last = np.append(first[1:] - 1, len(starts) - 1)
    return starts[first], reach[last]


def _interp(y: np.ndarray, st: np.ndarray, ln: np.ndarray, rac: np.ndarray, mu: np.ndarray,
            sgn: np.ndarray | None = None, lvl: np.ndarray | None = None,
            con: np.ndarray | None = None, ar: np.ndarray | None = None
            ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Least-squares AR interpolation of the gaps y[st:st + ln] (each with the autocorrelation `rac` of its model's
    filter and its mean `mu`): (positions, values, gap number of each, energy left in each gap) of what to write; a
    gap that can't be solved writes nothing. With `ar` (the filters), the energy is that of the model's prediction
    error over the filled gap and the p frames after it (without `ar`, NaN).
    With `sgn`, `lvl` and `con` (True where a sample was clipped) the samples under `con` are kept at least `lvl`
    along `sgn` and the others in the gap stay as they are."""
    p = rac.shape[1] - 2
    pos_out, val_out, gid_out = [], [], []
    energy = np.full(len(st), np.nan)
    d = np.arange(-p, p + 1)
    for m in np.unique(ln):
        sel = np.flatnonzero(ln == m)
        i = np.arange(m)
        q = i[:, None] + d[None, :]
        known = (q < 0) | (q >= m)
        dist = np.minimum(np.abs(i[:, None] - i[None, :]), p + 1)
        step = max(1, min(4_000_000 // (m * (2 * p + 1)), 2_000_000 // (m * m)))
        for c in range(0, len(sel), step):
            s = sel[c:c + step]
            g = len(s)
            pos = st[s][:, None] + i[None, :]
            near = np.clip(st[s][:, None, None] + q[None], 0, len(y) - 1)
            v = (y[near] - mu[s][:, None, None]) * known[None]
            r = rac[s]
            sg = 1.0 if sgn is None else sgn[s][:, None, None]
            b = -(v * sg * r[:, np.abs(d)][:, None, :]).sum(axis=2)
            qq = r[:, dist]
            try:
                if sgn is None:
                    z = np.linalg.solve(qq, b[..., None])[..., 0]
                    write = np.ones((g, m), bool)
                else:
                    level = lvl[s][:, None]
                    clipped = con[pos]
                    fixed = sgn[s][:, None] * (y[pos] - mu[s][:, None])
                    known_here = ~clipped  # samples of the gap that were never clipped stay as they are
                    hold = np.zeros_like(clipped)  # clipped samples held at the level
                    eye = np.eye(m)[None]
                    for _ in range(PINS):
                        fix = known_here | hold
                        a_ = np.where(fix[:, :, None], eye, qq)
                        rhs = np.where(known_here, fixed, np.where(hold, level, b))
                        z = np.linalg.solve(a_, rhs[..., None])[..., 0]
                        low = clipped & ~hold & (z < level)
                        let_go = hold & (np.einsum("gij,gj->gi", qq, z) - b < 0)  # held, though they would rather go out
                        if not (low.any() or let_go.any()):
                            break
                        hold = (hold | low) & ~let_go
                    z = np.where(clipped, np.maximum(z, level), z)
                    write = clipped
                x = mu[s][:, None] + (1.0 if sgn is None else sgn[s][:, None]) * z
            except np.linalg.LinAlgError:
                continue
            ok = write & np.isfinite(x)
            ok &= np.isfinite(x).all(axis=1)[:, None]
            pos_out.append(pos[ok])
            val_out.append(x[ok])
            gid_out.append(np.broadcast_to(s[:, None], x.shape)[ok])
            if ar is not None:
                w = y[np.clip(st[s][:, None] + np.arange(-p, m + p)[None, :], 0, len(y) - 1)] - mu[s][:, None]
                w[:, p:p + m] = x - mu[s][:, None]
                e = np.zeros((g, m + p))
                for j in range(p + 1):
                    e += ar[s][:, j:j + 1] * w[:, p - j:p - j + m + p]
                energy[s] = (e * e).sum(axis=1)
    if not pos_out:
        return np.zeros(0, np.int64), np.zeros(0), np.zeros(0, np.int64), energy
    return np.concatenate(pos_out), np.concatenate(val_out), np.concatenate(gid_out), energy


def _pieces(a: int, b: int) -> list[tuple[int, int]]:
    return [(s, min(s + PIECE, b)) for s in range(a, b, PIECE)]


def _clean(window: np.ndarray, c: int) -> tuple[np.ndarray, np.ndarray]:
    """Channel c as float64 with every NaN or infinity made 0, and where they were."""
    y = window[:, c].astype(np.float64)
    bad = ~np.isfinite(y)
    if bad.any():
        y[bad] = 0.0
    return y, bad


def declick(tl: model.Timeline, a: int, b: int, strength: float = 0.5, max_ms: float = 2.0, *, scratch: Path,
            progress: Callable[[float], None] | None = None) -> tuple[int, int, model.Source]:
    """Clicks and pops in frames a..b taken out. `strength` (above 0, up to 1) is how readily a sample is called a
    click: the error must pass 8 - 4 * strength robust deviations. A click is filled over at most `max_ms`; a longer
    stretch of damage is not a click and is left. Everything else keeps its bits. ValueError when there is none."""
    n, rate, ch = len(tl), tl.rate, tl.channels
    a, b = max(0, a), min(n, b)
    if a >= b:
        raise ValueError("there is no sound selected")
    if not 0 < strength <= 1:
        raise ValueError("strength is above 0 and at most 1")
    p = _order(rate)
    k_thr = 8.0 - 4.0 * strength
    rho = 0.04 * (1 - 0.75 * strength)
    maxlen = max(1, min(round(rate * max_ms / 1000), M // 2))
    widen = 2
    g0, g1 = max(0, a - H), min(n, b + H)
    nblocks = -(-(g1 - g0) // H)
    pad = p + 2
    reader = Reader(tl)
    pieces = _pieces(a, b)

    def work(i: int) -> tuple[np.ndarray, int]:
        ps, pe = pieces[i]
        k_lo = max(0, (ps - H - g0) // H)
        k_hi = min(nblocks, -(-(pe + H - g0) // H))
        nb = k_hi - k_lo
        s0 = g0 + k_lo * H - M - pad
        raw = reader.window(s0, nb * H + 2 * M + 2 * pad)
        out = raw[ps - s0:pe - s0].copy()
        base = pad + M  # y index of the first core frame
        found = 0
        for c in range(ch):
            y, bad = _clean(raw, c)
            fit = as_strided(y[pad:], shape=(nb, FIT), strides=(H * 8, 8))
            ar, rac, mu, fz = _fit(fit, p)
            past = as_strided(fz[:, M:], shape=(nb, H, p + 1), strides=(fz.strides[0], 8, -8))
            e = np.einsum("kij,kj->ki", past, ar)
            thr, dev = _threshold(e, fz[:, M:M + H], k_thr, rho)
            core_bad = as_strided(bad[base:], shape=(nb, H), strides=(H, 1))
            flag = (np.abs(e) > thr) | core_bad
            fi = np.flatnonzero(flag)
            fi = fi[(s0 + base + fi >= max(g0, p)) & (s0 + base + fi < g1)]
            if not len(fi):
                continue
            rows = np.unique(fi // H)
            fr = fz[rows]
            ahead = as_strided(fr[:, M:], shape=(len(rows), H, p + 1), strides=(fr.strides[0], 8, 8))
            eb = np.einsum("kij,kj->ki", ahead, ar[rows])
            fb = (np.abs(eb) > thr[rows]) | core_bad[rows]
            bi = (rows[:, None] * H + np.arange(H)[None, :])[fb]
            bi = bi[(s0 + base + bi >= g0) & (s0 + base + bi < min(g1, n - p))]
            fpos, bpos = base + fi, base + bi
            both = np.union1d(fpos, bpos)
            cid = np.concatenate([[0], np.cumsum(np.diff(both) > p)])
            ncl = int(cid[-1]) + 1
            c_f, c_b = cid[np.searchsorted(both, fpos)], cid[np.searchsorted(both, bpos)]
            first = np.full(ncl, np.iinfo(np.int64).max)
            last = np.full(ncl, -1)
            np.minimum.at(first, c_f, fpos)
            np.maximum.at(last, c_b, bpos)
            ok = last >= first  # a click comes and goes: flagged forward at its start and backward at its end
            if not ok.any():
                continue
            gs, ge = first[ok] - widen, last[ok] + widen + 1
            gs, ge = _groups(gs, ge, p)
            keep = ((ge - gs) <= maxlen) & (gs >= SKIP + SIDE) & (ge + SKIP + SIDE <= len(y)) & (ge > ps - s0) & (gs < pe - s0)
            gs, ge = gs[keep], ge[keep]
            if len(gs):
                before = np.sqrt((y[gs[:, None] - SKIP - np.arange(SIDE)[None, :]] ** 2).mean(axis=1))
                after = np.sqrt((y[ge[:, None] + SKIP + np.arange(SIDE)[None, :]] ** 2).mean(axis=1))
                step = (after + FLOOR) / (before + FLOOR)
                keep = (step < JUMP) & (step > 1 / JUMP)  # a sound that starts or stops there is not a click
                gs, ge = gs[keep], ge[keep]
            if not len(gs):
                continue
            kk = np.clip((gs - base) // H, 0, nb - 1)
            pos, val, gid, energy = _interp(y, gs, ge - gs, rac[kk], mu[kk], ar=ar[kk])
            sig = np.maximum(dev.reshape(-1)[np.clip(gs - base, 0, nb * H - 1)], FLOOR / 10)
            ratio = energy / ((ge - gs + p) * sig * sig)
            real = ratio <= ENERGY  # the filled gap fits the model: a click
            gs = gs[real]
            pos, val = pos[real[gid]], val[real[gid]]
            inside = (pos >= ps - s0) & (pos < pe - s0)
            out[pos[inside] - (ps - s0), c] = val[inside].astype(np.float32)
            found += int(((gs >= ps - s0) & (gs < pe - s0)).sum())
        return out, found

    def blocks() -> Iterator[np.ndarray]:
        total, held = 0, None
        for out, count in _in_order(work, len(pieces)):
            total += count
            if held is not None:
                yield held
            held = out
        if total == 0:
            raise ValueError("no clicks found")
        yield held

    return a, b, model.record(blocks(), b - a, rate, ch, scratch, progress)


def _flat_tops(z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The flat tops of `z`: spans [start, end) of at least MIN_RUN samples above 1e-4 that are equal one to the
    next (to FLAT of their size) and with lower samples on both sides, and the level of each."""
    link = np.zeros(len(z), bool)
    link[1:] = (np.abs(np.diff(z)) <= FLAT * np.abs(z[1:]) + 1e-9) & (z[1:] > 1e-4)
    nxt = np.append(link[1:], False)
    s = np.flatnonzero(~link & nxt)
    e = np.flatnonzero(link & ~nxt) + 1
    keep = (e - s >= MIN_RUN) & (s >= 1) & (e < len(z))
    s, e = s[keep], e[keep]
    top = (z[s - 1] < z[s]) & (z[e] < z[e - 1])
    s, e = s[top], e[top]
    return s, e, z[s]


def _clip_levels(tops: list[np.ndarray], tolerance: float) -> float | None:
    """The highest level that three or more flat tops (their levels in `tops`) share to within `tolerance`."""
    v = np.sort(np.concatenate(tops)) if tops else np.zeros(0)
    if len(v) < 3:
        return None
    count = np.searchsorted(v, v, "right") - np.searchsorted(v, v * (1 - tolerance), "left")
    ok = np.flatnonzero(count >= 3)
    return float(v[ok[-1]]) if len(ok) else None


def declip(tl: model.Timeline, a: int, b: int, max_ms: float = 8.0, tolerance: float = 1e-3, *, scratch: Path,
           progress: Callable[[float], None] | None = None) -> tuple[int, int, model.Source]:
    """Flat tops in frames a..b rebuilt as the peaks they were cut from. A flat top is 3 or more samples in a row
    equal to 4e-6 with lower samples on both sides. In each channel the clip level is the highest one (above 0,
    and, judged on its own, below it) that at least 3 flat tops share to within `tolerance` of it, so a click
    over the clipped level or a peak that was not clipped does not hide it, and the level may be anything: after a
    gain change, or above 1.0 in a float file. Each flat top of that level is filled over at most `max_ms` (a
    longer hold is not a clipped wave and is left), the rebuilt samples at least as far out as the level and free
    to pass full scale. Samples that are not in a flat top keep their bits. ValueError "no clipping found"."""
    n, rate, ch = len(tl), tl.rate, tl.channels
    a, b = max(0, a), min(n, b)
    if a >= b:
        raise ValueError("there is no sound selected")
    p = _order(rate)
    maxlen = max(MIN_RUN, min(round(rate * max_ms / 1000), 1024))
    reader = Reader(tl)
    pieces = _pieces(a, b)
    margin = 2 * (maxlen + p) + 16
    nba = -(-(b - a) // H)
    pad = p + 2

    def find(i: int) -> tuple[list[np.ndarray]]:
        ps, pe = pieces[i]
        raw = reader.window(ps - margin, pe - ps + 2 * margin)
        got = []
        for c in range(ch):
            y, _ = _clean(raw, c)
            for sign in (1.0, -1.0):
                s, _e, v = _flat_tops(sign * y)
                got.append(v[(s >= margin) & (s < margin + pe - ps)])
        return (got,)

    seen: list[list[np.ndarray]] = [[] for _ in range(2 * ch)]
    for k, (got,) in enumerate(_in_order(find, len(pieces))):
        for j, v in enumerate(got):
            if len(v):
                seen[j].append(v)
        if progress:
            progress(0.3 * (k + 1) / len(pieces))
    levels = [[_clip_levels(seen[2 * c + k], tolerance) for k in range(2)] for c in range(ch)]
    if all(lev is None for ls in levels for lev in ls):
        raise ValueError("no clipping found")

    def work(i: int) -> tuple[np.ndarray]:
        ps, pe = pieces[i]
        k_lo = max(0, (ps - margin - a) // H)
        k_hi = min(nba, -(-(pe + margin - a) // H))
        s0 = a + k_lo * H - M - pad
        raw = reader.window(s0, (k_hi - k_lo) * H + 2 * M + 2 * pad)
        out = raw[ps - s0:pe - s0].copy()
        for c in range(ch):
            y, _ = _clean(raw, c)
            for k, sign in enumerate((1.0, -1.0)):
                mag = levels[c][k]
                if mag is None:
                    continue
                zy = sign * y
                s, e, v = _flat_tops(zy)
                at = np.abs(v - mag) <= tolerance * mag
                s, e = s[at], e[at]
                if not len(s):
                    continue
                cm = np.zeros(len(y) + 1, np.int8)  # samples that are part of a flat top
                np.add.at(cm, s, 1)
                np.add.at(cm, e, -1)
                con = np.cumsum(cm)[:-1] > 0
                s, e = _groups(s, e, p)
                keep = (e - s <= maxlen) & (s0 + s >= p) & (s0 + e + p <= n) & (e > ps - s0) & (s < pe - s0)
                s, e = s[keep], e[keep]
                if not len(s):
                    continue
                blk = np.clip((s0 + s - a) // H, 0, nba - 1)
                ub, inv = np.unique(blk, return_inverse=True)
                idx = (a + ub * H - M - s0)[:, None] + np.arange(FIT)[None, :]
                _ar, rac, mu, _fz = _fit(y[idx], p)
                # z = sign * (x - mu) must reach mag - sign * mu
                pos, val, _gid, _energy = _interp(y, s, e - s, rac[inv], mu[inv], np.full(len(s), sign),
                                                  mag - sign * mu[inv], con)
                inside = (pos >= ps - s0) & (pos < pe - s0)
                out[pos[inside] - (ps - s0), c] = val[inside].astype(np.float32)
        return (out,)

    return a, b, model.record((o for (o,) in _in_order(work, len(pieces))), b - a, rate, ch, scratch,
                              _scaled(progress, 0.3, 1.0))


def _hum_spectrum(tl: model.Timeline, a: int, b: int) -> tuple[np.ndarray, float] | None:
    """The power spectrum (1 for a full-scale sine; summed over channels, the mean of up to 8 stretches of about 43 s spread over frames a..b,
    each Hann windowed, padded to twice its length when under 22 s) from 0 to a little over HUM_TOP, and the Hz between its
    values. None when the selection is under half a second."""
    rate, n = tl.rate, b - a
    seg = min(n, 1 << round(math.log2(rate * 40)))
    if seg < rate // 2:
        return None
    count = max(1, min(8, n // seg))
    starts = [a + round(k * (n - seg) / (count - 1)) for k in range(count)] if count > 1 else [a]
    nfft = 1 << math.ceil(math.log2(seg * (2 if seg < 1 << 20 else 1)))  # padded to twice its length when short
    kmax = int((HUM_TOP + 10) * nfft / rate) + 2
    win = np.hanning(seg + 1)[:-1]
    reader = Reader(tl)

    def work(i: int) -> tuple[np.ndarray]:
        x = reader.window(starts[i], seg)
        p = np.zeros(kmax)
        for c in range(tl.channels):
            col = x[:, c].astype(np.float64)
            col[~np.isfinite(col)] = 0.0
            s = np.fft.rfft(col * win, nfft)[:kmax]
            p += s.real ** 2 + s.imag ** 2
        return (p,)

    total = sum(r[0] for r in _in_order(work, count, 3))
    return total / count * (2 / win.sum()) ** 2, rate / nfft


def _contrast(power: np.ndarray, df: float) -> tuple[np.ndarray, np.ndarray]:
    """The level of every value in dB and how far it stands above the mean level (in dB) of the values between 0.6
    and 4 Hz either side of it."""
    level = 10 * np.log10(power + HUM_FLOOR)
    near, far = max(2, round(0.6 / df)), max(4, round(4.0 / df))
    s = np.concatenate([[0.0], np.cumsum(level)])
    k = np.arange(len(level))
    lo, hi = np.clip(k - far, 0, len(level)), np.clip(k - near + 1, 0, len(level))
    lo2, hi2 = np.clip(k + near, 0, len(level)), np.clip(k + far + 1, 0, len(level))
    count = (hi - lo) + (hi2 - lo2)
    mean = ((s[hi] - s[lo]) + (s[hi2] - s[lo2])) / np.maximum(count, 1)
    out = np.where(count > far, level - mean, 0.0)
    out[: far + 1] = 0.0
    return level, out


def _lines(level: np.ndarray, c: np.ndarray, df: float, base: float, wide: float, drift: float, least: float = HUM_DB
           ) -> dict[int, tuple[float, float]]:
    """{harmonic number: (frequency, contrast)} for the harmonics of `base` that stand out: the strongest peak within
    wide + drift * number Hz of the number times `base`, if it is a peak and rises `least` dB above its surroundings."""
    found = {}
    h = 1
    while h * base <= HUM_TOP:
        centre, tol = h * base, wide + drift * h
        lo, hi = max(1, int((centre - tol) / df)), int((centre + tol) / df) + 1
        if hi >= len(c) - 1:
            break
        k = lo + int(np.argmax(c[lo:hi]))
        if c[k] >= least and c[k] >= c[k - 1] and c[k] >= c[k + 1]:
            l0, l1, l2 = level[k - 1], level[k], level[k + 1]
            den = l0 - 2 * l1 + l2
            shift = 0.5 * (l0 - l2) / den if den < 0 else 0.0
            found[h] = ((k + float(np.clip(shift, -0.5, 0.5))) * df, float(c[k]))
        h += 1
    return found


def _refine(found: dict[int, tuple[float, float]]) -> float:
    """The fundamental the lines fit best. Lines further from their harmonic of the median guess than 0.02 Hz plus
    0.01 Hz a number (some other sound that happens to be near) are dropped from `found`; the rest give the base by
    least squares through the origin. Where none fits the median (two lines that disagree), the strongest is trusted."""
    def off(guess: float) -> list[int]:
        return [h for h in found if abs(found[h][0] - h * guess) > 0.02 + 0.01 * h]
    away = off(float(np.median([found[h][0] / h for h in found])))
    if len(away) == len(found):
        best = max(found, key=lambda h: found[h][1])
        away = off(found[best][0] / best)
    for h in away:
        del found[h]
    hs = np.array(list(found))
    fs = np.array([found[h][0] for h in found])
    return float((hs * fs).sum() / (hs * hs).sum())


def _hum(tl: model.Timeline, a: int, b: int, base: float | None) -> tuple[float, dict[int, tuple[float, float]]] | None:
    spec = _hum_spectrum(tl, a, b)
    if spec is None:
        return None
    power, df = spec
    level, c = _contrast(power, df)

    def best_of(cands: list[float], wide: float, drift: float, least: float) -> tuple[float, dict] | None:
        best = None
        for f in cands:
            found = _lines(level, c, df, f, wide, drift, least)
            if not found:
                continue
            found = _lines(level, c, df, _refine(found), wide, drift, least) or found
            score = sum(min(v[1], 40.0) for v in found.values())
            if best is None or score > best[0]:
                best = (score, _refine(found), found)
        return best and best[1:]

    def peaks(centre: float, reach: float, least: float) -> list[float]:
        out = []
        for h in (1, 2, 3, 4):
            k0, k1 = int((centre - reach) * h / df), int((centre + reach) * h / df) + 2
            if k1 < len(c) - 1:
                out += [(k0 + int(k)) * df / h for k in np.argsort(c[k0:k1])[::-1][:4] if c[k0 + k] >= least]
        return out

    if base is not None:
        got = best_of([float(base)], 0.2, 0.02, HUM_DB)
        return got if got and (len(got[1]) > 1 or max(v[1] for v in got[1].values()) >= 25.0) else None
    # Mains is within 0.25 Hz of its name, where faint lines that agree on one fundamental are enough ...
    near = [best_of(peaks(name, 0.25, HUM_FAINT), 0.05, 0.02, HUM_FAINT) for name in (50.0, 60.0)]
    sums = [sum(min(v[1], 40.0) - 9.0 for v in g[1].values()) if g and abs(g[0] - name) <= 0.3
            and (len(g[1]) > 1 or max(v[1] for v in g[1].values()) >= 25.0) else 0.0 for g, name in zip(near, (50.0, 60.0), strict=True)]
    if max(sums) >= 10.0:
        return near[int(np.argmax(sums))]
    # ... and further off (a tape or a record played at another speed) three must stand out, or it is a note
    got = best_of(peaks(50.0, 1.5, HUM_DB) + peaks(60.0, 1.5, HUM_DB), 0.05, 0.02, HUM_DB)
    if not got or len(got[1]) <= 2:
        return None
    # a short note's own overtones can be three such lines, so a short selection has to agree with 50 or 60
    short = b - a < HUM_OFF_SECONDS * tl.rate
    return None if short and min(abs(got[0] - 50.0), abs(got[0] - 60.0)) > 0.3 else got


def find_hum(tl: model.Timeline, a: int, b: int) -> tuple[float, list[int]] | None:
    """(base, harmonic numbers) of the mains hum in frames a..b: the fundamental within 48.5 to 51.5 or 58.5 to
    61.5 Hz to about 0.01 Hz, and the harmonics up to 1 kHz that stand out from their surroundings: 10.5 dB or more
    where they agree on a fundamental within 0.25 Hz of 50 or 60 (a lone line 25 dB), and three lines of 15 dB
    further off (more than 0.3 Hz off only in selections of HUM_OFF_SECONDS or more). None when there is none, or
    the selection is under half a second."""
    n = len(tl)
    a, b = max(0, a), min(n, b)
    if a >= b:
        return None
    got = _hum(tl, a, b, None)
    return None if got is None else (got[0], sorted(got[1]))


def _spread(v: np.ndarray, sigma: float) -> tuple[np.ndarray, np.ndarray]:
    """`v` (its last axis the blocks) summed under a bell of `sigma` blocks around each block (three running sums,
    so any width costs the same; infinite: the plain sum), and the bell's height 0, 1... HOLE blocks from its middle."""
    if math.isinf(sigma):
        return np.broadcast_to(v.sum(-1, keepdims=True), v.shape), np.ones(HOLE + 1)
    r = max(1, round((math.sqrt(4 * sigma * sigma + 1) - 1) / 2))
    n = v.shape[-1]
    x = np.zeros((*v.shape[:-1], n + 6 * r + 1), v.dtype)
    x[..., 3 * r + 1:3 * r + 1 + n] = v
    for _ in range(3):
        np.cumsum(x, axis=-1, out=x)
        x[..., r + 1:-r] = x[..., 2 * r + 1:] - x[..., :-2 * r - 1]
        x[..., :r + 1] = 0
        x[..., -r:] = 0
    one = np.ones(2 * r + 1)
    bell = np.convolve(np.convolve(one, one), one)
    return x[..., 3 * r + 1:3 * r + 1 + n], bell[3 * r:3 * r + HOLE + 1]


def _follow(z: np.ndarray, ok: np.ndarray, sigma: float) -> tuple[np.ndarray, np.ndarray]:
    """What stays of `z` (..., blocks) around each block, and the same told from the other blocks alone (those within
    HOLE left out). Blocks far off the rest, where a note sounds at the hum's pitch, count for little."""
    w = np.broadcast_to(ok.astype(float), z.shape)
    for _ in range(3):
        g = _spread(w * z, sigma)[0] / np.maximum(_spread(w, sigma)[0], 1e-9)
        r = np.abs(z - g)
        usual = 1.5 * np.quantile(r[..., ok], 0.3, axis=-1, keepdims=True) + 1e-9
        w = ok / np.maximum(1.0, r / usual) ** 2
    (top, bell), (under, _) = _spread(w * z, sigma), _spread(w, sigma)
    top2, under2 = top - bell[0] * w * z, under - bell[0] * w
    for k in range(1, HOLE + 1):
        for v, out in ((w * z, top2), (w, under2)):
            out[..., k:] -= bell[k] * v[..., :-k]
            out[..., :-k] -= bell[k] * v[..., k:]
    held = np.where(under2 > 1e-6 * bell[0], top2 / np.maximum(under2, 1e-6 * bell[0]), 0)
    return top / np.maximum(under, 1e-9), held


def _steady(z: np.ndarray, ok: np.ndarray, hs: np.ndarray, sure: np.ndarray) -> tuple[np.ndarray, float, np.ndarray]:
    """The hum's course from `z` (lines, channels, blocks), the strength and phase each block shows at every multiple
    of the fundamental: (the course, how far the fundamental was off in Hz, which lines are really there).

    Each line is averaged over as long a stretch as tells a block best from its neighbours: long for a steady hum,
    whose measure gets finer the longer it is, short for one that wanders. A line the search was not `sure` of counts
    when that beats taking it for silence by far."""
    n = z.shape[-1]
    k = np.arange(n) + 0.5
    off = 0.0
    loud = 1.5 * np.median(np.abs(z[..., ok]), axis=-1, keepdims=True) + 1e-9
    y = ok * z / np.maximum(1.0, np.abs(z) / loud) ** 2  # for the turning: no single loud note counts for much
    for lag in (10, 100, 600):  # how much the lines turn in 1, 10 and 60 s: each step finer than the one before
        if lag > n // 2:
            break
        p = (np.conj(y[..., :-lag]) * y[..., lag:]).sum((1, 2))[sure]
        h = hs[sure]
        d = float((np.angle(p) * h * np.abs(p)).sum() / max((h * h * np.abs(p)).sum(), 1e-300)) / (2 * math.pi * lag * BLOCK)
        off += d
        y = y * np.exp(-2j * math.pi * d * BLOCK * hs[:, None] * k)[:, None]
    z = z * np.exp(-2j * math.pi * off * BLOCK * hs[:, None] * k)[:, None]
    spans = [t for t in SPANS if t * 4 <= n * BLOCK] or [n * BLOCK / 4]
    spans.append(math.inf)
    mid = max(i for i, t in enumerate(spans) if t <= 8 or i == 0)

    def line(j: int) -> tuple[np.ndarray, bool]:
        """Line j's course over the span that suits it best, and whether it is there."""
        tries = [_follow(z[j], ok, t / BLOCK) for t in spans]
        far = [np.abs(z[j] - held)[..., ok] for _course, held in tries]
        usual = 2 * np.median(far[mid], axis=-1, keepdims=True) + 1e-9

        def cost(e: np.ndarray) -> float:
            return float(np.where(e < usual, e * e, 2 * usual * e - usual * usual).sum())
        costs = [cost(e) for e in far]
        best = int(np.argmin(costs))
        return tries[best][0], costs[best] < (1.0 if sure[j] else 0.25) * cost(np.abs(z[j][..., ok]))

    lines = list(_in_order(line, len(hs)))
    there = np.array([t for _course, t in lines])
    return np.stack([course for course, _t in lines]) * there[:, None, None], off, there


def dehum(tl: model.Timeline, a: int, b: int, base: float | None = None, *, scratch: Path,
          progress: Callable[[float], None] | None = None) -> tuple[int, int, model.Source]:
    """The mains hum taken out of frames a..b: each of its lines (`find_hum`, and the harmonics between them that turn
    out to be there) is measured every tenth of a second, followed through the notes that cross it, and taken away.
    Nothing is filtered, so the music at the same pitches stays. `base` (Hz, within about 0.2) skips the search for
    the fundamental. Up to 10 s either side help the measuring, and the sound is blended with the untouched over 5 ms
    at both ends. Digital silence stays silent. ValueError "no hum found" when there is none."""
    n, rate, ch = len(tl), tl.rate, tl.channels
    a, b = max(0, a), min(n, b)
    if a >= b:
        raise ValueError("there is no sound selected")
    got = _hum(tl, a, b, base)
    if got is None:
        raise ValueError("no hum found")
    f0, found = got
    top = max(HUM_MORE, max(found) * f0 + 1)
    hs = np.array([h for h in range(1, int(top / f0) + 1) if h * f0 < 0.45 * rate])
    if not len(hs):
        raise ValueError("no hum found")
    sure = np.isin(hs, list(found))
    ramp = round(rate * 0.005)
    first, last = max(0, a - ramp), min(n, b + ramp)
    half = max(1, round(rate * BLOCK / 2))
    size = 2 * half
    start, end = max(0, first - 10 * rate), min(n, last + 10 * rate)
    count = -(-(end - start) // size)
    groups = -(-count // GROUP)
    reader = Reader(tl)
    t = np.arange(size) / rate
    wave = np.exp(-2j * math.pi * np.outer(t, hs * f0))
    # each block is seen through a Hann window twice its length, half a block over either side: sound at other pitches
    # leaks into it far less than into a plain cut, and the hum's other lines still cancel out
    long = np.exp(-2j * math.pi * np.outer((np.arange(2 * size) - half) / rate, hs * f0)) * np.hanning(2 * size + 1)[:-1, None]
    waves = (np.concatenate([long.real, long.imag], axis=1) * (2 / size)).reshape(4, half, -1)

    def clean(x: np.ndarray) -> np.ndarray:
        return np.where(np.isfinite(x), x, 0.0).astype(np.float64)

    def measure(i: int) -> tuple[np.ndarray, np.ndarray]:
        x = clean(reader.window(start + i * GROUP * size - half, (GROUP + 1) * size)).T.reshape(ch, 2 * GROUP + 2, half)
        m = sum(x[:, q:q + 2 * GROUP:2] @ waves[q] for q in range(4))
        sounds = x.any((0, 2))
        return m[..., :len(hs)] + 1j * m[..., len(hs):], np.all([sounds[q:q + 2 * GROUP:2] for q in range(4)], axis=0)

    seen = []
    for i, part in enumerate(_in_order(measure, groups)):
        seen.append(part)
        if progress:
            progress(0.4 * (i + 1) / groups)
    z = np.concatenate([p[0] for p in seen], axis=1)[:, :count].transpose(2, 0, 1)
    ok = np.concatenate([p[1] for p in seen])[:count]
    ok &= start + (np.arange(count) + 1) * size + half <= n  # the rest look past the end of the sound
    if ok.sum() < 2:
        raise ValueError("no hum found")
    at = np.arange(count + GROUP) * (size / rate)  # where each block starts (s)
    turn = np.exp(2j * math.pi * np.outer(hs * f0, at))  # the carriers there
    course, off, there = _steady(z * np.conj(turn[:, None, :count]), ok, hs, sure)
    if not there.any():
        raise ValueError("no hum found")
    keep = np.flatnonzero(there)
    # the hum's course at the blocks' edges, back on the carriers as they were measured
    edge = np.empty((len(keep), ch, count + 1), complex)
    edge[..., 1:-1] = (course[keep, :, 1:] + course[keep, :, :-1]) / 2
    edge[..., 0], edge[..., -1] = course[keep, :, 0], course[keep, :, -1]
    edge *= np.exp(2j * math.pi * off * BLOCK * np.outer(hs[keep], np.arange(count + 1)))[:, None]
    rise = (np.arange(size) / size)[:, None]
    back = np.conj(wave[:, keep])
    shape = np.concatenate([back.real * (1 - rise), -back.imag * (1 - rise), back.real * rise, -back.imag * rise],
                           axis=1).T.astype(np.float32, order="C")

    def mend(i: int) -> tuple[np.ndarray]:
        """Group i less its hum, cut to first..last."""
        s = start + i * GROUP * size
        lo, hi = max(s, first), min(s + GROUP * size, last)
        if lo >= hi:
            return (np.empty((0, ch), np.float32),)
        k = i * GROUP + np.arange(GROUP)
        k0, k1 = np.minimum(k, count), np.minimum(k + 1, count)
        x = reader.window(s - QUIET, GROUP * size + 2 * QUIET)
        ends = [(u, v, x[QUIET + u - s:QUIET + v - s].astype(np.float64)) for u, v in ((lo, min(hi, a)), (max(lo, b), hi)) if u < v]
        if not math.isfinite(float(x.sum(dtype=np.float64))):
            x[~np.isfinite(x)] = 0.0
        on = turn[keep[:, None], k]
        for c in range(ch):
            p, q = edge[:, c, k0] * on, edge[:, c, k1] * on
            parts = np.concatenate([p.real, p.imag, q.real, q.imag]).T.astype(np.float32, order="C")
            hum = np.einsum("bk,kt->bt", parts, shape).ravel()  # not @: BLAS's own threads would fight with ours
            zero = x[:, c] == 0
            if np.count_nonzero(zero) >= QUIET:  # digital silence (QUIET zeros or more) holds no hum, and gets none
                turns = np.flatnonzero(np.diff(np.concatenate([[False], zero, [False]])))
                for u, v in zip(turns[::2], turns[1::2], strict=True):
                    if v - u >= QUIET:
                        hum[max(0, u - QUIET):max(0, v - QUIET)] = 0
            x[QUIET:-QUIET, c] -= hum
        y = x[QUIET + lo - s:QUIET + hi - s]
        for u, v, orig in ends:  # the 5 ms at each end blends with the untouched sound
            f = np.arange(u, v)
            fade = np.clip(np.minimum((f - a + ramp + 1) / (ramp + 1), (b + ramp - f) / (ramp + 1)), 0, 1)
            orig = np.where(np.isfinite(orig), orig, y[u - lo:v - lo])
            y[u - lo:v - lo] = orig * (1 - fade)[:, None] + y[u - lo:v - lo] * fade[:, None]
        return (y,)

    return first, last, model.record((y for (y,) in _in_order(mend, groups) if len(y)), last - first, rate, ch, scratch,
                                     _scaled(progress, 0.4, 1.0))
