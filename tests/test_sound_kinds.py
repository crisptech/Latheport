"""A sound's sample rate, channels and bits change without harm: rate and channels are edits that Undo takes back, and
16 bits are reached with dither, except where the sound already is 16-bit."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import flac, model
from latheport.sound import rack as fx
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, pump  # noqa: F401 - fixture

R = 48000


def made(x: np.ndarray, tmp_path) -> model.Timeline:
    x = x.astype(np.float32)
    return model.Timeline(model.record([x], len(x), R, x.shape[1], tmp_path / "s"))


def saved(tl: model.Timeline, tmp_path, bits: int = 16, rack: tuple = ()) -> np.ndarray:
    model.save_wav(tl, tmp_path / "out.wav", bits, rack=rack)
    s = model.open_source(tmp_path / "out.wav", tmp_path / "s")
    return np.array(s.frames, np.float64) * s.scale


def tone(db: float, seconds: float = 4.0) -> np.ndarray:
    t = np.arange(int(R * seconds)) / R
    return np.repeat((10 ** (db / 20) * np.sin(2 * np.pi * 1000 * t))[:, None], 2, 1)


def spectrum(x: np.ndarray) -> np.ndarray:
    """dB of a full-scale sine, 0.25 Hz a bin for 4 s."""
    w = np.hanning(len(x))
    return 20 * np.log10(np.abs(np.fft.rfft(x * w)) / w.sum() * 2 + 1e-12)


def test_dither_keeps_what_is_quieter_than_a_step_and_adds_no_harmonics(tmp_path):
    quiet = saved(made(tone(-100.0), tmp_path), tmp_path)[:, 0]  # a third of a step: rounding alone gives silence
    assert not np.round(tone(-100.0) * 32768).any()
    assert spectrum(quiet)[4000] == pytest.approx(-100, abs=0.5)
    x = tone(-85.0)
    plain, good = np.round(x[:, 0] * 32768) / 32768, saved(made(x, tmp_path), tmp_path)[:, 0]
    thirds = [spectrum(v)[12_000] for v in (plain, good)]
    assert thirds[0] > -110 and thirds[1] < -125
    left = (good - x[:, 0]) * 32768
    assert np.sqrt((left ** 2).mean()) == pytest.approx(0.5, abs=0.01) and abs(left.mean()) < 0.01
    s = spectrum(good)
    assert s[4 * 18_000:4 * 22_000].mean() > s[4 * 2000:4 * 4000].mean() + 4  # the hiss sits high


def test_dither_is_only_where_it_is_needed(tmp_path):
    x = noise(R)
    tl = model.Timeline(model.open_source(wav(tmp_path / "a.wav", x), tmp_path / "s"))
    tl.delete(100, 300)
    assert np.array_equal(saved(tl, tmp_path) * 32768, np.delete(x, slice(100, 300), 0))  # 16-bit stays bit for bit
    tl.amplify(0, 1000, 0.5)
    half = saved(tl, tmp_path) * 32768
    assert not np.array_equal(half[:1000], np.round(x[:1000] * 0.5))
    still = np.zeros((1000, 2))
    still[500:] = 0.1234567
    got = saved(made(still, tmp_path), tmp_path)
    assert not got[:500].any() and got[500:].std() > 0  # silence stays silence
    y = made(tone(-20.0), tmp_path)
    assert np.abs(saved(y, tmp_path, 24) - y.frames(0, len(y))).max() <= 2 ** -24 * 1.01  # none at 24 bits
    assert model.Dither.needed(tl, 16) and not model.Dither.needed(tl, 24)
    plain = model.Timeline(model.open_source(tmp_path / "a.wav", tmp_path / "s"))
    assert not model.Dither.needed(plain, 16) and model.Dither.needed(plain, 16, (fx.Limit(),))


def test_the_two_sides_are_dithered_apart(tmp_path):
    x = tone(-30.0)
    e = (saved(made(x, tmp_path), tmp_path) - x)
    assert abs(np.corrcoef(e[:, 0], e[:, 1])[0, 1]) < 0.02


def test_channels_are_mixed(tmp_path):
    x = np.random.default_rng(3).standard_normal((200_000, 2)) * 0.1
    one = model.remix(made(x, tmp_path), 1, tmp_path / "s")
    assert one.channels == 1 and np.allclose(one.frames[:, 0], x.mean(axis=1), atol=1e-7)
    two = model.remix(model.Timeline(one), 2, tmp_path / "s")
    assert two.channels == 2 and np.array_equal(two.frames[:, 0], two.frames[:, 1])
    six = model.remix(made(np.repeat(x, 3, 1), tmp_path), 2, tmp_path / "s")
    assert np.allclose(six.frames[:], np.repeat(x, 3, 1)[:, :2], atol=1e-7)


def test_a_timeline_becomes_another_kind_and_back(tmp_path):
    tl = made(tone(-20.0, 1.0), tmp_path)
    other = model.record([np.zeros((100, 1), np.float32)], 100, 8000, 1, tmp_path / "s")
    tl.become(other)
    assert (tl.rate, tl.channels, len(tl)) == (8000, 1, 100)
    tl.delete(0, 100)
    assert (tl.rate, tl.channels, len(tl)) == (8000, 1, 0)  # empty, it stays what it was
    tl.undo()
    tl.undo()
    assert (tl.rate, tl.channels, len(tl)) == (R, 2, R)


def test_the_window_changes_rate_and_channels_and_follows_undo(app, tmp_path):  # noqa: F811
    win = sw.SoundWindow(str(wav(tmp_path / "a.wav", noise(R * 4))))
    win.show()
    try:
        assert pump(app, lambda: win.tl is not None)
        win.wave.sel, win.wave.cursor = (R, R * 2), R
        start, per = win.wave.start, win.wave.per
        win.change_rate(44100)
        assert pump(app, lambda: win._job is None)
        assert win.tl.rate == 44100 and len(win.tl) == 44100 * 4 and "Now at 44100 Hz" in win.status.text()
        assert win.wave.sel == (44100, 88200) and win.wave.cursor == 44100 and win.rack_panel.rate == 44100
        assert win.wave.per == pytest.approx(per * 44100 / R)
        win.change_channels(1)
        assert pump(app, lambda: win._job is None) and win.tl.channels == 1
        win.grab()
        win.undo()
        win.undo()
        assert (win.tl.rate, win.tl.channels) == (R, 2) and win.wave.sel == (R, R * 2) and win.rack_panel.rate == R
        assert (win.wave.start, win.wave.per) == (start, pytest.approx(per))
        win.redo()
        assert win.tl.rate == 44100 and win.rack_panel.rate == 44100
        before = win.tl.clips
        win.change_rate(44100)  # already
        assert win._job is None and win.tl.clips is before
    finally:
        win.close()


@pytest.mark.parametrize("bits", [16, 24])
def test_flac_holds_the_very_samples_of_the_wav(tmp_path, bits):
    tl = made(tone(-30.0, 2.0), tmp_path)
    for rack in ((), (fx.Limit(),)):
        want = saved(tl, tmp_path, bits, rack)
        flac.save_flac(tl, tmp_path / "out.flac", bits, rack=rack)
        s = model.open_source(tmp_path / "out.flac", tmp_path / "s")
        assert np.array_equal(np.array(s.frames, np.float64) * s.scale, want)
