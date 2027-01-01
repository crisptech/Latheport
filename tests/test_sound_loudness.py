"""The sound editor's loudness (latheport/sound/loudness.py): integrated loudness of the EBU Tech 3341 and 3342
test signals within each case's tolerance (the signals and the checking come from benchmarks/loudness, written
from the documents), with controls that must fail (no K-weighting, no relative gate); the same answer from one
thread or many pieces (pieces that forgot the frames before them would differ); and loudness that follows the
edits."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pytest

from latheport.sound import loudness, model
from tests.test_sound_model import noise, wav

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "loudness"))
import harness
import signals

CASES = [c for c in signals.CASES if "integrated" in c.expect]


def meter(scratch):
    def m(path):
        tl = model.Timeline(model.open_source(path, scratch))
        value = loudness.of_timeline(tl)
        return {"integrated": value} if math.isfinite(value) else {}
    return m


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    return tmp_path_factory.mktemp("ebu")


def integrated_rows(folder, scratch):
    return [r for r in harness.run(meter(scratch), folder, CASES) if r.reading == "integrated"]


def test_every_integrated_case_of_the_ebu_documents_passes(folder, tmp_path):
    rows = integrated_rows(folder, tmp_path)
    assert len(rows) == len(CASES) == 6
    bad = [r for r in rows if r.status != harness.PASSED]
    assert not bad, harness.table(bad)
    worst = max(abs(r.measured - r.expected) for r in rows)
    print(f"{len(rows)} integrated cases, worst difference {worst:.4f} LU")


@pytest.mark.parametrize("broken", ["no k-weighting", "no relative gate"])
def test_a_broken_meter_is_caught(folder, tmp_path, monkeypatch, broken):
    if broken == "no k-weighting":
        monkeypatch.setattr(loudness, "response", lambda rate: np.eye(1, 8192)[0])  # passes the sound unchanged
    else:
        monkeypatch.setattr(loudness, "RELATIVE_GATE", -1000.0)
    rows = integrated_rows(folder, tmp_path)
    assert any(r.status == harness.FAILED for r in rows), broken


def mixed(n=48000 * 20, seed=5):
    x = noise(n, seed=seed).astype(np.float64)
    x[: n // 4] *= 0.05  # a quiet stretch, so the gates matter
    x[n // 2: n // 2 + 48000] *= 3
    return np.clip(x, -32768, 32767).astype(np.int16)


def test_one_thread_and_many_pieces_give_the_same_loudness(tmp_path, monkeypatch):
    tl = model.Timeline(model.open_source(wav(tmp_path / "m.wav", mixed()), tmp_path))
    whole = loudness.of_timeline(tl, threads=1)
    monkeypatch.setattr(loudness, "PIECE", 10007)  # pieces that end mid-block
    many = loudness.of_timeline(tl, threads=6)
    assert many == pytest.approx(whole, abs=1e-9)


def test_loudness_follows_the_edits(tmp_path):
    tl = model.Timeline(model.open_source(wav(tmp_path / "m.wav", mixed()), tmp_path))
    before = loudness.of_timeline(tl)
    tl.amplify(0, len(tl), 0.5)
    assert loudness.of_timeline(tl) == pytest.approx(before - 20 * math.log10(2), abs=1e-6)
    g = loudness.gain_to(loudness.of_timeline(tl), -23.0)
    tl.amplify(0, len(tl), g)
    assert loudness.of_timeline(tl) == pytest.approx(-23.0, abs=1e-6)


def test_silence_and_short_sound_have_no_loudness(tmp_path):
    quiet = model.Timeline(model.open_source(wav(tmp_path / "q.wav", np.zeros((48000, 2), np.int16)), tmp_path))
    assert loudness.of_timeline(quiet) == float("-inf")
    short = model.Timeline(model.open_source(wav(tmp_path / "s.wav", noise(48000 // 4)), tmp_path))
    assert loudness.of_timeline(short) == float("-inf")
    assert loudness.gain_to(float("-inf"), -23) == 1.0


def tl_of(tmp_path, x, rate=48000, name="t.wav"):
    """A timeline of float samples x (n, channels), written as 32-bit float."""
    return model.Timeline(model.open_source(wav(tmp_path / name, x.astype(np.float32), rate, bits=-32), tmp_path))


def tone(seconds, freq, amp, rate=48000):
    t = np.arange(int(seconds * rate)) / rate
    return amp * np.sin(2 * np.pi * freq * t)


def test_silence_and_quiet_parts_are_gated_out(tmp_path):
    rate = 8000
    loud = tone(10, 1000, 0.1, rate)
    alone = loudness.of_timeline(tl_of(tmp_path, loud[:, None], rate, "a.wav"))
    # the loud part, a part 25 dB under it (above -70, below the relative gate), then a long silence
    x = np.concatenate([loud, tone(10, 1000, 0.1 * 10 ** (-25 / 20), rate), np.zeros(rate * 300)])
    got = loudness.of_timeline(tl_of(tmp_path, x[:, None], rate, "b.wav"))
    # within the documents' 0.1 LU: the few 400 ms blocks across the join are partly loud and count (0.07 LU here);
    # without the gates the silence and the quiet part would pull it down by about 3 and 15 LU
    assert got == pytest.approx(alone, abs=0.1)


def test_a_sound_shorter_than_one_400ms_block_has_no_loudness(tmp_path):
    assert loudness.of_timeline(tl_of(tmp_path, tone(0.39, 1000, 0.1)[:, None])) == float("-inf")
    assert math.isfinite(loudness.of_timeline(tl_of(tmp_path, tone(0.41, 1000, 0.1)[:, None], name="u.wav")))


def test_the_lfe_channel_is_left_out(tmp_path):
    x = np.zeros((48000 * 3, 6))
    x[:, 3] = tone(3, 60, 0.5)  # 5.1: L R C LFE Ls Rs
    assert loudness.of_timeline(tl_of(tmp_path, x)) == float("-inf")


@pytest.mark.parametrize("rate", [32000, 44100, 96000])
@pytest.mark.parametrize("freq", [80, 2000, 6000])
def test_a_tone_reads_the_same_at_any_rate(tmp_path, rate, freq):
    ref = loudness.of_timeline(tl_of(tmp_path, tone(3, freq, 0.1)[:, None], 48000, "r.wav"))
    got = loudness.of_timeline(tl_of(tmp_path, tone(3, freq, 0.1, rate)[:, None], rate, "o.wav"))
    assert got == pytest.approx(ref, abs=0.03)
