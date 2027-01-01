"""The sound editor's playback (latheport/sound/play.py and the window's Play): what is pushed to the sound output is
exactly the edited timeline, a stop cancels it, Space plays from the cursor or the selection, the play head follows
and goes when the sound ends, an edit stops playing, and no sound output is said in the window. A fake feed (time
running 20 times faster) watches what is pushed; one test plays a silent file on the real output."""

from __future__ import annotations

import time

import numpy as np
import pytest

from latheport.sound import model
from latheport.sound import play as sp
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_window import app, pump  # noqa: F401 - the app fixture

SPEED = 20.0


class FakeFeed:
    """Takes at most 1,000 frames a push, and no more than a quarter second ahead of its clock (as the real one),
    and keeps them; its clock runs SPEED times faster than the wall's."""

    def __init__(self, rate: int, channels: int):
        self.rate, self.channels = rate, channels
        self.pushed: list[np.ndarray] = []
        self.count = 0  # frames in `pushed`
        self.plays: list[float] = []
        self.stops: list[float] = []
        self.base, self.t0 = 0.0, None
        self.closed = False

    def play(self, seconds):
        self.plays.append(seconds)
        self.base, self.t0 = seconds, time.perf_counter()
        self.pushed, self.count = [], 0

    def push(self, buf):
        assert buf.flags.c_contiguous and buf.dtype == np.float32 and buf.shape[1] == self.channels
        ahead = int((self.now() + 0.25) * self.rate) - int(self.base * self.rate) - self.count
        n = max(0, min(len(buf), 1000, ahead))
        if n == 0:
            return 0
        self.pushed.append(buf[:n].copy())
        self.count += n
        return n

    def now(self):
        return self.base if self.t0 is None else self.base + (time.perf_counter() - self.t0) * SPEED

    def stop(self, seconds):
        self.stops.append(seconds)
        self.base, self.t0 = seconds, None

    def close(self):
        self.closed = True


def timeline(tmp_path, n=48000 * 2, ch=2, rate=48000, name="a.wav"):
    return model.Timeline(model.open_source(wav(tmp_path / name, noise(n, ch), rate), tmp_path))


def wait(until, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not until():
        time.sleep(0.005)
    return until()


def test_it_is_not_said_to_play_before_the_feed_is_told_to(tmp_path):
    """A recording's thread asks the feed where the speakers are once `playing` is true: a feed not yet told to play
    would answer with where it last stopped."""
    said = []

    class Feed(FakeFeed):
        def play(self, seconds):
            said.append(p.playing)
            super().play(seconds)

    tl = timeline(tmp_path)
    p = sp.Playback(Feed)
    p.play(tl, 70000)
    p.stop()
    p.play(tl, 1000)  # the same feed again, further back than it stopped
    assert p.playing and said == [False, False]
    p.close()


def test_what_is_pushed_is_exactly_the_edited_timeline(tmp_path):
    tl = timeline(tmp_path)
    tl.delete(20000, 30000)
    p = sp.Playback(FakeFeed)
    p.play(tl, 1000, 70000)
    assert p.feed.plays == [1000 / 48000]
    assert wait(lambda: p.ended)
    got = np.concatenate(p.feed.pushed)
    assert got.shape == (69000, 2)
    assert np.array_equal(got, tl.frames(1000, 70000))
    assert p.frame() == 70000
    p.close()
    assert p.feed is None


def test_a_stop_ends_the_pushing_and_parks_at_the_start(tmp_path):
    tl = timeline(tmp_path, n=48000 * 60)
    p = sp.Playback(FakeFeed)
    p.play(tl, 4800)
    feed = p.feed
    assert wait(lambda: p.frame() > 4800)
    t0 = time.perf_counter()
    p.stop()
    assert time.perf_counter() - t0 < 0.5, "a stop is at once"
    assert not p.playing and p._thread is None and feed.stops == [0.1]
    n = len(feed.pushed)
    time.sleep(0.1)
    assert len(feed.pushed) == n, "nothing is pushed after a stop"
    assert p.frame() == 4800


def test_another_format_gets_another_feed_and_the_old_one_is_closed(tmp_path):
    p = sp.Playback(FakeFeed)
    p.play(timeline(tmp_path, 4410, 1, 44100, "m.wav"), 0)
    first = p.feed
    assert (first.rate, first.channels) == (44100, 1)
    p.play(timeline(tmp_path, 4800, 2, 48000, "s.wav"), 0)
    assert first.closed and (p.feed.rate, p.feed.channels) == (48000, 2)
    p.close()


def test_what_was_heard_is_what_was_played_in_order_and_never_ahead_of_the_speakers(tmp_path):
    tl = timeline(tmp_path)
    p = sp.Playback(FakeFeed)
    p.play(tl, 5000, 90_000)
    got, behind = [], True
    while not p.ended:
        got += p.heard()
        n = sum(map(len, got))
        behind = behind and 5000 + n <= p.frame()
        time.sleep(0.003)
    got += p.heard()
    assert behind and np.array_equal(np.concatenate(got), tl.frames(5000, 90_000)) and len(got) > 10
    p.play(tl, 20_000)
    assert wait(lambda: p.frame() > 25_000)
    p.stop()  # with sound pushed and not yet heard
    p.play(tl, 0, 1000)  # nothing is left over from the last time
    assert wait(lambda: p.ended) and np.array_equal(np.concatenate(p.heard()), tl.frames(0, 1000))
    p.close()


@pytest.fixture
def win(app, tmp_path):  # noqa: F811
    src = wav(tmp_path / "ten.wav", noise(48000 * 10))
    w = sw.SoundWindow(str(src))
    w.playback = sp.Playback(FakeFeed)
    w.resize(1000, 500)
    w.show()
    assert pump(app, lambda: w.tl is not None and w._job is None)
    yield w
    w.close()


def test_space_plays_from_the_cursor_the_head_follows_and_goes_at_the_end(app, win):  # noqa: F811
    win.wave.cursor = 48000 * 2
    win.play()
    assert win.play_button.text() == "Stop" and win.playback.playing
    assert pump(app, lambda: win.wave.head is not None and win.wave.head > 48000 * 2, 5)
    at = win.wave.head / 48000  # the clock runs fast, so a slow first picture may already show the end
    assert 2 < at <= 10 and f"playing 0:{at:06.3f}"[:-1] in win.status.text()
    assert pump(app, lambda: not win.playback.playing, 10)
    assert win.wave.head is None and win.play_button.text() == "Play"
    assert win.wave.cursor == 48000 * 2, "the cursor stays where it was"


def test_a_selection_plays_just_the_selection_and_space_again_stops(app, win):  # noqa: F811
    win.wave.sel = (48000, 96000)
    win.play()
    assert (win.playback.start, win.playback.end) == (48000, 96000)
    win.play()
    assert not win.playback.playing and win.wave.head is None


def test_an_edit_stops_playing(app, win):  # noqa: F811
    win.wave.sel = (48000, 96000)
    win.play()
    win.delete_selection()
    assert not win.playback.playing and win.wave.head is None
    assert len(win.tl) == 48000 * 9


def test_the_head_turns_the_page_when_it_runs_off_the_view(app, win):  # noqa: F811
    win.wave.zoom(10)
    win.wave.start = 0.0
    shown = win.wave.frames_shown()
    win.wave.follow(int(shown * 1.5))
    assert win.wave.start > 0 and win.wave.x_of(shown * 1.5) < win.wave.width()


def test_no_sound_output_is_said_in_the_window(app, win):  # noqa: F811
    def none(rate, ch):
        raise OSError("no sound device")
    win.playback = sp.Playback(none)
    win.play()
    assert "Can't play: no sound device" in win.status.text()
    assert not win.playback.playing and win.play_button.text() == "Play"


def test_a_silent_file_plays_on_the_real_output(app, tmp_path):  # noqa: F811
    import reelport
    try:
        reelport.SoundFeed(48000, 2).close()
    except reelport.ReelportError as e:
        pytest.skip(f"no sound device: {e}")
    src = wav(tmp_path / "quiet.wav", np.zeros((24000, 2), np.int16))
    w = sw.SoundWindow(str(src))
    w.show()
    try:
        assert pump(app, lambda: w.tl is not None and w._job is None)
        t0 = time.perf_counter()
        w.play()
        assert pump(app, lambda: (w.wave.head or 0) > 0, 3)
        assert pump(app, lambda: not w.playback.playing, 5)
        took = time.perf_counter() - t0
        assert 0.45 <= took <= 1.5, f"half a second of sound took {took:.2f} s"
    finally:
        w.close()
