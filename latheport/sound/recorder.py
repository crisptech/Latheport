"""Recording from a microphone in step with what is being played.

The microphone stamps its sound with the time it was heard, and the sound output tells where the speakers are at any
time; both on the performance counter. So where a recorded frame belongs in the session follows from the two clocks,
whatever the delays of either device, and the take is converted at the rate the two really ran at, so a long one
doesn't drift. A thread reads the microphone and writes to a file in the scratch folder."""

from __future__ import annotations

import contextlib
import math
import os
import tempfile
import threading
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import numpy as np

from .. import awake
from . import model, resample

COLUMN = 1024  # microphone frames to a column of the picture shown while recording
GAP_S = 0.02  # a hole in the microphone's time stamps longer than this is filled with silence
FIT_S = 20.0  # clocks are compared over at least this long; a shorter take is taken at the rates they claim
HELD_S = 0.2  # of playing, before where the speakers are is believed


def line(points: list[tuple[float, float]], slope: float) -> tuple[float, float]:
    """(slope, offset) of y over x: fitted over FIT_S or more when it is believable, else `slope` as given."""
    x, y = np.array(points, np.float64).T
    if x[-1] - x[0] >= FIT_S:
        mid = x.mean()
        got = float(((x - mid) * (y - y.mean())).sum() / ((x - mid) ** 2).sum())
        if abs(got / slope - 1) < 0.002:  # no clock is further off: more means a stream that stopped for a while
            slope = got
    return slope, float(np.median(y - slope * x))


def reelport_mic(mic_id: str | None) -> Any:
    import reelport
    return reelport.Mic(mic_id)


def microphones() -> list[dict[str, Any]]:
    import reelport
    return reelport.mics()


class Recorder:
    """Records from the moment it is made until `stop`. `heard()` is (time, where the speakers are in seconds of the
    session), or None while nothing plays yet."""

    def __init__(self, scratch: Path, heard: Callable[[], tuple[float, float] | None], mic_id: str | None = None,
                 make_mic: Callable[[str | None], Any] = reelport_mic):
        self.scratch, self.heard = scratch, heard
        self.mic = make_mic(mic_id)
        self.rate: int = self.mic.rate
        self.channels = min(2, self.mic.channels)  # of more, the first two
        scratch.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(".f32", "take-", scratch)
        self.path = Path(name)
        self._file = os.fdopen(fd, "wb")
        self.frames = 0
        self.top = 0.0  # the loudest sample
        self.error = ""
        self.columns: list[tuple[float, float]] = []  # lowest and highest of every COLUMN frames
        self._filled: list[tuple[int, int]] = []  # (frames before, frames) of the silence put in for lost sound
        self.lost: list[tuple[int, int]] = []  # the same as `finish` placed it: the session's (first, end) frames
        self._held = np.zeros(0, np.float32)
        # A read has one time, its first frame's, so a hole inside it goes unseen: a packet is read at a time. Its size
        # is what divides all that was read each time the microphone ran empty.
        self._each = self.rate // 100  # frames asked for, a packet of Windows' shared mode as a rule
        self._packet = 0  # frames to a packet, as far as it shows
        self._round = 0  # frames read since the microphone was last empty
        self._mic_times: list[tuple[float, float]] = []  # (frames before, when the next one was heard)
        self._play_times: list[tuple[float, float]] = []  # (time, where the speakers were)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sound editor recording", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        with awake.hold("Recording sound"):
            self._record()

    def _record(self) -> None:
        try:
            while not self._stop.is_set():
                now = self.heard()
                if now is not None:
                    self._play_times.append(now)
                if not self._take():
                    time.sleep(0.02)
            while self._take():  # what came before the stop
                pass
        except Exception as e:  # noqa: BLE001 - unplugged, a full disk: what is recorded so far is kept
            self.error = str(e) or type(e).__name__

    def _take(self) -> bool:
        got, at = self.mic.read(self._each)
        have = len(got) // self.mic.channels
        self._round += have
        if have < self._each and self._round:  # empty: what came since the last time is whole packets
            self._packet, self._round = math.gcd(self._packet, self._round), 0
            self._each = min(max(self._packet, self.rate // 500), self.rate // 20)  # 2 to 50 ms
        if not have:
            stats = self.mic.stats()
            if stats.get("error"):
                raise RuntimeError(stats["error"])
            return False
        x = np.asarray(got, np.float32).reshape(-1, self.mic.channels)[:, :self.channels]
        if self._mic_times:
            before, t = self._mic_times[-1]
            gap = at - (t + (self.frames - before) / self.rate)
            if gap > GAP_S:  # sound was lost: what follows keeps its place
                self._filled.append((self.frames, round(gap * self.rate)))
                self._write(np.zeros((self._filled[-1][1], self.channels), np.float32))
        self._mic_times.append((self.frames, at))
        self._write(x)
        return True

    def _write(self, x: np.ndarray) -> None:
        self._file.write(np.ascontiguousarray(x).data)
        self.frames += len(x)
        self.top = max(self.top, float(np.abs(x).max()))
        held = np.concatenate([self._held, x.mean(axis=1)])
        whole = len(held) // COLUMN
        blocks = held[:whole * COLUMN].reshape(whole, COLUMN)
        self.columns += zip(blocks.min(axis=1).tolist(), blocks.max(axis=1).tolist(), strict=True)
        self._held = held[whole * COLUMN:]

    def starts_at(self) -> float | None:
        """Where the first recorded frame belongs, in seconds of the session, as far as is known by now."""
        if not self._mic_times or not self._play_times:
            return None
        _, offset = line(self._play_times[-200:], 1.0)
        return self._mic_times[0][1] + offset

    def stop(self) -> None:
        """Ends the recording; the file stays until `finish` or `discard`."""
        self._stop.set()
        self._thread.join(5)
        with contextlib.suppress(Exception):
            self.mic.close()
        with contextlib.suppress(OSError):
            self._file.close()

    def finish(self, rate: int, progress: Callable[[float], None] | None = None) -> tuple[model.Source | None, int]:
        """(the take at `rate` Hz, the session's frame its first one belongs at, which may be before the start), or
        (None, 0) when nothing was recorded."""
        n = min(self.frames, self.path.stat().st_size // (4 * self.channels))
        try:
            if not n or not self._play_times:
                return None, 0
            took, first = line(self._mic_times, 1 / self.rate)  # seconds a microphone frame lasts
            speed, offset = line(self._play_times, 1.0)  # session seconds a second
            raw = np.memmap(self.path, dtype=np.float32, mode="r", shape=(n, self.channels))
            peaks = np.zeros((0, self.channels, 2), np.float32)
            src = model.Source(self.path, self.rate, self.channels, raw, 1.0, peaks, peaks, 0)
            made = resample.convert(model.Timeline(src), rate, self.scratch, progress, Fraction(1 / (took * speed)))
            del src, raw
            at = round((first * speed + offset) * rate)
            each = took * speed * rate  # the session's frames to a microphone frame
            self.lost = [(at + round(a * each), at + round((a + k) * each)) for a, k in self._filled]
            return made, at
        finally:
            self.discard()

    def discard(self) -> None:
        with contextlib.suppress(OSError):
            self.path.unlink()
