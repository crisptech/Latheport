"""The spectral view and changes to a box of time and pitch: a tone shows at its pitch and level, a box is taken out or
healed to what surrounds it, and nothing outside it changes by a bit."""

from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from latheport.sound import model, spectral
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, opened, pump  # noqa: F401 - fixtures

RATE = 48000
T = np.arange(RATE * 4) / RATE


def timeline(tmp_path, x, name="x.wav"):
    return model.Timeline(model.open_source(wav(tmp_path / name, np.asarray(x, np.float32), RATE, bits=-32), tmp_path))


def after(tl, first, last, source):
    y = tl.frames(0, len(tl)).copy()
    y[first:last] = source.frames
    return y


def level(x, lo, hi):
    """Mean power between lo and hi Hz, in dB."""
    p = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / RATE)
    return 10 * np.log10(p[(f >= lo) & (f < hi)].mean())


def scene():
    """Noise and a 440 Hz tone, with a phone (2.5 and 3.1 kHz) ringing over frames 72,000 to 105,600."""
    rng = np.random.default_rng(3)
    bg = rng.standard_normal((len(T), 2)) * 0.02 + 0.1 * np.sin(2 * np.pi * 440 * T)[:, None]
    ring = np.zeros(len(T))
    on = slice(72_500, 105_100)
    ring[on] = 0.2 * np.sin(2 * np.pi * 2500 * T[on]) + 0.1 * np.sin(2 * np.pi * 3100 * T[on])
    return bg.astype(np.float32), (bg + ring[:, None]).astype(np.float32)


@pytest.mark.parametrize("hz", [60.0, 440.0, 3000.0, 15000.0])
@pytest.mark.parametrize("per", [100.0, 8.0])
def test_a_tone_shows_at_its_pitch_and_level(tmp_path, hz, per):
    x = np.stack([0.5 * np.sin(2 * np.pi * hz * T), np.zeros(len(T))], 1)
    db = spectral.picture(timeline(tmp_path, x), 40_000, per, 200, 240)
    assert db.shape == (2, 240, 200)
    row = int(db[0, :, 100].argmax())
    shown = spectral.rows_hz(240, RATE)[::-1][row]
    assert abs(np.log(shown / hz)) < max(np.log(RATE / 2 / spectral.LOW_HZ) / 240 * 1.5, RATE / 1024 / hz)
    assert db[0, row, 100] == pytest.approx(-6.02, abs=1.5)  # half of full scale
    assert db[1].max() <= spectral.FLOOR_DB + 0.01  # the silent channel stays empty


def test_a_click_shows_in_its_column_and_nothing_past_the_end(tmp_path):
    x = np.zeros((len(T), 1))
    x[96_000] = 1.0
    db = spectral.picture(timeline(tmp_path, x), 0, 1000.0, 400, 60)
    assert int(db[0].max(axis=0).argmax()) in (95, 96)
    assert (db[:, :, 192:] == spectral.FLOOR_DB).all()
    loud = spectral.picture(timeline(tmp_path, np.ones((5000, 1)) * 0.5, "dc.wav"), 4000, 10.0, 200, 60)
    assert loud[0, :, :100].max() > -60 and (loud[:, :, 100:] == spectral.FLOOR_DB).all()  # right up to the end


def test_the_picture_follows_the_cuts_and_gains(tmp_path):
    rng = np.random.default_rng(1)
    x = rng.standard_normal((len(T), 2)) * 0.1
    tl = timeline(tmp_path, x)
    tl.delete(50_000, 60_000)
    tl.amplify(100_000, 120_000, 0.25)
    flat = timeline(tmp_path, tl.frames(0, len(tl)), "flat.wav")
    a, b = (spectral.picture(t, 30_000, 300.0, 400, 100) for t in (tl, flat))
    assert np.allclose(a, b, atol=1e-3)


def test_a_picture_no_longer_wanted_is_dropped(tmp_path):
    assert spectral.picture(timeline(tmp_path, noise(9000) / 32768), 0, 10.0, 100, 50, lambda: True) is None


def test_taking_out_a_box_leaves_the_rest(tmp_path):
    _, x = scene()
    tl = timeline(tmp_path, x)
    first, last, s = spectral.change(tl, 72_000, 105_600, 2000, 4000, 0.0, tmp_path)
    y = after(tl, first, last, s)
    assert first >= 72_000 - 480 and last <= 105_600 + 480
    assert np.array_equal(y[:first], x[:first]) and np.array_equal(y[last:], x[last:])
    mid = slice(76_000, 101_000)
    assert level(x[mid, 0], 2100, 3900) - level(y[mid, 0], 2100, 3900) > 60
    for lo, hi in ((430, 450), (5000, 8000)):
        assert level(y[mid, 0], lo, hi) == pytest.approx(level(x[mid, 0], lo, hi), abs=0.05)


def test_a_gain_is_the_gain_asked_for(tmp_path):
    _, x = scene()
    tl = timeline(tmp_path, x)
    y = after(tl, *spectral.change(tl, 72_000, 105_600, 300, 600, 0.5, tmp_path))
    mid = slice(76_000, 101_000)
    assert level(y[mid, 0], 430, 450) - level(x[mid, 0], 430, 450) == pytest.approx(-6.02, abs=0.02)


def test_the_next_pitches_over_are_not_touched(tmp_path):
    """Noise just outside the box, two transform bins away, keeps its level."""
    x = noise(len(T), 1).astype(np.float32) / 32768
    tl = timeline(tmp_path, x)
    y = after(tl, *spectral.change(tl, 72_000, 105_600, 2000, 4000, 0.0, tmp_path))
    mid = slice(76_000, 101_000)
    for lo, hi in ((1700, 1940), (4060, 4300)):
        assert level(y[mid, 0], lo, hi) == pytest.approx(level(x[mid, 0], lo, hi), abs=0.3)


def test_a_gain_of_one_changes_nothing(tmp_path):
    _, x = scene()
    tl = timeline(tmp_path, x)
    assert np.array_equal(after(tl, *spectral.change(tl, 72_000, 105_600, 300, 6000, 1.0, tmp_path)), x)


def test_healing_takes_the_ring_out_and_leaves_the_noise(tmp_path):
    bg, x = scene()
    tl = timeline(tmp_path, x)
    y = after(tl, *spectral.change(tl, 72_000, 105_600, 2000, 4000, None, tmp_path))
    box = slice(72_000, 105_600)
    assert level(x[box, 0], 2000, 4000) - level(bg[box, 0], 2000, 4000) > 25  # it was there
    assert level(y[box, 0], 2000, 4000) == pytest.approx(level(bg[box, 0], 2000, 4000), abs=1.5)
    assert level(y[box, 0], 2470, 2530) == pytest.approx(level(bg[box, 0], 2470, 2530), abs=3)


def test_healing_where_nothing_is_wrong_hardly_touches_it(tmp_path):
    bg, _ = scene()
    tl = timeline(tmp_path, bg)
    y = after(tl, *spectral.change(tl, 72_000, 105_600, 2000, 4000, None, tmp_path))
    assert level(y[72_000:105_600, 0], 2000, 4000) == pytest.approx(level(bg[72_000:105_600, 0], 2000, 4000), abs=0.6)


@pytest.mark.parametrize("a, b", [(0, 30_000), (170_000, 192_000)])
def test_healing_at_either_end_uses_the_side_there_is(tmp_path, a, b):
    bg, _ = scene()
    x = bg.copy()
    x[a:b] += (0.3 * np.sin(2 * np.pi * 2500 * T[a:b]))[:, None]
    tl = timeline(tmp_path, x)
    y = after(tl, *spectral.change(tl, a, b, 2000, 3000, None, tmp_path))
    inner = slice(a + 3000, b - 3000)
    assert level(y[inner, 0], 2400, 2600) < level(x[inner, 0], 2400, 2600) - 25


def test_healing_everything_says_why_it_cannot(tmp_path):
    tl = timeline(tmp_path, scene()[0])
    with pytest.raises(ValueError, match="no sound around"):
        spectral.change(tl, 0, len(tl), 100, 200, None, tmp_path / "new")
    with pytest.raises(ValueError, match="empty"):
        spectral.change(tl, 5, 5, 100, 200, None, tmp_path / "new")


def test_a_long_box_is_made_in_pieces_without_seams(tmp_path):
    """Longer than one batch of transforms: a gain on every pitch must still be that gain at every frame."""
    x = np.tile(noise(RATE, 1) / 32768 * 0.5, (12, 1))
    tl = timeline(tmp_path, x)
    y = after(tl, *spectral.change(tl, 10_000, len(x) - 10_000, 0, RATE, 0.5, tmp_path))
    inner = slice(12_000, len(x) - 12_000)
    assert np.abs(y[inner] - tl.frames(0, len(tl))[inner] * 0.5).max() < 1e-5


# ---- in the window

def drag(win, x0, y0, x1, y1):
    w = win.wave
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(x0, y0))
    QTest.mouseMove(w, QPoint(x1, y1))
    w.mouseMoveEvent(_Move(x1, y1))
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(x1, y1))


class _Move:
    def __init__(self, x, y):
        self.x, self.y = x, y

    def position(self):
        from PySide6.QtCore import QPointF
        return QPointF(self.x, self.y)

    def buttons(self):
        return Qt.LeftButton


def test_a_drag_picks_a_box_of_pitch_only_in_the_spectral_view(opened):  # noqa: F811
    win, _, _ = opened
    drag(win, 100, 100, 300, 160)
    assert win.wave.sel and win.wave.band is None
    win.toggle_spectral()
    drag(win, 100, 100, 300, 160)
    lo, hi = win.wave.band
    assert (lo, hi) == (pytest.approx(win.wave.hz_of(160)), pytest.approx(win.wave.hz_of(100))) and lo < hi
    assert "Hz" in win.status.text()
    drag(win, 100, 100, 300, 103)  # level: a stretch of time at every pitch
    assert win.wave.sel and win.wave.band is None
    lane = (win.wave.height() - sw.RULER) / 2
    drag(win, 100, 100, 300, win.wave.height() - 5)  # it stays in the lane it began in
    assert win.wave.band[0] == pytest.approx(win.wave.hz_of(sw.RULER + lane - 1))


def test_delete_takes_the_box_out_and_undo_brings_it_back(app, opened):  # noqa: F811
    win, x, _ = opened
    win.toggle_spectral()
    win.wave.sel, win.wave.band = (100_000, 150_000), (2000.0, 6000.0)
    win.delete_selection()
    assert pump(app, lambda: win._job is None)
    y = win.tl.frames(0, len(win.tl)) * 32768
    assert len(win.tl) == len(x) and "Taken out" in win.status.text()  # the time stays
    assert level(x[105_000:145_000, 0], 2500, 5500) - level(y[105_000:145_000, 0], 2500, 5500) > 60
    assert np.array_equal(y[:99_000], x[:99_000]) and np.array_equal(y[151_000:], x[151_000:])
    win.undo()
    assert np.array_equal(win.tl.frames(0, len(win.tl)) * 32768, x) and not win.tl.can_undo()


def test_louder_works_on_the_box_and_fades_refuse_it(app, opened):  # noqa: F811
    win, x, _ = opened
    win.toggle_spectral()
    win.wave.sel, win.wave.band = (100_000, 150_000), (2000.0, 6000.0)
    win._refresh()
    assert win.fx_actions["louder"].isEnabled() and not win.fx_actions["normalise"].isEnabled()
    for refused in (win.cut, win.copy, win.keep_selection, win.apply_rack, lambda: win.effect("fade_in")):
        refused()
        assert win._job is None and not win.tl.can_undo()
    win.effect("louder")
    assert pump(app, lambda: win._job is None)
    y = win.tl.frames(0, len(win.tl)) * 32768
    assert level(y[105_000:145_000, 0], 2500, 5500) - level(x[105_000:145_000, 0], 2500, 5500) == pytest.approx(3, abs=0.05)


def test_an_edit_made_while_healing_wins(app, opened):  # noqa: F811
    win, x, _ = opened
    win.wave.sel = (100_000, 150_000)
    win.heal()
    win.tl.delete(0, 1000)
    assert pump(app, lambda: win._job is None)
    assert len(win.tl) == len(x) - 1000 and "nothing done" in win.status.text()


def test_the_picture_arrives_is_drawn_and_follows_an_edit(app, opened):  # noqa: F811
    win, _, _ = opened
    win.toggle_spectral()
    pics = win.wave.pictures

    def settled():
        win.wave.grab()
        return pics.image is not None and pics._wanted is None and pics._done[0] == id(win.tl.clips)

    assert pump(app, settled)
    before = pics.image.copy()
    win.tl.amplify(0, len(win.tl) // 2, 0.0)
    assert pump(app, settled)
    left = win.wave.width() // 4
    assert before.pixelIndex(left, 40) > 0 and pics.image.pixelIndex(left, 40) == 0  # silenced: empty
