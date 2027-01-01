"""The rack's compiled filters (latheport/sound/fast.py, reelport's loops) against the numpy ones they stand in for:
the same samples for every band kind, setting, channel count and block length, the same memory after a knob moves,
and the numpy filters in use where reelport isn't."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import dynamics, eq, fast, model
from latheport.sound import rack as fx
from tests.test_sound_model import wav

RATE = 48000
KINDS = [eq.Band("lowshelf", 90.0, 7.0), eq.Band("peaking", 50.0, -9.0, q=6.0), eq.Band("peaking", 3000.0, 5.0, bw=1.5),
         eq.Band("highshelf", 9000.0, -6.0, slope=0.8), eq.Band("lowpass", 15000.0), eq.Band("highpass", 30.0),
         eq.Band("notch", 1000.0, q=5.0), eq.Band("peaking", 700.0, 12.0, enabled=False)]


def sound(ch: int, n: int = 30000) -> np.ndarray:
    x = np.random.default_rng(ch).standard_normal((n, ch)) * 0.3
    return x * np.where((np.arange(n) // 4000) % 2, 3.0, 0.02)[:, None]


def blocks(unit, x: np.ndarray, sizes=(1, 7, 4096, 513, 2000)) -> np.ndarray:
    out, at, k = [], 0, 0
    while at < len(x):
        n = sizes[k % len(sizes)]
        out.append(unit.process(x[at:at + n].copy()))
        at, k = at + n, k + 1
    return np.concatenate(out)


@pytest.fixture(autouse=True)
def compiled():
    assert fast.library() is not None, "reelport with the rack's loops is needed here"


@pytest.mark.parametrize("ch", [1, 2, 3, 6])
def test_the_equaliser_is_the_numpy_one(ch):
    x = sound(ch)
    want = eq.ParametricEQ(RATE, KINDS).process(x)
    assert np.max(np.abs(blocks(fast.EQ(RATE, KINDS), x) - want)) < 1e-9 and np.max(np.abs(want - x)) > 0.1


@pytest.mark.parametrize("ch", [1, 2, 6])
@pytest.mark.parametrize("settings", [(-30.0, 4.0, 6.0, 5.0, 120.0, 4.0), (-20.0, 20.0, 0.0, 0.0, 30.0, 0.0),
                                      (-50.0, 1.5, 24.0, 80.0, 900.0, -3.0)])
def test_the_compressor_is_the_numpy_one(ch, settings):
    x = sound(ch)
    want = dynamics.Compressor(RATE, *settings).process(x)
    assert np.max(np.abs(blocks(fast.Compressor(RATE, *settings), x) - want)) < 1e-9
    assert np.max(np.abs(want - x * 10 ** (settings[5] / 20))) > 0.01  # it pulls something down


@pytest.mark.parametrize("ch", [1, 2, 6])
@pytest.mark.parametrize("settings", [(-1.0, 2.0, 50.0), (-12.0, 5.0, 400.0), (-6.0, 0.0, 20.0), (-3.0, 30.0, 0.0)])
def test_the_limiter_is_the_numpy_one(ch, settings):
    x = sound(ch)
    ours, reference = fast.Limiter(RATE, *settings), dynamics.Limiter(RATE, *settings)
    assert ours.latency == reference.latency
    got, want = blocks(ours, x), reference.process(x)
    assert np.max(np.abs(got - want)) < 1e-9
    assert np.max(np.abs(got)) <= 10 ** (settings[0] / 20) < np.max(np.abs(x))


def test_settings_changed_in_the_middle_keep_the_memory_as_the_numpy_filters_do():
    x = sound(2)
    pairs = []
    for make in (fast.EQ, eq.ParametricEQ):
        u = make(RATE, KINDS)
        a = u.process(x[:9000].copy())
        u.set_band(1, eq.Band("peaking", 80.0, 6.0, q=2.0))
        u.set_band(7, KINDS[7])
        pairs.append(np.concatenate([a, u.process(x[9000:].copy())]))
    assert np.max(np.abs(pairs[0] - pairs[1])) < 1e-9
    pairs = []
    for make in (fast.Compressor, dynamics.Compressor):
        u = make(RATE, -30.0, 4.0, 6.0, 5.0, 120.0, 4.0)
        a = u.process(x[:9000].copy())
        u.threshold_db, u.release_ms = -18.0, 400.0
        pairs.append(np.concatenate([a, u.process(x[9000:].copy())]))
    assert np.max(np.abs(pairs[0] - pairs[1])) < 1e-9


def test_without_reelport_the_numpy_filters_make_the_same_sound(monkeypatch):
    rack = (fx.EQ(tuple(KINDS[:4])), fx.Compress(threshold_db=-30.0), fx.Limit())
    x = sound(2).astype(np.float32)
    ours = fx.Chain(RATE, rack)
    monkeypatch.setattr(fast, "library", lambda: None)
    numpys = fx.Chain(RATE, rack)
    assert isinstance(ours._units[0], fast.EQ) and isinstance(numpys._units[0], eq.ParametricEQ)
    assert isinstance(numpys._units[1], dynamics.Compressor) and isinstance(numpys._units[2], dynamics.Limiter)
    assert ours.latency == numpys.latency > 0
    assert np.max(np.abs(numpys.process(x) - fast_result(ours, x, monkeypatch))) < 1e-6


def fast_result(chain, x, monkeypatch):
    monkeypatch.undo()
    return chain.process(x)


def test_a_damaged_sample_is_silence_and_nothing_after_it_is_lost(tmp_path):
    x = sound(2, 20000).astype(np.float32)
    bad = x.copy()
    bad[5000, 0], bad[5001, 1], bad[5002, 0] = np.nan, np.inf, -np.inf
    mended = x.copy()
    mended[5000, 0] = mended[5001, 1] = mended[5002, 0] = 0.0
    tl = model.Timeline(model.open_source(wav(tmp_path / "bad.wav", bad, RATE, bits=-32), tmp_path))
    rack = (fx.EQ(tuple(KINDS[:4])), fx.Compress(), fx.Limit())
    got = np.concatenate(list(fx.stream(tl, 0, len(tl), rack)))
    assert np.isfinite(got).all()
    chain = fx.Chain(RATE, rack)
    want = chain.process(np.concatenate([mended, np.zeros((chain.latency, 2), np.float32)]))[chain.latency:]
    assert np.max(np.abs(got - want)) < 1e-6
