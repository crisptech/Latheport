"""Speed and pitch: the length and the pitch come out as asked, each without the other, and no joint clicks."""

from __future__ import annotations

import numpy as np
import pytest

from latheport.sound import model
from latheport.sound import speed as sp
from latheport.sound import window as sw
from latheport.sound.play import Playback
from tests.test_sound_model import wav
from tests.test_sound_window import app, pump  # noqa: F401 - fixture

reelport = pytest.importorskip("reelport")
needs_stretcher = pytest.mark.skipif(not hasattr(reelport, "Stretcher"), reason="this reelport has no Stretcher")
R = 48000


def tone(hz, seconds=2.0, rate=R):
    return 0.4 * np.sin(2 * np.pi * hz * np.arange(round(rate * seconds)) / rate)


def made(x, tmp_path, rate=R):
    x = np.asarray(x, np.float32)
    x = x[:, None] if x.ndim == 1 else x
    return model.Timeline(model.record([x], len(x), rate, x.shape[1], tmp_path / "s"))


def changed(x, tmp_path, speed, semitones=0.0, keep=True, a=0, b=None, rate=R):
    tl = made(x, tmp_path, rate)
    first, last, s = sp.change(tl, a, len(tl) if b is None else b, speed, semitones, tmp_path / "s", keep=keep)
    tl.replace(first, last, s.whole())
    return np.array(tl.frames(0, len(tl)), np.float64)


def heard(y, rate=R):
    """The strongest pitch in the middle of y, Hz."""
    y = y[len(y) // 4:len(y) * 3 // 4]
    f = np.abs(np.fft.rfft(y * np.hanning(len(y)), 1 << 19))
    return np.argmax(f) * rate / (1 << 19)


@needs_stretcher
@pytest.mark.parametrize("rate", [R, 44100])
@pytest.mark.parametrize(("speed", "semitones"), [(1.25, 0), (0.5, 0), (1.0, 3), (1.0, -7.5), (0.8, 5), (2.0, -2), (4.0, 0), (1.0, 12)])
def test_the_length_and_the_pitch_are_what_was_asked(tmp_path, rate, speed, semitones):
    y = changed(tone(440, 3, rate), tmp_path, speed, semitones, rate=rate)[:, 0]
    assert len(y) == round(3 * rate / speed)
    cents = 1200 * np.log2(heard(y, rate) / 440) - 100 * semitones
    assert abs(cents) < 3
    mid = y[len(y) // 4:len(y) * 3 // 4]
    assert np.sqrt((mid ** 2).mean()) == pytest.approx(0.4 / np.sqrt(2), rel=0.05)


def test_a_tape_takes_the_pitch_along(tmp_path):
    """Only a resampling: compared with the same tone made at the higher pitch."""
    y = changed(tone(440, 2), tmp_path, 1.5, 4, keep=False)[:, 0]
    want = tone(660, 2 / 1.5)
    assert len(y) == len(want) == 64000
    assert np.abs(y[2000:-2000] - want[2000:-2000]).max() < 1e-4


@needs_stretcher
def test_pitch_alone_keeps_the_timing(tmp_path):
    """Clicks every 250 ms stay where they were, to 15 ms."""
    x = np.zeros(R * 2)
    t = np.arange(2400) / R
    at = np.arange(R // 8, R * 2 - 4800, R // 4)
    for i in at:
        x[i:i + 2400] += 0.6 * np.sin(2 * np.pi * 700 * t) * np.exp(-t * 90)
    y = changed(x, tmp_path, 1.0, 4)[:, 0]
    level = np.convolve(y ** 2, np.ones(96) / 96, "same")
    for i in at:
        near = level[i - 3000:i + 4000]
        assert abs(np.argmax(near > near.max() * 0.25) - 3000) < 0.015 * R


@needs_stretcher
@pytest.mark.parametrize(("speed", "semitones", "keep"), [(1.3, 0, True), (1.0, 2, True), (0.7, 0, False)])
def test_inside_a_recording_the_rest_stays_and_no_joint_clicks(tmp_path, speed, semitones, keep):
    x = np.stack([tone(300, 3), 0.5 * tone(300, 3)], 1)
    a, b = 40001, 100003
    y = changed(x, tmp_path, speed, semitones, keep, a, b)
    w = x.astype(np.float32)
    n = round((b - a) / speed)
    assert len(y) == len(x) - (b - a) + n
    assert np.array_equal(y[:a + 1], w[:a + 1]) and np.array_equal(y[a + n - 1:], w[b - 1:])
    highest = 300 * 2 ** (abs(semitones) / 12) * (1 if keep else max(1, speed))
    steps = np.abs(np.diff(y[:, 0]))
    assert steps.max() < 1.6 * 0.4 * 2 * np.pi * highest / R


@needs_stretcher
def test_nothing_is_left_in_the_scratch_folder(tmp_path):
    tl = made(tone(440), tmp_path)
    before = set((tmp_path / "s").iterdir())
    _, _, s = sp.change(tl, 0, len(tl), 0.9, 3, tmp_path / "s")
    assert set((tmp_path / "s").iterdir()) - before == {s.path}

    class Stop(Exception):
        pass
    for when in (0.2, 0.8):  # in the first half (stretching) and in the second
        def progress(f, when=when):
            if f > when:
                raise Stop
        with pytest.raises(Stop):
            sp.change(tl, 0, len(tl), 0.9, 3, tmp_path / "s", progress)
    assert set((tmp_path / "s").iterdir()) - before == {s.path}


def test_what_cant_be_done_is_said():
    for args in ((0.2, 0), (4.5, 0), (1, 13), (0.3, 9), (3.5, -8)):
        with pytest.raises(ValueError, match="speed|slow|fast"):
            sp.parts(*args)
    assert sp.parts(1.0, 0) == (1.0, 1) and sp.parts(2.0, 5, keep=False) == (1.0, 2)
    own, up = sp.parts(1.0, 12)
    assert up == 2 and own == 0.5


class Feed:
    """A sound output that plays at once."""

    def __init__(self, rate, channels):
        self.rate, self.at, self.got = rate, 0.0, []

    def play(self, at):
        self.at = at

    def push(self, x):
        self.got.append(x.copy())
        self.at += len(x) / self.rate
        return len(x)

    def now(self):
        return self.at

    def stop(self, at):
        pass

    def close(self):
        pass


def test_the_box(app, tmp_path):  # noqa: F811
    tl = made(np.zeros(R * 12), tmp_path)
    box = sp.SpeedBox(None, tl, 0, len(tl), tmp_path / "s", Playback(Feed))
    got = []
    box.accepted_with.connect(lambda *v: got.append(v))
    assert not box.ok.isEnabled() and not box.listen_button.isEnabled()
    box.speed.setValue(80)
    assert box.length.value() == 15.0 and box.ok.isEnabled()
    box.length.setValue(9.0)
    assert box.speed.value() == pytest.approx(133.3) and box.values()[0] == 12.0 / 9.0  # not the rounded 133.3 %
    box.speed.setValue(30)
    box.pitch.setValue(9)
    assert not box.ok.isEnabled() and "too slow and too high" in box.said.text()
    box.keep.setChecked(False)
    assert box.ok.isEnabled() and not box.pitch.isEnabled() and "down" in box.said.text()
    assert box.values() == (0.3, 0.0, False)
    box.keep.setChecked(True)
    box.speed.setValue(100)
    assert box.ok.isEnabled()
    box.ok.click()
    assert got == [(1.0, 9.0, True, None)]
    box.sound.setCurrentIndex(2)
    box.ok.click()
    assert got[1:] == [(1.0, 9.0, True, True)]


def spoken(seconds=4.0, rate=R, seed=1):
    """Something like speech: a pitch that moves, two resonances, hisses and pauses."""
    rng = np.random.default_rng(seed)
    t = np.arange(round(seconds * rate)) / rate
    phase = 2 * np.pi * np.cumsum(130 + 25 * np.sin(2 * np.pi * 0.7 * t) + 8 * np.sin(2 * np.pi * 2.3 * t)) / rate
    x = sum(np.sin(k * phase) / (1 + abs(k - 5) / 3 + abs(k - 11) / 6) for k in range(1, 24))
    beat = np.sin(2 * np.pi * 1.5 * t)
    return 0.1 * x * (beat > -0.3) + 0.03 * rng.standard_normal(len(t)) * (beat < -0.7)


def struck(seconds=4.0, rate=R, seed=2):
    """A held chord with a hit every quarter second. Returns it and where the hits begin, in seconds."""
    rng = np.random.default_rng(seed)
    t = np.arange(round(seconds * rate)) / rate
    x = sum(0.06 * np.sin(2 * np.pi * hz * k * t) / k for hz in (220, 277.2, 329.6) for k in range(1, 6))
    at = np.arange(0.2, seconds - 0.2, 0.25)
    for s in at:
        i = round(s * rate)
        n = rate // 10
        x[i:i + n] += 0.25 * rng.standard_normal(n) * np.exp(-np.arange(n) / (0.012 * rate))
    return x, at


def test_one_voice_is_told_from_music(tmp_path):
    chord, _ = struck()
    for rate in (R, 22050):
        assert sp.one_voice(made(spoken(rate=rate), tmp_path, rate), 0, 3 * rate)
        assert not sp.one_voice(made(struck(rate=rate)[0], tmp_path, rate), 0, 3 * rate)
    t = np.arange(4 * R) / R  # one note at a time repeats itself as well as a voice does, but its pitch stands still
    notes = sum(np.sin(2 * np.pi * k * 110 * 2 ** (np.floor(t * 4) * 5 % 12 / 12) * t) / k for k in range(1, 9)) * 0.1
    assert not sp.one_voice(made(notes, tmp_path), 0, len(t))
    both = np.stack([spoken(), -spoken()], 1)  # nothing is left of it in mono
    assert sp.one_voice(made(both, tmp_path), 0, len(both))
    assert not sp.one_voice(made(chord + 0.7 * spoken(), tmp_path), 0, len(chord))
    assert not sp.one_voice(made(np.zeros(R), tmp_path), 0, R) and not sp.one_voice(made(spoken(), tmp_path), 0, 500)


@needs_stretcher
def test_the_kind_of_sound_is_found_or_as_asked(tmp_path, monkeypatch):
    asked = []
    real = reelport.Stretcher
    monkeypatch.setattr(reelport, "Stretcher", lambda *a: asked.append(a[3]) or real(*a))
    chord, _ = struck(2.0)
    voice = spoken(2.0)
    for x, want in ((voice, "voice"), (chord, "music")):
        changed(x, tmp_path, 0.8)
        changed(x, tmp_path, 1.0, 3)
        assert asked == [want, want]
        asked.clear()
    tl = made(voice, tmp_path)
    sp.change(tl, 0, len(tl), 0.8, 0.0, tmp_path / "s", voice=False)
    assert asked == ["music"]


@needs_stretcher
@pytest.mark.parametrize("speed", [0.5, 0.75, 1.5, 2.0])
def test_hits_over_a_held_chord_stay_sharp_and_in_time(tmp_path, speed):
    x, at = struck()
    y = changed(x, tmp_path, speed)[:, 0]
    d = np.diff(y, 2) ** 2
    ms = R // 1000
    e = d[:len(d) // ms * ms].reshape(-1, ms).sum(1)
    for s in at / speed * 1000:
        i = round(s)
        before, after = e[i - 12:i - 2].mean(), e[i:i + 5].mean()
        assert after > 20 * before, s  # the player's stretcher fails this at every speed


@needs_stretcher
def test_from_the_menu_with_a_listen_first(app, tmp_path):  # noqa: F811
    x = tone(440, 30)
    win = sw.SoundWindow(str(wav(tmp_path / "a.wav", np.round(x * 32767).astype(np.int16)[:, None])))
    feeds = []
    win.playback.make_feed = lambda rate, ch: feeds.append(Feed(rate, ch)) or feeds[-1]
    win.show()
    try:
        assert pump(app, lambda: win.tl is not None)
        win.wave.sel = (R, R * 29)
        win._refresh()
        win.fx_actions["speed"].trigger()
        box = win.speed_box
        assert box.isVisible() and box.length.value() == 28.0
        box.speed.setValue(200)
        box.pitch.setValue(-12)
        assert not box.ok.isEnabled() or sp.parts(2.0, -12)  # 2 / 0.5 = 4: just possible
        box.listen_button.click()
        assert pump(app, lambda: feeds and box.listen_button.text() == "Listen" and not win.playback.playing)
        played = np.concatenate(feeds[0].got)[:, 0]
        assert len(played) == R * 12 and heard(played) == pytest.approx(220, rel=0.003)  # 12 of its 14 s
        assert len(win.tl) == R * 30 and not win.tl.can_undo()  # listening changes nothing
        box.listen_button.click()  # and at once: the change waits for what is still being made
        box.ok.click()
        assert pump(app, lambda: len(win.tl) == R * 16 and win._job is None)
        assert win.wave.sel == (R, R * 15) and "semitones" in win.status.text() and not win.playback.playing
        win.undo()
        assert len(win.tl) == R * 30
    finally:
        win.close()


@needs_stretcher
def test_change_ends_what_is_being_listened_to(app, tmp_path):  # noqa: F811
    class Slow(Feed):
        def now(self):
            return 0.0  # never gets to the end
    tl = made(tone(440, 4), tmp_path)
    box = sp.SpeedBox(None, tl, 0, len(tl), tmp_path / "s", Playback(Slow))
    box.show()
    box.speed.setValue(150)
    box.listen_button.click()
    assert pump(app, lambda: box.playback.playing) and box.listen_button.text() == "Stop"
    box.ok.click()
    assert not box.playback.playing and not box.heard.isActive()
