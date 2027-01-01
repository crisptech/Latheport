"""The timeline widget (latheport/video/timeline.py), driven the way a hand drives it: mouse, wheel and drop events sent to
a widget of a fixed size and zoom (offscreen). The widget only says what was asked for (its `edit` signal carries a
function from a Sequence to a new one), so each test applies that function to the sequence and checks the numbers.

Layout used throughout (4 pixels a frame, nothing scrolled, 30 a second): frame f is at x = 168 + 4 f, the rows from the
top are Video 2 (y 28 to 86), Video 1 (88), Sound 1 (148), Sound 2 (198).

Video 1: a 20-80 (its sound on Sound 1 the same), b 100-160, d 160-200 (touching b); Video 2: c 45-100. Every file has
hidden content before and after, so trims can go both ways."""

from __future__ import annotations

import time
import warnings
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QHelpEvent,
    QMouseEvent,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QToolTip

from latheport import theme
from latheport.video import edits, timeline
from latheport.video import sequence as seq
from latheport.video.timeline import HEAD, RULER

BASE = 2 * 10**6
seq.ids_after(BASE + 1000)
LEFT, RIGHT, MIDDLE = Qt.LeftButton, Qt.RightButton, Qt.MiddleButton
CTRL, SHIFT, ALT = Qt.ControlModifier, Qt.ShiftModifier, Qt.AltModifier


def world():
    s = seq.new_sequence()
    v1, v2, s1, _ = (t.id for t in s.tracks)
    g = seq.new_id()
    a = seq.Clip(20, 60, seq.FILE, "a", skip=40, total=200, group=g, name="a")
    snd = replace(a, id=seq.new_id(), name="a sound")
    b = seq.Clip(100, 60, seq.FILE, "b", total=100, name="b")
    d = seq.Clip(160, 40, seq.FILE, "d", skip=30, total=200, name="d")
    c = seq.Clip(45, 55, seq.FILE, "c", skip=20, total=150, name="c")
    s = seq.put(s, v1, [a, b, d])
    s = seq.put(s, v2, [c])
    s = seq.put(s, s1, [snd])
    return s, SimpleNamespace(a=a, snd=snd, b=b, d=d, c=c, v1=v1, v2=v2, s1=s1, s2=s.tracks[3].id, g=g)


class Rig:
    """A timeline of 900 x 420 with everything it says written down."""

    def __init__(self, tl: timeline.Timeline):
        self.tl = tl
        self.edits, self.said, self.peeks, self.moves, self.asked, self.opened, self.dropped = [], [], [], [], [], [], []
        self.picks = 0
        tl.edit.connect(lambda words, fn: self.edits.append((words, fn)))
        tl.said.connect(self.said.append)
        tl.peek.connect(lambda s, f: self.peeks.append((s, f)))
        tl.moved.connect(self.moves.append)
        tl.picked.connect(self._picked)
        tl.asked.connect(lambda what, at: self.asked.append((what, at)))
        tl.opened.connect(self.opened.append)
        tl.dropped.connect(lambda *a: self.dropped.append(a))

    def _picked(self):
        self.picks += 1

    def x(self, frame):
        return self.tl.x_of(frame)

    def y(self, track, part=0.6):
        """A height in the row of a track (by its id)."""
        _, top, h = next(r for r in self.tl.rows() if r[0].id == track)
        return top + h * part

    def send(self, kind, x, y, keys=Qt.NoModifier, button=LEFT):
        at = QPointF(x, y)
        held = Qt.NoButton if kind == QMouseEvent.MouseButtonRelease else button
        QApplication.sendEvent(self.tl, QMouseEvent(kind, at, self.tl.mapToGlobal(at), Qt.NoButton if kind == QMouseEvent.MouseMove else button, held, keys))

    def press(self, x, y, keys=Qt.NoModifier, button=LEFT):
        self.send(QMouseEvent.MouseButtonPress, x, y, keys, button)

    def move(self, x, y, keys=Qt.NoModifier, button=LEFT):
        self.send(QMouseEvent.MouseMove, x, y, keys, button)

    def release(self, x, y, keys=Qt.NoModifier, button=LEFT):
        self.send(QMouseEvent.MouseButtonRelease, x, y, keys, button)

    def click(self, x, y, keys=Qt.NoModifier, button=LEFT):
        self.press(x, y, keys, button)
        self.release(x, y, keys, button)

    def drag(self, a, b, keys=Qt.NoModifier, stay=False, button=LEFT):
        self.press(*a, keys, button)
        for k in (0.3, 0.7, 1.0):
            self.move(a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, keys, button)
        if not stay:
            self.release(*b, keys, button)

    def made(self, n=-1):
        """The sequence the n-th edit that was asked for gives."""
        return self.edits[n][1](self.tl.sequence)

    def words(self, n=-1):
        return self.edits[n][0]


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def rig(app):
    tl = timeline.Timeline()
    tl.resize(900, 420)
    s, ids = world()
    tl.show_sequence(s)
    tl.show()
    r = Rig(tl)
    r.ids, r.s = ids, s
    yield r
    tl.close()
    tl.deleteLater()


def clip(s, c):
    return s.find(c.id)[1] if hasattr(c, "id") else s.find(c)[1]


def spans(t):
    return [(c.at, c.end) for c in t.clips]


def shot(w):
    return w.grab().toImage()


def px(im, x, y):
    c = im.pixelColor(int(x), int(y))
    return c.red(), c.green(), c.blue()


def near(a, b, off=6):
    return all(abs(p - q) <= off for p, q in zip(a, b, strict=True))


def rgb(hexa):
    c = QColor(hexa)
    return c.red(), c.green(), c.blue()


# ---------------------------------------------------------------- where things are


def test_timecode_counts_every_frame():
    assert timeline.timecode(0, 30) == "00:00:00:00"
    assert timeline.timecode(29, 30) == "00:00:00:29"
    assert timeline.timecode(30, 30) == "00:00:01:00"
    assert timeline.timecode(30 * 3600 + 30 * 61 + 7, 30) == "01:01:01:07"
    assert timeline.timecode(-45, 30) == "-00:00:01:15"
    assert timeline.timecode(25, 24.0) == "00:00:01:01"
    assert timeline.timecode(60, 29.97) == "00:00:02:00"  # 30 a second counted, nothing dropped
    assert timeline.timecode(5, 0) == "00:00:05:00"
    assert timeline.signed(5, 30) == "+00:00:00:05" and timeline.signed(0, 30) == "00:00:00:00" and timeline.signed(-5, 30) == "-00:00:00:05"


def test_rows_run_from_the_highest_picture_to_the_last_sound(rig):
    tl = rig.tl
    rows = tl.rows()
    assert [(t.name, round(top), h) for t, top, h in rows] == [("Video 2", 28, 58), ("Video 1", 88, 58), ("Sound 1", 148, 48), ("Sound 2", 198, 48)]
    tl.down = 10
    assert [round(top) for _, top, _ in tl.rows()] == [18, 78, 138, 188]
    tl.down = 0
    assert tl.x_of(0) == HEAD == 168 and tl.x_of(10) == 208 and tl.at(208) == 10
    tl.per, tl.start = 2.0, 50.0
    assert tl.x_of(60) == 188 and tl.at(188) == 60 and tl.at(HEAD) == 50
    assert tl.track_at(5) is None and tl.track_at(RULER - 1) is None
    tl.per, tl.start = 4.0, 0.0
    assert [tl.track_at(y).name for y in (28, 85, 87, 88, 145, 147, 148, 195, 197, 198, 245)] == ["Video 2", "Video 2", "Video 2", "Video 1", "Video 1", "Video 1", "Sound 1", "Sound 1", "Sound 1", "Sound 2", "Sound 2"]
    assert tl.track_at(250) is None


def test_hit_says_where_on_a_clip_the_hand_is(rig):
    tl, i = rig.tl, rig.ids
    x0, x1 = rig.x(20), rig.x(80)
    y = rig.y(i.v1)
    assert (tl.hit(x0 + 30, y)[1].id, tl.hit(x0 + 30, y)[2]) == (i.a.id, "body")
    assert tl.hit(x0 + 30, y)[0].id == i.v1
    assert tl.hit(x0 + 6, y)[2] == "left" and tl.hit(x0 + 8, y)[2] == "body"  # 7 pixels at each end trim
    assert tl.hit(x1 - 6, y)[2] == "right" and tl.hit(x1 - 8, y)[2] == "body"
    assert tl.hit(x1 + 2, y)[1].id == i.a.id and tl.hit(x1 + 2, y)[2] == "right"  # two pixels of leeway
    assert tl.hit(x1 + 3, y)[1] is None and tl.hit(x1 + 3, y)[2] == ""
    assert tl.hit(x0 - 3, y)[1] is None
    t, c, where = tl.hit(HEAD - 10, y)  # in the names column
    assert t.id == i.v1 and c is None and where == ""
    assert tl.hit(300, 5) == (None, None, "")
    assert tl.hit(rig.x(10), rig.y(i.v1))[1] is None  # empty
    # a clip too short for two edges of 7 pixels: a quarter at each end
    tl.per = 0.5
    p0, p1 = rig.x(20), rig.x(80)  # 30 pixels wide
    assert (p1 - p0, tl.hit(p0 + 3, y)[2], tl.hit(p0 + 15, y)[2], tl.hit(p1 - 3, y)[2]) == (30, "left", "body", "right")
    assert tl.hit(p0 + 9, y)[2] == "body"  # 30 > 28: the edge is still 7
    tl.per = 0.4  # 24 pixels: a quarter, 6
    assert tl.hit(rig.x(20) + 5, y)[2] == "left" and tl.hit(rig.x(20) + 7, y)[2] == "body"
    # between two touching clips: the one the hand is nearer to; the one that begins there wins at the very cut
    tl.per = 4.0
    cut = rig.x(160)
    assert tl.hit(cut - 3, y)[1].id == i.b.id and tl.hit(cut + 3, y)[1].id == i.d.id
    assert tl.hit(cut - 3, y)[2] == "right" and tl.hit(cut + 3, y)[2] == "left"


def test_hit_finds_the_handles_of_a_fade_only_on_a_chosen_clip_and_the_join(rig):
    tl, i = rig.tl, rig.ids
    s = seq.fade(rig.s, i.b.id, 10, 5)
    s = seq.join(s, i.b.id, "dissolve", 8)
    tl.show_sequence(s)
    top = next(t for _, t, _ in [(r[0].id, r[1], r[2]) for r in tl.rows() if r[0].id == i.v1])
    x0, x1 = rig.x(100), rig.x(160)
    assert tl.hit(x0 + 10 * 4 + 6, top + 6)[2] == "body"  # not chosen: no handles
    tl.pick({i.b.id})
    assert tl.hit(x0 + 10 * 4 + 6, top + 6)[2] == "fade in" and tl.hit(x0 + 10 * 4 + 6 + 6, top + 6)[2] == "fade in"
    assert tl.hit(x0 + 10 * 4 + 6 + 7, top + 6)[2] == "body" and tl.hit(x0 + 10 * 4 + 6, top + 20)[2] == "body"  # 7 pixels, and only the strip on top
    assert tl.hit(x1 - 5 * 4 - 6, top + 6)[2] == "fade out" and tl.hit(x1 - 5 * 4 - 6 - 8, top + 6)[2] == "body"
    # the transition between b and d: 4 frames each side of 160, in the strip on top
    assert tl.hit(rig.x(157), top + 6)[2] == "join" and tl.hit(rig.x(157), top + 6)[1].id == i.b.id
    assert tl.hit(rig.x(163), top + 6)[2] == "join" and tl.hit(rig.x(155), top + 6)[2] != "join" and tl.hit(rig.x(164), top + 6)[2] != "join"
    assert tl.hit(rig.x(157), top + 30)[2] != "join" and tl.hit(rig.x(157), top + 15)[2] == "join" and tl.hit(rig.x(157), top + 16)[2] != "join"


def test_snapped_goes_to_a_cut_a_marker_the_play_head_or_a_mark_and_says_where(rig):
    tl = rig.tl  # 9 pixels is 2.25 frames at 4 a frame
    assert tl.snapped(21.9) == 20 and tl.snap_at == 20  # the start of a
    assert tl.snapped(18.0) == 20 and tl.snapped(17.7) == 18 and tl.snap_at is None  # 2.3 frames: too far (an exact 2.25 can't be shown in whole frames)
    assert tl.snapped(18.76) == 20 and tl.snapped(17.74) == 18
    assert tl.snapped(79.2) == 80 and tl.snap_at == 80
    assert tl.snapped(0.4) == 0 and tl.snap_at == 0 and tl.snapped(2.1) == 0 and tl.snapped(2.6) == 3  # 0 is always there
    assert tl.snapped(33.4) == 33 and tl.snap_at is None  # nothing near
    assert tl.snapped(33.6) == 34
    tl.head = 60
    assert tl.snapped(61.5) == 60 and tl.snap_at == 60
    tl.head = 0
    tl.marks = (130, None)
    assert tl.snapped(131.9) == 130
    tl.marks = (None, 125)
    assert tl.snapped(124.0) == 125
    tl.marks = (None, None)
    tl.show_sequence(replace(tl.sequence, markers=(seq.Marker(90),)))
    assert tl.snapped(91.0) == 90 and tl.snap_at == 90
    tl.snapping = False
    assert tl.snapped(91.0) == 91 and tl.snap_at is None and tl.snapped(20.4) == 20 and tl.snapped(20.6) == 21
    tl.snapping = True
    # the nearest of two
    assert tl.snapped(99.0) == 100 and tl.snapped(98.2) == 100


def test_snapped_leaves_out_the_clips_that_move_and_is_ready_for_ends_that_move_along(rig):
    tl, i = rig.tl, rig.ids
    assert tl.snapped(21.0, {i.a.id, i.snd.id}) == 21 and tl.snap_at is None  # a's own start isn't a place to snap to (nothing else near)
    assert tl.snapped(81.0, {i.a.id, i.snd.id}) == 81
    assert tl.snapped(100.5, {i.a.id, i.snd.id}) == 100
    # `others`: offsets of the other ends of what moves: a start of 38 with an end 62 frames on is 100, the start of b
    assert tl.snapped(38.0, {i.a.id, i.snd.id}, (62,)) == 38 and tl.snap_at == 100
    assert tl.snapped(35.0, {i.a.id, i.snd.id}, (62,)) == 35 and tl.snap_at is None
    assert tl.snapped(38.4, {i.a.id, i.snd.id}) == 38 and tl.snapped(44.0, {i.a.id, i.snd.id}) == 45 and tl.snap_at == 45
    assert tl.snapped(38.0, {i.a.id, i.snd.id}, (-60,)) == 38 and tl.snap_at is None  # nothing at 98 either


# ---------------------------------------------------------------- the view


def test_zoom_keeps_what_is_under_the_hand_where_it_is(rig):
    tl = rig.tl
    tl.start = 30.0
    x = 500.0
    f = tl.at(x)
    tl.zoom(2.0, x)
    assert tl.per == 8.0 and tl.at(x) == pytest.approx(f) and tl.start == pytest.approx(f - (x - HEAD) / 8.0)
    tl.zoom(0.5, x)
    assert tl.per == 4.0 and tl.at(x) == pytest.approx(f) and tl.start == pytest.approx(30.0)
    tl.start = 0.0
    tl.zoom(0.5, HEAD + 40)  # the start can't go below 0
    assert tl.per == 2.0 and tl.start == 0.0
    tl.per = 40.0
    tl.zoom(3.0, 300.0)
    assert tl.per == 60.0  # the nearest it goes


def test_zoom_out_stops_where_the_whole_sequence_shows_three_times_over_with_ten_minutes_of_room(rig):
    tl = rig.tl  # the sequence ends at 200: (900 - 168) / (200 * 3 + 3000)
    tl.zoom(0.001, 400.0)
    assert tl.per == pytest.approx(732 / 3600)
    tl.per = 0.1  # already farther than that: never nearer by zooming out
    tl.zoom(0.5, 400.0)
    assert tl.per == 0.1
    tl.per = 0.1
    tl.zoom(2.0, 400.0)
    assert tl.per == 0.2


def test_zoom_without_a_place_goes_about_the_play_head_or_the_middle(rig):
    tl = rig.tl
    tl.head = 50
    f = tl.at(rig.x(50))
    tl.zoom(2.0)
    assert tl.x_of(50) == pytest.approx(HEAD + 4 * 50)  # the head stays at the same place on the screen
    assert tl.per == 8.0 and f == 50
    tl.start = 0.0
    tl.per = 4.0
    tl.head = 500  # off the screen to the right: the middle (168 + 900) / 2 = 534
    mid = tl.at(534)
    tl.zoom(2.0)
    assert tl.at(534) == pytest.approx(mid)
    tl.per, tl.start, tl.head = 4.0, 100.0, 10  # off to the left
    mid = tl.at((HEAD + 900) / 2)
    tl.zoom(2.0)
    assert tl.at((HEAD + 900) / 2) == pytest.approx(mid)


def test_whole_shows_all_of_the_sequence_or_ten_seconds(rig):
    tl = rig.tl
    tl.start = 77.0
    tl.whole()
    assert tl.start == 0.0 and tl.per == pytest.approx((900 - 168 - 24) / 300)  # 10 seconds at 30 are longer than the 200 frames
    tl.show_sequence(seq.put(tl.sequence, rig.ids.v1, [seq.Clip(1000, 500, seq.FILE, "z", total=500)]))
    tl.whole()
    assert tl.per == pytest.approx(708 / 1500)
    tl.show_sequence(seq.new_sequence())
    tl.whole()
    assert tl.per == pytest.approx(708 / 300)
    tl.show_sequence(replace(seq.new_sequence(), rate=seq.Fraction(1, 1000)))
    tl.show_sequence(seq.put(tl.sequence, tl.sequence.tracks[0].id, [seq.Clip(0, 10**7, seq.FILE, "long", total=10**7)]))
    tl.whole()
    assert tl.per == 0.0005  # no smaller than that


def wheel(rig, x, y, dy=0, dx=0, keys=Qt.NoModifier):
    e = QWheelEvent(QPointF(x, y), QPointF(x, y), QPoint(0, 0), QPoint(dx, dy), Qt.NoButton, keys, Qt.NoScrollPhase, False)
    QApplication.sendEvent(rig.tl, e)
    return e


def test_wheel_with_ctrl_or_alt_zooms_about_the_hand_and_shift_or_a_sideways_wheel_scrolls(rig):
    tl = rig.tl
    f = tl.at(400.0)
    e = wheel(rig, 400, 100, 120, keys=CTRL)
    assert e.isAccepted() and tl.per == pytest.approx(4 * 1.0015**120) and tl.at(400.0) == pytest.approx(f)
    tl.per, tl.start = 4.0, 100.0
    wheel(rig, 400, 100, -240, keys=ALT)
    assert tl.per == pytest.approx(4 * 1.0015**-240)
    tl.per, tl.start = 4.0, 100.0
    wheel(rig, 400, 100, -120, keys=SHIFT)  # scrolled 120 / 4 * 0.8 frames, the wheel turned toward you: later
    assert tl.start == pytest.approx(124.0) and tl.per == 4.0
    wheel(rig, 400, 100, 120, keys=SHIFT)
    assert tl.start == pytest.approx(100.0)
    wheel(rig, 400, 100, 6000, keys=SHIFT)
    assert tl.start == 0.0  # not before the start
    wheel(rig, 400, 100, dx=-120)  # sideways
    assert tl.start == pytest.approx(24.0)
    wheel(rig, 400, 100, dy=-120)  # all the tracks fit: a plain wheel scrolls in time too
    assert tl.start == pytest.approx(48.0) and tl.down == 0


def test_wheel_scrolls_the_tracks_when_they_do_not_fit(rig):
    tl = rig.tl
    s = tl.sequence
    for _ in range(4):
        s = seq.add_track(s, seq.VIDEO)
    tl.show_sequence(s)
    last = tl.rows()[-1]
    taller = int(last[1] + last[2] - tl.height() + 8)
    assert taller > 0 and tl._taller() == taller
    wheel(rig, 400, 100, dy=-120)  # 120 // 3 = 40 pixels down
    assert tl.down == 40 and tl.start == 0.0
    wheel(rig, 400, 100, dy=120)
    assert tl.down == 0
    wheel(rig, 400, 100, dy=120)
    assert tl.down == 0
    wheel(rig, 400, 100, dy=-6000)
    assert tl.down == taller  # no farther than the last track
    tl.resize(900, 900)  # everything fits again: it comes back up
    assert tl.down == 0


def test_follow_puts_the_head_there_and_turns_the_page_when_it_leaves(rig):
    tl = rig.tl
    tl.follow(50)
    assert tl.head == 50 and tl.start == 0.0
    tl.follow(50)
    assert tl.head == 50
    tl.follow(400)  # to the right of the screen (183 frames show): the page turns, the head near the left
    assert tl.head == 400 and tl.start == pytest.approx(400 - (900 - 168) / 4 * 0.02)
    tl.start = 300.0
    tl.follow(100)  # left of the screen: the head in the middle
    assert tl.start == pytest.approx(100 - (900 - 168) / 4 * 0.5)
    tl.start = 0.0
    tl.follow(300, page=False)
    assert tl.head == 300 and tl.start == 0.0
    tl.start = 0.0
    tl.drag = {"how": "head"}
    tl.follow(900)  # while dragging it stays where the hand put it
    assert tl.head == 900 and tl.start == 0.0


def test_show_sequence_forgets_what_is_gone_and_finds_a_track(rig):
    tl, i = rig.tl, rig.ids
    tl.pick({i.a.id, i.b.id})
    n = rig.picks
    tl.show_sequence(tl.sequence)  # nothing gone: the choice stays and isn't announced again
    assert tl.chosen == {i.a.id, i.b.id} and rig.picks == n
    tl.show_sequence(seq.remove(tl.sequence, [i.b.id]))
    assert tl.chosen == {i.a.id} and rig.picks == n + 1
    tl.preview = tl.sequence
    tl.track = BASE + 999
    tl.show_sequence(tl.sequence)
    assert tl.preview is None and tl.track == i.v1  # the first picture track
    tl.track = i.s1
    tl.show_sequence(tl.sequence)
    assert tl.track == i.s1


# ---------------------------------------------------------------- choosing


def test_a_click_chooses_the_clip_and_what_is_grouped_with_it(rig):
    i = rig.ids
    rig.click(rig.x(50), rig.y(i.v1))
    assert rig.tl.chosen == {i.a.id, i.snd.id} and rig.picks == 1 and rig.tl.track == i.v1
    rig.click(rig.x(130), rig.y(i.v1))
    assert rig.tl.chosen == {i.b.id} and rig.picks == 2
    rig.click(rig.x(130), rig.y(i.v1))  # the same again: nothing new to say
    assert rig.tl.chosen == {i.b.id} and rig.picks == 2
    rig.click(rig.x(60), rig.y(i.s1))  # the sound of a: the same two
    assert rig.tl.chosen == {i.a.id, i.snd.id} and rig.tl.track == i.s1
    assert rig.edits == [] and rig.tl.drag is None and rig.tl.preview is None


def test_shift_adds_and_takes_away_and_alt_takes_the_clip_alone(rig):
    i = rig.ids
    rig.click(rig.x(130), rig.y(i.v1))
    rig.click(rig.x(50), rig.y(i.v1), SHIFT)
    assert rig.tl.chosen == {i.a.id, i.snd.id, i.b.id}
    rig.click(rig.x(50), rig.y(i.v1), SHIFT)  # again: out, with its sound
    assert rig.tl.chosen == {i.b.id}
    rig.click(rig.x(180), rig.y(i.v1), SHIFT)
    assert rig.tl.chosen == {i.b.id, i.d.id}
    rig.click(rig.x(50), rig.y(i.v1), ALT)
    assert rig.tl.chosen == {i.a.id}  # alone, and the others let go
    rig.click(rig.x(60), rig.y(i.s1), ALT)
    assert rig.tl.chosen == {i.snd.id}
    rig.click(rig.x(60), rig.y(i.s1), ALT | SHIFT)  # the sound alone, added or taken out
    assert rig.tl.chosen == set() and rig.edits == []


def test_a_click_on_one_of_many_chosen_leaves_that_one_alone_but_only_when_it_was_not_a_drag(rig):
    i = rig.ids
    rig.tl.pick({i.a.id, i.snd.id, i.b.id})
    rig.click(rig.x(130), rig.y(i.v1))
    assert rig.tl.chosen == {i.b.id}
    rig.tl.pick({i.a.id, i.snd.id, i.b.id})
    rig.press(rig.x(130), rig.y(i.v1))  # the others stay while the hand is down
    assert rig.tl.chosen == {i.a.id, i.snd.id, i.b.id}
    rig.release(rig.x(130), rig.y(i.v1))
    assert rig.tl.chosen == {i.b.id} and rig.edits == []
    rig.tl.pick({i.a.id, i.snd.id, i.b.id})
    rig.tl.snapping = False
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(140), rig.y(i.v1)))
    assert rig.tl.chosen == {i.a.id, i.snd.id, i.b.id} and len(rig.edits) == 1  # moved all three, 10 frames
    assert {c.id: c.at for _, c in rig.made().clips() if c.id in rig.tl.chosen} == {i.a.id: 30, i.snd.id: 30, i.b.id: 110}


def test_a_click_on_nothing_chooses_nothing_and_shift_keeps_what_was_chosen(rig):
    i = rig.ids
    rig.tl.pick({i.a.id, i.snd.id})
    n = rig.picks
    rig.press(rig.x(10), rig.y(i.v2))
    assert rig.tl.chosen == set() and rig.picks == n + 1 and rig.tl.drag["how"] == "box"
    rig.release(rig.x(10), rig.y(i.v2))
    assert rig.tl.drag is None and rig.edits == []
    rig.tl.pick({i.a.id})
    rig.click(rig.x(10), rig.y(i.v2), SHIFT)
    assert rig.tl.chosen == {i.a.id}
    rig.click(rig.x(120), rig.y(i.s2))  # below the last track: no track, nothing
    assert rig.tl.chosen == set()


def test_a_box_chooses_what_it_touches_with_what_is_grouped_and_follows_the_hand(rig):
    i, tl = rig.ids, rig.tl
    plain = shot(tl)
    rig.press(rig.x(110), rig.y(i.v2, 0.3))  # empty: after c, above b
    assert tl.drag["how"] == "box" and tl.chosen == set()
    rig.move(rig.x(130), rig.y(i.v1, 0.3))  # touches b
    assert tl.chosen == {i.b.id}
    rig.move(rig.x(90), rig.y(i.v1, 0.3))  # x from 90 to 110 on the two picture tracks: c (to 100) and b (from 100)
    assert tl.chosen == {i.c.id, i.b.id}
    rig.move(rig.x(90), rig.y(i.v2, 0.3))  # only the upper row
    assert tl.chosen == {i.c.id}
    rig.move(rig.x(70), rig.y(i.v1, 0.3))  # from 70: a (to 80) too, with its sound
    assert tl.chosen == {i.c.id, i.a.id, i.snd.id, i.b.id}
    assert tl.drag["to"] == (rig.x(70), rig.y(i.v1, 0.3))
    drawn = shot(tl)  # the box is drawn over empty track
    assert px(drawn, rig.x(105), rig.y(i.v2, 0.6)) != px(plain, rig.x(105), rig.y(i.v2, 0.6))
    assert px(drawn, rig.x(120), rig.y(i.v2, 0.6)) == px(plain, rig.x(120), rig.y(i.v2, 0.6))
    rig.release(rig.x(70), rig.y(i.v1, 0.3))
    assert tl.chosen == {i.c.id, i.a.id, i.snd.id, i.b.id} and tl.drag is None and rig.edits == []
    assert px(shot(tl), rig.x(105), rig.y(i.v2, 0.6)) == px(plain, rig.x(105), rig.y(i.v2, 0.6))  # and gone when let go
    # a box that touches nothing on a row: empty; a hair of a clip is enough to touch it
    rig.press(rig.x(5), rig.y(i.v2))
    rig.move(rig.x(10), rig.y(i.v1))
    assert tl.chosen == set()
    rig.move(rig.x(20) + 0.5, rig.y(i.v1))
    assert tl.chosen == {i.a.id, i.snd.id}
    rig.release(rig.x(20) + 0.5, rig.y(i.v1))
    # with shift what was chosen before stays
    tl.pick({i.d.id})
    rig.press(rig.x(5), rig.y(i.v2), SHIFT)
    rig.move(rig.x(10), rig.y(i.v1), SHIFT)
    assert tl.chosen == {i.d.id}
    rig.move(rig.x(30), rig.y(i.v1), SHIFT)
    assert tl.chosen == {i.d.id, i.a.id, i.snd.id}
    rig.release(rig.x(30), rig.y(i.v1), SHIFT)


def test_a_box_drag_through_the_sounds_and_out_of_the_widget(rig):
    i, tl = rig.ids, rig.tl
    rig.press(rig.x(5), rig.y(i.v2))
    rig.move(rig.x(300), 5000)  # far below: every row
    assert tl.chosen == {c.id for _, c in rig.s.clips()}
    rig.move(-40, 5000)  # left of the widget: only what lies at the left
    assert tl.chosen == set()
    rig.release(-40, 5000)
    assert tl.drag is None


def test_right_click_chooses_what_is_not_chosen_and_asks_for_a_menu(rig):
    i, tl = rig.ids, rig.tl
    tl.pick({i.b.id})
    rig.click(rig.x(50), rig.y(i.v1), button=RIGHT)
    assert tl.chosen == {i.a.id, i.snd.id} and rig.asked[-1][0].id == i.a.id and tl.drag is None
    rig.click(rig.x(130), rig.y(i.v1), SHIFT, button=RIGHT)
    assert tl.chosen == {i.b.id}
    tl.pick({i.a.id, i.snd.id, i.b.id})
    rig.click(rig.x(130), rig.y(i.v1), button=RIGHT)
    assert tl.chosen == {i.a.id, i.snd.id, i.b.id}  # already chosen: they all stay for the menu
    assert rig.asked[-1][0].id == i.b.id
    rig.click(rig.x(10), rig.y(i.v1), button=RIGHT)
    assert rig.asked[-1][0] is None and tl.chosen == {i.a.id, i.snd.id, i.b.id}
    assert tl.track == i.v1 and rig.edits == []
    rig.click(40, rig.y(i.s2, 0.3), button=RIGHT)  # on a track's name
    assert rig.asked[-1][0].id == i.s2 and tl.track == i.s2


def test_the_middle_button_pans(rig):
    tl = rig.tl
    rig.press(500, 100, button=MIDDLE)
    assert tl.drag["how"] == "hand"
    rig.move(380, 100, button=MIDDLE)  # the picture follows the hand: 120 pixels left is 30 frames later
    assert tl.start == pytest.approx(30.0)
    rig.move(600, 100, button=MIDDLE)
    assert tl.start == 0.0
    rig.release(600, 100, button=MIDDLE)
    assert tl.drag is None and rig.edits == []


def test_a_double_click_opens_the_clip_and_with_the_cut_tool_it_cuts(rig):
    i, tl = rig.ids, rig.tl
    x, y = rig.x(50), rig.y(i.v1)
    QApplication.sendEvent(tl, QMouseEvent(QMouseEvent.MouseButtonDblClick, QPointF(x, y), tl.mapToGlobal(QPointF(x, y)), LEFT, LEFT, Qt.NoModifier))
    assert rig.opened == [i.a.id] and tl.drag is None
    QApplication.sendEvent(tl, QMouseEvent(QMouseEvent.MouseButtonDblClick, QPointF(rig.x(10), y), tl.mapToGlobal(QPointF(rig.x(10), y)), LEFT, LEFT, Qt.NoModifier))
    assert rig.opened == [i.a.id] and tl.drag["how"] == "box"  # nothing there: a press
    rig.release(rig.x(10), y)
    tl.tool = "blade"
    tl.snapping = False
    QApplication.sendEvent(tl, QMouseEvent(QMouseEvent.MouseButtonDblClick, QPointF(x, y), tl.mapToGlobal(QPointF(x, y)), LEFT, LEFT, Qt.NoModifier))
    assert rig.opened == [i.a.id] and rig.words() == "Cut"


# ---------------------------------------------------------------- the hand moves clips


def test_a_drag_shows_what_it_would_give_and_a_release_asks_for_it(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(60), rig.y(i.v1)), stay=True)  # 10 frames later
    assert tl.sequence is rig.s and tl.preview is not None and rig.edits == []
    assert [(c.at, c.end) for t, c in tl.shown.clips() if c.id in (i.a.id, i.snd.id)] == [(30, 90), (30, 90)]
    assert rig.said[-1] == "+00:00:00:10" and tl.shown is tl.preview
    assert rig.peeks == []  # a move doesn't look at a frame
    rig.release(rig.x(60), rig.y(i.v1))
    assert tl.preview is None and tl.drag is None and rig.said[-1] == "" and rig.peeks[-1] == (None, -1)
    assert [w for w, _ in rig.edits] == ["Move"]
    out = rig.made()
    assert [(c.at, c.end) for c in out.track(i.v1).clips if c.id == i.a.id] == [(30, 90)] and [(c.at, c.end) for c in out.track(i.s1).clips] == [(30, 90)]
    assert [c.at for c in out.track(i.v1).clips if c.id == i.b.id] == [100]
    assert out.track(i.v1).clips[0].id == i.a.id and [c.at for c in out.track(i.v1).clips] == [30, 100, 160]  # a ends at 90: b isn't touched
    assert tl.sequence is rig.s  # the timeline shows; the window keeps the project


def test_a_small_movement_is_a_click_not_a_drag(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 3, rig.y(i.v1)))  # 3 pixels: no drag
    assert rig.edits == [] and tl.preview is None and tl.chosen == {i.a.id, i.snd.id}
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 1, rig.y(i.v1) + 2))  # 3 in all
    assert rig.edits == []
    rig.press(rig.x(50), rig.y(i.v1))
    rig.move(rig.x(50) + 4, rig.y(i.v1))  # 4 pixels is
    assert tl.preview is not None
    rig.move(rig.x(50), rig.y(i.v1))  # back to the start: it is a drag that has moved, and gives no change
    assert spans(tl.preview.track(i.v1)) == spans(rig.s.track(i.v1))
    rig.release(rig.x(50), rig.y(i.v1))
    assert [spans(rig.made().track(x)) for x in (i.v1, i.v2, i.s1)] == [spans(rig.s.track(x)) for x in (i.v1, i.v2, i.s1)]  # (the window sees no change)


def test_a_drag_before_the_start_stops_at_the_start(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) - 400, rig.y(i.v1)))
    out = rig.made()
    assert [(c.at, c.end) for c in out.track(i.v1).clips if c.id == i.a.id] == [(0, 60)] and out.track(i.s1).clips[0].at == 0
    assert rig.said[-2] == "-00:00:00:20"


def test_clips_go_to_other_tracks_of_their_kind_and_to_none_that_is_not_there(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    # b (100 to 160, on Video 1) up to Video 2: over what is there (c to 100: nothing); only the picture
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130), rig.y(i.v2)))
    out = rig.made()
    assert [(c.at, c.end) for c in out.track(i.v2).clips if c.id == i.b.id] == [(100, 160)] and i.b.id not in {c.id for c in out.track(i.v1).clips}
    assert out.track(i.v1).clips[-1].id == i.d.id
    # a with its sound: the picture goes up, the sound stays (a track of another kind)
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50), rig.y(i.v2)))
    out = rig.made()
    assert out.find(i.a.id)[0].id == i.v2 and out.find(i.snd.id)[0].id == i.s1
    # far above the top row: the top one; far below: the last, whatever the kind
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130), -300))
    assert rig.made().find(i.b.id)[0].id == i.v2
    rig.drag((rig.x(70), rig.y(i.v2)), (rig.x(70), 3000))  # c, on Video 2
    assert rig.made().find(i.c.id)[0].id == i.v1
    # the sound of a down to Sound 2, with the picture staying where it is
    rig.drag((rig.x(50), rig.y(i.s1)), (rig.x(50), rig.y(i.s2)))
    out = rig.made()
    assert out.find(i.snd.id)[0].id == i.s2 and out.find(i.a.id)[0].id == i.v1
    # a sound can't go to a picture track: far above the first sound it goes to the first sound
    rig.drag((rig.x(50), rig.y(i.s1)), (rig.x(50), 40))
    assert rig.made().find(i.snd.id)[0].id == i.s1 and rig.made().find(i.a.id)[0].id == i.v1


def test_a_dragged_clip_goes_over_what_is_there_and_ctrl_makes_room(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    # b to 70 on top of nothing else on its track but a (20 to 80, over its end)
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130) + 4 * -30, rig.y(i.v1)))
    out = rig.made()
    assert [(c.id == i.a.id, c.at, c.end) for c in out.track(i.v1).clips if c.id != i.d.id] == [(True, 20, 70), (False, 70, 130)]
    assert out.track(i.v1).clips[0].skip == 40 and out.track(i.v1).clips[0].length == 50
    # with ctrl: what is there makes room instead
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130) + 4 * -30, rig.y(i.v1)), CTRL)
    out = rig.made()
    assert rig.words() == "Move"
    assert [c.at for _, c in out.clips() if c.id == i.b.id] == [70]
    want = edits.moved(rig.s, {i.b.id}, -30, 0, seq.VIDEO, True)
    assert spans(out.track(i.v1)) == spans(want.track(i.v1)) == [(20, 70), (70, 130), (130, 140), (220, 260)]
    assert spans(out.track(i.v2)) == spans(want.track(i.v2)) == [(45, 70), (130, 160)] and spans(out.track(i.s1)) == [(20, 70), (130, 140)]


def test_the_drag_is_what_the_edit_gives(rig):
    """What is shown while dragging is what the release asks for (the same functions)."""
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 13 + 1, rig.y(i.v1) - 40), stay=True)
    shown = tl.preview
    rig.release(rig.x(50) + 4 * 13 + 1, rig.y(i.v1) - 40)
    assert rig.made() == shown == edits.moved(rig.s, {i.a.id, i.snd.id}, 13, 1, seq.VIDEO, False)


def test_snapping_to_the_ends_of_other_clips_and_the_cut_ends_of_what_is_dragged(rig):
    i, tl = rig.ids, rig.tl
    # a (20 to 80) dragged 18 frames: its end, 98, is within 2.25 frames of b's start, 100: it goes to 40 to 100
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 18, rig.y(i.v1)), stay=True)
    assert tl.snap_at == 100
    assert [c.at for _, c in tl.shown.clips() if c.id == i.a.id] == [40]
    rig.release(rig.x(50) + 4 * 18, rig.y(i.v1))
    assert tl.snap_at is None and [c.at for _, c in rig.made().clips() if c.id == i.a.id] == [40]
    # 17 frames: 3 away
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 17, rig.y(i.v1)))
    assert [c.at for _, c in rig.made().clips() if c.id == i.a.id] == [37]
    # the start to the play head
    tl.head = 60
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 39, rig.y(i.v1)), stay=True)
    assert tl.snap_at == 60 and [c.at for _, c in tl.shown.clips() if c.id == i.a.id] == [60]
    rig.release(rig.x(50) + 4 * 39, rig.y(i.v1))
    tl.head = 0
    # the switch
    tl.snapping = False
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 18, rig.y(i.v1)), stay=True)
    assert tl.snap_at is None and [c.at for _, c in tl.shown.clips() if c.id == i.a.id] == [38]
    rig.release(rig.x(50) + 4 * 18, rig.y(i.v1))
    # no modifier suspends it: shift, alt (which only takes the clip alone) and ctrl (which makes room) all still snap
    tl.snapping = True
    for keys in (SHIFT, CTRL, ALT):
        rig.press(rig.x(50), rig.y(i.v1))  # (shift or alt at the press would choose differently)
        rig.move(rig.x(50) + 4 * 18, rig.y(i.v1), keys)
        assert tl.snap_at == 100, keys
        rig.release(rig.x(50) + 4 * 18, rig.y(i.v1), keys)


def test_snapping_to_a_marker_and_to_the_marks_in_and_out(rig):
    i, tl = rig.ids, rig.tl
    tl.show_sequence(replace(tl.sequence, markers=(seq.Marker(33),)))
    tl.marks = (None, 120)
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130) - 4 * 21 + 1, rig.y(i.v1)), stay=True)  # b's start to 79.2: no. its end 160 to 138.8
    # b start 100 -> 79 (d = 0): nearest spot a.end 80 is excluded? no: a is not moved, so 80 snaps
    assert tl.snap_at == 80
    rig.release(rig.x(130) - 4 * 21 + 1, rig.y(i.v1))
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130) + 4 * 19 + 1, rig.y(i.v1)), stay=True)  # b's start goes to 119.25: the out mark, 120
    assert tl.snap_at == 120
    rig.release(rig.x(130) + 4 * 19 + 1, rig.y(i.v1))
    tl.marks = (None, None)
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) - 4 * 17, rig.y(i.v1)), stay=True)  # a's start to 3: nothing but 0 within 2.25... and the marker is at 33
    assert tl.snap_at in (None, 0)
    rig.release(rig.x(50) - 4 * 17, rig.y(i.v1))
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 13, rig.y(i.v1)), stay=True)  # 33: the marker
    assert tl.snap_at == 33 and [c.at for _, c in tl.shown.clips() if c.id == i.a.id] == [33]
    rig.release(rig.x(50) + 4 * 13, rig.y(i.v1))


# ---------------------------------------------------------------- trimming


def test_trimming_either_end_with_the_select_tool(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    y = rig.y(i.v1)
    rig.drag((rig.x(100) + 2, y), (rig.x(100) + 2 + 40, y), stay=True)  # the start of b, 10 frames later
    assert tl.drag["how"] == "trim" and tl.drag["left"] is True
    assert rig.said[-1] == "-00:00:00:10   length 00:00:01:20"
    assert rig.peeks[-1][1] == 110 and rig.peeks[-1][0] is tl.preview  # the picture at the new first frame
    rig.release(rig.x(100) + 42, y)
    out = rig.made()
    b = out.find(i.b.id)[1]
    assert rig.words() == "Trim" and (b.at, b.end, b.skip) == (110, 160, 10)
    rig.drag((rig.x(160) - 2 - 4, y), (rig.x(160) - 6 - 40, y), stay=True)  # b's end: this is b (the body of b, 3 pixels from d)
    assert tl.drag["how"] == "trim" and tl.drag["left"] is False and tl.drag["clip"].id == i.b.id
    assert rig.peeks[-1][1] == 149
    rig.release(rig.x(160) - 46, y)
    b = rig.made().find(i.b.id)[1]
    assert (b.at, b.end) == (100, 150)
    # longer: b has 40 frames of content after its end, and d is right after it: no room
    n = len(rig.edits)
    rig.drag((rig.x(160) - 4, y), (rig.x(160) + 100, y))
    assert len(rig.edits) == n and tl.preview is None
    # d's end, free: 40 + 160 more
    rig.drag((rig.x(200) - 4, y), (rig.x(200) - 4 + 4 * 40, y))
    d = rig.made().find(i.d.id)[1]
    assert (d.at, d.end) == (160, 240) and d.total == 200
    rig.drag((rig.x(200) - 4, y), (rig.x(200) + 4 * 500, y))
    assert rig.made().find(i.d.id)[1].end == 200 + (200 - 30 - 40)  # all the content there is
    # the start of a: only 40 frames of content before it, and 20 frames of room
    rig.drag((rig.x(20) + 2, y), (rig.x(20) - 4 * 60, y))
    a = rig.made().find(i.a.id)[1]
    assert (a.at, a.skip) == (0, 20) and rig.made().find(i.snd.id)[1].at == 0  # its sound goes along: they begin together


def test_trimming_with_alt_takes_the_clip_alone_and_without_it_the_sound_goes_along(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    y = rig.y(i.v1)
    rig.drag((rig.x(80) - 3, y), (rig.x(80) - 3 - 4 * 10, y))
    out = rig.made()
    assert [out.find(x)[1].end for x in (i.a.id, i.snd.id)] == [70, 70]
    rig.drag((rig.x(80) - 3, y), (rig.x(80) - 3 - 4 * 10, y), ALT)
    out = rig.made()
    assert [out.find(x)[1].end for x in (i.a.id, i.snd.id)] == [70, 80]


def test_a_trim_with_ctrl_moves_what_comes_after_and_the_ripple_tool_always_does(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    y = rig.y(i.v1)
    start, end = (rig.x(80) - 3, y), (rig.x(80) - 3 - 4 * 10, y)  # a's end 10 earlier: c is across the gap, so b can't come up
    rig.drag(start, end, CTRL)
    assert rig.words() == "Trim" and rig.made() == edits.trimmed(rig.s, {i.a.id, i.snd.id}, i.a.id, False, -10, True)
    tl.tool = "ripple"
    rig.drag((rig.x(160) - 4 * 0 - 6, y), (rig.x(160) - 6 - 4 * 5, y))  # the end of b, 5 earlier: d comes up by 5
    assert rig.words() == "Ripple trim"
    out = rig.made()
    assert [(c.at, c.end) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(100, 155), (155, 195)]
    assert out == edits.trimmed(rig.s, {i.b.id}, i.b.id, False, -5, True)
    rig.drag((rig.x(100) + 3 * 0 + 6, y), (rig.x(100) + 6 + 4 * 5, y))  # b's start: it stays, what is after moves up
    out = rig.made()
    assert [(c.at, c.end) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(100, 155), (155, 195)]
    # a ripple tool takes the middle of a clip as an edge too: the nearer end
    rig.drag((rig.x(130), y), (rig.x(130) + 4 * 5, y), stay=True)
    assert tl.drag["how"] == "ripple" and tl.drag["left"] is False  # the right half: its end
    rig.release(rig.x(130) + 20, y)
    rig.drag((rig.x(110), y), (rig.x(110) + 4 * 5, y), stay=True)
    assert tl.drag["left"] is True
    rig.release(rig.x(110) + 20, y)


def test_roll_moves_the_cut_between_two_clips(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    tl.tool = "roll"
    y = rig.y(i.v1)
    rig.drag((rig.x(160) - 5, y), (rig.x(160) - 5 + 4 * 8, y), stay=True)  # b's end: the cut at 160, 8 frames on
    assert tl.drag["how"] == "roll" and rig.said[-1] == "+00:00:00:08" and rig.peeks[-1][1] == 168
    rig.release(rig.x(160) + 27, y)
    out = rig.made()
    assert rig.words() == "Move the cut" and [(c.at, c.end, c.skip) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(100, 168, 0), (168, 200, 38)]
    rig.drag((rig.x(160) + 5, y), (rig.x(160) + 5 - 4 * 8, y))  # from d's start: the same cut, the other way
    out = rig.made()
    assert [(c.at, c.end) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(100, 152), (152, 200)]
    # b has 40 frames after its end, d has 40 frames and one stays
    rig.drag((rig.x(160) - 5, y), (rig.x(160) - 5 + 4 * 60, y))
    out = rig.made()  # b could be 40 longer, d 39 shorter: 39
    assert [(c.at, c.end, c.skip) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(100, 199, 0), (199, 200, 69)]
    # a clip with no cut at the end (a's): the roll is refused
    n = len(rig.edits)
    rig.drag((rig.x(80) - 5, y), (rig.x(80) - 5 + 40, y), stay=True)
    assert rig.said[-1] == "There is no cut there." and tl.preview is None
    rig.release(rig.x(80) + 35, y)
    assert len(rig.edits) == n


def test_slip_shows_other_content_in_the_same_place_and_slide_moves_a_clip_between_neighbours(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    tl.tool = "slip"
    y = rig.y(i.v1)
    rig.drag((rig.x(50), y), (rig.x(50) + 4 * 10, y), stay=True)  # the hand 10 frames later: content from 10 frames earlier
    assert rig.said[-1] == "-00:00:00:10" and rig.peeks[-1][1] == 20 and tl.cursor().shape() == Qt.ArrowCursor
    rig.release(rig.x(50) + 40, y)
    out = rig.made()
    assert rig.words() == "Slip" and [(out.find(x)[1].at, out.find(x)[1].skip) for x in (i.a.id, i.snd.id)] == [(20, 30), (20, 30)]
    rig.drag((rig.x(50), y), (rig.x(50) - 4 * 100, y))  # a has 100 frames of content after its end
    assert rig.made().find(i.a.id)[1].skip == 40 + 100
    tl.tool = "slide"
    rig.drag((rig.x(180), y), (rig.x(180) + 4 * 5, y), stay=True)  # d between b and nothing
    assert rig.said[-1] == "+00:00:00:05" and rig.peeks[-1][1] == 165
    rig.release(rig.x(180) + 20, y)
    out = rig.made()
    assert rig.words() == "Slide" and [(c.at, c.end) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(100, 165), (165, 205)]
    rig.drag((rig.x(130), y), (rig.x(130) - 4 * 10, y))  # b between a (at 80, a gap of 20) and d: d would have to grow at the left
    out = rig.made()
    assert [(c.at, c.end, c.skip) for c in out.track(i.v1).clips if c.id in (i.b.id, i.d.id)] == [(90, 150, 0), (150, 200, 20)]
    # slide snaps its edges: d's start, 160, to the head at 150
    tl.head = 150
    tl.snapping = True
    rig.drag((rig.x(180), y), (rig.x(180) - 4 * 9 + 1, y), stay=True)
    assert tl.snap_at == 150 and rig.peeks[-1][1] == 150
    rig.release(rig.x(180) - 35, y)


def test_the_handles_of_a_fade_and_of_a_transition(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    s = seq.fade(rig.s, i.b.id, 10, 5)
    s = seq.join(s, i.b.id, "wipe", 8, 30.0)
    tl.show_sequence(s)
    tl.pick({i.b.id})
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    hx = rig.x(100) + 10 * 4 + 6
    rig.drag((hx, top + 6), (hx + 20, top + 6), stay=True)  # the handle 5 frames further
    assert tl.drag["how"] == "fade in" and rig.said[-1] == "0.50 s"
    rig.release(hx + 20, top + 6)
    out = rig.made()
    t = out.track(i.v1)
    assert rig.words() == "Fade" and seq.fades(t, t.find(i.b.id)) == (15, 5)
    rig.drag((hx, top + 6), (hx - 100, top + 6))  # not before the start of the clip
    t = rig.made().track(i.v1)
    assert seq.fades(t, t.find(i.b.id)) == (0, 5)
    ox = rig.x(160) - 5 * 4 - 6
    rig.drag((ox, top + 6), (ox - 8, top + 6), stay=True)
    assert tl.drag["how"] == "fade out" and rig.said[-1] == "0.23 s"
    rig.release(ox - 8, top + 6)
    t = rig.made().track(i.v1)
    assert seq.fades(t, t.find(i.b.id)) == (10, 7)
    rig.drag((ox, top + 6), (ox + 4000, top + 6))  # no shorter than nothing
    t = rig.made().track(i.v1)
    assert seq.fades(t, t.find(i.b.id)) == (10, 0)


def test_each_end_of_a_transition_moves_alone(rig):
    i, tl = rig.ids, rig.tl
    tl.show_sequence(seq.join(rig.s, i.b.id, "wipe", 8, 30.0))  # 4 frames each side of 160
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)

    def drag(a, b):
        rig.drag((rig.x(a), top + 6), (rig.x(b), top + 6))
        j = rig.made().track(i.v1).joins[0]
        assert rig.words() == "Transition's length" and (j.kind, j.angle) == ("wipe", 30.0)
        return j.before, j.after
    rig.drag((rig.x(157), top + 6), (rig.x(151), top + 6), stay=True)
    assert tl.drag["how"] == "join" and rig.said[-1] == "0.47 s"
    rig.release(rig.x(151), top + 6)
    j = rig.made().track(i.v1).joins[0]
    assert (j.before, j.after) == (10, 4)  # the left end: only what is before the cut
    assert drag(163, 170) == (4, 11)  # the right end: only what is after it
    assert drag(157, 159) == (2, 4) and drag(157, 175) == (0, 4)  # shorter, and no further than the cut
    assert drag(157, 20) == (60, 4) and drag(163, 400) == (4, 40)  # no longer than the clips
    s = seq.resize_join(tl.sequence, i.b.id, 1, 1)
    tl.show_sequence(s)
    assert drag(159.5, 165) == (1, 1)  # 2 frames at least
    tl._cursor(rig.x(160.5), top + 6)
    assert tl.cursor().shape() == Qt.SizeHorCursor


# ---------------------------------------------------------------- the cut tool


def test_the_cut_tool_cuts_the_clip_and_what_is_grouped_with_it(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    tl.tool = "blade"
    rig.click(rig.x(50), rig.y(i.v1))
    out = rig.made()
    assert rig.words() == "Cut" and spans(out.track(i.v1)) == [(20, 50), (50, 80), (100, 160), (160, 200)] and spans(out.track(i.s1)) == [(20, 50), (50, 80)]
    assert spans(out.track(i.v2)) == [(45, 100)]  # c is there too, but not asked for
    assert rig.tl.chosen == set() and tl.drag is None  # a cut doesn't choose
    rig.click(rig.x(50), rig.y(i.v1), ALT)  # the clip alone
    out = rig.made()
    assert spans(out.track(i.v1))[:2] == [(20, 50), (50, 80)] and spans(out.track(i.s1)) == [(20, 80)]
    rig.click(rig.x(50), rig.y(i.v1), SHIFT)  # every track
    out = rig.made()
    assert spans(out.track(i.v1))[:2] == [(20, 50), (50, 80)] and spans(out.track(i.v2)) == [(45, 50), (50, 100)] and spans(out.track(i.s1)) == [(20, 50), (50, 80)]
    n = len(rig.edits)
    rig.click(rig.x(10), rig.y(i.v1))  # nothing there: nothing is asked
    assert len(rig.edits) == n
    rig.click(rig.x(10), rig.y(i.v1), SHIFT)  # shift cuts every track wherever the hand is
    assert len(rig.edits) == n + 1 and rig.made() == rig.s  # no clip there: nothing to cut at 10
    assert tl.drag is None and tl.preview is None


def test_the_cut_tool_snaps_and_the_line_goes_when_it_has_cut(rig):
    i, tl = rig.ids, rig.tl
    tl.tool = "blade"
    rig.click(rig.x(46.5), rig.y(i.v1))  # 1.5 frames from where c begins: it cuts at 45
    assert spans(rig.made().track(i.v1))[:2] == [(20, 45), (45, 80)] and tl.snap_at is None
    tl.snapping = False
    rig.click(rig.x(46.5), rig.y(i.v1))
    assert spans(rig.made().track(i.v1))[:2] == [(20, 47), (47, 80)]
    tl.snapping = True
    rig.click(rig.x(79), rig.y(i.v1))  # at the end of a (80): cutting there gives nothing new
    assert spans(rig.made().track(i.v1))[:2] == [(20, 80), (100, 160)]


def test_the_cursor_follows_the_tool_and_the_part_of_the_clip(rig):
    i, tl = rig.ids, rig.tl
    y = rig.y(i.v1)
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)

    def shape_at(x, yy=y):
        rig.move(x, yy)
        return tl.cursor().shape()
    # nothing is pressed: moving about is not a drag
    assert shape_at(rig.x(50)) == Qt.ArrowCursor and shape_at(rig.x(20) + 3) == Qt.SizeHorCursor and shape_at(rig.x(80) - 3) == Qt.SizeHorCursor
    assert shape_at(rig.x(10)) == Qt.ArrowCursor
    tl.tool = "ripple"
    assert shape_at(rig.x(20) + 3) == Qt.SizeHorCursor and shape_at(rig.x(50)) == Qt.ArrowCursor
    tl.tool = "roll"
    assert shape_at(rig.x(80) - 3) == Qt.SizeHorCursor
    tl.tool = "slip"
    assert shape_at(rig.x(50)) == Qt.SizeAllCursor and shape_at(rig.x(10)) == Qt.ArrowCursor and shape_at(rig.x(20) + 3) == Qt.SizeAllCursor
    tl.tool = "slide"
    assert shape_at(rig.x(50)) == Qt.SizeAllCursor
    tl.tool = "blade"
    assert shape_at(rig.x(50)) == Qt.CrossCursor and shape_at(rig.x(10)) == Qt.ArrowCursor
    tl.tool = "select"
    s = seq.join(rig.s, i.b.id, "dissolve", 8)
    tl.show_sequence(s)
    assert shape_at(rig.x(158), top + 6) == Qt.SizeHorCursor
    tl.pick({i.b.id})
    tl.show_sequence(seq.fade(tl.sequence, i.b.id, 10, 0))
    assert shape_at(rig.x(100) + 46, top + 6) == Qt.PointingHandCursor


# ---------------------------------------------------------------- the play head


def test_the_ruler_puts_the_play_head_where_the_hand_is(rig):
    tl = rig.tl
    rig.press(rig.x(30) + 1, 10)
    assert tl.drag == {"how": "head"} and rig.moves == [30]
    rig.move(rig.x(50) + 3.9, 10)
    rig.move(rig.x(70) + 2, 100)  # the height doesn't matter during the drag
    assert rig.moves == [30, 50, 70]
    rig.move(HEAD - 30, 10)  # before the start: 0
    assert rig.moves[-1] == 0
    rig.release(HEAD - 30, 10)
    assert tl.drag is None and rig.edits == [] and tl.head == 0  # it asks: the window moves the head


def test_the_ruler_snaps_with_shift_and_ignores_the_other_buttons(rig):
    tl = rig.tl
    rig.press(rig.x(79) - 1, 10, SHIFT)  # within 2.25 frames of the end of a
    assert rig.moves == [80] and tl.snap_at is None
    rig.move(rig.x(33.4), 10, SHIFT)
    assert rig.moves[-1] == 33
    rig.move(rig.x(33.6), 10)  # without shift: the frame it is on
    assert rig.moves[-1] == 33
    rig.release(rig.x(33.6), 10)
    rig.press(rig.x(79) - 1, 10)
    assert rig.moves[-1] == 78
    rig.release(rig.x(79) - 1, 10)
    n = len(rig.moves)
    rig.click(rig.x(60), 10, button=RIGHT)
    rig.click(rig.x(60), 10, button=MIDDLE)
    assert len(rig.moves) == n and tl.drag is None
    rig.press(40, 10)  # the corner above the names: no head
    assert tl.drag is None and len(rig.moves) == n


def test_follow_and_the_head_are_drawn_where_they_are(rig):
    tl = rig.tl
    tl.head = 60
    im = shot(tl)
    x = int(rig.x(60) + 0.5)
    assert px(im, x, 100)[0] > 180 and px(im, x, 100)[1] < 120  # the red line
    assert px(im, x + 12, 100) != px(im, x, 100)
    tl.head = 0
    tl.start = 100.0  # the head is off at the left: no line over the names
    im = shot(tl)
    assert px(im, 100, 100) != rgb(timeline.HEAD_RED)


# ---------------------------------------------------------------- the marks


def test_the_marked_stretch(rig):
    tl = rig.tl
    tl.marks = (30, 90)
    assert tl._marked() == (rig.x(30), rig.x(90))
    tl.marks = (None, 90)
    assert tl._marked() == (rig.x(0), rig.x(90))
    tl.marks = (30, None)  # to the end of the sequence
    assert tl._marked() == (rig.x(30), rig.x(200))
    tl.marks = (250, None)  # in after the end: at least a frame
    assert tl._marked() == (rig.x(250), rig.x(251))
    tl.marks = (None, 0)
    assert tl._marked() == (rig.x(0), rig.x(0))


def test_the_marks_are_shown_on_the_ruler_and_over_the_tracks(rig):
    tl, i = rig.tl, rig.ids
    tl.marks = (None, None)
    plain = shot(tl)
    tl.marks = (130, 170)
    im = shot(tl)
    inside, outside = (rig.x(150), rig.y(i.s2, 0.5)), (rig.x(120), rig.y(i.s2, 0.5))
    assert px(im, *inside) != px(plain, *inside) and px(im, *outside) == px(plain, *outside)
    band = (rig.x(150), RULER - 3)  # the strip on the ruler, solid accent

    def far(im):  # from the accent of whichever theme another test left on
        return max(abs(a - b) for a, b in zip(px(im, *band), QColor(theme.THEME["accent"]).getRgb()[:3], strict=True))
    assert px(plain, *band) != px(im, *band) and far(im) < far(plain) / 2
    assert px(im, rig.x(120), RULER - 3) == px(plain, rig.x(120), RULER - 3) and px(im, rig.x(175), RULER - 3) == px(plain, rig.x(175), RULER - 3)


# ---------------------------------------------------------------- the tracks' names and switches


def switch_at(rig, track, name):
    _, top, h = next(r for r in rig.tl.rows() if r[0].id == track)
    r = rig.tl.switches(top, h)[name]
    return r.center().x(), r.center().y()


def test_the_switches_of_a_track(rig):
    i, tl = rig.ids, rig.tl
    _, top, h = next(r for r in tl.rows() if r[0].id == i.v2)
    sw = tl.switches(top, h)
    assert {k: (v.x(), round(v.y() - top), v.width(), v.height()) for k, v in sw.items()} == {"hidden": (12, 35, 22, 18), "solo": (37, 35, 22, 18), "locked": (62, 35, 22, 18)}
    for name, field, words in (("hidden", "hidden", "Track on or off"), ("solo", "solo", "Solo"), ("locked", "locked", "Lock")):
        rig.click(*switch_at(rig, i.v2, name))
        assert rig.words() == words and getattr(rig.made().track(i.v2), field) is True and tl.track == i.v2
        assert rig.made().track(i.v1) == rig.s.track(i.v1)  # only this track
        tl.show_sequence(rig.made())
        rig.click(*switch_at(rig, i.v2, name))
        assert getattr(rig.made().track(i.v2), field) is False  # and back
        tl.show_sequence(rig.s)
    assert len(rig.edits) == 6
    n = len(rig.edits)
    rig.click(100, top + 10)  # on the name: chooses the track, asks for nothing
    rig.click(35.5, top + 40)  # between two switches
    rig.click(86, top + 44)
    assert len(rig.edits) == n and tl.track == i.v2
    rig.click(*switch_at(rig, i.s1, "solo"), button=RIGHT)  # a right click asks for the menu, it doesn't switch
    assert len(rig.edits) == n and rig.asked[-1][0].id == i.s1 and tl.track == i.s1
    rig.click(*switch_at(rig, i.s2, "hidden"))  # sounds have their rows too (48 tall: the switches are higher)
    assert rig.words() == "Track on or off" and rig.made().track(i.s2).hidden is True and rig.made().track(i.s1).hidden is False


def test_a_locked_track_can_be_unlocked_and_switched(rig):
    i, tl = rig.ids, rig.tl
    tl.show_sequence(edits.with_track(rig.s, i.v1, locked=True))
    rig.click(*switch_at(rig, i.v1, "locked"))
    assert rig.made().track(i.v1).locked is False
    rig.click(*switch_at(rig, i.v1, "solo"))
    assert rig.made().track(i.v1).solo is True


def test_the_tips_of_the_switches_and_clips(rig):
    i, tl = rig.ids, rig.tl
    for track, name, text in ((i.v2, "hidden", "Seen"), (i.s1, "hidden", "Heard"), (i.v1, "solo", "Only this one"), (i.v1, "locked", "Can't be changed")):
        x, y = switch_at(rig, track, name)
        QToolTip.hideText()
        ev = QHelpEvent(QHelpEvent.ToolTip, QPoint(int(x), int(y)), tl.mapToGlobal(QPoint(int(x), int(y))))
        assert QApplication.sendEvent(tl, ev)
        assert QToolTip.text() == text
    x, y = rig.x(50), rig.y(i.v1)
    ev = QHelpEvent(QHelpEvent.ToolTip, QPoint(int(x), int(y)), tl.mapToGlobal(QPoint(int(x), int(y))))
    QApplication.sendEvent(tl, ev)
    assert QToolTip.text() == "a\n00:00:02:00"  # its name and length (60 frames)
    s = seq.put(tl.sequence, i.v2, [seq.Clip(120, 45, seq.TITLE, "", name="")])
    tl.show_sequence(s)
    x, y = rig.x(130), rig.y(i.v2)
    QApplication.sendEvent(tl, QHelpEvent(QHelpEvent.ToolTip, QPoint(int(x), int(y)), tl.mapToGlobal(QPoint(int(x), int(y)))))
    assert QToolTip.text() == "Title\n00:00:01:15"


# ---------------------------------------------------------------- a locked track


def test_nothing_is_changed_on_a_locked_track_by_the_hand(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    tl.show_sequence(edits.with_track(rig.s, i.v1, locked=True))
    rig.s = tl.sequence
    y = rig.y(i.v1)
    for tool, a, b in (("select", (rig.x(50), y), (rig.x(70), y)), ("select", (rig.x(100) + 3, y), (rig.x(110), y)), ("select", (rig.x(160) - 3, y), (rig.x(150), y)),
                       ("ripple", (rig.x(100) + 3, y), (rig.x(110), y)), ("roll", (rig.x(160) - 3, y), (rig.x(165), y)), ("slip", (rig.x(130), y), (rig.x(140), y)),
                       ("slide", (rig.x(180), y), (rig.x(190), y))):
        tl.tool = tool
        rig.drag(a, b, stay=True)
        assert tl.preview is None and rig.said[-1] in ("A locked track can't be changed.", "Video 1 is locked."), (tool, rig.said[-1])
        assert tl.cursor().shape() == Qt.ForbiddenCursor
        rig.release(*b)
        assert rig.edits == [], tool
    # the cut tool asks, and what it asks for leaves the locked track whole
    tl.tool = "blade"
    rig.click(rig.x(50), y, SHIFT)
    out = rig.made()
    assert out.track(i.v1) == tl.sequence.track(i.v1) and spans(out.track(i.v2)) == [(45, 50), (50, 100)]


def test_a_clip_dragged_onto_a_locked_track_is_refused(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    tl.show_sequence(edits.with_track(rig.s, i.v2, locked=True))
    rig.drag((rig.x(130), rig.y(i.v1)), (rig.x(130), rig.y(i.v2)), stay=True)
    assert tl.preview is None and rig.said[-1] == "Video 2 is locked." and tl.cursor().shape() == Qt.ForbiddenCursor
    rig.release(rig.x(130), rig.y(i.v2))
    assert rig.edits == [] and tl.cursor().shape() != Qt.ForbiddenCursor
    # and it can still be chosen
    rig.click(rig.x(50), rig.y(i.v2))
    assert tl.chosen == {i.c.id} and rig.edits == []


def test_fades_of_a_locked_clip_are_refused(rig):
    i, tl = rig.ids, rig.tl
    s = seq.fade(rig.s, i.b.id, 10, 5)
    tl.show_sequence(edits.with_track(s, i.v1, locked=True))
    tl.pick({i.b.id})
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    hx = rig.x(100) + 10 * 4 + 6
    rig.drag((hx, top + 6), (hx + 20, top + 6), stay=True)
    assert tl.preview is None and rig.said[-1].endswith("is locked.")
    rig.release(hx + 20, top + 6)
    assert rig.edits == []


# ---------------------------------------------------------------- nothing half done


def test_cancel_lets_go_of_a_drag_as_if_nothing_had_been_done(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = True
    assert tl.cancel() is False and rig.edits == [] and rig.peeks == []
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(50) + 4 * 18, rig.y(i.v1)), stay=True)
    assert tl.drag and tl.preview is not None and tl.snap_at == 100
    rig.peeks.clear()
    rig.said.clear()
    assert tl.cancel() is True
    assert tl.drag is None and tl.preview is None and tl.snap_at is None and tl.shown is tl.sequence and tl.sequence is rig.s
    assert rig.peeks == [(None, -1)] and rig.said == [""]
    rig.release(rig.x(50) + 72, rig.y(i.v1))
    rig.move(rig.x(50) + 90, rig.y(i.v1))
    assert rig.edits == [] and tl.preview is None
    assert tl.cancel() is False
    # every kind of drag
    tl.tool = "roll"
    rig.drag((rig.x(160) - 5, rig.y(i.v1)), (rig.x(160) + 20, rig.y(i.v1)), stay=True)
    assert tl.cancel() and tl.preview is None
    rig.release(rig.x(160) + 20, rig.y(i.v1))
    tl.tool = "select"
    rig.press(rig.x(5), rig.y(i.v2))
    rig.move(rig.x(70), rig.y(i.v1))
    assert tl.chosen
    assert tl.cancel() and tl.drag is None
    rig.release(rig.x(70), rig.y(i.v1))
    rig.press(rig.x(70), 10)
    assert tl.cancel() and tl.drag is None
    rig.release(rig.x(70), 10)
    rig.press(400, 100, button=MIDDLE)
    assert tl.cancel()
    rig.release(400, 100, button=MIDDLE)
    assert rig.edits == []


def test_letting_go_outside_the_widget_ends_the_drag_with_what_was_shown(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    rig.press(rig.x(130), rig.y(i.v1))
    rig.move(rig.x(130) + 4 * 10, rig.y(i.v1))
    rig.move(1500, 3000)  # far away, in the corner outside: what is shown is 203 frames later
    assert tl.preview is not None and [c.at for _, c in tl.preview.clips() if c.id == i.b.id] == [303]
    rig.release(1500, 3000)
    assert len(rig.edits) == 1 and [c.at for _, c in rig.made().clips() if c.id == i.b.id] == [303]
    assert tl.drag is None and tl.preview is None and tl.snap_at is None and rig.said[-1] == "" and rig.peeks[-1] == (None, -1)
    rig.press(rig.x(130), rig.y(i.v1))
    rig.move(rig.x(130) + 4 * 10, rig.y(i.v1))
    rig.release(-50, -50)  # the other corner: 10 frames only, from the last move; the hand's place at the release isn't used
    assert len(rig.edits) == 2 and [c.at for _, c in rig.made().clips() if c.id == i.b.id] == [110]
    rig.release(5, 5)  # a release without a press does nothing
    rig.move(rig.x(50), rig.y(i.v1))
    assert len(rig.edits) == 2 and tl.drag is None


def test_a_drag_after_the_clip_was_taken_away_does_not_break(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    rig.press(rig.x(130), rig.y(i.v1))
    rig.move(rig.x(130) + 4 * 10, rig.y(i.v1))
    assert tl.preview is not None
    tl.show_sequence(seq.remove(rig.s, [i.b.id]))  # the window changed the sequence meanwhile: the drag's picture is dropped
    assert tl.preview is None
    rig.release(rig.x(130) + 40, rig.y(i.v1))  # the release asks for it; applying it to a sequence without b is the window's to refuse
    assert tl.drag is None


# ---------------------------------------------------------------- files dropped on it


def event(cls, at, md, keys=Qt.NoModifier):
    """A drag event (Qt marks the constructors as deprecated: there is no other way to make one)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        if cls is QDropEvent:
            return cls(QPointF(at), Qt.CopyAction, md, LEFT, keys)
        return cls(QPoint(at), Qt.CopyAction, md, LEFT, keys)


def urls(*paths):
    md = QMimeData()
    md.setUrls([QUrl.fromLocalFile(p) for p in paths])
    return md


def test_dropped_files_say_where_and_on_which_track(rig):
    i, tl = rig.ids, rig.tl
    tl.snapping = False
    md = urls("C:/clips/one.mp4", "C:/clips/two.mp4")
    at = QPoint(int(rig.x(70)) + 1, int(rig.y(i.v2)))
    enter = event(QDragEnterEvent, at, md)
    QApplication.sendEvent(tl, enter)
    assert enter.isAccepted()
    mv = event(QDragMoveEvent, at, md, Qt.NoModifier)
    QApplication.sendEvent(tl, mv)
    assert mv.isAccepted() and tl.dropping == (i.v2, 70)
    im = shot(tl)  # the bar at the place on the track
    assert near(px(im, rig.x(70) + 1, rig.y(i.v2)), rgb(theme.THEME["accent"]), 8)
    drop = event(QDropEvent, QPointF(at), md, Qt.NoModifier)
    QApplication.sendEvent(tl, drop)
    assert rig.dropped == [(["C:/clips/one.mp4", "C:/clips/two.mp4"], i.v2, 70, False)] and tl.dropping is None and drop.isAccepted()
    # on the sound, with ctrl: make room
    at = QPoint(int(rig.x(10)), int(rig.y(i.s2)))
    QApplication.sendEvent(tl, event(QDragEnterEvent, at, md))
    QApplication.sendEvent(tl, event(QDragMoveEvent, at, md, CTRL))
    QApplication.sendEvent(tl, event(QDropEvent, QPointF(at), md, CTRL))
    assert rig.dropped[-1] == (["C:/clips/one.mp4", "C:/clips/two.mp4"], i.s2, 10, True)
    # where there is no track (below, the names column's ruler): any track, and never before 0
    at = QPoint(HEAD - 10, 300)
    QApplication.sendEvent(tl, event(QDragEnterEvent, at, md))
    QApplication.sendEvent(tl, event(QDragMoveEvent, at, md, Qt.NoModifier))
    assert tl.dropping == (0, 0)
    QApplication.sendEvent(tl, event(QDropEvent, QPointF(at), md, Qt.NoModifier))
    assert rig.dropped[-1] == (["C:/clips/one.mp4", "C:/clips/two.mp4"], 0, 0, False)


def test_a_drop_snaps_to_cuts_and_a_drop_that_never_moved_goes_to_the_head(rig):
    i, tl = rig.ids, rig.tl
    md = urls("C:/clips/one.mp4")
    at = QPoint(int(rig.x(79)), int(rig.y(i.v1)))
    QApplication.sendEvent(tl, event(QDragEnterEvent, at, md))
    QApplication.sendEvent(tl, event(QDragMoveEvent, at, md, Qt.NoModifier))
    assert tl.dropping == (i.v1, 80) and tl.snap_at == 80
    QApplication.sendEvent(tl, QDragLeaveEvent())
    assert tl.dropping is None and tl.snap_at is None
    tl.head = 33
    QApplication.sendEvent(tl, event(QDragEnterEvent, at, md))
    QApplication.sendEvent(tl, event(QDropEvent, QPointF(at), md, Qt.NoModifier))  # no move before: the head, any track
    assert rig.dropped == [(["C:/clips/one.mp4"], 0, 33, False)]
    tl.snapping = False
    QApplication.sendEvent(tl, event(QDragEnterEvent, at, md))
    QApplication.sendEvent(tl, event(QDragMoveEvent, at, md, Qt.NoModifier))
    assert tl.dropping == (i.v1, 79)
    QApplication.sendEvent(tl, QDragLeaveEvent())


def test_only_files_and_sequences_are_taken_and_only_local_ones_are_named(rig):
    i, tl = rig.ids, rig.tl
    text = QMimeData()
    text.setText("hello")
    ev = event(QDragEnterEvent, QPoint(300, 100), text)
    ev.ignore()
    QApplication.sendEvent(tl, ev)
    assert not ev.isAccepted()
    md = QMimeData()
    md.setUrls([QUrl("https://example.com/x.mp4"), QUrl.fromLocalFile("C:/clips/ok.mp4")])
    QApplication.sendEvent(tl, event(QDragEnterEvent, QPoint(300, 100), md))
    QApplication.sendEvent(tl, event(QDragMoveEvent, QPoint(300, 100), md, Qt.NoModifier))
    QApplication.sendEvent(tl, event(QDropEvent, QPointF(300, 100), md, Qt.NoModifier))
    assert rig.dropped[-1][0] == ["C:/clips/ok.mp4"]
    seqs = QMimeData()
    seqs.setData(timeline.SEQUENCES, b"1234")
    ev = event(QDragEnterEvent, QPoint(300, 100), seqs)
    ev.ignore()
    QApplication.sendEvent(tl, ev)
    assert ev.isAccepted()
    QApplication.sendEvent(tl, event(QDragEnterEvent, QPoint(300, 100), seqs))
    QApplication.sendEvent(tl, event(QDragMoveEvent, QPoint(int(rig.x(120)), int(rig.y(i.v1))), seqs))
    QApplication.sendEvent(tl, event(QDropEvent, QPointF(int(rig.x(120)), int(rig.y(i.v1))), seqs))
    assert rig.dropped[-1] == ([1234], i.v1, 120, False)


# ---------------------------------------------------------------- painting


def test_clips_are_painted_in_their_colours_and_the_tracks_say_what_they_are(rig):
    i, tl = rig.ids, rig.tl
    tl.show_sequence(seq.put(tl.sequence, i.v2, [seq.Clip(110, 30, seq.COLOUR, "", name=""), seq.Clip(150, 20, seq.ADJUST, ""), seq.Clip(5, 30, seq.TITLE, "")]))
    im = shot(tl)
    def y(track):
        return rig.y(track, 0.8)

    assert near(px(im, rig.x(60), y(i.v1)), rgb(timeline.COLOURS[seq.FILE]), 4)
    assert near(px(im, rig.x(120), y(i.v2)), rgb(timeline.COLOURS[seq.COLOUR]), 4)
    assert near(px(im, rig.x(160), y(i.v2)), rgb(timeline.COLOURS[seq.ADJUST]), 4)
    assert near(px(im, rig.x(20), y(i.v2)), rgb(timeline.COLOURS[seq.TITLE]), 4)
    assert near(px(im, rig.x(50), y(i.s1)), rgb(timeline.SOUND), 4)
    assert near(px(im, rig.x(10), y(i.v1)), rgb(theme.THEME["surface"]), 3)  # an empty place on the track
    assert near(px(im, rig.x(90), y(i.v1)), rgb(theme.THEME["surface"]), 3)


def test_a_track_that_is_off_or_not_solo_is_dimmed_and_a_locked_one_is_hatched(rig):
    i, tl = rig.ids, rig.tl
    on = shot(tl)
    here = (rig.x(130), rig.y(i.v1, 0.8))
    c_here = (rig.x(70), rig.y(i.v2, 0.8))
    tl.show_sequence(edits.with_track(rig.s, i.v2, solo=True))  # Video 2 alone: Video 1 is dimmed, Video 2 is not
    im = shot(tl)
    assert px(im, *here) != px(on, *here) and px(im, *c_here) == px(on, *c_here)
    assert px(im, rig.x(50), rig.y(i.s1, 0.8)) == px(on, rig.x(50), rig.y(i.s1, 0.8))  # the sounds have their own solo
    tl.show_sequence(edits.with_track(rig.s, i.v1, hidden=True))
    dim = px(shot(tl), *here)
    assert dim[0] > rgb(timeline.COLOURS[seq.FILE])[0] and dim != rgb(timeline.COLOURS[seq.FILE])  # greyer, not another colour
    assert max(dim) - min(dim) < max(rgb(timeline.COLOURS[seq.FILE])) - min(rgb(timeline.COLOURS[seq.FILE]))
    tl.show_sequence(rig.s)
    off = replace(rig.s.track(i.v1).clips[1], off=True)
    tl.show_sequence(seq.put(rig.s, i.v1, [off]))
    assert near(px(shot(tl), *here), dim, 3)  # a clip switched off looks the same
    tl.show_sequence(edits.with_track(rig.s, i.v1, locked=True))
    im = shot(tl)
    row = {px(im, rig.x(130) + k, rig.y(i.v1, 0.8)) for k in range(8)}
    plain = {px(on, rig.x(130) + k, rig.y(i.v1, 0.8)) for k in range(8)}
    assert len(plain) == 1 and len(row) > 1  # the lines


def test_a_chosen_clip_has_the_accent_round_it_and_fades_are_drawn(rig):
    i, tl = rig.ids, rig.tl
    s = seq.fade(rig.s, i.b.id, 20, 0)
    tl.show_sequence(s)
    off = shot(tl)
    tl.pick({i.b.id})
    on = shot(tl)
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    edge = (rig.x(130), top + 1)
    assert near(px(on, *edge), rgb(theme.THEME["accent"]), 40) and px(off, *edge) != px(on, *edge)
    other = (rig.x(180), top + 1)
    assert px(on, *other) == px(off, *other)
    # the line of the fade in, from the bottom at the start to the top at 20 frames
    mid = (rig.x(110), top + 29)
    assert px(off, *mid) != rgb(timeline.COLOURS[seq.FILE]) and px(off, *mid)[0] > 90


def test_painting_every_kind_of_clip_with_pictures_and_sound_does_not_break(rig):
    i, tl = rig.ids, rig.tl
    pm = QPixmap(32, 18)
    pm.fill(QColor("#336699"))
    tl.thumb = lambda c, t: pm
    table = np.zeros((400, 2, 2), np.float32)
    table[..., 0], table[..., 1] = -0.5, 0.5
    src = SimpleNamespace(rate=48000, fine=table, coarse=table)
    asked = []
    tl.waves = lambda c: (asked.append(c.id), src)[1]
    s = rig.s
    s = seq.put(s, i.v2, [seq.Clip(110, 30, seq.COLOUR, ""), seq.Clip(150, 20, seq.ADJUST, ""), seq.Clip(5, 30, seq.TITLE, ""), seq.Clip(2, 3, seq.STILL, "x")])
    s = seq.put(s, i.s2, [seq.Clip(30, 40, seq.FILE, "wav", total=40, speed=(seq.Key(0, 1.0), seq.Key(20, 2.0)), settings=(("level", (seq.Key(0, 0.0), seq.Key(30, -12.0))),))])
    s = seq.put(s, i.v1, [replace(c, speed=(seq.Key(0, 1.0), seq.Key(5, 2.0))) for c in [s.track(i.v1).clips[1]]])
    s = seq.join(seq.fade(s, i.d.id, 3, 3), i.b.id, "wipe", 4)
    s = replace(s, markers=(seq.Marker(30, "a marker"), seq.Marker(60)), tracks=tuple(replace(t, level=-3.5) if t.id == i.s1 else t for t in s.tracks))
    tl.show_sequence(s)
    tl.marks = (20, None)
    tl.dropping = (i.v2, 60)
    tl.snap_at = 80
    tl.pick({i.a.id, i.snd.id})
    for per, start in ((4.0, 0.0), (60.0, 10.0), (0.01, 0.0), (0.0005, 0.0), (1.0, 5000.0)):
        tl.per, tl.start = per, start
        assert not shot(tl).isNull()
    assert i.snd.id in asked  # the sound asked for its picture of the wave
    tl.waves = lambda c: None
    tl.thumb = lambda c, t: None
    tl.per, tl.start = 4.0, 0.0
    assert not shot(tl).isNull()


def test_the_names_column_shows_the_tracks_and_what_is_switched(rig):
    i, tl = rig.ids, rig.tl
    s = edits.with_track(edits.with_track(rig.s, i.v1, solo=True), i.v2, locked=True)
    tl.show_sequence(s)
    tl.track = i.v1
    im = shot(tl)
    acc = rgb(theme.THEME["accent"])
    ax, ay = switch_at(rig, i.v1, "solo")
    assert near(px(im, ax - 8, ay - 7), acc, 6)  # the solo switch is lit on Video 1
    lx, ly = switch_at(rig, i.v2, "locked")
    assert near(px(im, lx - 8, ly - 7), acc, 6)
    hx, hy = switch_at(rig, i.v2, "hidden")
    assert not near(px(im, hx - 8, hy - 7), acc, 30)  # on, but not "strong"
    # the track that was clicked has the accent round its name, the others the border colour
    top1 = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    top2 = next(r[1] for r in tl.rows() if r[0].id == i.v2)
    assert near(px(im, 4, top1 + 25), acc, 70) and near(px(im, 4, top2 + 25), rgb(theme.THEME["border"]), 20)


# ---------------------------------------------------------------- how fast it paints


def big_sequence(n_clips=2000, tracks=4, minutes=60):
    per = n_clips // tracks
    stride = minutes * 60 * 30 // per
    out = []
    for k in range(tracks):
        cs = tuple(seq.Clip(j * stride, stride * 3 // 4, seq.FILE, f"f{k}.{j}", total=stride * 3 // 4, name=f"clip {j}") for j in range(per))
        out.append(seq.Track(seq.VIDEO if k < 2 else seq.SOUND, f"T{k}", cs))
    return seq.Sequence("big", tracks=tuple(out))


def best_of(tl, n=9):
    times = []
    for _ in range(n):
        t = time.perf_counter()
        tl.grab()
        times.append(time.perf_counter() - t)
    return min(times)


def test_two_thousand_clips_over_an_hour_paint_fast(rig):
    """Measured here: all 2,000 clips in view about 18 ms, a minute of them about 2 ms (the best of 9 paints, 900 x 420,
    offscreen). The bounds are 4 times that."""
    tl = rig.tl
    s = big_sequence()
    assert sum(len(t.clips) for t in s.tracks) == 2000 and s.end > 59 * 60 * 30
    tl.show_sequence(s)
    tl.whole()
    assert tl.per < 0.01
    assert best_of(tl) < 0.075, "the whole hour in view"
    tl.per, tl.start = 4.0, 50000.0
    assert best_of(tl) < 0.010, "a minute of it (clips out of view are not painted)"
    tl.chosen = {c.id for _, c in s.clips()}  # all chosen: still fast
    tl.whole()
    assert best_of(tl) < 0.2


# ---------------------------------------------------------------- edges of the rules (found by planting mistakes)


def test_timecode_rounds_the_rate_up_and_counts_past_a_day():
    assert timeline.timecode(25, 24.2) == "00:00:01:00" and timeline.timecode(24, 24.2) == "00:00:00:24"
    assert timeline.timecode(30 * 3600 * 25 + 30 * 61, 30) == "25:01:01:00"
    assert timeline.timecode(30 * 59 + 29, 30) == "00:00:59:29" and timeline.timecode(30 * 60, 30) == "00:01:00:00"


def test_a_scrolled_row_never_hides_under_the_ruler_for_the_mouse(rig):
    tl = rig.tl
    tl.down = 40
    assert tl.rows()[0][1] < 0 and tl.track_at(RULER - 10) is None and tl.track_at(5) is None
    assert tl.track_at(RULER + 1) is not None


def test_hit_at_the_exact_edges(rig):
    tl, i = rig.tl, rig.ids
    y = rig.y(i.v1)
    x0, x1 = rig.x(20), rig.x(80)
    assert tl.hit(x0 + 7, y)[2] == "body" and tl.hit(x1 - 7, y)[2] == "body"
    assert tl.hit(x0 + 6.9, y)[2] == "left" and tl.hit(x1 - 6.9, y)[2] == "right"
    cut = rig.x(160)  # b and d touch: a pixel before the cut is b's, from the cut on d's
    assert tl.hit(cut - 1, y)[1].id == i.b.id and tl.hit(cut, y)[1].id == i.d.id and tl.hit(cut + 1, y)[1].id == i.d.id
    # the first column of a clip that begins at 0 is not the names column
    blank = seq.new_sequence()
    s = seq.put(blank, blank.tracks[0].id, [seq.Clip(0, 50, seq.FILE, "z", total=50)])
    tl.show_sequence(s)
    yy = rig.y(s.tracks[0].id)
    assert tl.hit(HEAD - 1, yy)[1] is None and tl.hit(HEAD - 3, yy)[1] is None and tl.hit(HEAD, yy)[1] is not None
    assert tl.hit(HEAD - 1, yy)[2] == ""


def test_a_transition_reaches_from_its_first_frame_and_not_beyond_its_last(rig):
    tl, i = rig.tl, rig.ids
    tl.show_sequence(seq.join(rig.s, i.b.id, "dissolve", 8))  # 4 frames each side of 160
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    assert tl.hit(rig.x(156), top + 6)[2] == "join" and tl.hit(rig.x(156) - 0.5, top + 6)[2] != "join"
    assert tl.hit(rig.x(164) - 0.5, top + 6)[2] == "join" and tl.hit(rig.x(164), top + 6)[2] != "join"


def test_a_fade_handle_needs_room_and_only_the_strip_on_top(rig):
    tl, i = rig.tl, rig.ids
    blank = seq.new_sequence()
    s = seq.put(blank, blank.tracks[0].id, [seq.Clip(10, 7, seq.FILE, "z", total=70, skip=20), seq.Clip(40, 8, seq.FILE, "y", total=70, skip=20)])
    s = seq.fade(seq.fade(s, s.tracks[0].clips[0].id, 1, 0), s.tracks[0].clips[1].id, 1, 0)
    tl.show_sequence(s)
    top = next(r[1] for r in tl.rows() if r[0].id == s.tracks[0].id)
    seven, eight = s.tracks[0].clips
    tl.pick({seven.id, eight.id})
    # 28 pixels wide is no room (it needs more than four edges); 32 is
    assert tl.hit(rig.x(10) + 4 + 6, top + 6)[2] == "body"
    assert tl.hit(rig.x(40) + 4 + 6, top + 6)[2] == "fade in"
    assert tl.hit(rig.x(40) + 4 + 6, top + 13)[2] == "fade in" and tl.hit(rig.x(40) + 4 + 6, top + 14)[2] == "body"
    assert tl.hit(rig.x(40) + 4 + 6, top + 15)[2] == "body"
    # a handle is 7 pixels either way, on the way out too
    s = seq.fade(rig.s, i.b.id, 0, 5)
    tl.show_sequence(s)
    tl.pick({i.b.id})
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    hx = rig.x(160) - 5 * 4 - 6
    assert tl.hit(hx + 6, top + 6)[2] == "fade out" and tl.hit(hx - 6, top + 6)[2] == "fade out"
    assert tl.hit(hx + 7, top + 6)[2] != "fade out" and tl.hit(hx - 7, top + 6)[2] != "fade out"
    tl.pick({i.d.id})  # not chosen: no handles
    assert tl.hit(hx, top + 6)[2] != "fade out" or tl.hit(hx, top + 6)[1].id != i.d.id


def test_snapping_takes_the_zero_and_stops_at_a_reach_of_two_and_a_quarter_frames(rig):
    tl = rig.tl
    tl.head = 500
    assert tl.snapped(1.6) == 0 and tl.snap_at == 0 and tl.snapped(2.25) == 2 and tl.snap_at is None
    assert tl.snapped(17.75) == 18 and tl.snap_at is None  # exactly 2.25 away: too far
    assert tl.snapped(17.76) == 20 and tl.snap_at == 20


def test_zooming_at_the_edge_of_the_tracks_stays_about_that_edge(rig):
    tl = rig.tl
    tl.start = 50.0
    tl.zoom(2.0, HEAD)
    assert tl.start == 50.0 and tl.per == 8.0  # the first frame shown stays
    there = tl.at(tl.width())
    tl.zoom(2.0, tl.width())
    assert tl.at(tl.width()) == pytest.approx(there) and tl.per == 16.0


def test_follow_pages_only_when_the_head_leaves_and_never_for_the_same_frame(rig):
    tl = rig.tl
    tl.head = 1000  # out of sight, as if the window had not been told
    tl.follow(1000)
    assert tl.start == 0.0
    tl.head = 0
    tl.follow(182)  # x is 896: the last pixels are still in
    assert tl.start == 0.0
    tl.follow(183)  # x is 900, the width: out
    assert tl.start > 0.0


def test_the_wheel_scrolls_the_tracks_up_and_down_or_the_time_when_they_do_not_fit(rig):
    tl = rig.tl
    tl.resize(900, 150)
    assert tl._taller() > 0
    wheel(rig, 400, 100, dy=-120)
    assert tl.down == 40 and tl.start == 0.0
    wheel(rig, 400, 100, dy=-120, keys=SHIFT)  # shift: along the time even though the tracks don't fit
    assert tl.down == 40 and tl.start == pytest.approx(120 / 4.0 * 0.8)
    s0 = tl.start
    wheel(rig, 400, 100, dx=-120)  # a sideways wheel too
    assert tl.down == 40 and tl.start == pytest.approx(s0 + 24.0)
    tl.resize(900, 420)
    tl.down = 0
    wheel(rig, 400, 100, dy=-120)  # everything fits: it scrolls the time
    assert tl.down == 0 and tl.start > s0


def test_a_box_picks_only_the_rows_it_touches(rig):
    tl, i = rig.tl, rig.ids
    rig.drag((rig.x(5), rig.y(i.v2)), (rig.x(30), rig.y(i.v2) + 3))  # over the time of a, but on Video 2 where nothing is
    assert tl.chosen == set()
    rig.drag((rig.x(5), rig.y(i.v2)), (rig.x(60), rig.y(i.v2) + 3))  # reaches c
    assert tl.chosen == {i.c.id}
    rig.drag((rig.x(5), rig.y(i.v1) + 5), (rig.x(30), rig.y(i.v1) + 6))
    assert tl.chosen == {i.a.id, i.snd.id}  # a, and its sound by the group


def test_a_double_click_with_the_other_button_opens_nothing_and_a_press_before_it_is_dropped(rig):
    tl, i = rig.tl, rig.ids
    x, y = rig.x(50), rig.y(i.v1)
    rig.send(QMouseEvent.MouseButtonDblClick, x, y, button=RIGHT)
    assert rig.opened == [] and len(rig.asked) == 1
    rig.press(x, y)  # the press that comes before a double click starts a drag
    assert tl.drag is not None
    rig.send(QMouseEvent.MouseButtonDblClick, x, y)
    assert rig.opened == [i.a.id] and tl.drag is None


def test_the_forbidden_cursor_goes_when_the_drag_is_fine_again(rig):
    tl, i = rig.tl, rig.ids
    tl.show_sequence(edits.with_track(rig.s, i.v2, locked=True))
    tl.snapping = False
    rig.press(rig.x(130), rig.y(i.v1))
    rig.move(rig.x(130), rig.y(i.v2))
    assert tl.cursor().shape() == Qt.ForbiddenCursor and tl.preview is None
    rig.move(rig.x(135), rig.y(i.v1))
    assert tl.cursor().shape() == Qt.ArrowCursor and tl.preview is not None
    rig.release(rig.x(135), rig.y(i.v1))


def test_a_move_of_one_frame_next_to_its_own_start_does_not_snap_back(rig):
    i = rig.ids
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(51), rig.y(i.v1)))  # the start 20 is its own: left out of the spots
    assert [c.at for _, c in rig.made().clips() if c.id == i.a.id] == [21]


def test_a_trim_snaps_from_the_edge_that_is_being_trimmed(rig):
    tl, i = rig.tl, rig.ids
    tl.show_sequence(replace(tl.sequence, markers=(seq.Marker(25),)))
    rig.drag((rig.x(20) + 3, rig.y(i.v1)), (rig.x(20) + 3 + 16, rig.y(i.v1)))  # a's start 4 frames later: 24 snaps to the marker
    c = clip(rig.made(), i.a)
    assert c.at == 25
    rig.edits.clear()
    # the right edge of b by one frame back is 159: it snaps to d, which begins at 160: nothing to do
    rig.drag((rig.x(160) - 3, rig.y(i.v1)), (rig.x(160) - 3 - 4, rig.y(i.v1)))
    assert rig.edits == []


def test_a_ripple_trim_with_the_tool_or_with_ctrl_closes_up_the_track(rig):
    tl, i = rig.tl, rig.ids
    tl.snapping = False
    rig.drag((rig.x(160) - 3, rig.y(i.v1)), (rig.x(160) - 3 - 40, rig.y(i.v1)))  # b shorter by 10, without ripple: a gap
    assert [(c.at, c.end) for c in rig.made().tracks[0].clips] == [(20, 80), (100, 150), (160, 200)] and rig.words() == "Trim"
    rig.drag((rig.x(160) - 3, rig.y(i.v1)), (rig.x(160) - 3 - 40, rig.y(i.v1)), keys=CTRL)  # with ctrl: closed up
    assert [(c.at, c.end) for c in rig.made().tracks[0].clips] == [(20, 80), (100, 150), (150, 190)]


def test_a_slide_snaps_by_the_far_end_too(rig):
    tl, i = rig.tl, rig.ids
    tl.tool = "slide"
    rig.press(rig.x(130), rig.y(i.v1))  # b, 100-160, 60 long: its end would come to 200 (d's end) when it slides by 40
    rig.move(rig.x(130) + 4 * 39 + 2, rig.y(i.v1))
    assert tl.snap_at == 200 and rig.said[-1] == "+00:00:01:10"
    rig.release(rig.x(130) + 4 * 39 + 2, rig.y(i.v1))


def test_a_fade_dragged_back_past_the_start_is_no_fade(rig):
    tl, i = rig.tl, rig.ids
    s = seq.fade(rig.s, i.b.id, 10, 0)
    tl.show_sequence(s)
    tl.pick({i.b.id})
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    rig.drag((rig.x(100) + 10 * 4 + 6, top + 6), (rig.x(100) - 20, top + 6))
    assert rig.words() == "Fade"
    out = rig.made()
    assert seq.fades(out.track(i.v1), clip(out, i.b)) == (0, 0) and rig.said[-2] == "0.00 s"


def test_the_cursor_over_a_fade_out_handle_is_the_hand(rig):
    tl, i = rig.tl, rig.ids
    tl.pick({i.b.id})
    tl.show_sequence(seq.fade(tl.sequence, i.b.id, 0, 10))
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    rig.move(rig.x(160) - 10 * 4 - 6, top + 6)
    assert tl.cursor().shape() == Qt.PointingHandCursor


def test_zooming_about_the_play_head_when_it_is_at_either_end_of_the_tracks(rig):
    tl = rig.tl
    tl.start, tl.head = 50.0, 50  # the head is at the first pixel of the tracks
    tl.zoom(2.0)
    assert tl.start == 50.0
    tl.start, tl.per = 50.0, 4.0
    tl.head = 50 + (tl.width() - HEAD) // 4  # and at the last
    here = tl.head
    tl.zoom(2.0)
    assert tl.at(tl.x_of(here)) == here and tl.x_of(here) == pytest.approx(tl.width(), abs=4)


def test_a_press_in_the_names_column_starts_no_box_and_the_first_pixel_of_the_ruler_is_the_ruler(rig):
    tl, i = rig.tl, rig.ids
    rig.press(HEAD - 5, rig.y(i.v2))
    assert tl.drag is None and tl.track == i.v2
    rig.release(HEAD - 5, rig.y(i.v2))
    rig.press(HEAD, 10)
    assert tl.drag == {"how": "head"} and rig.moves == [0]
    rig.release(HEAD, 10)


def test_the_middle_button_pans_from_where_the_view_is(rig):
    tl, i = rig.tl, rig.ids
    tl.start = 50.0
    rig.press(500, rig.y(i.v1), button=MIDDLE)
    rig.move(500 - 40, rig.y(i.v1), button=MIDDLE)  # 40 pixels left: 10 frames later
    assert tl.start == pytest.approx(60.0)
    rig.release(460, rig.y(i.v1), button=MIDDLE)


def test_the_cut_tool_leaves_no_snap_line_behind(rig):
    tl, i = rig.tl, rig.ids
    tl.tool = "blade"
    rig.click(rig.x(20) + 5, rig.y(i.v1))  # 1.25 frames from a's start: it snaps, and cuts there (a clip at its start: nothing to cut)
    rig.click(rig.x(50) + 1, rig.y(i.v1))
    tl.show_sequence(replace(tl.sequence, markers=(seq.Marker(60),)))
    rig.press(rig.x(60) - 3, rig.y(i.v1))  # the line is gone as soon as it has cut, not only when the button comes up
    assert tl.snap_at is None and rig.words() == "Cut"
    rig.release(rig.x(60) - 3, rig.y(i.v1))


def test_a_trim_back_to_the_first_frame_still_shows_that_frame(rig):
    tl, i = rig.tl, rig.ids
    tl.snapping = False
    rig.drag((rig.x(20) + 3, rig.y(i.v1)), (rig.x(20) + 3 - 80, rig.y(i.v1)), stay=True)  # a starts 20 frames earlier: frame 0
    assert rig.peeks[-1][1] == 0 and tl.shown.find(i.a.id)[1].at == 0
    rig.release(rig.x(20) + 3 - 80, rig.y(i.v1))


def test_alt_on_a_chosen_clip_takes_it_out_of_its_group(rig):
    tl, i = rig.tl, rig.ids
    tl.pick({i.a.id, i.snd.id})
    rig.press(rig.x(50), rig.y(i.v1), keys=ALT)
    assert tl.chosen == {i.a.id}
    rig.release(rig.x(50), rig.y(i.v1), keys=ALT)


def test_a_box_over_one_row_leaves_the_rows_above_alone(rig):
    tl, i = rig.tl, rig.ids
    rig.drag((rig.x(50), rig.y(i.v1)), (rig.x(60), rig.y(i.v1) + 3), stay=True)  # c is above, over the same frames
    # (the press is on a)
    rig.release(rig.x(60), rig.y(i.v1) + 3)
    tl.pick(set())
    rig.drag((rig.x(5), rig.y(i.v1)), (rig.x(60), rig.y(i.v1) + 3))
    assert tl.chosen == {i.a.id, i.snd.id}


def test_a_trim_shows_the_frame_at_the_edge_that_moves(rig):
    tl, i = rig.tl, rig.ids
    tl.snapping = False
    rig.drag((rig.x(20) + 3, rig.y(i.v1)), (rig.x(20) + 3 + 16, rig.y(i.v1)), stay=True)  # the start 4 frames later
    assert rig.peeks[-1][1] == 24
    rig.release(rig.x(20) + 3 + 16, rig.y(i.v1))
    rig.drag((rig.x(80) - 3, rig.y(i.v1)), (rig.x(80) - 3 + 16, rig.y(i.v1)), stay=True)  # the end 4 frames later: its last frame
    assert rig.peeks[-1][1] == 83
    rig.release(rig.x(80) - 3 + 16, rig.y(i.v1))


def test_a_track_that_is_gone_is_replaced_by_the_first_picture_track_not_the_first_track(rig):
    tl = rig.tl
    s = rig.s
    sound, video = s.tracks[2], s.tracks[0]
    tl.track = -5
    tl.show_sequence(replace(s, tracks=(sound, video, s.tracks[1], s.tracks[3])))
    assert tl.track == video.id


def test_the_play_head_the_drop_bar_the_snap_line_and_the_markers_are_drawn(rig):
    i, tl = rig.ids, rig.tl
    red, accent = rgb(timeline.HEAD_RED), rgb(theme.THEME["accent"])
    y2 = rig.y(i.v2)
    tl.head = 2
    assert near(px(shot(tl), rig.x(2), y2), red, 40)
    tl.head = 0
    assert not near(px(shot(tl), rig.x(2), y2), red, 40)
    tl.dropping = (i.v2, 10)  # a bar on the track it is over, and on no other
    im = shot(tl)
    assert near(px(im, rig.x(10) + 1, y2), accent, 30) and not near(px(im, rig.x(10) + 1, y2 + 100), accent, 30)
    tl.dropping = (i.s1, 10)
    assert not near(px(shot(tl), rig.x(10) + 1, y2), accent, 30)
    tl.dropping = None
    off = shot(tl)
    tl.snap_at = 30  # a dashed line down the tracks
    on = shot(tl)
    x = int(rig.x(30))
    changed = [yy for yy in range(30, 84) if px(on, x - 1, yy) != px(off, x - 1, yy) or px(on, x, yy) != px(off, x, yy)]
    assert 10 < len(changed) < 54  # a dashed line: some of the rows
    tl.snap_at = None
    tl.show_sequence(replace(tl.sequence, markers=(seq.Marker(30, "m"),)))
    assert near(px(shot(tl), rig.x(30), 16), rgb("#E0A030"), 30)


def test_the_level_shows_on_a_sound_track_only(rig):
    i, tl = rig.ids, rig.tl
    before = shot(tl).copy(0, RULER, HEAD, 260)
    tl.show_sequence(replace(rig.s, tracks=tuple(replace(t, level=-3.5) for t in rig.s.tracks)))
    after = shot(tl).copy(0, RULER, HEAD, 260)
    top = {t.id: (a, h) for t, a, h in tl.rows()}
    v1_top, v1_h = top[i.v1]
    s1_top, s1_h = top[i.s1]

    def part(im, a, h):
        return im.copy(100, int(a) - RULER, HEAD - 100, int(h))
    assert part(before, v1_top, v1_h) == part(after, v1_top, v1_h)
    assert part(before, s1_top, s1_h) != part(after, s1_top, s1_h)


def test_fades_are_drawn_out_as_well_as_in_and_the_handles_belong_to_a_chosen_clip(rig):
    i, tl = rig.ids, rig.tl
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    plain = shot(tl)
    tl.show_sequence(seq.fade(rig.s, i.b.id, 0, 20))
    out = shot(tl)
    assert px(plain, rig.x(160) - 40, top + 29) != px(out, rig.x(160) - 40, top + 29) or px(plain, rig.x(160) - 20, top + 29) != px(out, rig.x(160) - 20, top + 29)
    tl.show_sequence(seq.fade(rig.s, i.b.id, 10, 0))
    off = shot(tl)
    tl.pick({i.b.id})
    on = shot(tl)
    centre = (rig.x(100) + 10 * 4 + 6, top + 8)
    assert near(px(on, *centre), (255, 255, 255), 30) and not near(px(off, *centre), (255, 255, 255), 30)


def test_a_key_is_a_diamond_and_a_transition_is_drawn(rig):
    i, tl = rig.ids, rig.tl
    top = next(r[1] for r in tl.rows() if r[0].id == i.v1)
    plain = shot(tl)
    keyed = replace(clip(rig.s, i.b), settings=(("zoom", (seq.Key(30, 1.0), seq.Key(50, 2.0))),))
    s = replace(rig.s, tracks=tuple(replace(t, clips=tuple(keyed if c.id == i.b.id else c for c in t.clips)) for t in rig.s.tracks))
    tl.show_sequence(s)
    centre = (rig.x(130), top + 1 + 56 - 6)
    assert near(px(shot(tl), *centre), (255, 255, 255), 30) and not near(px(plain, *centre), (255, 255, 255), 30)
    tl.show_sequence(seq.join(rig.s, i.b.id, "dissolve", 8))
    joined = shot(tl).copy(int(rig.x(156)), int(top), 32, 16)
    assert joined != plain.copy(int(rig.x(156)), int(top), 32, 16)

