"""Sound repairs (latheport.sound.restore): clicks, clipped peaks and mains hum, measured on generated sound (plucks
with decaying partials, drum hits, a gliding voice, hum) against the clean sound they were made from. Each repair is
shown to help (SNR in dB before and after), to leave what is not damaged with the same bits, and to leave alone the
things it must not take for damage (drum onsets, plucks, a bass note near the hum)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from latheport.sound import eq, model, restore
from tests.test_sound_model import wav

RATE = 48000


# ---- generated sound -------------------------------------------------------------------------------------------

def _env(n, tau, attack=0):
    e = np.exp(-np.arange(n) / RATE / tau)
    if attack:
        e[:attack] *= np.arange(attack) / attack
    return e


def pluck(f, n, rng, tau=0.35):
    t = np.arange(n) / RATE
    x = np.zeros(n)
    for k in range(1, 9):
        if f * k < RATE / 2.5:
            x += np.sin(2 * np.pi * f * k * t + rng.uniform(0, 6.28)) / k * np.exp(-t * k / tau / 3)
    return x * _env(n, tau * 2, 24)  # 0.5 ms attack


def snare(n, rng):
    return rng.standard_normal(n) * _env(n, 0.04) * 0.8  # starts in one sample: the hardest onset for a click finder


def kick(n):
    t = np.arange(n) / RATE
    return np.sin(2 * np.pi * (50 * t + 70 * 0.04 * (1 - np.exp(-t / 0.04)))) * _env(n, 0.12)


def voice(n, rng):
    t = np.arange(n) / RATE
    f0 = 110 + 30 * np.sin(2 * np.pi * 0.7 * t) + rng.uniform(0, 20)
    ph = 2 * np.pi * np.cumsum(f0) / RATE
    forms = rng.choice([[700, 1200, 2500], [300, 2200, 3000], [500, 1000, 2400]])
    x = np.zeros(n)
    for k in range(1, 40):
        fk = f0 * k
        amp = (0.15 + sum(np.exp(-0.5 * ((fk - fm) / (150 + fm * 0.1)) ** 2) for fm in forms)) / k ** 1.5
        x += amp * np.sin(k * ph) * (fk < RATE / 2.2)
    return x * (0.5 + 0.5 * np.sin(2 * np.pi * 3.5 * t)) ** 1.5 * 0.5


ALL = ("pluck", "pluck", "snare", "kick", "voice")


def music(seconds, ch=2, seed=0, kinds=ALL):
    """(n, ch) float64, peak 0.6: events from `kinds` one after another, a little noise under them."""
    rng = np.random.default_rng(seed)
    n = int(seconds * RATE)
    out = np.zeros((n, ch))
    scale = 110 * 2 ** (np.array([0, 2, 4, 7, 9, 12, 14, 16, 19]) / 12)
    at = 0
    while at < n - RATE // 4:
        kind = kinds[rng.integers(len(kinds))]
        length = min(n - at, int(RATE * rng.uniform(0.3, 0.8)))
        if kind == "pluck":
            x = pluck(rng.choice(scale), length, rng)
        elif kind == "snare":
            x = snare(length, rng)
        elif kind == "kick":
            x = kick(length)
        else:
            x = voice(length, rng)
        out[at:at + length] += x[:, None] * rng.uniform(0.3, 1.0, ch)[None, :] * rng.uniform(0.5, 1.0)
        at += int(RATE * rng.uniform(0.12, 0.35))
    out += rng.standard_normal((n, ch)) * 1e-3
    return (out * (0.6 / np.abs(out).max())).astype(np.float32).astype(np.float64)


def add_clicks(x, per_second, seed=1, lo=0.03, hi=0.5):
    """x with random clicks added (a few samples, or a decaying burst of 8 to 60), never closer than 150 frames and
    never within 500 of either end; returns (damaged float32, [(start, length, channel)])."""
    rng = np.random.default_rng(seed)
    y = x.copy()
    n, ch = x.shape
    marks, last = [], -1000
    for s in np.sort(rng.choice(np.arange(500, n - 500), int(per_second * n / RATE), replace=False)):
        if s - last < 150:
            continue
        last = s
        c = int(rng.integers(ch))
        amp = np.exp(rng.uniform(np.log(lo), np.log(hi))) * rng.choice([-1, 1])
        if rng.random() < 0.5:
            length = int(rng.integers(8, 60))
            burst = amp * rng.standard_normal(length) * np.exp(-np.arange(length) / (length / 3))
        else:
            length = int(rng.integers(1, 4))
            burst = amp * np.ones(length) * np.linspace(1, 0.5, length)
        y[s:s + length, c] += burst
        marks.append((int(s), length, c))
    return y.astype(np.float32), marks


def hum_of(n, ch=2, base=50.0, amps=(0.02, 0.012, 0.008, 0.004), seed=0, scale=1.0):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / RATE
    out = np.zeros((n, ch))
    for k, a in enumerate(amps, 1):
        for c in range(ch):
            out[:, c] += scale * a * (0.5 + 0.5 * (c % 2)) * np.sin(2 * np.pi * k * base * t + rng.uniform(0, 6.28))
    return out


def snr(clean, x):
    return 10 * np.log10((clean ** 2).sum() / max(((x - clean) ** 2).sum(), 1e-300))


def si_sdr(clean, x):
    clean, x = clean.ravel().astype(np.float64), x.ravel().astype(np.float64)
    t = (x @ clean) / (clean @ clean) * clean
    return 10 * np.log10((t @ t) / max((x - t) @ (x - t), 1e-300))


def timeline(tmp_path, x, name="x", rate=RATE):
    return model.Timeline(model.open_source(wav(tmp_path / f"{name}.wav", np.asarray(x, np.float32), rate, bits=-32),
                                            tmp_path))


def after(tl, first, last, source):
    y = tl.frames(0, len(tl)).copy()
    y[first:last] = source.frames
    return np.asarray(y, np.float64)


def changed_runs(before, out, near_marks=(), reach=80):
    """How many runs of changed frames start further than `reach` frames from every planted mark."""
    ch = np.any(out != before, axis=1)
    near = np.zeros(len(ch), bool)
    for s, length, *_ in near_marks:
        near[max(0, s - reach):s + length + reach] = True
    far = ch & ~near
    return int((np.diff(np.concatenate([[0], far.astype(int)])) == 1).sum())


def click_hits(clean, damaged, out, marks):
    """Clicks after which the error around them has fallen by at least 6 dB."""
    hit = 0
    for s, length, c in marks:
        lo, hi = max(0, s - 4), s + length + 4
        before = ((damaged[lo:hi, c] - clean[lo:hi, c]) ** 2).sum()
        now = ((out[lo:hi, c] - clean[lo:hi, c]) ** 2).sum()
        hit += now < 0.25 * before
    return hit


def declick_all(tmp_path, damaged, strength=0.5, name="d"):
    """The repaired whole, or the damaged sound itself when there was nothing to repair."""
    tl = timeline(tmp_path, damaged, name)
    try:
        first, last, src = restore.declick(tl, 0, len(tl), strength, scratch=tmp_path)
    except ValueError:
        return np.asarray(tl.frames(0, len(tl)), np.float64)
    return after(tl, first, last, src)


@pytest.fixture(scope="module")
def clean10():
    return music(10, seed=3)


@pytest.fixture(scope="module")
def dull10():
    """No plucks: drums, kicks and a voice, whose attacks are the things a click finder must not touch."""
    return music(10, seed=4, kinds=("snare", "kick", "voice", "voice"))


# ---- declick -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("per_second", [5, 20, 60])
def test_declick_raises_the_snr_at_each_damage_level(tmp_path, clean10, per_second):
    damaged, marks = add_clicks(clean10, per_second, seed=per_second)
    out = declick_all(tmp_path, damaged)
    d = np.asarray(damaged, np.float64)
    before, now = snr(clean10, d), snr(clean10, out)
    hits = click_hits(clean10, d, out, marks)
    print(f"declick {per_second}/s: {len(marks)} clicks, hits {hits}, SNR {before:.1f} -> {now:.1f} dB, "
          f"SI-SDR {si_sdr(clean10, d):.1f} -> {si_sdr(clean10, out):.1f} dB")
    assert now > before + 5
    assert hits >= 0.65 * len(marks)
    assert changed_runs(d, out, marks) <= 1.5 * 10  # false repairs: at most 1.5 a second


def test_the_click_measures_can_fail(tmp_path, clean10):
    damaged, marks = add_clicks(clean10, 20, seed=2)
    d = np.asarray(damaged, np.float64)
    assert click_hits(clean10, d, d, marks) == 0  # no repair, no hits
    assert click_hits(clean10, d, clean10, marks) == len(marks)  # a perfect repair, all
    assert snr(clean10, d) == pytest.approx(snr(clean10, d))
    assert snr(clean10, clean10) > 200  # exact
    assert changed_runs(d, clean10, marks) == 0  # everything changed was a click
    noise = d.copy()
    noise[20_000:20_040] += 0.2  # a change away from every click is counted
    assert changed_runs(d, noise, marks) == 1


def test_a_stronger_setting_finds_more(tmp_path, clean10):
    damaged, marks = add_clicks(clean10, 30, seed=7, lo=0.01, hi=0.2)
    d = np.asarray(damaged, np.float64)
    runs = [changed_runs(d, declick_all(tmp_path, damaged, s, f"s{s}")) for s in (0.1, 0.5, 1.0)]
    print("repairs at strength 0.1, 0.5, 1.0:", runs, "for", len(marks), "clicks")
    assert runs[0] < runs[1] < runs[2]


def test_drum_hits_voice_and_kicks_survive(tmp_path, dull10):
    out = declick_all(tmp_path, dull10.astype(np.float32))
    runs = changed_runs(dull10, out)
    print(f"declick on drums, kicks and voice, no clicks: {runs} changed runs in 10 s, SNR {snr(dull10, out):.1f} dB")
    assert runs <= 3
    assert snr(dull10, out) > 55


@pytest.mark.parametrize("kind,most", [("pluck", 2.0), ("snare", 0.1), ("kick", 0.1), ("voice", 0.6)])
def test_each_kind_of_sound_alone_is_left_nearly_alone(tmp_path, kind, most):
    x = music(12, seed=11, kinds=(kind,))
    out = declick_all(tmp_path, x.astype(np.float32), name=kind)
    per_second = changed_runs(x, out) / 12
    print(f"declick on {kind} alone: {per_second:.2f} false repairs a second, SNR {snr(x, out):.1f} dB")
    assert per_second <= most
    assert snr(x, out) > 40


def test_a_note_that_starts_from_silence_is_not_a_click(tmp_path):
    t = np.arange(RATE * 2) / RATE
    x = np.zeros((len(t), 1))
    x[48000:] = 0.5 * np.sin(2 * np.pi * 440 * t[48000:])[:, None]  # begins in one sample at full level
    x += np.random.default_rng(1).standard_normal(x.shape) * 1e-4
    x[:, 0] = np.where(np.arange(len(t)) < 48000, x[:, 0], x[:, 0] + 0.5 * np.sin(2 * np.pi * 660 * t) * 0.5)
    tl = timeline(tmp_path, x)
    with pytest.raises(ValueError, match="no clicks found"):
        restore.declick(tl, 0, len(tl), scratch=tmp_path)


def test_a_click_in_a_tone_comes_back_almost_exactly(tmp_path):
    t = np.arange(RATE * 2) / RATE
    x = (0.3 * np.sin(2 * np.pi * 440 * t) + 0.2 * np.sin(2 * np.pi * 1330 * t + 1) + 0.1 * np.sin(2 * np.pi * 2900 * t + 2))
    x += np.random.default_rng(2).standard_normal(len(t)) * 1e-4
    damaged = x.copy()
    damaged[50_000] += 0.4  # one sample
    damaged[70_000:70_006] += np.array([0.3, -0.4, 0.5, 0.2, -0.3, 0.1])  # six samples
    out = declick_all(tmp_path, damaged[:, None])[:, 0]
    for at in (50_000, 70_000):
        err = np.abs(out[at - 5:at + 10] - x[at - 5:at + 10]).max()
        print(f"click at {at}: worst error {err:.2e} after, {np.abs(damaged[at - 5:at + 10] - x[at - 5:at + 10]).max():.2e} before")
        assert err < 8e-3
    assert np.array_equal(out[:49_900], damaged[:49_900].astype(np.float32).astype(np.float64))


def test_only_the_frames_of_clicks_change(tmp_path, dull10):
    damaged, marks = add_clicks(dull10, 20, seed=5)
    out = declick_all(tmp_path, damaged)
    changed = np.flatnonzero(np.any(out != np.asarray(damaged, np.float64), axis=1))
    assert len(changed)
    near = np.zeros(len(damaged), bool)
    for s, length, _ in marks:
        near[s - 60:s + length + 60] = True
    print(f"{near[changed].mean() * 100:.1f} % of the {len(changed)} changed frames are next to a planted click")
    assert near[changed].mean() > 0.95


def test_one_channel_of_six_is_repaired_and_the_others_keep_their_bits(tmp_path):
    x = music(6, ch=6, seed=9, kinds=("snare", "kick"))
    damaged = x.astype(np.float32)
    damaged[100_000:100_003, 3] += 0.4
    out = declick_all(tmp_path, damaged)
    assert np.abs(out[100_000:100_003, 3] - x[100_000:100_003, 3]).max() < 0.05
    for c in (0, 1, 2, 4, 5):
        assert np.array_equal(out[:, c], np.asarray(damaged[:, c], np.float64))


@pytest.mark.parametrize("piece,threads", [(7000, 1), (20_000, 3), (1 << 14, 8)])
def test_the_same_bits_whatever_the_piece_size_and_threads(tmp_path, monkeypatch, piece, threads):
    damaged, _ = add_clicks(music(6, seed=6), 30, seed=3)
    base = declick_all(tmp_path, damaged, name="a")
    monkeypatch.setattr(restore, "PIECE", piece)
    monkeypatch.setattr(restore, "THREADS", threads)
    again = declick_all(tmp_path, damaged, name="b")
    assert not np.array_equal(base, np.asarray(damaged, np.float64))  # something was repaired
    assert np.array_equal(base, again)


def test_a_selection_is_made_over_and_nothing_outside_it_is_returned(tmp_path, clean10):
    damaged, marks = add_clicks(clean10, 20, seed=8)
    tl = timeline(tmp_path, damaged)
    a, b = 120_000, 300_000
    first, last, src = restore.declick(tl, a, b, scratch=tmp_path)
    assert (first, last, len(src)) == (a, b, b - a)
    out = after(tl, first, last, src)
    d = np.asarray(damaged, np.float64)
    inside = [m for m in marks if a + 600 < m[0] < b - 600]
    assert click_hits(clean10, d, out, inside) >= 0.6 * len(inside)
    assert np.array_equal(out[:a], d[:a]) and np.array_equal(out[b:], d[b:])


@pytest.mark.parametrize("where", ["start", "end"])
def test_a_selection_at_either_end_of_the_timeline(tmp_path, clean10, where):
    damaged, marks = add_clicks(clean10, 30, seed=10)
    damaged[100:103, 0] += 0.5  # 100 frames from the start
    damaged[-100:-97, 1] += 0.5
    tl = timeline(tmp_path, damaged)
    n = len(tl)
    a, b = (0, 150_000) if where == "start" else (n - 150_000, n)
    first, last, src = restore.declick(tl, a, b, scratch=tmp_path)
    out = after(tl, first, last, src)
    assert (first, last) == (a, b) and np.isfinite(out).all()
    mid = [m for m in marks if a + 600 < m[0] < b - 600]
    assert click_hits(clean10, np.asarray(damaged, np.float64), out, mid) >= 0.6 * len(mid)


@pytest.mark.parametrize("frames", [1, 2, 7, 100, 700])
def test_a_very_short_selection_does_not_crash(tmp_path, clean10, frames):
    damaged, _ = add_clicks(clean10, 20, seed=2)
    tl = timeline(tmp_path, damaged)
    try:
        first, last, src = restore.declick(tl, 200_000, 200_000 + frames, scratch=tmp_path)
    except ValueError as e:
        assert "no clicks found" in str(e)
    else:
        assert len(src) == frames == last - first


@pytest.mark.parametrize("name,x", [("silence", np.zeros((30_000, 2))), ("dc", np.full((30_000, 2), 0.25)),
                                    ("tiny noise", np.random.default_rng(1).standard_normal((30_000, 2)) * 1e-7)])
def test_silence_dc_and_faint_noise_have_nothing_to_repair(tmp_path, name, x):
    tl = timeline(tmp_path, x)
    with pytest.raises(ValueError, match="no clicks found"):
        restore.declick(tl, 0, len(tl), scratch=tmp_path)


def test_a_click_in_digital_silence_is_taken_out(tmp_path):
    x = np.zeros((30_000, 1))
    x[15_000] = 0.5
    out = declick_all(tmp_path, x)
    assert np.abs(out).max() < 1e-6


def test_mono_works(tmp_path):
    x = music(5, ch=1, seed=12, kinds=("voice",))
    damaged, marks = add_clicks(x, 20, seed=1)
    out = declick_all(tmp_path, damaged)
    assert click_hits(x, np.asarray(damaged, np.float64), out, marks) >= 0.6 * len(marks)


def test_nan_and_infinity_do_not_spread(tmp_path):
    x = music(4, seed=13, kinds=("voice",))
    damaged, _ = add_clicks(x, 10, seed=2)
    damaged[60_000, 0] = np.nan
    damaged[90_000:90_002, 1] = np.inf
    damaged[120_000, 0] = -np.inf
    out = declick_all(tmp_path, damaged)
    assert np.isfinite(out).all()
    far = np.ones(len(out), bool)
    for at in (60_000, 90_000, 120_000):
        far[at - 700:at + 700] = False
    clean_run = declick_all(tmp_path, np.nan_to_num(damaged, nan=0.0, posinf=0.0, neginf=0.0), name="f")
    assert np.array_equal(out[far], clean_run[far])  # the rest of the sound is as if they were not there


def test_a_long_burst_is_not_a_click(tmp_path):
    t = np.arange(RATE * 2) / RATE
    x = 0.3 * np.sin(2 * np.pi * 440 * t) + 0.1 * np.sin(2 * np.pi * 1310 * t)
    x += np.random.default_rng(3).standard_normal(len(t)) * 1e-4
    damaged = x.copy()
    damaged[40_000:40_300] += np.random.default_rng(4).standard_normal(300) * 0.3  # 6 ms
    tl = timeline(tmp_path, damaged[:, None])
    try:
        first, last, src = restore.declick(tl, 0, len(tl), scratch=tmp_path)
    except ValueError:
        return
    out = after(tl, first, last, src)[:, 0]
    assert np.array_equal(out[40_050:40_250], damaged[40_050:40_250].astype(np.float32))


def test_bad_arguments_are_refused(tmp_path, clean10):
    tl = timeline(tmp_path, clean10[:20_000])
    for args in ((5, 5), (0, 0), (30_000, 40_000)):
        with pytest.raises(ValueError, match="no sound selected"):
            restore.declick(tl, *args, scratch=tmp_path)
    for bad in (0, -1, 1.5):
        with pytest.raises(ValueError, match="strength"):
            restore.declick(tl, 0, 1000, bad, scratch=tmp_path)


def test_a_cancelled_declick_leaves_no_file(tmp_path, monkeypatch):
    damaged, _ = add_clicks(music(6, seed=5, kinds=("voice",)), 30, seed=1)
    tl = timeline(tmp_path, damaged)
    monkeypatch.setattr(restore, "PIECE", 1 << 14)
    scratch = tmp_path / "scratch"

    def stop(f):
        if f > 0.4:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        restore.declick(tl, 0, len(tl), scratch=scratch, progress=stop)
    assert not list(scratch.glob("made-*"))


def tone_bed(seconds=2, seed=2):
    t = np.arange(int(RATE * seconds)) / RATE
    x = 0.3 * np.sin(2 * np.pi * 440 * t) + 0.2 * np.sin(2 * np.pi * 1330 * t + 1) + 0.1 * np.sin(2 * np.pi * 2900 * t + 2)
    return x + np.random.default_rng(seed).standard_normal(len(t)) * 1e-4


def test_how_long_a_click_may_be_is_a_setting(tmp_path):
    x = tone_bed()
    damaged = x.copy()
    damaged[60_000:60_020] += np.random.default_rng(5).standard_normal(20) * 0.3  # a burst of 0.4 ms
    tl = timeline(tmp_path, damaged[:, None])
    first, last, src = restore.declick(tl, 0, len(tl), 0.5, 2.0, scratch=tmp_path)
    fixed = after(tl, first, last, src)[:, 0]
    assert np.abs(fixed - x)[59_990:60_040].max() < 0.2 * np.abs(damaged - x)[59_990:60_040].max()
    try:
        first, last, src = restore.declick(tl, 0, len(tl), 0.5, 0.25, scratch=tmp_path)  # 12 frames: too long to be a click
    except ValueError:
        return
    assert np.array_equal(after(tl, first, last, src)[:, 0], damaged.astype(np.float32).astype(np.float64))


def test_a_click_in_a_sound_far_from_zero(tmp_path):
    x = tone_bed() + 20.0  # a float file with a huge offset
    damaged = x.copy()
    damaged[50_000] += 0.4
    damaged[70_000:70_006] += np.array([0.3, -0.4, 0.5, 0.2, -0.3, 0.1])
    out = declick_all(tmp_path, damaged[:, None])[:, 0]
    for at in (50_000, 70_000):
        assert np.abs(out - x)[at - 5:at + 10].max() < 8e-3


def test_a_flaw_far_below_the_sound_is_not_a_click(tmp_path):
    x = tone_bed()
    small, big = x.copy(), x.copy()
    small[50_000] += 0.003  # 40 dB under the tone's level, nowhere near audible
    big[50_000] += 0.05
    with pytest.raises(ValueError, match="no clicks found"):
        restore.declick(timeline(tmp_path, small[:, None], "small"), 0, len(x), scratch=tmp_path)
    out = declick_all(tmp_path, big[:, None], name="big")[:, 0]
    assert np.abs(out - x)[49_995:50_010].max() < 5e-3


# ---- declip ------------------------------------------------------------------------------------------------------

def clipped(x, frac):
    level = frac * np.abs(x).max()
    return np.clip(x, -level, level).astype(np.float32), level


def declip_all(tmp_path, damaged, name="c", **kw):
    tl = timeline(tmp_path, damaged, name)
    first, last, src = restore.declip(tl, 0, len(tl), scratch=tmp_path, **kw)
    return after(tl, first, last, src)


@pytest.mark.parametrize("frac", [0.7, 0.5, 0.35])
def test_declip_raises_the_snr_at_each_damage_level(tmp_path, clean10, frac):
    damaged, level = clipped(clean10, frac)
    out = declip_all(tmp_path, damaged)
    d = np.asarray(damaged, np.float64)
    share = (np.abs(d) >= level - 1e-9).mean() * 100
    print(f"declip at {frac:.2f} of peak ({share:.2f} % of frames flat): SNR {snr(clean10, d):.1f} -> {snr(clean10, out):.1f} dB, "
          f"SI-SDR {si_sdr(clean10, d):.1f} -> {si_sdr(clean10, out):.1f} dB")
    assert snr(clean10, out) > snr(clean10, d) + 4
    assert si_sdr(clean10, out) > si_sdr(clean10, d) + 4


def test_the_clip_measures_can_fail(clean10):
    damaged, _ = clipped(clean10, 0.5)
    d = np.asarray(damaged, np.float64)
    assert snr(clean10, d) < snr(clean10, clean10) - 100  # the damage is seen
    assert snr(clean10, d) == pytest.approx(snr(clean10, d))
    worse = d.copy()
    worse[d >= d.max() - 1e-9] *= 0.5  # a "repair" in the wrong direction
    assert snr(clean10, worse) < snr(clean10, d) - 1


def test_rebuilt_peaks_are_at_least_as_far_out_as_the_clip_level(tmp_path, clean10):
    damaged, level = clipped(clean10, 0.4)
    out = declip_all(tmp_path, damaged)
    d = np.asarray(damaged, np.float64)
    flat = np.abs(d) >= level - 1e-6
    assert flat.sum() > 100
    assert (np.abs(out[flat]) >= level - 1e-6).all()
    assert np.sign(out[flat]).tolist() == np.sign(d[flat]).tolist()
    assert np.abs(out).max() > level * 1.05  # and some go well past it


def test_only_flat_samples_change(tmp_path, clean10):
    damaged, level = clipped(clean10, 0.4)
    out = declip_all(tmp_path, damaged)
    d = np.asarray(damaged, np.float64)
    assert (out[np.abs(d) < level - 1e-6] == d[np.abs(d) < level - 1e-6]).all()


def test_a_float_file_above_full_scale(tmp_path, clean10):
    loud = clean10 * 5  # peak 3.0
    damaged, level = clipped(loud, 0.6)
    out = declip_all(tmp_path, damaged)
    assert level > 1.0
    assert snr(loud, out) > snr(loud, np.asarray(damaged, np.float64)) + 4
    assert np.abs(out).max() > level * 1.05


def test_after_a_gain_change(tmp_path, clean10):
    damaged, _level = clipped(clean10 * 1.6, 0.6)
    tl = timeline(tmp_path, damaged)
    tl.amplify(0, len(tl), 0.3)  # the flat tops now sit at 0.3 times the level
    first, last, src = restore.declip(tl, 0, len(tl), scratch=tmp_path)
    out = after(tl, first, last, src)
    quiet = clean10 * 1.6 * 0.3
    assert snr(quiet, out) > snr(quiet, np.asarray(tl.frames(0, len(tl)), np.float64)) + 4


def test_positive_and_negative_peaks_are_judged_separately(tmp_path, clean10):
    level = 0.4 * np.abs(clean10).max()
    damaged = np.minimum(clean10, level).astype(np.float32)  # only the top is clipped
    out = declip_all(tmp_path, damaged)
    d = np.asarray(damaged, np.float64)
    assert np.array_equal(out[d <= 0], d[d <= 0])  # nothing below zero was touched
    assert snr(clean10, out) > snr(clean10, d) + 4
    both = np.clip(clean10, -0.9 * level, level).astype(np.float32)  # two different levels
    out2 = declip_all(tmp_path, both, "two")
    assert snr(clean10, out2) > snr(clean10, np.asarray(both, np.float64)) + 4
    assert (out2[np.asarray(both) <= -0.9 * level + 1e-6] <= -0.9 * level + 1e-6).all()


def test_a_sound_with_an_offset(tmp_path, clean10):
    shifted = clean10 + 0.15
    damaged = np.clip(shifted, -0.2, 0.3).astype(np.float32)
    out = declip_all(tmp_path, damaged)
    assert snr(shifted, out) > snr(shifted, np.asarray(damaged, np.float64)) + 3
    assert (out[np.asarray(damaged) >= 0.3 - 1e-6] >= 0.3 - 1e-6).all()


def test_a_click_above_the_level_does_not_hide_the_flat_tops(tmp_path, clean10):
    damaged, _level = clipped(clean10, 0.4)
    damaged[5000, 0] = 1.0  # a spike far above the clipped level
    out = declip_all(tmp_path, damaged)
    assert snr(clean10, out) > snr(clean10, np.asarray(damaged, np.float64)) + 3


def test_nothing_clipped_is_nothing_to_do(tmp_path, clean10):
    with pytest.raises(ValueError, match="no clipping found"):
        restore.declip(timeline(tmp_path, clean10), 0, len(clean10), scratch=tmp_path)
    t = np.arange(RATE * 3) / RATE
    for hz in (30, 55, 110):  # a low sine has a round, nearly flat top: not a clipped one
        tl = timeline(tmp_path, (0.8 * np.sin(2 * np.pi * hz * t))[:, None], f"s{hz}")
        with pytest.raises(ValueError, match="no clipping found"):
            restore.declip(tl, 0, len(tl), scratch=tmp_path)


def test_two_flat_tops_are_not_evidence_enough(tmp_path, clean10):
    x = clean10 * 0.5
    x[20_000:20_006] = 0.35
    x[20_000 - 1, :] = 0.2
    x[20_006, :] = 0.2
    x[50_000:50_006] = 0.35
    x[50_000 - 1, :] = 0.2
    x[50_006, :] = 0.2
    with pytest.raises(ValueError, match="no clipping found"):
        restore.declip(timeline(tmp_path, np.minimum(x, 0.35)), 0, len(x), scratch=tmp_path)


def test_a_long_hold_is_left_alone(tmp_path, clean10):
    damaged, level = clipped(clean10, 0.4)
    damaged[30_000:31_200, 0] = level  # 25 ms held at the level
    damaged[29_999, 0] = damaged[31_200, 0] = level * 0.5
    out = declip_all(tmp_path, damaged)
    assert np.array_equal(out[30_000:31_200, 0], np.asarray(damaged[30_000:31_200, 0], np.float64))
    assert snr(clean10, out) > snr(clean10, np.asarray(damaged, np.float64)) + 3  # the rest was rebuilt


def test_a_clipped_sine_comes_back(tmp_path):
    t = np.arange(RATE * 3) / RATE
    x = 0.9 * np.sin(2 * np.pi * 220 * t) + 0.3 * np.sin(2 * np.pi * 660 * t + 1)
    x += np.random.default_rng(1).standard_normal(len(t)) * 1e-4
    level = 0.8
    damaged = np.clip(x, -level, level)
    out = declip_all(tmp_path, damaged[:, None])[:, 0]
    print(f"clipped sines: SNR {snr(x, damaged):.1f} -> {snr(x, out):.1f} dB")
    assert snr(x, out) > snr(x, damaged) + 10


def test_the_same_bits_whatever_the_piece_size_and_threads_for_declip(tmp_path, monkeypatch, clean10):
    damaged, _ = clipped(clean10[:6 * RATE], 0.4)
    base = declip_all(tmp_path, damaged, "a")
    for piece, threads in ((9000, 1), (30_000, 3), (1 << 14, 8)):
        monkeypatch.setattr(restore, "PIECE", piece)
        monkeypatch.setattr(restore, "THREADS", threads)
        assert np.array_equal(base, declip_all(tmp_path, damaged, f"b{piece}"))
    assert not np.array_equal(base, np.asarray(damaged, np.float64))


def test_a_selection_is_rebuilt_and_the_rest_not_returned(tmp_path, clean10):
    damaged, _level = clipped(clean10, 0.4)
    tl = timeline(tmp_path, damaged)
    a, b = 100_000, 250_000
    first, last, src = restore.declip(tl, a, b, scratch=tmp_path)
    assert (first, last, len(src)) == (a, b, b - a)
    out = after(tl, first, last, src)
    d = np.asarray(damaged, np.float64)
    assert np.array_equal(out[:a], d[:a]) and np.array_equal(out[b:], d[b:])
    assert snr(clean10[a:b], out[a:b]) > snr(clean10[a:b], d[a:b]) + 3


@pytest.mark.parametrize("where", ["start", "end"])
def test_declip_at_either_end_of_the_timeline(tmp_path, clean10, where):
    damaged, _ = clipped(clean10, 0.4)
    tl = timeline(tmp_path, damaged)
    n = len(tl)
    a, b = (0, 150_000) if where == "start" else (n - 150_000, n)
    first, last, src = restore.declip(tl, a, b, scratch=tmp_path)
    out = after(tl, first, last, src)
    assert np.isfinite(out).all() and (first, last) == (a, b)
    assert snr(clean10[a:b], out[a:b]) > snr(clean10[a:b], np.asarray(damaged, np.float64)[a:b]) + 3


@pytest.mark.parametrize("frames", [1, 2, 9, 200, 1500])
def test_declip_very_short_selections(tmp_path, clean10, frames):
    damaged, _ = clipped(clean10, 0.4)
    tl = timeline(tmp_path, damaged)
    try:
        _first, _last, src = restore.declip(tl, 100_000, 100_000 + frames, scratch=tmp_path)
    except ValueError as e:
        assert "no clipping found" in str(e)
    else:
        assert len(src) == frames


@pytest.mark.parametrize("name,x", [("silence", np.zeros((30_000, 2))), ("dc", np.full((30_000, 2), 0.5))])
def test_declip_silence_and_dc(tmp_path, name, x):
    with pytest.raises(ValueError, match="no clipping found"):
        restore.declip(timeline(tmp_path, x), 0, len(x), scratch=tmp_path)


@pytest.mark.parametrize("ch", [1, 6])
def test_declip_mono_and_six_channels(tmp_path, ch):
    x = music(5, ch=ch, seed=14, kinds=("voice", "pluck"))
    damaged, _level = clipped(x, 0.4)
    out = declip_all(tmp_path, damaged)
    assert snr(x, out) > snr(x, np.asarray(damaged, np.float64)) + 3


def test_declip_nan_and_infinity_do_not_spread(tmp_path, clean10):
    damaged, _level = clipped(clean10, 0.4)
    damaged[70_000, 0] = np.nan
    damaged[120_000:120_003, 1] = np.inf
    out = declip_all(tmp_path, damaged)
    assert np.isnan(out[70_000, 0]) and np.isinf(out[120_000, 1])  # they are not flat tops: left as they were
    ok = np.ones(len(out), bool)
    ok[[70_000, 120_000, 120_001, 120_002]] = False
    assert np.isfinite(out[ok]).all()
    clear = np.nan_to_num(damaged, nan=0.0, posinf=0.0, neginf=0.0)
    far = np.ones(len(out), bool)
    for at in (70_000, 120_000):
        far[at - 1500:at + 1500] = False
    assert np.array_equal(out[far], declip_all(tmp_path, clear, "clear")[far])


def test_a_cancelled_declip_leaves_no_file(tmp_path, monkeypatch, clean10):
    damaged, _ = clipped(clean10, 0.4)
    tl = timeline(tmp_path, damaged)
    monkeypatch.setattr(restore, "PIECE", 1 << 14)
    scratch = tmp_path / "scratch"

    def stop(f):
        if f > 0.6:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        restore.declip(tl, 0, len(tl), scratch=scratch, progress=stop)
    assert not list(scratch.glob("made-*"))


def test_tops_at_different_levels_are_not_clipping(tmp_path, clean10):
    x = clean10 * 0.5
    for k, level in enumerate((0.35, 0.30, 0.25, 0.20, 0.15)):  # flat for a moment, each at a level of its own
        at = 20_000 + k * 15_000
        x[at - 1:at + 7] = np.array([0.1, level, level, level, level, level, level, 0.1])[:, None]
    with pytest.raises(ValueError, match="no clipping found"):
        restore.declip(timeline(tmp_path, x), 0, len(x), scratch=tmp_path)


def test_the_rebuilt_peak_is_the_best_one_that_stays_out():
    """A gap in an AR(2) sound with a level it must reach: no other way of filling it that stays at or above the level
    leaves less error energy in the model (all 2^m ways of choosing which samples sit on the level are tried)."""
    a = np.array([1.0, -1.6, 0.8])
    p = 2
    rac = np.zeros((1, p + 2))
    for d in range(p + 1):
        rac[0, d] = (a[:p + 1 - d] * a[d:]).sum()
    y = np.array([0.0, 0.1, 0.5, 0.9, 1.0, 0, 0, 0, 0, 0, 1.3, 1.2, 0.9, 0.4, 0.1, 0.0])
    m, s, level = 5, 5, 1.2
    con = np.zeros(len(y), bool)
    con[s:s + m] = True

    def error(gap):
        z = y.copy()
        z[s:s + m] = gap
        return np.convolve(z, a)[p:len(z)]  # the model's prediction error

    pos, val, _gid, _e = restore._interp(y, np.array([s]), np.array([m]), rac, np.zeros(1), np.array([1.0]),
                                         np.array([level]), con)
    assert pos.tolist() == list(range(s, s + m))
    assert (val >= level - 1e-9).all()
    e0 = error(np.zeros(m))
    response = np.array([error(np.eye(m)[i]) - e0 for i in range(m)])  # the error is linear in the gap
    best = np.inf
    for pinned in range(1 << m):
        on = np.array([bool(pinned >> i & 1) for i in range(m)])
        gap = np.where(on, level, 0.0)
        if (~on).any():  # least squares for the others
            rhs = -(e0 + level * response[on].sum(axis=0))
            gap[~on] = np.linalg.lstsq(response[~on].T, rhs, rcond=None)[0]
        if (gap >= level - 1e-9).all():
            best = min(best, (error(gap) ** 2).sum())
    assert (error(val) ** 2).sum() <= best + 1e-9
    assert (error(val) ** 2).sum() >= best - 1e-9  # and it is one of them


def test_a_sample_between_two_flat_runs_that_was_never_clipped_keeps_its_value():
    a = np.array([1.0, -1.6, 0.8])
    p = 2
    rac = np.zeros((1, p + 2))
    for d in range(p + 1):
        rac[0, d] = (a[:p + 1 - d] * a[d:]).sum()
    y = np.array([0.0, 0.1, 0.5, 0.9, 1.0, 0, 0, 0.3, 0, 0, 1.3, 1.2, 0.9, 0.4, 0.1, 0.0])
    s, m = 5, 5
    con = np.zeros(len(y), bool)
    con[[5, 6, 8, 9]] = True  # the sample between them (at 7) was not clipped

    def error(gap):
        z = y.copy()
        z[s:s + m] = gap
        return np.convolve(z, a)[p:len(z)]

    pos, val, _gid, _e = restore._interp(y, np.array([s]), np.array([m]), rac, np.zeros(1), np.array([1.0]),
                                         np.array([-9.0]), con)
    assert pos.tolist() == [5, 6, 8, 9]
    e0 = error(np.array([0, 0, 0.3, 0, 0]))
    response = np.array([error(np.eye(m)[i] + np.array([0, 0, 0.3, 0, 0])) - e0 for i in (0, 1, 3, 4)])
    best = np.linalg.lstsq(response.T, -e0, rcond=None)[0]  # the best four values with the fifth held at 0.3
    assert np.allclose(val, best, atol=1e-6)


def test_the_clamp_keeps_a_rebuilt_peak_out_when_the_pinning_rounds_run_short(tmp_path, monkeypatch, clean10):
    monkeypatch.setattr(restore, "PINS", 1)
    damaged, level = clipped(clean10, 0.3)
    out = declip_all(tmp_path, damaged)
    flat = np.abs(np.asarray(damaged, np.float64)) >= level - 1e-6
    assert (np.abs(out[flat]) >= level - 1e-6).all()


# ---- dehum -------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def quiet20():
    """Twenty seconds without the kick drum, whose 50 Hz is the hum's own."""
    return music(20, seed=21, kinds=("pluck", "snare", "voice"))


@pytest.mark.parametrize("base", [50.0, 50.013, 49.87, 59.97, 60.04])
def test_find_hum_gives_the_fundamental_to_a_hundredth_of_a_hertz(tmp_path, quiet20, base):
    tl = timeline(tmp_path, quiet20 + hum_of(len(quiet20), 2, base))
    found = restore.find_hum(tl, 0, len(tl))
    assert found is not None
    print(f"hum at {base}: found {found[0]:.4f} Hz, harmonics {found[1]}")
    assert abs(found[0] - base) < 0.01
    assert {1, 2, 3} <= set(found[1]) <= {1, 2, 3, 4, 5}


def test_find_hum_finds_nothing_in_sound_without_hum(tmp_path, quiet20):
    for name, x in (("music", quiet20), ("silence", np.zeros((RATE * 5, 2))),
                    ("noise", np.random.default_rng(1).standard_normal((RATE * 8, 2)) * 0.1),
                    ("short", None)):
        if x is None:
            x = quiet20[:RATE // 3] + hum_of(RATE // 3)  # a third of a second: too short to tell
        tl = timeline(tmp_path, x, name)
        assert restore.find_hum(tl, 0, len(tl)) is None, name
        with pytest.raises(ValueError, match="no hum found"):
            restore.dehum(tl, 0, len(tl), scratch=tmp_path)


def test_a_bass_note_is_not_taken_for_hum(tmp_path, quiet20):
    t = np.arange(len(quiet20)) / RATE
    bass = 0.2 * np.sin(2 * np.pi * 55.0 * t)  # a held A1 and its octaves, no hum
    x = quiet20 + (bass + 0.1 * np.sin(2 * np.pi * 110 * t) + 0.05 * np.sin(2 * np.pi * 165 * t))[:, None]
    assert restore.find_hum(timeline(tmp_path, x), 0, len(x)) is None


@pytest.mark.parametrize("scale", [0.3, 1.0, 3.0])
def test_dehum_raises_the_snr_at_each_hum_level(tmp_path, quiet20, scale):
    h = hum_of(len(quiet20), 2, 50.0, scale=scale)
    damaged = (quiet20 + h).astype(np.float32)
    tl = timeline(tmp_path, damaged)
    first, last, src = restore.dehum(tl, 0, len(tl), scratch=tmp_path)
    out = after(tl, first, last, src)
    d = np.asarray(damaged, np.float64)
    notches = quiet20  # what notches 0.5 Hz wide cost by themselves: the music at the same pitches goes with them
    for k in (1, 2, 3, 4):
        notches = eq.Biquad(*eq.coefficients("notch", RATE, 50.0 * k, q=100.0 * k)).process(notches)
    floor = snr(quiet20, notches)
    print(f"dehum, hum x{scale}: SNR {snr(quiet20, d):.1f} -> {snr(quiet20, out):.1f} dB "
          f"(notches alone on clean sound: {floor:.1f} dB)")
    assert snr(quiet20, out) > snr(quiet20, d) + {0.3: 8, 1.0: 20, 3.0: 25}[scale]
    assert snr(quiet20, out) > floor + 3


def wandering(n, seed, scale=1.0, base=50.0):
    """Hum as the mains makes it: its pitch drifts by about 0.02 Hz and its level by 8 % over tens of seconds."""
    rng = np.random.default_rng(seed)
    grid = np.arange(n // (RATE * 5) + 3) * RATE * 5

    def slow(size):
        return size * np.interp(np.arange(n), grid, np.convolve(rng.standard_normal(len(grid) + 4), np.ones(5), "valid") / 5 ** 0.5)

    phase = 2 * np.pi * np.cumsum(base + slow(0.02)) / RATE
    out = np.zeros((n, 2))
    for k, a in enumerate((0.02, 0.012, 0.008, 0.004), 1):
        out += (scale * a * (1 + slow(0.08)) * np.sin(k * phase + rng.uniform(0, 6.28)))[:, None] * [0.5, 1.0]
    return out


def mended(tmp_path, clean, h):
    """(SNR before, SNR after) of `clean` with the hum `h` taken out again."""
    tl = timeline(tmp_path, clean + h)
    out = after(tl, *restore.dehum(tl, 0, len(tl), scratch=tmp_path))
    return snr(clean, clean + h), snr(clean, out)


@pytest.fixture(scope="module")
def full40():
    """Forty seconds with the kick drum, whose 50 Hz is the hum's own."""
    return music(40, seed=61)


@pytest.mark.parametrize("scale,least", [(1.0, 18), (0.3, 8), (4.0, 25)])
def test_hum_that_wanders_is_followed(tmp_path, full40, scale, least):
    x = full40
    before, now = mended(tmp_path, x, wandering(len(x), 5, scale))
    print(f"wandering hum x{scale}: {before:.1f} -> {now:.1f} dB")
    assert now > before + least


def test_hum_that_starts_halfway_is_found_and_the_clean_half_stays_clean(tmp_path, full40):
    x = full40
    h = hum_of(len(x))
    h[:len(x) // 2] = 0
    tl = timeline(tmp_path, x + h)
    out = after(tl, *restore.dehum(tl, 0, len(tl), scratch=tmp_path))
    q = 5 * RATE  # up to 5 s from where it starts
    print(f"clean half {snr(x[:3 * q], out[:3 * q]):.1f} dB, humming half {snr(x[-3 * q:], (x + h)[-3 * q:]):.1f} -> "
          f"{snr(x[-3 * q:], out[-3 * q:]):.1f} dB")
    assert snr(x[:3 * q], out[:3 * q]) > 35
    assert snr(x[-3 * q:], out[-3 * q:]) > snr(x[-3 * q:], (x + h)[-3 * q:]) + 15


def test_notes_a_hertz_from_the_hum_do_not_pull_it_along(tmp_path, full40):
    x = full40.copy()
    rng, at = np.random.default_rng(4), 0
    while at < len(x):  # a bass line on a G, 49 Hz, as someone plays it
        n = min(int(rng.uniform(0.2, 0.8) * RATE), len(x) - at)
        t = np.arange(n) / RATE
        x[at:at + n] += (0.15 * rng.uniform(0.6, 1) * np.minimum(1, t / 0.01) * np.exp(-t * RATE / n)
                         * np.clip((n / RATE - t) / 0.05, 0, 1) * np.sin(2 * np.pi * 49 * t))[:, None]
        at += n + int(rng.uniform(0.05, 0.8) * RATE)
    before, now = mended(tmp_path, x, wandering(len(x), 6))
    print(f"with a bass line at 49 Hz: {before:.1f} -> {now:.1f} dB")
    assert now > before + 5


def test_loud_notes_do_not_drag_a_line_with_them():
    z = np.ones((1, 300), complex)
    for at in (20, 90, 150, 240):  # four notes a second long, ten times as loud as the hum
        z[0, at:at + 10] += 10j
    course, held = restore._follow(z, np.ones(300, bool), 80)
    print(f"furthest from the hum: {np.abs(course - 1).max():.4f}")
    assert np.abs(course - 1).max() < 0.05 and np.abs(held - 1).max() < 0.05


@pytest.mark.parametrize("off", [0.05, -0.013])
def test_a_fundamental_a_little_off_is_put_right(off):
    hs, k = np.array([1, 2, 3]), np.arange(600) + 0.5
    rng = np.random.default_rng(1)
    z = np.exp(2j * np.pi * off * restore.BLOCK * hs[:, None] * k)[:, None] * np.array([1, 0.5, 0.3])[:, None, None]
    z = z + 0.05 * (rng.standard_normal(z.shape) + 1j * rng.standard_normal(z.shape))
    course, found, there = restore._steady(z, np.ones(600, bool), hs, np.array([True, True, False]))
    print(f"{off} Hz off, found {found:.5f}")
    assert found == pytest.approx(off, abs=2e-4) and there.all()
    assert np.abs(np.abs(course[:, 0]) - np.array([1, 0.5, 0.3])[:, None]).max() < 0.05


def test_digital_silence_stays_silent(tmp_path, quiet20):
    x, h = quiet20.copy(), hum_of(len(quiet20))
    x[6 * RATE:9 * RATE] = h[6 * RATE:9 * RATE] = 0
    x[12 * RATE:12 * RATE + 100] = h[12 * RATE:12 * RATE + 100] = 0  # a short one, across no block's edge
    tl = timeline(tmp_path, x + h)
    out = after(tl, *restore.dehum(tl, 0, len(tl), scratch=tmp_path))
    assert not out[6 * RATE:9 * RATE].any() and not out[12 * RATE:12 * RATE + 100].any()
    assert out[9 * RATE:9 * RATE + 200].any() and snr(x, out) > snr(x, x + h) + 15


def test_no_hum_is_found_in_clean_music(tmp_path):
    """Plucked notes at 123 and 246 Hz (the first piece) once passed for hum at 61.5 Hz."""
    found = {}
    for seed, kinds, seconds in ((102, ("pluck",), 40), (101, ("kick", "pluck", "snare", "voice"), 12), (103, ("voice",), 12),
                                 (106, ("pluck",), 12), (108, ("kick", "voice"), 12)):
        x = music(seconds, seed=seed, kinds=kinds)
        found[seed] = restore.find_hum(timeline(tmp_path, x, f"c{seed}"), 0, len(x))
    assert set(found.values()) == {None}, found


def test_the_hum_measure_can_fail(tmp_path, quiet20):
    h = hum_of(len(quiet20), 2, 50.0)
    assert snr(quiet20, quiet20 + h) < 25  # the hum is seen
    assert snr(quiet20, quiet20 + 0.0 * h) > 200
    assert snr(quiet20, quiet20 + 1.5 * h) < snr(quiet20, quiet20 + h)  # a worse repair scores worse


def tone(x, hz, a, b):
    """The amplitude of the `hz` component of x[a:b, 0] (projection on a sine and a cosine)."""
    t = np.arange(b - a) / RATE
    seg = x[a:b, 0]
    return 2 * math.hypot((seg * np.sin(2 * np.pi * hz * t)).mean(), (seg * np.cos(2 * np.pi * hz * t)).mean())


@pytest.mark.parametrize("hum_hz,note_hz", [(50.0, 55.0), (60.0, 65.0), (50.0, 55.0 * 2), (60.0, 65.0 * 2)])
def test_a_bass_note_next_to_the_hum_stays_within_half_a_decibel(tmp_path, quiet20, hum_hz, note_hz):
    t = np.arange(len(quiet20)) / RATE
    x = quiet20 + hum_of(len(quiet20), 2, hum_hz) + (0.2 * np.sin(2 * np.pi * note_hz * t + 0.7))[:, None]
    tl = timeline(tmp_path, x)
    first, last, src = restore.dehum(tl, 0, len(tl), scratch=tmp_path)
    out = after(tl, first, last, src)
    a, b = 8 * RATE, 18 * RATE
    change = 20 * math.log10(tone(out, note_hz, a, b) / tone(np.asarray(tl.frames(0, len(tl)), np.float64), note_hz, a, b))
    removed = 20 * math.log10(tone(out, hum_hz, a, b) / tone(np.asarray(tl.frames(0, len(tl)), np.float64), hum_hz, a, b))
    print(f"hum {hum_hz} Hz taken down {removed:.1f} dB; bass note at {note_hz} Hz changed by {change:+.3f} dB")
    assert abs(change) < 0.5
    assert removed < -30


def test_the_note_measure_can_fail(tmp_path, quiet20):
    t = np.arange(len(quiet20)) / RATE
    x = quiet20 + hum_of(len(quiet20), 2, 55.0, amps=(0.02, 0.01)) + (0.2 * np.sin(2 * np.pi * 55.0 * t))[:, None]
    tl = timeline(tmp_path, x)
    first, last, src = restore.dehum(tl, 0, len(tl), 55.0, scratch=tmp_path)  # the "hum" is the note itself
    out = after(tl, first, last, src)
    frames = np.asarray(tl.frames(0, len(tl)), np.float64)
    assert 20 * math.log10(tone(out, 55.0, 8 * RATE, 18 * RATE) / tone(frames, 55.0, 8 * RATE, 18 * RATE)) < -20


def test_no_start_up_transient_inside_the_selection(tmp_path, quiet20):
    h = hum_of(len(quiet20), 2, 50.0, scale=3.0)
    tl = timeline(tmp_path, (quiet20 + h).astype(np.float32))
    starts, rests = [], []
    for a in (5 * RATE, 7 * RATE, 9 * RATE, 11 * RATE):  # one spot alone says little: a note may lie there
        err = after(tl, *restore.dehum(tl, a, a + 8 * RATE, scratch=tmp_path)) - quiet20
        starts.append(np.sqrt((err[a:a + 4800] ** 2).mean()))
        rests.append(np.sqrt((err[a + 4800:a + 8 * RATE] ** 2).mean()))
    print(f"error rms in the first 0.1 s of the selection {np.mean(starts):.2e}, in the rest {np.mean(rests):.2e}")
    assert np.mean(starts) < 1.6 * np.mean(rests)
    assert max(starts) < 0.1 * np.sqrt((h ** 2).mean())


def test_what_is_returned_and_the_blend_at_the_ends(tmp_path, quiet20):
    h = hum_of(len(quiet20), 2, 50.0, scale=3.0)
    damaged = (quiet20 + h).astype(np.float32)
    tl = timeline(tmp_path, damaged)
    a, b = 8 * RATE, 16 * RATE
    ramp = round(RATE * 0.005)
    first, last, src = restore.dehum(tl, a, b, scratch=tmp_path)
    assert (first, last, len(src)) == (a - ramp, b + ramp, b - a + 2 * ramp)
    got = np.asarray(src.frames, np.float64)
    d = np.asarray(damaged, np.float64)
    assert np.abs(got[0] - d[first]).max() < 0.01 * 0.12  # 1 % blended in at the first frame
    assert np.abs(got[ramp + 2000] - d[a + 2000]).max() > 0.001  # and really filtered inside
    assert np.abs(got[-1] - d[last - 1]).max() < 0.01 * 0.12
    assert np.isfinite(got).all()


def test_dehum_at_either_end_of_the_timeline(tmp_path, quiet20):
    damaged = (quiet20 + hum_of(len(quiet20), 2, 50.0)).astype(np.float32)
    tl = timeline(tmp_path, damaged)
    n = len(tl)
    for a, b in ((0, 10 * RATE), (n - 10 * RATE, n)):
        first, last, src = restore.dehum(tl, a, b, scratch=tmp_path)
        assert (first, last) == (max(0, a - 240), min(n, b + 240)) and np.isfinite(src.frames).all()
        out = np.asarray(src.frames, np.float64)
        mid = slice(5 * RATE - first, 9 * RATE - first) if a == 0 else slice(2 * RATE, 8 * RATE)
        ref = quiet20[first:last]
        assert snr(ref[mid], out[mid]) > snr(ref[mid], np.asarray(damaged, np.float64)[first:last][mid]) + 8


@pytest.mark.parametrize("piece,threads", [(30_000, 1), (100_000, 8)])
def test_dehum_gives_the_same_bits_whatever_the_piece_size_and_threads(tmp_path, monkeypatch, quiet20, piece, threads):
    tl = timeline(tmp_path, (quiet20[:RATE * 12] + hum_of(RATE * 12, 2, 50.013)).astype(np.float32))
    base = after(tl, *restore.dehum(tl, 0, len(tl), scratch=tmp_path))
    monkeypatch.setattr(restore, "PIECE", piece)
    monkeypatch.setattr(restore, "THREADS", threads)
    assert np.array_equal(base, after(tl, *restore.dehum(tl, 0, len(tl), scratch=tmp_path)))


@pytest.mark.parametrize("ch", [1, 6])
def test_dehum_mono_and_six_channels(tmp_path, ch):
    x = music(14, ch=ch, seed=22, kinds=("pluck", "voice"))
    tl = timeline(tmp_path, x + hum_of(len(x), ch, 60.0))
    first, last, src = restore.dehum(tl, 0, len(tl), scratch=tmp_path)
    out = after(tl, first, last, src)
    mid = slice(6 * RATE, 14 * RATE)
    assert snr(x[mid], out[mid]) > snr(x[mid], np.asarray(tl.frames(0, len(tl)), np.float64)[mid]) + 4


def test_dehum_nan_and_infinity_do_not_spread(tmp_path, quiet20):
    damaged = (quiet20[:RATE * 14] + hum_of(RATE * 14, 2, 50.0)).astype(np.float32)
    damaged[100_000, 0] = np.nan
    damaged[300_000:300_003, 1] = np.inf
    damaged[500_000, 0] = -np.inf
    tl = timeline(tmp_path, damaged)
    _first, _last, src = restore.dehum(tl, 0, len(tl), scratch=tmp_path)
    out = np.asarray(src.frames, np.float64)
    assert np.isfinite(out).all()
    mid = slice(6 * RATE, 14 * RATE)
    assert snr(quiet20[:RATE * 14][mid], out[mid]) > snr(quiet20[:RATE * 14][mid], np.nan_to_num(damaged[mid])) + 6


def test_a_given_base_is_used_and_a_wrong_one_finds_nothing(tmp_path, quiet20):
    tl = timeline(tmp_path, quiet20 + hum_of(len(quiet20), 2, 50.013))
    first, last, src = restore.dehum(tl, 0, len(tl), 50.1, scratch=tmp_path)
    assert len(src) == last - first
    with pytest.raises(ValueError, match="no hum found"):
        restore.dehum(tl, 0, len(tl), 60.0, scratch=tmp_path)


def test_dehum_bad_arguments_and_silence(tmp_path, quiet20):
    tl = timeline(tmp_path, quiet20[:RATE * 10] + hum_of(RATE * 10))
    for args in ((5, 5), (RATE * 99, RATE * 100)):
        with pytest.raises(ValueError, match="no sound selected"):
            restore.dehum(tl, *args, scratch=tmp_path)
    z = timeline(tmp_path, np.zeros((RATE * 4, 2)), "z")
    with pytest.raises(ValueError, match="no hum found"):
        restore.dehum(z, 0, len(z), scratch=tmp_path)


def test_a_cancelled_dehum_leaves_no_file(tmp_path, monkeypatch, quiet20):
    tl = timeline(tmp_path, (quiet20 + hum_of(len(quiet20))).astype(np.float32))
    monkeypatch.setattr(restore, "PIECE", 1 << 15)
    scratch = tmp_path / "scratch"

    def stop(f):
        if f > 0.5:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        restore.dehum(tl, 0, len(tl), scratch=scratch, progress=stop)
    assert not list(scratch.glob("made-*"))


# pieces of made music in which one note's overtones once passed for hum from a tape at another speed: a B (246.9 Hz)
# and its multiples are lines 5, 10, 15 and 20 of 49.39 Hz, and in under a second or so a held note is as still as hum
@pytest.mark.parametrize("rate,seconds,seed,hum_seed,scale", [
    (44100, 0.7, 300, 0, 1.0), (88200, 0.7, 300, 0, 1.0), (11025, 0.9, 300, 0, 1.0), (44100, 0.9, 300, 0, 1.0),
    (44100, 1.3, 1108, 108, 0.5)])
def test_a_short_piece_is_never_made_worse(tmp_path, monkeypatch, rate, seconds, seed, hum_seed, scale):
    monkeypatch.setitem(globals(), "RATE", rate)
    x = music(seconds, seed=seed)
    tl = timeline(tmp_path, x + hum_of(len(x), 2, 50.0, seed=hum_seed, scale=scale), rate=rate)
    before = snr(x, np.asarray(tl.frames(0, len(tl)), np.float64))
    try:
        out = after(tl, *restore.dehum(tl, 0, len(tl), scratch=tmp_path))
    except ValueError as e:
        assert str(e) == "no hum found"
        return
    print(f"{seconds} s at {rate}: {before:.1f} -> {snr(x, out):.1f} dB")
    assert snr(x, out) > before - 0.1


@pytest.mark.parametrize("seconds", [0.3, 0.6, 0.7, 0.9, 1.3, 2.0, 4.0])
def test_a_short_piece_without_hum_is_left_alone(tmp_path, monkeypatch, seconds):
    monkeypatch.setitem(globals(), "RATE", 44100)
    x = music(seconds, seed=300)
    tl = timeline(tmp_path, x, rate=44100)
    for base in (None, 50.0):
        try:
            out = after(tl, *restore.dehum(tl, 0, len(tl), base, scratch=tmp_path))
        except ValueError as e:
            assert str(e) == "no hum found"
            continue
        assert snr(x, out) > 40, base


def test_hum_is_still_taken_out_of_short_pieces_where_it_can_be_told(tmp_path):
    """Mains within 0.25 Hz from one second; hum at another speed from a selection long enough to tell it from notes."""
    for seconds, hz, least in ((1.0, 50.0, 20), (3.0, 49.0, 10)):
        n = int(RATE * seconds)
        x = np.random.default_rng(1).standard_normal((n, 2)) * 0.01
        (tmp_path / f"{hz}").mkdir()
        before, now = mended(tmp_path / f"{hz}", x, hum_of(n, 2, hz, amps=(0.03, 0.02, 0.01)))
        print(f"{seconds} s at {hz} Hz: {before:.1f} -> {now:.1f} dB")
        assert now > before + least


# ---- a clean sound through each repair, threads, memory -------------------------------------------------------

def test_a_clean_sound_comes_back_nearly_unchanged(tmp_path, clean10):
    tl = timeline(tmp_path, clean10)
    report = {}
    for name, call in (("declick", lambda: restore.declick(tl, 0, len(tl), scratch=tmp_path)),
                       ("declip", lambda: restore.declip(tl, 0, len(tl), scratch=tmp_path)),
                       ("dehum", lambda: restore.dehum(tl, 0, len(tl), scratch=tmp_path))):
        try:
            first, last, src = call()
        except ValueError as e:
            report[name] = f"nothing to do ({e})"
            continue
        out = after(tl, first, last, src)
        report[name] = f"SNR against itself {snr(clean10, out):.1f} dB, {np.mean(np.any(out != clean10, axis=1)) * 100:.3f} % of frames changed"
        assert snr(clean10, out) > 40
    print(report)


def test_threads_never_pass_eight(tmp_path, monkeypatch, clean10):
    seen = []
    real = restore.ThreadPoolExecutor

    def spy(n, *a, **k):
        seen.append(n)
        return real(n, *a, **k)

    monkeypatch.setattr(restore, "ThreadPoolExecutor", spy)
    damaged, _ = clipped(clean10, 0.4)
    damaged, _ = add_clicks(damaged.astype(np.float64), 10, seed=1)
    tl = timeline(tmp_path, np.asarray(damaged) + hum_of(len(damaged)))
    for call in (restore.declick, restore.declip, restore.dehum):
        try:
            call(tl, 0, len(tl), scratch=tmp_path)
        except ValueError:
            pass
    assert seen and max(seen) <= 8 and restore.THREADS <= 8


def test_a_long_timeline_is_never_held_whole(tmp_path, monkeypatch):
    """Every read is a piece (or, for the hum search, a stretch of at most 2^21 frames), and the whole-timeline read
    (`Timeline.frames`) is never used: a piece a time is what keeps the memory flat however long the sound is."""
    sizes = []
    real = restore.Reader.window

    def window(self, at, size):
        sizes.append(size)
        return real(self, at, size)

    def whole(self, a, b):
        raise AssertionError("the whole timeline was read")

    monkeypatch.setattr(restore.Reader, "window", window)
    monkeypatch.setattr(model.Timeline, "frames", whole)
    monkeypatch.setattr(restore, "PIECE", 1 << 15)
    x = music(60, seed=30, kinds=("voice",))
    damaged, _ = add_clicks(x, 15, seed=2)
    damaged = np.clip(damaged + hum_of(len(x)), -0.25, 0.25).astype(np.float32)
    tl = model.Timeline(model.open_source(wav(tmp_path / "long.wav", damaged, RATE, bits=-32), tmp_path))
    for fn, most in (("declick", (1 << 15) + 4000), ("declip", (1 << 15) + 6000), ("dehum", 1 << 21)):
        sizes.clear()
        getattr(restore, fn)(tl, 0, len(tl), scratch=tmp_path)
        print(fn, "largest read", max(sizes), "frames of", len(tl))
        assert max(sizes) <= most < len(tl)


def test_two_lines_that_disagree_leave_the_stronger():
    found = {1: (50.0, 40.0), 2: (100.2, 20.0)}
    assert restore._refine(found) == pytest.approx(50.0) and list(found) == [1]
    found = {1: (50.0, 20.0), 2: (100.2, 40.0)}
    assert restore._refine(found) == pytest.approx(50.1) and list(found) == [2]


@pytest.mark.parametrize("hz", [333.0, 440.0, 1000 / 3])
def test_hum_under_a_clean_tone_is_found_whatever_rounding_left(tmp_path, hz):
    """A tone with no noise has lines 120 dB down all over, which together once outvoted the hum."""
    t = np.arange(48000 * 8) / 48000
    x = 0.1 * np.sin(2 * np.pi * hz * t) + 0.02 * np.sin(2 * np.pi * 50 * t)
    tl = model.Timeline(model.open_source(wav(tmp_path / "a.wav", np.round(x * 32767).astype(np.int16)[:, None]), tmp_path))
    base, lines = restore.find_hum(tl, 0, len(tl))
    assert base == pytest.approx(50, abs=0.01) and lines == [1]
    a, _, s = restore.dehum(tl, 0, len(tl), scratch=tmp_path)
    y = np.abs(np.fft.rfft(s.frames[144000 - a:336000 - a, 0] * np.hanning(192000)))
    assert y[200] < 960 * 10 ** (-50 / 20) and y[round(hz * 4)] == pytest.approx(4800, rel=0.2)
