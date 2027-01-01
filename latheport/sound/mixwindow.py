"""The multitrack window: tracks of parts on a common ruler, a strip for each track, bus and the master, and the
selected strip's effects below. Everything it changes goes through latheport/sound/session.py, so every change is one
step for Undo and is heard at the next block while it plays."""

from __future__ import annotations

import dataclasses
import math
import shutil
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np
from PySide6.QtCore import QLine, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QShortcut,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import resets, theme
from ..chrome import CaptionButtons, Frameless
from . import bars, model, recorder, resample, saving, speed
from . import rack as fxrack
from . import session as ses
from .jobs import Maker
from .levels import LevelsPanel
from .play import CHUNK, Playback
from .rackpanel import RackPanel
from .window import RULER, ask_save, clock, draw_ruler

LANE = 92  # pixels of a track
HEAD = 244  # pixels of a strip's controls
EDGE = 6  # how near a part's end a press trims it, and how near things snap
TITLE = 16  # the part's name above its waveform; a drag from its corner makes a fade
TOP_DB = 12
LEAD_S = 2.0  # of what comes before plays ahead of a stretch to record
LONG = 48000 * 3600 * 24  # frames: until it is stopped
FILES = "Latheport sessions (*.lpmix)"
SOUNDS = "Sound files (*.wav *.flac *.mp3 *.m4a *.aac *.ogg *.opus *.wma *.aif *.aiff);;Every file (*)"
WAVE, FAINT = "#D9FFFFFF", "#66FFFFFF"  # a part's waveform, and one's that isn't heard: white, see-through
TAKE = "#8C3131"  # what is being recorded
_OPEN: list[MixWindow] = []


def rounded(r: QRectF) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(r, min(5.0, r.width() / 3), 5)
    return path


class Ruler(QWidget):
    """The time above the tracks. The left button takes the marker along, the right one chooses a stretch."""
    placed = Signal()  # the marker was let go

    def __init__(self, lanes: Lanes):
        super().__init__()
        self.lanes = lanes
        self.from_x = 0.0  # where the press was
        self.pull = bars.Pull(lanes, self._time_to)
        self.choose = bars.Pull(lanes, self._choose_to)
        self.setToolTip("Drag to move through time. Drag with the right button to choose a stretch to play or record")
        self.setFixedHeight(RULER)
        lanes.changed.connect(self.update)

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.THEME["surface"]))
        self.lanes.draw_stretch(p, self.height())
        draw_ruler(p, self.width(), theme.THEME, self.lanes.session.rate, self.lanes.start, self.lanes.per)
        if -6 <= (x := self.lanes.x_of(self.lanes.shown_time())) <= self.width() + 6:
            bars.flag(p, x)

    def mousePressEvent(self, e):
        self.from_x = e.position().x()
        if e.button() == Qt.LeftButton:
            self.lanes.held, self.lanes.stretch = True, None
            self._time_to(self.from_x)
        elif e.button() == Qt.RightButton:
            self.first = self.lanes.frame_at(self.from_x)
            self.lanes.held = False

    def _time_to(self, x: float):
        self.lanes.set_cursor(self.lanes.frame_at(x))

    def _choose_to(self, x: float):
        a, b = sorted((self.first, self.lanes.frame_at(x)))
        if a < b:
            self.lanes.stretch = (a, b)
            self.lanes.set_cursor(a)

    def mouseMoveEvent(self, e):
        x = e.position().x()
        if self.lanes.held:
            self.pull.at(x)
        elif e.buttons() & Qt.RightButton and (self.choose.isActive() or abs(x - self.from_x) >= 3):
            self.choose.at(x)

    def mouseReleaseEvent(self, e):
        self.pull.stop()
        self.choose.stop()
        if self.lanes.held:
            self.lanes.held = False
            self.placed.emit()

    def wheelEvent(self, e):
        self.lanes.wheel(e, True)


class Lanes(QWidget):
    """The tracks' parts. Drag a part to move it (also to another track), its ends to trim it, its top corners to
    fade it; with `curves` "volume" or "pan" a click on a track adds a point to that curve, a drag moves one, the
    right button takes it out."""
    changed = Signal()  # the view, the cursor or what is selected
    edited = Signal()  # the session

    def __init__(self, session: ses.Session):
        super().__init__()
        self.session = session
        self.start, self.per = 0.0, 48000 * 60 / 1000
        self.cursor = 0
        self.head: int | None = None
        self.part: int | None = None  # the selected part's id
        self.track: int = 0  # the selected strip's id (0: the master)
        self.curves = ""
        self.stretch: tuple[int, int] | None = None  # frames chosen on the ruler
        self.live: tuple[int, float, float, list, int, int] | None = None  # see show_live
        self.held = False  # the marker of the time is in the hand
        self.away = False  # scrolled elsewhere while it plays: left alone until what plays is in sight again
        self.taller: Callable[[], bool] = lambda: False  # whether there are more tracks than fit
        self._drag: dict | None = None
        self._pictures: dict[tuple, tuple[tuple, QPixmap]] = {}
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    # ---- the view

    def frame_at(self, x: float) -> int:
        return max(0, round(self.start + x * self.per))

    def x_of(self, frame: float) -> float:
        return (frame - self.start) / self.per

    def shown(self) -> float:
        return self.per * max(1, self.width())

    def fit(self):
        self.start = 0.0
        self.per = max(len(self.session) * 1.05, self.session.rate * 10) / max(1, self.width())
        self._moved()

    def zoom(self, factor: float, at_x: float | None = None):
        x = self.width() / 2 if at_x is None else at_x
        pin = self.start + x * self.per
        most = max(len(self.session) * 1.5, self.session.rate * 60) / max(1, self.width())
        self.per = min(max(self.per / factor, 0.25), most)
        self.start = pin - x * self.per
        self._moved()

    def _moved(self):
        self.start = max(0.0, self.start)
        self.update()
        self.changed.emit()

    def look(self, start: float):
        """Shows it from frame `start` on."""
        self.start, self.away = start, True
        self._moved()

    def last(self) -> float:
        return bars.furthest(self.shown(), len(self.session))

    def slide(self, pixels: float):
        to = self.start + pixels * self.per
        self.look(min(to, max(self.last(), self.start)) if pixels > 0 else to)

    def shown_time(self) -> int:
        """Where the marker is: at what plays, or at the cursor."""
        return self.cursor if self.held or self.head is None else self.head

    def wheel(self, e, along: bool = False):
        """Ctrl zooms; Shift, a sideways wheel, `along`, or any wheel while the tracks all fit goes through time."""
        steps = e.angleDelta().y() / 120 or e.angleDelta().x() / 120
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(1.25 ** steps, e.position().x())
        elif along or e.modifiers() & Qt.ShiftModifier or not e.angleDelta().y() or not self.taller():
            self.slide(-steps * self.width() / 8)
        else:
            return False
        return True

    def wheelEvent(self, e):
        if not self.wheel(e):
            e.ignore()  # up and down: the tracks scroll

    def follow(self, frame: int):
        self.head = frame
        x = self.x_of(frame)
        inside = 0 <= x <= self.width()
        self.away = self.away and not inside
        if not inside and not self.away and not self.held:
            self.start = frame - self.shown() * 0.05
            self._moved()
        else:
            self.update()

    def go(self, frame: int):
        """The cursor at `frame`, with it in sight."""
        self.stretch = None
        if not self.start <= frame <= self.start + self.shown():
            self.start = max(0.0, frame - self.shown() * 0.95) if frame else 0.0
        self.set_cursor(frame)

    def set_cursor(self, frame: int):
        self.cursor = frame
        self.update()
        self.changed.emit()

    def show_live(self, track: int, at: float, per: float, columns: list, a: int, b: int):
        """The take being recorded on `track`: lowest and highest of every `per` frames from frame `at` on, of which
        a..b will be kept."""
        self.live = (track, at, per, columns, a, b)
        self.update()

    def draw_stretch(self, p: QPainter, h: int):
        if self.stretch is not None:
            x0, x1 = (self.x_of(f) for f in self.stretch)
            shade = QColor(theme.THEME["accent"])
            shade.setAlphaF(0.18)
            p.fillRect(QRectF(x0, 0, max(x1 - x0, 1), h), shade)

    def _draw_live(self, p: QPainter, row: int):
        _, at, per, columns, a, b = self.live
        first = max(0, math.floor((max(a, self.start) - at) / per))
        last = min(len(columns), math.ceil((min(b, self.start + self.shown()) - at) / per))
        step = max(1, (last - first) // (2 * max(1, self.width())))
        mid, half = row * LANE + TITLE + (LANE - TITLE - 4) / 2, (LANE - TITLE - 4) / 2 - 1
        x0, x1 = max(self.x_of(a), -20.0), min(self.x_of(min(at + last * per, b)), self.width() + 20.0)
        if x1 > x0:
            p.fillPath(rounded(QRectF(x0, row * LANE + 2, x1 - x0, LANE - 4)), QColor(TAKE))
        p.setPen(QPen(QColor(WAVE), max(1.0, per / self.per)))
        lines = []
        for k in range(first, last, step):
            lo, hi = columns[k]
            x = round(self.x_of(at + (k + 0.5) * per))
            lines.append(QLine(x, round(mid - min(hi, 1) * half), x, round(mid - max(lo, -1) * half)))
        p.drawLines(lines)

    def select(self, track: int, part: int | None = None):
        self.track, self.part = track, part
        self.update()
        self.changed.emit()

    def resize_to(self, tracks: int):
        self.setMinimumHeight(max(1, tracks) * LANE)

    # ---- the mouse

    def lane_at(self, y: float) -> ses.Track | None:
        k = int(y // LANE)
        tracks = self.session.state.tracks
        return tracks[k] if 0 <= k < len(tracks) else None

    def hit(self, x: float, y: float) -> tuple[ses.Track | None, ses.Part | None, str]:
        """(track, part, what a press there does: move, start, end, fade_in, fade_out)."""
        t = self.lane_at(y)
        if t is None:
            return None, None, ""
        near = EDGE
        for p in reversed(t.parts):  # the later one is on top
            x0, x1 = self.x_of(p.at), self.x_of(p.end)
            if not x0 - near <= x <= x1 + near:
                continue
            if y % LANE < TITLE and x1 - x0 > 4 * near:
                if abs(x - self.x_of(p.at + p.fade_in)) <= near:
                    return t, p, "fade_in"
                if abs(x - self.x_of(p.end - p.fade_out)) <= near:
                    return t, p, "fade_out"
            if abs(x - x0) <= near:
                return t, p, "start"
            if abs(x - x1) <= near:
                return t, p, "end"
            if x0 <= x <= x1:
                return t, p, "move"
        return t, None, ""

    def snapped(self, frame: int, leave: int | None = None, length: int = 0) -> int:
        """The frame, or where its near neighbour is: a part's end, the cursor or the start. With a `length`, also
        the place that puts the other end there."""
        marks = [0, self.cursor] + [f for t in self.session.state.tracks for p in t.parts if p.id != leave
                                    for f in (p.at, p.end)]
        best, off = frame, EDGE * self.per
        for m in marks:
            for to in (m, m - length) if length else (m,):
                if abs(to - frame) < off and to >= 0:
                    best, off = to, abs(to - frame)
        return best

    def mousePressEvent(self, e):
        x, y = e.position().x(), e.position().y()
        t, p, how = self.hit(x, y)
        if self.curves and t is not None:
            self._curve_press(t, x, y, e.button())
            return
        if e.button() != Qt.LeftButton:
            if p is not None:
                self.select(t.id, p.id)
            return
        if p is None:
            self.select(t.id if t is not None else self.track)
            self.set_cursor(self.frame_at(x))
            return
        self.select(t.id, p.id)
        self._drag = {"how": how, "part": p, "track": t.id, "x": x, "at": p.at, "to": t.id, "frame": None, "moved": False}

    def mouseMoveEvent(self, e):
        x, y = e.position().x(), e.position().y()
        d = self._drag
        if d is None:
            how = "" if self.curves else self.hit(x, y)[2]
            self.setCursor({"start": Qt.SizeHorCursor, "end": Qt.SizeHorCursor, "fade_in": Qt.SizeBDiagCursor,
                            "fade_out": Qt.SizeFDiagCursor}.get(how, Qt.CrossCursor if self.curves else Qt.ArrowCursor))
            return
        if d["how"] == "point":
            self._curve_move(d, x, y)
            return
        if not d["moved"] and abs(x - d["x"]) < 3 and int(y // LANE) == self._row(d["track"]):
            return
        d["moved"] = True
        p = d["part"]
        free = bool(e.modifiers() & Qt.AltModifier)
        if d["how"] == "move":
            at = max(0, round(p.at + (x - d["x"]) * self.per))
            d["at"] = at if free else self.snapped(at, p.id, p.length)
            over = self.lane_at(min(max(y, 0), len(self.session.state.tracks) * LANE - 1))
            d["to"] = over.id if over is not None else d["track"]
        else:
            f = self.frame_at(x)
            d["frame"] = f if free else self.snapped(f, p.id)
        self.update()

    def mouseReleaseEvent(self, e):
        d, self._drag = self._drag, None
        if d is None:
            return
        if d["how"] == "point":
            self.session.settle()
            return
        if not d["moved"]:
            return
        p, f = d["part"], d["frame"]
        if d["how"] == "move":
            self.session.move(p.id, d["at"], d["to"])
            self.track = d["to"]
        elif d["how"] == "start":
            self.session.trim(p.id, min(f, p.end - 1), p.end)
        elif d["how"] == "end":
            self.session.trim(p.id, p.at, max(f, p.at + 1))
        elif d["how"] == "fade_in":
            self.session.change_part(p.id, fade_in=f - p.at)
        else:
            self.session.change_part(p.id, fade_out=p.end - f)
        self.edited.emit()

    def _row(self, tid: int) -> int:
        return next((k for k, t in enumerate(self.session.state.tracks) if t.id == tid), -1)

    # ---- volume and pan curves

    def points(self, t: ses.Track) -> ses.Points:
        return t.pan_curve if self.curves == "pan" else t.volume_curve

    def y_of(self, v: float) -> float:
        """Within a lane, of a value of the curve shown: pan has left at the top."""
        return TITLE + (v + 1) / 2 * (LANE - TITLE - 6) if self.curves == "pan" else self.y_of_db(v)

    def value_at(self, y: float) -> float:
        if self.curves != "pan":
            return self.db_at(y)
        v = round(min(max((y - TITLE) / (LANE - TITLE - 6), 0.0), 1.0) * 2 - 1, 2)
        return 0.0 if abs(v) < 0.05 else v  # the middle is easy to hit

    def said(self, v: float) -> str:
        return said_pan(round(v * 100)) if self.curves == "pan" else f"{v:+.1f} dB"

    def y_of_db(self, db: float) -> float:
        """Within a lane: 12 dB up at its top, silence at its bottom."""
        f = (TOP_DB - db) / (TOP_DB - ses.SILENT_DB)
        return TITLE + min(max(f, 0.0), 1.0) * (LANE - TITLE - 6)

    def db_at(self, y: float) -> float:
        f = (y - TITLE) / (LANE - TITLE - 6)
        return round(TOP_DB - min(max(f, 0.0), 1.0) * (TOP_DB - ses.SILENT_DB), 1)

    def _point_at(self, t: ses.Track, x: float, y: float) -> int | None:
        for k, (f, v) in enumerate(self.points(t)):
            if abs(self.x_of(f) - x) <= EDGE and abs(self.y_of(v) - y) <= EDGE + 2:
                return k
        return None

    def _curve_press(self, t: ses.Track, x: float, y: float, button):
        self.select(t.id)
        y %= LANE
        k = self._point_at(t, x, y)
        points = list(self.points(t))
        if button == Qt.RightButton:
            if k is not None:
                del points[k]
                self._set_curve(t, points, None)
            return
        drag = ("point", t.id, object())
        if k is None:
            f = self.frame_at(x)
            points = [q for q in points if q[0] != f] + [(f, self.value_at(y))]
            points.sort()
            k = points.index((f, self.value_at(y)))
            self._set_curve(t, points, drag)
        self._drag = {"how": "point", "track": t.id, "k": k, "key": drag}

    def _curve_move(self, d: dict, x: float, y: float):
        t = self.session.state.track(d["track"])
        points = list(self.points(t))
        k = d["k"]
        f = self.frame_at(x)
        if k > 0:
            f = max(f, points[k - 1][0] + 1)
        if k + 1 < len(points):
            f = min(f, points[k + 1][0] - 1)
        points[k] = (f, self.value_at(y - self._row(t.id) * LANE))
        self._set_curve(t, points, d["key"])

    def _set_curve(self, t: ses.Track, points: list, drag):
        self.session.change_track(t.id, drag, **{f"{self.curves}_curve": tuple(points)})
        self.edited.emit()

    # ---- painting

    def paintEvent(self, e):
        t = theme.THEME
        p = QPainter(self)
        w = self.width()
        p.fillRect(self.rect(), QColor(t["bg"]))
        st = self.session.state
        used = set()
        d = self._drag if self._drag is not None and self._drag["how"] != "point" and self._drag["moved"] else None
        for k, track in enumerate(st.tracks):
            top = k * LANE
            p.fillRect(0, top + 1, w, LANE - 2, QColor(t["surface"]))
            heard = st.heard(track)
            for i, part in enumerate(track.parts):
                if d is not None and d["part"].id == part.id and d["how"] == "move":
                    continue  # drawn where it is being taken
                self._part(p, part, part.at, top, heard, used, d if d is not None and d["part"].id == part.id else None)
                if i and (over := min(track.parts[i - 1].end, part.end) - part.at) > 0:
                    self._cross(p, part.at, part.at + over, top, t)
            if self.curves:
                self._curve(p, track, top, w, t)
        if d is not None and d["how"] == "move":
            p.setOpacity(0.75)
            self._part(p, d["part"], d["at"], self._row(d["to"]) * LANE, True, used, None)
            p.setOpacity(1)
        self._pictures = {k: v for k, v in self._pictures.items() if k in used}
        if self.live is not None and (row := self._row(self.live[0])) >= 0:
            self._draw_live(p, row)
        h = self.height()
        self.draw_stretch(p, h)
        if not len(self.session):
            p.setPen(QColor(t["muted"]))
            p.drawText(self.rect().adjusted(0, len(st.tracks) * LANE, 0, 0), Qt.AlignCenter,
                       "Drop sound files here, or use Add…\nRecord puts the microphone on a track")
        if self.head is not None and 0 <= (x := self.x_of(self.cursor)) <= w:
            bars.time_line(p, x, 0, h, True)
        if 0 <= (x := self.x_of(self.shown_time())) <= w:
            bars.time_line(p, x, 0, h)

    def _part(self, p: QPainter, part: ses.Part, at: int, top: int, heard: bool, used: set, d: dict | None):
        t = theme.THEME
        a, b = at, at + part.length
        fade_in, fade_out = part.fade_in, part.fade_out
        if d is not None:  # as it will be when the button is let go
            if d["how"] == "start":
                a = min(max(d["frame"], a), b - 1)
            elif d["how"] == "end":
                b = max(min(d["frame"], b), a + 1)
            elif d["how"] == "fade_in":
                fade_in = min(max(d["frame"] - a, 0), part.length)
            else:
                fade_out = min(max(b - d["frame"], 0), part.length)
        x0, x1 = self.x_of(a), self.x_of(b)
        if x1 < 0 or x0 > self.width():
            return
        left, right = max(x0, -2), min(x1, self.width() + 2)
        near = QRectF(max(x0, -20.0) + 0.5, top + 2, 0, LANE - 4)  # a part of hours is wider than a path should be
        near.setRight(max(min(x1, self.width() + 20.0) - 0.5, near.left() + 1))
        shape = rounded(near)
        base = QColor(theme.SOUND)
        if not heard:
            base = QColor.fromHsvF(base.hueF(), base.hsvSaturationF() * 0.25, base.valueF() * 0.8)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillPath(shape, base)
        p.save()
        p.setClipPath(shape, Qt.IntersectClip)
        p.fillRect(QRectF(near.left(), near.top(), near.width(), TITLE - 2), QColor(0, 0, 0, 100))
        self._wave(p, part, at, left, right, top + TITLE, LANE - TITLE - 4, heard, used)
        p.restore()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(t["accent" if part.id == self.part else "surface"]), 2 if part.id == self.part else 1))
        p.drawPath(shape)
        p.setPen(QPen(QColor(255, 255, 255, 190), 1.2))
        low, high = top + LANE - 4, top + TITLE
        if fade_in:
            p.drawLine(QPointF(x0, low), QPointF(self.x_of(a + fade_in), high))
        if fade_out:
            p.drawLine(QPointF(self.x_of(b - fade_out), high), QPointF(x1, low))
        p.setRenderHint(QPainter.Antialiasing, False)
        if right - left > 30:
            f = p.font()
            f.setPointSizeF(7.5)
            p.setFont(f)
            p.setPen(QColor("#FFFFFF"))
            room = QRectF(max(left, 0) + 8, top + 2, right - max(left, 0) - 16, TITLE - 2)
            p.drawText(room, Qt.AlignLeft | Qt.AlignVCenter,
                       p.fontMetrics().elidedText(part.name, Qt.ElideRight, int(max(room.width(), 0))))

    def _wave(self, p: QPainter, part: ses.Part, at: int, left: float, right: float, y: int, h: int, heard: bool,
              used: set):
        """The part's waveform between two places in the window, from a picture kept as long as the view of the sound
        itself stays (a part being moved is only drawn elsewhere)."""
        first = math.floor(left)
        n = math.ceil(right) - first
        if n <= 0:
            return
        s = self.start + first * self.per - at  # the part's frame under the first column
        colour = WAVE if heard else FAINT
        key = (part.id, round(s / self.per * 8), self.per, n, h, part.gain_db, colour, self.devicePixelRatioF())
        used.add(key)
        kept = self._pictures.get(key)
        if kept is None or kept[0] is not part.clips:
            kept = self._pictures[key] = (part.clips, self._draw(part, s, n, h, colour))
        p.drawPixmap(first, y, kept[1])

    def _draw(self, part: ses.Part, s: float, n: int, h: int, colour: str) -> QPixmap:
        ratio = self.devicePixelRatioF()
        made = QPixmap(math.ceil(n * ratio), math.ceil(h * ratio))
        made.setDevicePixelRatio(ratio)
        made.fill(Qt.transparent)
        tl = model.Timeline.of(*ses._kind(part.clips), part.clips)
        # columns before the part's start are left out: view() counts from its first frame
        skip = max(0, math.ceil(-s / self.per))
        if skip >= n:
            return made
        v = tl.view(s + skip * self.per, s + n * self.per, n - skip) * float(ses.gain(part.gain_db))
        lo, hi = v[:, :, 0].min(axis=1), v[:, :, 1].max(axis=1)
        mid, half = h / 2, h / 2 - 1
        top = (mid - np.clip(hi, -1, 1) * half).astype(int).tolist()
        bottom = (mid - np.clip(lo, -1, 1) * half).astype(int).tolist()
        p = QPainter(made)
        p.setPen(QPen(QColor(colour), 1))
        p.drawLines([QLine(x + skip, top[x], x + skip, bottom[x]) for x in np.flatnonzero((lo != 0) | (hi != 0)).tolist()])
        p.end()
        return made

    def _cross(self, p: QPainter, a: int, b: int, top: int, t: dict):
        """Two parts fading into each other."""
        x0, x1 = self.x_of(a), self.x_of(b)
        f = np.linspace(0, np.pi / 2, 17)
        h = LANE - TITLE - 4
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        for level in (np.sin(f), np.cos(f)):
            p.drawPolyline(QPolygonF([QPointF(x0 + (x1 - x0) * k / 16, top + TITLE + h * (1 - v))
                                      for k, v in enumerate(level.tolist())]))
        p.setRenderHint(QPainter.Antialiasing, False)

    def _curve(self, p: QPainter, track: ses.Track, top: int, w: int, t: dict):
        values = self.points(track)
        points = [(self.x_of(f), top + self.y_of(v)) for f, v in values]
        zero = top + self.y_of(0)
        line = [(0.0, points[0][1]), *points, (float(w), points[-1][1])] if points else [(0.0, zero), (float(w), zero)]
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor(t["text"]), 1.5))
        p.drawPolyline(QPolygonF([QPointF(*q) for q in line]))
        p.setBrush(QColor(t["surface"]))
        for x, y in points:
            p.drawEllipse(QPointF(x, y), 4, 4)
        p.setBrush(Qt.NoBrush)
        d = self._drag
        if d is not None and d["how"] == "point" and d["track"] == track.id and d["k"] < len(points):
            x, y = points[d["k"]]
            left = x > w - 70
            p.drawText(QRectF(x - 72 if left else x + 8, y - 8, 64, 16),
                       (Qt.AlignRight if left else Qt.AlignLeft) | Qt.AlignVCenter, self.said(values[d["k"]][1]))
        p.setRenderHint(QPainter.Antialiasing, False)


def said_pan(v: int) -> str:
    return "middle" if v == 0 else f"{abs(v)} {'left' if v < 0 else 'right'}"


class Strip(QWidget):
    """A track's, a bus's or the master's name, volume, pan, mute and solo. `kind` is track, bus or master."""
    picked = Signal(int)

    def __init__(self, win: MixWindow, kind: str, sid: int):
        super().__init__()
        self.win, self.kind, self.sid = win, kind, sid
        self.setObjectName("strip")
        self.setAttribute(Qt.WA_StyledBackground)
        self.setFixedSize(HEAD - 1, LANE if kind == "track" else 66)
        g = QGridLayout(self)
        g.setContentsMargins(16, 8, 14, 7)
        g.setHorizontalSpacing(5)
        g.setVerticalSpacing(2)
        self.name = QLineEdit()
        self.name.setObjectName("name")
        self.name.setAccessibleName("Name")
        self.name.setTextMargins(-2, 0, 0, 0)  # in line with the words under it
        self.name.setReadOnly(kind == "master")
        self.name.editingFinished.connect(self._renamed)
        g.addWidget(self.name, 0, 0, 1, 2)
        self.mute = self._button("M", "Mute", g, 2) if kind != "master" else None
        self.solo = self._button("S", "Solo: only the tracks with this on are heard", g, 3) if kind == "track" else None
        self.more = QToolButton()
        self.more.setObjectName("tiny")
        self.more.setText("…")
        self.more.setToolTip("Rack, bus, remove")
        self.more.setAccessibleName("Rack, bus, remove")
        self.more.clicked.connect(lambda: win.strip_menu(self).popup(self.more.mapToGlobal(self.more.rect().bottomLeft())))
        g.addWidget(self.more, 0, 4)
        self.volume, self.volume_said = self._slider("Volume", -600, TOP_DB * 10, g, 1)
        self.pan, self.pan_said = self._slider("Pan", -100, 100, g, 2) if kind == "track" else (None, None)
        g.setColumnStretch(1, 1)

    def _button(self, text: str, tip: str, g: QGridLayout, col: int) -> QToolButton:
        b = QToolButton()
        b.setObjectName("tiny")
        b.setText(text)
        b.setToolTip(tip)
        b.setAccessibleName(tip.split(":")[0])
        b.setCheckable(True)
        b.clicked.connect(lambda on: self._change(None, **{"mute" if text == "M" else "solo": on}))
        g.addWidget(b, 0, col)
        return b

    def _slider(self, name: str, lo: int, hi: int, g: QGridLayout, row: int) -> tuple[QSlider, QLabel]:
        g.addWidget(QLabel(name), row, 0)
        s = QSlider(Qt.Horizontal)
        s.setRange(lo, hi)
        s.setPageStep(10)
        s.setAccessibleName(name)
        s.setToolTip(f"{name} (right-click: back to the middle)" if name == "Pan" else f"{name} (right-click: back to 0 dB)")
        s.valueChanged.connect(lambda _v: self._slid(s))
        s.sliderReleased.connect(self.win.session.settle)
        s.mouseDoubleClickEvent = lambda _e: s.setValue(0)
        resets.on(s, 0, words="the middle" if name == "Pan" else "0 dB")
        g.addWidget(s, row, 1, 1, 2)
        said = QLabel("")
        said.setObjectName("said")
        said.setAlignment(Qt.AlignRight)
        said.setMinimumWidth(50)
        g.addWidget(said, row, 3, 1, 2)
        return s, said

    def _slid(self, s: QSlider):
        key = (self.kind, self.sid, s is self.volume) if s.isSliderDown() else None
        if s is self.volume:
            self._change(key, volume_db=s.value() / 10)
        else:
            self._change(key, pan=s.value() / 100)

    def _renamed(self):
        if self.name.text().strip() and self.name.text() != self.name.property("was"):
            self._change(None, name=self.name.text().strip())

    def _change(self, drag, **changes):
        self.picked.emit(self.sid)
        s = self.win.session
        if self.kind == "track":
            s.change_track(self.sid, drag, **changes)
        elif self.kind == "bus":
            s.change_bus(self.sid, drag, **changes)
        else:
            s.change_master(drag, **{"master_db" if k == "volume_db" else k: v for k, v in changes.items()})
        self.win.edited()

    def mousePressEvent(self, e):
        self.picked.emit(self.sid)

    def contextMenuEvent(self, e):
        self.win.strip_menu(self).popup(e.globalPos())

    def show_state(self, st: ses.State, chosen: int):
        x = st.track(self.sid) if self.kind == "track" else st.bus(self.sid) if self.kind == "bus" else None
        name = x.name if x is not None else "Master"
        if not self.name.hasFocus() or self.name.property("was") != name:
            self.name.setText(name)
        self.name.setProperty("was", name)
        db = x.volume_db if x is not None else st.master_db
        self._put(self.volume, round(db * 10))
        self.volume_said.setText("off" if db <= ses.SILENT_DB else f"{db:+.1f} dB" if db else "0 dB")
        if self.pan is not None:
            self._put(self.pan, round(x.pan * 100))
            self.pan_said.setText(said_pan(round(x.pan * 100)))
        for b, on in ((self.mute, x is not None and x.mute), (self.solo, self.kind == "track" and x.solo)):
            if b is not None:
                b.setChecked(on)
        rack = x.rack if x is not None else st.master_rack
        self.more.setText("fx" if fxrack.active(rack) else "…")
        theme.restyle(self, chosen=self.sid == chosen)

    @staticmethod
    def _put(s: QSlider, value: int):
        if not s.isSliderDown():
            s.blockSignals(True)
            s.setValue(value)
            s.blockSignals(False)


def said_lost(take: str, lost: list[tuple[int, int]], rate: int) -> str:
    """What a take lacks, from the (first, end) frames of the silence in it."""
    s = sum(b - a for a, b in lost) / rate
    how = f"{s:.1f}" if s >= 0.095 else f"{s:.2f}"
    at = clock(lost[0][0] / rate)
    where = f"at {at}" if len(lost) == 1 else f"in {len(lost)} places, the first at {at},"
    return f"{take} lost {how} s of sound {where} while the PC was busy"


class MixWindow(Frameless, QWidget):
    def __init__(self, path: str | None = None):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Multitrack - Latheport")
        self.resize(1200, 720)
        self.setMinimumHeight(420)
        self.setAcceptDrops(True)
        self.scratch = Path(tempfile.mkdtemp(prefix="latheport-sound-"))
        self.session = ses.Session(48000)
        self.path: Path | None = None
        self.saved = self.session.state
        self.note = ""
        self.ask_close = self._ask_close  # "save", "discard" or "cancel"
        self.recorder: recorder.Recorder | None = None
        self.make_mic = recorder.reelport_mic
        self.mic_id: str | None = None  # None: Windows' default microphone
        self._take: tuple[int, int, int | None] = (0, 0, None)  # the recording's track, first frame and end
        self._hole: tuple[ses.State, ses.State] | None = None  # a state and the same without what is being replaced
        self._job: Maker | None = None
        self.playback = Playback()
        self._tick = QTimer(self)
        self._tick.setInterval(30)
        self._tick.timeout.connect(self._follow)
        self.strips: dict[int, Strip] = {}
        self._takes = 0
        self._placing = False  # a take is on its way to its track
        self._shown_rack: tuple | None = None  # (strip, rack) in the effects panel
        self._build()
        self.frameless(self.header, self.caption)
        self.set_dark(theme.is_dark())
        _OPEN.append(self)
        self.destroyed.connect(lambda *_: _OPEN.remove(self) if self in _OPEN else None)
        if QGuiApplication.instance() is not None:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_theme)
        self.lanes.fit()
        self.edited()
        if path:
            self.open(path)

    # ---------------------------------------------------------------- building

    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.header = QWidget()
        self.header.setObjectName("header")
        self.header.setAttribute(Qt.WA_StyledBackground)
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 6, 4)
        bar.setSpacing(2)
        self.file_button = bars.tool(bar, "File ▾", "Open, save, mix down", lambda: self.file_menu().popup(
            self.file_button.mapToGlobal(self.file_button.rect().bottomLeft())))
        bars.divider(bar)
        self.undo_button = bars.tool(bar, "Undo", "Undo (Ctrl+Z)", self.undo)
        self.redo_button = bars.tool(bar, "Redo", "Redo (Ctrl+Y)", self.redo)
        self.title = QLabel("")
        self.title.setObjectName("title")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title.setAlignment(Qt.AlignCenter)
        bar.addWidget(self.title, 1)
        self.caption = CaptionButtons(theme.THEME)
        self.caption.closing.connect(self.close)
        bar.addWidget(self.caption)
        root.addWidget(self.header)

        self.tools, bar = bars.row()
        self.start_button = bars.tool(bar, "", "To the start (Home)", lambda: self.go(0), sign="start")
        self.play_button = bars.tool(bar, "Play", "Play from the cursor (Space)", self.play, sign="play")
        self.end_button = bars.tool(bar, "", "To the end (End)", lambda: self.go(len(self.session)), sign="end")
        self.record_button = bars.tool(bar, "Record", "", self.record, sign="record")
        self.mic_menu = QMenu(self)
        self.mic_menu.aboutToShow.connect(self._fill_mics)
        self.record_button.setMenu(self.mic_menu)
        self.record_button.setPopupMode(QToolButton.MenuButtonPopup)
        self.record_button.setToolTip("Record on the selected track from the cursor (R). With a stretch chosen on the "
                                      "ruler, only that is recorded, after 2 s of what comes before it")
        bars.divider(bar)
        self.time, self.length = bars.times(bar)
        bars.divider(bar)
        self.add_button = bars.tool(bar, "Add…", "Put sound files on tracks, at the cursor (Ctrl+I)", self.choose_sounds)
        self.split_button = bars.tool(bar, "Split", "Cut the selected part in two at the cursor (S)", self.split)
        self.curves_button = bars.tool(bar, "Curves ▾", "Draw each track's volume (V) or pan (P) over time", lambda: None, True)
        self.curves_button.setPopupMode(QToolButton.InstantPopup)
        kinds = QMenu(self.curves_button)
        self.curve_actions = {k: kinds.addAction(f"{text}\t{key}", lambda k=k: self.toggle_curves(k))
                              for k, text, key in (("volume", "Volume over time", "V"), ("pan", "Pan over time", "P"))}
        for a in self.curve_actions.values():
            a.setCheckable(True)
        self.curves_button.setMenu(kinds)
        bars.divider(bar)
        self.rack_button = bars.tool(bar, "Rack", "The selected track's, bus's or master's equaliser, compressor and limiter", self.toggle_rack, True)
        self.levels_button = bars.tool(bar, "Levels", "The mix's level while it plays (L)", self.toggle_levels, True)
        bar.addStretch(1)
        bars.divider(bar)
        bars.tool(bar, "−", "Zoom out (Ctrl+wheel, or -)", lambda: self.lanes.zoom(0.5))
        bars.tool(bar, "+", "Zoom in (Ctrl+wheel, or +)", lambda: self.lanes.zoom(2))
        bars.tool(bar, "Whole", "See all of it (0)", lambda: self.lanes.fit())
        root.addWidget(self.tools)

        self.lanes = Lanes(self.session)
        self.lanes.changed.connect(self._refresh)
        self.lanes.edited.connect(self.edited)
        self.lanes.setContextMenuPolicy(Qt.CustomContextMenu)
        self.lanes.customContextMenuRequested.connect(self._lane_menu)
        left = QWidget()
        left.setObjectName("heads")
        left.setAttribute(Qt.WA_StyledBackground)
        left.setFixedWidth(HEAD)
        self.heads = QVBoxLayout(left)
        self.heads.setContentsMargins(0, 0, 0, 0)
        self.heads.setSpacing(0)
        self.add_track_button = QPushButton("Add a track")
        self.add_track_button.setObjectName("flat")
        self.add_track_button.setFixedWidth(HEAD - 1)
        self.add_track_button.clicked.connect(self.add_track)
        both = QWidget()
        both.setObjectName("tracks")
        row = QHBoxLayout(both)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(left)
        row.addWidget(self.lanes, 1)
        self.scroll = QScrollArea()
        self.scroll.setObjectName("scroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(both)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(0)
        corner = QWidget()
        corner.setObjectName("corner")
        corner.setAttribute(Qt.WA_StyledBackground)
        corner.setFixedSize(HEAD, RULER)
        top.addWidget(corner)
        self.ruler = Ruler(self.lanes)
        self.ruler.placed.connect(self._placed)
        top.addWidget(self.ruler, 1)
        middle = QVBoxLayout()
        middle.setSpacing(0)
        middle.addLayout(top)
        middle.addWidget(self.scroll, 1)
        self.lanes.taller = lambda: self.scroll.verticalScrollBar().maximum() > 0
        self.along = bars.Along()
        self.along.slid.connect(self.lanes.look)
        under = QHBoxLayout()
        under.setSpacing(0)
        beside = QWidget()
        beside.setObjectName("beside")
        beside.setAttribute(Qt.WA_StyledBackground)
        beside.setFixedWidth(HEAD)
        under.addWidget(beside)
        under.addWidget(self.along, 1)
        middle.addLayout(under)
        foot = QWidget()  # the buses and the master: always in sight
        foot.setObjectName("foot")
        foot.setAttribute(Qt.WA_StyledBackground)
        self.foot = QHBoxLayout(foot)
        self.foot.setContentsMargins(0, 3, 0, 3)
        self.foot.setSpacing(0)
        self.foot.addStretch(1)
        middle.addWidget(foot)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addLayout(middle, 1)
        self.levels = LevelsPanel()
        self.levels.hide()
        self.levels.measure.connect(self.measure)
        body.addWidget(self.levels)
        root.addLayout(body, 1)
        self.rack_panel = RackPanel()
        self.rack_panel.apply_button.hide()
        self.rack_panel.hide()
        self.rack_panel.changed.connect(self._rack_changed)
        root.addWidget(self.rack_panel)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setAttribute(Qt.WA_StyledBackground)
        self.status.setContentsMargins(14, 4, 14, 6)
        root.addWidget(self.status)
        for keys, slot in ((QKeySequence.Open, self.choose_file), (QKeySequence("Ctrl+I"), self.choose_sounds),
                           (QKeySequence(Qt.Key_Space), self.play), (QKeySequence.Save, self.save),
                           (QKeySequence("Ctrl+M"), self.choose_mix),
                           (QKeySequence.SaveAs, self.choose_save), (QKeySequence("R"), self.record),
                           (QKeySequence(Qt.Key_Escape), self.clear_stretch), (QKeySequence.Undo, self.undo),
                           (QKeySequence("Ctrl+Y"), self.redo), (QKeySequence("S"), self.split),
                           (QKeySequence.Delete, self.delete), (QKeySequence(Qt.Key_Home), lambda: self.go(0)),
                           (QKeySequence(Qt.Key_End), lambda: self.go(len(self.session))), (QKeySequence("V"), self.toggle_curves),
                           (QKeySequence("P"), lambda: self.toggle_curves("pan")),
                           (QKeySequence("L"), self.toggle_levels), (QKeySequence("+"), lambda: self.lanes.zoom(2)),
                           (QKeySequence("-"), lambda: self.lanes.zoom(0.5)), (QKeySequence("0"), self.lanes.fit)):
            QShortcut(keys, self, slot)

    def set_dark(self, dark: bool):
        t = theme.palette(dark)
        theme.THEME.update(t)
        self.setStyleSheet(
            f"MixWindow, QWidget#header, QWidget#tracks, QWidget#heads {{ background: {t['bg']}; }}"
            f" QScrollArea#scroll {{ border: none; background: {t['bg']}; }}"
            f" QWidget#corner {{ background: {t['bg']}; border-right: 1px solid {t['border']}; border-bottom: 1px solid {t['border']}; }}"
            f" QWidget#heads, QWidget#beside {{ border-right: 1px solid {t['border']}; }}"
            f" QWidget#foot {{ background: {t['bg']}; border-top: 1px solid {t['border']}; }}" + bars.style_for(t) +
            f" QToolButton#tool[popupMode=\"1\"] {{ padding-right: 18px; }}"
            f" QToolButton#tool::menu-button {{ border: none; width: 16px; }}"
            f" QWidget#strip {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 6px;"
            f" margin: 2px 6px; }}"
            f" QWidget#strip[chosen=\"true\"] {{ background: {t['accent_soft']}; border-color: {t['accent']}; }}"
            f" QWidget#strip QLabel {{ color: {t['muted']}; font-size: 8pt; background: transparent; }}"
            f" QWidget#strip QSlider {{ background: transparent; max-height: 16px; }}"
            f" QLineEdit#name {{ background: transparent; border: none; color: {t['text']}; font-weight: 600;"
            f" font-size: 9.5pt; padding: 0; }}"
            f" QToolButton#tiny {{ color: {t['muted']}; background: {t['bg']}; border: 1px solid {t['border']};"
            f" border-radius: 4px; font-size: 8pt; min-width: 18px; padding: 1px 2px; }}"
            f" QToolButton#tiny:checked {{ color: {t['accent_text']}; background: {t['accent']}; }}"
            f" QPushButton#flat {{ color: {t['text']}; background: transparent; border: 1px solid {t['border']};"
            f" border-radius: 6px; margin: 4px 6px; padding: 5px; min-height: 0; font-size: 9pt; }}"
            f" QPushButton#flat:hover {{ background: {t['accent_soft']}; }}"
            + self.rack_panel.style_for(t) + self.levels.style_for(t))
        bars.draw_all(self)
        bars.steady(self.play_button, "Play", "Stop")
        bars.steady(self.record_button, "Record", "Stop")
        for w in (self.rack_panel, self.levels.bars, self.caption, self.lanes, self.ruler):
            w.update()

    def _follow_theme(self, *_args):
        self.set_dark(theme.is_dark())

    # ---------------------------------------------------------------- what the session holds now

    def apart(self):
        """The next change is a step of its own."""
        self.session.settle()

    def edited(self):
        """After any change of the session."""
        self.note = ""
        st = self.session.state
        want = [("track", t.id) for t in st.tracks] + [("bus", b.id) for b in st.buses] + [("master", 0)]
        if [(s.kind, s.sid) for s in self.strips.values()] != want:
            self._lay_strips(want)
        self.lanes.resize_to(len(st.tracks))
        if self.lanes.part is not None and self.session.find(self.lanes.part) is None:
            self.lanes.part = None
        if self.lanes.track not in self.strips:
            self.lanes.track = 0
        self.lanes.update()
        self._refresh()

    def _lay_strips(self, want: list[tuple[str, int]]):
        old, self.strips = self.strips, {}
        for lay in (self.heads, self.foot):
            while lay.count():
                lay.takeAt(0)
        for kind, sid in want:
            s = old.pop(sid, None)
            if s is None:
                s = Strip(self, kind, sid)
                s.picked.connect(self.pick)
            self.strips[sid] = s
            (self.heads if kind == "track" else self.foot).addWidget(s)
        for s in old.values():
            s.hide()
            s.deleteLater()
        self.heads.addWidget(self.add_track_button)
        self.heads.addStretch(1)
        self.foot.addStretch(1)

    def pick(self, sid: int):
        if sid != self.lanes.track:
            self.lanes.select(sid)

    def _busy(self) -> bool:
        return self._job is not None and self._job.isRunning()

    def _target(self) -> tuple[str, fxrack.Rack]:
        """(name, rack) of the selected strip."""
        st, sid = self.session.state, self.lanes.track
        x = st.track(sid) or st.bus(sid)
        return (x.name, x.rack) if x is not None else ("Master", st.master_rack)

    def _refresh(self):
        st, busy = self.session.state, self._busy()
        for s in self.strips.values():
            s.show_state(st, self.lanes.track)
        name, rack = self._target()
        if self.rack_panel.isVisible() and self._shown_rack != (self.lanes.track, rack):  # never while it is used
            self.rack_panel.load(rack, self.session.rate)
            self._shown_rack = (self.lanes.track, rack)
        has = len(st) > 0
        recording = self.recorder is not None
        self.play_button.setEnabled((has or recording) and not busy)
        self.record_button.setEnabled(not busy)
        for b in (self.start_button, self.end_button):
            b.setEnabled(not recording)
        self.add_button.setEnabled(not busy and not recording)
        self.levels.measure_button.setEnabled(has and not busy and not recording)
        self.levels.still((st, None, ()))
        self.undo_button.setEnabled(self.session.can_undo())
        self.redo_button.setEnabled(self.session.can_redo())
        found = self.session.find(self.lanes.part) if self.lanes.part is not None else None
        self.split_button.setEnabled(found is not None and found[1].at < self.lanes.cursor < found[1].end)
        self.title.setText((self.path.stem if self.path else "New session") + (" •" if st != self.saved else ""))
        r = self.session.rate
        self.time.setText(clock((self.lanes.cursor if self.lanes.head is None else self.lanes.head) / r, fine=True))
        self.length.setText(clock(len(st) / r))
        self.along.show_view(self.lanes.start, self.lanes.shown(), self.lanes.last())
        if busy:
            return
        text = f"{clock(len(st) / r)} long · {r} Hz · {len(st.tracks)} track{'s' if len(st.tracks) != 1 else ''}"
        text += f" · cursor {clock(self.lanes.cursor / r, fine=True)}"
        if self.recorder is not None:
            top = 20 * math.log10(max(self.recorder.top, 1e-5))
            text = f"recording {clock((self.lanes.head or 0) / r, fine=True)} · loudest {top:.1f} dB"
            if self.lanes.head is not None and self.lanes.head < self._take[1]:
                text = f"recording starts at {clock(self._take[1] / r, fine=True)}"
        elif self.lanes.head is not None:
            text += f" · playing {clock(self.lanes.head / r, fine=True)}"
        if found is not None:
            p = found[1]
            text += f" · {p.name or 'part'} {clock(p.at / r, fine=True)} to {clock(p.end / r, fine=True)}"
        if self.rack_panel.isVisible():
            text += f" · effects on {name}"
        self.status.setText(f"{self.note} · {text}" if self.note else text)

    def say(self, text: str):
        self.note = text
        self._refresh()

    def _start(self, make, done, doing: str, failed: str):
        """Runs make(progress) off the window's thread, then done(what it made) here."""
        job = Maker(make)
        job.progress.connect(lambda f: self.status.setText(f"{doing} {f:.0%}"))
        job.made.connect(done)
        job.failed.connect(lambda e: setattr(self, "note", f"{failed}: {e}"))
        job.finished.connect(self._job_done)
        self._job = job
        job.start()
        self._refresh()

    def _job_done(self):
        self._job, self._placing = None, False
        self._refresh()

    # ---------------------------------------------------------------- files

    def choose_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open a session", "", FILES)
        if f:
            self.open(f)

    def file_menu(self) -> QMenu:
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        free, has = not self._busy() and self.recorder is None, len(self.session) > 0
        for text, slot, on in (("Open…\tCtrl+O", self.choose_file, free), ("Save\tCtrl+S", self.save, free),
                               ("Save as…\tCtrl+Shift+S", self.choose_save, free),
                               ("Mix down…\tCtrl+M", self.choose_mix, free and has)):
            m.addAction(text, slot).setEnabled(on)
        return m

    def open(self, path: str):
        if self._busy() or self.recorder is not None or not self._may_leave():
            return
        self.stop()
        self._start(lambda progress: ses.load(Path(path), self.scratch, progress), lambda s: self._opened(Path(path), s),
                    f"Opening {Path(path).name}…", f"Can't open {Path(path).name}")

    def _opened(self, path: Path, session: ses.Session):
        self.session = self.lanes.session = session
        self.path, self.saved = path, session.state
        self.lanes.cursor, self.lanes.part, self.lanes.track = 0, None, 0
        self.edited()
        self.lanes.fit()

    def save(self) -> bool:
        return self.choose_save() if self.path is None else self.save_to(self.path)

    def choose_save(self) -> bool:
        f, _ = QFileDialog.getSaveFileName(self, "Save the session", str(self.path or "Mix.lpmix"), FILES)
        return bool(f) and self.save_to(Path(f))

    def save_to(self, path: Path) -> bool:
        if self._busy():
            return False
        try:
            ses.save(self.session, path, self.scratch)
        except (OSError, ValueError) as e:
            self.say(f"Can't save: {e}")
            return False
        self.path, self.saved = path, self.session.state
        self.say(f"Saved {path.name}")
        return True

    def choose_sounds(self):
        files, _ = QFileDialog.getOpenFileNames(self, "Add sound files", "", SOUNDS)
        if files:
            self.add_sounds(files)

    def add_sounds(self, files: list[str], at: int | None = None, tid: int | None = None):
        """Each file on a track of its own (one file: on `tid`, or the selected track when nothing is in its way),
        from frame `at` or the cursor. An empty session takes the first file's rate."""
        if self._busy() or self.recorder is not None:
            return
        at = self.lanes.cursor if at is None else at
        rate = self.session.rate if len(self.session) else None

        def make(progress):
            out, to = [], rate
            for k, f in enumerate(files):
                src = model.open_source(f, self.scratch)
                to = to or src.rate
                was = src.rate
                if was != to and src.channels <= 2:
                    src = resample.convert(model.Timeline(src), to, self.scratch,
                                           lambda p, k=k: progress((k + p) / len(files)))
                out.append((Path(f).stem, src, was))
                progress((k + 1) / len(files))
            return out
        self._start(make, lambda got: self._added(got, at, tid), "Opening…", "Can't add that")

    def _added(self, got: list[tuple[str, model.Source, int]], at: int, tid: int | None):
        """`got`: each file's name, its sound at the session's rate, and the rate it had."""
        s = self.session
        if not len(s) and got:
            s.rate = got[0][1].rate
        said = []
        first = not len(s)
        for name, src, was in got:
            t = s.state.track(tid if tid is not None else self.lanes.track) if len(got) == 1 else None
            if t is None or tid is None and any(p.at < at + len(src) and p.end > at for p in t.parts):
                t = next((x for x in s.state.tracks if not x.parts), None)
            if src.channels > 2:
                said.append(f"{name} has {src.channels} channels, a track takes one or two")
                continue
            if was != s.rate:
                said.append(f"{name} converted from {was} to {s.rate} Hz")
            if t is None:
                t = s.add_track(name)
            p = s.place(t.id, at, src.whole(), name)
            self.lanes.track, self.lanes.part = t.id, p.id
        self.edited()
        if first:
            self.lanes.fit()
        self.say("; ".join(said))

    def choose_mix(self):
        if not len(self.session) or self._busy() or self.recorder is not None:
            return
        start = str(self.path.with_suffix(".wav")) if self.path else "Mix.wav"
        first = saving.kind_of(start, bits=24).filter
        f, chosen = QFileDialog.getSaveFileName(self, "Write the mix as", start, saving.FILTERS, first)
        if f:
            self.mix_to(saving.named(f, chosen), chosen=chosen)

    def mix_to(self, out: str, bits: int = 24, chosen: str = ""):
        """Writes the mix as a file of the kind `chosen` in the dialog, else as its name ends."""
        if self._busy() or not len(self.session):
            return
        if any(Path(out).exists() and c.source.path.exists() and Path(out).samefile(c.source.path)
               for t in self.session.state.tracks for p in t.parts for c in p.clips):
            self.say("Choose another name: that file is used in the session")
            return
        try:
            kind = saving.kind_of(out, chosen, bits)
        except ValueError as e:
            self.say(f"Can't write the mix: {e}")
            return
        self.stop()
        st, rate = self.session.state, self.session.rate

        def make(progress):
            src = ses.mixdown(st, rate, self.scratch, progress=lambda f: progress(f * 0.9))
            over = float(max(-src.fine[:, :, 0].min(), src.fine[:, :, 1].max())) if len(src) else 0.0
            saving.write(model.Timeline(src), out, kind, self.scratch, progress=lambda f: progress(0.9 + f * 0.1))
            return over if kind.bits != -32 else 0.0
        self._start(make, lambda top: self._mixed(Path(out).name, top), "Mixing…", "Can't write the mix")

    def _mixed(self, name: str, top: float):
        self.note = f"Wrote {name}"
        if top > 1:
            self.note += f"; it goes {20 * math.log10(top):.1f} dB over full scale and is clipped there: turn the Master down"

    def _may_leave(self) -> bool:
        if self.session.state == self.saved or not len(self.session) and self.path is None:
            return True
        answer = self.ask_close()
        return answer == "discard" or answer == "save" and self.save()

    def _ask_close(self) -> str:
        return ask_save(self, "Save the changes to this session?")

    # ---------------------------------------------------------------- editing

    def add_track(self):
        t = self.session.add_track()
        self.lanes.track, self.lanes.part = t.id, None
        self.edited()

    def undo(self):
        self.session.undo()
        self.edited()

    def redo(self):
        self.session.redo()
        self.edited()

    def split(self):
        if self.lanes.part is not None:
            self.session.split(self.lanes.part, self.lanes.cursor)
            self.edited()

    def delete(self):
        if self.lanes.part is not None:
            self.session.remove(self.lanes.part)
            self.edited()

    def toggle_curves(self, kind: str = "volume"):
        """Shows and edits that curve on every track, or stops when it already does."""
        self.lanes.curves = "" if self.lanes.curves == kind else kind
        self.curves_button.setChecked(bool(self.lanes.curves))
        for k, a in self.curve_actions.items():
            a.setChecked(k == self.lanes.curves)
        self.lanes.update()

    def toggle_rack(self):
        self.rack_panel.setVisible(not self.rack_panel.isVisible())
        self.rack_button.setChecked(self.rack_panel.isVisible())
        self._refresh()

    def toggle_levels(self):
        self.levels.setVisible(not self.levels.isVisible())
        self.levels_button.setChecked(self.levels.isVisible())

    def _rack_changed(self, rack: tuple):
        sid, st = self.lanes.track, self.session.state
        key = ("rack", sid)  # a run of changes to one rack is one step, until something else is done
        self._shown_rack = (sid, rack)
        if st.track(sid) is not None:
            self.session.change_track(sid, key, rack=rack)
        elif st.bus(sid) is not None:
            self.session.change_bus(sid, key, rack=rack)
        else:
            self.session.change_master(key, master_rack=rack)
        self.edited()

    def strip_menu(self, strip: Strip) -> QMenu:
        self.pick(strip.sid)
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        m.addAction("Rack…", lambda: self.rack_panel.isVisible() or self.toggle_rack())
        if strip.kind == "track":
            t = self.session.state.track(strip.sid)
            to = m.addMenu("Goes to")
            for b in ((0, "Master"), *((b.id, b.name) for b in self.session.state.buses)):
                a = to.addAction(b[1], lambda bid=b[0]: self.to_bus(strip.sid, bid))
                a.setCheckable(True)
                a.setChecked(t.bus == b[0])
            to.addSeparator()
            to.addAction("A new bus", lambda: self.to_bus(strip.sid, None))
            m.addSeparator()
            m.addAction("Remove the track", lambda: (self.session.remove_track(strip.sid), self.edited()))
        elif strip.kind == "bus":
            m.addSeparator()
            m.addAction("Remove the bus", lambda: (self.session.remove_bus(strip.sid), self.edited()))
        return m

    def to_bus(self, tid: int, bid: int | None):
        """Sends a track to a bus (0: the master, None: a new one)."""
        key = object()  # the new bus and the track going to it: one step
        if bid is None:
            bid = self.session.add_bus(drag=key).id
        self.session.change_track(tid, key, bus=bid)
        self.session.settle()
        self.edited()

    def _lane_menu(self, at):
        if self.lanes.curves or self.lanes.part is None:
            return
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        m.addAction("Split at the cursor\tS", self.split).setEnabled(self.split_button.isEnabled())
        m.addAction("3 dB louder", lambda: self._gain(3))
        m.addAction("3 dB quieter", lambda: self._gain(-3))
        m.addAction("Speed and pitch…", self.ask_speed).setEnabled(not self._busy() and self.recorder is None)
        m.addSeparator()
        m.addAction("Take it out\tDel", self.delete)
        m.popup(self.lanes.mapToGlobal(at))

    def _gain(self, db: float):
        _, p = self.session.find(self.lanes.part)
        self.session.change_part(p.id, gain_db=p.gain_db + db)
        self.edited()

    def ask_speed(self):
        """Asks how fast and how high the chosen part shall be, with a way to listen first."""
        if self.lanes.part is None or self._busy() or self.recorder is not None:
            return
        self.stop()
        _, p = self.session.find(self.lanes.part)
        tl = model.Timeline.of(self.session.rate, p.clips[0].source.channels, p.clips)
        self.speed_box = speed.SpeedBox(self, tl, 0, p.length, self.scratch, self.playback)
        self.speed_box.accepted_with.connect(lambda *how: self.change_speed(p.id, tl, *how))
        self.speed_box.open()

    def change_speed(self, pid: int, tl: model.Timeline, how: float, semitones: float = 0.0, keep: bool = True, voice: bool | None = None):
        """The part at another speed, pitch or both (see speed.change), from where it starts."""
        def done(made):
            found = self.session.find(pid)
            if found is None or found[1].clips != tl.clips:
                self.note = "The part changed meanwhile: nothing done"
                return
            self.session.remake(pid, made[2].whole())
            self.edited()
        self._start(lambda progress: speed.change(tl, 0, len(tl), how, semitones, self.scratch, progress, keep, voice), done,
                    "Changing the part…", "Can't do that")

    # ---------------------------------------------------------------- playing

    def _placed(self):
        """The marker was let go: what plays goes on from there."""
        if self.playback.playing:
            self.go(self.lanes.cursor)

    def go(self, frame: int):
        """The cursor to `frame`. What plays goes on from there; a recording isn't moved."""
        if self.recorder is not None:
            return
        playing = self.playback.playing
        if playing:
            self.stop()
        self.lanes.go(frame)
        if playing and frame < len(self.session):
            self.play()

    def clear_stretch(self):
        self.lanes.stretch = None
        self.lanes.set_cursor(self.lanes.cursor)

    def _heard(self) -> ses.State:
        """The session as it plays: without what a recording is replacing."""
        st = self.session.state
        if self.recorder is None:
            return st
        if self._hole is None or self._hole[0] is not st:
            tid, a, b = self._take
            tracks = tuple(dataclasses.replace(t, parts=ses.without(t.parts, a, b or LONG))
                           if t.id == tid else t for t in st.tracks)
            self._hole = (st, dataclasses.replace(st, tracks=tracks))
        return self._hole[1]

    def _chunks(self, start: int, end: int) -> Iterator[np.ndarray]:
        m = ses.Mixer(self._heard, self.session.rate)
        try:
            for i in range(start, end, CHUNK):
                yield m.frames(i, min(i + CHUNK, end))
        finally:
            m.close()

    def play(self):
        if self.playback.playing:
            self.stop()
            return
        n = len(self.session)
        if not n or self._busy():
            return
        start, end = self.lanes.stretch or (self.lanes.cursor, n)
        self._play(*((start, min(end, n)) if start < n else (0, n)))

    def _play(self, start: int, end: int) -> bool:
        try:
            self.playback.play_chunks(self._chunks(start, end), self.session.rate, 2, start, end)
        except Exception as e:  # noqa: BLE001 - no sound output: said in the window
            self.say(f"Can't play: {e}")
            return False
        self.levels.start(self.session.rate, 2)
        self.lanes.head, self.lanes.away = start, False
        bars.turn(self.play_button, "Stop", "stop")
        self._tick.start()
        self._refresh()
        return True

    def stop(self):
        """Ends playing, and a recording with it."""
        self._tick.stop()
        rec, self.recorder = self.recorder, None
        if rec is not None:
            rec.stop()
        self.playback.stop()
        self.lanes.head = self.lanes.live = None
        self._hole = None
        bars.turn(self.play_button, "Play", "play")
        bars.turn(self.record_button, "Record", "record")
        self.lanes.update()
        self._refresh()
        if rec is not None:
            rate, self._placing = self.session.rate, True
            self._start(lambda progress: rec.finish(rate, progress), lambda got: self._taken(rec, *got),
                        "Placing the recording…", "Can't keep the recording")

    def _follow(self):
        ended = self.playback.ended
        self.levels.hear(self.playback.heard())
        rec = self.recorder
        if ended or rec is not None and rec.error:
            self.stop()
            return
        if rec is not None and (at := rec.starts_at()) is not None:
            tid, a, b = self._take
            r = self.session.rate
            self.lanes.show_live(tid, at * r, recorder.COLUMN * r / rec.rate, rec.columns, a, b or LONG)
        self.lanes.follow(self.playback.frame())
        self.ruler.update()
        self._refresh()

    def _fill_mics(self):
        self.mic_menu.clear()
        try:
            found = recorder.microphones()
        except Exception as e:  # noqa: BLE001
            self.mic_menu.addAction(str(e)).setEnabled(False)
            return
        for mic_id, name in ((None, "Windows' default microphone"), *((m["id"], m["name"]) for m in found)):
            a = self.mic_menu.addAction(name, lambda m=mic_id: setattr(self, "mic_id", m))
            a.setCheckable(True)
            a.setChecked(mic_id == self.mic_id)

    def record(self):
        """Records on the selected track while the rest plays: the stretch chosen on the ruler (what comes before
        plays first), or from the cursor until it is stopped."""
        if self.recorder is not None:
            self.stop()
            return
        if self._busy():
            return
        self.stop()
        pos: list[int] = [0]

        def heard():
            feed = self.playback.feed
            if not self.playback.playing or feed is None:
                return None
            now = time.perf_counter()
            at = feed.now()
            return (now, at) if at > pos[0] / self.session.rate + recorder.HELD_S else None
        try:
            rec = recorder.Recorder(self.scratch, heard, self.mic_id, self.make_mic)
        except Exception as e:  # noqa: BLE001 - none there, in use, refused by Windows: said in the window
            self.say(f"Can't record: {e}")
            return
        s = self.session
        if not len(s):
            s.rate = rec.rate
        t = s.state.track(self.lanes.track)
        if t is None:
            t = s.add_track()
            self.lanes.track = t.id
            self.edited()
        a, b = self.lanes.stretch or (self.lanes.cursor, None)
        self._take = (t.id, a, b)
        self.recorder, self._hole = rec, None
        pos[0] = max(0, a - round(LEAD_S * s.rate)) if b is not None else a
        if not self._play(pos[0], b + s.rate // 2 if b is not None else a + LONG):
            self.recorder = None
            rec.stop()
            rec.discard()
            return
        bars.turn(self.record_button, "Stop", "stop")
        self._refresh()

    def _taken(self, rec: recorder.Recorder, src: model.Source | None, at: int):
        """Puts a finished take on its track."""
        tid, a, b = self._take
        s = self.session
        first = max(a, at)
        last = at + len(src) if src is not None else 0
        last = last if b is None else min(b, last)
        if src is None or last <= first:
            self.note = f"Nothing was recorded{': ' + rec.error if rec.error else ''}"
            return
        if s.state.track(tid) is None:
            tid = s.add_track().id
        self._takes += 1
        p = s.punch(tid, first, (model.Clip(src, first - at, last - first),), f"Take {self._takes}")
        self.lanes.track, self.lanes.part = tid, p.id
        self.edited()
        self.note = f"Recorded {clock((last - first) / s.rate, fine=True)}"
        if rec.error:
            self.note += f", then it stopped: {rec.error}"
        elif rec.top >= 0.999:
            self.note += "; the microphone was too loud and clipped: turn it down in Windows' sound settings"
        # the recorder fills only holes over GAP_S; under 5 ms of one reaching into the take would be said as 0.00 s
        lost = [(max(x, first), min(y, last)) for x, y in rec.lost]
        lost = [(x, y) for x, y in lost if y - x >= s.rate // 200]
        if lost:
            self.note += f"; {said_lost(f'Take {self._takes}', lost, s.rate)}"

    def measure(self):
        """Reads the mix's loudness."""
        if self._busy() or self.recorder is not None or not len(self.session):
            return
        from . import meters
        self.stop()
        st, rate = self.session.state, self.session.rate

        def make(progress):
            src = ses.mixdown(st, rate, self.scratch, progress=lambda f: progress(f * 0.7))
            return meters.of_timeline(model.Timeline(src), progress=lambda f: progress(0.7 + f * 0.3))
        self._start(make, lambda r: self.levels.show_readings(r, "The mix", (st, None, ())), "Measuring…", "Can't measure")

    # ---------------------------------------------------------------- drops and closing

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if len(files) == 1 and files[0].lower().endswith(".lpmix"):
            self.open(files[0])
        elif files:
            at = self.lanes.mapFrom(self, e.position().toPoint())
            inside = at.x() >= 0
            t = self.lanes.lane_at(at.y()) if inside else None
            self.add_sounds(files, self.lanes.frame_at(at.x()) if inside and len(self.session) else None,
                            t.id if t is not None else None)

    def closeEvent(self, e):
        if self.recorder is not None:  # a take is never lost by closing
            self.stop()
            self.note = "The recording was stopped and kept; close again to leave"
            e.ignore()
            return
        if self._placing or not self._may_leave():
            e.ignore()
            return
        self._tick.stop()
        self.playback.close()
        if self._job is not None:
            self._job.requestInterruption()
            self._job.wait(30000)
        self.session = self.lanes.session = ses.Session(48000)
        self.lanes._pictures.clear()
        self.lanes._drag = None
        self.saved = self.session.state
        import gc
        gc.collect()  # the scratch files' memory maps go, so the files can be removed
        shutil.rmtree(self.scratch, ignore_errors=True)
        super().closeEvent(e)


def open_mix(path: str | None = None) -> MixWindow:
    """A multitrack window, brought to the front, with the session `path` opened in it."""
    win = MixWindow(path)
    win.show()
    win.raise_()
    win.activateWindow()
    return win
