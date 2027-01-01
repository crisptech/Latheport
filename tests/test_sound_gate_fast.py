"""The gate's per-sample loop run by reelport (sound/fast.py) against the numpy one (sound/dynamics.py), which stays the
reference: the same samples, mask and memory, however the sound is cut into blocks."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import dynamics, fast
from latheport.sound import effects as ef

RATE = 48000

pytestmark = pytest.mark.skipif(
    fast.library() is None or not hasattr(fast.library(), "rack_gate"), reason="reelport with the gate isn't here")

SETTINGS = [
    {},
    {"threshold_db": -40.0, "hysteresis_db": 6.0, "attack_ms": 2.0, "hold_ms": 30.0, "release_ms": 80.0},
    {"threshold_db": -30.0, "hysteresis_db": 0.0, "attack_ms": 0.0, "hold_ms": 0.0, "release_ms": 0.0, "detector_ms": 0.0},
    {"threshold_db": -35.0, "hysteresis_db": 12.0, "attack_ms": 0.1, "hold_ms": 250.0, "release_ms": 400.0, "range_db": -24.0,
         "detector_ms": 2.0},
    {"threshold_db": -20.0, "range_db": -120.0, "hold_ms": 1.0, "detector_ms": 40.0},
]


def bursts(frames: int, channels: int, seed: int = 3) -> np.ndarray:
    """Noise that swings between loud and quiet stretches, so the gate opens and closes many times."""
    r = np.random.default_rng(seed)
    level = np.repeat(r.choice([0.002, 0.01, 0.05, 0.5], size=frames // 1500 + 1, p=[0.3, 0.2, 0.2, 0.3]), 1500)[:frames]
    return (r.uniform(-1, 1, (frames, channels)) * level[:, None]).astype(np.float64)


def cut(sound: np.ndarray, gate, sizes: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """The sound through `gate` in blocks of these lengths (round and round), as copies."""
    out, masks, at, k = [], [], 0, 0
    while at < len(sound):
        n = sizes[k % len(sizes)]
        y, m = gate.process(sound[at:at + n].copy(), return_mask=True)
        out.append(y)
        masks.append(m)
        at += n
        k += 1
    return np.concatenate(out), np.concatenate(masks)


def memory(gate) -> list[float]:
    if isinstance(gate, fast.Gate):
        return [float(v) for v in gate._state]
    return [gate._env, float(gate._open), float(gate._below), gate._g]


@pytest.mark.parametrize("settings", SETTINGS, ids=range(len(SETTINGS)))
@pytest.mark.parametrize("channels", [1, 2, 5])
def test_the_compiled_gate_gives_the_numpy_gates_samples_mask_and_memory(channels: int, settings: dict) -> None:
    x = bursts(RATE * 2, channels)
    ref = dynamics.Gate(RATE, **settings)
    want, want_mask = ref.process(x.copy(), return_mask=True)
    assert want_mask.any() and not want_mask.all(), "the test sound must open and close the gate"
    for sizes in ([len(x)], [4096], [1, 7, 513, 64, 2000, 95], [4080, 1, 4079]):
        g = fast.Gate(RATE, **settings)
        got, got_mask = cut(x, g, sizes)
        assert got.dtype == np.float64 and np.abs(got - want).max() <= 1e-9, sizes
        assert np.array_equal(got_mask, want_mask), sizes
        assert np.allclose(memory(g), memory(ref), rtol=0, atol=1e-12), sizes


def test_the_numpy_gate_cut_into_blocks_is_the_numpy_gate_whole() -> None:
    """The reference holds its own state across blocks (so the comparison above compares like with like)."""
    x = bursts(RATE, 2)
    whole = dynamics.Gate(RATE).process(x.copy())
    ref = dynamics.Gate(RATE)
    parts = np.concatenate([ref.process(x[i:i + 777].copy()) for i in range(0, len(x), 777)])
    assert np.abs(parts - whole).max() <= 1e-12


def test_the_comparison_can_fail() -> None:
    """A control: a gate with one number off must be told apart from the reference by these checks."""
    x = bursts(RATE * 2, 2)
    base = {"threshold_db": -30.0, "hysteresis_db": 6.0, "attack_ms": 1.0, "hold_ms": 5.0, "release_ms": 100.0, "range_db": -30.0,
                "detector_ms": 10.0}
    want = dynamics.Gate(RATE, **base).process(x.copy())
    assert np.abs(fast.Gate(RATE, **base).process(x.copy()) - want).max() <= 1e-9
    for name, other in {"attack_ms": 1.5, "release_ms": 90.0, "hold_ms": 6.0, "threshold_db": -29.0, "hysteresis_db": 5.0,
                            "range_db": -29.0, "detector_ms": 11.0}.items():
        got = fast.Gate(RATE, **{**base, name: other}).process(x.copy())
        assert np.abs(got - want).max() > 1e-6, name


@pytest.mark.parametrize("dtype", [np.float32, np.int16, np.float64])
def test_other_kinds_of_input_come_back_as_the_numpy_gate_gives_them(dtype) -> None:
    x = bursts(RATE, 2)
    x = (x * 20000).astype(np.int16) if dtype == np.int16 else x.astype(dtype)
    keep = x.copy()
    want, want_mask = dynamics.Gate(RATE, -50.0 if dtype != np.int16 else 0.0).process(x, return_mask=True)
    got, got_mask = fast.Gate(RATE, -50.0 if dtype != np.int16 else 0.0).process(x, return_mask=True)
    assert got.dtype == want.dtype and got.shape == want.shape
    assert np.abs(got.astype(np.float64) - want.astype(np.float64)).max() <= (1e-6 if dtype == np.float32 else 1e-9)
    assert np.array_equal(got_mask, want_mask)
    if dtype != np.float64:
        assert np.array_equal(x, keep), "a copy is made when the input isn't float64"


def test_a_float64_block_is_gated_in_place_and_returned() -> None:
    x = bursts(RATE // 2, 2)
    g = fast.Gate(RATE)
    y = g.process(x)
    assert y is x
    assert np.abs(x - dynamics.Gate(RATE).process(bursts(RATE // 2, 2))).max() <= 1e-9
    f = np.asfortranarray(bursts(1000, 2))  # not C-contiguous: copied, not touched
    keep = f.copy()
    out = fast.Gate(RATE).process(f)
    assert out is not f and np.array_equal(f, keep)
    ro = bursts(1000, 2)
    ro.flags.writeable = False
    assert fast.Gate(RATE).process(ro).shape == ro.shape


def test_an_empty_block_and_a_bad_shape() -> None:
    g = fast.Gate(RATE)
    y, m = g.process(np.zeros((0, 2)), return_mask=True)
    assert y.shape == (0, 2) and m.shape == (0,) and m.dtype == bool
    with pytest.raises(ValueError):
        g.process(np.zeros(10))
    with pytest.raises(ValueError):
        fast.Gate(RATE, hysteresis_db=-1.0)


def test_settings_changed_between_blocks_are_followed_and_reset_starts_again() -> None:
    x = bursts(RATE * 2, 2)
    ref, g = dynamics.Gate(RATE), fast.Gate(RATE)
    for i, start in enumerate(range(0, len(x), 6000)):
        for unit in (ref, g):
            unit.threshold_db = -50.0 + 4.0 * (i % 5)
            unit.attack_ms = 0.5 + i % 3
            unit.hold_ms = 20.0 + 10.0 * (i % 4)
            unit.release_ms = 50.0 + 20.0 * (i % 2)
            unit.range_db = -80.0 + 10.0 * (i % 3)
        a, am = ref.process(x[start:start + 6000].copy(), return_mask=True)
        b, bm = g.process(x[start:start + 6000].copy(), return_mask=True)
        assert np.abs(a - b).max() <= 1e-9 and np.array_equal(am, bm), i
    g.reset()
    fresh = dynamics.Gate(RATE, g.threshold_db, attack_ms=g.attack_ms, hold_ms=g.hold_ms, release_ms=g.release_ms,
                          range_db=g.range_db)
    assert np.abs(g.process(x[:3000].copy()) - fresh.process(x[:3000].copy())).max() <= 1e-9


def test_an_hour_of_state_is_not_needed_a_long_hold_is_counted_exactly() -> None:
    """A hold of 3 s (144000 frames) in blocks that end inside it."""
    x = np.zeros((RATE * 8, 1))
    x[:RATE // 10] = 0.5
    ref = dynamics.Gate(RATE, hold_ms=3000.0, detector_ms=1.0)
    want, wm = ref.process(x.copy(), return_mask=True)
    g = fast.Gate(RATE, hold_ms=3000.0, detector_ms=1.0)
    got, gm = cut(x, g, [9999, 1, 70001])
    assert np.array_equal(gm, wm) and np.abs(got - want).max() <= 1e-9
    assert 3.0 < wm.sum() / RATE < 3.3


def test_the_rack_makes_the_compiled_gate_and_falls_back_without_the_library(monkeypatch) -> None:
    unit = ef.Gate(threshold_db=-45.0, range_db=-24.0, hold_ms=150.0, release_ms=250.0).unit(RATE)
    assert isinstance(unit, fast.Gate)
    x = bursts(RATE, 2)
    assert np.abs(unit.process(x.copy()) - dynamics.Gate(
        RATE, -45.0, attack_ms=1.0, hold_ms=150.0, release_ms=250.0, range_db=-24.0).process(x.copy())).max() <= 1e-9
    monkeypatch.setattr(fast, "library", lambda: None)
    assert type(ef.Gate().unit(RATE)) is dynamics.Gate
