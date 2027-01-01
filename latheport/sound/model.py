"""The sound editor's model: sources that are never written, a peak cache per source, and an edit list over them.

- A `Source` is a file as it is. A 16-bit or 32-bit integer or 32-bit float PCM WAV is read in place (memory-
  mapped); anything else is decoded once by reelport into a float32 scratch file, on several threads (each decodes
  its own piece from an exact-frame seek), and memory-mapped.
- Peaks: min and max per FINE frames and per COARSE frames, made while the source is read. Any view is drawn from
  the coarsest level finer than a screen column, so an hour draws in milliseconds.
- A `Timeline` is a tuple of clips (pieces of sources). Edits build a new tuple; undo and redo keep the old ones,
  so they cost nothing and the sources are never touched.

Timings on one hour of 48 kHz stereo (benchmarks/sound/spike.py, work/m19b/spike.md): a WAV opens to a full
waveform in 0.58 s and an MP3 in 1.83 s on 12 threads; the whole hour draws in 8 ms; a cut takes under 0.1 ms.
"""

from __future__ import annotations

import os
import struct
import tempfile
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import rack as fxrack

FINE = 256
COARSE = 65536
CHUNK = 1 << 20  # frames per read


@dataclass(eq=False)
class Source:
    path: Path
    rate: int
    channels: int
    frames: np.ndarray  # (n, channels): int16, int32 or float32, memory-mapped
    scale: float  # a sample times this is -1..1
    fine: np.ndarray  # (ceil(n / FINE), channels, 2) float32 min and max
    coarse: np.ndarray  # (ceil(n / COARSE), channels, 2)
    bits: int  # as stored in the file (0 when the decoder doesn't say)

    def __len__(self) -> int:
        return len(self.frames)

    def whole(self) -> tuple[Clip, ...]:
        """All of it, as a timeline's clips."""
        return (Clip(self, 0, len(self)),) if len(self) else ()


def wav_format(path: Path) -> tuple[int, int, int, int, int, int] | None:
    """(format tag, channels, rate, bits, data offset, data bytes) of a WAV file; None if it isn't one."""
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:] != b"WAVE":
            return None
        fmt = None
        while True:
            h = f.read(8)
            if len(h) < 8:
                return None
            cid, size = struct.unpack("<4sI", h)
            if cid == b"fmt ":
                body = f.read(size)
                tag, channels, rate = struct.unpack("<HHI", body[:8])
                bits = struct.unpack("<H", body[14:16])[0]
                if tag == 0xFFFE and len(body) >= 40:  # WAVE_FORMAT_EXTENSIBLE: the sub-format's first two octets
                    tag = struct.unpack("<H", body[24:26])[0]
                fmt = (tag, channels, rate, bits)
                if size & 1:
                    f.seek(1, 1)
            elif cid == b"data":
                if fmt is None:
                    return None
                end = os.path.getsize(path)
                return (*fmt, f.tell(), min(size, end - f.tell()))
            else:
                f.seek(size + (size & 1), 1)


def peaks(block: np.ndarray, scale: float) -> np.ndarray:
    """(ceil(len / FINE), channels, 2) min and max per FINE frames of `block`, times `scale`."""
    n = len(block) // FINE * FINE
    ch = block.shape[1]
    rows = -(-len(block) // FINE)
    out = np.empty((rows, ch, 2), np.float32)
    for c in range(ch):
        # one channel at a time, made contiguous: reducing the middle axis of (n, FINE, ch) is 19x slower
        col = np.ascontiguousarray(block[:, c])
        if n:
            r = col[:n].reshape(-1, FINE)
            out[: n // FINE, c, 0] = r.min(axis=1)
            out[: n // FINE, c, 1] = r.max(axis=1)
        if n < len(block):
            out[-1, c, 0] = col[n:].min()
            out[-1, c, 1] = col[n:].max()
    out *= scale
    return out


def coarsen(fine: np.ndarray) -> np.ndarray:
    k = COARSE // FINE
    rows = -(-len(fine) // k)
    pad = rows * k - len(fine)
    lo = np.concatenate([fine[:, :, 0], np.full((pad, fine.shape[1]), np.inf, np.float32)])
    hi = np.concatenate([fine[:, :, 1], np.full((pad, fine.shape[1]), -np.inf, np.float32)])
    ch = fine.shape[1]
    return np.stack([lo.reshape(rows, k, ch).min(axis=1), hi.reshape(rows, k, ch).max(axis=1)], axis=2)


IN_PLACE = {(1, 16): ("<i2", 1 / 32768), (1, 32): ("<i4", 1 / 2147483648), (3, 32): ("<f4", 1.0)}


def open_source(path: str | os.PathLike[str], scratch: Path, threads: int | None = None,
                progress: Callable[[float], None] | None = None, track: int | None = None) -> Source:
    """Opens a file as a source: a PCM WAV in place, anything else decoded into `scratch`. `track`: which of the file's
    sound tracks, by its id (None: the first)."""
    path = Path(path)
    fmt = wav_format(path) if path.suffix.lower() in (".wav", ".wave") else None
    if fmt and (fmt[0], fmt[3]) in IN_PLACE:
        tag, ch, rate, bits, off, size = fmt
        dtype, scale = IN_PLACE[(tag, bits)]
        n = size // (ch * bits // 8)
        frames = np.memmap(path, dtype=dtype, mode="r", offset=off, shape=(n, ch)) if n else np.zeros((0, ch), dtype)
        parts = []
        for i in range(0, n, CHUNK):
            parts.append(peaks(frames[i:i + CHUNK], scale))
            if progress:
                progress(min(1.0, (i + CHUNK) / n))
        fine = np.concatenate(parts) if parts else np.zeros((0, ch, 2), np.float32)
        return Source(path, rate, ch, frames, scale, fine, coarsen(fine), bits)
    return _decode(path, scratch, threads or max(1, (os.cpu_count() or 4) * 3 // 4), progress, track)


def _decode(path: Path, scratch: Path, threads: int, progress: Callable[[float], None] | None, track: int | None = None) -> Source:
    import reelport

    from .. import engines
    engines.to_reelport()
    first = reelport.SoundReader(path, track)
    rate, ch, bits = first.rate, first.channels, int(first.info.get("bits") or 0)
    estimate = int(first.info["duration"] * rate)
    step = max(COARSE, estimate // threads // COARSE * COARSE)  # pieces of whole COARSE blocks
    starts = [0] + [i * step for i in range(1, threads) if i * step < estimate]
    scratch.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(".f32", f"{path.stem[:40]}-", scratch)  # never one that is still in use
    os.close(fd)
    raw = Path(name)
    done = [0] * len(starts)

    def piece(k: int) -> tuple[int, np.ndarray]:
        start, end = starts[k], (starts[k + 1] if k + 1 < len(starts) else None)
        r = first if k == 0 else reelport.SoundReader(path, track)
        if start:
            r.seek(start)
        buf = np.empty((CHUNK, ch), np.float32)
        parts, at = [], start
        fd = os.open(raw, os.O_WRONLY | getattr(os, "O_BINARY", 0))
        try:
            while end is None or at < end:
                got = r.read_into(buf, CHUNK if end is None else min(CHUNK, end - at))
                if not got:
                    break
                os.lseek(fd, at * ch * 4, 0)
                os.write(fd, buf[:got].tobytes())
                parts.append(peaks(buf[:got], 1.0))
                at += got
                done[k] = at - start
                if progress and estimate:
                    progress(min(1.0, sum(done) / estimate))
        finally:
            os.close(fd)
            r.close()
        return at, (np.concatenate(parts) if parts else np.zeros((0, ch, 2), np.float32))

    with ThreadPoolExecutor(len(starts)) as pool:
        results = list(pool.map(piece, range(len(starts))))
    for k, (at, _) in enumerate(results[:-1]):
        if at != starts[k + 1]:  # a piece ended early: the file is shorter than its stated length
            raise OSError(f"{path.name}: the sound ends at {at / rate:.2f} s, before {starts[k + 1] / rate:.2f} s")
    n = results[-1][0]
    fine = np.concatenate([p for _, p in results])
    frames = np.memmap(raw, dtype=np.float32, mode="r", shape=(n, ch)) if n else np.zeros((0, ch), np.float32)
    return Source(path, rate, ch, frames, 1.0, fine, coarsen(fine), bits)


@dataclass(frozen=True)
class Clip:
    """`length` frames of `source` from `start`, times an envelope: `gain` times every ramp in `ramps`. A ramp
    (g0, g1) is a straight line from g0 at the clip's first frame to g1 one frame past its last, so a piece cut
    from it is again a straight line (`sub`), and fades and gain never touch the source."""
    source: Source
    start: int
    length: int
    gain: float = 1.0
    ramps: tuple[tuple[float, float], ...] = ()

    @property
    def plain(self) -> bool:
        return self.gain == 1.0 and not self.ramps

    @property
    def steady(self) -> bool:
        """The same gain on every frame."""
        return all(g0 == g1 for g0, g1 in self.ramps)

    def sub(self, s: int, e: int) -> Clip:
        """Frames s..e of this clip (counted from its start), with the envelope they had."""
        n = self.length
        ramps = tuple((g0 + (g1 - g0) * s / n, g0 + (g1 - g0) * e / n) for g0, g1 in self.ramps)
        return Clip(self.source, self.start + s, e - s, self.gain, ramps)

    def envelope(self, i: np.ndarray) -> np.ndarray:
        """The envelope at clip frames `i` (float64)."""
        env = np.full(len(i), self.gain, np.float64)
        for g0, g1 in self.ramps:
            env *= g0 + (g1 - g0) * (i / self.length)
        return env

    def times(self, ramp: tuple[float, float] | None = None, gain: float = 1.0) -> Clip:
        """This clip with its envelope multiplied by `gain` and by `ramp` (over the clip)."""
        ramps = self.ramps if ramp is None else self.ramps + (ramp,)
        return Clip(self.source, self.start, self.length, self.gain * gain, ramps)

    def samples(self, s: int, e: int) -> np.ndarray:
        """Clip frames s..e as float32 with the envelope applied."""
        x = self.source.frames[self.start + s:self.start + e].astype(np.float32)
        if self.plain:
            if self.source.scale != 1.0:
                x *= np.float32(self.source.scale)
            return x
        # the envelope times the source's scale, in one pass; each line from its value at s, so the frame numbers
        # counted in float32 stay small and exact
        k = np.arange(e - s, dtype=np.float32)
        env = np.full(e - s, self.gain * self.source.scale, np.float32)
        for g0, g1 in self.ramps:
            step = (g1 - g0) / self.length
            line = k * np.float32(step)
            line += np.float32(g0 + step * s)
            env *= line
        x *= env[:, None]
        return x


class Timeline:
    """A tuple of clips with undo and redo. Frames are counted along the timeline."""

    def __init__(self, source: Source) -> None:
        self._empty = (source.rate, source.channels)  # what it is when nothing is left in it
        self.clips: tuple[Clip, ...] = (Clip(source, 0, len(source)),) if len(source) else ()
        self._undo: list[tuple[Clip, ...]] = []
        self._redo: list[tuple[Clip, ...]] = []

    def __len__(self) -> int:
        return sum(c.length for c in self.clips)

    @property
    def rate(self) -> int:
        return self.clips[0].source.rate if self.clips else self._empty[0]

    @property
    def channels(self) -> int:
        return self.clips[0].source.channels if self.clips else self._empty[1]

    def _set(self, clips: tuple[Clip, ...]) -> None:
        self._empty = (self.rate, self.channels)
        self._undo.append(self.clips)
        self._redo.clear()
        self.clips = clips

    @classmethod
    def of(cls, rate: int, channels: int, clips: tuple[Clip, ...]) -> Timeline:
        t = cls.__new__(cls)
        t._empty, t.clips, t._undo, t._redo = (rate, channels), clips, [], []
        return t

    def snapshot(self) -> Timeline:
        """The timeline as it is now, for reading on another thread while this one is edited (shares the clips)."""
        return Timeline.of(self.rate, self.channels, self.clips)

    def can_undo(self) -> bool:
        return bool(self._undo)

    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> None:
        if self._undo:
            self._redo.append(self.clips)
            self.clips = self._undo.pop()

    def redo(self) -> None:
        if self._redo:
            self._undo.append(self.clips)
            self.clips = self._redo.pop()

    def slice(self, a: int, b: int) -> tuple[Clip, ...]:
        """The clips covering timeline frames a..b."""
        out, at = [], 0
        for c in self.clips:
            s, e = max(a, at), min(b, at + c.length)
            if s < e:
                out.append(c.sub(s - at, e - at) if (s, e) != (at, at + c.length) else c)
            at += c.length
        return tuple(out)

    def delete(self, a: int, b: int) -> None:
        """Takes frames a..b out."""
        a, b = max(0, a), min(len(self), b)
        if a < b:
            self._set(self.slice(0, a) + self.slice(b, len(self)))

    def insert(self, at: int, clips: tuple[Clip, ...]) -> None:
        """Puts `clips` in at frame `at`."""
        self.replace(at, at, clips)

    def replace(self, a: int, b: int, clips: tuple[Clip, ...]) -> None:
        """Puts `clips` (from slice or Source.whole, maybe another timeline's) in place of frames a..b (a == b: in at
        a), as one edit."""
        a, b = max(0, min(len(self), a)), max(0, min(len(self), b))
        if any(c.source.rate != self.rate or c.source.channels != self.channels for c in clips):
            raise ValueError("pasted sound has another rate or channel count")
        if clips or a < b:
            self._set(self.slice(0, a) + clips + self.slice(max(a, b), len(self)))

    def become(self, source: Source) -> None:
        """All of it is now `source`, which may have another rate or channel count (one edit, undone as any)."""
        self._set(source.whole())

    def keep(self, a: int, b: int) -> None:
        """Takes out everything but frames a..b."""
        clips = self.slice(max(0, a), b)
        if clips and clips != self.clips:
            self._set(clips)

    def _shape(self, a: int, b: int, ramp: tuple[float, float] | None, gain: float = 1.0) -> None:
        """Multiplies the envelope of frames a..b by `gain` and by `ramp` (a line from ramp[0] at a to ramp[1] at b)."""
        a, b = max(0, a), min(len(self), b)
        if a >= b:
            return
        mid, at = [], a
        for c in self.slice(a, b):
            r = None
            if ramp is not None:
                g0, g1 = ramp
                r = (g0 + (g1 - g0) * (at - a) / (b - a), g0 + (g1 - g0) * (at + c.length - a) / (b - a))
            mid.append(c.times(r, gain))
            at += c.length
        self._set(self.slice(0, a) + tuple(mid) + self.slice(b, len(self)))

    def amplify(self, a: int, b: int, gain: float) -> None:
        """Frames a..b times `gain` (0 or more)."""
        if gain < 0:
            raise ValueError("gain is 0 or more")
        self._shape(a, b, None, gain)

    def fade_in(self, a: int, b: int) -> None:
        """Frames a..b rise from silence (a straight line in level)."""
        self._shape(a, b, (0.0, 1.0))

    def fade_out(self, a: int, b: int) -> None:
        """Frames a..b fall to silence."""
        self._shape(a, b, (1.0, 0.0))

    def peak(self, a: int = 0, b: int | None = None) -> float:
        """The largest absolute sample in frames a..b. Each clip's whole blocks are judged from the stored min and max:
        a block's peak times the larger end of every envelope line is a ceiling for it (a straight line that stays
        on one side of 0 is largest at an end), and only blocks whose ceiling beats the best found are read sample
        by sample (none when the gain is the same throughout, where the ceiling is exact). Clip ends inside a block
        are read sample by sample."""
        b = len(self) if b is None else b
        top = 0.0
        for c in self.slice(a, b):
            first = -(-c.start // FINE)  # the clip's first whole block
            last = (c.start + c.length) // FINE
            edges = ((0, first * FINE - c.start), (last * FINE - c.start, c.length)) if last > first else ((0, c.length),)
            for s, e in edges:
                if e > s:
                    top = max(top, float(np.abs(c.samples(s, e)).max()))
            if last <= first:
                continue
            blk = c.source.fine[first:last]
            if c.steady:
                g = abs(c.gain) * float(np.prod([abs(g0) for g0, _ in c.ramps]))
                top = max(top, g * float(max(-blk[:, :, 0].min(), blk[:, :, 1].max())))
                continue
            ceil = np.maximum(-blk[:, :, 0].min(axis=1), blk[:, :, 1].max(axis=1)).astype(np.float64) * abs(c.gain)
            s0 = np.arange(first, last, dtype=np.float64) * FINE - c.start  # each block's first frame in the clip
            for g0, g1 in c.ramps:
                f0 = g0 + (g1 - g0) * s0 / c.length
                f1 = g0 + (g1 - g0) * (s0 + FINE - 1) / c.length
                ceil *= np.maximum(np.abs(f0), np.abs(f1))
            ceil *= 1 + 1e-6  # float32 rounding in the samples read
            for k in np.argsort(-ceil):
                if ceil[k] <= top:
                    break
                at = int(s0[k])
                top = max(top, float(np.abs(c.samples(at, at + FINE)).max()))
        return top

    def normalise(self, a: int, b: int, target: float) -> float:
        """Sets frames a..b's peak to `target` (linear, 1.0 = full scale); returns the gain used (1.0 when silent)."""
        p = self.peak(a, b)
        if p <= 0:
            return 1.0
        g = target / p
        self._shape(a, b, None, g)
        return g

    def view(self, a: float, b: float, columns: int) -> np.ndarray:
        """(columns, channels, 2) min and max of the frames under each of `columns` columns spanning a..b. Columns
        past the end hold 0."""
        out = np.zeros((columns, self.channels, 2), np.float32)
        if columns <= 0 or b <= a:
            return out
        out[:, :, 0], out[:, :, 1] = np.inf, -np.inf
        per = (b - a) / columns
        at = 0
        for c in self.clips:
            s, e = max(a, at), min(b, at + c.length)
            if s < e:
                c0 = int((s - a) / per)
                c1 = min(columns, int(np.ceil((e - a) / per)))
                # each column's frames within this clip, in source frames
                lo = np.clip(np.floor(a + np.arange(c0, c1) * per).astype(np.int64), int(s), None) - at + c.start
                hi = np.clip(np.floor(a + np.arange(c0 + 1, c1 + 1) * per).astype(np.int64), None, int(np.ceil(e)))
                hi = np.maximum(hi - at + c.start, lo + 1)
                self._fill(out[c0:c1], c, lo, hi, per)
            at += c.length
        empty = out[:, :, 0] > out[:, :, 1]
        out[empty] = 0
        return out

    @staticmethod
    def _fill(out: np.ndarray, c: Clip, lo: np.ndarray, hi: np.ndarray, per: float) -> None:
        src = c.source
        # the envelope at each column's middle (exact sample by sample when zoomed in that far)
        env = None if c.plain else c.envelope((lo + hi - 1) / 2 - c.start).astype(np.float32)
        if per >= COARSE:
            level, size = src.coarse, COARSE
        elif per >= FINE:
            level, size = src.fine, FINE
        else:
            level, size = None, 1
        for k in range(len(lo)):
            if level is None:
                seg = c.samples(lo[k] - c.start, hi[k] - c.start)
                mn, mx = seg.min(axis=0), seg.max(axis=0)
            else:
                seg = level[lo[k] // size:max((hi[k] - 1) // size + 1, lo[k] // size + 1)]
                mn, mx = seg[:, :, 0].min(axis=0), seg[:, :, 1].max(axis=0)
                if env is not None:
                    mn, mx = mn * env[k], mx * env[k]
            np.minimum(out[k, :, 0], mn, out=out[k, :, 0])
            np.maximum(out[k, :, 1], mx, out=out[k, :, 1])

    def frames(self, a: int, b: int) -> np.ndarray:
        """Timeline frames a..b as float32 -1..1 (for playing and saving)."""
        parts = [c.samples(0, c.length) for c in self.slice(a, b)]
        return np.concatenate(parts) if parts else np.zeros((0, self.channels), np.float32)


def render(tl: Timeline, a: int, b: int, rack: tuple, scratch: Path,
           progress: Callable[[float], None] | None = None) -> Source:
    """Timeline frames a..b through the effects `rack` as a new source."""
    return record(fxrack.stream(tl, a, b, rack), b - a, tl.rate, tl.channels, scratch, progress)


def through(raw: Path, rate: int, ch: int, rack: tuple, out: Path, check: Callable[[], None]) -> int:
    """The float32 samples in the file `raw` through the effects `rack` into the file `out`: how many frames. `check`
    is called between blocks and may raise to stop."""
    n = raw.stat().st_size // (4 * ch)
    if not n:
        out.write_bytes(b"")
        return 0
    frames = np.memmap(raw, dtype=np.float32, mode="r", shape=(n, ch))
    none = np.zeros((0, ch, 2), np.float32)  # nothing here is drawn
    tl = Timeline(Source(raw, rate, ch, frames, 1.0, none, none, 0))
    with open(out, "wb") as f:
        for x in fxrack.stream(tl, 0, n, rack):
            check()
            f.write(np.ascontiguousarray(x).data)
    return n


def record(blocks: Iterable[np.ndarray], n: int, rate: int, ch: int, scratch: Path,
           progress: Callable[[float], None] | None = None) -> Source:
    """`n` frames of sound made block by block (float32, frames x `ch`) as a source, its samples in a file in
    `scratch`. A failure (a full disk, or `progress` raising to cancel) leaves no file."""
    scratch.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(".f32", "made-", scratch)
    parts: list[np.ndarray] = []
    held: list[np.ndarray] = []  # frames whose peaks wait for a whole FINE block
    count = done = 0
    try:
        with os.fdopen(fd, "wb") as f:
            for x in blocks:
                f.write(np.ascontiguousarray(x).data)
                held.append(x)
                count += len(x)
                done += len(x)
                if count >= CHUNK or done == n:
                    block = np.concatenate(held)
                    whole = len(block) if done == n else len(block) // FINE * FINE
                    parts.append(peaks(block[:whole], 1.0))
                    held = [block[whole:]]
                    count -= whole
                if progress:
                    progress(min(1.0, done / n))
        if done != n:
            raise RuntimeError(f"{done} frames made, not {n}")
    except BaseException:
        os.unlink(name)
        raise
    fine = np.concatenate(parts) if parts else np.zeros((0, ch, 2), np.float32)
    frames = np.memmap(name, dtype=np.float32, mode="r", shape=(n, ch)) if n else np.zeros((0, ch), np.float32)
    return Source(Path(name), rate, ch, frames, 1.0, fine, coarsen(fine), 0)


def encode(x: np.ndarray, bits: int) -> np.ndarray:
    """float32 frames -1..1 as WAV sample bytes of `bits` (see save_wav). `x` may be changed."""
    if bits == -32:
        return x.astype("<f4")
    if bits == 16:  # float32 holds every 16-bit step exactly
        x *= np.float32(32768)
        np.round(x, out=x)
        np.clip(x, -32768, 32767, out=x)
        return x.astype("<i2")
    top = 2 ** (abs(bits) - 1)
    q = np.clip(np.round(x.astype(np.float64) * top), -top, top - 1).astype("<i4")
    return q.view(np.uint8).reshape(-1, 4)[:, :3] if bits == 24 else q


def remix(tl: Timeline, channels: int, scratch: Path, progress: Callable[[float], None] | None = None) -> Source:
    """The timeline with one channel (the mean of all) or two (of one: the same on both sides; of more: the first
    two)."""
    def blocks() -> Iterator[np.ndarray]:
        for i in range(0, len(tl), CHUNK):
            x = tl.frames(i, min(i + CHUNK, len(tl)))
            if channels == 1:
                yield x.mean(axis=1, keepdims=True, dtype=np.float64).astype(np.float32)
            else:
                yield np.repeat(x, 2, axis=1) if x.shape[1] == 1 else x[:, :2]
    return record(blocks(), len(tl), tl.rate, channels, scratch, progress)


class Dither:
    """Noise of one step's size, added before sound is rounded to 16 bits, so that what is quieter than a step turns
    into hiss instead of distortion that follows the sound. It has a triangular spread and is made of each random
    number less the one before, which moves it up where ears are dull. Sound that already is 16-bit (`needed`) is
    left alone, and so is silence."""

    def __init__(self, channels: int, seed: int = 16):
        self.rng = np.random.default_rng(seed)
        self.last = self.rng.random((1, channels), np.float32)

    @staticmethod
    def needed(tl: Timeline, bits: int, rack: tuple = ()) -> bool:
        return bits == 16 and (fxrack.active(rack) or any(not c.plain or not 0 < c.source.bits <= 16 for c in tl.clips))

    def __call__(self, x: np.ndarray) -> np.ndarray:
        r = np.concatenate([self.last, self.rng.random(x.shape, np.float32)])
        self.last = r[-1:]
        r = np.diff(r, axis=0)
        r *= np.float32(1 / 32768)
        r[~x.any(axis=1)] = 0
        r += x
        return r


def save_wav(tl: Timeline, out: str | os.PathLike[str], bits: int = 16,
             progress: Callable[[float], None] | None = None, rack: tuple = ()) -> None:
    """The timeline as a WAV of `bits` (16, 24 or 32-bit integer PCM, or -32 for 32-bit float), through the effects
    `rack` when one is on, dithered at 16 bits where the sound isn't 16-bit already. Without one, a clip whose source is
    stored at that very format is copied as stored, so a file saved with no edits is its source bit for bit."""
    if bits not in (16, 24, 32, -32):
        raise ValueError("bits is 16, 24, 32 or -32 (float)")
    width = abs(bits) // 8
    ch, n = tl.channels, len(tl)
    size = n * ch * width
    if size + 44 > 0xFFFFFFFF:
        raise ValueError("more than 4 GiB of sound: too big for a WAV file")
    tag = 3 if bits < 0 else 1
    same = {(16, "<i2"), (32, "<i4"), (-32, "<f4")}
    done = 0
    dither = Dither(ch) if Dither.needed(tl, bits, rack) else lambda x: x
    with open(out, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + size + (size & 1)) + b"WAVEfmt "
                + struct.pack("<IHHIIHH", 16, tag, ch, tl.rate, tl.rate * ch * width, ch * width, abs(bits)))
        f.write(b"data" + struct.pack("<I", size))
        if fxrack.active(rack):
            for x in fxrack.stream(tl, 0, n, rack):
                f.write(np.ascontiguousarray(encode(dither(x), bits)).tobytes())
                done += len(x)
                if progress and n:
                    progress(min(1.0, done / n))
        for c in (() if fxrack.active(rack) else tl.clips):
            stored = c.plain and (bits, c.source.frames.dtype.str.replace("=", "<")) in same
            for i in range(c.start, c.start + c.length, CHUNK):
                j = min(i + CHUNK, c.start + c.length)
                block = c.source.frames[i:j]
                if not stored:
                    block = encode(dither(c.samples(i - c.start, j - c.start)), bits)
                f.write(np.ascontiguousarray(block).tobytes())
                done += j - i
                if progress and n:
                    progress(min(1.0, done / n))
        if size & 1:
            f.write(b"\0")
