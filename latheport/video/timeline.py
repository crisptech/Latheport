"""The timeline: a ruler, the tracks' names and switches, and the clips.

It shows one Sequence and says what was asked for; the window keeps the project. `edit(words, change)` takes a function from
a Sequence to a new one. While something is dragged the timeline shows what the drag would give (`preview`), worked out with
the same functions that then make the change, so what is seen is what comes."""

from __future__ import annotations

import math
from collections.abc import Callable
from functools import partial
from typing import Any

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from .. import theme
from ..sound.bars import furthest
from . import edits
from . import sequence as seq

HEAD, RULER = 168, 26
TALL = {seq.VIDEO: 58, seq.SOUND: 48}
EDGE = 7  # pixels at a clip's end that trim it
SNAP = 9
SEQUENCES = "application/x-latheport-sequence"
TOOLS = {"select": ("Select", "V", "Moves and trims clips. Ctrl: what comes after makes room. Alt: the clip alone, without its sound or picture"),
         "blade": ("Cut", "C", "Cuts a clip in two where you click. Shift: on every track"),
         "ripple": ("Ripple trim", "B", "Trims a clip; what comes after moves along"),
         "roll": ("Move a cut", "N", "Moves the cut between two clips"),
         "slip": ("Slip", "Y", "Shows another part of the same content, in the same place"),
         "slide": ("Slide", "U", "Moves a clip between its neighbours, which make room")}
COLOURS = {seq.FILE: "#3F6E9E", seq.STILL: "#7A5C99", seq.TITLE: "#A8663C", seq.COLOUR: "#6E6E78", seq.SEQUENCE: "#3E7F6E", seq.ADJUST: "#8A7A2E"}
SOUND = theme.SOUND
HEAD_RED = theme.TIME
NAMES = {seq.TITLE: "Title", seq.COLOUR: "Colour", seq.ADJUST: "Adjustment", seq.SEQUENCE: "Sequence"}


def timecode(frame: int, rate) -> str:
    """hours:minutes:seconds:frames, counting every frame (no numbers dropped)."""
    n = max(1, math.ceil(rate))
    s, f = divmod(abs(int(frame)), n)
    return f"{'-' if frame < 0 else ''}{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{f:02d}"


def signed(n: int, rate) -> str:
    return ("+" if n > 0 else "") + timecode(n, rate)


class Timeline(QWidget):
    edit = Signal(str, object)  # what it is called, and a function: Sequence -> Sequence
    moved = Signal(int)  # the play head was put on this frame
    looked = Signal()  # another part of the time shows
    peek = Signal(object, int)  # a Sequence as it would be, and the frame to look at (None, -1: no more)
    picked = Signal()  # other clips are selected
    asked = Signal(object, object)  # the clip, track or None whose menu is wanted, and where on the screen
    opened = Signal(int)  # a clip was double-clicked
    dropped = Signal(list, int, int, bool)  # files (or a sequence's id), track id (0: any), frame, whether to make room
    said = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.sequence = seq.new_sequence()
        self.preview: seq.Sequence | None = None
        self.per = 4.0  # pixels a frame
        self.start = 0.0  # the frame at the left edge
        self.away = False  # scrolled elsewhere while it plays: left alone until the play head is in sight again
        self.down = 0  # pixels scrolled down
        self.head = 0
        self.chosen: set[int] = set()
        self.track = 0  # where things are put
        self.tool = "select"
        self.snapping = True
        self.marks: tuple[int | None, int | None] = (None, None)  # in and out
        self.thumb: Callable[[seq.Clip, float], QPixmap | None] = lambda c, t: None  # a clip's picture at a second of its source
        self.waves: Callable[[seq.Clip], Any] = lambda c: None  # its sound as it is (a model.Source)
        self.drag: dict | None = None
        self.snap_at: int | None = None
        self.dropping: tuple[int, int] | None = None  # track id, frame
        self._waves: dict[tuple, QImage] = {}
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(170)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAccessibleName("Timeline")

    # ---- what is where

    def hint(self) -> str:
        """What an empty timeline says."""
        return "" if self.dropping or any(True for _ in self.sequence.clips()) else "Drop files here to begin"

    def show_sequence(self, s: seq.Sequence) -> None:
        self.sequence = s
        self.preview = None
        here = {c.id for _, c in s.clips()}
        if not self.chosen <= here:
            self.chosen &= here
            self.picked.emit()
        if s.track(self.track) is None:
            self.track = next((t.id for t in s.tracks if t.kind == seq.VIDEO), 0)
        self.update()
        self.looked.emit()

    @property
    def shown(self) -> seq.Sequence:
        return self.preview or self.sequence

    def rows(self) -> list[tuple[seq.Track, float, float]]:
        """(track, top, height), the highest picture first, then the sounds."""
        tracks = self.shown.tracks
        out, y = [], RULER - self.down + 2.0
        for t in (*[t for t in tracks if t.kind == seq.VIDEO][::-1], *[t for t in tracks if t.kind == seq.SOUND]):
            h = TALL[t.kind]
            out.append((t, y, h))
            y += h + 2
        return out

    def x_of(self, frame: float) -> float:
        return HEAD + (frame - self.start) * self.per

    def at(self, x: float) -> float:
        return (x - HEAD) / self.per + self.start

    def track_at(self, y: float) -> seq.Track | None:
        return next((t for t, top, h in self.rows() if top <= y < top + h + 2), None) if y >= RULER else None

    def hit(self, x: float, y: float) -> tuple[seq.Track | None, seq.Clip | None, str]:
        """(track, clip, where on it: "left", "right", "fade in", "fade out", "join" or "body")."""
        t = self.track_at(y)
        if t is None or x < HEAD:
            return t, None, ""
        top = next(a for u, a, _ in self.rows() if u.id == t.id)
        f = self.at(x)
        for j in t.joins:
            a = t.find(j.left)
            if a.end - j.before <= f < a.end + j.after and y < top + 16:
                return t, a, "join"
        near = None
        for c in t.clips:
            x0, x1 = self.x_of(c.at), self.x_of(c.end)
            if not x0 - 2 <= x <= x1 + 2:
                continue
            room = x1 - x0 > 4 * EDGE
            fade = seq.fades(t, c) if c.id in self.chosen and room and y < top + 14 else None
            if fade:
                if abs(x - (x0 + fade[0] * self.per + 6)) < 7:
                    return t, c, "fade in"
                if abs(x - (x1 - fade[1] * self.per - 6)) < 7:
                    return t, c, "fade out"
            edge = EDGE if room else max(1.0, (x1 - x0) / 4)
            if x < x0 + edge:
                near = near if near and x < x0 else (t, c, "left")
            elif x > x1 - edge:
                near = (t, c, "right")
            else:
                return t, c, "body"
        return near or (t, None, "")

    def snapped(self, frame: float, leave: set[int] = frozenset(), others: tuple[int, ...] = ()) -> int:
        """The frame, or a cut, a marker or the play head near it. `others`: ends that move along, so far from the frame: one
        of those may be what snaps."""
        whole = math.floor(frame + 0.5)
        self.snap_at = None
        if not self.snapping:
            return whole
        s = self.sequence
        spots = {0, self.head, *(f for _, c in s.clips() if c.id not in leave for f in (c.at, c.end)), *(m.at for m in s.markers),
                 *(m for m in self.marks if m is not None)}
        best = SNAP / self.per
        for d in (0, *others):
            for f in spots:
                if abs(f - frame - d) < best:
                    best, whole, self.snap_at = abs(f - frame - d), f - d, f
        return whole

    # ---- the view

    def zoom(self, k: float, x: float | None = None) -> None:
        """Nearer by `k`, about a place on the screen (None: the play head if it shows, else the middle)."""
        if x is None:
            x = self.x_of(self.head)
            x = x if HEAD <= x <= self.width() else (HEAD + self.width()) / 2
        f = self.at(x)
        least = (self.width() - HEAD) / max(1, self.shown.end * 3 + 3000)
        self.per = min(max(self.per * k, min(least, self.per)), 60.0)
        self._look(f - (x - HEAD) / self.per)

    def whole(self) -> None:
        self.per = min(max((self.width() - HEAD - 24) / max(self.sequence.end, 10 * float(self.sequence.rate)), 0.0005), 60.0)
        self._look(0)

    def _look(self, start: float) -> None:
        self.start = max(0.0, start)
        self.update()
        self.looked.emit()

    def view(self) -> tuple[float, float, float]:
        """The first frame that shows, how many do, and the furthest to scroll to."""
        shown = max(1, self.width() - HEAD) / self.per
        return self.start, shown, furthest(shown, self.shown.end)

    def look(self, start: float) -> None:
        self.away = True
        self._look(start)

    def bring(self) -> None:
        """Scrolls to the play head when it isn't in sight."""
        self.away = False
        if not HEAD <= self.x_of(self.head) <= self.width() - 4 and not self.drag:
            self._look(self.head - (self.width() - HEAD) / self.per * 0.5)

    def follow(self, frame: int, page: bool = True) -> None:
        """Puts the play head there, and turns the page when it leaves."""
        if frame == self.head:
            return
        old, self.head = self.head, frame
        x = self.x_of(frame)
        inside = HEAD <= x <= self.width() - 4
        self.away = self.away and not inside
        if page and not inside and not self.away and not self.drag:
            self._look(frame - (self.width() - HEAD) / self.per * (0.02 if x > HEAD else 0.5))
            return
        for f in (old, frame):  # only the two lines
            self.update(int(self.x_of(f)) - 8, 0, 17, self.height())

    def wheelEvent(self, e) -> None:
        d = e.angleDelta().y() or e.angleDelta().x()
        if e.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            self.zoom(1.0015 ** d, e.position().x())
        elif e.modifiers() & Qt.ShiftModifier or not e.angleDelta().y() or self._taller() <= 0:
            self.look(self.start - d / self.per * 0.8)
        else:
            self.down = min(max(0, self.down - d // 3), self._taller())
            self.update()
        e.accept()

    def _taller(self) -> int:
        """Pixels of tracks that don't fit."""
        rows = self.rows()
        return max(0, int(rows[-1][1] + rows[-1][2] + self.down - self.height() + 8)) if rows else 0

    def resizeEvent(self, e) -> None:
        self.down = min(self.down, self._taller())
        self.looked.emit()

    # ---- the hand

    def pick(self, ids: set[int]) -> None:
        if ids != self.chosen:
            self.chosen = set(ids)
            self.picked.emit()
            self.update()

    def mousePressEvent(self, e) -> None:
        x, y = e.position().x(), e.position().y()
        if y < RULER and x >= HEAD:
            if e.button() == Qt.LeftButton:
                self.drag = {"how": "head"}
                self._to_head(x, e)
            return
        if x < HEAD:
            self._on_head(x, y, e)
            return
        t, c, where = self.hit(x, y)
        if t:
            self.track = t.id
            self.update()
        if e.button() == Qt.RightButton:
            if c and c.id not in self.chosen:
                self.pick(seq.together(self.sequence, [c.id]))
            self.asked.emit(c, e.globalPosition().toPoint())
        elif e.button() == Qt.MiddleButton:
            self.drag = {"how": "hand", "x": x, "start": self.start}
        elif e.button() == Qt.LeftButton:
            self._grab(t, c, where, x, y, e.modifiers())

    def _grab(self, t: seq.Track | None, c: seq.Clip | None, where: str, x: float, y: float, keys) -> None:
        alone, more = bool(keys & Qt.AltModifier), bool(keys & Qt.ShiftModifier)
        if self.tool == "blade":
            f = self.snapped(self.at(x))
            self.snap_at = None
            if more:
                self.edit.emit("Cut", lambda s: seq.cut(s, f))
            elif c:
                only = {c.id} if alone else seq.together(self.sequence, [c.id])
                self.edit.emit("Cut", lambda s: seq.cut(s, f, only))
            return
        if c is None:
            self.drag = {"how": "box", "x": x, "y": y, "was": set(self.chosen) if more else set(), "to": (x, y)}
            self.pick(self.drag["was"])
            return
        own = {c.id} if alone else seq.together(self.sequence, [c.id])
        if more:
            self.pick(self.chosen - own if c.id in self.chosen else self.chosen | own)
            return
        if c.id not in self.chosen or alone:
            self.pick(own)
        how = where if where in ("join", "fade in", "fade out") else {"select": "move" if where == "body" else "trim"}.get(self.tool, self.tool)
        left = where == "left" or where != "right" and x < (self.x_of(c.at) + self.x_of(c.end)) / 2
        if where == "join":  # the end of it nearer to the hand is the one that moves
            j = next(k for k in t.joins if k.left == c.id)
            left = x < self.x_of(c.end) + (j.after - j.before) / 2 * self.per
        self.drag = {"how": how, "x": x, "y": y, "clip": c, "track": t, "left": left, "ids": set(self.chosen), "own": own, "moved": False}

    def mouseMoveEvent(self, e) -> None:
        x, y = e.position().x(), e.position().y()
        d = self.drag
        if d is None:
            self._cursor(x, y)
        elif d["how"] == "head":
            self._to_head(x, e)
        elif d["how"] == "hand":
            self._look(d["start"] - (x - d["x"]) / self.per)
        elif d["how"] == "box":
            d["to"] = (x, y)
            a, b = sorted((d["x"], x))
            top, low = sorted((d["y"], y))
            got = {c.id for t, r, h in self.rows() if r < low and r + h > top for c in t.clips if self.x_of(c.at) < b and self.x_of(c.end) > a}
            self.pick(d["was"] | seq.together(self.sequence, got))
            self.update()
        elif d["moved"] or abs(x - d["x"]) + abs(y - d["y"]) > 3:
            d["moved"] = True
            self._drag_to(d, x, y, bool(e.modifiers() & Qt.ControlModifier))

    def _drag_to(self, d: dict, x: float, y: float, ctrl: bool) -> None:
        """Works out what the drag would give if it ended here, and shows it."""
        s = self.sequence
        self.snap_at = None
        out, look, words = s, -1, ""
        try:
            d["make"], look, words = self._meant(d, x, y, ctrl)
            out = d["make"](s)
            if d["how"] in ("trim", "ripple"):
                now = out.find(d["clip"].id)[1]
                look = now.at if d["left"] else now.end - 1
                words = f"{signed(now.length - d['clip'].length, s.rate)}   length {timecode(now.length, s.rate)}"
            self.setCursor(Qt.ArrowCursor)
        except seq.CantDo as err:
            d["make"], words = None, str(err)
            self.setCursor(Qt.ForbiddenCursor)
        self.preview = out if out is not s else None
        self.said.emit(words)
        if look >= 0:
            self.peek.emit(self.shown, look)
        self.update()

    def _meant(self, d: dict, x: float, y: float, ctrl: bool) -> tuple[Callable[[seq.Sequence], seq.Sequence], int, str]:
        """(the change, the frame to look at meanwhile (-1: none), what to say)."""
        s, c, how, left, own, ids = self.sequence, d["clip"], d["how"], d["left"], d["own"], d["ids"]
        by = (x - d["x"]) / self.per
        if how == "move":
            others = tuple({f - c.at for _, k in s.clips() if k.id in ids for f in (k.at, k.end)} - {0})
            go = max(self.snapped(c.at + by, ids, others) - c.at, -min(k.at for _, k in s.clips() if k.id in ids))
            down, kind = self._rows_down(d["track"], y), d["track"].kind
            return lambda q: edits.moved(q, ids, go, down, kind, ctrl), -1, signed(go, s.rate)
        if how in ("trim", "ripple"):
            edge = c.at if left else c.end
            go = self.snapped(edge + by, own) - edge
            return lambda q: edits.trimmed(q, own, c.id, left, go, how == "ripple" or ctrl), -1, ""
        if how == "roll":
            cut = c.at if left else c.end
            go = self.snapped(cut + by, own) - cut
            return lambda q: edits.rolled(q, own, cut, go), cut + go, signed(go, s.rate)
        if how == "slip":
            go = -math.floor(by + 0.5)
            return lambda q: edits.each(q, own, seq.slip, go), c.at, signed(go, s.rate)
        if how == "slide":
            go = self.snapped(c.at + by, own, (c.length,)) - c.at
            return lambda q: edits.each(q, own, seq.slide, go), c.at + go, signed(go, s.rate)
        if how == "join":
            j = next(k for k in d["track"].joins if k.left == c.id)
            go = math.floor(by + 0.5)
            before, after = (max(j.before - go, 2 - j.after, 0), j.after) if left else (j.before, max(j.after + go, 2 - j.before, 0))
            make = partial(seq.resize_join, left=c.id, before=before, after=after)
            now = next(k for k in make(s).track(d["track"].id).joins if k.left == c.id)
            return make, -1, f"{now.length / float(s.rate):.2f} s"
        n = max(0, round(((x - 6 - self.x_of(c.at)) if how == "fade in" else (self.x_of(c.end) - 6 - x)) / self.per))
        return lambda q: seq.fade(q, c.id, **{"first" if how == "fade in" else "last": n}), -1, f"{n / float(s.rate):.2f} s"

    def _rows_down(self, t: seq.Track, y: float) -> int:
        """How many tracks of its kind further (in the sequence's order) the hand is."""
        same = [(u, top, h) for u, top, h in self.rows() if u.kind == t.kind]
        here = next(i for i, r in enumerate(same) if r[0].id == t.id)
        over = next((i for i, (_, top, h) in enumerate(same) if y < top + h + 2), len(same) - 1)
        return here - over if t.kind == seq.VIDEO else over - here

    def mouseReleaseEvent(self, e) -> None:
        d, self.drag = self.drag, None
        self.snap_at = None
        self.said.emit("")
        if d is None:
            return
        if d.get("moved"):
            was, self.preview = self.preview, None
            self.peek.emit(None, -1)
            if d.get("make") and was is not None:
                names = {"move": "Move", "trim": "Trim", "ripple": "Ripple trim", "roll": "Move the cut", "slip": "Slip", "slide": "Slide",
                         "join": "Transition's length"}
                self.edit.emit(names.get(d["how"], "Fade"), d["make"])
        elif d["how"] == "move":
            self.pick(d["own"])  # a click on one of many: that one alone
        self.update()
        self._cursor(e.position().x(), e.position().y())

    def mouseDoubleClickEvent(self, e) -> None:
        _, c, _ = self.hit(e.position().x(), e.position().y())
        if c and e.button() == Qt.LeftButton and self.tool != "blade":
            self.drag = None
            self.opened.emit(c.id)
        else:
            self.mousePressEvent(e)

    def cancel(self) -> bool:
        """Lets go of what is being dragged, as if nothing had been done."""
        if not self.drag:
            return False
        self.drag = self.preview = self.snap_at = None
        self.peek.emit(None, -1)
        self.said.emit("")
        self.update()
        return True

    def _to_head(self, x: float, e) -> None:
        f = self.snapped(self.at(x)) if e.modifiers() & Qt.ShiftModifier else math.floor(self.at(x))
        self.snap_at = None
        self.moved.emit(max(0, f))

    def _cursor(self, x: float, y: float) -> None:
        _, c, where = self.hit(x, y)
        if self.tool == "blade" and c:
            shape = Qt.CrossCursor
        elif where in ("fade in", "fade out"):
            shape = Qt.PointingHandCursor
        elif where == "join" or where in ("left", "right") and self.tool in ("select", "ripple", "roll"):
            shape = Qt.SizeHorCursor
        elif c and self.tool in ("slip", "slide"):
            shape = Qt.SizeAllCursor
        else:
            shape = Qt.ArrowCursor
        self.setCursor(shape)

    # ---- the tracks' names and switches

    def switches(self, top: float, h: float) -> dict[str, QRectF]:
        y = top + h - 23
        return {"hidden": QRectF(12, y, 22, 18), "solo": QRectF(37, y, 22, 18), "locked": QRectF(62, y, 22, 18)}

    def _on_head(self, x: float, y: float, e) -> None:
        for t, top, h in self.rows():
            if not top <= y < top + h or y < RULER:
                continue
            self.track = t.id
            self.update()
            if e.button() == Qt.RightButton:
                self.asked.emit(t, e.globalPosition().toPoint())
                return
            for name, r in self.switches(top, h).items():
                if r.contains(x, y):
                    self.edit.emit({"hidden": "Track on or off", "solo": "Solo", "locked": "Lock"}[name],
                                   lambda s, n=name, i=t.id: edits.with_track(s, i, **{n: not getattr(s.track(i), n)}))
            return

    def event(self, e) -> bool:
        if e.type() == e.Type.ToolTip:
            x, y = e.pos().x(), e.pos().y()
            text = ""
            if x < HEAD:
                for t, top, h in self.rows():
                    for name, r in self.switches(top, h).items():
                        if r.contains(x, y):
                            text = {"hidden": "Seen" if t.kind == seq.VIDEO else "Heard", "solo": "Only this one", "locked": "Can't be changed"}[name]
            else:
                _, c, _ = self.hit(x, y)
                text = f"{c.name or NAMES.get(c.kind, '')}\n{timecode(c.length, self.sequence.rate)}" if c else ""
            QToolTip.showText(e.globalPos(), text, self)
            return True
        return super().event(e)

    # ---- dropping files

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls() or e.mimeData().hasFormat(SEQUENCES):
            e.acceptProposedAction()

    def dragMoveEvent(self, e) -> None:
        t = self.track_at(e.position().y())
        self.dropping = (t.id if t else 0, max(0, self.snapped(max(0.0, self.at(e.position().x())))))
        e.acceptProposedAction()
        self.update()

    def dragLeaveEvent(self, e) -> None:
        self.dropping = self.snap_at = None
        self.update()

    def dropEvent(self, e) -> None:
        tid, f = self.dropping or (0, self.head)
        self.dropping = self.snap_at = None
        m = e.mimeData()
        what: list = [u.toLocalFile() for u in m.urls() if u.isLocalFile()]
        if m.hasFormat(SEQUENCES):
            what = [int(bytes(m.data(SEQUENCES).data()))]
        self.dropped.emit(what, tid, f, bool(e.modifiers() & Qt.ControlModifier))
        e.acceptProposedAction()
        self.update()

    # ---- drawing

    def paintEvent(self, e) -> None:
        t = theme.THEME
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = e.rect()
        p.fillRect(box, QColor(t["bg"]))
        w, s = self.width(), self.shown
        font = self.font()
        font.setPointSizeF(8.5)
        p.setFont(font)
        rows = self.rows()
        p.setClipRect(box.intersected(QRectF(HEAD, RULER, w - HEAD, self.height() - RULER).toRect()))
        a, b = self.at(max(HEAD, box.left()) - 4), self.at(box.right() + 4)
        solo = {k: any(u.solo for u in s.tracks if u.kind == k) for k in (seq.VIDEO, seq.SOUND)}
        for tr, top, h in rows:
            p.fillRect(QRectF(HEAD, top, w - HEAD, h), QColor(t["surface"]))
            on = not tr.hidden and (tr.solo or not solo[tr.kind])
            for c in tr.clips:
                if c.end > a and c.at < b:
                    self._clip(p, tr, c, top, h, on)
            for j in tr.joins:
                self._join(p, j, tr.find(j.left), top)
            if tr.locked:
                lines = QColor(t["muted"])
                lines.setAlpha(70)
                p.fillRect(QRectF(HEAD, top, w - HEAD, h), QBrush(lines, Qt.BDiagPattern))
            if self.dropping and self.dropping[0] == tr.id:
                p.fillRect(QRectF(self.x_of(self.dropping[1]), top, 3, h), QColor(t["accent"]))
        soft = QColor(t["accent"])
        soft.setAlpha(30)
        if self.marks != (None, None):
            x0, x1 = self._marked()
            p.fillRect(QRectF(x0, RULER, x1 - x0, self.height()), soft)
        if self.drag and self.drag["how"] == "box":
            p.setPen(QPen(QColor(t["accent"]), 1))
            p.setBrush(soft)
            p.drawRect(QRectF(QPointF(self.drag["x"], self.drag["y"]), QPointF(*self.drag["to"])).normalized())
            p.setBrush(Qt.NoBrush)
        if self.snap_at is not None:
            p.setPen(QPen(QColor(t["accent"]), 1, Qt.DashLine))
            p.drawLine(QPointF(self.x_of(self.snap_at), RULER), QPointF(self.x_of(self.snap_at), self.height()))
        if self.hint():
            p.setPen(QColor(t["muted"]))
            p.drawText(QRectF(HEAD, RULER, w - HEAD, max((top + h for _t, top, h in rows), default=self.height()) - RULER), Qt.AlignCenter, self.hint())
        p.setClipping(False)
        self._ruler(p, t, w, s)
        if box.left() < HEAD:
            self._heads(p, t, rows)
        x = self.x_of(self.head) + 0.5
        if x >= HEAD - 1:
            p.setPen(QPen(QColor(HEAD_RED), 1.4))
            p.drawLine(QPointF(x, 12), QPointF(x, self.height()))
            p.setBrush(QColor(HEAD_RED))
            p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([QPointF(x - 6, 3), QPointF(x + 6, 3), QPointF(x + 6, 10), QPointF(x, 17), QPointF(x - 6, 10)]))

    def _marked(self) -> tuple[float, float]:
        a, b = self.marks
        return self.x_of(a or 0), self.x_of(b if b is not None else max(self.shown.end, (a or 0) + 1))

    def _ruler(self, p: QPainter, t: dict, w: int, s: seq.Sequence) -> None:
        p.fillRect(QRectF(0, 0, w, RULER), QColor(t["bg"]))
        p.setClipRect(QRectF(HEAD, 0, w - HEAD, RULER))
        if self.marks != (None, None):
            x0, x1 = self._marked()
            p.fillRect(QRectF(x0, RULER - 5, x1 - x0, 5), QColor(t["accent"]))
        n = max(1, math.ceil(s.rate))
        steps = sorted({k for k in (1, 2, 5, 10, n // 2, n, 2 * n, 5 * n, 10 * n, 30 * n, 60 * n, 120 * n, 300 * n, 600 * n, 1800 * n, 3600 * n) if k})
        step = next((k for k in steps if k * self.per >= 92), 3600 * n)
        small = next((k for k in steps if k * self.per >= 8 and step % k == 0), step)
        f = int(self.start // step) * step
        while (x := self.x_of(f)) < w:
            big = f % step == 0
            p.setPen(QPen(QColor(t["muted"] if big else t["border"]), 1))
            p.drawLine(QLineF(x, RULER - (11 if big else 6), x, RULER))
            if big:
                p.setPen(QColor(t["muted"]))
                p.drawText(QPointF(x + 9, 12), timecode(f, s.rate))  # clear of the play head's top
            f += small
        for m in s.markers:
            x = self.x_of(m.at)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(m.colour))
            p.drawPolygon(QPolygonF([QPointF(x - 5, 13), QPointF(x + 5, 13), QPointF(x + 5, 20), QPointF(x, 25), QPointF(x - 5, 20)]))
            if m.text:
                p.setPen(QColor(t["text"]))
                p.drawText(QPointF(x + 8, 24), m.text)
        p.setClipping(False)

    def _heads(self, p: QPainter, t: dict, rows: list) -> None:
        p.setClipRect(QRectF(0, RULER, HEAD, self.height()))
        p.fillRect(QRectF(0, RULER, HEAD, self.height()), QColor(t["bg"]))
        for tr, top, h in rows:
            on = tr.id == self.track
            p.setPen(QPen(QColor(t["accent"] if on else t["border"]), 1))
            p.setBrush(QColor(t["accent_soft"] if on else t["surface"]))
            p.drawRoundedRect(QRectF(4.5, top + 0.5, HEAD - 10, h - 1), 6, 6)
            p.setPen(QColor(t["text"]))
            p.drawText(QRectF(12, top + 5, HEAD - 24, 18), Qt.AlignVCenter | Qt.AlignLeft, QFontMetricsF(p.font()).elidedText(tr.name, Qt.ElideRight, HEAD - 74))
            if tr.kind == seq.SOUND and tr.level:
                p.setPen(QColor(t["muted"]))
                p.drawText(QRectF(12, top + 5, HEAD - 26, 18), Qt.AlignVCenter | Qt.AlignRight, f"{tr.level:+.1f} dB")
            for what, q in self.switches(top, h).items():
                active = not tr.hidden if what == "hidden" else getattr(tr, what)
                strong = active and what != "hidden"
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(t["accent"] if strong else t["bg"]))
                p.drawRoundedRect(q, 4, 4)
                _sign(p, ("seen" if tr.kind == seq.VIDEO else "heard") if what == "hidden" else what, q,
                      QColor(t["accent_text"] if strong else t["text"] if active else t["muted"]), active)
        p.setClipping(False)
        p.setBrush(Qt.NoBrush)

    def _clip(self, p: QPainter, tr: seq.Track, c: seq.Clip, top: float, h: float, on: bool) -> None:
        x0, x1 = self.x_of(c.at), self.x_of(c.end)
        r = QRectF(x0 + 0.5, top + 1, max(x1 - x0 - 1, 1.5), h - 2)
        chosen, on = c.id in self.chosen, on and not c.off
        base = QColor(SOUND if tr.kind == seq.SOUND else COLOURS[c.kind])
        if not on:
            base = QColor.fromHsvF(max(base.hueF(), 0), base.hsvSaturationF() * 0.25, base.valueF() * 0.8)
        near = QRectF(max(r.left(), -20.0), r.top(), 0, r.height())  # a clip of hours is wider than a path should be
        near.setRight(min(r.right(), self.width() + 20.0))
        if near.width() <= 0:
            return
        path = QPainterPath()
        path.addRoundedRect(near, min(5.0, near.width() / 3), 5)
        p.fillPath(path, base)
        if r.width() > 6:
            p.save()
            p.setClipPath(path, Qt.IntersectClip)
            if tr.kind == seq.SOUND:
                self._wave(p, c, r, 1.0 if on else 0.35)
            elif c.kind in (seq.FILE, seq.STILL, seq.TITLE):
                self._thumbs(p, c, r, 1.0 if on else 0.35)
            if r.width() > 26:
                self._words(p, c, r)
            self._keys(p, c, r)
            p.restore()
        self._fade(p, seq.fades(tr, c), x0, x1, r, chosen)
        if chosen:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(theme.THEME["accent"]), 2))
            p.drawPath(path)

    def _words(self, p: QPainter, c: seq.Clip, r: QRectF) -> None:
        name = c.name or NAMES.get(c.kind, "")
        if isinstance(c.speed, tuple):
            name += "   speed changes"
        elif c.speed != 1:
            name += f"   {c.speed * 100:g} %"
        left = max(r.left(), HEAD) + 14  # after the fade's dot, chosen or not, so a click doesn't move it
        room = max(0.0, r.right() - left - 4)
        p.fillRect(QRectF(max(r.left(), 0), r.top(), min(r.right(), self.width()) - max(r.left(), 0), 15), QColor(0, 0, 0, 100))
        p.setPen(QColor("#FFFFFF"))
        p.drawText(QRectF(left, r.top(), room, 15), Qt.AlignVCenter | Qt.AlignLeft, QFontMetricsF(p.font()).elidedText(name, Qt.ElideRight, room))

    def _fade(self, p: QPainter, fade: tuple[int, int] | None, x0: float, x1: float, r: QRectF, chosen: bool) -> None:
        if not fade or r.width() <= 12:
            return
        p.setPen(QPen(QColor(255, 255, 255, 190), 1.2))
        if fade[0]:
            p.drawLine(QPointF(x0, r.bottom()), QPointF(x0 + fade[0] * self.per, r.top()))
        if fade[1]:
            p.drawLine(QPointF(x1 - fade[1] * self.per, r.top()), QPointF(x1, r.bottom()))
        if chosen and r.width() > 4 * EDGE:
            p.setBrush(QColor("#FFFFFF"))
            p.setPen(QPen(QColor(0, 0, 0, 150), 1))
            for x in (x0 + fade[0] * self.per + 6, x1 - fade[1] * self.per - 6):
                p.drawEllipse(QPointF(x, r.top() + 7), 4, 4)
            p.setBrush(Qt.NoBrush)

    def _keys(self, p: QPainter, c: seq.Clip, r: QRectF) -> None:
        """A small diamond wherever a setting has a key."""
        p.setPen(QPen(QColor(0, 0, 0, 160), 1))
        p.setBrush(QColor("#FFFFFF"))
        for f in {k.at for _, v in c.settings if isinstance(v, tuple) for k in v}:
            x, y = self.x_of(f - c.skip + c.at), r.bottom() - 6
            if r.left() - 4 <= x <= r.right() + 4:
                p.drawPolygon(QPolygonF([QPointF(x, y - 4), QPointF(x + 4, y), QPointF(x, y + 4), QPointF(x - 4, y)]))
        p.setBrush(Qt.NoBrush)

    def _thumbs(self, p: QPainter, c: seq.Clip, r: QRectF, dim: float) -> None:
        p.setOpacity(dim)
        first = self.thumb(c, c.source_time(c.at, self.shown.rate))
        wide = r.height() * (first.width() / max(1, first.height()) if first else 16 / 9)
        step = max(wide, 24.0)
        x = r.left() + max(0, math.floor((HEAD - r.left()) / step)) * step
        while x < min(r.right(), self.width()):
            pm = self.thumb(c, c.source_time(min(c.at + (x - r.left()) / self.per, c.end - 1), self.shown.rate))
            if pm:
                p.drawPixmap(QRectF(x, r.top(), wide, r.height()), pm, QRectF(pm.rect()))
            x += step
        p.setOpacity(1.0)

    def _wave(self, p: QPainter, c: seq.Clip, r: QRectF, dim: float) -> None:
        src = self.waves(c)
        a, b = max(r.left(), HEAD), min(r.right(), float(self.width()))
        n = int(b - a)
        if src is None or n < 2:
            return
        rate = self.shown.rate
        key = (c.id, c.at, c.skip, c.length, c.speed, c.start, id(src), a, n, self.per, int(r.height()), c.setting("level"))
        im = self._waves.get(key)
        if im is None:
            if len(self._waves) > 200:
                self._waves.clear()
            first = c.at + (a - r.left()) / self.per
            if isinstance(c.speed, tuple):
                edges = np.array([c.source_time(first + k / self.per, rate) for k in range(n + 1)])
            else:
                edges = np.linspace(c.source_time(first, rate), c.source_time(first + n / self.per, rate), n + 1)
            level = np.array([10 ** (c.value("level", first + k / self.per) / 20) for k in (range(n) if isinstance(c.setting("level"), tuple) else (0,))])
            im = self._waves[key] = wave_image(src, edges, int(r.height()) - 16, level)
        p.setOpacity(dim)
        p.drawImage(QPointF(a, r.top() + 16), im)
        p.setOpacity(1.0)

    def _join(self, p: QPainter, j: seq.Join, c: seq.Clip, top: float) -> None:
        r = QRectF(self.x_of(c.end - j.before), top + 1, j.length * self.per, 15)
        if r.right() < HEAD or r.left() > self.width():
            return
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.setBrush(QColor(20, 20, 24, 220))
        p.drawRoundedRect(r, 3, 3)
        if r.width() > 70:
            p.drawText(r, Qt.AlignCenter, j.kind.capitalize())
        else:
            p.drawLine(r.bottomLeft(), r.topRight())
        p.setBrush(Qt.NoBrush)


def _sign(p: QPainter, what: str, r: QRectF, colour: QColor, on: bool) -> None:
    """The small pictures on the switches."""
    p.setPen(QPen(colour, 1.4))
    p.setBrush(Qt.NoBrush)
    c = r.center()
    if what == "solo":
        p.drawText(r, Qt.AlignCenter, "S")
    elif what == "locked":
        p.drawRoundedRect(QRectF(c.x() - 4, c.y() - 1, 8, 6), 1, 1)
        p.drawArc(QRectF(c.x() - (3 if on else 0), c.y() - 6, 6, 9), 0, 180 * 16)
    elif what == "seen":
        path = QPainterPath(QPointF(c.x() - 7, c.y()))
        path.quadTo(c.x(), c.y() - 8, c.x() + 7, c.y())
        path.quadTo(c.x(), c.y() + 8, c.x() - 7, c.y())
        p.drawPath(path)
        p.drawEllipse(c, 1.6, 1.6)
    else:
        p.drawPolygon(QPolygonF([QPointF(c.x() - 6, c.y() - 2), QPointF(c.x() - 3, c.y() - 2), QPointF(c.x(), c.y() - 5), QPointF(c.x(), c.y() + 5),
                                 QPointF(c.x() - 3, c.y() + 2), QPointF(c.x() - 6, c.y() + 2)]))
        p.drawArc(QRectF(c.x() - 2, c.y() - 4, 7, 8), -60 * 16, 120 * 16)
    if what in ("seen", "heard") and not on:
        p.drawLine(QPointF(c.x() - 7, c.y() + 6), QPointF(c.x() + 7, c.y() - 6))


def wave_image(src: Any, edges: np.ndarray, high: int, level: np.ndarray) -> QImage:
    """The sound between each pair of the source's seconds as a column, from its lowest to its highest sample."""
    from ..sound import model
    n, high = len(edges) - 1, max(high, 4)
    near = abs(edges[-1] - edges[0]) * src.rate / n < model.COARSE * 2
    table, per = (src.fine, model.FINE) if near else (src.coarse, model.COARSE)
    lo, hi = np.minimum(edges[:-1], edges[1:]) * src.rate / per, np.maximum(edges[:-1], edges[1:]) * src.rate / per
    i, j = np.floor(lo).astype(int), np.maximum(np.ceil(hi).astype(int), np.floor(lo).astype(int) + 1)
    there = (j > 0) & (i < len(table))
    low, top = np.zeros(n), np.zeros(n)
    if len(table):
        i, j = np.clip(i, 0, len(table) - 1), np.clip(j, 1, len(table))
        pairs = np.stack([i, np.maximum(j, i + 1)], 1).ravel()  # reduceat: the odd pieces are between columns and not used
        low = np.minimum.reduceat(np.concatenate((table[..., 0].min(1), [np.inf])), pairs)[::2]
        top = np.maximum.reduceat(np.concatenate((table[..., 1].max(1), [-np.inf])), pairs)[::2]
    low, top = np.where(there, low, 0) * level, np.where(there, top, 0) * level
    mid = (high - 1) / 2
    y = np.arange(high)[:, None]
    a, b = mid - np.clip(top, -1, 1) * mid, mid - np.clip(low, -1, 1) * mid
    cover = np.clip(np.minimum(y + 0.5, b + 0.5) - np.maximum(y - 0.5, a - 0.5), 0, 1)
    px = np.zeros((high, n, 4), np.uint8)
    px[:] = (np.where(there, cover, 0) * 215 + 0.5).astype(np.uint8)[..., None]
    return QImage(px.data, n, high, n * 4, QImage.Format_ARGB32_Premultiplied).copy()
