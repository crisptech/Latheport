"""Finding cuts and silences (latheport/video/finding.py), and taking stretches out of the timeline."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from itertools import pairwise

import numpy as np
import pytest

pytest.importorskip("reelport")
from latheport.video import edits, finding
from latheport.video import sequence as seq
from latheport.video.motion import Stopped


def scene(seed, n, pan=0.0, light=lambda k: 1.0):
    """A view of its own, 36 x 64, that may move and change its light."""
    r = np.random.default_rng(seed)
    small = r.random((8, 40, 3)) * r.uniform(0.3, 1, 3)
    wide = np.repeat(np.repeat(small, 6, 0), 8, 1)
    for k in range(n):
        x = int(abs(pan * k)) % 200
        yield np.clip(wide[4:40, x:x + 64] * light(k) + r.normal(0, 0.01, (36, 64, 3)), 0, 1).astype(np.float32)


def test_cuts_are_found_to_the_frame():
    film = [f for s, n in ((1, 20), (2, 33), (3, 12), (4, 40)) for f in scene(s, n, pan=s)]
    assert finding.cuts(iter(film)) == [20, 53, 65]


def test_what_is_no_cut():
    calm = list(scene(5, 60))
    assert finding.cuts(iter(calm)) == []
    assert finding.cuts(scene(5, 60, pan=9)) == []  # a fast pan
    assert finding.cuts(scene(5, 60, light=lambda k: 0.5 if k >= 30 else 1.0)) == []  # a light goes off
    for n in (1, 2, 3):  # a flash
        film = [np.clip(f * 0.2 + 0.8, 0, 1) if 30 <= k < 30 + n else f for k, f in enumerate(calm)]
        assert finding.cuts(iter(film)) == [], n
        film = [np.ones_like(f) if 30 <= k < 30 + n else f for k, f in enumerate(calm)]  # so bright that nothing else is left
        assert finding.cuts(iter(film)) == [], n
    slow = [a * (1 - k / 60) + b * k / 60 for k, (a, b) in enumerate(zip(calm, scene(6, 60), strict=True))]
    assert finding.cuts(iter(slow)) == []  # a slow dissolve


def test_short_and_stopped():
    assert finding.cuts(iter([])) == [] == finding.cuts(scene(1, 1))
    with pytest.raises(Stopped):
        finding.cuts(scene(1, 50), stopped=lambda: True)


def test_frames_looked_at_follow_the_files_own():
    c = seq.Clip(0, 50, seq.FILE, "x", total=50)
    assert finding.looked_at(c, Fraction(50), 25.0) == list(range(0, 50, 2))
    assert finding.looked_at(c, Fraction(25), 50.0) == list(range(50))


@pytest.mark.parametrize("much", [0.0, 0.01, 0.03, 0.08])
def test_noise_is_measured_next_to_detail(much):
    r = np.random.default_rng(7)
    y, x = np.mgrid[0:360, 0:640] / 40
    a = np.stack([0.45 + 0.25 * np.sin(x * k) * np.cos(y) for k in (1, 1.3, 0.8)], -1)
    a[100:200, 100:400] = r.random((100, 300, 1)) * 0.8 + 0.1  # gravel: no noise, but it looks like some
    a[200:] = 0.01  # so dark that half of the noise is cut off
    got = finding.noise(np.clip(a + r.normal(0, much, a.shape), 0, 1))
    assert got == pytest.approx(much, rel=0.12, abs=0.001)


def test_more_is_taken_out_of_strong_noise_and_no_more_than_there_is_of_light_noise():
    assert finding.much(0.0) == 0 and finding.much(0.008) == 0.008
    assert finding.much(0.045) == pytest.approx(0.054) and finding.much(0.08) == pytest.approx(0.096)
    steps = [finding.much(v / 1000) for v in range(101)]
    assert all(a < b for a, b in pairwise(steps))


RATE = 16000


def talk(*parts, hiss=-70.0, loud=-12.0):
    """Sound and silence by turns, in seconds, over a hiss."""
    r = np.random.default_rng(1)
    x = []
    for k, s in enumerate(parts):
        t = np.arange(round(s * RATE)) / RATE
        x.append(np.sin(2 * np.pi * 220 * t) * 10 ** (loud / 20) * (k % 2 == 0))
    x = np.concatenate(x)
    return finding.levels((x + r.normal(0, 10 ** (hiss / 20), len(x)))[:, None], RATE)


@pytest.mark.parametrize(("hiss", "loud"), [(-80, -6), (-60, -20), (-42, -20), (-45, -33), (-30, -12)])
def test_silences_at_any_loudness(hiss, loud):
    got = finding.quiet(talk(1, 2, 1, 0.3, 1, 1, 0.5, hiss=hiss, loud=loud), least=0.5, keep=0.1)
    assert np.allclose(got, [(1.1, 2.9), (5.4, 6.2)], atol=0.021)


def test_somebody_farther_away_is_no_silence():
    r = np.random.default_rng(3)
    t = np.arange(RATE * 6) / RATE
    x = np.sin(2 * np.pi * 220 * t) * np.select([t < 2, t < 4, t < 5], [0.25, 0.03, 0], 0.25) + r.normal(0, 0.001, len(t))
    assert np.allclose(finding.quiet(finding.levels(x[:, None], RATE), keep=0.1), [(4.1, 4.9)], atol=0.021)


def test_a_click_is_no_end_of_a_silence_and_the_ends_count():
    db = talk(1, 2, 1, 1)
    db[200:203] = -5
    assert np.allclose(finding.quiet(db, keep=0.1), [(1.1, 2.9), (4.1, 5.0)], atol=0.021)
    db[200:206] = -5
    assert len(finding.quiet(db, keep=0.1)) == 3


def test_steady_sound_has_no_silences_and_silence_is_all_one():
    r = np.random.default_rng(2)
    assert finding.quiet(finding.levels(r.normal(0, 0.1, (RATE * 5, 1)), RATE)) == []
    assert np.allclose(finding.quiet(finding.levels(np.zeros((RATE * 5, 2)), RATE)), [(0, 5)])
    assert finding.quiet(finding.levels(np.zeros((0, 1)), RATE)) == []


def test_the_loudest_channel_counts():
    x = np.zeros((RATE, 2))
    x[:, 1] = 0.5
    assert np.allclose(finding.levels(x, RATE), 20 * np.log10(0.5), atol=0.01)


# ---------------------------------------------------------------- the timeline

def line():
    seq.ids_after(1000)
    v = seq.Track(seq.VIDEO, "V", (seq.Clip(0, 100, seq.COLOUR, group=7, id=1), seq.Clip(100, 50, seq.COLOUR, id=2)), id=11)
    a = seq.Track(seq.SOUND, "A", (seq.Clip(0, 100, seq.FILE, "x", total=200, group=7, id=3),), id=12)
    music = seq.Track(seq.SOUND, "M", (seq.Clip(0, 150, seq.FILE, "m", total=500, id=4),), id=13, locked=True)
    return seq.Sequence("", tracks=(v, a, music), markers=(seq.Marker(10), seq.Marker(140)))


def at(s, name):
    return [(c.at, c.end) for t in s.tracks if t.name == name for c in t.clips]


def test_stretches_are_taken_out_on_every_open_track():
    s = edits.without(line(), [(20, 30), (60, 80), (5, 5)])
    assert at(s, "V") == [(0, 70), (70, 120)] and at(s, "A") == [(0, 20), (20, 50), (50, 70)]
    assert at(s, "M") == [(0, 150)]  # locked
    starts = [c.start + c.skip / 30 for t in s.tracks if t.name == "A" for c in t.clips]
    assert np.allclose(starts, [0, 1, 80 / 30])  # what is heard is what was there
    assert [m.at for m in s.markers] == [10, 110]


def test_each_piece_goes_with_its_own_sound_and_stills_stay_whole():
    s = line()
    film = seq.Track(seq.VIDEO, "F", (seq.Clip(0, 100, seq.FILE, "x", total=200, group=7, id=5),), id=14)
    title = seq.Clip(10, 80, seq.TITLE, id=6)
    s = replace(s, tracks=(*s.tracks, film, seq.Track(seq.VIDEO, "T", (title, replace(title, at=90, length=20, id=8)), id=15)))
    s = edits.without(s, [(20, 30), (60, 80)])
    f, a = ([c.group for c in t.clips] for t in s.tracks if t.name in "FA")
    assert f == a and len(set(a)) == 3
    assert at(s, "T") == [(10, 60), (60, 80)]  # two that were two stay two
    moving = seq.Track(seq.VIDEO, "K", (title.with_setting("x", (seq.Key(0, 0.0), seq.Key(79, 100.0))),), id=16)
    s = edits.without(replace(line(), tracks=(moving,)), [(20, 30)])
    assert at(s, "K") == [(10, 20), (20, 80)]


def test_cuts_go_through_what_belongs_together():
    s = edits.cut_at(line(), [1], [70, 20])
    assert at(s, "V") == [(0, 20), (20, 70), (70, 100), (100, 150)] and at(s, "A") == [(0, 20), (20, 70), (70, 100)]
