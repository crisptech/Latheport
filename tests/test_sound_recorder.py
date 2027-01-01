"""A take lands where it was heard: on the test tone's clicks (reelport's tone microphone, one at every whole second of
the performance counter) and on microphones whose clocks run fast, whose delays differ or which lose sound."""

from __future__ import annotations

import threading
import time
from collections import deque

import numpy as np
import pytest

from latheport.sound import recorder as rc


class FakeMic:
    """Gives a sine click at every whole second of a clock the test moves; its own clock runs `fast` times the rate."""

    def __init__(self, rate=48000, channels=1, seconds=3.0, fast=1.0, first=100.25, lost=None, fails_at=None):
        self.rate, self.channels, self.closed = rate, channels, False
        real = rate * fast
        n = int(seconds * real)
        t = first + np.arange(n) / real
        x = np.where(t % 1 < 0.002, 0.8, 0.0).astype(np.float32)
        self.x = np.repeat(x[:, None], channels, 1) * np.arange(1, channels + 1, dtype=np.float32) / channels
        self.times, self.lost, self.at, self.fails_at = t, lost, 0, fails_at

    def read(self, n):
        if self.fails_at is not None and self.at >= self.fails_at:
            return [], 0.0
        if self.lost and self.at >= self.lost[0]:
            self.at, self.lost = self.lost[1], None
        a, b = self.at, min(self.at + min(n, 4800), len(self.x))
        self.at = b
        return self.x[a:b].reshape(-1), float(self.times[a]) if a < b else 0.0

    def stats(self):
        return {"error": "The microphone was unplugged" if self.fails_at is not None and self.at >= self.fails_at else None}

    def close(self):
        self.closed = True


def clicks(x: np.ndarray, rate: int) -> np.ndarray:
    """Where each click starts, in seconds."""
    on = np.flatnonzero(np.abs(x) > 0.3)
    return on[np.r_[True, np.diff(on) > rate // 10]] / rate


def take(mic, tmp_path, rate=48000, offset=-100.0, speed=1.0):
    """Records all the mic has, with speakers at (t * speed + offset) seconds at time t."""
    played = iter(np.linspace(100.0, 100.0 + len(mic.x) / mic.rate, 400).tolist())

    def heard():
        t = next(played, None)
        return None if t is None else (t, t * speed + offset)
    r = rc.Recorder(tmp_path, heard, make_mic=lambda _id: mic)
    end = time.monotonic() + 20
    while time.monotonic() < end and not r.error and (mic.at < len(mic.x) or next(played, None) is not None):
        time.sleep(0.01)
    r.stop()
    top = r.top
    src, at = r.finish(rate)
    return src, at, r, top


@pytest.mark.parametrize("rate", [48000, 44100])
def test_a_take_lands_where_it_was_heard(tmp_path, rate):
    mic = FakeMic(rate=48000, channels=2)
    src, at, r, top = take(mic, tmp_path, rate)
    assert src.rate == rate and src.channels == 2 and at == round(0.25 * rate) and mic.closed
    got = clicks(src.frames[:, 1], rate) + at / rate
    assert len(got) == 3 and np.abs(got - [1, 2, 3]).max() < 2 / rate
    assert top == pytest.approx(0.8) and len(r.columns) == len(mic.x) // rc.COLUMN and r.lost == []
    assert [p.suffix for p in tmp_path.iterdir()] == [".f32"] and not r.path.exists()  # the raw take is gone


def test_a_microphone_running_fast_stays_in_step(tmp_path):
    src, at, r, _top = take(FakeMic(seconds=60, fast=1.0005), tmp_path)
    assert r.lost == []  # a clock running fast is no lost sound
    got = clicks(src.frames[:, 0], 48000) + at / 48000
    assert len(got) == 60 and np.abs(got - np.arange(1, 61)).max() < 0.0002  # 30 ms off at the end if not corrected


def test_speakers_running_slow_are_followed(tmp_path):
    src, at, _r, _top = take(FakeMic(seconds=60), tmp_path, offset=-100 * 0.9996, speed=0.9996)
    got = clicks(src.frames[:, 0], 48000) + at / 48000
    assert np.abs(got - np.arange(1, 61) * 0.9996).max() < 0.0002


def test_lost_sound_leaves_silence_and_keeps_the_rest_in_place(tmp_path):
    src, at, r, _top = take(FakeMic(lost=(48_000, 72_000)), tmp_path)
    got = clicks(src.frames[:, 0], 48000) + at / 48000
    assert len(src) == 144_000 and np.abs(got - [1, 2, 3]).max() < 0.0001
    assert r.lost == [(at + 48_000, at + 72_000)]


def test_lost_sound_is_told_in_the_sessions_frames(tmp_path):
    _src, at, r, _top = take(FakeMic(lost=(48_000, 72_000)), tmp_path, rate=44100)
    assert r.lost == [(at + 44_100, at + 66_150)]


def test_an_unplugged_microphone_keeps_what_it_gave(tmp_path):
    src, _at, r, _top = take(FakeMic(fails_at=48_000), tmp_path)
    assert r.error == "The microphone was unplugged" and len(src) == 48_000


def test_of_many_channels_the_first_two_are_kept(tmp_path):
    src, _at, _r, _top = take(FakeMic(channels=4), tmp_path)
    assert src.channels == 2 and src.frames[:, 1].max() == pytest.approx(0.4)


def test_nothing_recorded_gives_nothing(tmp_path):
    r = rc.Recorder(tmp_path, lambda: None, make_mic=lambda _id: FakeMic(seconds=0))
    r.stop()
    assert r.finish(48000) == (None, 0) and not list(tmp_path.iterdir())


def test_reelports_tone_clicks_land_on_the_second(tmp_path):
    """The real microphone code: its clicks come at whole seconds of the performance counter."""
    reelport = pytest.importorskip("reelport")
    t0 = time.perf_counter()
    r = rc.Recorder(tmp_path, lambda: (time.perf_counter(), time.perf_counter() - t0), reelport.TONE)
    time.sleep(2.6)
    assert r.starts_at() == pytest.approx(0, abs=0.2)
    r.stop()
    src, at = r.finish(48000)
    x = src.frames[:, 0] - np.convolve(src.frames[:, 0], np.ones(109) / 109, "same")
    got = clicks(np.where(np.abs(x) > 0.5, 1.0, 0.0), 48000) + at / 48000 + t0
    assert len(got) >= 2 and np.abs(got - np.round(got)).max() < 0.001


def test_sound_still_waiting_at_the_stop_is_kept(tmp_path):
    class Late(FakeMic):
        def read(self, n):
            return super().read(n) if r._stop.is_set() else ([], 0.0)
    mic = Late(seconds=1.0)
    ready = threading.Event()
    r = None
    r = rc.Recorder(tmp_path, lambda: (ready.wait(5), (100.0, 0.0))[1], make_mic=lambda _id: mic)
    ready.set()
    r.stop()
    assert r.frames == 48_000
    r.discard()


class Packets:
    """Reads as reelport's microphone does: whole packets joined up to the frames asked for, with one time, the first
    frame's. `ready` of its `count` packets wait at the start, one to three at a time, then all the rest at once, as
    after a stall. A hole of 0.3 s comes before packet `hole`, and the first frames after it (there, without one) are
    a click."""

    channels = 1

    def __init__(self, size, hole, rate=48000, count=200, ready=40, lost=True, first=None):
        self.rate, self.waiting, self.coming, self.reads = rate, deque(), deque(), 0
        gap, at, pos = round(0.3 * rate) if lost else 0, 0, 0
        for i in range(count):
            n = first if first and not i else size
            x = np.zeros(n, np.float32)
            if i == hole:
                at += gap
                x[:48] = 0.8
                self.click, self.filled = pos + gap, [(pos, pos + gap)] if gap else []
            self.coming.append((100.0 + at / rate, x))
            at, pos = at + n, pos + n
        self.ready, self.bursts = ready, 0

    def read(self, n):
        if not self.waiting and self.coming:
            self.bursts += 1
            for _ in range(self.bursts % 3 + 1 if self.ready > 0 else len(self.coming)):
                if self.coming:
                    self.waiting.append(self.coming.popleft())
                    self.ready -= 1
            return [], 0.0  # it ran empty before these came
        out, first, have = [], 0.0, 0
        while have < n and self.waiting:
            t, p = self.waiting[0]
            first = first if have else t
            k = min(n - have, len(p))
            out.append(p[:k])
            have += k
            if k == len(p):
                self.waiting.popleft()
            else:
                self.waiting[0] = (t + k / self.rate, p[k:])
        self.reads += bool(have)
        return (np.concatenate(out) if out else []), first

    def stats(self):
        return {"error": None}

    def close(self):
        pass


def drained(mic, tmp_path):
    """Records until the mic has nothing left; the take's samples before conversion, and the recorder."""
    r = rc.Recorder(tmp_path, lambda: (100.0, 0.0), make_mic=lambda _id: mic)
    end = time.monotonic() + 20
    while time.monotonic() < end and (mic.coming or mic.waiting) and not r.error:
        time.sleep(0.01)
    r.stop()
    assert not r.error
    x = np.fromfile(r.path, np.float32)
    src, at = r.finish(mic.rate)
    assert src is not None and at == 0
    return x, r


# the hole's packet: at the start of the backlog, a few and many packets into it, among the last and the very last
@pytest.mark.parametrize("hole", [40, 45, 59, 190, 199])
@pytest.mark.parametrize(("size", "rate", "first"), [(480, 48000, None), (441, 44100, None), (448, 48000, None),
                                                     (144, 48000, None), (1056, 48000, None), (480, 48000, 240)])
def test_a_hole_anywhere_in_what_waits_is_filled_where_it_was(tmp_path, size, rate, first, hole):
    mic = Packets(size, hole, rate, first=first)
    x, r = drained(mic, tmp_path)
    on = np.flatnonzero(x > 0.5)
    assert on[0] == mic.click and r.lost == mic.filled


@pytest.mark.parametrize("size", [480, 448, 144])
def test_without_a_hole_nothing_is_filled(tmp_path, size):
    mic = Packets(size, 45, lost=False)
    x, r = drained(mic, tmp_path)
    assert r.lost == [] and len(x) == 200 * size and np.flatnonzero(x > 0.5)[0] == mic.click


def test_a_second_of_waiting_sound_is_read_at_once(tmp_path):
    """After a stall: 100 reads with no rest between them, not one to every wake."""
    mic = Packets(480, 40, count=140, lost=False)
    began = time.monotonic()
    x, _r = drained(mic, tmp_path)
    assert len(x) == 140 * 480 and mic.reads <= 141 and time.monotonic() - began < 1.0  # 2 s if it slept each time
