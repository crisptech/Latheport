"""The picture: a thread that draws the sequence on the graphics card and shows it in a window of its own, the small pictures
on the timeline (drawn on another thread), and the hand on the picture: moving, sizing and turning the chosen clip."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import numpy as np
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import QWidget

from . import picture
from . import sequence as seq

BACK = {True: (0.055, 0.055, 0.063, 1.0), False: (0.86, 0.86, 0.875, 1.0)}  # round the picture, dark and light
SCOPE_S = 0.066  # how often the scopes get a picture
LINE, GRIP = (0.94, 0.57, 0.35, 1.0), (1.0, 1.0, 1.0, 1.0)


class Renderer(QObject):
    """Draws what it is told to show on a thread of its own, always the newest: `show` never waits."""
    drawn = Signal(int)  # this frame is on the screen
    scoped = Signal(object)  # the picture as an array (BGRA), for the scopes
    failed = Signal(str)  # a file can't be shown: its path
    died = Signal(str)  # there is no picture at all, and why

    def __init__(self, window: int = 0, swap: Callable[[str], str] | None = None):
        super().__init__()
        self.window, self.swap = window, swap
        self.wants_scope = False
        self.late = 0  # frames that came after their time while playing, since play()
        self._what: tuple | None = None  # (project, sequence, frame)
        self._lines: tuple = ()
        self._size = (640, 360)
        self._dark = True
        self._clock: Callable[[], int] | None = None
        self._jobs: list[tuple[Callable, threading.Event, list]] = []
        self._dirty = True
        self._on = True
        self._cond = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="video picture", daemon=True)
        self._thread.start()

    # ---- from the window's thread

    def _tell(self, **what: Any) -> None:
        with self._cond:
            for k, v in what.items():
                setattr(self, k, v)
            self._dirty = True
            self._cond.notify()

    def show(self, p: seq.Project, s: seq.Sequence, frame: int, lines: tuple = ()) -> None:
        self._tell(_what=(p, s, frame), _lines=lines)

    def resize(self, w: int, h: int, dark: bool) -> None:
        self._tell(_size=(max(w, 1), max(h, 1)), _dark=dark)

    def play(self, clock: Callable[[], int]) -> None:
        """Shows the frames `clock()` says until stop()."""
        self.late = 0
        self._tell(_clock=clock, _lines=())

    def stop(self) -> None:
        self._tell(_clock=None)

    def ask(self, work: Callable[[picture.Painter], Any], wait: float = 30.0) -> Any:
        """What `work(painter)` gives, done on the picture's thread between two pictures."""
        ready, out = threading.Event(), []
        with self._cond:
            if not self._on:
                return None
            self._jobs.append((work, ready, out))
            self._cond.notify()
        ready.wait(wait)
        if out and isinstance(out[0], Exception):
            raise out[0]
        return out[0] if out else None

    def grab(self, p: seq.Project, s: seq.Sequence, frame: int, scale: float = 1.0) -> QImage:
        """A frame as a picture, without the lines of the hand."""
        def work(painter: picture.Painter) -> QImage:
            painter.draw(p, s, frame, scale)
            w, h = painter.stage.size
            return QImage(painter.stage.read(), w, h, w * 4, QImage.Format_RGB32).copy()
        out = self.ask(work)
        self._tell()
        return out

    def again(self, path: str) -> None:
        """Opens a file anew for the next picture: another copy of it is to be played."""
        with self._cond:
            if self._on:
                self._jobs.append((lambda painter: painter.forget(path), threading.Event(), []))
                self._dirty = True
                self._cond.notify()

    def close(self) -> None:
        with self._cond:
            self._on = False
            self._cond.notify()
        self._thread.join(10)

    # ---- the thread

    def _run(self) -> None:
        stage = None
        try:
            from reelport.stage import Stage
            stage = Stage(16, 16)
            if self.window:
                stage.attach(self.window)
            painter = picture.Painter(stage)
            painter.swap = self.swap or painter.swap
            self._loop(stage, painter)
        except Exception as e:  # noqa: BLE001 - no graphics card, or it went away
            with self._cond:
                self._on = False
                for _, ready, _ in self._jobs:
                    ready.set()
            self.died.emit(str(e))
        finally:
            if stage is not None:
                stage.close()

    def _loop(self, stage: Any, painter: picture.Painter) -> None:
        last, scoped, told = None, 0.0, set()
        idle = False  # nothing left to get ready
        while True:
            with self._cond:
                if not self._dirty and not self._jobs and self._on:
                    self._cond.wait(0.002 if self._clock else 0.004 if not idle else 0.5)
                if not self._on:
                    for _, ready, _ in self._jobs:
                        ready.set()
                    return
                jobs, self._jobs = self._jobs, []
                dirty, self._dirty = self._dirty, False
                what, lines, size, clock, dark = self._what, self._lines, self._size, self._clock, self._dark
            for work, ready, out in jobs:
                try:
                    out.append(work(painter))
                except Exception as e:  # noqa: BLE001 - handed to who asked
                    out.append(e)
                ready.set()
            if what is None:
                continue
            p, s, frame = what
            if clock:
                frame = clock()
            now = (p, s, frame, lines, size, dark)
            if not dirty and last is not None and now[2] == last[2]:
                idle = painter.prepare(p, s, frame, most=1 if clock else 2)
                continue
            if clock and last is not None and 1 < frame - last[2] < 100:
                self.late += frame - last[2] - 1
            idle, last = False, now
            painter.draw(p, s, frame, min(1.0, size[0] / s.width, size[1] / s.height))
            if self.wants_scope and (not clock or time.perf_counter() - scoped > SCOPE_S):
                scoped = time.perf_counter()
                w, h = stage.size
                self.scoped.emit(np.frombuffer(stage.read(), np.uint8).reshape(h, w, 4))
            if lines:
                painter.lines(lines, stage.size[0] / s.width)
            if self.window:
                stage.show(*size, BACK[dark], 1)
            self.drawn.emit(frame)
            for path in set(painter.broken) - told:
                told.add(path)
                self.failed.emit(path)


class Thumbs(QObject):
    """Small pictures of clips, made on a thread when they are asked for and kept."""
    came = Signal()
    HIGH, MOST, GRID = 64, 1500, 0.5

    def __init__(self) -> None:
        super().__init__()
        self._kept: OrderedDict[tuple, QImage] = OrderedDict()
        self._pixmaps: dict[tuple, QPixmap] = {}
        self._asked: OrderedDict[tuple, tuple[seq.Clip, float, tuple[int, int]]] = OrderedDict()
        self._on = True
        self._cond = threading.Condition()
        self._thread = threading.Thread(target=self._run, name="video thumbnails", daemon=True)
        self._thread.start()

    def get(self, c: seq.Clip, t: float, shape: tuple[int, int]) -> QPixmap | None:
        """The clip's picture at a second of its source in a frame as wide to high as `shape`, or None: it will `came`."""
        moment = 0.0 if c.kind != seq.FILE else max(0.0, math.floor(t / self.GRID) * self.GRID)
        key = (c.kind, c.source or c.data, moment, shape)
        pm = self._pixmaps.get(key)
        if pm is not None:
            return pm
        im = self._kept.get(key)
        if im is not None:
            if len(self._pixmaps) > self.MOST:
                self._pixmaps.clear()
            pm = self._pixmaps[key] = QPixmap.fromImage(im)
            return pm
        with self._cond:
            self._asked[key] = (c, moment, shape)
            self._asked.move_to_end(key)
            while len(self._asked) > 120:  # scrolled past long ago
                self._asked.popitem(last=False)
            self._cond.notify()
        return None

    def close(self) -> None:
        with self._cond:
            self._on = False
            self._cond.notify()
        self._thread.join(10)

    def _run(self) -> None:
        try:
            from reelport.stage import Stage
            stage = Stage(self.HIGH * 16 // 9, self.HIGH)
        except Exception:  # noqa: BLE001 - no graphics card: clips without pictures
            return
        painter = picture.Painter(stage)
        told = 0.0
        while True:
            with self._cond:
                while self._on and not self._asked:
                    self._cond.wait()
                if not self._on:
                    stage.close()
                    return
                key, (c, t, shape) = self._asked.popitem()  # the newest: that is where the eye is
                more = bool(self._asked)
            w, h = max(8, round(self.HIGH * shape[0] / shape[1])), self.HIGH
            one = replace(c, at=0, length=1, skip=0, start=t, speed=1.0, settings=(), blend="normal", look="", curves=(), key=None, mask="", off=False)
            s = seq.Sequence("", w, h, tracks=(seq.Track(clips=(one,)),))
            try:
                painter.draw(seq.Project((s,), s.id), s, 0)
                im = QImage(stage.read(), w, h, w * 4, QImage.Format_RGB32).copy()
            except Exception:  # noqa: BLE001 - an empty one, so it isn't asked for again and again
                im = QImage(w, h, QImage.Format_RGB32)
                im.fill(Qt.black)
            while len(self._kept) > self.MOST:
                self._kept.popitem(last=False)
            self._kept[key] = im
            while len(painter.open) > 4:
                painter._close(min(painter.open, key=lambda o: o.used))
            if not more or time.perf_counter() - told > 0.15:
                told = time.perf_counter()
                self.came.emit()


def corners(m: np.ndarray) -> list[tuple[float, float]]:
    return [(m[0, 0] * x + m[0, 1] * y + m[0, 2], m[1, 0] * x + m[1, 1] * y + m[1, 2]) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]


class Viewer(QWidget):
    """The window the renderer shows in. It maps the pointer to the sequence's pixels and turns drags into settings."""
    chosen = Signal(object)  # a clip was clicked on (its id or None)
    adjusted = Signal(int, dict, bool)  # a clip's settings while the hand moves, and at last (True)
    sampled = Signal(float, float)  # the place (0 to 1) clicked on while `sampling`
    resized = Signal()
    opened = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.native = QGuiApplication.platformName() == "windows"
        if self.native:
            # only this gets a window of its own (see where the window puts it)
            self.setAttribute(Qt.WA_DontCreateNativeAncestors)
            self.setAttribute(Qt.WA_NativeWindow)
            self.setAttribute(Qt.WA_PaintOnScreen)
            self.setAttribute(Qt.WA_NoSystemBackground)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setMinimumSize(320, 180)
        self.setAccessibleName("Picture")
        self.sequence = seq.new_sequence()
        self.frame = 0
        self.clip: seq.Clip | None = None  # the one the hand moves
        self.size_of: Callable[[seq.Clip], tuple[float, float]] = lambda c: (1920.0, 1080.0)
        self.sampling = False
        self._drag: dict | None = None
        self.guides: tuple = ()

    def paintEngine(self):
        return None if self.native else super().paintEngine()

    def paintEvent(self, e) -> None:
        pass

    def resizeEvent(self, e) -> None:
        self.resized.emit()

    def pixels(self) -> tuple[int, int]:
        k = self.devicePixelRatioF()
        return round(self.width() * k), round(self.height() * k)

    def _fit(self) -> tuple[float, float, float]:
        """(the widget's pixels for one of the sequence's, the picture's left, its top)."""
        s = self.sequence
        k = min(self.width() / s.width, self.height() / s.height)
        return k, (self.width() - s.width * k) / 2, (self.height() - s.height * k) / 2

    def at(self, pos) -> tuple[float, float]:
        k, x, y = self._fit()
        return (pos.x() - x) / k, (pos.y() - y) / k

    def _place(self, c: seq.Clip) -> np.ndarray:
        return picture.place(c, self.frame, self.size_of(c), self.sequence)

    def _movable(self, c: seq.Clip | None) -> bool:
        return c is not None and c.kind != seq.ADJUST and c.at <= self.frame < c.end and not c.off

    def lines(self) -> tuple:
        """The chosen clip's outline and handles, for the renderer: ((x0, y0), (x1, y1), width, colour) in the sequence's
        pixels."""
        if not self._movable(self.clip):
            return self.guides
        k = 1 / self._fit()[0]
        c = corners(self._place(self.clip))
        out = [(a, b, 1.5 * k, LINE) for a, b in zip(c, (*c[1:], c[0]), strict=True)]
        for x, y in c:
            out += [((x - 5 * k, y), (x + 5 * k, y), 10 * k, LINE), ((x - 3.5 * k, y), (x + 3.5 * k, y), 7 * k, GRIP)]
        return (*out, *self.guides)

    def under(self, x: float, y: float) -> seq.Clip | None:
        """The topmost clip at a place of the picture."""
        for t in reversed(self.sequence.tracks):
            if t.kind != seq.VIDEO or t.hidden or t.locked:
                continue
            c = t.at(self.frame)
            if self._movable(c) and self._inside(c, x, y):
                return c
        return None

    def _inside(self, c: seq.Clip, x: float, y: float) -> bool:
        m = self._place(c)
        if abs(np.linalg.det(m)) < 1e-9:
            return False
        u, v, _ = np.linalg.inv(m) @ (x, y, 1.0)
        return 0 <= u <= 1 and 0 <= v <= 1

    def _grip(self, x: float, y: float) -> str:
        """What a press there takes hold of: "size", "turn", "move" or nothing."""
        if not self._movable(self.clip):
            return ""
        k = 1 / self._fit()[0]
        far = min(math.dist((x, y), p) for p in corners(self._place(self.clip)))
        if far < 9 * k:
            return "size"
        if self._inside(self.clip, x, y):
            return "move"
        return "turn" if far < 30 * k else ""

    def mousePressEvent(self, e) -> None:
        x, y = self.at(e.position())
        if e.button() != Qt.LeftButton:
            return
        if self.sampling:
            self.sampled.emit(x / self.sequence.width, y / self.sequence.height)
            return
        how = self._grip(x, y)
        top = self.under(x, y)
        if how in ("", "move") and top is not None and (self.clip is None or top.id != self.clip.id):
            self.chosen.emit(top.id)  # the window answers with show_clip
            how = "move" if self.clip is not None and self.clip.id == top.id else ""
        elif not how:
            self.chosen.emit(None)
        if not how or self.clip is None:
            return
        c, f = self.clip, self.frame
        m = self._place(c)
        ax, ay = c.value("anchor_x", f) / 100, c.value("anchor_y", f) / 100
        about = (m[0, 0] * ax + m[0, 1] * ay + m[0, 2], m[1, 0] * ax + m[1, 1] * ay + m[1, 2])
        self._drag = {"how": how, "x": x, "y": y, "about": about, "id": c.id, "new": {},
                      "was": {n: c.value(n, f) for n in ("x", "y", "scale", "turn")}}

    def mouseMoveEvent(self, e) -> None:
        x, y = self.at(e.position())
        d = self._drag
        if d is None:
            shape = {"size": Qt.SizeFDiagCursor, "move": Qt.SizeAllCursor, "turn": Qt.PointingHandCursor}.get("" if self.sampling else self._grip(x, y))
            self.setCursor(Qt.CrossCursor if self.sampling else shape or Qt.ArrowCursor)
            return
        was, (cx, cy) = d["was"], d["about"]
        free = bool(e.modifiers() & Qt.AltModifier)
        self.guides = ()
        if d["how"] == "move":
            nx, ny = was["x"] + x - d["x"], was["y"] + y - d["y"]
            if e.modifiers() & Qt.ShiftModifier:
                nx, ny = (nx, was["y"]) if abs(x - d["x"]) > abs(y - d["y"]) else (was["x"], ny)
            if not free:
                nx, ny = self._snap(d, nx, ny)
            d["new"] = {"x": nx, "y": ny}
        elif d["how"] == "size":
            k = math.dist((x, y), (cx, cy)) / max(math.dist((d["x"], d["y"]), (cx, cy)), 1e-6)
            size = was["scale"] * k
            d["new"] = {"scale": 100.0 if not free and abs(size - 100) < 1.5 else size}
        else:
            turn = was["turn"] + math.degrees(math.atan2(y - cy, x - cx) - math.atan2(d["y"] - cy, d["x"] - cx))
            turn = was["turn"] + (turn - was["turn"] + 180) % 360 - 180
            step = 15.0 if e.modifiers() & Qt.ShiftModifier else 90.0
            near = round(turn / step) * step
            d["new"] = {"turn": near if step == 15.0 or not free and abs(turn - near) < 2 else turn}
        self.adjusted.emit(d["id"], d["new"], False)

    def _snap(self, d: dict, nx: float, ny: float) -> tuple[float, float]:
        """The middle and the edges of the frame pull the picture's own."""
        s, reach = self.sequence, 7 / self._fit()[0]
        c = replace(self.clip, settings=tuple(p for p in self.clip.settings if p[0] not in ("x", "y"))).with_setting("x", nx).with_setting("y", ny)
        m = picture.place(c, self.frame, self.size_of(c), s)
        box = np.array(corners(m))
        lo, hi = box.min(0), box.max(0)
        out, guides, wide = [nx, ny], [], 1.2 / self._fit()[0]
        for axis, far in ((0, s.width), (1, s.height)):
            best = None
            for mine in (lo[axis], (lo[axis] + hi[axis]) / 2, hi[axis]):
                for there in (0, far / 2, far):
                    if abs(there - mine) < reach and (best is None or abs(there - mine) < abs(best[0])):
                        best = there - mine, there
            if best:
                out[axis] += best[0]
                at = min(max(best[1], wide / 2), far - wide / 2)
                guides.append(((at, 0), (at, s.height), wide, LINE) if axis == 0 else ((0, at), (s.width, at), wide, LINE))
        self.guides = tuple(guides)
        return out[0], out[1]

    def mouseReleaseEvent(self, e) -> None:
        d, self._drag = self._drag, None
        self.guides = ()
        if d and d["new"]:
            self.adjusted.emit(d["id"], d["new"], True)

    def mouseDoubleClickEvent(self, e) -> None:
        c = self.under(*self.at(e.position()))
        if c:
            self.opened.emit(c.id)
