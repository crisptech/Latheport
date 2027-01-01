"""The video editor's sound (latheport/video/sound.py): where each sample lands, speeds, transitions, levels, nesting."""

from __future__ import annotations

import threading
from dataclasses import replace
from fractions import Fraction

import numpy as np
import pytest

pytest.importorskip("reelport")
from latheport.sound import model
from latheport.sound import session as ses
from latheport.video import sequence as seq
from latheport.video import sound

R = 48000


def wav(path, x, rate=R):
    x = np.asarray(x, np.float32)
    x = x[:, None] if x.ndim == 1 else x
    src = model.record([x], len(x), rate, x.shape[1], path.parent / "made")
    model.save_wav(model.Timeline(src), path, -32)
    return str(path)


@pytest.fixture
def sounds(tmp_path):
    s = sound.Sounds(tmp_path / "scratch")
    yield s
    s.close()


def heard(sounds, p, s, a=0, b=None):
    """The mix of the sequence's samples a to b once everything is there."""
    for _ in range(400):
        st, whole = sounds.state(p, s)
        if whole:
            break
        threading.Event().wait(0.02)
    else:
        raise AssertionError(f"never ready: {sounds.broken}")
    b = round(s.end * s.sound_rate / s.rate) if b is None else b
    m = ses.Mixer(lambda: st, s.sound_rate, 1)
    try:
        return np.concatenate([m.frames(i, min(i + 4096, b)) for i in range(0, b, 4096)])[a:]
    finally:
        m.close()


def one(*clips, rate=Fraction(25), **k):
    s = replace(seq.new_sequence("s", rate=rate), **k)
    tid = next(t.id for t in s.tracks if t.kind == seq.SOUND)
    s = seq.put(s, tid, clips)
    return seq.Project((s,), s.id), s


def noise(n, ch=2, seed=1):
    return np.random.default_rng(seed).uniform(-0.5, 0.5, (n, ch)).astype(np.float32)


def pitch(x, rate=R):
    """The strongest frequency, to a small part of a step of the transform."""
    f = np.abs(np.fft.rfft(x * np.hanning(len(x)), len(x) * 4))
    return np.argmax(f) * rate / (len(x) * 4)


@pytest.mark.parametrize("rate", [Fraction(25), Fraction(30000, 1001), Fraction(24000, 1001)])
def test_every_sample_is_where_it_belongs_and_a_cut_is_not_heard(tmp_path, sounds, rate):
    x = noise(R * 8)
    f = wav(tmp_path / "a.wav", x)
    total = int(8 * rate)
    p, s = one(seq.Clip(7, 100, source=f, skip=31, total=total), rate=rate)
    whole = heard(sounds, p, s)
    a = round(7 * R / rate)
    d = round(float((31 - 7) / rate * R))
    assert not whole[:a].any()
    assert np.array_equal(whole[a:], x[a + d:len(whole) + d])
    for at in (8, 20, 21, 53, 90, 106):
        s2 = seq.cut(s, at)
        assert np.array_equal(heard(sounds, seq.Project((s2,), s2.id), s2), whole)


def test_a_file_at_another_rate_is_converted_once_for_all(tmp_path, sounds):
    t = np.arange(44100 * 4) / 44100
    f = wav(tmp_path / "a.wav", 0.5 * np.sin(2 * np.pi * 1000 * t), 44100)
    p, s = one(seq.Clip(0, 75, source=f, total=100))
    y = heard(sounds, p, s)[:, 0]
    want = 0.5 * np.sin(2 * np.pi * 1000 * np.arange(len(y)) / R)
    assert np.abs(y - want)[2000:].max() < 1e-3


@pytest.mark.parametrize(("speed", "tone"), [(2.0, 1000), (0.5, 1000), (-1.0, 1000), (-2.0, 1000), (8.0, 8000), (0.1, 100)])
def test_speed_keeps_the_pitch_as_far_as_the_stretcher_goes(tmp_path, sounds, speed, tone):
    t = np.arange(R * 8) / R
    f = wav(tmp_path / "a.wav", 0.5 * np.sin(2 * np.pi * 1000 * t))
    c = seq.Clip(0, 25, source=f, speed=speed, start=8 - 1 / 25 if speed < 0 else 0.0, total=int(200 / abs(speed)))
    p, s = one(c)
    y = heard(sounds, p, s)[6000:42000, 0]
    assert abs(pitch(y) - tone) < tone * 0.003
    assert 0.3 < np.sqrt((y ** 2).mean()) < 0.4


def test_backwards_and_fast_sounds_come_at_their_time(tmp_path, sounds):
    x = np.zeros(R * 8, np.float32)
    x[R * 2:R * 2 + 480] = 0.8  # at 2 s
    f = wav(tmp_path / "a.wav", x)
    p, s = one(seq.Clip(0, 100, source=f, speed=-1.0, start=3.0, total=75))
    y = np.flatnonzero(np.abs(heard(sounds, p, s)[:, 0]) > 0.4)
    assert (y[0], y[-1]) == (R - 480, R - 1)  # from 3 s back to 2 s: after 1 s, its end first
    p, s = one(seq.Clip(0, 100, source=f, speed=0.5, start=1.0, total=350))
    y = np.flatnonzero(np.abs(heard(sounds, p, s)[:, 0]) > 0.3)
    assert abs(y[0] - 2 * R) < 0.02 * R


def test_a_speed_that_changes_is_followed(tmp_path, sounds):
    x = np.zeros(R * 10, np.float32)
    for k in range(10):
        x[k * R:k * R + 240] = 0.8  # a click every second
    f = wav(tmp_path / "a.wav", x)
    speed = (seq.Key(0, 1.0), seq.Key(100, 3.0))
    c = seq.Clip(0, 100, source=f, speed=speed, total=0)
    p, s = one(c)
    y = np.abs(heard(sounds, p, s)[:, 0]) > 0.4
    starts = np.flatnonzero(y & ~np.roll(y, 2400) & ~np.roll(y, 1))
    got = [float(c.source_time(i / R * 25, s.rate)) for i in starts]
    clicks = sorted({round(g) for g in got})
    assert clicks == list(range(8))
    assert max(abs(g - round(g)) for g in got) < 0.012


def test_a_transition_fades_one_into_the_other_with_the_power_kept(tmp_path, sounds):
    f, g = wav(tmp_path / "a.wav", noise(R * 8, seed=1)), wav(tmp_path / "b.wav", noise(R * 8, seed=2))
    a = seq.Clip(0, 50, source=f, total=200)
    _, s = one(a, seq.Clip(50, 50, source=g, skip=50, total=200))
    s = seq.join(s, a.id, length=20)
    y = heard(sounds, seq.Project((s,), s.id), s)
    level = np.sqrt((y ** 2).mean(1))
    assert abs(np.sqrt((level[R:R + 2000] ** 2).mean()) / np.sqrt((level[round(1.95 * R):round(2.05 * R)] ** 2).mean()) - 1) < 0.05
    mine = model.Timeline(sounds.raw(f)).frames(0, R * 3)
    k = round(1.6 * R)
    assert np.array_equal(y[:k], mine[:k])  # the first alone up to 10 frames before the cut
    assert np.array_equal(y[round(2.4 * R):], model.Timeline(sounds.raw(g)).frames(round(2.4 * R), 4 * R))


def test_levels_pans_and_tracks(tmp_path, sounds):
    f = wav(tmp_path / "a.wav", np.full((R * 8, 2), 0.25, np.float32))
    fade = (seq.Key(0, -60.0), seq.Key(25, 0.0), seq.Key(50, 0.0, seq.HOLD), seq.Key(60, -20.0))
    c = seq.Clip(0, 100, source=f, total=200).with_setting("level", fade)
    p, s = one(c)
    y = heard(sounds, p, s)[:, 0] / 0.25
    for frame in (5, 12.5, 24, 30, 55, 59.9, 60.1, 99):
        want = 10 ** (c.value("level", frame) / 20)
        assert y[round(frame * R / 25)] == pytest.approx(want, rel=0.002), frame
    s2 = seq.change(s, [c.id], lambda x: x.with_setting("level", 0.0).with_setting("pan", 100.0))
    y = heard(sounds, p.with_sequence(s2), s2)
    assert np.abs(y[100:-100, 0]).max() < 1e-6
    assert y[1000, 1] == pytest.approx(0.25 * 2 ** 0.5, rel=1e-4)
    tid = s.find(c.id)[0].id
    quiet = replace(s, tracks=tuple(replace(t, level=-6.0) if t.id == tid else t for t in s.tracks))
    assert heard(sounds, p, quiet)[R * 2, 0] == pytest.approx(0.25 * 10 ** (-6 / 20), rel=1e-4)
    mute = replace(s, tracks=tuple(replace(t, hidden=True) if t.id == tid else t for t in s.tracks))
    assert not heard(sounds, p, mute).any()


def test_a_nested_sequence_is_heard_and_heard_anew_when_it_changes(tmp_path, sounds):
    x = noise(R * 8)
    f = wav(tmp_path / "a.wav", x)
    c = seq.Clip(0, 100, source=f, total=200)
    p, inner = one(c)
    _, outer = one(seq.Clip(10, 60, kind=seq.SEQUENCE, source=str(inner.id), skip=20, total=100))
    p = p.with_sequence(outer)
    y = heard(sounds, p, outer)
    assert np.array_equal(y[round(0.4 * R):], x[round(0.8 * R):round(0.8 * R) + round(2.4 * R)])
    inner2 = seq.change(inner, [c.id], lambda k: k.with_setting("level", -20.0))
    p2 = p.with_sequence(inner2)
    sounds.state(p2, outer)
    for _ in range(200):
        if not sounds.waiting:
            break
        threading.Event().wait(0.01)
    assert np.allclose(heard(sounds, p2, outer), y * 0.1, atol=1e-6)
    loop = seq.put(inner, next(t.id for t in inner.tracks if t.kind == seq.SOUND), [replace(outer.clips().__next__()[1], source=str(outer.id), at=200)])
    assert sounds.state(p.with_sequence(loop), loop)  # one that holds itself: no endless dive


def test_what_cannot_be_read_is_silent_and_named(tmp_path, sounds):
    (tmp_path / "bad.mp4").write_bytes(b"nothing" * 100)
    p, s = one(seq.Clip(0, 50, source=str(tmp_path / "bad.mp4"), total=50))
    assert not heard(sounds, p, s).any()
    assert str(tmp_path / "bad.mp4") in sounds.broken


def test_six_channels_become_two(tmp_path):
    x = np.zeros((1000, 6), np.float32)
    for c in range(6):
        x[c * 100, c] = 1
    y = model.Timeline(sound.two(model.record([x], 1000, R, 6, tmp_path), tmp_path)).frames(0, 1000)
    h = 2 ** -0.5
    assert [tuple(np.round(y[c * 100], 4)) for c in range(6)] == [tuple(np.round(v, 4)) for v in
                                                                 np.float32([(h, 0), (0, h), (.5, .5), (0, 0), (.5, 0), (0, .5)])]
