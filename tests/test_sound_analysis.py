"""Spectra read tones at their pitch and level, the scope tells sides that cancel, and the window shows both."""

from __future__ import annotations

import time

import numpy as np
import pytest

from latheport.sound import analysis as an
from latheport.sound import levels, model
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, pump  # noqa: F401 - fixture

R = 48000


def made(x, tmp_path):
    x = np.asarray(x, np.float32)
    return model.Timeline(model.record([x], len(x), R, x.shape[1], tmp_path / "s"))


def tones(n, *pairs):
    t = np.arange(n) / R
    return np.stack([sum(10 ** (db / 20) * np.sin(2 * np.pi * hz * t) for hz, db in side) for side in pairs], 1)


def test_tones_stand_at_their_pitch_and_level(tmp_path):
    tl = made(tones(R * 3, [(1000.0, -20), (5003.7, -50)], [(441.3, -6)]), tmp_path)
    db = an.spectrum(tl, 0, len(tl))
    assert db.shape == (an.SIZE // 2 + 1, 2)
    for side, hz, level in ((0, 1000, -20), (0, 5003.7, -50), (1, 441.3, -6)):
        got = an.peak_hz(db[:, side], R, hz * 1.05)
        assert got[0] == pytest.approx(hz, abs=0.2) and got[1] == pytest.approx(level, abs=0.35)
    assert an.peak_hz(db.max(axis=1), R)[0] == pytest.approx(441.3, abs=0.2)
    assert db[round(10_000 * an.SIZE / R), 1] < -110


def test_only_the_stretch_asked_for_is_read(tmp_path):
    x = tones(R * 2, [(1000.0, -10)])
    x[R:] = tones(R, [(3000.0, -10)])
    tl = made(x, tmp_path)
    for a, b, hz, other in ((0, R, 1000, 3000), (R, R * 2, 3000, 1000), (100, 9000, 1000, 3000),
                            (R, R + 9000, 3000, 1000)):
        db = an.spectrum(tl, a, b)[:, 0]
        assert an.peak_hz(db, R)[0] == pytest.approx(hz, abs=1.5)
        assert db[round(other * an.SIZE / R)] < db.max() - 60


def test_a_long_spectrum_is_the_mean_of_its_windows(tmp_path):
    x = noise(R * 5).astype(np.float32) / 32768
    db = an.spectrum(made(x, tmp_path), 0, len(x))
    win = np.hanning(an.SIZE + 1)[:-1, None]
    starts = [*range(0, len(x) - an.SIZE, an.SIZE // 2), len(x) - an.SIZE]
    p = sum(np.abs(np.fft.rfft(x[k:k + an.SIZE] * win, axis=0)) ** 2 for k in starts) / len(starts)
    assert np.abs(db - 10 * np.log10(p * (2 / win.sum()) ** 2)).max() < 1e-6


def test_notes_and_likeness():
    assert an.note(440) == "A4 +0" and an.note(261.63) == "C4 +0" and an.note(450) == "A4 +39" and an.note(27.5) == "A0 +0"
    x = np.random.default_rng(1).standard_normal((R, 2))
    assert an.alike(x[:, :1].repeat(2, 1)) == pytest.approx(1) and an.alike(x[:, :1] * [1, -0.3]) == pytest.approx(-1)
    assert abs(an.alike(x)) < 0.02 and an.alike(x * [1, 0]) is None


def test_the_scope_shows_the_last_moments_of_two_sides(app):  # noqa: F811
    panel = levels.LevelsPanel()
    panel.resize(190, 600)
    panel.show()
    try:
        panel.start(R, 2)
        x = np.random.default_rng(1).standard_normal((R, 1)) * 0.2
        panel.hear([np.repeat(x, 2, 1).astype(np.float32)[i:i + 4096] for i in range(0, R, 4096)])
        assert panel.scope.isVisible() and panel.scope.value == pytest.approx(1)
        same = panel.scope.grab().toImage()
        panel.hear([(x * [1, -1]).astype(np.float32)])
        assert panel.scope.value == pytest.approx(-1)  # the sound before that is past
        assert panel.scope.grab().toImage() != same
        t = time.perf_counter()
        for _ in range(20):
            panel.scope.grab()
        assert (time.perf_counter() - t) / 20 < 0.02
        panel.start(R, 1)
        assert not panel.scope.isVisible()
        panel.hear([x.astype(np.float32)])
        panel.start(R, 2)
        assert panel.scope.value is None
        panel.resize(190, 300)
        assert not panel.scope.isVisible()
    finally:
        panel.close()


def test_the_window_reads_the_selection(app, tmp_path):  # noqa: F811
    x = np.round(tones(R * 3, [(1000.0, -20)], [(1000.0, -20)]) * 32767).astype(np.int16)
    x[R:R * 2] = np.round(tones(R, [(2500.0, -20)], [(2500.0, -20)]) * 32767)
    win = sw.SoundWindow(str(wav(tmp_path / "a.wav", x)))
    win.show()
    try:
        assert pump(app, lambda: win.tl is not None)
        win.wave.sel = (R + 2000, R * 2 - 2000)
        win.analyse()
        assert pump(app, lambda: win._job is None) and win.spectrum.isVisible()
        c = win.spectrum.curves
        assert "2500." in win.spectrum.said.text() and "0:01.04" in win.spectrum.about.text()
        assert c.hz_at(c.x_of(1234.0)) == pytest.approx(1234.0)
        shown = c.columns()
        assert abs(int(shown[:, 0].argmax()) - c.x_of(2500)) <= 1.5 and shown.max() == pytest.approx(-20, abs=1.5)  # between two bins
        win.spectrum.grab()
        first = win.spectrum
        win.wave.sel = None
        win.analyse()
        assert pump(app, lambda: win._job is None) and win.spectrum is first and "Highest: 1000." in first.said.text()
    finally:
        win.close()
