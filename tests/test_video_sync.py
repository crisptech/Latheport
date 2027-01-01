"""Putting recordings of one event in step by their sound (latheport/video/sync.py)."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("reelport")
from latheport.sound import model
from latheport.video import sync


def event(rng, seconds, r=48000):
    """Something like speech: bursts of noise of many colours, with pauses."""
    n = int(seconds * r)
    out, t = np.zeros(n), 0
    while t < n:
        long = int(rng.uniform(0.06, 0.25) * r)
        k = min(long, n - t)
        out[t:t + k] += np.convolve(rng.normal(0, 1, k), np.ones(int(rng.integers(2, 30))) / 5, "same") * np.sin(np.linspace(0, np.pi, long))[:k] * rng.uniform(0.2, 1) ** 2
        t += long + int(rng.uniform(0, 0.15) * r if rng.random() < 0.8 else rng.uniform(0.3, 1) * r)
    return out / np.abs(out).max() * 0.5


@pytest.fixture
def src(tmp_path):
    def make(x, rate=48000):
        x = np.asarray(x, np.float32)
        return model.record([x[:, None]], len(x), rate, 1, tmp_path)
    return make


@pytest.mark.parametrize("seed", range(6))
def test_found_to_the_sample_whichever_began_first(src, seed):
    rng = np.random.default_rng(seed)
    e = event(rng, 40)
    a, b = int(rng.uniform(0, 12) * 48000), int(rng.uniform(0, 12) * 48000)
    one = src(e[a:a + 20 * 48000] + rng.normal(0, 0.01, 20 * 48000))
    two = src(e[b:b + 14 * 48000] * 0.2 + rng.normal(0, 0.01, 14 * 48000))
    d, sure = sync.offset(one, two)
    assert sure >= sync.SURE and abs(d - (b - a) / 48000) < 1 / 8000
    back, _ = sync.offset(two, one)
    assert abs(back + d) < 1 / 8000


def test_at_different_rates(src):
    from latheport.sound import resample
    e = event(np.random.default_rng(8), 25)
    one, two = src(e), src(e[3 * 48000:])
    other = resample.convert(model.Timeline(two), 44100, two.path.parent)
    d, sure = sync.offset(one, other)
    assert sure >= sync.SURE and abs(d - 3) < 1 / 8000


def test_strangers_are_not_put_together(src):
    wrong = 0
    for seed in range(12):
        one, two = (src(event(np.random.default_rng(100 * k + seed), 15 + seed)) for k in (1, 2))
        wrong += sync.offset(one, two)[1] >= sync.SURE
    assert wrong == 0


def test_silence_and_snippets_are_no_match(src):
    e = src(event(np.random.default_rng(3), 10))
    for x in (np.zeros(48000 * 5), np.zeros(0), np.ones(100)):
        assert sync.offset(e, src(x)) == (0.0, 0.0) == sync.offset(src(x), e)
