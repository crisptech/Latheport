"""The sound editor's window (M19b, first piece): open a sound file, see all of it as a waveform, zoom and scroll,
select with the mouse, play it (Space), delete what is selected, fade, change the level or normalise it, undo
and redo, run it through the effects rack (rackpanel.py: equaliser, compressor, limiter, heard as it plays and
written by Save), and save as WAV. The file opened is never written:
edits are model.Timeline's list over it, and Save as writes a new file.

`python -m latheport.sound.window [file]` opens it alone, for trying it."""

from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
from PySide6.QtCore import (
    QEventLoop,
    QLine,
    QObject,
    QRectF,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
    qRgb,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import ask, textsize, theme
from ..chrome import CaptionButtons, Frameless
from . import (
    analysis,
    bars,
    denoise,
    echo,
    loudness,
    meters,
    model,
    resample,
    restore,
    saving,
    spectral,
    speed,
)
from . import rack as fxrack
from .jobs import Maker
from .levels import LevelsPanel
from .play import Playback
from .rackpanel import RackPanel

_OPEN: list[SoundWindow] = []
RULER = 22  # pixels of time ruler above the waveform
GAP = 2  # pixels left free above and below each channel's lane
NORMAL_DB = -1.0  # Normalise's target peak, in dB below full scale
STEP_DB = 3.0  # Louder and Quieter
RATES = (8000, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 192000)
LESS_NOISE = (6.0, 12.0, 24.0)  # Reduce noise: how many dB
LOUDNESS = ((-14.0, "streaming"), (-23.0, "EBU R 128"))  # Loudness to: targets in LUFS


def clock(seconds: float, fine: bool = False, whole: bool = False) -> str:
    """1:02:03.5, 2:03.4, 0:03.456 (more decimals when `fine`, none when `whole`)."""
    neg = seconds < 0
    s = abs(seconds)
    h, rest = divmod(s, 3600)
    m, sec = divmod(rest, 60)
    text = f"{sec:06.3f}" if fine else f"{int(sec):02d}" if whole else f"{sec:04.1f}"
    out = f"{int(h)}:{int(m):02d}:{text}" if h >= 1 else f"{int(m)}:{text}"
    return ("-" if neg else "") + out


_CLIPBOARD: dict = {}  # what Copy took: window, rate, channels, clips


class Opener(QThread):
    progress = Signal(float)
    opened = Signal(object)
    failed = Signal(str)

    def __init__(self, path: str, scratch: Path):
        super().__init__()
        self.path, self.scratch = path, scratch

    def run(self):
        try:
            self.opened.emit(model.open_source(self.path, self.scratch, progress=self.progress.emit))
        except Exception as e:  # noqa: BLE001 - every failure is shown in the window
            self.failed.emit(str(e) or type(e).__name__)


class Saver(QThread):
    progress = Signal(float)
    done = Signal(str)

    def __init__(self, tl: model.Timeline, out: str, kind: saving.Kind, scratch: Path, rack: tuple = ()):
        super().__init__()
        self.tl, self.out, self.kind, self.rack = tl.snapshot(), out, kind, rack  # edits go on meanwhile
        self.scratch = scratch

    def run(self):
        try:
            saving.write(self.tl, self.out, self.kind, self.scratch, self.rack, self.progress.emit)
            self.done.emit("")
        except Exception as e:  # noqa: BLE001
            self.done.emit(str(e) or type(e).__name__)


ask_save = ask.save_first


class Measurer(QThread):
    """Integrated loudness of timeline frames a..b, off the window's thread."""
    progress = Signal(float)
    measured = Signal(float)

    failed = Signal(str)

    def __init__(self, tl: model.Timeline, a: int, b: int):
        super().__init__()
        self.tl, self.a, self.b = tl.snapshot(), a, b

    def run(self):
        try:
            self.measured.emit(loudness.of_timeline(self.tl, self.a, self.b, progress=self.progress.emit))
        except Exception as e:  # noqa: BLE001 - said in the window
            self.failed.emit(str(e) or type(e).__name__)


def draw_ruler(p: QPainter, w: int, t: dict, rate: int, start: float, per: float):
    """Times along the top RULER pixels, for a view from frame `start` at `per` frames a pixel."""
    span = per * w / rate
    steps = (0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900,
             1800, 3600)
    step = next((s for s in steps if span / s <= w / 90), steps[-1])
    p.setPen(QColor(t["muted"]))
    first = int(start / rate / step) * step
    k = 0
    while True:
        sec = first + k * step
        x = (sec * rate - start) / per
        if x > w:
            break
        if x >= 0:
            p.drawLine(int(x), RULER - 6, int(x), RULER - 1)
            p.drawText(int(x) + 3, RULER - 8, clock(sec, fine=step < 0.1, whole=step >= 1))
        k += 1
    p.setPen(QColor(t["border"]))
    p.drawLine(0, RULER - 1, w, RULER - 1)


class Pictures(QObject):
    """Makes the spectral view's pictures on a thread of its own, the newest one asked for only. `image` is the last
    one made and `shows` the (first frame, frames per pixel) it was made for."""
    ready = Signal()
    BOTTOM_DB, TOP_DB = -80.0, -5.0  # under the loudest sample, what is drawn empty and full

    def __init__(self):
        super().__init__()
        self._pool = ThreadPoolExecutor(1, "spectral view")
        self._wanted: tuple | None = None
        self.image: QImage | None = None
        self.shows = (0.0, 1.0)
        self._done: tuple | None = None

    def ask(self, tl: model.Timeline, start: float, per: float, columns: int, rows: int, peak_db: float):
        key = (id(tl.clips), start, per, columns, rows, peak_db)
        if key in (self._wanted, self._done) and self._wanted in (None, key):
            return
        self._wanted = key
        self._pool.submit(self._make, key, tl.snapshot())

    def _make(self, key: tuple, tl: model.Timeline):
        _, start, per, columns, rows, peak_db = key
        if self._wanted != key:
            return
        db = spectral.picture(tl, start, per, columns, rows, lambda: self._wanted != key)
        if db is None:
            return
        low = peak_db + self.BOTTOM_DB
        v = np.clip((db - low) / (self.TOP_DB - self.BOTTOM_DB) * 255, 0, 255).astype(np.uint8)
        v = np.ascontiguousarray(v.reshape(-1, columns))
        image = QImage(v.data, columns, len(v), columns, QImage.Format_Indexed8).copy()
        if self._wanted == key:
            self.image, self.shows, self._done, self._wanted = image, (start, per), key, None
            self.ready.emit()

    def forget(self):
        self._wanted = self._done = self.image = None

    def close(self):
        self.forget()
        self._pool.shutdown()


def spectral_colours(t: dict) -> list[int]:
    """256 colours from nothing (the surface) through the accent to the text's colour, so louder is always further
    from the background, in light and dark."""
    stops = [QColor(t[k]) for k in ("surface", "accent_soft", "accent", "text")]
    at = (0.0, 0.25, 0.72, 1.0)
    out = []
    for i in range(256):
        f = i / 255
        k = next(j for j in range(1, 4) if f <= at[j])
        w = (f - at[k - 1]) / (at[k] - at[k - 1])
        c0, c1 = stops[k - 1], stops[k]
        out.append(qRgb(*(round(x + (y - x) * w) for x, y in zip(c0.getRgb()[:3], c1.getRgb()[:3]))))
    return out


def hertz(hz: float) -> str:
    return f"{hz / 1000:.3g} kHz" if hz >= 1000 else f"{hz:.0f} Hz"


class WaveView(QWidget):
    """The timeline's waveform, or (`spectral`) its sound by time and pitch: one lane per channel, a time ruler, the
    selection and the cursor. The wheel scrolls, Ctrl+wheel zooms at the pointer, a drag selects; in the spectral view
    a drag that also goes up or down selects a box, a span of pitches (`band`, in Hz) as well."""
    changed = Signal()  # the selection, cursor or view moved
    placed = Signal()  # the marker of the time was let go

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(160)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.tl: model.Timeline | None = None
        self.start = 0.0  # first frame shown
        self.per = 1.0  # frames per pixel
        self.cursor = 0
        self.sel: tuple[int, int] | None = None
        self._anchor: int | None = None
        self.head: int | None = None  # where playback is, while it plays
        self.held = False  # the marker of the time is in the hand
        self.away = False  # scrolled elsewhere while it plays: left alone until what plays is in sight again
        self._choosing = False  # the right button chooses a stretch on the ruler
        self._y = 0.0  # where a drag is
        self.pull = bars.Pull(self, self._drag_to)
        self.spectral = False
        self.band: tuple[float, float] | None = None
        self._anchor_y = 0.0
        self._peak_db = 0.0
        self._drawn: tuple | None = None  # (clips, view, pixmap): the waveform as last drawn
        self.pictures = Pictures()
        self.pictures.ready.connect(self.update)

    def set_timeline(self, tl: model.Timeline | None):
        self.tl = tl
        self.cursor, self.sel, self.band, self.head = 0, None, None, None
        self._drawn = None
        self.pictures.forget()
        if tl is not None:
            self._peak_db = 20 * math.log10(max(tl.peak(), 1e-3))
        self.fit()

    def set_spectral(self, on: bool):
        self.spectral, self.band = on, None
        self.update()
        self.changed.emit()

    def hz_of(self, y: float) -> float:
        """The pitch at a height in the window (within its lane)."""
        lane = (self.height() - RULER) / self.tl.channels
        return spectral.hz_at(1 - (max(y - RULER, 0) % lane) / lane, self.tl.rate)

    def fit(self):
        """The whole timeline in the window."""
        if self.tl is not None:
            self.start = 0.0
            self.per = max(len(self.tl), 1) / max(self.width(), 1)
        self.update()
        self.changed.emit()

    def frames_shown(self) -> float:
        return self.per * max(self.width(), 1)

    def frame_at(self, x: float) -> int:
        n = len(self.tl) if self.tl is not None else 0
        return int(min(max(self.start + x * self.per, 0), n))

    def x_of(self, frame: float) -> float:
        return (frame - self.start) / self.per

    def go(self, frame: int):
        """The cursor at `frame`, nothing selected, with it in sight."""
        self.cursor, self._anchor, self.sel, self.band = frame, frame, None, None
        if not self.start <= frame <= self.start + self.frames_shown():
            self.start = frame - self.frames_shown() * 0.95
        self._clamp()

    def zoom(self, factor: float, at_x: float | None = None):
        """factor > 1 zooms in, keeping the frame under at_x (default: the middle) where it is."""
        if self.tl is None:
            return
        x = self.width() / 2 if at_x is None else at_x
        pin = self.start + x * self.per
        most = max(len(self.tl), 1) / max(self.width(), 1)
        self.per = min(max(self.per / factor, 1 / 64), max(most, 1 / 64))
        self.start = pin - x * self.per
        self._clamp()

    def follow(self, frame: int):
        """Moves the play head to `frame`, turning the page when it runs off the right edge."""
        self.head = frame
        x = self.x_of(frame)
        inside = 0 <= x <= self.width()
        self.away = self.away and not inside
        if not inside and not self.away and not self.held:
            self.start = frame - self.frames_shown() * 0.05
            self._clamp()
        else:
            self.update()

    def look(self, start: float):
        """Shows it from frame `start` on."""
        self.start, self.away = start, True
        self._clamp()

    def scroll(self, pixels: float):
        self.look(self.start + pixels * self.per)

    slide = scroll

    def shown_time(self) -> int:
        """Where the marker is: at what plays, or at the cursor."""
        return self.cursor if self.held or self.head is None else self.head

    def _clamp(self):
        n = len(self.tl) if self.tl is not None else 0
        self.start = min(max(self.start, 0.0), max(n - self.frames_shown(), 0.0))
        self.update()
        self.changed.emit()

    def resizeEvent(self, e):
        if self.tl is not None and self.start == 0 and self.per * e.oldSize().width() >= len(self.tl) - 1:
            self.per = max(len(self.tl), 1) / max(self.width(), 1)  # a fitted view stays fitted
        super().resizeEvent(e)

    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120 or e.angleDelta().x() / 120
        if e.modifiers() & Qt.ControlModifier:
            self.zoom(1.25 ** steps, e.position().x())
        else:
            self.scroll(-steps * self.width() / 8)

    def mousePressEvent(self, e):
        if self.tl is None:
            return
        f = self.frame_at(e.position().x())
        ruler = e.position().y() < RULER
        if ruler and e.button() == Qt.RightButton:
            self._anchor, self._anchor_y, self._choosing = f, e.position().y(), True
        if e.button() != Qt.LeftButton:
            return
        self.held = ruler and not e.modifiers() & Qt.ShiftModifier
        if e.modifiers() & Qt.ShiftModifier:
            a = self._anchor if self._anchor is not None else self.cursor
            self.sel = (min(a, f), max(a, f)) if a != f else None
        else:
            self._anchor, self.cursor, self.sel, self.band = f, f, None, None
            self._anchor_y = e.position().y()
        self.update()
        self.changed.emit()

    def mouseMoveEvent(self, e):
        if self.tl is None or self._anchor is None or not (e.buttons() & (Qt.RightButton if self._choosing else Qt.LeftButton)):
            return
        self._y = e.position().y()
        self.pull.at(e.position().x())

    def _drag_to(self, x: float):
        f = self.frame_at(x)
        if self.held:
            self.cursor = f
        else:
            self.sel = (min(self._anchor, f), max(self._anchor, f)) if f != self._anchor else None
            self.band = self._band_to(self._y) if self.spectral and self.sel else None
            if self._choosing and self.sel:
                self.cursor = self.sel[0]
        self.update()
        self.changed.emit()

    def mouseReleaseEvent(self, e):
        self.pull.stop()
        if self._choosing:
            QTimer.singleShot(0, self, self._chosen)  # the menu is asked for right after the button comes up
        if self.held:
            self.held = False
            self.placed.emit()

    def _chosen(self):
        self._choosing = False

    def wants_menu(self) -> bool:
        """Whether a right click is one, and not a stretch chosen on the ruler."""
        return not self._choosing

    def _band_to(self, y: float) -> tuple[float, float] | None:
        """The pitches from where the drag began to height y, within the lane it began in; None for a drag that keeps
        level, which takes every pitch."""
        if abs(y - self._anchor_y) < 8 or self._anchor_y < RULER:
            return None
        lane = (self.height() - RULER) / self.tl.channels
        k = int((self._anchor_y - RULER) / lane)
        y = min(max(y, RULER + k * lane), RULER + (k + 1) * lane - 1)
        lo, hi = sorted((self.hz_of(self._anchor_y), self.hz_of(y)))
        return lo, hi

    def _paint_spectral(self, p: QPainter, w: int, h: int, lane: float, t: dict):
        ch, rate = self.tl.channels, self.tl.rate
        rows = max(1, round(lane) - 1)
        self.pictures.ask(self.tl, self.start, self.per, w, rows, self._peak_db)
        image = self.pictures.image
        if image is not None:  # the last one made, moved and stretched to where it belongs until the new one comes
            image.setColorTable(spectral_colours(t))
            start, per = self.pictures.shows
            each = image.height() / ch
            for c in range(ch):
                p.drawImage(QRectF(self.x_of(start), RULER + c * lane, image.width() * per / self.per, lane - 1),
                            image, QRectF(0, c * each, image.width(), each))
        if self.sel is not None:
            x0, x1 = self.x_of(self.sel[0]), self.x_of(self.sel[1])
            fill = QColor(t["text"])
            fill.setAlpha(40)
            p.setPen(QPen(QColor(t["text"]), 1))
            for c in range(ch):
                lo, hi = (0.0, 1.0) if self.band is None else (spectral.y_of(f, rate) for f in self.band)
                box = QRectF(x0, RULER + (c + 1 - hi) * lane, max(x1 - x0, 1), max((hi - lo) * lane - 1, 1))
                p.fillRect(box, fill)
                if self.band is not None:
                    p.drawRect(box)
        f = p.font()
        f.setPointSizeF(7.5)
        p.setFont(f)
        back = QColor(t["surface"])
        back.setAlpha(170)
        for c in range(ch):
            for hz in (100, 1000, 5000, 10000):
                if hz < rate / 2:
                    y = RULER + (c + 1 - spectral.y_of(hz, rate)) * lane
                    tag = QRectF(2, y - 7, p.fontMetrics().horizontalAdvance(hertz(hz)) + 6, 14)
                    p.fillRect(tag, back)
                    p.setPen(QColor(t["muted"]))
                    p.drawText(tag, Qt.AlignCenter, hertz(hz))
        p.setFont(self.font())

    def paintEvent(self, e):
        t = theme.THEME
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(t["bg"]))
        if self.tl is None or not len(self.tl):
            p.setPen(QColor(t["muted"]))
            p.drawText(self.rect(), Qt.AlignCenter, "Open a sound file, or drop one here")
            return
        ch = self.tl.channels
        lane = (h - RULER) / ch
        if self.spectral:
            self._paint_spectral(p, w, h, lane, t)
        else:
            self._paint_wave(p, w, h, lane, t)
        self._ruler(p, w, t)
        if self.head is not None and 0 <= (x := self.x_of(self.cursor)) <= w:
            bars.time_line(p, x, RULER, h, True)
        if 0 <= (x := self.x_of(self.shown_time())) <= w:
            bars.time_line(p, x, RULER, h)
            bars.flag(p, x)

    def _paint_wave(self, p: QPainter, w: int, h: int, lane: float, t: dict):
        for c in range(self.tl.channels):
            p.fillRect(QRectF(0, RULER + c * lane + GAP, w, lane - 2 * GAP), QColor(t["surface"]))
        if self.sel is not None:
            x0, x1 = self.x_of(self.sel[0]), self.x_of(self.sel[1])
            for c in range(self.tl.channels):
                p.fillRect(QRectF(x0, RULER + c * lane + GAP, max(x1 - x0, 1), lane - 2 * GAP), QColor(t["accent_soft"]))
        key = (self.start, self.per, w, h, t["accent"], t["border"], self.devicePixelRatioF())
        if self._drawn is None or self._drawn[0] is not self.tl.clips or self._drawn[1] != key:
            self._drawn = (self.tl.clips, key, self._draw_wave(w, h, lane, t))  # kept: the play head moves 30 times a second
        p.drawPixmap(0, 0, self._drawn[2])
        if self.tl.channels > 1:  # which side each lane is
            p.setPen(QColor(t["muted"]))
            for c in range(self.tl.channels):
                name = "LR"[c] if self.tl.channels == 2 else str(c + 1)
                p.drawText(QRectF(8, RULER + c * lane + GAP + 4, 40, 16), Qt.AlignLeft | Qt.AlignVCenter, name)

    def _draw_wave(self, w: int, h: int, lane: float, t: dict) -> QPixmap:
        ratio = self.devicePixelRatioF()
        made = QPixmap(round(w * ratio), round(h * ratio))
        made.setDevicePixelRatio(ratio)
        made.fill(Qt.transparent)
        p = QPainter(made)
        v = self.tl.view(self.start, self.start + self.frames_shown(), w)
        for c in range(self.tl.channels):
            mid = RULER + lane * (c + 0.5)
            half = lane * 0.45
            p.setPen(QPen(QColor(t["border"]), 1))
            p.drawLine(0, int(mid), w, int(mid))
            p.setPen(QPen(QColor(t["accent"]), 1))
            lo, hi = v[:, c, 0], v[:, c, 1]
            top, bottom = (mid - hi * half).astype(int).tolist(), (mid - lo * half).astype(int).tolist()
            p.drawLines([QLine(x, top[x], x, bottom[x]) for x in np.flatnonzero((lo != 0) | (hi != 0)).tolist()])
        p.end()
        return made

    def _ruler(self, p: QPainter, w: int, t: dict):
        draw_ruler(p, w, t, self.tl.rate, self.start, self.per)


class SoundWindow(Frameless, QWidget):
    def __init__(self, path: str | None = None):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Sound editor - Latheport")
        self.resize(1200, 640)
        self.setMinimumHeight(360)  # as narrow as its tools allow
        self.setAcceptDrops(True)
        self.scratch = Path(tempfile.mkdtemp(prefix="latheport-sound-"))
        self.source: model.Source | None = None
        self.tl: model.Timeline | None = None
        self.path: str | None = None
        self._job: QThread | None = None
        self._saved: tuple = ()  # what was saved last, or opened (see _state)
        self._handed: tuple | None = None  # for a video's clip: the file it came as, where it goes, who takes it
        self.note = ""  # what the last save said, shown until the next edit
        self.spectrum: analysis.SpectrumWindow | None = None
        self._kind = (48000, 2)  # the rate and channels the view and rack are set for
        self.noise: denoise.Print | None = None  # what Learn the noise found
        self.playback = Playback()
        self._tick = QTimer(self)
        self._tick.setInterval(30)
        self._tick.timeout.connect(self._follow)
        self._build()
        self.frameless(self.header, self.caption)
        self.set_dark(theme.is_dark())
        _OPEN.append(self)
        self.destroyed.connect(lambda *_: _OPEN.remove(self) if self in _OPEN else None)
        if QGuiApplication.instance() is not None:  # the window follows Windows' light or dark mode
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_theme)
        if path:
            self.open(path)
        self._refresh()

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
        self.open_button = bars.tool(bar, "Open…", "Open a sound file (Ctrl+O)", self.choose_file)
        self.save_button = bars.tool(bar, "Save as…", "Save the sound as a new file: WAV, FLAC, MP3, M4A, Opus or Ogg (Ctrl+Shift+S)", self.choose_save)
        self.back_button = bars.tool(bar, "Use in the video", "Put the sound as it is now in the place of the clip's", self.use_back)
        self.back_button.hide()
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
        self.play_button = bars.tool(bar, "Play", "Play from the cursor, or the selection (Space)", self.play, sign="play")
        self.end_button = bars.tool(bar, "", "To the end (End)", lambda: self.go(len(self.tl) if self.tl is not None else 0), sign="end")
        bars.divider(bar)
        self.time, self.length = bars.times(bar)
        bars.divider(bar)
        self.edit_button = bars.tool(bar, "Edit ▾", "Cut, copy, paste, keep or silence (also with the right button)",
                                      lambda: None)
        self.edit_button.setPopupMode(QToolButton.InstantPopup)
        edit = QMenu(self.edit_button)
        edit.aboutToShow.connect(lambda: self.fill_edit_menu(edit))
        self.edit_button.setMenu(edit)
        self.effects_button = bars.tool(bar, "Effects ▾", "Fades, level and normalise, on the selection", lambda: None)
        self.effects_button.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.effects_button)
        self.fx_actions = {
            "fade_in": menu.addAction("Fade in", lambda: self.effect("fade_in")),
            "fade_out": menu.addAction("Fade out", lambda: self.effect("fade_out")),
            "normalise": menu.addAction(f"Normalise to {NORMAL_DB:g} dB", lambda: self.effect("normalise")),
            "louder": menu.addAction(f"Louder ({STEP_DB:+g} dB)", lambda: self.effect("louder")),
            "quieter": menu.addAction(f"Quieter ({-STEP_DB:+g} dB)", lambda: self.effect("quieter")),
        }
        self.fx_actions["heal"] = menu.addAction("Heal\tH", self.heal)
        self.fx_actions["heal"].setToolTip("Bring the box down to the level around it")
        menu.addSeparator()
        self.fx_actions["learn"] = menu.addAction("Learn the noise (select only noise)", self.learn_noise)
        for db in LESS_NOISE:
            self.fx_actions[f"noise{db:g}"] = menu.addAction(f"Reduce the noise by {db:g} dB",
                                                             lambda d=db: self.reduce_noise(d))
        menu.addSeparator()
        self.fx_actions["speed"] = menu.addAction("Speed and pitch…", self.ask_speed)
        menu.addSeparator()
        self.fx_actions["mend_clicks"] = menu.addAction("Take out clicks", lambda: self.mend("clicks"))
        self.fx_actions["mend_clipping"] = menu.addAction("Rebuild clipped peaks", lambda: self.mend("clipping"))
        self.fx_actions["mend_hum"] = menu.addAction("Take out mains hum", lambda: self.mend("hum"))
        self.fx_actions["mend_some"] = menu.addAction("Less room echo", lambda: self.less_echo("some"))
        self.fx_actions["mend_more"] = menu.addAction("Much less room echo (for speech)", lambda: self.less_echo("more"))
        menu.addSeparator()
        for target, what in LOUDNESS:
            self.fx_actions[f"loudness{target:g}"] = menu.addAction(
                f"Loudness to {target:g} LUFS ({what})", lambda t=target: self.to_loudness(t))
        self.effects_button.setMenu(menu)
        bars.divider(bar)
        self.rack_button = bars.tool(bar, "Rack", "Equaliser, compressor and limiter, heard as it plays and saved",
                                      self.toggle_rack)
        self.rack_button.setCheckable(True)
        self.spectral_button = bars.tool(bar, "Spectrum", "See the sound by pitch; drag a box to change just that (S)",
                                          self.toggle_spectral)
        self.spectral_button.setCheckable(True)
        self.levels_button = bars.tool(bar, "Levels", "Level while it plays, and loudness readings (L)", self.toggle_levels)
        self.levels_button.setCheckable(True)
        bar.addStretch(1)
        bars.divider(bar)
        self.zoom_out = bars.tool(bar, "−", "Zoom out (Ctrl+wheel, or -)", lambda: self.wave.zoom(0.5))
        self.zoom_in = bars.tool(bar, "+", "Zoom in (Ctrl+wheel, or +)", lambda: self.wave.zoom(2))
        self.fit_button = bars.tool(bar, "Whole", "See all of it (0)", lambda: self.wave.fit())
        root.addWidget(self.tools)
        self.wave = WaveView()
        self.wave.changed.connect(self._refresh)
        self.wave.setContextMenuPolicy(Qt.CustomContextMenu)
        self.wave.customContextMenuRequested.connect(lambda at: self.wave.wants_menu() and edit.popup(self.wave.mapToGlobal(at)))
        self.wave.placed.connect(self._placed)
        self.along = bars.Along()
        self.along.slid.connect(self.wave.look)
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        middle = QVBoxLayout()
        middle.setSpacing(0)
        middle.addWidget(self.wave, 1)
        middle.addWidget(self.along)
        body.addLayout(middle, 1)
        self.levels = LevelsPanel()
        self.levels.hide()
        self.levels.measure.connect(self.measure)
        body.addWidget(self.levels)
        root.addLayout(body, 1)
        self.rack_panel = RackPanel()
        self.rack_panel.hide()
        self.rack_panel.changed.connect(self._rack_changed)
        self.rack_panel.apply.connect(self.apply_rack)
        root.addWidget(self.rack_panel)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setAttribute(Qt.WA_StyledBackground)
        self.status.setContentsMargins(14, 4, 14, 6)
        root.addWidget(self.status)
        for keys, slot in ((QKeySequence.Open, self.choose_file), (QKeySequence("Ctrl+Shift+S"), self.choose_save),
                           (QKeySequence.Undo, self.undo), (QKeySequence("Ctrl+Y"), self.redo),
                           (QKeySequence.Delete, self.delete_selection), (QKeySequence("+"), lambda: self.wave.zoom(2)),
                           (QKeySequence("-"), lambda: self.wave.zoom(0.5)), (QKeySequence("0"), lambda: self.wave.fit()),
                           (QKeySequence(Qt.Key_Home), lambda: self.go(0)),
                           (QKeySequence(Qt.Key_End), lambda: self.go(len(self.tl) if self.tl is not None else 0)),
                           (QKeySequence(Qt.Key_Space), self.play), (QKeySequence.Cut, self.cut),
                           (QKeySequence.Copy, self.copy), (QKeySequence.Paste, self.paste),
                           (QKeySequence.SelectAll, self.select_all), (QKeySequence("S"), self.toggle_spectral),
                           (QKeySequence("L"), self.toggle_levels), (QKeySequence("H"), self.heal), (QKeySequence("F"), self.analyse), (QKeySequence(Qt.Key_Escape), self.select_none)):
            QShortcut(keys, self, slot)

    def set_dark(self, dark: bool):
        t = theme.palette(dark)
        theme.THEME.update(t)
        self.setStyleSheet(
            f"SoundWindow, QWidget#header {{ background: {t['bg']}; }}"
            + bars.style_for(t) + self.rack_panel.style_for(t) + self.levels.style_for(t))
        bars.draw_all(self)
        bars.steady(self.play_button, "Play", "Stop")
        self.rack_panel.update()
        self.levels.bars.update()
        self.caption.update()
        self.wave.update()

    def _follow_theme(self, *_args):
        self.set_dark(theme.is_dark())

    # ---------------------------------------------------------------- opening and saving

    def choose_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Open a sound file", "",
                                           "Sound files (*.wav *.flac *.mp3 *.m4a *.aac *.ogg *.opus *.wma *.aif *.aiff);;"
                                           "Every file (*)")
        if f:
            self.open(f)

    def open(self, path: str):
        if self._job is not None and self._job.isRunning():
            return
        if not self._may_leave():
            return
        self.stop()
        self.status.setText(f"Opening {Path(path).name}…")
        job = Opener(path, self.scratch)
        job.progress.connect(lambda f: self.status.setText(f"Opening {Path(path).name}… {f:.0%}"))
        job.opened.connect(lambda s: self._opened(path, s))
        job.failed.connect(lambda e: self.status.setText(f"Can't open {Path(path).name}: {e}"))
        self._start(job)

    def _opened(self, path: str, source: model.Source):
        self.path, self.source = path, source
        self.note = ""
        self.tl = model.Timeline(source)
        self._saved = self._state()
        self.back_button.setVisible(self._handed is not None and self._handed[0] == path)
        self._kind = (source.rate, source.channels)
        self.rack_panel.set_rate(source.rate)
        if self.noise is not None and (self.noise.rate, len(self.noise.power)) != (source.rate, source.channels):
            self.noise = None
        self.wave.set_timeline(self.tl)
        self.title.setText(Path(path).name)
        self._refresh()

    def _start(self, job: QThread):
        """Runs `job` off the window's thread; what would get in its way is disabled until it is done."""
        job.finished.connect(self._job_done)
        self._job = job
        job.start()
        self._refresh()

    def _job_done(self):
        self._job = None
        self._refresh()

    def choose_save(self):
        if self.tl is None:
            return
        own = "flac" if self.path and self.path.lower().endswith(".flac") else "wav"
        kind = saving.kind_of(f"x.{own}", bits=self._own_bits())
        start = str(Path(self.path).with_name(f"{Path(self.path).stem} (edited).{own}")) if self.path else ""
        if self._handed is not None and self._handed[0] == self.path:
            start = f"{Path(self.path).stem} (edited).{own}"  # it was opened from this window's own folder
        f, chosen = QFileDialog.getSaveFileName(self, "Save the sound as", start, saving.FILTERS, kind.filter)
        if f:
            self.save(saving.named(f, chosen), chosen=chosen)

    def _own_bits(self) -> int:
        """The bits the sound was stored with (so nothing is lost), or 16 when that says nothing."""
        dt = self.source.frames.dtype if self.source is not None else None
        bits = {"<i2": 16, "<i4": 32, "<f4": -32}.get(dt.str.replace("=", "<") if dt is not None else "", 16)
        if self.source is not None and dt == "float32" and self.source.bits in (16, 24):
            return self.source.bits  # decoded from 16 or 24-bit: back to that
        return bits

    def save(self, out: str, bits: int | None = None, chosen: str = ""):
        """Writes the timeline to `out` as the kind `chosen` in the dialog, else as its name ends, at `bits` (the
        sound's own when not given). The source itself is never the target."""
        if self.tl is None or (self._job is not None and self._job.isRunning()):
            return
        if self.path and os.path.exists(out) and os.path.samefile(out, self.path):
            self.status.setText("Save under another name: the file opened is never written over")
            return
        try:
            kind = saving.kind_of(out, chosen, self._own_bits() if bits is None else bits)
        except ValueError as e:
            self.note = f"Can't save: {e}"
            self._refresh()
            return
        job = Saver(self.tl, out, kind, self.scratch, self.rack_panel.rack)
        job.progress.connect(lambda f: self.status.setText(f"Saving… {f:.0%}"))
        state = self._state()

        def done(e: str):
            self.note = f"Can't save: {e}" if e else f"Saved {Path(out).name}"
            if not e:
                self._saved = state
        job.done.connect(done)
        self._start(job)

    def _state(self) -> tuple:
        """What a save would write. (The clips themselves are kept, so no other edit can pass for them.)"""
        rack = self.rack_panel.rack
        return (self.tl.clips, rack if fxrack.active(rack) else ()) if self.tl is not None else ()

    def _may_leave(self) -> bool:
        """Asks about changes that aren't saved; whether they may go."""
        if self.tl is None or self._state() == self._saved or not self.isVisible():
            return True
        back = self.back_button.isVisibleTo(self)
        answer = ask_save(self, "Use the changes in the video?" if back else f"Save the changes to {Path(self.path).name if self.path else 'the sound'}?",
                          "Use in the video" if back else "Save as…")
        if answer == "save":
            if self._busy():
                return False
            self.use_back() if back else self.choose_save()
            while self._job is not None:  # written before the window (or the sound) goes
                QApplication.processEvents(QEventLoop.WaitForMoreEvents, 50)
            return self._state() == self._saved
        return answer == "discard"

    # ---------------------------------------------------------------- a clip of the video editor

    def hand(self, path: str, where: Callable[[], Path], take: Callable[[str, float], str]):
        """Opens the sound of a video's clip. "Use in the video" writes it as it is then to `where()`, and `take` (the file,
        its seconds) puts it into the video and says how that went."""
        self._handed = (path, where, take)
        self.open(path)

    def use_back(self):
        if self._handed is None or self.tl is None or not len(self.tl) or self._busy():
            return
        _, where, take = self._handed
        self.stop()
        try:
            out = where()
        except OSError as e:
            self.note = f"Can't save: {e}"
            self._refresh()
            return
        state, seconds = self._state(), len(self.tl) / self.tl.rate
        job = Saver(self.tl, str(out), saving.kind_of("x.wav", bits=-32), self.scratch, self.rack_panel.rack)
        job.progress.connect(lambda f: self.status.setText(f"Saving… {f:.0%}"))

        def done(e: str):
            self.note = f"Can't save: {e}" if e else take(str(out), seconds)
            if not e:
                self._saved = state
        job.done.connect(done)
        self._start(job)

    # ---------------------------------------------------------------- the rack

    def toggle_rack(self):
        self.rack_panel.setVisible(not self.rack_panel.isVisible())
        self.rack_button.setChecked(self.rack_panel.isVisible())

    def toggle_levels(self):
        self.levels.setVisible(not self.levels.isVisible())
        self.levels_button.setChecked(self.levels.isVisible())

    def _measured_of(self) -> tuple:
        """What a reading taken now would be of. (The clips themselves are kept, so no other edit can pass for them.)"""
        return (self.tl.clips, self.wave.sel, self.rack_panel.rack) if self.tl is not None else ()

    def measure(self):
        """Reads the loudness of the selection, or all of it, as it sounds with the rack."""
        if self.tl is None or not len(self.tl) or self._busy():
            return
        self.stop()
        of, tl = self._measured_of(), self.tl.snapshot()
        _, sel, rack = of
        a, b = sel if sel is not None else (0, len(tl))
        about = "The selection" if sel is not None else "All of it"
        if fxrack.active(rack):
            about += ", with the rack"
        job = Maker(lambda progress: meters.of_timeline(tl, a, b, rack, progress=progress))
        job.progress.connect(lambda f: self.status.setText(f"Measuring… {f:.0%}"))
        job.made.connect(lambda r: self.levels.show_readings(r, about, of))
        job.failed.connect(lambda e: setattr(self, "note", f"Can't measure: {e}"))
        self._start(job)

    def _rack_changed(self, rack: tuple):
        self.playback.rack = rack  # the pushing thread takes it at its next chunk
        self._refresh()

    def apply_rack(self):
        """Makes the rack's sound part of the edit, on the selection or all of it, and turns the rack off (so it
        isn't heard twice). One step for Undo."""
        rack = self.rack_panel.rack
        if self.tl is None or not len(self.tl) or not fxrack.active(rack) or self._busy() or not self._whole_pitch():
            return
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(self.tl))
        self.stop()
        now = self.tl.snapshot()
        job = Maker(lambda progress: model.render(now, a, b, rack, self.scratch, progress))
        clips, names = self.tl.clips, self.rack_panel.summary()
        job.progress.connect(lambda f: self.status.setText(f"Applying the {names}… {f:.0%}"))
        job.made.connect(lambda s: self._rack_applied(a, b, s, clips))
        job.failed.connect(lambda e: setattr(self, "note", f"Can't apply the rack: {e}"))
        self._start(job)

    def _rack_applied(self, a: int, b: int, source: model.Source, clips: tuple):
        if self.tl is None:
            return
        if self.tl.clips is not clips:
            self.note = "The sound changed while the rack was applied: nothing done"
        else:
            self.tl.replace(a, b, source.whole())
            self.note = "Rack applied"
            self.rack_panel.all_off()
        self.wave._clamp()

    def _busy(self) -> bool:
        return self._job is not None and self._job.isRunning()

    # ---------------------------------------------------------------- playing

    def play(self):
        """Plays from the cursor to the end, or the selection; stops when playing. The cursor stays where it is."""
        if self.playback.playing:
            self.stop()
            return
        if self.tl is None or not len(self.tl):
            return
        if self.wave.sel is not None:
            start, end = self.wave.sel
        else:
            start, end = self.wave.cursor, None
            if start >= len(self.tl):
                start = 0
        try:
            self.playback.play(self.tl, start, end)
        except Exception as e:  # noqa: BLE001 - no sound output: said in the window
            self.note = f"Can't play: {e}"
            self._refresh()
            return
        self.levels.start(self.tl.rate, self.tl.channels)
        self.wave.head, self.wave.away = start, False
        bars.turn(self.play_button, "Stop", "stop")
        self._tick.start()
        self._refresh()

    def _placed(self):
        """The marker was let go: what plays goes on from there."""
        if self.playback.playing:
            self.go(self.wave.cursor)

    def go(self, frame: int):
        """The cursor to `frame`, with nothing selected. What plays goes on from there."""
        if self.tl is None:
            return
        playing = self.playback.playing
        if playing:
            self.stop()
        self.wave.go(frame)
        if playing and frame < len(self.tl):
            self.play()

    def stop(self):
        self._tick.stop()
        self.playback.stop()
        self.wave.head = None
        bars.turn(self.play_button, "Play", "play")
        self.wave.update()
        self._refresh()

    def _follow(self):
        ended = self.playback.ended  # asked first, so the last of the sound is metered too
        self.levels.hear(self.playback.heard())
        if ended:
            self.stop()
            return
        self.wave.follow(self.playback.frame())
        self._refresh()

    # ---------------------------------------------------------------- editing

    def fill_edit_menu(self, m: QMenu):
        """The Edit menu, also the waveform's right-click menu, as it applies now."""
        m.clear()
        has, sel = self.tl is not None and not self._busy(), self.wave.sel is not None
        span = sel and self.wave.band is None
        for text, slot, on in (("Cut\tCtrl+X", self.cut, span), ("Copy\tCtrl+C", self.copy, span),
                               ("Paste\tCtrl+V", self.paste, bool(_CLIPBOARD)),
                               ("Delete\tDel", self.delete_selection, sel), ("Heal\tH", self.heal, sel), ("", None, False),
                               ("Keep only the selection", self.keep_selection, span), ("Silence", self.silence, sel),
                               ("", None, False), ("Select all\tCtrl+A", self.select_all, True),
                               ("Frequencies…\tF", self.analyse, not self._busy())):
            if not text:
                m.addSeparator()
            else:
                m.addAction(text, slot).setEnabled(has and on)
        m.addSeparator()
        kinds = m.addMenu("Sample rate")
        for rate in RATES:
            a = kinds.addAction(f"{rate} Hz", lambda r=rate: self.change_rate(r))
            a.setCheckable(True)
            a.setChecked(has and rate == self.tl.rate)
        sides = m.addMenu("Channels")
        for n, name in ((1, "One (mono)"), (2, "Two (stereo)")):
            a = sides.addAction(name, lambda n=n: self.change_channels(n))
            a.setCheckable(True)
            a.setChecked(has and n == self.tl.channels)
        for sub in (kinds, sides):
            sub.setEnabled(has and len(self.tl) > 0 and not self._busy())

    def _whole_pitch(self) -> bool:
        """Whether the selection takes every pitch; when it is a box, says that what was asked needs that."""
        if self.wave.band is None:
            return True
        self.note = "That needs a stretch of time: drag along without going up or down"
        self._refresh()
        return False

    def copy(self):
        if self.tl is not None and self.wave.sel is not None and self._whole_pitch():
            a, b = self.wave.sel
            _CLIPBOARD.clear()
            _CLIPBOARD.update(window=self, rate=self.tl.rate, channels=self.tl.channels, clips=self.tl.slice(a, b))
            self.note = f"Copied {clock((b - a) / self.tl.rate, fine=True)}"
            self._refresh()

    def cut(self):
        if self._whole_pitch():
            self.copy()
            self.delete_selection()

    def paste(self):
        """Puts the copied sound in at the cursor, or over the selection. Copied in another window, it is first made
        a file of this one's own, since that window's go when it closes."""
        if self.tl is None or not _CLIPBOARD or self._busy():
            return
        c = _CLIPBOARD
        if (c["rate"], c["channels"]) != (self.tl.rate, self.tl.channels):
            self.note = (f"Can't paste: the copied sound is {c['rate']} Hz with {c['channels']} "
                         f"channel{'s' if c['channels'] > 1 else ''}")
            self._refresh()
            return
        self.stop()
        if c["window"] is self:
            self._pasted(c["clips"], self.tl.clips)
            return
        tl, clips = model.Timeline.of(c["rate"], c["channels"], c["clips"]), self.tl.clips
        job = Maker(lambda progress: model.render(tl, 0, len(tl), (), self.scratch, progress))
        job.progress.connect(lambda f: self.status.setText(f"Pasting… {f:.0%}"))
        job.made.connect(lambda s: self._pasted(s.whole(), clips))
        job.failed.connect(lambda e: setattr(self, "note", f"Can't paste: {e}"))
        self._start(job)

    def _pasted(self, new: tuple, clips: tuple):
        if self.tl is None:
            return
        if self.tl.clips is not clips:
            self.note = "The sound changed while it was pasted: nothing done"
        else:
            a, b = self.wave.sel if self.wave.sel is not None else (self.wave.cursor, self.wave.cursor)
            self.tl.replace(a, b, new)
            self.wave.sel, self.wave.cursor, self.note = (a, a + sum(c.length for c in new)), a, ""
            self.wave.band = None
        self.wave._clamp()

    def select_all(self):
        if self.tl is not None and len(self.tl):
            self.wave.sel, self.wave.band, self.wave.cursor = (0, len(self.tl)), None, 0
            self.wave._clamp()

    def select_none(self):
        self.wave.sel = self.wave.band = None
        self.wave.update()
        self._refresh()

    def toggle_spectral(self):
        self.wave.set_spectral(not self.wave.spectral)
        self.spectral_button.setChecked(self.wave.spectral)

    def heal(self):
        """Brings the box (or the selection at every pitch) down to the level its surroundings have at each pitch."""
        if self.tl is not None and self.wave.sel is not None:
            self.change_box(None, "Healed")

    def change_box(self, gain: float | None, said: str):
        """Changes the selected pitches of the selected time (spectral.change): one edit, the length stays."""
        if self._busy():
            return
        self.stop()
        now = self.tl.snapshot()
        (a, b), (lo, hi) = self.wave.sel, self.wave.band or (0.0, self.tl.rate / 2)
        self._remake(lambda progress: spectral.change(now, a, b, lo, hi, gain, self.scratch, progress), said)

    def learn_noise(self):
        """Takes the selection as a sample of the noise alone."""
        if self.tl is None or self.wave.sel is None or not self._whole_pitch():
            return
        try:
            self.noise = denoise.noise_print(self.tl, *self.wave.sel)
            self.note = "Noise learned: now reduce it, in the selection or in all of it"
            self.wave.sel = None
        except ValueError as e:
            self.note = f"Can't learn the noise: {e}"
        self.wave._clamp()

    def reduce_noise(self, db: float):
        """Brings the learned noise down by `db` in the selection, or all of it."""
        if self.tl is None or self.noise is None or self._busy() or not self._whole_pitch():
            return
        self.stop()
        now, noise = self.tl.snapshot(), self.noise
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(now))
        self._remake(lambda progress: denoise.reduce(now, a, b, noise, db, self.scratch, progress), f"Noise {-db:+g} dB")

    def ask_speed(self):
        """Asks how fast and how high the selection (or all of it) shall be, with a way to listen first."""
        if self.tl is None or not len(self.tl) or self._busy() or not self._whole_pitch():
            return
        self.stop()
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(self.tl))
        self.speed_box = speed.SpeedBox(self, self.tl.snapshot(), a, b, self.scratch, self.playback)
        self.speed_box.accepted_with.connect(lambda *how: self.change_speed(a, b, *how))
        self.speed_box.open()

    def change_speed(self, a: int, b: int, how: float, semitones: float = 0.0, keep: bool = True, voice: bool | None = None):
        """Frames a..b at another speed, pitch or both (see speed.change)."""
        now, selected = self.tl.snapshot(), self.wave.sel is not None
        old = (b - a) / now.rate

        def done(source: model.Source) -> str:
            if selected:
                self.wave.sel = (a, a + len(source))
            what = [f"{clock(old, fine=True)} is now {clock(len(source) / now.rate, fine=True)}"] if how != 1 else []
            return ", ".join(what + ([f"{semitones:+g} semitones"] if semitones else []))
        self._remake(lambda progress: speed.change(now, a, b, how, semitones, self.scratch, progress, keep, voice), done)

    def less_echo(self, amount: str):
        """Brings down what a room leaves ringing after each sound, in the selection or all of it."""
        if self.tl is None or not len(self.tl) or self._busy() or not self._whole_pitch():
            return
        self.stop()
        now = self.tl.snapshot()
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(now))
        self._remake(lambda progress: echo.reduce(now, a, b, amount, self.scratch, progress), "Room echo taken down")

    def mend(self, what: str):
        """Repairs clicks, clipped peaks or mains hum in the selection, or all of it."""
        if self.tl is None or not len(self.tl) or self._busy() or not self._whole_pitch():
            return
        self.stop()
        now = self.tl.snapshot()
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(now))
        repair = {"clicks": restore.declick, "clipping": restore.declip, "hum": restore.dehum}[what]
        said = {"clicks": "Clicks taken out", "clipping": "Clipped peaks rebuilt", "hum": "Mains hum taken out"}[what]

        def words(source: model.Source) -> str:
            top = float(np.abs(source.coarse).max()) if what == "clipping" and len(source) else 0.0
            return said if top <= 1 else (f"{said}; they reach {20 * math.log10(top):+.1f} dB, so normalise or lower the "
                                          "level before saving, or they are clipped again")
        self._remake(lambda progress: repair(now, a, b, scratch=self.scratch, progress=progress), words)

    def _remake(self, make, said):
        """Runs make(progress) -> (first, last, sound) off the window's thread, and puts the sound in place of frames
        first..last, as one step for Undo. `said`: what the status line says then, or a function of the sound."""
        clips = self.tl.clips
        job = Maker(make)
        job.progress.connect(lambda f: self.status.setText(f"Working… {f:.0%}"))
        job.made.connect(lambda made: self._remade(*made, clips, said))
        job.failed.connect(lambda e: setattr(self, "note", f"Can't do that: {e}"))
        self._start(job)

    def _remade(self, first: int, last: int, source: model.Source, clips: tuple, said):
        if self.tl is None:
            return
        if self.tl.clips is not clips:
            self.note = "The sound changed meanwhile: nothing done"
        else:
            self.tl.replace(first, last, source.whole())
            self.note = said(source) if callable(said) else said
        self.wave._clamp()

    def analyse(self):
        """The mean spectrum of the selection, or of all of it, in a window of its own."""
        if self.tl is None or not len(self.tl) or self._busy():
            return
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(self.tl))
        now, rate = self.tl.snapshot(), self.tl.rate
        about = f"{clock(a / rate, fine=True)} to {clock(b / rate, fine=True)}"

        def made(db):
            if self.spectrum is None:
                self.spectrum = analysis.SpectrumWindow(self)
            self.spectrum.show_spectrum(db, rate, about)
            self.spectrum.show()
            self.spectrum.raise_()
        job = Maker(lambda progress: analysis.spectrum(now, a, b, progress))
        job.progress.connect(lambda f: self.status.setText(f"Reading the frequencies… {f:.0%}"))
        job.made.connect(made)
        job.failed.connect(lambda e: setattr(self, "note", f"Can't read that: {e}"))
        self._start(job)

    def change_rate(self, rate: int):
        """All of the sound at another sample rate."""
        if self.tl is not None and len(self.tl) and rate != self.tl.rate and not self._busy():
            now = self.tl.snapshot()
            self._become(lambda progress: resample.convert(now, rate, self.scratch, progress), f"Now at {rate} Hz")

    def change_channels(self, channels: int):
        if self.tl is not None and len(self.tl) and channels != self.tl.channels and not self._busy():
            now = self.tl.snapshot()
            self._become(lambda progress: model.remix(now, channels, self.scratch, progress),
                         "Now one channel" if channels == 1 else "Now two channels")

    def _become(self, make, said: str):
        """Runs make(progress) -> all of the sound as another kind, off the window's thread, as one step for Undo."""
        self.stop()
        clips = self.tl.clips

        def made(source: model.Source):
            if self.tl.clips is not clips:
                self.note = "The sound changed meanwhile: nothing done"
                return
            self.tl.become(source)
            self._fit_kind()
            self.note = said
        job = Maker(make)
        job.progress.connect(lambda f: self.status.setText(f"Converting… {f:.0%}"))
        job.made.connect(made)
        job.failed.connect(lambda e: setattr(self, "note", f"Can't do that: {e}"))
        self._start(job)

    def _fit_kind(self):
        """After an edit or Undo that may have changed the sample rate or channels: the view, selection and rack
        follow."""
        was, self._kind = self._kind, (self.tl.rate, self.tl.channels)
        if self._kind == was:
            return
        by, w = self._kind[0] / was[0], self.wave
        w.start, w.per, w.cursor = w.start * by, w.per * by, round(w.cursor * by)
        if w.sel is not None:
            w.sel = (round(w.sel[0] * by), min(round(w.sel[1] * by), len(self.tl)))
        if self._kind[0] != was[0]:
            w.band = None
            self.rack_panel.set_rate(self._kind[0])
        self.noise = None  # learnt from another kind of sound
        w._clamp()

    def keep_selection(self):
        if self.tl is not None and self.wave.sel is not None and self._whole_pitch():
            self.stop()
            self.tl.keep(*self.wave.sel)
            self.note, self.wave.sel, self.wave.cursor = "", None, 0
            self.wave.fit()

    def silence(self):
        if self.tl is not None and self.wave.sel is not None and self.wave.band is not None:
            self.change_box(0.0, "Taken out")
        elif self.tl is not None and self.wave.sel is not None:
            self.stop()
            self.tl.amplify(*self.wave.sel, 0.0)
            self.note = ""
            self.wave._clamp()

    def delete_selection(self):
        if self.tl is None or self.wave.sel is None:
            return
        if self.wave.band is not None:  # a box: those pitches go, the time stays
            self.change_box(0.0, "Taken out")
            return
        self.stop()
        a, b = self.wave.sel
        self.tl.delete(a, b)
        self.note = ""
        self.wave.sel, self.wave.cursor = None, a
        self.wave._clamp()

    def effect(self, name: str):
        """Applies an effect to the selection (Normalise: to all of it when nothing is selected). Like every edit it
        is a change to the list over the file, undone with Undo."""
        if self.tl is None:
            return
        if self.wave.band is not None:
            if name in ("louder", "quieter"):
                db = STEP_DB if name == "louder" else -STEP_DB
                self.change_box(10 ** (db / 20), f"{db:+g} dB")
            else:
                self._whole_pitch()
            return
        if self.wave.sel is not None:
            a, b = self.wave.sel
        elif name == "normalise":
            a, b = 0, len(self.tl)
        else:
            self.note = "Select the part to change first"
            self._refresh()
            return
        self.stop()
        if name == "fade_in":
            self.tl.fade_in(a, b)
        elif name == "fade_out":
            self.tl.fade_out(a, b)
        elif name == "normalise":
            g = self.tl.normalise(a, b, 10 ** (NORMAL_DB / 20))
            self.note = "Silent: nothing to normalise" if g == 1.0 and self.tl.peak(a, b) == 0 else \
                f"Normalised ({20 * math.log10(g):+.1f} dB)"
            self.wave._clamp()
            return
        else:
            self.tl.amplify(a, b, 10 ** ((STEP_DB if name == "louder" else -STEP_DB) / 20))
        self.note = ""
        self.wave._clamp()

    def to_loudness(self, target: float):
        """Measures the selection's (or all of it's) integrated loudness in a thread, then sets it to `target` LUFS
        with one level change."""
        if self.tl is None or self._busy() or not self._whole_pitch():
            return
        a, b = self.wave.sel if self.wave.sel is not None else (0, len(self.tl))
        self.stop()
        job = Measurer(self.tl, a, b)
        clips = self.tl.clips
        job.progress.connect(lambda f: self.status.setText(f"Measuring loudness… {f:.0%}"))
        job.measured.connect(lambda v: self._loudness_measured(a, b, v, target, clips))
        job.failed.connect(lambda e: setattr(self, "note", f"Can't measure the loudness: {e}"))
        self._start(job)

    def _loudness_measured(self, a: int, b: int, measured: float, target: float, clips: tuple):
        if self.tl is None:
            return
        if self.tl.clips is not clips:
            self.note = "The sound changed while it was measured: nothing done"
        elif not math.isfinite(measured):
            self.note = "Too quiet or too short to measure its loudness"
        else:
            self.tl.amplify(a, b, loudness.gain_to(measured, target))
            self.note = f"Loudness {measured:.1f} to {target:g} LUFS"
        self.wave._clamp()

    def undo(self):
        if self.tl is not None and self.tl.can_undo():
            self.stop()
            self.tl.undo()
            self.note = ""
            self._fit_kind()
            self.wave._clamp()

    def redo(self):
        if self.tl is not None and self.tl.can_redo():
            self.stop()
            self.tl.redo()
            self.note = ""
            self._fit_kind()
            self.wave._clamp()

    def _refresh(self):
        has = self.tl is not None
        busy = self._busy()
        self.rack_panel.apply_button.setEnabled(has and not busy and fxrack.active(self.rack_panel.rack))
        r = self.tl.rate if has else 1
        self.time.setText(clock((self.wave.cursor if self.wave.head is None else self.wave.head) / r, fine=True))
        self.length.setText(clock(len(self.tl) / r if has else 0))
        self.along.show_view(self.wave.start, self.wave.frames_shown(), max(len(self.tl) - self.wave.frames_shown(), 0.0) if has else 0.0)
        for b in (self.start_button, self.end_button):
            b.setEnabled(has)
        for b in (self.save_button, self.zoom_in, self.zoom_out, self.fit_button, self.play_button,
                  self.effects_button, self.edit_button):
            b.setEnabled(has and not busy)
        for k, act in self.fx_actions.items():
            whole = k == "normalise" or k.startswith(("loudness", "noise", "mend"))  # on all of it when nothing is selected
            box = k in ("louder", "quieter", "heal") or self.wave.band is None
            ready = not k.startswith("noise") or self.noise is not None
            act.setEnabled(has and box and ready and (whole or self.wave.sel is not None))
        self.undo_button.setEnabled(has and self.tl.can_undo())
        self.redo_button.setEnabled(has and self.tl.can_redo())
        self.levels.measure_button.setEnabled(has and not busy)
        self.levels.still(self._measured_of())
        if has and not busy:
            r = self.tl.rate
            text = f"{clock(len(self.tl) / r)} long · {r} Hz · {self.tl.channels} channel{'s' if self.tl.channels > 1 else ''}"
            text += f" · cursor {clock(self.wave.cursor / r, fine=True)}"
            if self.wave.head is not None:
                text += f" · playing {clock(self.wave.head / r, fine=True)}"
            if self.wave.sel is not None:
                a, b = self.wave.sel
                text += f" · selected {clock(a / r, fine=True)} to {clock(b / r, fine=True)} ({clock((b - a) / r, fine=True)})"
                if self.wave.band is not None:
                    text += f" · {hertz(self.wave.band[0])} to {hertz(self.wave.band[1])}"
            if self.rack_panel.summary():
                text += f" · {self.rack_panel.summary()}"
            self.status.setText(f"{self.note} · {text}" if self.note else text)

    # ---------------------------------------------------------------- drops and closing

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if urls:
            self.open(urls[0])

    def closeEvent(self, e):
        if not self._may_leave():
            e.ignore()
            return
        self._tick.stop()
        self.playback.close()
        if self._job is not None:
            self._job.requestInterruption()  # only a render listens: a save is finished first
            self._job.wait(30000)
        if _CLIPBOARD.get("window") is self:  # its sound lives in this window's files
            _CLIPBOARD.clear()
        self.wave.pictures.close()
        self.wave.set_timeline(None)
        self.tl = self.source = None
        import gc
        gc.collect()  # the scratch file's memory map goes, so the file can be removed
        shutil.rmtree(self.scratch, ignore_errors=True)
        super().closeEvent(e)


def open_sound(path: str | None = None) -> QWidget:
    """A sound editor window, brought to the front, with `path` opened in it; a multitrack window for a session."""
    if path and path.lower().endswith(".lpmix"):
        from .mixwindow import open_mix
        return open_mix(path)
    win = SoundWindow(path)
    win.show()
    win.raise_()
    win.activateWindow()
    return win


def main(argv=None) -> int:
    textsize.follow()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    theme.apply_theme(app)
    args = sys.argv[1:] if argv is None else argv
    open_sound(args[0] if args else None)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
