"""The rack's other effects: each against what it should do by arithmetic, the same in blocks of any size, the same
played from the middle as from the start, and kept in a session file."""

from __future__ import annotations

import dataclasses
import json

import numpy as np
import pytest

from latheport.sound import effects as ef
from latheport.sound import eq
from latheport.sound import rack as fx

R = 48000
ALL = [ef.Graphic(gains=(3.0, -6, 0, 4, 0, -2, 5, 0, -8, 2)), ef.Gate(threshold_db=-25.0), ef.DeEss(threshold_db=-35.0),
       ef.Delay(time_ms=30.0), ef.Delay(time_ms=20.0, ping_pong=True), ef.Reverb(decay_s=0.4),
       ef.Stereo(gain_db=-2.0, balance=30.0, width=140.0)]
names = [type(e).__name__ + ("2" if getattr(e, "ping_pong", False) else "") for e in ALL]


def noise(n: int, ch: int = 2, seed: int = 1) -> np.ndarray:
    x = np.random.default_rng(seed).standard_normal((n, ch)) * 0.1
    return (x * (0.2 + 0.8 * (np.sin(np.arange(n) / 3000) > 0))[:, None]).astype(np.float32)


def run(effect, x: np.ndarray, rate: int = R) -> np.ndarray:
    return effect.unit(rate).process(np.array(x, np.float64))


def level(x: np.ndarray) -> float:
    return 10 * np.log10(max(float(np.mean(np.square(x, dtype=np.float64))), 1e-20))


def gain_at(effect, hz: float, rate: int = R) -> float:
    t = np.sin(2 * np.pi * hz * np.arange(rate) / rate)[:, None] * 0.1
    return level(run(effect, t, rate)[rate // 2:]) - level(t[rate // 2:])


class Sound:
    """What `stream` reads."""

    def __init__(self, x):
        self.x, self.rate, self.channels = x, R, x.shape[1]

    def __len__(self):
        return len(self.x)

    def frames(self, a, b):
        return self.x[a:b]


@pytest.mark.parametrize("effect", ALL, ids=names)
def test_blocks_of_any_size_give_the_same_sound(effect):
    x = noise(40_000)
    whole = run(effect, x)
    unit, parts, i = effect.unit(R), [], 0
    for n in (1, 700, 4096, 13, 9000, 4096, 40_000):
        parts.append(unit.process(np.array(x[i:i + n], np.float64)))
        i += n
    assert np.abs(np.concatenate(parts) - whole).max() < 1e-9 and np.abs(whole - x).max() > 0.01


@pytest.mark.parametrize("effect", ALL, ids=names)
def test_played_from_the_middle_it_is_the_whole_run(effect):
    s = Sound(noise(R * 4))
    whole = np.concatenate(list(fx.stream(s, 0, len(s), (effect,))))
    part = np.concatenate(list(fx.stream(s, R * 3, R * 3 + 9000, (effect,), 4096)))
    assert np.abs(part - whole[R * 3:R * 3 + 9000]).max() < 2e-6


@pytest.mark.parametrize("effect", ALL, ids=names)
def test_a_session_file_keeps_it(effect):
    assert fx.from_data(json.loads(json.dumps(fx.to_data((effect,))))) == (effect,)


@pytest.mark.parametrize("bad", [
    [{"kind": "delay", "time_ms": 1e12}], [{"kind": "reverb", "decay_s": float("nan")}], [{"kind": "reverb", "decay_s": True}],
    [{"kind": "compressor", "ratio": 0}], [{"kind": "eq", "bands": [{"kind": "wobble"}]}], [{"kind": "eq", "bands": [{}] * 33}],
    [{"kind": "eq", "bands": [{"q": 0}]}], [{"kind": "graphic", "gains": [0.0] * 9}], [{"kind": "graphic", "gains": [1e9] + [0.0] * 9}],
    [{"kind": "stereo", "swap": "no"}], [{"kind": "stereo"}] * 33, [{"kind": "stereo", "gain_db": "5"}], [{"kind": "nothing"}], [{}]])
def test_a_file_with_impossible_effects_is_refused(bad):
    with pytest.raises((KeyError, TypeError, ValueError)):
        fx.from_data(bad)


def test_the_graphic_equaliser_goes_through_its_sliders():
    for gains in ((6.0,) * 10, (0, 0, 12.0, 0, 0, 0, -12.0, 0, 0, 0), (12.0, -12.0) * 5):
        g = ef.Graphic(gains=tuple(map(float, gains)))
        bands = ef.graphic_bands(g.gains, R)
        h = 20 * np.log10(np.abs(eq.ParametricEQ(R, bands).response(np.array(ef.CENTRES))))
        assert np.abs(h - gains).max() < 0.05, (gains, h.round(2))
    assert gain_at(ef.Graphic(gains=(0.0,) * 5 + (6.0,) + (0.0,) * 4), 1000) == pytest.approx(6, abs=0.1)
    low = ef.graphic_bands((6.0,) * 10, 16000)  # the two top sliders are above this sound
    assert all(b.gain_db == 0 for b in low[8:]) and low[3].gain_db > 0


def test_the_gate_lets_loud_sound_through_and_silences_the_rest():
    t = np.arange(R * 4) / R
    x = np.sin(2 * np.pi * 440 * t)[:, None] * np.where(t < 1, 0.5, 0.001)[:, None]
    y = run(ef.Gate(threshold_db=-40.0, range_db=-60.0), x)
    assert level(y[R // 2:R]) == pytest.approx(level(x[R // 2:R]), abs=0.01)
    assert level(y[-R // 4:]) == pytest.approx(level(x[-R // 4:]) - 60, abs=0.5)


def test_the_de_esser_takes_down_loud_hiss_only():
    d = ef.DeEss(freq=6000.0, threshold_db=-40.0)
    assert gain_at(d, 9000) < -12 and abs(gain_at(d, 300)) < 0.1
    assert gain_at(d, 5000) == pytest.approx(0, abs=0.1)
    quiet = noise(R) * 0.001
    late = d.unit(R).latency
    assert 0 < late < R * 0.005
    assert np.abs(run(d, quiet)[late:] - quiet[:-late]).max() < 1e-12  # nothing loud enough: the sound itself


def test_echoes_come_on_time_and_fade():
    x = np.zeros((R, 2))
    x[100] = (0.8, 0.0)
    y = run(ef.Delay(time_ms=100.0, feedback=50.0, level_db=-6.0, high_hz=20_000.0), x)
    assert np.array_equal(y[:4900], x[:4900])
    first, second = y[4900, 0], y[4900 + 4790:4900 + 4810, 0].sum()
    assert first == pytest.approx(0.8 * 10 ** (-6 / 20)) and second == pytest.approx(first * 0.5, rel=0.02)
    assert not y[:, 1].any()
    side = run(ef.Delay(time_ms=100.0, feedback=50.0, level_db=-6.0, ping_pong=True), x)
    power = (side ** 2)[4000:]
    assert power[:3000].sum(axis=0).argmax() == 0 and power[3000:8000].sum(axis=0).argmax() == 1


def test_a_room_fades_by_60_db_in_its_time_and_dulls():
    h = ef.room(R, 2, 1.0, 0.0, 20.0)
    assert not h[:960].any() and np.allclose((h ** 2).sum(axis=0), 1)
    wide = ef.room(R, 8, 1.0, 0.0, 0.0)
    fall = [level(wide[a:a + 4800]) for a in (9600, 33_600)]  # half a second apart: 30 dB
    assert fall[0] - fall[1] == pytest.approx(30, abs=0.6)
    h = h[960:, 0]
    dull = ef.room(R, 1, 1.0, 80.0, 0.0)[:, 0]

    def high(x):
        s = np.abs(np.fft.rfft(x[24_000:28_096])) ** 2
        return 10 * np.log10(s[700:].sum() / s[20:100].sum())
    assert high(dull) < high(h) - 15


def test_reverb_adds_the_room_at_its_level_and_keeps_the_sound():
    x = np.zeros((R * 2, 2))
    x[0] = 1.0
    y = run(ef.Reverb(decay_s=0.5, level_db=-20.0, before_ms=10.0), x)
    assert np.array_equal(y[0], x[0]) and np.abs(y[1:480]).max() < 1e-15
    assert 10 * np.log10((y[1:] ** 2).sum(axis=0)) == pytest.approx([-20, -20], abs=0.01)
    assert abs(np.corrcoef(y[480:, 0], y[480:, 1])[0, 1]) < 0.15  # two ears
    assert [ef.fast_length(n) for n in (1, 7, 1025, 99_000)] == [1, 8, 1080, 102_400]


def test_stereo_tools():
    x = np.array([[0.5, -0.1], [0.2, 0.4]])

    def out(**k):
        return run(ef.Stereo(**k), x)
    assert np.allclose(out(), x) and np.allclose(out(swap=True), x[:, ::-1])
    assert np.allclose(out(width=0.0), x.mean(axis=1, keepdims=True))
    assert np.allclose(out(width=200.0), [[0.8, -0.4], [0.1, 0.5]])
    assert np.allclose(out(turn_right=True), x * [1, -1]) and np.allclose(out(turn_left=True), x * [-1, 1])
    assert np.allclose(out(balance=-100.0), x * [1, 0]) and np.allclose(out(balance=50.0), x * [0.5, 1])
    assert np.allclose(out(gain_db=-20.0), x * 0.1)
    assert np.allclose(run(ef.Stereo(gain_db=-20.0, width=0.0), x[:, :1]), x[:, :1] * 0.1)


def test_effects_keep_their_memory_when_another_is_put_before_them():
    chain = fx.Chain(R, (ef.Delay(time_ms=50.0), fx.Limit()))
    x = noise(2400)
    chain.process(x)
    delay = chain._units[0]
    chain.update((ef.Stereo(gain_db=-1.0), ef.Delay(time_ms=50.0, level_db=-3.0), fx.Limit()))
    assert chain._units[1] is delay and delay.fx.level_db == -3.0
    chain.update((ef.Delay(time_ms=60.0),))
    assert chain._units[0] is not delay


@pytest.mark.parametrize("effect", ALL, ids=names)
def test_a_changed_setting_is_heard(effect):
    """Through Chain.update while running, the same as a chain that always had it, once the old one has faded."""
    field = next(f.name for f in dataclasses.fields(effect) if f.name != "on")
    value = getattr(effect, field)
    other = dataclasses.replace(effect, **{field: tuple(v + 3 for v in value) if isinstance(value, tuple) else value * 0.5})
    x = noise(R * 4)
    a, b = fx.Chain(R, (effect,)), fx.Chain(R, (other,))
    before = a.process(x[:4800])
    assert np.abs(before - b.process(x[:4800])).max() > 1e-4
    a.update((other,))
    end = [c.process(x[4800:])[-R // 2:] for c in (a, b)]
    assert np.abs(end[0] - end[1]).max() < 2e-6
