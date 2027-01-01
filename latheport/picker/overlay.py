"""The picking overlay: a see-through window over each monitor, at that monitor's own scaling, with a loupe by the
pointer that shows the pixels under it magnified, the colour, and where the pointer is, live: on the whole desktop
and on its monitor, in real pixels.

A click picks the pixel under the pointer at that moment (the overlay is left out of screen grabs by Windows, so
it is never in the way and nothing waits for it to close). Enter or Space picks too; the arrow keys move the pointer
one real pixel (with Shift, ten); the wheel or + and - zoom the loupe; Esc or a right click cancels. Esc is held
as a shortcut while the overlay is up, so it cancels even if another window took the keyboard.

The windows are made the first time and kept hidden between picks (a pick then starts sooner); a change of
monitors makes them again."""

from __future__ import annotations

import ctypes
import sys
import time

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

from ..theme import THEME
from . import screens
from .grab import Grabber, exclude_from_capture
from .history import SCREEN, Pick

ZOOMS = (1, 2, 3, 4, 6, 8, 12, 16, 24, 32)  # 1: no loupe, only the colour and the place
ZOOM_DEFAULT = 8
LOUPE = 168          # the loupe's side in logical pixels (about; it holds a whole, odd number of pixels)
GAP = 22             # from the pointer to the loupe, logical pixels
STILL_MS = 100       # while the pointer rests, the loupe follows what changes under it this often
VK_ESCAPE = 0x1B


def cells(zoom: int, scale: float) -> int:
    """How many real pixels across the loupe shows at this zoom (odd, so one is in the middle)."""
    n = max(3, int(LOUPE * scale / max(1, zoom)))
    return n if n % 2 else n - 1


def fill_alpha(dim: float) -> int:
    """The overlay's alpha for a darkening of dim (0 to 1): never 0, since a pixel with no alpha at all lets clicks
    through to the window below (ChromaClick's 0% opacity did that), so "no darkening" is 1 in 255."""
    return min(255, max(1, round(dim * 255)))


def loupe_rect(px: float, py: float, box_w: float, box_h: float, w: float, h: float, gap: float) -> QRectF:
    """Where the loupe and its card (box_w x box_h together) go for a pointer at (px, py) in a w x h window: below
    and right of the pointer, flipped to the other side near an edge, never off the window."""
    x = px + gap if px + gap + box_w <= w else px - gap - box_w
    y = py + gap if py + gap + box_h <= h else py - gap - box_h
    return QRectF(max(0.0, min(x, w - box_w)), max(0.0, min(y, h - box_h)), box_w, box_h)


class Cover(QWidget):
    """The overlay on one monitor."""

    def __init__(self, overlay: Overlay, monitor: screens.Monitor):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.overlay = overlay
        self.monitor = monitor
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setWindowTitle("Pick a colour")
        self.setObjectName("pickerCover")
        self.view = None  # (pixels as an n x n QImage, rgb, place) while the pointer is on this monitor
        self.excluded = False

    def place_on_monitor(self) -> None:
        """This window exactly over its monitor: Qt puts it on the right screen (so it takes that scaling), then
        Windows is told the exact rectangle in real pixels."""
        m = self.monitor
        screen = screens.qt_screen(m)
        if screen is not None:
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
        hwnd = int(self.winId())
        screens.place_window(hwnd, m)
        self.excluded = exclude_from_capture(hwnd)

    def physical_rect(self) -> tuple[int, int, int, int] | None:
        if sys.platform != "win32":
            return None
        from ctypes import wintypes
        r = wintypes.RECT()
        with screens.per_monitor_aware():
            ctypes.windll.user32.GetWindowRect(int(self.winId()), ctypes.byref(r))
        return r.left, r.top, r.right - r.left, r.bottom - r.top

    # ---- input: all of it is the overlay's ----
    def mouseMoveEvent(self, e) -> None:
        self.overlay.moved()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.overlay.pick()
        elif e.button() == Qt.RightButton:
            self.overlay.cancel()

    def wheelEvent(self, e) -> None:
        self.overlay.zoom_by(1 if e.angleDelta().y() > 0 else -1)

    def keyPressEvent(self, e) -> None:
        k = e.key()
        step = 10 if e.modifiers() & Qt.ShiftModifier else 1
        if k == Qt.Key_Escape:
            self.overlay.cancel()
        elif k in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.overlay.pick()
        elif k in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Up, Qt.Key_Down):
            dx = {Qt.Key_Left: -step, Qt.Key_Right: step}.get(k, 0)
            dy = {Qt.Key_Up: -step, Qt.Key_Down: step}.get(k, 0)
            self.overlay.nudge(dx, dy)
        elif k in (Qt.Key_Plus, Qt.Key_Equal):
            self.overlay.zoom_by(1)
        elif k == Qt.Key_Minus:
            self.overlay.zoom_by(-1)
        else:
            super().keyPressEvent(e)

    # ---- drawing ----
    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setCompositionMode(QPainter.CompositionMode_Source)
        p.fillRect(self.rect(), QColor(0, 0, 0, fill_alpha(self.overlay.dim)))
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        if self.view is not None:
            self.draw_loupe(p)
        p.end()
        if self.view is not None:
            self.overlay.painted()

    def draw_loupe(self, p: QPainter) -> None:
        pixels, rgb, place, (x, y) = self.view
        m = self.monitor
        lx, ly = screens.logical(m, x, y)
        zoom = self.overlay.zoom
        n = pixels.width() if pixels is not None else 0
        cell = zoom / m.scale  # one real pixel in the loupe, in logical pixels
        side = n * cell if n else 0.0
        font = QFont(self.font())
        font.setPointSizeF(9)
        mono = QFont("Consolas")
        mono.setPointSizeF(9.5)
        fm = QFontMetricsF(mono)
        line = fm.height() + 2
        texts = [colour_hex(rgb), f"Desktop {place.x}, {place.y}" if place else "Not on a monitor",
                 f"Monitor {place.monitor}: {place.mx}, {place.my}" + (f" ({place.percent}%)" if place and place.percent != 100 else "")
                 if place else "", f"{zoom}x · Esc cancels" if zoom > 1 else "Esc cancels"]
        texts = [t for t in texts if t]
        card_w = max(side, max(fm.horizontalAdvance(t) for t in texts) + 34)
        card_h = len(texts) * line + 12
        radius = (n // 2 + 1) * cell
        r = loupe_rect(lx, ly, card_w, side + card_h, self.width(), self.height(), max(GAP, radius + 10))
        bg, fg, border = QColor(THEME["surface"]), QColor(THEME["text"]), QColor(THEME["border"])
        p.setRenderHint(QPainter.Antialiasing, True)
        frame = QPainterPath()
        frame.addRoundedRect(r, 8, 8)
        p.fillPath(frame, bg)
        if n:
            img = pixels
            lr = QRectF(r.x() + (card_w - side) / 2, r.y(), side, side)
            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(r.x(), r.y(), card_w, side), 8, 8)
            p.setClipPath(clip)
            p.setRenderHint(QPainter.SmoothPixmapTransform, False)
            p.setRenderHint(QPainter.Antialiasing, False)
            p.drawImage(lr, img)
            if cell >= 6:  # a grid once the pixels are big enough to tell apart
                p.setPen(QPen(QColor(128, 128, 128, 60), 0))
                for i in range(1, n):
                    p.drawLine(QPointF(lr.x() + i * cell, lr.y()), QPointF(lr.x() + i * cell, lr.bottom()))
                    p.drawLine(QPointF(lr.x(), lr.y() + i * cell), QPointF(lr.right(), lr.y() + i * cell))
            c = n // 2
            mid = QRectF(lr.x() + c * cell, lr.y() + c * cell, cell, cell)
            p.setPen(QPen(QColor(0, 0, 0), 1))
            p.drawRect(mid.adjusted(-1, -1, 1, 1))
            p.setPen(QPen(QColor(255, 255, 255), 1))
            p.drawRect(mid)
            p.restore()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(border, 1))
        p.drawPath(frame)
        ty = r.y() + side + 8
        sw = QRectF(r.x() + 10, ty + 2, 14, 14)
        p.fillRect(sw, QColor(*rgb))
        p.setPen(QPen(border, 1))
        p.drawRect(sw)
        p.setFont(mono)
        for i, t in enumerate(texts):
            p.setPen(fg if i < 3 else QColor(THEME["muted"]))
            p.drawText(QPointF(r.x() + 30, ty + i * line + fm.ascent()), t)


def colour_hex(rgb) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


class Overlay(QObject):
    """One pick: start() puts the overlay up; picked(Pick) or cancelled() when it's done."""
    picked = Signal(object)
    cancelled = Signal()

    def __init__(self, zoom: int = ZOOM_DEFAULT, dim: float = 0.0, hotkeys=None, monitors=None):
        super().__init__()
        self.zoom = zoom if zoom in ZOOMS else ZOOM_DEFAULT
        self.dim = min(max(float(dim), 0.0), 0.8)
        self.hotkeys = hotkeys
        self.fixed_monitors = monitors  # tests: a layout of their own
        self.monitors: list[screens.Monitor] = []
        self.covers: list[Cover] = []
        self.grabber = Grabber()
        self.active = False
        self.esc_id = None
        self.current: tuple | None = None  # (rgb, Place or None, (x, y))
        self.frame_ms: list[float] = []   # move to painted, per loupe frame (measurements and tests)
        self._moved_at: float | None = None
        self.shown_at = self.started_at = 0.0
        self.still = QTimer(self)
        self.still.setInterval(STILL_MS)
        self.still.timeout.connect(self.refresh)
        self.zoom_changed = False

    # ---- up and down ----
    def start(self) -> None:
        if self.active:
            return
        self.started_at = time.perf_counter()
        mons = self.fixed_monitors or screens.monitors()
        if mons != self.monitors or not self.covers:
            self._drop_covers()
            self.monitors = list(mons)
            self.covers = [Cover(self, m) for m in self.monitors]
        self.active = True
        self.zoom_changed = False
        for c in self.covers:
            c.view = None
            c.place_on_monitor()
            c.show()
            c.place_on_monitor()  # once shown, Windows has the window: the exact rectangle again
        if self.hotkeys is not None:
            self.esc_id, _ = self.hotkeys.register_keys(0, VK_ESCAPE, self.cancel)
        self.shown_at = time.perf_counter()
        x, y = screens.cursor() if sys.platform == "win32" else (0, 0)
        under = self.cover_at(x, y) or (self.covers[0] if self.covers else None)
        if under is not None:
            under.activateWindow()
            under.raise_()
            under.setFocus()
            if sys.platform == "win32":
                ctypes.windll.user32.SetForegroundWindow(int(under.winId()))
        self.update_at(x, y)
        self.still.start()

    def stop(self) -> None:
        if not self.active:
            return
        self.active = False
        self.still.stop()
        if self.hotkeys is not None and self.esc_id is not None:
            self.hotkeys.unregister(self.esc_id)
            self.esc_id = None
        for c in self.covers:
            c.view = None
            c.hide()

    def close(self) -> None:
        self.stop()
        self._drop_covers()
        self.grabber.close()

    def _drop_covers(self) -> None:
        for c in self.covers:
            c.hide()
            c.deleteLater()
        self.covers = []

    @property
    def excluded(self) -> bool:
        return bool(self.covers) and all(c.excluded for c in self.covers)

    def cover_at(self, x: int, y: int) -> Cover | None:
        return next((c for c in self.covers if c.monitor.contains(x, y)), None)

    # ---- the loupe ----
    def moved(self) -> None:
        if self.active:
            self._moved_at = time.perf_counter()
            self.update_at(*screens.cursor())

    def refresh(self) -> None:
        if self.active and self.current is not None:
            self.update_at(*self.current[2], timed=self._moved_at is not None)  # a move not painted yet keeps its time

    def update_at(self, x: int, y: int, timed: bool = True) -> None:
        place = screens.locate(self.monitors, x, y)
        cover = self.cover_at(x, y)
        scale = cover.monitor.scale if cover is not None else 1.0
        n = cells(self.zoom, scale) if self.zoom > 1 else 1
        try:
            pixels = self.grabber.grab_image(x - n // 2, y - n // 2, n, n)
        except OSError:
            pixels = QImage(n, n, QImage.Format_RGB32)
            pixels.fill(QColor(0, 0, 0))
        c = pixels.pixel(n // 2, n // 2)
        rgb = ((c >> 16) & 255, (c >> 8) & 255, c & 255)
        self.current = (rgb, place, (x, y))
        if not timed or cover is None:  # no cover: no paint will come
            self._moved_at = None
        for c in self.covers:
            if c is cover:
                c.view = (pixels if self.zoom > 1 else None, rgb, place, (x, y))
                c.update()
            elif c.view is not None:
                c.view = None
                c.update()

    def painted(self) -> None:
        if self._moved_at is not None:
            self.frame_ms.append((time.perf_counter() - self._moved_at) * 1000)
            del self.frame_ms[:-2000]
            self._moved_at = None

    def zoom_by(self, steps: int) -> None:
        i = ZOOMS.index(self.zoom) if self.zoom in ZOOMS else ZOOMS.index(ZOOM_DEFAULT)
        new = ZOOMS[min(max(i + steps, 0), len(ZOOMS) - 1)]
        if new != self.zoom:
            self.zoom = new
            self.zoom_changed = True  # kept once the pick is over, not on every turn of the wheel
            if self.current is not None:
                self.update_at(*self.current[2], timed=False)

    def nudge(self, dx: int, dy: int) -> None:
        x, y = screens.cursor()
        screens.move_cursor(x + dx, y + dy)
        self.update_at(x + dx, y + dy, timed=False)

    # ---- the pick ----
    def pick(self) -> None:
        if not self.active:
            return
        x, y = screens.cursor()
        place = screens.locate(self.monitors, x, y)
        if place is None:  # between monitors: nothing is shown there, so there's no colour to pick
            return
        if not self.excluded:  # an older Windows that can't leave the overlay out: out of the way first
            for c in self.covers:
                c.hide()
            _flush()
        try:
            rgb = self.grabber.pixel(x, y)
        except OSError:
            self.cancel()
            return
        pick = Pick(rgb, SCREEN, x, y, place.monitor, place.mx, place.my, place.percent)
        self.stop()
        self.picked.emit(pick)

    def cancel(self) -> None:
        if self.active:
            self.stop()
            self.cancelled.emit()


def _flush() -> None:
    """Waits for the desktop to be composed again (after hiding the overlay on a Windows without capture exclusion)."""
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    if sys.platform == "win32":
        try:
            ctypes.windll.dwmapi.DwmFlush()
            ctypes.windll.dwmapi.DwmFlush()
        except OSError:
            time.sleep(0.05)
