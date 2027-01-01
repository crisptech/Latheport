"""The multitrack window: files go on tracks, the mouse moves, trims and fades parts, strips change the mix, one drag
is one step for Undo, it plays what the mixer gives, and the session and the mix are saved."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
import shiboken6
from PySide6.QtCore import QPoint, QPointF, Qt

from latheport.sound import mixwindow as mw
from latheport.sound import model
from latheport.sound import play as sp
from latheport.sound import rack as fx
from latheport.sound import session as ses
from latheport.sound import window as sw
from tests.test_sound_model import noise, wav
from tests.test_sound_play import FakeFeed
from tests.test_sound_window import app, pump  # noqa: F401 - fixture

R = 48000
sw_mic = mw.recorder.reelport_mic


@pytest.fixture
def win(app, tmp_path):  # noqa: F811
    w = mw.MixWindow()
    w.playback = sp.Playback(FakeFeed)
    w.ask_close = lambda: "discard"
    w.resize(1200, 720)
    w.show()
    pump(app, lambda: False, 0.05)
    yield w
    if shiboken6.isValid(w):  # a test may have closed it
        w.ask_close = lambda: "discard"
        w.close()


@pytest.fixture
def two(app, win, tmp_path):  # noqa: F811
    """Two tracks: "a" 4 s and "b" 6 s, both from 0; 100 frames a pixel."""
    add(app, win, [wav(tmp_path / "a.wav", noise(R * 4)), wav(tmp_path / "b.wav", noise(R * 6, seed=2))])
    win.lanes.per, win.lanes.start = 400.0, 0.0
    return win


def add(app, win, files, **kw):  # noqa: F811
    win.add_sounds([str(f) for f in files], **kw)
    assert pump(app, lambda: win._job is None)


def drag(lanes, x0, y0, x1, y1, mods=Qt.NoModifier, button=Qt.LeftButton, steps=4):
    def at(x, y):
        return SimpleNamespace(position=lambda: QPointF(x, y), button=lambda: button, buttons=lambda: button,
                               modifiers=lambda: mods)
    lanes.mousePressEvent(at(x0, y0))
    for k in range(1, steps + 1):
        lanes.mouseMoveEvent(at(x0 + (x1 - x0) * k / steps, y0 + (y1 - y0) * k / steps))
        lanes.grab()
    lanes.mouseReleaseEvent(at(x1, y1))


def parts(win, k):
    return [(p.at, p.end) for p in win.session.state.tracks[k].parts]


BODY = mw.TITLE + 30  # a height in a lane, under the title


def test_files_go_on_tracks_of_their_own_named_after_them(two):
    assert [t.name for t in two.session.state.tracks] == ["a", "b"] and parts(two, 0) == [(0, R * 4)]
    assert len(two.strips) == 3 and "2 tracks" in two.status.text() and two.title.text() == "New session •"


def test_one_file_goes_on_the_selected_track_where_there_is_room(app, two, tmp_path):  # noqa: F811
    f = wav(tmp_path / "c.wav", noise(R))
    two.lanes.select(two.session.state.tracks[0].id)
    two.lanes.set_cursor(R * 5)
    add(app, two, [f])
    assert parts(two, 0) == [(0, R * 4), (R * 5, R * 6)]
    two.lanes.set_cursor(R)
    add(app, two, [f])  # in the way of "a": a track of its own
    assert len(two.session.state.tracks) == 3 and parts(two, 2) == [(R, R * 2)]


def test_the_first_file_sets_the_rate_and_others_are_converted(app, win, tmp_path):  # noqa: F811
    add(app, win, [wav(tmp_path / "a.wav", noise(44100), 44100)])
    assert win.session.rate == 44100
    add(app, win, [wav(tmp_path / "b.wav", noise(48000)), wav(tmp_path / "six.wav", noise(44100, 6), 44100)])
    assert win.session.rate == 44100 and parts(win, 1) == [(0, 44100)] and len(win.session.state.tracks) == 2
    assert "b converted from 48000 to 44100 Hz" in win.status.text() and "six has 6 channels" in win.status.text()


def test_a_part_is_dragged_along_and_to_another_track(two):
    two.lanes.cursor = 10 ** 9
    drag(two.lanes, 100, BODY, 350, BODY, Qt.AltModifier)
    assert parts(two, 0) == [(100_000, 100_000 + R * 4)]
    steps = len(two.session._undo)
    drag(two.lanes, 350, BODY, 1000, mw.LANE + BODY, Qt.AltModifier)
    assert parts(two, 0) == [] and parts(two, 1) == [(0, R * 6), (360_000, 360_000 + R * 4)]
    assert len(two.session._undo) == steps + 1 and two.lanes.track == two.session.state.tracks[1].id
    two.undo()
    assert parts(two, 0) == [(100_000, 100_000 + R * 4)]


def test_a_press_without_a_drag_changes_nothing(two):
    n = len(two.session._undo)
    drag(two.lanes, 100, BODY, 101, BODY)
    assert len(two.session._undo) == n and two.lanes.part == two.session.state.tracks[0].parts[0].id
    for x, y in ((1, BODY), (1, 5), (R * 4 / 400, BODY), (R * 4 / 400, 5)):  # its ends and corners
        drag(two.lanes, x, y, x + 1, y)
    assert len(two.session._undo) == n


def test_a_part_snaps_to_its_neighbours_ends(two):
    drag(two.lanes, 100, BODY, 100 + R * 6 / 400 + 4, BODY)  # 4 pixels past the end of "b"
    assert parts(two, 0) == [(R * 6, R * 10)]
    drag(two.lanes, 800, BODY, 803, BODY, Qt.AltModifier)  # with Alt it goes where it is taken
    assert parts(two, 0) == [(R * 6 + 1200, R * 10 + 1200)]


def test_the_ends_trim_and_the_corners_fade(two):
    lanes, end = two.lanes, R * 4 / 400
    drag(lanes, end - 1, BODY, end - 120, BODY, Qt.AltModifier)
    assert parts(two, 0) == [(0, 144_000)]
    drag(lanes, 1, BODY, 50, BODY, Qt.AltModifier)
    assert parts(two, 0) == [(20_000, 144_000)]
    drag(lanes, 50, 5, 100, 5, Qt.AltModifier)
    drag(lanes, 360, 5, 300, 5, Qt.AltModifier)
    p = two.session.state.tracks[0].parts[0]
    assert (p.fade_in, p.fade_out) == (20_000, 24_000)
    drag(lanes, 360, BODY, 5, BODY, Qt.AltModifier)  # past its own start: one frame is left, never none
    assert parts(two, 0) == [(20_000, 20_001)]
    two.undo()
    drag(lanes, 50, BODY, 800, BODY, Qt.AltModifier)
    assert parts(two, 0) == [(143_999, 144_000)]


def test_curve_points_are_added_moved_and_taken_out(two):
    two.toggle_curves()
    lanes = two.lanes
    y = lanes.y_of_db(-10)
    n = len(two.session._undo)
    drag(lanes, 200, lanes.y_of_db(0), 250, y)
    t = two.session.state.tracks[0]
    assert len(t.volume_curve) == 1 and t.volume_curve[0][0] == 100_000
    assert t.volume_curve[0][1] == pytest.approx(-10, abs=0.1) and len(two.session._undo) == n + 1
    drag(lanes, 400, lanes.y_of_db(6), 400, lanes.y_of_db(6))
    drag(lanes, 250, y, 900, y)  # it can't pass the next point
    assert [f for f, _ in two.session.state.tracks[0].volume_curve] == [159_999, 160_000]
    drag(lanes, 400, lanes.y_of_db(6), 400, lanes.y_of_db(6), button=Qt.RightButton)
    assert len(two.session.state.tracks[0].volume_curve) == 1


def test_pan_is_drawn_as_a_curve_and_heard(two):
    two.curve_actions["pan"].trigger()
    lanes = two.lanes
    assert lanes.curves == "pan" and two.curves_button.isChecked() and two.curve_actions["pan"].isChecked()
    assert lanes.y_of(-1) < lanes.y_of(0) < lanes.y_of(1)
    n = len(two.session._undo)
    drag(lanes, 100, lanes.y_of(0), 100, lanes.y_of(-1) - 4)  # all the way left, and past it
    drag(lanes, 300, lanes.y_of(0.9), 300, lanes.y_of(1) + 4)
    drag(lanes, 200, lanes.y_of(0.5), 200, lanes.y_of(0.02))  # near the middle is the middle
    t = two.session.state.tracks[0]
    assert t.pan_curve == ((40_000, -1.0), (80_000, 0.0), (120_000, 1.0)) and t.volume_curve == ()
    assert len(two.session._undo) == n + 3
    two.session.change_track(two.session.state.tracks[1].id, mute=True)
    x = np.concatenate(list(two._chunks(0, 130_000)))
    level = [np.abs(x[a:a + 4000]).max(0) for a in (20_000, 78_000, 124_000)]
    assert level[0][1] < 1e-6 and level[0][0] > 0.01 and level[2][0] < 1e-6 and level[2][1] > 0.01
    assert min(level[1]) > 0.01
    assert lanes.said(-0.4) == "40 left" and lanes.said(0) == "middle"
    two.toggle_curves()  # straight to volume
    assert lanes.curves == "volume" and not two.curve_actions["pan"].isChecked() and lanes.said(-3) == "-3.0 dB"
    two.toggle_curves()
    assert lanes.curves == "" and not two.curves_button.isChecked()


def test_a_fader_drag_is_one_step_and_the_strip_shows_it(two):
    t = two.session.state.tracks[0]
    s = two.strips[t.id]
    n = len(two.session._undo)
    s.volume.setSliderDown(True)
    for v in (-10, -50, -120):
        s.volume.setValue(v)
    s.volume.setSliderDown(False)
    s.volume.setSliderDown(True)
    s.volume.setValue(-200)
    s.volume.setSliderDown(False)
    assert two.session.state.tracks[0].volume_db == -20 and s.volume_said.text() == "-20.0 dB"
    assert len(two.session._undo) == n + 2
    two.undo()
    assert two.session.state.tracks[0].volume_db == -12 and s.volume.value() == -120
    s.pan.setValue(-30)
    s.mute.click()
    two.strips[two.session.state.tracks[1].id].solo.click()
    a, b = two.session.state.tracks
    assert (a.pan, a.mute, b.solo) == (-0.3, True, True) and s.pan_said.text() == "30 left"
    s.name.setText("Bass")
    s.name.editingFinished.emit()
    assert two.session.state.tracks[0].name == "Bass"
    two.strips[0].volume.setValue(-60)
    assert two.session.state.master_db == -6


def test_a_new_bus_and_the_track_going_to_it_are_one_step(two):
    t = two.session.state.tracks[0]
    two.to_bus(t.id, None)
    st = two.session.state
    assert st.tracks[0].bus == st.buses[0].id and len(two.strips) == 4
    two.undo()
    assert two.session.state.buses == () and two.session.state.tracks[0].bus == 0 and len(two.strips) == 3


def test_effects_are_the_selected_strips(two):
    a, b = two.session.state.tracks
    two.lanes.select(a.id)
    two.toggle_rack()
    two.rack_panel.comp_on.setChecked(True)
    two.rack_panel.comp["ratio"].setValue(8)
    assert two.session.state.tracks[0].rack[1] == fx.Compress(ratio=8) and not two.session.state.tracks[1].rack
    two.lanes.select(b.id)
    assert not two.rack_panel.comp_on.isChecked() and two.rack_panel.comp["ratio"].value() == 4
    two.lanes.select(0)
    two.rack_panel.lim_on.setChecked(True)
    assert fx.active(two.session.state.master_rack) and not fx.active(two.session.state.tracks[1].rack)
    two.lanes.select(a.id)
    assert two.rack_panel.comp_on.isChecked() and two.rack_panel.comp["ratio"].value() == 8
    assert two.strips[a.id].more.text() == "fx" and two.strips[b.id].more.text() == "…"


def test_the_effects_panel_is_left_alone_while_it_plays(two, monkeypatch):
    two.lanes.select(two.session.state.tracks[0].id)
    two.toggle_rack()
    loads = []
    monkeypatch.setattr(two.rack_panel, "load", lambda *a: loads.append(a))
    for _ in range(3):
        two._refresh()
    assert not loads


def test_it_plays_the_mix_and_meters_it(app, two):  # noqa: F811
    two.lanes.set_cursor(R)
    two.play()
    assert two.play_button.text() == "Stop" and pump(app, lambda: not two.playback.playing, 10)
    got = np.concatenate(two.playback.feed.pushed)
    m = ses.Mixer(lambda: two.session.state, R)
    want = m.frames(R, R * 6)
    m.close()
    assert got.shape == want.shape and np.abs(got - want).max() < 1e-6
    assert two.lanes.head is None and two.levels.live.true_peak_max is not None


def test_split_delete_and_gain_on_the_selected_part(two):
    t = two.session.state.tracks[0]
    two.lanes.select(t.id, t.parts[0].id)
    two.lanes.set_cursor(R)
    assert two.split_button.isEnabled()
    two.split()
    assert parts(two, 0) == [(0, R), (R, R * 4)] and two.lanes.part is None
    two.lanes.select(t.id, two.session.state.tracks[0].parts[1].id)
    two._gain(-3)
    assert two.session.state.tracks[0].parts[1].gain_db == -3
    two.delete()
    assert parts(two, 0) == [(0, R)] and not two.split_button.isEnabled()


def test_the_mix_is_written_and_says_when_it_is_too_loud(app, two, tmp_path):  # noqa: F811
    out = tmp_path / "mix.wav"
    two.session.change_master(master_db=-6.0)
    two.mix_to(str(out))
    assert pump(app, lambda: two._job is None) and "Wrote mix.wav" in two.status.text() and "over" not in two.status.text()
    src = model.open_source(out, tmp_path / "s")
    m = ses.Mixer(lambda: two.session.state, R)
    assert src.bits == 24 and np.abs(src.frames[:] * src.scale - m.frames(0, R * 6)).max() < 2 ** -23 * 1.01
    m.close()
    two.session.change_master(master_db=12.0)
    two.mix_to(str(out))
    assert pump(app, lambda: two._job is None) and "over full scale" in two.status.text()
    before = (tmp_path / "a.wav").read_bytes()
    two.mix_to(str(tmp_path / "a.wav"))  # a sound of the session itself
    assert two._job is None and "used in the session" in two.status.text()
    assert (tmp_path / "a.wav").read_bytes() == before


def test_a_session_is_saved_opened_and_asked_about(app, two, tmp_path):  # noqa: F811
    two.path = tmp_path / "Song.lpmix"
    assert two.save() and two.title.text() == "Song"
    two.session.change_master(master_db=-3.0)
    two.edited()
    assert two.title.text() == "Song •"
    asked = []
    two.ask_close = lambda: asked.append(1) or "cancel"
    two.close()
    assert asked and two.isVisible()
    other = sw.open_sound(str(two.path))
    try:
        assert isinstance(other, mw.MixWindow) and pump(app, lambda: other._job is None and len(other.session) > 0)
        assert [t.name for t in other.session.state.tracks] == ["a", "b"] and other.session.state.master_db == 0
        assert other.title.text() == "Song" and len(other.strips) == 3
        other.open(str(tmp_path / "a.wav"))
        assert pump(app, lambda: other._job is None) and "isn't a Latheport session" in other.status.text()
        assert len(other.session.state.tracks) == 2  # what was open stays
    finally:
        other.close()


def test_closing_takes_its_scratch_folder_away(app, two):  # noqa: F811
    d = two.scratch
    two.measure()
    assert pump(app, lambda: two._job is None) and any(d.iterdir())
    assert two.levels.about.text() == "The mix" and two.levels.values["integrated"].text() != "-"
    two.session.change_master(master_db=-1.0)
    two.edited()
    assert two.levels.about.text() == "Not measured"
    two.close()
    pump(app, lambda: False, 0.1)
    assert not d.exists()


def test_moving_a_part_reuses_its_picture(two, monkeypatch):
    two.lanes.resize(900, two.lanes.height())  # room for the part where it goes: cut at the edge, it is drawn again
    two.lanes.grab()
    drawn = []
    real = mw.Lanes._draw
    monkeypatch.setattr(mw.Lanes, "_draw", lambda self, *a: drawn.append(1) or real(self, *a))
    drag(two.lanes, 100, BODY, 300, BODY, Qt.AltModifier, steps=10)
    assert len(drawn) <= 2
    two._gain(6)
    two.lanes.grab()
    assert len(drawn) >= 1  # louder: drawn again


# ---- the ruler and recording


def on_ruler(win, x0, x1, button=Qt.RightButton, let_go=True):
    def at(x):
        return SimpleNamespace(position=lambda: QPointF(x, 5), button=lambda: button, buttons=lambda: button)
    win.ruler.mousePressEvent(at(x0))
    win.ruler.mouseMoveEvent(at(x1))
    if let_go:
        win.ruler.mouseReleaseEvent(at(x1))


def test_a_stretch_chosen_on_the_ruler_is_what_plays(app, two):  # noqa: F811
    on_ruler(two, 240, 120)
    assert two.lanes.stretch == (R, R * 2) and two.lanes.cursor == R
    two.play()
    assert pump(app, lambda: not two.playback.playing, 10)
    assert sum(len(x) for x in two.playback.feed.pushed) == R
    two.clear_stretch()
    assert two.lanes.stretch is None
    on_ruler(two, 240, 241)
    assert two.lanes.stretch is None and two.lanes.cursor == R  # a right click alone does nothing


def test_the_left_button_on_the_ruler_moves_the_time(app, two):  # noqa: F811
    on_ruler(two, 240, 120)
    on_ruler(two, 240, 300, Qt.LeftButton)
    assert two.lanes.cursor == 300 * 400 and two.lanes.stretch is None
    two.play()
    on_ruler(two, 100, 200, Qt.LeftButton, let_go=False)
    assert two.lanes.held and two.lanes.shown_time() == 200 * 400  # the marker is in the hand, not where it plays
    on_ruler(two, 100, 200, Qt.LeftButton)
    assert two.playback.playing and two.lanes.cursor == 200 * 400 and two.playback.frame() >= 200 * 400  # on from there


def test_a_drag_held_past_the_edge_scrolls(app, two):  # noqa: F811
    two.lanes.zoom(8, 0)
    on_ruler(two, 50, two.lanes.width() + 60, let_go=False)
    end = two.lanes.stretch[1]
    assert pump(app, lambda: two.lanes.stretch[1] > end + 60 * two.lanes.per, 3) and two.lanes.start > 0
    on_ruler(two, 50, 60)
    was = two.lanes.start
    pump(app, lambda: False, 0.1)
    assert two.lanes.start == was  # and stops when it is let go


# ---- scrolling


def wheel(w, dy, mods=Qt.NoModifier, x=300, y=40):
    from PySide6.QtGui import QWheelEvent
    at = QPointF(x, y)
    e = QWheelEvent(at, w.mapToGlobal(at), QPoint(), QPoint(0, dy), Qt.NoButton, mods, Qt.NoScrollPhase, False)
    w.wheelEvent(e)


def test_zoomed_in_all_of_it_can_be_reached(app, two):  # noqa: F811
    n = len(two.session)
    two.lanes.fit()
    assert not two.along.isEnabled()  # all of it is in sight
    two.lanes.zoom(8)
    assert two.along.isVisible() and two.along.isEnabled()
    assert two.along.mapTo(two, QPoint(0, 0)).x() == two.lanes.mapTo(two, QPoint(0, 0)).x()  # under what it moves
    two.along.setValue(two.along.maximum())
    assert two.lanes.start <= n <= two.lanes.start + two.lanes.shown()
    two.along.setValue(0)
    assert two.lanes.start == 0
    for _ in range(200):
        wheel(two.lanes, -120)  # the plain wheel, as the tracks all fit
    assert two.lanes.start <= n <= two.lanes.start + two.lanes.shown() and two.along.value() == two.along.maximum()
    wheel(two.ruler, 120)
    assert two.lanes.start < n - two.lanes.shown() / 2


def test_with_more_tracks_than_fit_the_wheel_scrolls_them(app, two):  # noqa: F811
    for _ in range(9):
        two.add_track()
    assert pump(app, two.lanes.taller, 5)
    two.lanes.zoom(8, 0)
    was = two.lanes.start
    wheel(two.lanes, -120)
    assert two.lanes.start == was
    wheel(two.lanes, -120, Qt.ShiftModifier)
    assert two.lanes.start > was
    was = two.lanes.start
    wheel(two.ruler, -120)
    assert two.lanes.start > was


def test_scrolling_away_while_it_plays_stays_there(app, two):  # noqa: F811
    two.lanes.zoom(16, 0)
    two.lanes.look(0)
    two.play()
    two.lanes.look(R * 4.0)
    two.lanes.follow(1000)
    assert two.lanes.start == R * 4
    two.lanes.follow(R * 4 + 10)  # it comes into sight: followed from here on
    two.lanes.follow(R * 5 + R // 2)
    assert two.lanes.start > R * 5


class TimedFeed(FakeFeed):
    """Its clock runs with the performance counter from play on, as a device's does."""

    def play(self, at):
        super().play(at)
        self.began, self.at0 = time.perf_counter(), at

    def now(self):
        return self.at0 + time.perf_counter() - self.began


class HeldFeed(TimedFeed):
    """The window and the pushing thread see its clock stop at `hold` seconds until that is None, so a test can look
    at a recording under way however late it gets to run. The recording's own thread always sees the true clock, which
    is what places the take."""

    hold: float | None = 3.0

    def now(self):
        t = super().now()
        if self.hold is None or threading.current_thread().name == "sound editor recording":
            return t
        return min(t, self.hold)


class Froze:
    """The longest the whole process went without running, watched by a thread that only sleeps."""

    def __enter__(self):
        self.longest, self._over = 0.0, threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()
        return self

    def _watch(self):
        last = time.perf_counter()
        while not self._over.wait(0.01):
            now = time.perf_counter()
            self.longest, last = max(self.longest, now - last), now

    def __exit__(self, *_):
        self._over.set()
        self._thread.join()


class Mic:
    """reelport's microphone, noting on closing whether it lost any sound."""

    def __init__(self, mic):
        self.mic, self.lost = mic, 0

    def __getattr__(self, name):
        return getattr(self.mic, name)

    def close(self):
        self.lost = self.mic.stats()["glitches"]
        self.mic.close()


@pytest.fixture
def ready(app, win, tmp_path):  # noqa: F811
    """One track with 4 s of noise, speakers on the performance counter and reelport's tone microphone (a click at
    every whole second of it)."""
    reelport = pytest.importorskip("reelport")
    add(app, win, [wav(tmp_path / "a.wav", noise(R * 4))])
    win.playback = sp.Playback(TimedFeed)
    win.mic_id = reelport.TONE
    win.lanes.per, win.lanes.start = 400.0, 0.0
    return win


def clicks_at(x):
    """Frames where the tone microphone's clicks start."""
    on = np.flatnonzero(np.abs(x - np.convolve(x, np.ones(109) / 109, "same")) > 0.5)
    return on[np.r_[True, np.diff(on) > R // 10]] if len(on) else on


def test_recording_into_a_stretch_replaces_only_that_and_lands_in_step(app, ready):  # noqa: F811
    old = ready.session.state.tracks[0].parts[0]
    ready.playback = sp.Playback(HeldFeed)
    mics = []
    ready.make_mic = lambda i: mics.append(Mic(sw_mic(i))) or mics[-1]
    for attempt in range(5):  # a take made while the PC froze lacks sound, which says nothing about the program
        ready.lanes.stretch, ready.lanes.cursor = (R * 2, R * 3 + R // 2), R * 2
        ready.lanes.select(ready.session.state.tracks[0].id)
        steps = len(ready.session._undo)
        with Froze() as froze:
            if attempt:
                ready.playback.feed.hold = HeldFeed.hold
            ready.record()
            feed = ready.playback.feed
            assert ready.record_button.text() == "Stop" and not ready.add_button.isEnabled() and feed.at0 == 0  # 2 s ahead
            assert pump(app, lambda: ready.lanes.live is not None and ready.lanes.head > R * 2.5, 60)
            ready.lanes.grab()
            assert "recording" in ready.status.text()
            feed.hold = None
            assert pump(app, lambda: ready.recorder is None and ready._job is None, 60)  # it stops by itself
        if froze.longest < 0.3 and not mics[-1].lost:
            break
        ready.undo()
    else:
        pytest.fail(f"the PC froze or the microphone lost sound in all 5 takes (last: {froze.longest:.1f} s)")
    got = ready.session.state.tracks[0].parts
    over = round(ses.JOIN_S * R)
    assert [(p.at, p.end) for p in got] == [(0, R * 2 + over), (R * 2, R * 3 + R // 2), (R * 3 + R // 2 - over, R * 4)]
    assert got[1].name.startswith("Take ") and ready.lanes.part == got[1].id and len(ready.session._undo) == steps + 1
    x = model.Timeline.of(R, 2, got[1].clips).frames(0, got[1].length)[:, 0]
    heard = (clicks_at(x) + got[1].at) / R + feed.began  # the clock when each click should have been heard
    assert len(heard) >= 1 and np.abs(heard - np.round(heard)).max() < 0.002
    assert ready.lanes.live is None and ready.record_button.text() == "Record"
    ready.undo()
    assert ready.session.state.tracks[0].parts == (old,)


def test_what_is_being_replaced_is_not_heard(app, ready):  # noqa: F811
    ready.lanes.stretch = (R, R * 2)
    ready.lanes.select(ready.session.state.tracks[0].id)
    ready.record()
    assert pump(app, lambda: ready.recorder is None and ready._job is None, 10)
    x = np.concatenate(ready.playback.feed.pushed)
    assert np.abs(x[:R - 10]).max() > 0.1 and np.abs(x[R:R * 2]).max() == 0 and np.abs(x[R * 2 + 10:R * 2 + 999]).max() > 0.1


class Holes:
    """A microphone that has heard `seconds` as soon as the speakers play, stamped from that moment on, without the
    `holes` (start and end in seconds); its stamps are `wobble` seconds early and late by turns."""

    rate, channels = R, 1

    def __init__(self, win, seconds, holes=(), wobble=0.0):
        self.win, self.wobble, self.pos, self.reads = win, wobble, 0, 0
        self.holes = [(round(a * R), round(b * R)) for a, b in holes]
        self.end = round(seconds * R)

    def read(self, n):
        began = getattr(self.win.playback.feed, "began", None)
        if began is None or self.pos >= self.end:
            return [], 0.0
        for a, b in self.holes:
            if a == self.pos:
                self.pos = b
        a = self.pos
        self.pos = min([a + 4800, self.end] + [x for x, _ in self.holes if x > a])
        self.reads += 1
        return np.full(self.pos - a, 0.1, np.float32), began + a / R + self.wobble * (-1) ** self.reads

    def stats(self):
        return {"error": None}

    def close(self):
        pass


def record_holes(app, win, seconds, holes=(), wobble=0.0, stretch=None):  # noqa: F811
    """A take from 12 s, or into `stretch`, on a microphone with those holes; what the status then says."""
    win.playback = sp.Playback(TimedFeed)
    mics = []
    win.make_mic = lambda _id: mics.append(Holes(win, seconds, holes, wobble)) or mics[-1]
    win.lanes.set_cursor(R * 12)
    win.lanes.stretch = stretch
    win.record()
    rec = win.recorder
    assert pump(app, lambda: mics[0].pos == mics[0].end and rec.starts_at() is not None, 60)
    if stretch is None:
        win.record()  # stop
    assert pump(app, lambda: win.recorder is None and win._job is None, 60)
    assert "Recorded " in win.status.text()
    return win.status.text()


def test_a_take_says_what_it_lost(app, win):  # noqa: F811
    text = record_holes(app, win, 1.0, [(0.4, 0.7)])
    assert "; Take 1 lost 0.3 s of sound at 0:12.4 while the PC was busy · " in text


def test_a_take_with_several_holes_gives_their_total_and_the_first(app, win):  # noqa: F811
    text = record_holes(app, win, 1.5, [(0.4, 0.7), (1.0, 1.03), (1.2, 1.4)])
    assert "; Take 1 lost 0.5 s of sound in 3 places, the first at 0:12.4, while the PC was busy · " in text


def test_a_short_hole_is_said_to_the_hundredth(app, win):  # noqa: F811
    assert "Take 1 lost 0.03 s of sound at 0:12.4 while" in record_holes(app, win, 1.0, [(0.4, 0.43)])


def test_a_clean_take_says_nothing_of_lost_sound(app, win):  # noqa: F811
    assert "lost" not in record_holes(app, win, 1.0, wobble=0.0004)


def test_only_what_the_take_lacks_is_said(app, win):  # noqa: F811
    """With a stretch, recording starts 2 s ahead of it: a hole there is none of the take's."""
    text = record_holes(app, win, 3.5, [(0.5, 0.8), (1.8, 2.3)], stretch=(R * 12, R * 13))
    assert "Take 1 lost 0.3 s of sound at 0:12.0 while" in text
    win.undo()
    assert "lost" not in record_holes(app, win, 3.5, [(0.5, 0.8)], stretch=(R * 12, R * 13))


def test_recording_in_an_empty_session_goes_on_until_stopped(app, win):  # noqa: F811
    reelport = pytest.importorskip("reelport")
    win.playback, win.mic_id = sp.Playback(TimedFeed), reelport.TONE
    mics = []
    win.make_mic = lambda i: mics.append(Mic(sw_mic(i))) or mics[-1]
    for attempt in range(5):  # as above: a take made while the PC froze says nothing about the program
        with Froze() as froze:
            win.record()
            assert pump(app, lambda: win.lanes.head is not None and win.lanes.head >= R * 1.2, 60)
            win.close()  # stops it and keeps the take
            assert win.isVisible() and pump(app, lambda: win._job is None, 60)
        if froze.longest < 0.3 and not mics[-1].lost:
            break
        win.undo()
    else:
        pytest.fail(f"the PC froze or the microphone lost sound in all 5 takes (last: {froze.longest:.1f} s)")
    assert len(win.session.state.tracks) == 1 and "Recorded 0:01" in win.status.text()
    p = win.session.state.tracks[0].parts[0]
    assert p.at < R * 0.1 and R < p.length < R * 1.6 and win.saved != win.session.state


def test_no_microphone_is_said_and_changes_nothing(two):
    def none(_id):
        raise RuntimeError("There is no microphone")
    two.make_mic = none
    before = two.session.state
    two.record()
    assert "Can't record: There is no microphone" in two.status.text()
    assert two.recorder is None and two.session.state == before and not two.playback.playing


def test_no_sound_output_ends_the_recording(ready):
    def broken(*_a):
        raise RuntimeError("no output")
    ready.playback = sp.Playback(broken)
    ready.record()
    assert "Can't play: no output" in ready.status.text() and ready.recorder is None
    assert not list(ready.scratch.glob("take-*"))


def test_save_as_takes_a_new_name(two, tmp_path, monkeypatch):
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *_a: (str(tmp_path / "New.lpmix"), ""))
    two.path = tmp_path / "Old.lpmix"
    assert two.choose_save() and two.path.name == "New.lpmix" and two.path.exists()
    assert not (tmp_path / "Old.lpmix").exists()
    assert [a.text().split("\t")[0] for a in two.file_menu().actions()] == ["Open…", "Save", "Save as…", "Mix down…"]


def test_a_part_at_another_speed(app, two):  # noqa: F811
    """As a tape, so it needs no stretcher: twice as fast is half as long, its fades too, and the neighbour stays."""
    _, p = two.session.state.tracks[0], two.session.state.tracks[0].parts[0]
    two.session.split(p.id, R * 3)
    one, other = two.session.state.tracks[0].parts
    two.session.change_part(one.id, fade_in=R)
    two.lanes.select(two.session.state.tracks[0].id, one.id)
    two.ask_speed()
    box = two.speed_box
    assert box.isVisible() and box.length.value() == 3.0
    box.keep.setChecked(False)
    box.speed.setValue(200)
    box.ok.click()
    assert pump(app, lambda: two._job is None and parts(two, 0)[0] == (0, R * 3 // 2))
    now = two.session.state.tracks[0].parts
    assert now[0].fade_in == R // 2 and parts(two, 0)[1] == (other.at, other.end)
    two.session.undo()
    assert parts(two, 0)[0] == (0, R * 3)
    two.change_speed(one.id, model.Timeline.of(R, 1, one.clips), 0.5, keep=False)  # longer: it covers the next one
    assert pump(app, lambda: two._job is None)
    assert parts(two, 0) == [(0, R * 6)]


def test_a_part_changed_meanwhile_is_left(app, two):  # noqa: F811
    p = two.session.state.tracks[0].parts[0]
    two.change_speed(p.id, model.Timeline.of(R, 1, p.clips), 2.0, keep=False)
    two.session.trim(p.id, 0, R)
    assert pump(app, lambda: two._job is None)
    assert parts(two, 0) == [(0, R)] and "changed meanwhile" in two.status.text()


# ---------------------------------------------------------------- back to the start, and the window's sections


def press(app, w, key):  # noqa: F811
    from PySide6.QtTest import QTest
    w.activateWindow()
    w.lanes.setFocus()
    app.processEvents()
    QTest.keyClick(w.lanes, key)
    app.processEvents()


@pytest.mark.parametrize("how", ["key", "button"])
def test_there_is_a_way_back_to_the_start_and_to_the_end(app, two, how):  # noqa: F811
    two.lanes.set_cursor(R * 3)
    two.lanes.per, two.lanes.start = 100.0, float(R * 2)  # zoomed in: neither end is in sight
    two.lanes.stretch = (R * 3, R * 4)
    press(app, two, Qt.Key_Home) if how == "key" else two.start_button.click()
    assert two.lanes.cursor == 0 and two.lanes.start == 0 and two.lanes.stretch is None
    press(app, two, Qt.Key_End) if how == "key" else two.end_button.click()
    n = len(two.session)
    assert two.lanes.cursor == n and 0 <= two.lanes.x_of(n) <= two.lanes.width()


def test_back_to_the_start_while_it_plays_plays_on_from_there(app, two):  # noqa: F811
    two.lanes.set_cursor(R * 3)
    two.play()
    two.go(0)
    assert two.playback.playing and two.lanes.cursor == 0 and two.playback.frame() < R * 2
    two.go(len(two.session))
    assert not two.playback.playing  # there is nothing after the end


def test_the_time_is_always_in_sight(two):
    two.lanes.set_cursor(R * 3 // 2)
    assert two.time.text() == "0:01.500" and two.length.text() == "0:06.0"


def test_every_group_of_tools_is_set_apart(win):
    from PySide6.QtWidgets import QToolButton, QWidget

    from latheport.sound import bars
    assert win.tools.y() >= win.header.y() + win.header.height()  # a row of its own, under the file's
    lines = [d.x() for d in win.tools.findChildren(QWidget, "divider")]
    groups: dict[int, set] = {}
    for b in win.tools.findChildren(QToolButton, "tool"):
        groups.setdefault(sum(x < b.x() for x in lines), set()).add(b)
    of = {b: k for k, bs in groups.items() for b in bs}
    assert of[win.play_button] == of[win.record_button] == of[win.start_button] == of[win.end_button]
    assert len({of[b] for b in (win.play_button, win.split_button, win.rack_button)}) == 3
    assert bars.tool  # the same maker for both windows


def test_a_session_file_ends_in_lpmix(app, two, tmp_path):  # noqa: F811
    assert mw.FILES == "Latheport sessions (*.lpmix)"
    two.path = tmp_path / "Song.lpmix"
    assert two.save()
    opened = sw.open_sound(str(tmp_path / "Song.lpmix"))
    try:
        assert isinstance(opened, mw.MixWindow) and pump(app, lambda: opened._job is None)
        assert len(opened.session.state.tracks) == 2
    finally:
        opened.ask_close = lambda: "discard"
        opened.close()


def test_a_part_is_the_colour_sound_has_in_the_video_editor(two):
    from PySide6.QtGui import QColor

    from latheport import theme
    from latheport.video import timeline
    assert timeline.SOUND == theme.SOUND
    two.lanes.select(two.session.state.tracks[1].id)
    i = two.lanes.grab().toImage()
    seen = [i.pixelColor(x, mw.LANE - 9).name() for x in range(20, 400)]
    assert seen.count(QColor(theme.SOUND).name()) > 200


def test_the_track_area_is_one_field_down_to_the_master(two):
    """Its cursor, and the line beside the track heads, don't stop under the last track."""
    assert two.lanes.height() == two.scroll.viewport().height() > 2 * mw.LANE
    assert two.lanes.lane_at(two.lanes.height() - 2) is None
