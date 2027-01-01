"""Noise reduction from a noise print: the noise goes down by what was asked, the sound under it comes out closer to
the clean original than it went in, and a clean sound is hardly touched."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import denoise, model
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, opened, pump  # noqa: F401 - fixtures

RATE = 48000
LEAD = RATE  # only noise before this


def timeline(tmp_path, x, name="x.wav", rate=RATE):
    return model.Timeline(model.open_source(wav(tmp_path / name, np.asarray(x, np.float32), rate, bits=-32), tmp_path))


def notes(n, seed=7):
    """Plucked notes, four a second, after LEAD frames of silence."""
    rng = np.random.default_rng(seed)
    t = np.arange(RATE) / RATE
    x = np.zeros(LEAD + n)
    for at in range(LEAD, LEAD + n - RATE, RATE // 4):
        f = 110 * 2 ** (rng.integers(0, 36) / 12)
        x[at:at + RATE] += sum(np.sin(2 * np.pi * f * k * t) / k ** 1.3 for k in range(1, 12)) * np.exp(-5 * t) * np.minimum(t * 400, 1)
    return x * 0.15


def si_sdr(y, x):
    k = (y @ x) / (x @ x)
    return 10 * np.log10(((k * x) @ (k * x)) / ((y - k * x) @ (y - k * x)))


def noisy(snr, seed=2):
    clean = notes(RATE * 5)
    z = np.random.default_rng(seed).standard_normal(len(clean))
    return clean, z * np.sqrt((clean[LEAD:] ** 2).mean()) * 10 ** (-snr / 20)


@pytest.mark.parametrize(("snr", "better"), [(5, 11.2), (20, 9.4)])
def test_the_sound_comes_out_closer_to_the_clean_one(tmp_path, snr, better):
    clean, z = noisy(snr)
    tl = timeline(tmp_path, (clean + z)[:, None])
    p = denoise.noise_print(tl, 0, LEAD - 2400)
    first, last, s = denoise.reduce(tl, 0, len(tl), p, 24, tmp_path)
    assert (first, last) == (0, len(tl))
    y = s.frames[:, 0].astype(float)
    assert si_sdr(y[LEAD:], clean[LEAD:]) - si_sdr((clean + z)[LEAD:], clean[LEAD:]) > better


@pytest.mark.parametrize("amount", [6, 12, 24])
def test_the_noise_goes_down_by_what_was_asked_and_stays_noise(tmp_path, amount):
    _, z = noisy(10)
    tl = timeline(tmp_path, z[:, None])
    _, _, s = denoise.reduce(tl, 0, len(tl), denoise.noise_print(tl, 0, LEAD), amount, tmp_path)
    y = s.frames[RATE:-RATE, 0]
    assert 20 * np.log10(y.std() / z[RATE:-RATE].std()) == pytest.approx(-amount, abs=0.4)
    p = np.abs(np.fft.rfft(np.lib.stride_tricks.sliding_window_view(y, 1024)[::512] * np.hanning(1024), axis=1))[:, 4:500]
    p = p / p.mean(axis=0)
    # no chirps: the spread of each pitch's level is plain noise's (2), where a crude gate leaves 10 and more
    assert (p ** 4).mean() / (p ** 2).mean() ** 2 == pytest.approx(2, abs=0.5)


def test_a_clean_sound_is_hardly_touched(tmp_path):
    clean, z = noisy(60)
    tl = timeline(tmp_path, (clean + z)[:, None])
    _, _, s = denoise.reduce(tl, 0, len(tl), denoise.noise_print(tl, 0, LEAD - 2400), 24, tmp_path)
    assert si_sdr(s.frames[LEAD:, 0].astype(float), (clean + z)[LEAD:]) > 55


def test_only_the_selection_changes(tmp_path):
    _, z = noisy(10)
    x = np.stack([z, z[::-1]], 1).astype(np.float32)
    tl = timeline(tmp_path, x)
    first, last, s = denoise.reduce(tl, 100_000, 150_000, denoise.noise_print(tl, 0, LEAD), 12, tmp_path)
    assert (first, last) == (100_000 - 240, 150_000 + 240)
    assert np.abs(s.frames[0] - x[first]).max() < 0.02 and np.abs(s.frames[-1] - x[last - 1]).max() < 0.02


def test_each_channel_has_its_own_noise(tmp_path):
    rng = np.random.default_rng(3)
    x = rng.standard_normal((RATE * 3, 2)) * (0.001, 0.1)
    tl = timeline(tmp_path, x)
    _, _, s = denoise.reduce(tl, 0, len(tl), denoise.noise_print(tl, 0, RATE), 12, tmp_path)
    for c in range(2):
        assert 20 * np.log10(s.frames[:, c].std() / x[:, c].std()) == pytest.approx(-12, abs=0.4)


def test_what_cannot_be_done_is_said(tmp_path):
    tl = timeline(tmp_path, noise(RATE) / 32768)
    with pytest.raises(ValueError, match="at least"):
        denoise.noise_print(tl, 0, 1000)
    p = denoise.noise_print(tl, 0, RATE)
    with pytest.raises(ValueError, match="another rate"):
        denoise.reduce(timeline(tmp_path, noise(RATE, 1) / 32768, "mono.wav"), 0, 5000, p, 12, tmp_path)
    with pytest.raises(ValueError, match="another rate"):
        denoise.reduce(timeline(tmp_path, noise(RATE) / 32768, "44.wav", 44100), 0, 5000, p, 12, tmp_path)


def test_silence_stays_silent(tmp_path):
    tl = timeline(tmp_path, np.zeros((RATE, 1)))
    _, _, s = denoise.reduce(tl, 0, RATE, denoise.noise_print(tl, 0, RATE), 12, tmp_path)
    assert not s.frames.any()


# ---- in the window

def test_learn_then_reduce_is_one_step_and_undo_brings_it_back(app, opened, tmp_path):  # noqa: F811
    win, x, _ = opened
    assert not win.fx_actions["noise12"].isEnabled()
    win.wave.sel = (0, 500)
    win.learn_noise()
    assert win.noise is None and "at least" in win.status.text()
    win.wave.sel = (0, 48_000)
    win.learn_noise()
    assert win.wave.sel is None and "Noise learned" in win.status.text() and win.fx_actions["noise12"].isEnabled()
    win.reduce_noise(12)
    assert pump(app, lambda: win._job is None)
    y = win.tl.frames(0, len(win.tl)) * 32768
    assert 20 * np.log10(y.std() / x.std()) == pytest.approx(-12, abs=0.4) and "Noise -12 dB" in win.status.text()
    win.undo()
    assert np.array_equal(win.tl.frames(0, len(win.tl)) * 32768, x) and not win.tl.can_undo()
    win.open(str(wav(tmp_path / "mono.wav", noise(48000, 1))))
    assert pump(app, lambda: win._job is None and win.tl.channels == 1)
    assert win.noise is None and not win.fx_actions["noise12"].isEnabled()  # a print of another kind of sound goes


def test_a_failure_is_said_after_the_job_ends(app, opened):  # noqa: F811
    win, _, _ = opened
    win.select_all()
    win.heal()  # nothing around it to match
    assert pump(app, lambda: win._job is None)
    assert "no sound around" in win.status.text() and not win.tl.can_undo()


def test_pitches_where_the_print_holds_nothing_do_not_harm_the_others():
    """A print can be empty at some pitches (what an MP3 left out); the sound above them was taken for noise."""
    rng = np.random.default_rng(4)
    f = (rng.standard_normal((40, 1, 1025)) + 1j * rng.standard_normal((40, 1, 1025))).astype(np.complex64) * 100
    noise = np.full((1, 1, 1025), 2.0)
    full = denoise.gains(f, noise, 0.1)
    noise[:, :, 300:310] = 1e-20
    assert np.abs(denoise.gains(f, noise, 0.1) - full)[:, :, 320:].max() < 1e-6
    assert full.min() > 0.9
