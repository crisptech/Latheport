"""Room echo reduction: what rings on after a sound goes down, the sound itself stays, and the sides stay in balance."""

from __future__ import annotations

from itertools import pairwise

import numpy as np
import pytest

from latheport.sound import echo, model
from latheport.sound import window as sw
from tests.test_sound_model import wav
from tests.test_sound_window import app, pump  # noqa: F401 - fixture

R = 48000


def speech(seconds=6, seed=3):
    """Syllables: harmonics of a moving pitch, 180 ms on and 170 ms off, with a pause of 0.7 s now and then."""
    rng, n = np.random.default_rng(seed), R * seconds
    x, on = np.zeros(n), np.zeros(n, bool)
    at = R // 10
    while at + R // 4 < n:
        t = np.arange(round(R * 0.18)) / R
        f = rng.uniform(110, 190)
        s = sum(rng.uniform(0.2, 1) / k * np.sin(2 * np.pi * f * k * t + k) for k in range(1, 30))
        x[at:at + len(t)] += s * np.sin(np.pi * t / 0.18) ** 0.5 * 0.1
        on[at:at + len(t)] = True
        at += round(R * (0.35 if rng.random() > 0.2 else 0.9))
    return x, on


def ringing(x, t60=0.7, seed=1, rate=R):
    n = int(rate * t60)
    h = np.random.default_rng(seed).standard_normal(n) * 10 ** (-3 * np.arange(n) / n)
    h[:rate // 250] = 0
    h /= np.sqrt((h ** 2).sum())
    h[0] = 1
    size = len(x) + n
    return np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(h, size), size)[:len(x)]


def made(x, tmp_path, rate=R):
    x = np.asarray(x, np.float32)
    x = x[:, None] if x.ndim == 1 else x
    return model.Timeline(model.record([x], len(x), rate, x.shape[1], tmp_path / "s"))


def less(x, tmp_path, how="more", a=0, b=None, rate=R):
    tl = made(x, tmp_path, rate)
    first, last, s = echo.reduce(tl, a, len(tl) if b is None else b, how, tmp_path / "s")
    tl.replace(first, last, s.whole())
    return np.array(tl.frames(0, len(tl)), np.float64)


def db(x):
    return 10 * np.log10((np.asarray(x) ** 2).mean() + 1e-20)


@pytest.mark.parametrize("rate", [R, 16000])
def test_what_rings_on_goes_down_and_the_sound_stays(tmp_path, rate):
    x, on = speech()
    x, on = x[::R // rate], on[::R // rate]
    wet = ringing(x, rate=rate)
    off = ~on & (np.convolve(on, np.ones(rate // 20), "same") < 0.5)  # 25 ms clear of a syllable
    down = {}
    for how in echo.AMOUNTS:
        y = less(wet, tmp_path, how, rate=rate)[:, 0]
        down[how] = db(wet[off]) - db(y[off])
        assert abs(db(y[on]) - db(x[on])) < 2, how  # half of what went in was echo
    assert down["more"] > 7 and down["some"] > 4 and down["more"] > down["some"] + 1


@pytest.mark.parametrize("wet", [False, True])
def test_a_held_note_is_not_its_own_echo(tmp_path, wet):
    t = np.arange(R * 2) / R
    x = sum(np.sin(2 * np.pi * 196 * k * t + k) / k for k in range(1, 20)) * 0.1 * np.minimum(1, np.minimum(t, 2 - t) * 30)
    x = ringing(x) if wet else x
    mid = slice(R // 2, R * 3 // 2)
    lost = {how: db(x[mid]) - db(less(x, tmp_path, how)[mid, 0]) for how in echo.AMOUNTS}
    assert lost["some"] < 1.5 and lost["more"] < 7  # 24 dB before how the power falls was looked at


def test_it_comes_out_closer_to_the_dry_sound(tmp_path):
    x, _ = speech()
    wet = ringing(x)

    def level(v):  # 20 ms steps of 12 bands, dB
        w = np.lib.stride_tricks.sliding_window_view(v, 1920)[::960] * np.hanning(1920)
        p = np.abs(np.fft.rfft(w)) ** 2
        e = np.geomspace(4, 200, 13).astype(int)
        return 10 * np.log10(np.stack([p[:, a:b].sum(1) for a, b in pairwise(e)], 1) + 1e-3)
    far = [np.abs(level(v) - level(x)).mean() for v in (wet, less(wet, tmp_path)[:, 0])]
    assert far[1] < far[0] * 0.85


def test_a_steady_tone_and_silence(tmp_path):
    assert not less(np.zeros(R), tmp_path).any()
    x, _ = speech(3)
    first = less(np.concatenate([np.zeros(R), x]), tmp_path)[:, 0]
    assert db(first[R + 4800:R + 6000]) == pytest.approx(db(x[4800:6000]), abs=1.5)  # the first sound has no echo yet


def test_the_sides_stay_in_balance_and_outside_stays_as_it_is(tmp_path):
    x, _ = speech(5)
    wet = np.stack([ringing(x), 0.25 * ringing(x)], 1)
    a, b = R, R * 4
    y = less(wet, tmp_path, "more", a, b)
    w = wet.astype(np.float32)
    assert np.array_equal(y[:a - 240], w[:a - 240]) and np.array_equal(y[b + 240:], w[b + 240:])
    assert not np.array_equal(y[a:b], w[a:b])
    # every channel gets the same gain: the third, the other two together, still is that afterwards
    two = ringing(speech(5, seed=8)[0], seed=9)
    y = less(np.stack([ringing(x), two, ringing(x) + two], 1), tmp_path)
    assert np.abs(y[:, 2] - y[:, 0] - y[:, 1]).max() < 1e-5


def test_nothing_goes_down_by_more_than_the_floor(tmp_path):
    x, _ = speech()
    wet = ringing(x)
    y = less(wet, tmp_path)[:, 0]
    down = [db(wet[i:i + 2400]) - db(y[i:i + 2400]) for i in range(R // 2, len(x) - 2400, 2400)]
    assert 20 < max(down) < 25


def test_one_pass_whatever_the_pieces(tmp_path, monkeypatch):
    from latheport.sound import spectral
    wet = ringing(speech(4)[0])
    whole = less(wet, tmp_path)
    monkeypatch.setattr(spectral, "BLOCK", 7)
    assert np.abs(less(wet, tmp_path) - whole).max() < 1e-6


def test_from_the_menu(app, tmp_path):  # noqa: F811
    wet = ringing(speech(4)[0])
    win = sw.SoundWindow(str(wav(tmp_path / "a.wav", np.round(wet * 32767).astype(np.int16)[:, None])))
    win.show()
    try:
        assert pump(app, lambda: win.tl is not None)
        was, down = win.tl.frames(0, len(win.tl)), {}
        for name, sel in (("mend_some", None), ("mend_more", None), ("mend_more", (R, 2 * R))):
            win.wave.sel = sel
            win._refresh()
            assert win.fx_actions[name].isEnabled()
            win.fx_actions[name].trigger()
            assert pump(app, lambda: win._job is None) and "Room echo taken down" in win.status.text()
            now = win.tl.frames(0, len(win.tl))
            if sel is None:
                down[name] = db(was) - db(now)
            else:
                changed = np.flatnonzero((now != was).any(axis=1))
                assert R - 241 <= changed[0] < R + 2400 and 2 * R - 2400 < changed[-1] < 2 * R + 241
            win.undo()
        assert 0.1 < down["mend_some"] < down["mend_more"] - 0.5
    finally:
        win.close()
