"""The sound editor's loudness readings (latheport/sound/meters.py): integrated, maximum momentary, maximum
short-term, loudness range, true peak and sample peak. Every case of the EBU Tech 3341 and 3342 signals in
benchmarks/loudness within the documents' tolerances; the same readings from any piece size and thread count
(pieces that forgot the sound before them, or windows across their edges, would differ); a brute-force reference
over the whole array; the edges (silence, shorter than a window, LFE and surround weights); the effects rack; and the
live meter agreeing with `measure` where a window ends."""

from __future__ import annotations

import math
import statistics
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from latheport.sound import loudness, meters, model
from latheport.sound import rack as fxrack
from tests.test_sound_model import wav

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "loudness"))
import signals  # the EBU signals and what each reads; importing harness would want scipy

RATE = 8000  # the brute-force reference is a Python loop, so the random sounds are at a low rate
FIELDS = {"integrated": "integrated", "momentary_max": "momentary_max", "short_term_max": "short_term_max",
          "lra": "range_lu", "true_peak": "true_peak"}
PASSED, FAILED, NOT_MEASURED = "passed", "failed", "not measured"


def close(got: meters.Readings, want: meters.Readings, tol: float = 1e-6) -> None:
    for name in ("integrated", "momentary_max", "short_term_max", "range_lu", "true_peak", "sample_peak"):
        a, b = getattr(got, name), getattr(want, name)
        assert (a is None) == (b is None), (name, a, b)
        if a is not None:
            assert a == pytest.approx(b, abs=tol), name


def of(x: np.ndarray, rate: int = RATE, threads: int | None = None) -> meters.Readings:
    x = np.asarray(x, np.float32)
    return meters.measure(lambda a, b: x[a:b], len(x), rate, x.shape[1], threads)


def tone(seconds: float, freq: float, amp: float, rate: int = RATE) -> np.ndarray:
    t = np.arange(round(seconds * rate)) / rate
    return amp * np.sin(2 * np.pi * freq * t)


def sound(seconds: float = 30, channels: int = 2, seed: int = 4, rate: int = RATE) -> np.ndarray:
    """Noise with a quiet stretch, a loud burst and a lone negative spike, so the gates and the maxima matter."""
    n = round(seconds * rate)
    x = np.random.default_rng(seed).standard_normal((n, channels)) * 0.05
    x[: n // 4] *= 0.02
    x[n // 2: n // 2 + rate // 3] *= 8
    x[n // 3, 0] = -0.99
    return np.clip(x, -1, 1).astype(np.float32)


# ---- the EBU cases ----

def grade(case, got: meters.Readings) -> list[tuple[str, str, float | None]]:
    rows = []
    for reading, (value, minus, plus) in case.expect.items():
        measured = getattr(got, FIELDS[reading])
        if measured is None:
            rows.append((reading, NOT_MEASURED, None))
        else:
            ok = value - minus - 1e-9 <= measured <= value + plus + 1e-9
            rows.append((reading, PASSED if ok else FAILED, measured - value))
    return rows


@pytest.fixture(scope="module")
def ebu():
    out = {}
    for case in signals.CASES:
        x = case.make()
        out[case.id] = of(x, signals.RATE)
    return out


def test_every_case_of_the_ebu_documents_passes_with_the_worst_error_per_reading(ebu):
    rows = [(c, r) for c in signals.CASES for r in grade(c, ebu[c.id])]
    assert len(rows) == 61
    bad = [(c.id, *r) for c, r in rows if r[1] != PASSED]
    assert not bad, bad
    for reading in FIELDS:
        worst = max(abs(r[2]) for c, r in rows if r[0] == reading)
        print(f"{reading}: worst error {worst:.4f}")
    assert {r[0] for _, r in rows} == set(FIELDS)


def test_a_reading_that_is_not_given_or_is_off_is_not_a_pass(ebu):
    case = next(c for c in signals.CASES if c.id == "T3341-1")
    good = ebu[case.id]
    assert {r[1] for r in grade(case, good)} == {PASSED}
    assert {r[1] for r in grade(case, meters.Readings(**{**good.__dict__, "integrated": -22.5}))} >= {FAILED}
    assert {r[1] for r in grade(case, meters.Readings(**{**good.__dict__, "momentary_max": None}))} >= {NOT_MEASURED}


def test_the_ebu_files_read_the_same_through_a_timeline(tmp_path, ebu):
    wanted = [c for c in signals.CASES if c.id in ("T3341-6", "T3341-12", "T3341-16", "T3342-1")]
    paths = signals.write_all(tmp_path / "ebu", wanted)
    for case in wanted:
        tl = model.Timeline(model.open_source(paths[case.id], tmp_path))
        close(meters.of_timeline(tl), ebu[case.id], 1e-6)


# ---- the same readings however the work is cut up ----

@pytest.mark.parametrize("piece", [10007, 3001])
def test_piece_size_and_thread_count_change_no_reading(monkeypatch, piece):
    x = sound(40, 2, seed=9)
    whole = of(x, threads=1)  # one piece
    assert whole.integrated is not None and whole.range_lu is not None
    monkeypatch.setattr(meters, "PIECE", piece)
    for threads in (1, 3, 8):
        close(of(x, threads=threads), whole, 1e-9)


def test_more_than_eight_threads_are_never_used(monkeypatch):
    seen = []
    real = meters.ThreadPoolExecutor

    def spy(count, *a, **k):
        seen.append(count)
        return real(count, *a, **k)
    monkeypatch.setattr(meters, "ThreadPoolExecutor", spy)
    monkeypatch.setattr(meters, "PIECE", 10007)
    of(sound(8), threads=64)
    assert seen == [8]


def test_progress_reaches_one_and_never_goes_back(monkeypatch):
    monkeypatch.setattr(meters, "PIECE", 10007)
    x = sound(10).astype(np.float32)
    seen = []
    meters.measure(lambda a, b: x[a:b], len(x), RATE, 2, 4, seen.append)
    assert len(seen) == -(-len(x) // 10007) and seen == sorted(seen) and seen[-1] == 1.0


# ---- a brute-force reference over the whole array ----

def biquad(b, a, x: np.ndarray) -> np.ndarray:
    out, x1, x2, y1, y2 = [], 0.0, 0.0, 0.0, 0.0
    for v in x.tolist():
        y = b[0] * v + b[1] * x1 + b[2] * x2 - a[1] * y1 - a[2] * y2
        out.append(y)
        x2, x1, y2, y1 = x1, v, y1, y
    return np.array(out)


def reference(x: np.ndarray, rate: int) -> dict:
    """What the documents say, one window at a time over the whole sound: K-weighting by the biquads themselves."""
    x = x.astype(np.float64)
    n, ch = x.shape
    w = loudness.weights(ch)
    (b1, a1), (b2, a2) = loudness.coefficients(rate)
    y = np.stack([biquad(b2, a2, biquad(b1, a1, x[:, c])) if w[c] else np.zeros(n) for c in range(ch)], axis=1)
    cum = np.concatenate([[0.0], np.cumsum((y * y) @ w)])
    size, step, long = round(0.4 * rate), round(0.1 * rate), round(3.0 * rate)
    lu = loudness.lufs
    out = {}

    def windows(length, hop):
        return (cum[length::hop] - cum[:n - length + 1:hop])[: (n - length) // hop + 1] / length
    every = windows(size, 1)
    out["momentary_max"] = float(lu(every.max()))
    out["short_term_max"] = float(lu(windows(long, 1).max()))
    block = windows(size, step)
    keep = block[lu(block) > -70.0]
    keep = keep[lu(keep) > lu(keep.mean()) - 10.0]
    out["integrated"] = float(lu(keep.mean()))
    short = windows(long, step)
    s = short[lu(short) >= -70.0]
    s = np.sort(lu(s[lu(s) >= lu(s.mean()) - 20.0]))
    last = len(s) - 1
    out["range_lu"] = float(s[int(np.floor(last * 0.95 + 0.5))] - s[int(np.floor(last * 0.10 + 0.5))])
    # true peak: 4x by zero-stuffing and the whole 48 tap filter
    stuffed = np.zeros(4 * n + 3)
    out["true_peak_amplitude"] = 0.0
    for c in range(ch):
        stuffed[0:4 * n:4] = x[:, c]
        out["true_peak_amplitude"] = max(out["true_peak_amplitude"],
                                         float(np.abs(np.convolve(stuffed, meters.TRUE_PEAK_FIR)).max()))
    out["true_peak"] = 20 * math.log10(max(out["true_peak_amplitude"], float(np.abs(x).max())))
    out["sample_peak"] = 20 * math.log10(float(np.abs(x).max()))
    return out


@pytest.mark.parametrize(("channels", "seconds"), [(2, 30), (1, 12), (6, 12)])
@pytest.mark.parametrize("piece", [meters.PIECE, 10007])
def test_the_readings_match_a_brute_force_reference_on_random_sound(monkeypatch, channels, seconds, piece):
    monkeypatch.setattr(meters, "PIECE", piece)
    x = sound(seconds, channels, seed=channels)
    got, want = of(x), reference(x, RATE)
    for name in ("integrated", "momentary_max", "short_term_max", "range_lu", "true_peak", "sample_peak"):
        assert getattr(got, name) == pytest.approx(want[name], abs=1e-6), name


def test_the_true_peak_is_never_under_the_sample_peak():
    """A quarter-rate sine whose peaks are on samples: the document's filter alone reads it 0.2 dB low."""
    fade = np.clip(np.minimum(np.arange(12000), np.arange(12000)[::-1]) / 2000, 0, 1)
    x = (np.tile([0.0, 0.5, 0.0, -0.5], 3000) * fade).astype(np.float32)[:, None]
    assert of(x).true_peak == pytest.approx(of(x).sample_peak, abs=1e-9)
    live = meters.Live(RATE, 1)
    live.push(x)
    assert live.true_peak_max == pytest.approx(-6.0206, abs=1e-3)


def test_a_peak_across_a_piece_edge_is_seen_whole(monkeypatch):
    """Eight frames of a quarter-rate sine at 45 degrees straddle each edge (and the start and the end): its true
    peak comes from the samples on both sides, and its windows from the sound before the edge."""
    monkeypatch.setattr(meters, "PIECE", 10007)
    n = 4 * 10007
    x = np.zeros((n, 2), np.float32)
    burst = np.sin(2 * np.pi * np.arange(8) / 4 + np.radians(45)).astype(np.float32)
    for at in (0, 10007 - 4, 2 * 10007 - 3, n - 8):
        x[at:at + 8, 0] = 0.8 * burst
        x[at:at + 8, 1] = -0.8 * burst
    got, want = of(x, threads=1), reference(x, RATE)
    assert got.true_peak == pytest.approx(want["true_peak"], abs=1e-9)
    assert got.true_peak > got.sample_peak + 2.5  # the over is real: 0.8 at the samples, 1.13 between them
    monkeypatch.setattr(meters, "PIECE", 1 << 20)
    assert of(x, threads=1).true_peak == pytest.approx(got.true_peak, abs=1e-9)


def test_the_true_peak_may_come_after_the_last_frame_and_the_sample_peak_may_be_negative():
    """These eight samples ring up to 0.95 in the frames after the end (0.54 anywhere before it)."""
    x = np.zeros((4 * RATE, 2), np.float32)
    x[-8:, 0] = [0.5, -0.5, 0.5, 0.5, -0.5, 0.5, -0.5, 0.5]
    got = of(x)
    assert got.true_peak == pytest.approx(reference(x, RATE)["true_peak"], abs=1e-9)
    assert got.true_peak > -1.0 and got.sample_peak == pytest.approx(20 * math.log10(0.5), abs=1e-6)
    neg = np.zeros((RATE, 1), np.float32)
    neg[100] = -0.9
    neg[200] = 0.3
    assert of(neg).sample_peak == pytest.approx(20 * math.log10(0.9), abs=1e-6)


def test_a_sound_under_the_absolute_gate_has_no_integrated_loudness_but_has_a_momentary_one():
    quiet = tone(5, 1000, 10 ** (-72 / 20))[:, None]  # about -74.9 LUFS: no relative gate would save it
    got = of(quiet)
    assert got.integrated is None and got.momentary_max is not None and got.momentary_max < -70
    assert of(tone(5, 1000, 10 ** (-66 / 20))[:, None]).integrated is not None


def test_the_loudest_window_may_straddle_a_piece_edge(monkeypatch):
    """A 400 ms burst centred on a piece edge: the window holding all of it exists only across the edge."""
    monkeypatch.setattr(meters, "PIECE", 10007)
    n = 5 * 10007
    x = np.zeros((n, 2), np.float32)
    mid = 2 * 10007
    x[mid - 1600:mid + 1600] = tone(0.4, 1000, 0.3)[:, None]
    got, want = of(x), reference(x, RATE)
    assert got.momentary_max == pytest.approx(want["momentary_max"], abs=1e-6)
    short = x.copy()
    short[mid - 12000:mid + 12000] = tone(3.0, 500, 0.3)[:, None]
    assert of(short).short_term_max == pytest.approx(reference(short, RATE)["short_term_max"], abs=1e-6)


# ---- the edges ----

def test_silence_has_no_loudness_and_no_peak():
    got = of(np.zeros((5 * RATE, 2)))
    assert got == meters.Readings(None, None, None, None, None, None)


def test_nothing_at_all_reads_nothing():
    assert meters.measure(lambda a, b: np.zeros((0, 2), np.float32), 0, RATE, 2) == meters.Readings(*[None] * 6)


def test_a_sound_shorter_than_a_window_gives_the_readings_it_can():
    short = of(tone(0.3, 1000, 0.1)[:, None])  # under 400 ms
    assert (short.integrated, short.momentary_max, short.short_term_max, short.range_lu) == (None,) * 4
    assert short.true_peak is not None and short.sample_peak == pytest.approx(20 * math.log10(0.1), abs=0.01)
    block = of(tone(0.4, 1000, 0.1)[:, None])  # exactly one 400 ms block
    assert block.integrated is not None and block.momentary_max == pytest.approx(block.integrated, abs=1e-9)
    assert block.short_term_max is None and block.range_lu is None
    three = of(tone(2.9, 1000, 0.1)[:, None])  # under 3 s
    assert three.integrated is not None and three.short_term_max is None and three.range_lu is None
    full = of(tone(3.0, 1000, 0.1)[:, None])
    assert full.short_term_max is not None and full.range_lu == pytest.approx(0.0, abs=1e-9)


def test_the_lfe_is_left_out_of_the_loudness_but_not_the_peaks():
    x = np.zeros((4 * RATE, 6), np.float32)
    x[:, 3] = tone(4, 60, 0.5)  # 5.1: L R C LFE Ls Rs
    got = of(x)
    assert (got.integrated, got.momentary_max, got.short_term_max, got.range_lu) == (None,) * 4
    assert got.sample_peak == pytest.approx(20 * math.log10(0.5), abs=0.01) and got.true_peak is not None


def test_surround_channels_weigh_1_41_and_the_centre_1():
    def reads(channel: int) -> meters.Readings:
        x = np.zeros((4 * RATE, 6), np.float32)
        x[:, channel] = tone(4, 1000, 0.1)
        return of(x)
    left, centre, surround = reads(0), reads(2), reads(4)
    assert centre.integrated == pytest.approx(left.integrated, abs=1e-9)
    for name in ("integrated", "momentary_max", "short_term_max"):
        assert getattr(surround, name) - getattr(left, name) == pytest.approx(10 * math.log10(1.41), abs=1e-9)
    mono = of(tone(4, 1000, 0.1)[:, None])
    assert mono.integrated == pytest.approx(left.integrated, abs=1e-9)  # a mono sound is the centre


def test_quiet_and_silent_parts_are_gated_out_of_the_integrated_loudness_and_the_range():
    loud = tone(10, 1000, 0.1)
    alone = of(loud[:, None])
    x = np.concatenate([loud, tone(10, 1000, 0.1 * 10 ** (-25 / 20)), np.zeros(RATE * 100)])
    both = of(x[:, None])
    assert both.integrated == pytest.approx(alone.integrated, abs=0.1)  # a few blocks across the join count
    assert both.range_lu is not None and both.range_lu < 6.0  # not 25: the quiet part is gated out


# ---- the effects rack ----

def timeline(tmp_path, x: np.ndarray, name: str = "t.wav") -> model.Timeline:
    return model.Timeline(model.open_source(wav(tmp_path / name, x, RATE, bits=-32), tmp_path))


@pytest.fixture
def reelport():
    """The rack's filters run in reelport."""
    return pytest.importorskip("reelport")


RACK = (fxrack.EQ(), fxrack.Compress(threshold_db=-30.0, ratio=6.0), fxrack.Limit(ceiling_db=-6.0))


def rendered(tl, a: int, b: int, rack) -> np.ndarray:
    return np.concatenate(list(fxrack.stream(tl, a, b, rack)))


def test_an_active_rack_gives_the_readings_of_the_rendered_sound(tmp_path, monkeypatch, reelport):
    tl = timeline(tmp_path, sound(24, 2, seed=2))
    tl.amplify(RATE, 3 * RATE, 0.1)  # an edit before the rack
    for a, b in ((0, len(tl)), (RATE * 5 + 17, RATE * 19 + 3)):
        done = rendered(tl, a, b, RACK)
        want = of(done)
        for piece in (meters.PIECE, 10007):
            monkeypatch.setattr(meters, "PIECE", piece)
            for threads in (1, 4):
                close(meters.of_timeline(tl, a, b, RACK, threads), want, 1e-9)
    plain = meters.of_timeline(tl)
    ruled = meters.of_timeline(tl, rack=RACK)
    assert ruled.true_peak < -5.0 < plain.true_peak and ruled.sample_peak <= -6.0 + 0.01  # the limiter is heard


def test_a_rack_that_is_off_or_empty_is_not_run(tmp_path, monkeypatch):
    tl = timeline(tmp_path, sound(10, 2, seed=3))
    plain = meters.of_timeline(tl)
    off = (fxrack.EQ(on=False), fxrack.Limit(ceiling_db=-20.0, on=False))
    monkeypatch.setattr(fxrack, "stream", lambda *a, **k: pytest.fail("the rack was run"))
    close(meters.of_timeline(tl, rack=off), plain, 1e-12)
    close(meters.of_timeline(tl, rack=()), plain, 1e-12)


def test_the_rack_is_read_in_order_with_a_bounded_number_of_pieces_in_flight(tmp_path, monkeypatch, reelport):
    tl = timeline(tmp_path, sound(20, 2, seed=5))
    want = of(rendered(tl, 0, len(tl), RACK))
    monkeypatch.setattr(meters, "PIECE", 10007)
    live, worst, real = [], [0], meters._Plan.piece

    def watch(self, read, p0, p1):
        live.append(p0)
        worst[0] = max(worst[0], len(live))
        try:
            return real(self, read, p0, p1)
        finally:
            live.remove(p0)
    monkeypatch.setattr(meters._Plan, "piece", watch)
    close(meters.of_timeline(tl, rack=RACK, threads=2), want, 1e-9)
    assert worst[0] == 2  # measured two at a time, though 17 pieces came


def test_a_timeline_edited_while_it_is_measured_is_measured_as_it_was(tmp_path):
    tl = timeline(tmp_path, sound(10, 2, seed=6))
    want = meters.of_timeline(tl)
    snap_read = tl.snapshot()
    tl.amplify(0, len(tl), 0.1)
    close(meters.of_timeline(snap_read), want, 1e-12)
    assert meters.of_timeline(tl).integrated == pytest.approx(want.integrated - 20, abs=1e-6)


# ---- the live meter ----

def pushes(x: np.ndarray, sizes: list[int], live: meters.Live):
    """Feed x in chunks of the given sizes (cycled); yields (start, end) after each push."""
    pos, i = 0, 0
    while pos < len(x):
        end = min(len(x), pos + sizes[i % len(sizes)])
        live.push(x[pos:end])
        yield pos, end
        pos, i = end, i + 1


def test_live_agrees_with_the_reference_where_a_window_ends_whatever_the_chunk_sizes():
    x = sound(40, 2, seed=11)
    n = len(x)
    want = reference(x, RATE)
    (b1, a1), (b2, a2) = loudness.coefficients(RATE)
    y = np.stack([biquad(b2, a2, biquad(b1, a1, x[:, c].astype(np.float64))) for c in range(2)], axis=1)
    cum = np.concatenate([[0.0], np.cumsum((y * y).sum(axis=1))])
    stuffed = np.zeros((4 * n, 2))
    stuffed[::4] = x
    over = np.maximum.accumulate(np.max([np.abs(np.convolve(stuffed[:, c], meters.TRUE_PEAK_FIR))[:4 * n]
                                         for c in range(2)], axis=0))
    over = np.maximum(over, np.repeat(np.maximum.accumulate(np.abs(x).max(axis=1)), 4))
    size, long = round(0.4 * RATE), round(3.0 * RATE)
    rng = np.random.default_rng(1)
    sizes = [1, 2, 3, 30001, 4096, 7, 8191, 8193, 12000] + [int(v) for v in rng.integers(1, 9000, 40)]
    live = meters.Live(RATE, 2)
    assert live.momentary is None and live.short_term is None and live.true_peak_max is None
    checked = 0
    for start, end in pushes(x, sizes, live):
        for length, got in ((size, live.momentary), (long, live.short_term)):
            if end < length:
                assert got is None
            else:
                assert got == pytest.approx(float(loudness.lufs((cum[end] - cum[end - length]) / length)), abs=1e-6)
                checked += 1
        top = np.abs(x[start:end]).max(axis=0)
        assert live.peaks == pytest.approx(tuple(20 * np.log10(top)), abs=1e-6)
        assert live.true_peak_max == pytest.approx(20 * math.log10(over[4 * end - 1]), abs=1e-9)
    assert checked > 40
    assert live.true_peak_max == pytest.approx(want["true_peak"], abs=0.5)  # the whole sound's, less its tail


def test_live_reaches_the_maxima_of_measure_when_pushed_in_steps_of_one_sample_position():
    """Where each window ends is at a push's end, so pushing 1000 frames at a time sees nearly every maximum."""
    x = sound(20, 2, seed=12)
    live = meters.Live(RATE, 2)
    top = {"m": -1e9, "s": -1e9}
    for _ in pushes(x, [250], live):
        if live.momentary is not None:
            top["m"] = max(top["m"], live.momentary)
        if live.short_term is not None:
            top["s"] = max(top["s"], live.short_term)
    whole = of(x)
    assert top["m"] <= whole.momentary_max + 1e-9 and top["m"] > whole.momentary_max - 0.5
    assert top["s"] <= whole.short_term_max + 1e-9 and top["s"] > whole.short_term_max - 0.5


def test_live_reset_starts_again_and_silence_and_mono_work():
    x = sound(6, 1, seed=13)
    live = meters.Live(RATE, 1)
    for _ in pushes(x, [3000], live):
        pass
    first = (live.momentary, live.short_term, live.true_peak_max)
    live.reset()
    assert live.momentary is None and live.short_term is None and live.true_peak_max is None
    assert live.peaks == (float("-inf"),)
    for _ in pushes(x[:, 0], [3000], live):  # a 1-D chunk is a mono one
        pass
    assert (live.momentary, live.short_term, live.true_peak_max) == pytest.approx(first, abs=1e-12)
    quiet = meters.Live(RATE, 2)
    quiet.push(np.zeros((5 * RATE, 2), np.float32))
    assert (quiet.momentary, quiet.short_term, quiet.true_peak_max) == (None, None, None)
    assert quiet.peaks == (float("-inf"), float("-inf"))
    quiet.push(np.zeros((0, 2), np.float32))  # an empty chunk changes nothing


def test_live_leaves_out_the_lfe():
    x = np.zeros((2 * RATE, 6), np.float32)
    x[:, 3] = tone(2, 60, 0.5)
    live = meters.Live(RATE, 6)
    live.push(x)
    assert live.momentary is None and live.short_term is None
    assert live.peaks[3] == pytest.approx(20 * math.log10(0.5), abs=0.01) and live.true_peak_max is not None


def test_live_is_cheap_and_agrees_at_48k():
    rate = 48000
    x = sound(12, 2, seed=14, rate=rate)
    live = meters.Live(rate, 2)
    times = []
    end = len(x) // 4096 * 4096
    for i in range(0, end, 4096):
        t = time.perf_counter()
        live.push(x[i:i + 4096])
        times.append(time.perf_counter() - t)
    whole = meters.measure(lambda a, b: x[a:b], end, rate, 2)
    y = loudness.kweight(x[:end].astype(np.float64), loudness.response(rate))
    cum = np.concatenate([[0.0], np.cumsum((y * y).sum(axis=1))])
    for length, got in ((round(0.4 * rate), live.momentary), (3 * rate, live.short_term)):
        assert got == pytest.approx(float(loudness.lufs((cum[end] - cum[end - length]) / length)), abs=1e-6)
    assert live.true_peak_max <= whole.true_peak + 1e-9
    median = statistics.median(times[10:])
    print(f"live push of 4096 stereo frames: median {median * 1000:.3f} ms")
    assert median < 0.002  # about half a millisecond here; the limit leaves room for a busy machine
