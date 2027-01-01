"""M19b spike: the sound editor's data model timed on one-hour files before anything is built wide.

    python benchmarks/sound/spike.py HOUR.wav HOUR.mp3 SCRATCH_DIR

The model under test:
- a source is the untouched file: a PCM WAV is read in place (memory-mapped), anything else is decoded once by
  reelport into a raw float32 scratch file next to the peak cache, also memory-mapped;
- a peak cache per source: min and max per 256 frames and per 65536 frames, built while the source is read;
- the edit list is a piece table (clips of a source's frames); a cut splits and drops pieces, undo keeps the old
  tuple, the source is never written;
- the waveform of any range is drawn from the coarsest peak level finer than a screen column, through the clips;
- the spectrogram is computed only for what is on screen (one FFT per column), never for the whole file.

Prints one line per measurement, as name: value.
"""

from __future__ import annotations

import ctypes
import struct
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import numpy as np

FINE, COARSE = 256, 65536
CHUNK = 1 << 20  # frames per read


class _Mem(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t)]


def memory() -> tuple[float, float]:
    """(private MB now, peak private MB) of this process."""
    m = _Mem()
    m.cb = ctypes.sizeof(m)
    k = ctypes.windll.psapi
    k.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Mem), wintypes.DWORD]
    k.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(m), m.cb)
    return m.PagefileUsage / 2**20, m.PeakPagefileUsage / 2**20


@dataclass
class Source:
    path: Path
    rate: int
    channels: int
    frames: np.ndarray  # (n, channels), int16 or float32, memory-mapped
    scale: float  # multiply a sample by this for -1..1
    fine: np.ndarray  # (n/FINE, channels, 2) float32 min/max
    coarse: np.ndarray


def _wav_data(path: Path) -> tuple[int, int, int, int]:
    """(rate, channels, data offset, data bytes) of a 16-bit PCM WAV."""
    with open(path, "rb") as f:
        head = f.read(12)
        assert head[:4] == b"RIFF" and head[8:] == b"WAVE"
        rate = channels = 0
        while True:
            cid, size = struct.unpack("<4sI", f.read(8))
            if cid == b"fmt ":
                fmt = f.read(size)
                tag, channels, rate = struct.unpack("<HHI", fmt[:8])
                assert tag == 1 and struct.unpack("<H", fmt[14:16])[0] == 16
            elif cid == b"data":
                return rate, channels, f.tell(), size
            else:
                f.seek(size + (size & 1), 1)


def _peaks(block: np.ndarray, scale: float) -> np.ndarray:
    """min/max per FINE frames of a block whose length is a multiple of FINE (or the last block)."""
    n = len(block) // FINE * FINE
    parts = []
    if n:
        # one channel at a time, made contiguous: reducing the middle axis of (n, FINE, channels) is 19x slower
        out = np.empty((n // FINE, block.shape[1], 2), np.float32)
        for c in range(block.shape[1]):
            r = np.ascontiguousarray(block[:n, c]).reshape(-1, FINE)
            out[:, c, 0] = r.min(axis=1)
            out[:, c, 1] = r.max(axis=1)
        parts.append(out * scale)
    if n < len(block):
        r = block[n:]
        parts.append((np.stack([r.min(axis=0), r.max(axis=0)], axis=1)[None].astype(np.float32)) * scale)
    return np.concatenate(parts) if parts else np.zeros((0, block.shape[1], 2), np.float32)


def _coarse(fine: np.ndarray) -> np.ndarray:
    k = COARSE // FINE
    n = len(fine) // k * k
    out = [np.stack([fine[:n, :, 0].reshape(-1, k, fine.shape[1]).min(axis=1),
                     fine[:n, :, 1].reshape(-1, k, fine.shape[1]).max(axis=1)], axis=2)] if n else []
    if n < len(fine):
        r = fine[n:]
        out.append(np.stack([r[:, :, 0].min(axis=0), r[:, :, 1].max(axis=0)], axis=1)[None])
    return np.concatenate(out)


def open_wav(path: Path) -> Source:
    rate, ch, off, size = _wav_data(path)
    frames = np.memmap(path, dtype="<i2", mode="r", offset=off, shape=(size // (2 * ch), ch))
    fine = np.concatenate([_peaks(frames[i:i + CHUNK], 1 / 32768) for i in range(0, len(frames), CHUNK)])
    return Source(path, rate, ch, frames, 1 / 32768, fine, _coarse(fine))


def open_decoded(path: Path, scratch: Path) -> Source:
    import reelport

    r = reelport.SoundReader(path)
    ch = r.channels
    buf = np.empty((CHUNK, ch), np.float32)
    peaks = []
    raw = scratch / (path.name + ".f32")
    n = 0
    with open(raw, "wb") as f:
        while got := r.read_into(buf, CHUNK):
            block = buf[:got]
            f.write(block.tobytes())
            peaks.append(_peaks(block, 1.0))
            n += got
    r.close()
    fine = np.concatenate(peaks)
    frames = np.memmap(raw, dtype=np.float32, mode="r", shape=(n, ch))
    return Source(path, r.rate, ch, frames, 1.0, fine, _coarse(fine))


def open_parallel(path: Path, scratch: Path, threads: int) -> Source:
    """open_decoded on `threads` threads: each decodes its own piece (a whole number of COARSE blocks) from a seek,
    writes it in place in the scratch file and makes its piece's peaks; the last piece reads to the end."""
    import os
    from concurrent.futures import ThreadPoolExecutor

    import reelport

    probe = reelport.SoundReader(path)
    rate, ch = probe.rate, probe.channels
    estimate = int(probe.info["duration"] * rate)
    probe.close()
    step = max(COARSE, estimate // threads // COARSE * COARSE)
    starts = [i * step for i in range(threads)]
    raw = scratch / (path.name + ".f32")
    with open(raw, "wb"):
        pass

    def piece(k: int) -> tuple[int, np.ndarray]:
        start = starts[k]
        end = starts[k + 1] if k + 1 < len(starts) else None
        r = reelport.SoundReader(path)
        if start:
            r.seek(start)
        buf = np.empty((CHUNK, ch), np.float32)
        peaks, at = [], start
        fd = os.open(raw, os.O_WRONLY | os.O_BINARY)
        try:
            while end is None or at < end:
                want = CHUNK if end is None else min(CHUNK, end - at)
                got = r.read_into(buf, want)
                if not got:
                    break
                block = buf[:got]
                os.lseek(fd, at * ch * 4, 0)
                os.write(fd, block.tobytes())
                peaks.append(_peaks(block, 1.0))
                at += got
        finally:
            os.close(fd)
            r.close()
        return at, np.concatenate(peaks)

    with ThreadPoolExecutor(threads) as pool:
        done = list(pool.map(piece, range(len(starts))))
    n = done[-1][0]
    for k, (at, _) in enumerate(done[:-1]):
        assert at == starts[k + 1], f"piece {k} ended at {at}, not {starts[k + 1]}"
    fine = np.concatenate([p for _, p in done])
    frames = np.memmap(raw, dtype=np.float32, mode="r", shape=(n, ch))
    return Source(path, rate, ch, frames, 1.0, fine, _coarse(fine))


@dataclass(frozen=True)
class Clip:
    source: Source
    start: int
    length: int


class Timeline:
    def __init__(self, src: Source) -> None:
        self.clips: tuple[Clip, ...] = (Clip(src, 0, len(src.frames)),)
        self.undo: list[tuple[Clip, ...]] = []

    @property
    def length(self) -> int:
        return sum(c.length for c in self.clips)

    def cut(self, a: int, b: int) -> None:
        """Takes frames a..b out of the timeline."""
        self.undo.append(self.clips)
        out, at = [], 0
        for c in self.clips:
            s, e = at, at + c.length
            at = e
            if e <= a or s >= b:
                out.append(c)
                continue
            if s < a:
                out.append(Clip(c.source, c.start, a - s))
            if e > b:
                out.append(Clip(c.source, c.start + (b - s), e - b))
        self.clips = tuple(out)

    def view(self, a: int, b: int, columns: int) -> np.ndarray:
        """(columns, channels, 2) min/max of timeline frames a..b."""
        per = (b - a) / columns
        out = np.zeros((columns, self.clips[0].source.channels, 2), np.float32)
        at = 0
        for c in self.clips:
            s, e = max(a, at), min(b, at + c.length)
            if s < e:
                c0, c1 = int((s - a) / per), min(columns, int(np.ceil((e - a) / per)))
                edges = a + np.arange(c0, c1 + 1) * per - at + c.start  # column edges in source frames
                edges = np.clip(edges, c.start + max(0, s - at), c.start + (e - at)).astype(np.int64)
                level, size = (c.source.coarse, COARSE) if per >= COARSE else (c.source.fine, FINE)
                if per < FINE:
                    level, size = None, 1
                for k in range(c1 - c0):
                    lo, hi = edges[k], max(edges[k + 1], edges[k] + 1)
                    if level is None:
                        seg = c.source.frames[lo:hi].astype(np.float32) * c.source.scale
                        mn, mx = seg.min(axis=0), seg.max(axis=0)
                    else:
                        seg = level[lo // size:max(hi // size, lo // size + 1)]
                        mn, mx = seg[:, :, 0].min(axis=0), seg[:, :, 1].max(axis=0)
                    o = out[c0 + k]
                    o[:, 0] = np.minimum(o[:, 0], mn)
                    o[:, 1] = np.maximum(o[:, 1], mx)
            at += c.length
        return out

    def frames(self, a: int, b: int) -> np.ndarray:
        """Timeline frames a..b as float32 (for playing and saving)."""
        parts, at = [], 0
        for c in self.clips:
            s, e = max(a, at), min(b, at + c.length)
            if s < e:
                parts.append(c.source.frames[c.start + s - at:c.start + e - at].astype(np.float32) * c.source.scale)
            at += c.length
        return np.concatenate(parts)


def spectrum_view(src: Source, a: int, b: int, columns: int, size: int = 2048) -> np.ndarray:
    """(columns, size/2+1) magnitude in dB: one Hann-windowed FFT of the first channel at each column's centre."""
    win = np.hanning(size).astype(np.float32)
    centres = (a + (np.arange(columns) + 0.5) * (b - a) / columns).astype(np.int64)
    starts = np.clip(centres - size // 2, 0, len(src.frames) - size)
    block = np.stack([src.frames[s:s + size, 0] for s in starts]).astype(np.float32) * src.scale
    return 20 * np.log10(np.abs(np.fft.rfft(block * win, axis=1)) + 1e-9)


def save_wav(tl: Timeline, out: Path) -> None:
    """16-bit WAV of the timeline; a clip of a 16-bit source is copied as it is stored (no float round trip)."""
    ch = tl.clips[0].source.channels
    n = tl.length
    with open(out, "wb") as f:
        f.write(b"RIFF" + struct.pack("<I", 36 + n * 2 * ch) + b"WAVEfmt "
                + struct.pack("<IHHIIHH", 16, 1, ch, tl.clips[0].source.rate, tl.clips[0].source.rate * 2 * ch, 2 * ch, 16))
        f.write(b"data" + struct.pack("<I", n * 2 * ch))
        for c in tl.clips:
            for i in range(c.start, c.start + c.length, CHUNK):
                block = c.source.frames[i:min(i + CHUNK, c.start + c.length)]
                if block.dtype != np.dtype("<i2"):
                    block = np.clip(np.round(block * 32767), -32768, 32767).astype("<i2")
                f.write(block.tobytes())


def timed(name: str, f, *a):
    t = time.perf_counter()
    r = f(*a)
    print(f"{name}: {time.perf_counter() - t:.4f} s")
    return r


def main(wav: Path, mp3: Path, scratch: Path) -> None:
    print(f"start memory: {memory()[0]:.0f} MB")
    src = timed("open hour WAV to full peaks", open_wav, wav)
    print(f"  frames {len(src.frames)}, fine peaks {src.fine.nbytes / 2**20:.1f} MB, memory {memory()[0]:.0f} MB (peak {memory()[1]:.0f})")
    tl = Timeline(src)
    timed("whole-hour view, 1600 columns", tl.view, 0, tl.length, 1600)
    timed("10 s view, 1600 columns", tl.view, 30 * 60 * src.rate, 30 * 60 * src.rate + 10 * src.rate, 1600)
    timed("20 ms view, 1600 columns (samples)", tl.view, 30 * 60 * src.rate, 30 * 60 * src.rate + 960, 1600)
    mid = len(src.frames) // 2
    timed("cut 1 s in the middle", tl.cut, mid, mid + src.rate)
    print(f"  clips {len(tl.clips)}, length {tl.length} (was {len(src.frames)})")
    timed("whole-hour view after the cut", tl.view, 0, tl.length, 1600)
    for i in range(1000):
        tl.cut(i * 3 * src.rate, i * 3 * src.rate + 100)
    timed("whole-hour view after 1001 cuts", tl.view, 0, tl.length, 1600)
    t = time.perf_counter()
    tl.clips = tl.undo[0]
    print(f"undo all 1001 cuts: {time.perf_counter() - t:.6f} s")
    timed("spectrogram, whole hour, 1600 columns", spectrum_view, src, 0, len(src.frames), 1600)
    timed("spectrogram, 10 s, 1600 columns", spectrum_view, src, mid, mid + 10 * src.rate, 1600)
    out = scratch / "saved.wav"
    timed("save the hour, no edits", save_wav, Timeline(src), out)
    same = out.read_bytes() == wav.read_bytes()
    print(f"  saved file identical to the source: {same}")
    print(f"memory after WAV: {memory()[0]:.0f} MB (peak {memory()[1]:.0f})")
    out.unlink()
    m = timed("open hour MP3 to full peaks (decode to scratch)", open_decoded, mp3, scratch)
    print(f"  frames {len(m.frames)}, scratch {m.frames.nbytes / 2**20:.0f} MB, memory {memory()[0]:.0f} MB (peak {memory()[1]:.0f})")
    timed("MP3 whole-hour view", Timeline(m).view, 0, len(m.frames), 1600)
    import os

    one = np.array(m.frames[:: 4801])
    one_fine = m.fine.copy()
    del m
    threads = max(1, (os.cpu_count() or 4) * 3 // 4)
    m = timed(f"open hour MP3 on {threads} threads", open_parallel, mp3, scratch, threads)
    print(f"  frames {len(m.frames)}, same samples as one thread: {np.array_equal(np.array(m.frames[:: 4801]), one)}, "
          f"same peaks: {np.array_equal(m.fine, one_fine)}")


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) != 3:
        sys.exit(__doc__)
    main(Path(a[0]), Path(a[1]), Path(a[2]))
