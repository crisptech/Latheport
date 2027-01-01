"""Sample rates are converted exactly in step, flat to 20 kHz, with nothing folded back, however the blocks fall."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import model
from latheport.sound import resample as rs


def timeline(x: np.ndarray, rate: int, tmp_path) -> model.Timeline:
    x = np.asarray(x, np.float32)
    x = x[:, None] if x.ndim == 1 else x
    return model.Timeline(model.record([x], len(x), rate, x.shape[1], tmp_path / "s"))


def tone(hz: float, rate: int, n: int, phase: float = 0.3) -> np.ndarray:
    return 0.5 * np.sin(2 * np.pi * hz * np.arange(n) / rate + phase)


def db(x: np.ndarray) -> float:
    return 20 * np.log10(max(float(np.sqrt(np.mean(np.square(x, dtype=np.float64)))), 1e-12))


PAIRS = [(44100, 48000), (48000, 44100), (96000, 44100), (44100, 96000), (48000, 16000), (8000, 48000), (44100, 47999)]


@pytest.mark.parametrize(("old", "new"), PAIRS)
def test_tones_come_out_as_if_made_at_the_new_rate(old, new, tmp_path):
    """Checked against the tone computed at the new rate, so level, time and phase all count."""
    n = old * 3
    low = min(old, new) / 2
    for hz in (low * 0.03, low * 0.5, low * 0.94):
        out = rs.convert(timeline(tone(hz, old, n), old, tmp_path), new, tmp_path / "s")
        assert out.rate == new and len(out) == rs.length(n, old, new) == -(-n * new // old)
        a, b = new // 4, len(out) - new // 4  # the sudden start and end of a tone ring
        want = tone(hz, new, len(out))
        assert db(out.frames[a:b, 0] - want[a:b]) < db(want) - 110, (hz, old, new)


def test_nothing_folds_back(tmp_path):
    for hz in (22_100, 23_500):  # between 44.1 kHz's half and 48 kHz's
        out = rs.convert(timeline(tone(hz, 48000, 48000 * 2), 48000, tmp_path), 44100, tmp_path / "s")
        assert db(out.frames[9000:-9000, 0]) < db(tone(hz, 48000, 48000)) - 120
    up = rs.convert(timeline(tone(19_000, 44100, 44100 * 2), 44100, tmp_path), 96000, tmp_path / "s")
    x = up.frames[19_200:19_200 + 96_000, 0] * np.blackman(96_000)
    spec = 20 * np.log10(np.abs(np.fft.rfft(x)) + 1e-9)
    assert spec[22_050:].max() < spec[19_000] - 120  # no image of it above


def test_blocks_leave_no_seam(tmp_path, monkeypatch):
    x = np.random.default_rng(1).standard_normal((44100 * 2, 2)) * 0.1
    tl = timeline(x, 44100, tmp_path)
    one = rs.convert(tl, 48000, tmp_path / "s").frames[:]
    monkeypatch.setattr(rs, "BLOCK", 5000)
    many = rs.convert(tl, 48000, tmp_path / "s").frames[:]
    assert np.abs(one - many).max() < 1e-6 and not np.array_equal(one[:, 0], one[:, 1])


def test_an_impulse_stays_where_it_was(tmp_path):
    x = np.zeros(48000)
    x[24_000] = 0.9
    out = rs.convert(timeline(x, 48000, tmp_path), 44100, tmp_path / "s").frames[:, 0]
    assert int(np.abs(out).argmax()) == 22_050


def test_the_same_rate_is_the_same_sound_and_nothing_stays_nothing(tmp_path):
    x = np.random.default_rng(2).standard_normal((70_000, 2)).astype(np.float32) * 0.1
    assert np.array_equal(rs.convert(timeline(x, 48000, tmp_path), 48000, tmp_path / "s").frames[:], x)
    empty = rs.convert(timeline(np.zeros((0, 2)), 48000, tmp_path), 44100, tmp_path / "s")
    assert len(empty) == 0 and empty.rate == 44100
    assert len(rs.convert(timeline(x[:1], 48000, tmp_path), 44100, tmp_path / "s")) == 1


def test_cancelling_leaves_no_file(tmp_path):
    tl = timeline(np.zeros((48000 * 4, 1)), 48000, tmp_path)
    before = sorted((tmp_path / "s").iterdir())

    def stop(_f):
        raise RuntimeError("stopped")
    with pytest.raises(RuntimeError, match="stopped"):
        rs.convert(tl, 44100, tmp_path / "s", stop)
    assert sorted((tmp_path / "s").iterdir()) == before
