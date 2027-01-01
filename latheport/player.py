"""Latheport's player: video and music in reelport's own window, Latheport's controls laid over it.

The first picture is reelport's. packaging/gui_entry.py calls quickplay.start() on its first lines, so the
window, Direct3D, the file and the sound are up on reelport's threads before this module is even imported.
Here Qt adopts that session and adds the controls: a translucent bar floating over the bottom of the video
(it hides when the mouse rests while a video plays) and, for music, a panel with the cover picture or the
title over the whole window. Both are windows of Qt's own, owned by reelport's window: always just above it,
never in the taskbar, never taking the keyboard. Keys, double-clicks, the wheel and dropped files reach the
player as reelport INPUT events (reelport.h, RP_HOST_INPUT); Space pauses inside reelport itself.

This module never imports gui.py: Convert... and Edit... hand the file to Latheport's main window (the open
one, or a new process: instance.open_in_window), so playing costs only Qt and this file.

Stage 7b: a playlist (several files, a folder or an M3U, with next and previous; drops add to it), resume (resume.py),
chapters, speed with the pitch kept (reelport's stretcher), an A-B loop, frame steps, a screenshot of the frame as a
PNG at the video's own size, a mini player, and a right-click menu that reaches all of it. The keys are in KEYS.

Stage 7d: a song without a cover shows a visualizer (bars: the spectrum; levels: a meter a channel) where the cover
would be, drawn by reelport on the graphics card into a window of the panel's (VisualView) from the sound being
played, in the theme's colours. "player/visualizer" in the settings picks it ("bars", the default, "levels" or
"off": the note). The right-click menu and the main window's menu change it.

Pick a colour (M9): I (or the right-click menu) pauses and turns the pointer into an eyedropper over the picture: the
colour and the pixel of the frame itself under it show in the bar, and a click keeps it in Pick a colour's history
(picker/history.py, shared with the main window), copied as Settings says. Esc or a right click puts it away.

FFmpeg (M12): reelport plays what it can't read or decode itself (WMV, DV, Theora and the like) through FFmpeg.
quickplay.py gives reelport its path before the first file (found with os alone), and engines.find's once Qt is up.
A file that needs FFmpeg when reelport had no path is opened again once the path is found; with no FFmpeg installed
the window says the file needs it and offers to install it (engines.install, as the converter does), then plays the
file. A video whose picture plays but whose sound reelport can't play says so in a note at the top (SoundNote): its
sound needs FFmpeg (with the same Install FFmpeg button, after which the file plays on with its sound), or why it
can't be played when FFmpeg can't help either.

Discs (M14): a DVD or Blu-ray folder, an .iso image or a drive (discs.py) opens like a file (Open disc..., a drop,
Open with, the command line). A DVD plays as a whole: its first play and menus, chosen with the arrows and Enter or a
click on a button (MenuPad lays a see-through window over the picture while a menu shows); T and D go to its title and
disc menus; the right-click menu has those, Resume and its Titles. A Blu-ray's title list (playlists by length, the
main feature first) fills the playlist and the main feature plays. Chapters, sound tracks and subtitles are the disc's,
by their names. Recent keeps the disc with the title or playlist playing. A protected disc gets reelport's one
sentence."""

from __future__ import annotations

import contextlib
import ctypes
import math
import os
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

import reelport
from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QWindow,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import (
    awake,
    cover,
    discs,
    livepicture,
    playerwindow,
    playlist,
    quickplay,
    recent,
    resets,
    resume,
    subtitles,
    textsize,
    theme,
)

SEEK_STEP = 5.0       # seconds an arrow key moves; with Ctrl, SEEK_BIG
SEEK_BIG = 30.0
VOLUME_STEP = 0.05    # an Up/Down key or a wheel notch
IDLE_MS = 3000        # the bar hides after the mouse rests this long over a playing video
SCRUB_MS = 80         # while the seek bar is dragged, a keyframe seek at most this often
BAR_W, BAR_H = 920, 84  # the bar's widest and its height (logical pixels)
MARGIN = 16
SPEEDS = (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0, 4.0)  # what [ and ] step through
NOTICE_MS = 2500      # a notice (speed, loop, chapter, screenshot) stays this long in the bar
NOTE_W = 520          # the sound note's widest (logical pixels)
SOUND_TRIES = 12      # a playing video's sound is looked at this many times, 250 ms apart, until reelport says
NAV_MS = 250          # a DVD playing as a whole: its navigation (a menu's buttons) is looked at this often
BURST_S = 2.0         # files handed over this soon after the last (several picked in Explorer) are added, not played
CHAPTER_BACK_S = 1.5  # Page Up this far into a chapter goes to its start; sooner, to the chapter before
LIST_W = 340          # the playlist panel's width (logical pixels)
MINI_W = 400          # the mini player's width (logical pixels)
VISUAL_KEY, VISUALS, VISUAL_DEFAULT = quickplay.VISUAL_KEY, quickplay.VISUALS, quickplay.VISUAL_DEFAULT
VISUAL_W = 1.8        # the visualizer's width, as a share of the cover's side (it is as tall as a cover)

# virtual-key codes (RP_INPUT_KEY's a) and modifier bits (its b)
VK_BACK, VK_RETURN, VK_ESCAPE, VK_END, VK_HOME = 0x08, 0x0D, 0x1B, 0x23, 0x24
VK_PRIOR, VK_NEXT = 0x21, 0x22  # Page Up, Page Down
VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN = 0x25, 0x26, 0x27, 0x28
VK_C, VK_F, VK_L, VK_M, VK_N, VK_O, VK_P, VK_S = 0x43, 0x46, 0x4C, 0x4D, 0x4E, 0x4F, 0x50, 0x53
VK_I = 0x49
VK_D, VK_T = 0x44, 0x54
VK_G, VK_H, VK_V = 0x47, 0x48, 0x56
VK_PLAY_PAUSE, VK_MEDIA_NEXT, VK_MEDIA_PREV = 0xB3, 0xB0, 0xB1
VK_EQUALS, VK_COMMA, VK_PERIOD, VK_OPEN, VK_CLOSE = 0xBB, 0xBC, 0xBE, 0xDB, 0xDD  # = , . [ ]
SHIFT, CTRL, ALT = 1, 2, 4

# Every key the player answers, as docs/player.md and the right-click menu list them.
KEYS = [
    ("Space", "Play or pause"),
    ("Left, Right", "5 s back or on (Ctrl: 30 s)"),
    ("Up, Down, mouse wheel", "Volume"),
    ("M", "Mute"),
    ("F, Alt+Enter, double-click", "Full screen (Esc leaves it)"),
    ("Home", "Back to the start"),
    ("N, P", "Next or previous file in the playlist"),
    ("Page Down, Page Up", "Next or previous chapter"),
    ("C", "Chapter menu"),
    ("V", "Subtitles: the next choice (off, the video's own, files beside it)"),
    ("G, H", "Subtitles 50 ms sooner or later"),
    ("], [", "Faster or slower (0.25x to 4x, pitch kept)"),
    ("=, Backspace", "Normal speed"),
    ("L", "A-B loop: start, end, off"),
    (". ,", "One frame on or back (pauses)"),
    ("S", "Screenshot of the frame (PNG, the video's own size)"),
    ("I", "Pick a colour from the picture (pauses; Esc puts the eyedropper away)"),
    ("Arrows, Enter", "In a DVD's menu: pick a button, press it (or click it)"),
    ("T", "A DVD's title menu"),
    ("D", "A DVD's disc menu"),
    ("Ctrl+L", "Playlist"),
    ("Ctrl+M", "Mini player (small, always on top)"),
    ("Ctrl+O", "Open files"),
    ("Ctrl+Shift+O", "Open a folder"),
    ("Ctrl+D", "Open a disc (a DVD or Blu-ray folder, an .iso image, a drive)"),
    ("Ctrl+N", "Open an address (a link to a video or a song on the web)"),
    ("Ctrl+V", "Play the link (or the files) copied"),
    ("Ctrl+S", "Save the playlist (M3U8)"),
]

user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None
WINEVENTPROC = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG,
                                  wintypes.DWORD, wintypes.DWORD) if sys.platform == "win32" else None
EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND, EVENT_OBJECT_LOCATIONCHANGE = 0x0016, 0x0017, 0x800B
GW_HWNDPREV, GWL_EXSTYLE, WS_EX_TOPMOST = 3, -20, 0x0008
HWND_TOP, HWND_TOPMOST = 0, -1
if user32 is not None:
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, wintypes.UINT]
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
    user32.GetDpiForWindow.restype = wintypes.UINT
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.SetWinEventHook.restype = wintypes.HANDLE
    user32.SetWinEventHook.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, ctypes.c_void_p,
                                       wintypes.DWORD, wintypes.DWORD, wintypes.DWORD]
    user32.UnhookWinEvent.argtypes = [wintypes.HANDLE]
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD)]


def clock(seconds: float) -> str:
    """0:05, 12:34, 1:02:03"""
    s = max(0, int(seconds))
    h, m, s = s // 3600, s // 60 % 60, s % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def speed_text(s: float) -> str:
    """1×, 0.25×, 1.5×"""
    return f"{s:g}×"


def shot_name(stem: str, seconds: float) -> str:
    """'film 00-01-02.033.png': the file's name and the frame's time (no colons: Windows names can't have them)."""
    ms = round(max(0.0, seconds) * 1000)
    h, rest = divmod(ms, 3_600_000)
    m, rest = divmod(rest, 60_000)
    return f"{stem} {h:02d}-{m:02d}-{rest // 1000:02d}.{rest % 1000:03d}.png"


def visual_choice(settings: QSettings) -> str:
    """The visualizer setting ("bars", "levels" or "off"; anything else is the default)."""
    v = str(settings.value(VISUAL_KEY, VISUAL_DEFAULT) or "")
    return v if v in VISUALS else VISUAL_DEFAULT


def visual_palettes() -> tuple[reelport.VisualColours, reelport.VisualColours, bool]:
    """Latheport's light and dark palettes for reelport's visualizer, and whether the dark one is in use."""
    def of(t: dict) -> reelport.VisualColours:
        return reelport.VisualColours.from_hex(background=t["bg"], surface=t["surface"], border=t["border"],
                                               bar=t["accent"], bar_low=t["accent_soft"], peak=t["text"], hot=t["error"])
    return of(theme.palette(False)), of(theme.palette(True)), theme.is_dark()


def colour(key: str, alpha: int = 255) -> QColor:
    c = QColor(theme.THEME[key])
    c.setAlpha(alpha)
    return c


# ---------------------------------------------------------------- icons, on a 24 x 24 grid

def icon_paths(name: str) -> tuple[QPainterPath, QPainterPath]:
    """The icon as (what's filled, what's drawn as lines)."""
    fill, line = QPainterPath(), QPainterPath()
    if name == "play":
        fill.moveTo(7, 4.5)
        fill.lineTo(19.5, 12)
        fill.lineTo(7, 19.5)
        fill.closeSubpath()
    elif name == "pause":
        fill.addRoundedRect(QRectF(6, 5, 4, 14), 1, 1)
        fill.addRoundedRect(QRectF(14, 5, 4, 14), 1, 1)
    elif name.startswith("volume") or name == "mute":
        fill.moveTo(3, 9.5)  # the speaker
        for x, y in ((7, 9.5), (12, 5), (12, 19), (7, 14.5), (3, 14.5)):
            fill.lineTo(x, y)
        fill.closeSubpath()
        if name == "mute":
            line.moveTo(16, 9)
            line.lineTo(21, 15)
            line.moveTo(21, 9)
            line.lineTo(16, 15)
        if name in ("volume1", "volume2"):  # sound waves, one or two
            line.moveTo(15.5, 9)
            line.quadTo(17.5, 12, 15.5, 15)
        if name == "volume2":
            line.moveTo(18.5, 6)
            line.quadTo(22.5, 12, 18.5, 18)
    elif name in ("full", "window"):
        for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
            cx, cy = 12 + sx * 8, 12 + sy * 7
            if name == "full":  # corners pointing out
                line.moveTo(cx - sx * 5, cy)
                line.lineTo(cx, cy)
                line.lineTo(cx, cy - sy * 4.5)
            else:  # corners pointing in
                ix, iy = cx - sx * 2, cy - sy * 2
                line.moveTo(ix - sx * 5, iy)
                line.lineTo(ix, iy)
                line.lineTo(ix, iy + sy * 4.5)
    elif name in ("prev", "next"):  # a triangle against a bar
        s = 1 if name == "next" else -1
        fill.moveTo(12 - s * 6, 6)
        fill.lineTo(12 + s * 4, 12)
        fill.lineTo(12 - s * 6, 18)
        fill.closeSubpath()
        fill.addRoundedRect(QRectF(16.5 if s > 0 else 5.3, 6, 2.2, 12), 1, 1)
    elif name == "list":  # three lines, a dot before each
        for y in (7, 12, 17):
            fill.addEllipse(QPointF(5.5, y), 1.4, 1.4)
            line.moveTo(9.5, y)
            line.lineTo(19.5, y)
    elif name == "chapters":  # a bookmark
        line.moveTo(7, 4)
        line.lineTo(17, 4)
        line.lineTo(17, 20)
        line.lineTo(12, 16)
        line.lineTo(7, 20)
        line.closeSubpath()
    elif name in ("mini", "unmini"):  # a screen with a small picture in its corner (or a big one)
        line.addRoundedRect(QRectF(3, 5, 18, 14), 2, 2)
        fill.addRoundedRect(QRectF(12, 11, 7, 6) if name == "mini" else QRectF(5, 7, 14, 10), 1, 1)
    elif name == "close":  # a cross
        line.moveTo(7, 7)
        line.lineTo(17, 17)
        line.moveTo(17, 7)
        line.lineTo(7, 17)
    elif name == "note":  # a music note, for a song without a cover
        fill.addEllipse(QPointF(8, 17.5), 3.2, 2.6)
        fill.addEllipse(QPointF(16, 15), 3.2, 2.6)
        line.moveTo(11, 17.5)
        line.lineTo(11, 4)
        line.lineTo(19, 2.5)
        line.lineTo(19, 15)
    return fill, line


def paint_icon(p: QPainter, name: str, r: QRectF, ink: QColor, width: float = 1.8) -> None:
    """The icon drawn into r (a square) in ink."""
    fill, line = icon_paths(name)
    p.save()
    p.translate(r.x(), r.y())
    p.scale(r.width() / 24, r.height() / 24)
    pen = QPen(ink, width * 24 / r.width())
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(ink)
    p.drawPath(fill)
    p.setBrush(Qt.NoBrush)
    p.drawPath(line)
    p.restore()


# ---------------------------------------------------------------- the controls

class Button(QAbstractButton):
    """An icon (play, volume, full screen) or a word (Convert...), in the bar's style; never takes focus."""

    def __init__(self, icon: str = "", text: str = "", tip: str = "", size: int = 36):
        super().__init__()
        self.icon = icon
        self.setText(text)
        self.setToolTip(tip)
        self.setAccessibleName(tip or text)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover)
        self.measured = False  # set as the bar is first shown: see sizeHint
        if text:
            f = QFont(self.font())
            f.setPointSizeF(9.5)
            f.setWeight(QFont.DemiBold)
            self.setFont(f)
            self.setFixedHeight(30)
        else:
            self.setFixedSize(size, size)

    def sizeHint(self) -> QSize:
        """Measured when the bar is first laid out, not when it's made: the first text measured costs Qt 0.1 to
        0.2 s of font set-up, which a song's cover doesn't wait for (Player.show_controls)."""
        if self.text():
            if not self.measured:  # Qt lays the hidden bar out too: a stand-in width until it is shown
                return QSize(80, 30)
            return QSize(int(QFontMetricsF(self.font()).horizontalAdvance(self.text())) + 28, 30)
        return QSize(self.width(), self.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        hot = self.underMouse() and self.isEnabled()
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if self.text():
            p.setPen(QPen(colour("accent" if hot else "border"), 1))
            p.setBrush(colour("accent_soft" if self.isDown() else "surface", 0 if not hot else 255))
            p.drawRoundedRect(r, 8, 8)
            p.setPen(colour("text" if self.isEnabled() else "muted"))
            p.drawText(r, Qt.AlignCenter, self.text())
        else:
            if hot or self.isDown():
                p.setPen(Qt.NoPen)
                p.setBrush(colour("accent_soft"))
                p.drawRoundedRect(r, 9, 9)
            ink = colour("accent" if self.isDown() else "text" if self.isEnabled() else "border")
            inset = 6 if self.icon in ("play", "pause") and self.width() >= 40 else 7
            paint_icon(p, self.icon, QRectF(inset, inset, self.width() - 2 * inset, self.height() - 2 * inset), ink)
        p.end()


class SeekBar(QWidget):
    """The file's time line: click anywhere, or drag. Dragging seeks to keyframes as it goes (scrub) and to the
    exact frame where it's let go (seek)."""
    scrub = Signal(float)
    seek = Signal(float)

    def __init__(self):
        super().__init__()
        self.duration = 0.0
        self.start = 0.0  # where the line starts: 0, or a live stream's window's start (its end is `duration`)
        self.position = 0.0
        self.dragging = False
        self.hover_x: float | None = None
        self.marks: list[float] = []  # chapter starts, drawn as ticks
        self.loop: tuple[float | None, float | None] = (None, None)  # the A-B loop's ends
        self.setFixedHeight(22)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAccessibleName("Position")

    def set_times(self, position: float, duration: float, start: float = 0.0) -> None:
        if duration > 0:
            self.duration = duration
        self.start = start if start < self.duration else 0.0
        if not self.dragging:
            self.position = position
        self.update()

    def _span(self) -> float:
        return self.duration - self.start

    def set_marks(self, marks: list[float]) -> None:
        self.marks = [m for m in marks if m > 0]
        self.update()

    def set_loop(self, a: float | None, b: float | None) -> None:
        self.loop = (a, b)
        self.update()

    def _groove(self) -> QRectF:
        return QRectF(8, self.height() / 2 - 2, max(1.0, self.width() - 16), 4)

    def time_at(self, x: float) -> float:
        g = self._groove()
        return self.start + min(max((x - g.x()) / g.width(), 0.0), 1.0) * self._span()

    def mousePressEvent(self, e) -> None:
        if e.button() != Qt.LeftButton or self.duration <= 0:
            return
        self.dragging = True
        self.position = self.time_at(e.position().x())
        self.scrub.emit(self.position)
        self.update()

    def mouseMoveEvent(self, e) -> None:
        self.hover_x = e.position().x()
        if self.dragging:
            self.position = self.time_at(e.position().x())
            self.scrub.emit(self.position)
        self.update()

    def mouseReleaseEvent(self, e) -> None:
        if self.dragging and e.button() == Qt.LeftButton:
            self.dragging = False
            self.position = self.time_at(e.position().x())
            self.seek.emit(self.position)
            self.update()

    def leaveEvent(self, e) -> None:
        self.hover_x = None
        self.update()

    def changeEvent(self, e) -> None:
        if e.type() == QEvent.EnabledChange:  # a live stream: no hand pointer over a line that can't be clicked
            self.setCursor(Qt.PointingHandCursor if self.isEnabled() else Qt.ArrowCursor)
            self.hover_x = None
            self.update()
        super().changeEvent(e)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        g = self._groove()
        p.setPen(Qt.NoPen)
        if not self.isEnabled():  # live: the line greyed, with no handle and nothing played along it
            p.setBrush(colour("border", 110))
            p.drawRoundedRect(g, 2, 2)
            p.end()
            return
        p.setBrush(colour("border"))
        p.drawRoundedRect(g, 2, 2)

        def x_of(t: float) -> float:
            span = self._span()
            return g.x() + g.width() * min(max((t - self.start) / span, 0.0), 1.0) if span > 0 else g.x()
        a, b = self.loop
        if a is not None:  # the loop: a soft band from A to B (or to the end while B isn't set), a post at each end
            right = x_of(b) if b is not None else x_of(self.duration)
            p.setBrush(colour("accent", 70))
            p.drawRoundedRect(QRectF(x_of(a), g.y() - 5, max(2.0, right - x_of(a)), g.height() + 10), 3, 3)
            p.setBrush(colour("accent"))
            for t in (a, b):
                if t is not None:
                    p.drawRect(QRectF(x_of(t) - 1, g.y() - 6, 2, g.height() + 12))
        share = (self.position - self.start) / self._span() if self._span() > 0 else 0.0
        done = QRectF(g.x(), g.y(), g.width() * min(max(share, 0.0), 1.0), g.height())
        p.setBrush(colour("accent"))
        p.drawRoundedRect(done, 2, 2)
        if self.marks and self.duration > 0:  # chapters: a gap in the line at each start
            p.setBrush(colour("surface"))
            for t in self.marks:
                p.drawRect(QRectF(x_of(t) - 1, g.y() - 1, 2, g.height() + 2))
            p.setBrush(colour("accent"))
        big = self.dragging or self.hover_x is not None
        radius = 7 if big else 5
        p.drawEllipse(QPointF(done.right(), g.center().y()), radius, radius)
        p.end()


class VolumeSlider(QWidget):
    """0 to 100 %: click or drag."""
    moved = Signal(float)

    def __init__(self):
        super().__init__()
        self.value = 1.0
        self.muted = False
        self.setFixedSize(84, 22)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Volume")

    def set_value(self, v: float, muted: bool) -> None:
        self.value, self.muted = v, muted
        self.setToolTip(f"Volume {round(v * 100)}%" + (" (muted)" if muted else ""))
        self.update()

    def _at(self, x: float) -> float:
        return min(max((x - 6) / (self.width() - 12), 0.0), 1.0)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.LeftButton:
            self.moved.emit(self._at(e.position().x()))

    def mouseMoveEvent(self, e) -> None:
        if e.buttons() & Qt.LeftButton:
            self.moved.emit(self._at(e.position().x()))

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        g = QRectF(6, self.height() / 2 - 2, self.width() - 12, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(colour("border"))
        p.drawRoundedRect(g, 2, 2)
        v = 0.0 if self.muted else self.value
        p.setBrush(colour("muted" if self.muted else "accent"))
        p.drawRoundedRect(QRectF(g.x(), g.y(), g.width() * v, g.height()), 2, 2)
        p.drawEllipse(QPointF(g.x() + g.width() * self.value, g.center().y()), 5, 5)
        p.end()


class Floating(QWidget):
    """A frameless window of Qt's laid over reelport's video window: it never takes the keyboard or the
    taskbar, and it's owned by the video window so it stays just above it."""

    def __init__(self, translucent: bool):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        if translucent:
            self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAcceptDrops(True)
        self.player: Player | None = None

    def own(self, video: int) -> None:
        """Makes reelport's window this one's owner (Qt sets it again each time the window is shown)."""
        if not video or QGuiApplication.platformName() != "windows":
            return
        self.winId()
        foreign = QWindow.fromWinId(video)
        self.windowHandle().setTransientParent(foreign)
        self._foreign = foreign  # kept alive with this window

    def join(self, host: QWidget) -> None:
        """Makes this a part of the player's own window (playerwindow.VideoWindow) instead of one above it. The keys
        stay with the window, but for what takes text."""
        self.setParent(host, Qt.Widget)
        for w in (self, *self.findChildren(QWidget)):
            if not isinstance(w, QLineEdit):
                w.setFocusPolicy(Qt.NoFocus)

    def wipe(self, p: QPainter, c: QColor) -> None:
        """Clears a see-through window to `c` before it is painted. A part of the player's own window is painted over
        the picture already there, which clearing would take out."""
        if self.isWindow():
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(self.rect(), c)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)

    def _client(self, e) -> tuple[float, float]:
        """Where the pointer is, in the units of the player's client_rect."""
        dpr = 1.0 if self.player is not None and self.player.host is not None else self.devicePixelRatioF()
        return e.position().x() * dpr, e.position().y() * dpr

    # input that lands on these windows is the player's too
    def mousePressEvent(self, e) -> None:
        if self.player:
            self.player.activity()
            self.player.focus_video()

    def mouseDoubleClickEvent(self, e) -> None:
        if self.player and e.button() == Qt.LeftButton:
            self.player.toggle_fullscreen()

    def mouseMoveEvent(self, e) -> None:
        if self.player:
            self.player.activity()

    def wheelEvent(self, e) -> None:
        if self.player:
            self.player.wheel(e.angleDelta().y() / 120)

    def contextMenuEvent(self, e) -> None:
        if self.player:
            self.player.show_menu(e.globalPos())

    def dragEnterEvent(self, e) -> None:
        if dropped(e.mimeData()):
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        got = dropped(e.mimeData())
        if got and self.player:
            e.acceptProposedAction()
            self.player.open_dropped(got)


def dropped(md) -> list[str]:
    """What a drop (or the clipboard) holds that the player opens: files, and links to the web (a link dragged
    from a browser comes as text/uri-list; a link copied as text, one a line)."""
    if md is None:
        return []
    got = []
    if md.hasUrls():
        for u in md.urls():
            if u.isLocalFile():
                got.append(u.toLocalFile())
            elif u.scheme().lower() in ("http", "https", "udp", "rtsp", "rtsps"):
                got.append(u.toString())
    if not got and md.hasText():
        got = [line.strip() for line in md.text().splitlines() if quickplay.is_url(line.strip())]
    return got


class Dropper(Floating):
    """The eyedropper: an all but invisible window over the video while picking a colour from the paused frame.
    It takes the clicks and the pointer's moves; the keys stay with the video window (Esc comes through key())."""

    def __init__(self):
        super().__init__(translucent=True)
        self.setObjectName("playerDropper")
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        self.wipe(p, QColor(0, 0, 0, 1))  # 1 in 255: still takes the clicks, shows nothing
        p.end()

    def mouseMoveEvent(self, e) -> None:
        if self.player:
            self.player.dropper_at(*self._client(e))

    def mousePressEvent(self, e) -> None:
        if not self.player:
            return
        if e.button() == Qt.LeftButton:
            self.player.dropper_pick(*self._client(e))
        else:
            self.player.stop_dropper()

    def mouseDoubleClickEvent(self, e) -> None:
        pass

    def contextMenuEvent(self, e) -> None:
        pass


class MenuPad(Floating):
    """Over a DVD's menu while it shows: an all but invisible window that takes the pointer, so a button lights up
    under it and a click presses it (reelport's dvd_point). The keys stay with the video window."""

    def __init__(self):
        super().__init__(translucent=True)
        self.setObjectName("playerMenuPad")
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        self.wipe(p, QColor(0, 0, 0, 1))  # 1 in 255: still takes the clicks, shows nothing
        p.end()

    def mouseMoveEvent(self, e) -> None:
        if self.player:
            self.player.activity()
            self.player.menu_point(*self._client(e), press=False)

    def mousePressEvent(self, e) -> None:
        if self.player and e.button() == Qt.LeftButton:
            self.player.menu_point(*self._client(e), press=True)


class Bar(Floating):
    """The controls: the time line on top; play, the time, the name, the volume, Convert..., Edit... and full
    screen under it. A rounded card in the theme's surface colour, slightly see-through."""

    def __init__(self):
        super().__init__(translucent=True)
        self.setObjectName("playerBar")
        self.setStyleSheet("QWidget { background: transparent; }")  # the card is painted below, words on it
        self.setWindowTitle("Latheport controls")
        self.setMouseTracking(True)
        self.painted = False
        self.seekbar = SeekBar()
        self.prev = Button("prev", tip="Previous file (P)", size=32)
        self.play = Button("play", tip="Play (Space)", size=40)
        self.next = Button("next", tip="Next file (N)", size=32)
        self.time = QWidget()
        self.time.setFixedHeight(30)
        self.time_text = "0:00 / 0:00"
        self.time.paintEvent = self._paint_time
        self.name = QWidget()
        self.name.setFixedHeight(30)
        self.name_text = ""
        self.notice_text = ""  # shown in the name's place for a moment (Player.notice)
        self.name.paintEvent = self._paint_name
        self.speed = Button(text=speed_text(1.0), tip="Speed (] faster, [ slower, = normal)")
        self.chapters = Button("chapters", tip="Chapters (C; Page Up, Page Down)", size=32)
        self.list = Button("list", tip="Playlist (Ctrl+L)", size=32)
        self.volume_btn = Button("volume2", tip="Mute (M)")
        self.volume = VolumeSlider()
        self.convert = Button(text="Convert…", tip="Convert this file in Latheport's main window")
        self.edit = Button(text="Edit…", tip="Trim, crop and adjust this file in Latheport's editor")
        self.mini = Button("mini", tip="Mini player (Ctrl+M)", size=32)
        self.full = Button("full", tip="Full screen (F, double-click)")
        self.prev.hide()
        self.next.hide()
        self.chapters.hide()
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.seekbar)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(self.prev)
        row.addWidget(self.play)
        row.addWidget(self.next)
        row.addWidget(self.time)
        row.addSpacing(6)
        row.addWidget(self.name, 1)
        row.addSpacing(6)
        row.addWidget(self.speed)
        row.addWidget(self.chapters)
        row.addWidget(self.list)
        row.addWidget(self.volume_btn)
        row.addWidget(self.volume)
        row.addSpacing(8)
        row.addWidget(self.convert)
        row.addWidget(self.edit)
        row.addWidget(self.mini)
        row.addWidget(self.full)
        self.is_mini = False
        self.full_only = (self.speed, self.list, self.volume, self.convert, self.edit, self.full)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 6, 12, 8)
        lay.setSpacing(2)
        lay.addLayout(top)
        lay.addLayout(row)
        f = QFont(self.font())
        f.setPointSizeF(9.5)
        self.time.setFont(f)
        self.name.setFont(f)
        self.fit_due = True  # measured as the bar is first shown (see Button.sizeHint)

    def setVisible(self, visible: bool) -> None:
        if visible and self.fit_due:
            for b in (self.convert, self.edit, self.speed):
                b.measured = True
                b.updateGeometry()
            self._fit_time()
        super().setVisible(visible)

    def set_mini(self, on: bool, chapters: bool) -> None:
        """The mini player's bar: play, the time and the way back; the rest waits for the full window."""
        self.is_mini = on
        for w in self.full_only:
            w.setVisible(not on)
        self.chapters.setVisible(chapters and not on)
        self.mini.icon = "unmini" if on else "mini"
        self.mini.setToolTip("Back to the full window (Ctrl+M)" if on else "Mini player (Ctrl+M)")
        self.mini.update()

    def _fit_time(self) -> None:
        """Wide enough for any time of this length, so the name beside it doesn't move as the seconds go by."""
        self.fit_due = False
        widest = "".join("0" if ch.isdigit() else ch for ch in self.time_text)
        self.time.setFixedWidth(int(QFontMetricsF(self.time.font()).horizontalAdvance(widest)) + 8)

    def set_time_text(self, text: str) -> None:
        if text != self.time_text:
            if len(text) != len(self.time_text):
                self.time_text = text
                if not self.fit_due:
                    self._fit_time()
            self.time_text = text
            if self.isVisible():
                self.time.update()

    def set_name(self, text: str) -> None:
        self.name_text = text
        self.name.setToolTip(text)
        self.name.update()

    def _paint_time(self, e) -> None:
        p = QPainter(self.time)
        p.setPen(colour("text"))
        p.drawText(QRectF(self.time.rect()), Qt.AlignVCenter | Qt.AlignLeft, self.time_text)
        p.end()

    def set_notice(self, text: str) -> None:
        self.notice_text = text
        self.name.update()

    def _paint_name(self, e) -> None:
        p = QPainter(self.name)
        notice = bool(self.notice_text)
        if notice:
            f = QFont(self.name.font())
            f.setWeight(QFont.DemiBold)
            p.setFont(f)
        p.setPen(colour("accent" if notice else "muted"))
        fm = QFontMetricsF(p.font())
        p.drawText(QRectF(self.name.rect()), Qt.AlignVCenter | Qt.AlignLeft,
                   fm.elidedText(self.notice_text or self.name_text, Qt.ElideMiddle, self.name.width()))
        p.end()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self.wipe(p, QColor(0, 0, 0, 0))
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(colour("border", 200), 1))
        p.setBrush(colour("surface", 235))
        p.drawRoundedRect(r, 12, 12)
        p.end()
        if not self.painted:
            self.painted = True
            if self.player:
                QTimer.singleShot(0, self.player.controls_shown)


class VisualView(QWidget):
    """Where reelport draws the visualizer: a native child window of the song panel, the size of a wide cover.
    reelport makes its own swap chain on it and draws all of it; Qt paints it only until then (the card on the
    panel's background, so it never shows black). In Latheport's own video window (`host`) reelport has no window to draw
    into: Qt paints its pictures. Clicks, the wheel and the right-click menu go on to the panel."""

    def __init__(self, panel: QWidget, native: bool):
        super().__init__(panel)
        self.native = native
        self.feed: livepicture.Feed | None = None
        self.session: reelport.Player | None = None
        self.seen, self.stale = False, True  # on screen; to be drawn once though nothing plays (the feed's thread reads them)
        if native:
            self.setAttribute(Qt.WA_NativeWindow)
            self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setMouseTracking(True)

    def host(self, session: reelport.Player) -> None:
        """Takes the visualizer's pictures from `session` (attached with host=True) while it plays and this is seen."""
        def take() -> tuple[int, int, bytes]:
            self.stale = False
            return session.visual_snapshot()

        def wanted() -> bool:
            return self.seen and (self.stale or session.state == reelport.State.PLAYING)
        self.session = session
        self.fit()
        self.feed = livepicture.Feed(take, wanted, self)
        self.feed.changed.connect(self.update)

    def fit(self) -> None:
        if self.session is None:
            return
        scale = self.devicePixelRatioF()
        with contextlib.suppress(reelport.ReelportError):
            self.session.visual_size(max(1, round(self.width() * scale)), max(1, round(self.height() * scale)), scale)
        self.redraw()

    def redraw(self) -> None:
        """Its size, colours or style changed: drawn anew though paused."""
        self.stale = True
        if self.feed is not None:
            self.feed.kick()

    def stop(self) -> None:
        if self.feed is not None:
            self.feed.stop()
            self.feed = self.session = None

    def resizeEvent(self, e) -> None:
        self.fit()

    def showEvent(self, e) -> None:
        self.seen = True
        self.fit()

    def hideEvent(self, e) -> None:
        self.seen = False

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        if self.feed is not None and self.feed.image is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(self.rect(), self.feed.image)
            p.end()
            return
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), colour("bg"))
        p.setPen(QPen(colour("border"), 1))
        p.setBrush(colour("surface"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)
        p.end()


class Panel(Floating):
    """What a song shows (the cover, or a note and the title) and what a file that can't be played shows (why,
    and what else to do with it), over the whole video window.

    A song without a cover shows the visualizer (the widget `visual_factory` makes, a callable taking the panel)
    where the cover would be, when `visual_wanted`; else the note."""
    visual_factory = None

    def __init__(self):
        super().__init__(translucent=False)
        self.setObjectName("playerPanel")
        self.setWindowTitle("Latheport")
        self.setMouseTracking(True)
        self.picture: QImage | None = None
        self.title = ""
        self.subtitle = ""
        self.error = ""
        self.visual: QWidget | None = None
        self.visual_wanted = True
        self.song = False
        self.words = False  # the first paint leaves the words out (they follow at once): see paintEvent
        self.after_first_paint = None
        # what a file that can't be played offers to do about it (Install FFmpeg), under why
        self.action = QPushButton(self)
        self.action.setObjectName("primary")
        self.action.hide()

    def show_song(self, title: str, subtitle: str, picture: QImage | None) -> None:
        self.error = ""
        self.song = True
        self.title, self.subtitle, self.picture = title, subtitle, picture
        self.show_visual()

    def show_error(self, title: str, text: str, action: str = "") -> None:
        """Why the file can't be played; `action` is the text of a button under it (none when empty), whose
        clicked signal the player connects."""
        self.title, self.error, self.subtitle, self.picture = title, text, "", None
        self.song = False
        self.action.setText(action)
        self.action.setEnabled(True)
        self.action.setVisible(bool(action))
        self.place_action()
        self.show_visual()

    def place_action(self) -> None:
        """The button under the words of an error (see paintEvent: the title, then up to 80 pixels of text)."""
        if self.action.isHidden():
            return
        _side, top, _room = self.layout_art()
        hint = self.action.sizeHint()
        w = max(hint.width() + 24, 160)
        self.action.setGeometry(round((self.width() - w) / 2), round(top + 30 + 4 + 84), w, hint.height())

    def set_visual_wanted(self, on: bool) -> None:
        self.visual_wanted = on
        self.show_visual()

    def visual_shown(self) -> bool:
        return self.visual is not None and not self.visual.isHidden()

    def show_visual(self) -> None:
        """The visualizer for a song without a cover (when wanted and one can be made), else nothing."""
        want = self.song and not self.error and self.picture is None and self.visual_wanted
        if want and self.visual is None and self.visual_factory is not None:
            self.visual = self.visual_factory(self)
        if self.visual is not None:
            self.visual.setGeometry(self.visual_rect())
            self.visual.setVisible(want)
        self.update()

    def layout_art(self) -> tuple[float, float, float]:
        """(side, top, room): the cover's side, its top, and the height the bar leaves free."""
        w, h = self.width(), self.height()
        room = h - BAR_H - 2 * MARGIN
        side = max(48.0, min(w * 0.5, room * 0.62, 520.0))
        text_h = 30 + (22 if self.subtitle else 0) + (60 if self.error else 0) + (48 if self.error and not self.action.isHidden() else 0)
        art = 0.0 if self.error else side
        return side, max(MARGIN, (room - art - 20 - text_h) / 2), room

    def visual_rect(self):
        """Where the visualizer goes: as tall as the cover and VISUAL_W times as wide (within the margins)."""
        side, top, _room = self.layout_art()
        vw = max(side, min(self.width() - 4 * MARGIN, side * VISUAL_W))
        return QRect(round((self.width() - vw) / 2), round(top), round(vw), round(side))

    def resizeEvent(self, e) -> None:
        if self.visual is not None:
            self.visual.setGeometry(self.visual_rect())
        self.place_action()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), colour("bg"))
        w = self.width()
        side, top, _room = self.layout_art()
        title_f = QFont(self.font())
        title_f.setPointSizeF(15 if not self.error else 13)
        title_f.setWeight(QFont.DemiBold)
        body_f = QFont(self.font())
        body_f.setPointSizeF(10)
        first = not self.words
        if first:
            # The first paint: the cover (or the note) alone, then the words and the bar straight after. Qt's
            # first text costs 0.1 to 0.2 s of font set-up, and the cover needn't wait for it.
            self.words = True
            QTimer.singleShot(0, self.update)
            if self.after_first_paint is not None:
                QTimer.singleShot(0, self.after_first_paint)
                self.after_first_paint = None
        if not self.error:
            box = QRectF((w - side) / 2, top, side, side)
            if self.picture is not None and not self.picture.isNull():
                img = self.picture
                scale = min(side / img.width(), side / img.height())
                tw, th = img.width() * scale, img.height() * scale
                target = QRectF((w - tw) / 2, top + (side - th) / 2, tw, th)
                clip = QPainterPath()
                clip.addRoundedRect(target, 12, 12)
                p.save()
                p.setClipPath(clip)
                p.drawImage(target, img)
                p.restore()
            elif not self.visual_shown():
                p.setPen(QPen(colour("border"), 1))
                p.setBrush(colour("surface"))
                p.drawRoundedRect(box, 16, 16)
                g = side * 0.36
                paint_icon(p, "note", QRectF(box.center().x() - g / 2, box.center().y() - g / 2, g, g), colour("accent"))
            y = top + side + 20
        else:
            y = top
        if first:
            p.end()
            return
        p.setFont(title_f)
        p.setPen(colour("text"))
        fm = QFontMetricsF(title_f)
        p.drawText(QRectF(MARGIN, y, w - 2 * MARGIN, 30), Qt.AlignHCenter | Qt.AlignVCenter,
                   fm.elidedText(self.title, Qt.ElideMiddle, w - 2 * MARGIN))
        y += 30
        p.setFont(body_f)
        p.setPen(colour("muted"))
        if self.subtitle:
            p.drawText(QRectF(MARGIN, y, w - 2 * MARGIN, 22), Qt.AlignHCenter | Qt.AlignVCenter,
                       QFontMetricsF(body_f).elidedText(self.subtitle, Qt.ElideRight, w - 2 * MARGIN))
        if self.error:
            p.drawText(QRectF(MARGIN * 2, y + 4, w - 4 * MARGIN, 80), Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                       self.error)
        p.end()


class SoundNote(Floating):
    """A video's sound that can't be played: a card at the top of the picture, which plays on. Why, and what to do
    about it (Install FFmpeg) when there is something; the cross puts it away."""

    def __init__(self):
        super().__init__(translucent=True)
        self.setObjectName("playerSoundNote")
        self.setWindowTitle("Latheport sound")
        self.title = QLabel()
        self.text = QLabel()
        self.text.setWordWrap(True)
        f = QFont(self.font())
        f.setPointSizeF(10.5)
        f.setWeight(QFont.DemiBold)
        self.title.setFont(f)
        b = QFont(self.font())
        b.setPointSizeF(9.5)
        self.text.setFont(b)
        self.action = QPushButton()
        self.action.setObjectName("primary")
        self.action.setFocusPolicy(Qt.NoFocus)
        self.close_btn = Button("close", tip="Close this note", size=28)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.addWidget(self.title, 1)
        top.addWidget(self.close_btn, 0, Qt.AlignTop)
        row = QHBoxLayout()
        row.setContentsMargins(0, 4, 0, 0)
        row.addWidget(self.action)
        row.addStretch(1)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 10, 10, 14)
        lay.setSpacing(4)
        lay.addLayout(top)
        lay.addWidget(self.text)
        lay.addLayout(row)
        self.close_btn.clicked.connect(self.hide)

    def show_note(self, title: str, text: str, action: str = "") -> None:
        """What the note says; `action` the text of its button (none when empty)."""
        for w, key in ((self.title, "text"), (self.text, "muted")):
            w.setStyleSheet(f"color: {colour(key).name()}; background: transparent;")
        self.title.setText(title)
        self.text.setText(text)
        self.action.setText(action)
        self.action.setEnabled(True)
        self.action.setVisible(bool(action))

    def height_for(self, width: int) -> int:
        lay = self.layout()
        lay.activate()
        return max(lay.minimumSize().height(), lay.heightForWidth(width) if lay.hasHeightForWidth() else 0)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self.wipe(p, QColor(0, 0, 0, 0))
        p.setPen(QPen(colour("border", 200), 1))
        p.setBrush(colour("surface", 240))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        p.end()


def note_layout(rect: tuple[int, int, int, int], scale: float, height_for) -> tuple[int, int, int, int]:
    """The sound note's rectangle: centred at the top of the video, at most NOTE_W wide; `height_for(width)` gives
    its height for a width (in the note's own, logical pixels)."""
    x, y, w, _h = rect
    margin = round((MARGIN if w >= 560 else 8) * scale)
    nw = min(w - 2 * margin, round(NOTE_W * scale))
    nh = round(height_for(max(1, round(nw / scale))) * scale)
    return x + (w - nw) // 2, y + margin, nw, nh


def sound_problem(sound: str) -> str | None:
    """Why a playing file's sound isn't played, from rp_stats' "sound" ("none (why)"); None when it plays or the
    file has no sound at all."""
    if not sound.startswith("none (") or not sound.endswith(")"):
        return None
    why = sound[len("none ("):-1]
    return None if why in ("no sound track", "") else why


FFMPEG_MAY = "FFmpeg may play it"  # reelport's words when FFmpeg's path would let it play (ffmpeg::NEEDED)


def sound_why(why: str) -> str:
    """reelport's reason in the user's words: damaged, or a format Latheport can't play, named the way the file
    names it when reelport says ("(A_MS/ACM found)", "MPEG audio layer I (MP1) is recognised but ..."); at most
    200 characters."""
    why = why.split("; FFmpeg can't either")[0].split("; " + FFMPEG_MAY)[0].strip()
    if "damaged" in why.lower():
        return "Its sound is damaged."
    found = why.rsplit("(", 1)[-1][:-len(" found)")] if why.endswith(" found)") else ""
    kind = found or (why.split(" is recognised")[0] if " is recognised" in why else "")
    if len(kind) > 150:
        kind = kind[:147].rstrip() + "..."
    return f"Its sound is in a format Latheport can't play ({kind})." if kind else \
        "Its sound is in a format Latheport can't play."


def _label(e) -> str:
    """What the playlist shows for an entry: an address's label (its list's title for it), a file's name."""
    return e.label if isinstance(e, (playlist.Address, discs.Disc)) else e.name


class QueueModel(QAbstractListModel):
    """The playlist panel's rows, made when Qt asks for them (50,000 channels cost a list of row numbers, nothing
    more): the entries in order; for an IPTV list, a heading row for each group (its name and how many channels it
    has, folded or open) with its channels under it, the channels with no group in their place without a heading. A
    filter keeps the entries whose name, group or channel number holds every word typed (no case), their groups
    open."""

    def __init__(self):
        super().__init__()
        self.entries: list = []
        self.current = -1
        self.groups: list[tuple[str, list[int]]] = []  # (name, entry indices); "": the channels with no group
        self.folded: set[str] = set()
        self.query: list[str] = []
        self.keys: list[str] | None = None  # each entry's text to filter on (made at the first filter)
        self.dead: set[str] = set()  # addresses that didn't answer (shown so)
        self.rows: list[int] = []  # an entry's index, or -(g + 1) for group g's heading
        self.row_of: dict[int, int] = {}

    def set_entries(self, entries: list, index: int) -> bool:
        """Takes the playlist (False when it is the one shown: only the current entry changes)."""
        if entries == self.entries:
            self.set_current(index)
            return False
        self.entries, self.current, self.keys = list(entries), index, None
        groups: dict[str, list[int]] = {}
        for i, e in enumerate(self.entries):
            groups.setdefault(getattr(e, "category", ""), []).append(i)
        self.groups = list(groups.items()) if len(groups) > 1 or "" not in groups else []
        self.folded &= set(groups)
        self._rows()
        return True

    @property
    def grouped(self) -> bool:
        return bool(self.groups)

    def set_query(self, text: str) -> None:
        words = text.casefold().split()
        if words == self.query:
            return
        if words and self.keys is None:
            self.keys = [f"{_label(e)} {getattr(e, 'category', '')} {getattr(e, 'chno', '')}".casefold()
                         for e in self.entries]
        self.query = words
        self._rows()

    def toggle(self, row: int) -> None:
        """Folds or opens the group whose heading is at `row`."""
        g = -self.rows[row] - 1 if 0 <= row < len(self.rows) and self.rows[row] < 0 else None
        if g is None:
            return
        name = self.groups[g][0]
        self.folded ^= {name}
        self._rows()

    def _match(self, i: int) -> bool:
        k = self.keys[i] if self.keys is not None else ""
        return all(w in k for w in self.query)

    def _rows(self) -> None:
        self.beginResetModel()
        rows: list[int] = []
        if not self.groups:
            rows = [i for i in range(len(self.entries)) if self._match(i)] if self.query else list(range(len(self.entries)))
        else:
            for g, (name, members) in enumerate(self.groups):
                shown = [i for i in members if self._match(i)] if self.query else members
                if not name:
                    rows += shown
                    continue
                if self.query and not shown:
                    continue
                rows.append(-(g + 1))
                if self.query or name not in self.folded:
                    rows += shown
        self.rows = rows
        self.row_of = {}
        self.endResetModel()

    def row_of_entry(self, i: int) -> int | None:
        if not self.row_of and self.rows:
            self.row_of = {e: r for r, e in enumerate(self.rows) if e >= 0}
        return self.row_of.get(i)

    def set_current(self, index: int) -> None:
        old, self.current = self.current, index
        for i in (old, index):
            r = self.row_of_entry(i)
            if r is not None:
                self.dataChanged.emit(self.index(r, 0), self.index(r, 0))

    def entry_at(self, row: int) -> int | None:
        """The entry index shown at `row` (None for a heading)."""
        return self.rows[row] if 0 <= row < len(self.rows) and self.rows[row] >= 0 else None

    def rowCount(self, parent=None) -> int:
        return 0 if parent is not None and parent.isValid() else len(self.rows)

    def data(self, ix, role=Qt.DisplayRole):
        r = ix.row()
        if not 0 <= r < len(self.rows):
            return None
        i = self.rows[r]
        if i < 0:
            name, members = self.groups[-i - 1]
            if role == Qt.DisplayRole:
                n = sum(1 for m in members if self._match(m)) if self.query else len(members)
                return f"{'▸' if name in self.folded and not self.query else '▾'}  {name}  ({n})"
            if role == Qt.FontRole:
                f = QFont()
                f.setWeight(QFont.DemiBold)
                return f
            if role == Qt.ToolTipRole:
                return f"{name}: click to fold or open"
            return None
        e = self.entries[i]
        if role == Qt.DisplayRole:
            text = f"{i + 1}.  {_label(e)}"
            return text + "  ·  no answer" if str(e) in self.dead else text
        if role == Qt.ToolTipRole:
            return str(e)
        if role == Qt.ForegroundRole:
            if i == self.current:
                return colour("accent")
            return colour("muted") if str(e) in self.dead else None
        if role == Qt.FontRole and i == self.current:
            f = QFont()
            f.setWeight(QFont.DemiBold)
            return f
        return None


class QueueRow:
    """One row of the playlist panel, as QListWidget's items gave it (its text, tooltip, colour, font)."""

    def __init__(self, view: QueueView, row: int):
        self.view, self.row = view, row

    def _data(self, role):
        return self.view.model().data(self.view.model().index(self.row, 0), role)

    def text(self) -> str:
        return str(self._data(Qt.DisplayRole) or "")

    def toolTip(self) -> str:
        return str(self._data(Qt.ToolTipRole) or "")

    def foreground(self) -> QBrush:
        c = self._data(Qt.ForegroundRole)
        return QBrush(c) if c is not None else QBrush()

    def font(self) -> QFont:
        return self._data(Qt.FontRole) or QFont()


class QueueView(QListView):
    """The playlist panel's list: a click on a group's heading folds or opens it, a double-click on an entry plays
    it (itemDoubleClicked), as QListWidget's count(), item() and row() give it."""
    itemDoubleClicked = Signal(object)

    def __init__(self, model: QueueModel):
        super().__init__()
        self.setModel(model)
        self.setUniformItemSizes(True)
        self.setLayoutMode(QListView.Batched)
        self.setBatchSize(500)
        self.clicked.connect(lambda ix: model.toggle(ix.row()) if model.entry_at(ix.row()) is None else None)
        self.doubleClicked.connect(lambda ix: model.entry_at(ix.row()) is not None
                                   and self.itemDoubleClicked.emit(QueueRow(self, ix.row())))

    def count(self) -> int:
        return self.model().rowCount()

    def hint(self) -> str:
        """What an empty list says."""
        m = self.model()
        return "" if self.count() else "Nothing here matches" if m.entries else "Add files, or drop them on the player"

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if words := self.hint():
            from .fields import draw_hint
            draw_hint(self, words)

    def item(self, row: int) -> QueueRow | None:
        return QueueRow(self, row) if 0 <= row < self.count() else None

    def row(self, it: QueueRow) -> int:
        return it.row

    def itemAt(self, pos) -> QueueRow | None:
        ix = self.indexAt(pos)
        return QueueRow(self, ix.row()) if ix.isValid() else None


class ListPanel(Floating):
    """The playlist, down the right of the video: the files in order (the one playing in the accent), a
    double-click plays one, and Add, Open and Save under them. An IPTV list shows its groups, each folded or open
    with a click; a filter over a long list keeps the channels whose name, group or number holds what is typed (a
    click in it lets the panel take the keyboard; Enter plays the first, Esc puts it away). Made the first time it's
    wanted."""

    FILTER_FROM = 30  # entries: the filter shows for a list this long, or one with groups

    def __init__(self):
        super().__init__(translucent=False)
        self.setObjectName("playerList")
        self.setWindowTitle("Latheport playlist")
        self.title = QLabel("Playlist")
        f = QFont(self.title.font())
        f.setPointSizeF(11)
        f.setWeight(QFont.DemiBold)
        self.title.setFont(f)
        self.count = QLabel("")
        self.count.setObjectName("legend")
        self.model = QueueModel()
        self.items = QueueView(self.model)
        self.items.setObjectName("queue")
        self.items.setFocusPolicy(Qt.NoFocus)
        self.items.setContextMenuPolicy(Qt.CustomContextMenu)
        self.items.itemDoubleClicked.connect(self._play_row)
        self.items.customContextMenuRequested.connect(self._item_menu)
        self.filter = QLineEdit()
        self.filter.setObjectName("filter")
        self.filter.setPlaceholderText("Filter")
        self.filter.setClearButtonEnabled(True)
        self.filter.setToolTip("Type part of a name, a group or a number (Esc: done)")
        self.filter.textChanged.connect(self.set_filter)
        self.filter.returnPressed.connect(self._play_first)
        self.filter.installEventFilter(self)
        self.filter.hide()
        self.keyboard = False  # the panel takes the keyboard (while the filter is typed in)
        self.add = QPushButton("Add…")
        self.open = QPushButton("Open…")
        self.save = QPushButton("Save…")
        for b, tip in ((self.add, "Add files to the end"), (self.open, "Open an M3U or M3U8 playlist"),
                       (self.save, "Save this list as an M3U8 playlist (Ctrl+S)")):
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(tip)
        self.add.clicked.connect(lambda: self.player and self.player.open_files_dialog(play=False))
        self.open.clicked.connect(lambda: self.player and self.player.load_playlist())
        self.save.clicked.connect(lambda: self.player and self.player.save_playlist())
        head = QHBoxLayout()
        head.addWidget(self.title)
        head.addStretch(1)
        head.addWidget(self.count)
        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        for b in (self.add, self.open, self.save):
            buttons.addWidget(b)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 12)
        lay.setSpacing(8)
        lay.addLayout(head)
        lay.addWidget(self.filter)
        lay.addWidget(self.items, 1)
        lay.addLayout(buttons)

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), colour("bg"))
        p.setPen(QPen(colour("border"), 1))
        p.drawRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        p.end()

    def show_list(self, items: list[Path], index: int) -> None:
        """Shows the playlist (only the current entry's look changes when the list is the one shown)."""
        m = self.model
        if not m.set_entries(items, index):
            r = m.row_of_entry(index)
            if r is not None:
                self.items.scrollTo(m.index(r, 0))
            return
        channels = m.grouped
        n = len(items)
        what = "channel" if channels else "title" if items and all(isinstance(i, discs.Disc) for i in items) else "file"
        self.what = f"{what}{'s' if n != 1 else ''}"
        self.show_count()
        self.filter.setVisible(channels or n >= self.FILTER_FROM)
        self.filter.setPlaceholderText("Filter channels" if channels else "Filter")
        if not self.filter.isVisible() and self.filter.text():
            self.filter.clear()
        r = m.row_of_entry(index)
        if r is not None:
            self.items.scrollTo(m.index(r, 0))
        self.save.setEnabled(bool(items))

    def show_count(self) -> None:
        """How many entries the list has; with a filter, how many of them it keeps."""
        m = self.model
        n = len(m.entries)
        kept = f"{sum(1 for r in m.rows if r >= 0):,} of " if m.query else ""
        self.count.setText(f"{kept}{n:,} {self.what}")

    def set_filter(self, text: str) -> None:
        self.model.set_query(text)
        self.show_count()
        r = self.model.row_of_entry(self.model.current)
        if r is not None:
            self.items.scrollTo(self.model.index(r, 0))

    def mark_dead(self, address: str) -> None:
        """An address that didn't answer: its row says so."""
        self.model.dead.add(address)
        self.model.set_current(self.model.current)
        for i, e in enumerate(self.model.entries):
            if str(e) == address:
                r = self.model.row_of_entry(i)
                if r is not None:
                    self.model.dataChanged.emit(self.model.index(r, 0), self.model.index(r, 0))

    def _play_row(self, it: QueueRow) -> None:
        i = self.model.entry_at(it.row)
        if i is not None and self.player:
            self.player.play_index(i)

    def _play_first(self) -> None:
        r = next((r for r in range(len(self.model.rows)) if self.model.rows[r] >= 0), None)
        if r is not None and self.player:
            self.player.play_index(self.model.rows[r])
        self.give_keyboard_back()

    def take_keyboard(self) -> None:
        """A click in the filter: the panel takes the keyboard (it never does otherwise) until Esc or Enter."""
        if self.keyboard:
            return
        self.keyboard = True
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating, False)
        self.show()
        if self.player:
            self.player.place()
        self.activateWindow()
        self.filter.setFocus(Qt.MouseFocusReason)

    def give_keyboard_back(self) -> None:
        if not self.keyboard:
            return
        self.keyboard = False
        self.filter.clearFocus()
        self.setWindowFlag(Qt.WindowDoesNotAcceptFocus, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        if self.player:
            self.show()
            self.player.place()
            self.player.focus_video()

    def eventFilter(self, obj, ev) -> bool:
        if obj is self.filter:
            if ev.type() == QEvent.MouseButtonPress:
                self.take_keyboard()
            elif ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Escape:
                if self.filter.text():
                    self.filter.clear()
                self.give_keyboard_back()
                return True
            elif ev.type() == QEvent.FocusOut and self.keyboard and not self.isActiveWindow():
                QTimer.singleShot(0, self.give_keyboard_back)
        return super().eventFilter(obj, ev)

    def _item_menu(self, pos) -> None:
        it = self.items.itemAt(pos)
        if it is None or not self.player:
            return
        row = self.items.row(it)
        i = self.model.entry_at(row)
        m = QMenu(self)
        if i is None:
            name = self.model.groups[-self.model.rows[row] - 1][0]
            m.addAction("Open the group" if name in self.model.folded else "Fold the group",
                        lambda: self.model.toggle(row))
        else:
            m.addAction("Play", lambda: self.player.play_index(i))
            m.addAction("Remove from the playlist", lambda: self.player.remove_index(i))
        m.popup(self.items.viewport().mapToGlobal(pos))


# ---------------------------------------------------------------- the player

def layout(rect: tuple[int, int, int, int], scale: float) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """(bar, panel) rectangles for the video's client area `rect` at this DPI scale (physical pixels): the bar
    centred at the bottom, at most BAR_W wide, MARGIN in from the edges (less in a small window); the panel all of it."""
    x, y, w, h = rect
    margin = round((MARGIN if w >= 560 else 8) * scale)
    bw = min(w - 2 * margin, round(BAR_W * scale))
    bh = round(BAR_H * scale)
    return (x + (w - bw) // 2, y + h - margin - bh, bw, bh), (x, y, w, h)


def picture_rect(cw: int, ch: int, fw: int, fh: int) -> tuple[int, int, int, int]:
    """Where a fw x fh frame shows in a cw x ch client area: as large as fits, its shape kept, centred (bars on two
    sides). (x, y, w, h) in the client's pixels."""
    if fw <= 0 or fh <= 0 or cw <= 0 or ch <= 0:
        return 0, 0, 0, 0
    if cw * fh >= ch * fw:  # the window is wider than the picture: bars left and right
        w, h = round(ch * fw / fh), ch
    else:
        w, h = cw, round(cw * fh / fw)
    return (cw - w) // 2, (ch - h) // 2, w, h


def frame_pixel(px: float, py: float, rect: tuple[int, int, int, int], fw: int, fh: int) -> tuple[int, int] | None:
    """The frame's pixel under client pixel (px, py), or None on the bars."""
    x, y, w, h = rect
    if w <= 0 or h <= 0 or not (x <= px < x + w and y <= py < y + h):
        return None
    return min(fw - 1, int((px - x) * fw / w)), min(fh - 1, int((py - y) * fh / h))


def list_layout(rect: tuple[int, int, int, int], scale: float) -> tuple[int, int, int, int]:
    """The playlist panel's rectangle: down the right of the video, above the bar, LIST_W wide (at most 45% of it)."""
    x, y, w, h = rect
    margin = round((MARGIN if w >= 560 else 8) * scale)
    pw = min(round(LIST_W * scale), int(w * 0.45))
    ph = max(round(120 * scale), h - 3 * margin - round(BAR_H * scale))
    return x + w - margin - pw, y + margin, pw, ph


def menu_height(m: QMenu) -> int:
    """How tall a menu is in one column."""
    m.ensurePolished()
    m.sizeHint()  # lays its entries out
    return sum(m.actionGeometry(a).height() for a in m.actions() if a.isVisible()) + 10  # its edge and padding


def fit_menu(m: QMenu, room: int) -> None:
    """A long menu on a low screen: its entries closer together, and scrolling when that isn't enough, instead of a second
    column with the last entry in it."""
    for gap in (5, 4, 3, 2):
        if menu_height(m) <= room:
            return
        m.setStyleSheet(f"QMenu {{ menu-scrollable: 1; }} QMenu::item {{ padding: {gap}px 28px {gap}px 20px; }}"
                        " QMenu::separator { margin: 2px 8px; }")


class Bridge(QObject):
    """reelport's events, from the player's event thread to Qt's."""
    event = Signal(object)


def describe(info: dict, path: Path) -> tuple[str, str]:
    """(title, "artist - album") from reelport's media info; the file name (an address's last part) when there's
    no title tag."""
    tags = {str(k).upper(): str(v) for k, v in info.get("tags") or []}
    web = isinstance(path, playlist.Address)
    id3 = cover.id3_tags(path) if not (info.get("title") or tags or web) else {}  # reelport doesn't read ID3 tags
    title = info.get("title") or tags.get("TITLE") or id3.get("title") or getattr(path, "title", "") or path.stem
    artist = tags.get("ARTIST") or tags.get("ALBUM_ARTIST") or tags.get("ALBUMARTIST") or id3.get("artist")
    sub = " - ".join(x for x in (artist, tags.get("ALBUM") or id3.get("album")) if x)
    return title, sub


# reelport reconnects a camera that stops answering on its own: 6 tries, 0.5, 1, 2, 4, 4 and 4 s apart
CAMERA_TRIES = "6 tries over about 15 s"


def is_auth_error(code: int, text: str) -> bool:
    """Whether reelport says a camera wants a user name and password (none given, refused, or Basic only)."""
    t = (text or "").lower()
    return code == getattr(reelport.Code, "AUTH", -15) or "user name and password" in t or "user name or password" in t \
        or "readable on the network (basic)" in t


def address_why(code: int, text: str) -> str:
    """Why a web address can't be played, in one line: not found, refused, certificate not trusted, no network
    (and the rarer no answer, a redirect loop, a lost connection), from reelport's code and reason."""
    t = (text or "").lower()
    if code == getattr(reelport.Code, "CERTIFICATE", -13) or "isn't trusted by windows" in t:
        return "Certificate not trusted: Windows doesn't trust this site's certificate, so the address wasn't opened."
    if code == reelport.Code.NOT_FOUND or "no file at this address" in t:
        return "Not found: the server has no file at this address."
    if "no network" in t or "name isn't known" in t:
        return "No network, or the server's name isn't known."
    if "refused the connection" in t:
        return "Refused: nothing answers at this address."
    if "refused" in t:
        return "Refused: the server turned the address down."
    if "in time" in t:
        return "No answer: the server didn't answer in time."
    if "redirects" in t:
        return "The address redirects in a loop, or too many times."
    if "camera stopped sending" in t:
        return f"The camera stopped answering and didn't come back ({CAMERA_TRIES})."
    if "connection was lost" in t:
        return "The connection was lost and couldn't be resumed."
    if "not a web address" in t:
        return text
    return text or "The address can't be played."


class Player(QObject):
    """One player window: reelport's session (its window, the picture, the sound) and Latheport's controls."""
    closed = Signal()
    installed = Signal(bool, str)  # FFmpeg's install (on a thread of its own) ended: whether it worked, why not
    told = Signal(int)  # what the address of that number is, is known now
    loaded = Signal(int, str)  # a web address's load (on a thread of its own) returned: its number, why it failed
    listed = Signal(int, object, str)  # a station's list (read on a thread of its own): its number, entries, why none
    followed = Signal(int, object, object)  # a list read before this window came (quickplay.Follow): its number, entries, it

    def __init__(self, session: reelport.Player, path: str, settings: QSettings | None = None, error: str = "",
                 items: list | None = None, resumed: float = 0.0, credentials: tuple | None = None,
                 host: playerwindow.VideoWindow | None = None):
        super().__init__()
        self.session = session
        self.host = host  # the window of Qt's the pictures are painted in, where reelport has none of its own
        # a camera's (user, password, allow_basic) by its address without them: from user:password@ in an address
        # or the password box; in memory for this window only, never saved, shown or logged
        self.credentials: dict[str, tuple[str, str, bool]] = {}
        path = self.take_credentials(path) if path else path
        if credentials and path:
            self.credentials[str(path)] = tuple(credentials)
        self.camera_state = ""  # a camera's connection as reelport last said ("playing", "reconnecting", "lost")
        self.load_code = 0  # the code of the last address load that failed
        self.path = playlist.item(path) if path else None
        self.settings = settings if settings is not None else QSettings("Latheport", "Latheport")
        self.video = session.window
        self.native = QGuiApplication.platformName() == "windows" and bool(self.video)
        self.state = reelport.State.OPENING
        self.position = self.duration = 0.0
        self.hls = False  # the file is an HLS or DASH stream (its stats say its variant and whether it is live)
        self.live: tuple[float, float] | None = None  # a live stream's window (start, end) on its time line
        self.stream_label = ""  # an HLS or DASH stream's variant in use ("1280x720, 2.97 Mbit/s")
        self.stream_kind = ""  # "HLS" or "DASH"
        self.clock_at = time.monotonic()  # when self.position was read: the label runs on from it while playing
        self.sound_only = False
        self.fullscreen = False
        self.error = ""
        self.pending: tuple[float, float] | None = None  # (target, when): arrow seeks add up while they run
        self.last_scrub = 0.0
        self.volume, self.muted = 1.0, False
        self.speed = 1.0
        self.shown_at = None
        self.error_text = ""
        self.error_code = 0  # the last ERROR event's code (reelport.Code.NEEDS_FFMPEG: the file needs FFmpeg)
        self.ffmpeg_retried: Path | None = None  # the file opened again once FFmpeg's path was found
        self.ffmpeg_installing = False
        self.ffmpeg_for = "file"  # what the Install FFmpeg button is for: the whole file, or its sound
        self.sound_tries = 0  # looks left at a playing video's sound (check_sound)
        self.done = False
        self.awake: awake.Hold | None = None  # held while something plays (keep_awake)
        self._drops: list[str] = []
        self.bar_rect: tuple[int, int, int, int] | None = None  # where place() put the bar (physical pixels)
        self.chapters: list[reelport.Chapter] = []
        # a disc playing: reelport's titles (Disc.titles() with "playing"), a DVD's navigation as last read (domain,
        # title, buttons...), and the window over a DVD's menu while it has buttons
        self.disc: dict = {}
        self.nav: dict = {}
        self.menu_pad: MenuPad | None = None
        self.nav_timer = QTimer(self)
        self.nav_timer.setInterval(NAV_MS)
        self.nav_timer.timeout.connect(self.read_nav)
        # the subtitles shown: ("track", id), ("file", Path) or None; the files found beside the video (and any
        # opened or dropped); the delay (ms, later when positive)
        self.subs: tuple[str, object] | None = None
        self.subs_files: list[Path] = []
        self.subs_delay = 0.0
        self._lift = 0  # the bottom of the window the bar covers, as reelport was told (physical pixels)
        self.loop_a: float | None = None
        self.loop_b: float | None = None
        self.mini = False
        self.normal_rect: tuple[int, int, int, int] | None = None  # the window before the mini player
        self.list_panel: ListPanel | None = None
        self.list_wanted = False
        self.last_open = time.monotonic()  # handovers soon after this are a multi-file open (BURST_S)
        self.resumed = resumed
        self.shot_dir: Path | None = None  # screenshots go here (None: the Pictures folder)
        self.last_shot: Path | None = None
        self.shot_thread: threading.Thread | None = None
        self._menus: list[QMenu] = []  # the menu on screen, kept alive while it is
        self.dropper: Dropper | None = None  # the eyedropper, while picking a colour from the frame
        self.drop_frame: QImage | None = None  # the paused frame it picks from, at the video's own size
        self.drop_shape = (0, 0)  # the size that frame shows at (its display shape)
        self.last_pick = None  # the eyedropper's last pick (picker.history.Pick)
        self.title = ""
        self.remote_server = None  # answers the notification area's menu (instance.player_server)
        self.opens = 0  # web addresses being loaded are numbered: only the newest one's end counts
        self.on_air = False  # a live radio stream: no length, no seeking; its station and the title playing now
        self.station = ""
        self.now_title = ""
        start = [playlist.item(self.take_credentials(p)) for p in items] if items else ([self.path] if self.path is not None else [])
        self.playlist = playlist.Playlist(start, 0)
        self.visual_name = visual_choice(self.settings)
        self.visual_attached = False
        self.bar = Bar()
        self.panel = Panel()
        self.sound_note = SoundNote()
        self.panel.visual_factory = self.make_visual
        self.panel.visual_wanted = self.visual_name != "off"
        for w in (self.bar, self.panel, self.sound_note):
            self.adopt(w)
        if host is not None:
            host.player = self
        b = self.bar
        b.play.clicked.connect(self.toggle)
        b.prev.clicked.connect(self.prev_file)
        b.next.clicked.connect(self.next_file)
        b.seekbar.scrub.connect(self.scrub)
        b.seekbar.seek.connect(lambda s: self.seek_to(s, exact=True))
        b.volume_btn.clicked.connect(self.toggle_mute)
        b.volume.moved.connect(self.set_volume)
        b.speed.clicked.connect(lambda: self.show_speed_menu())
        resets.on(b.volume, 1.0, now=lambda: self.volume, put=self.set_volume, words="100%", show=self._ask)
        resets.on(b.speed, 1.0, now=lambda: self.speed, put=self.set_speed, words="normal speed", show=self._ask)
        b.chapters.clicked.connect(lambda: self.show_chapter_menu())
        b.list.clicked.connect(self.toggle_list)
        b.convert.clicked.connect(self.convert)
        b.edit.clicked.connect(self.edit)
        b.mini.clicked.connect(self.toggle_mini)
        b.full.clicked.connect(self.toggle_fullscreen)
        self.idle = QTimer(self)
        self.idle.setSingleShot(True)
        self.idle.setInterval(IDLE_MS)
        self.idle.timeout.connect(self.maybe_hide)
        self.watch = QTimer(self)  # a safety net under the events: the window closed some other way
        self.watch.setInterval(1000)
        self.watch.timeout.connect(self._check_open)
        self.watch.start()
        self.second = QTimer(self)  # turns the time label at the second itself, between reelport's ticks
        self.second.setSingleShot(True)
        self.second.setTimerType(Qt.PreciseTimer)
        self.second.timeout.connect(self.update_time)
        self.looper = QTimer(self)  # the A-B loop's jump back, set for the moment the clock reaches B
        self.looper.setSingleShot(True)
        self.looper.setTimerType(Qt.PreciseTimer)
        self.looper.timeout.connect(self.check_loop)
        self.notice_timer = QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(lambda: self.bar.set_notice(""))
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self.panel.action.clicked.connect(self.install_ffmpeg)
        self.sound_note.action.clicked.connect(self.install_ffmpeg_for_sound)
        self.installed.connect(self.ffmpeg_installed)
        self.loaded.connect(self.address_loaded)
        self.told.connect(self.address_told)
        self.listed.connect(self.address_listed)
        self.followed.connect(self.address_followed)
        self._hooks: list = []
        self._hook_proc = None
        self.read_sound()
        try:
            self.speed = session.speed
        except reelport.ReelportError:
            pass
        self.bar.speed.setText(speed_text(self.speed))
        if self.path is not None:
            self.bar.set_name(self.path.name)
        if error:
            self.show_problem(error)
        else:
            self.opened()
        self.show_list_buttons()
        if resumed > 0:
            self.notice(f"Started at {clock(resumed)}, where you left it (Home: from the start)")
        # an address that is a list is followed while this window loads: it is told what was done, here or when it ends
        self.following = ""  # its address, while its own "this is a list" may still come
        self.follow_due = False  # what became of the list is still to be told (address_followed)
        self.early: tuple[int, str] | None = None  # its first entry failed before that (the error's code and text)
        follow = quickplay.FOLLOWS.pop(session.handle, None) if not session.closed else None
        if follow is not None:
            n = self.opens

            def told(f: quickplay.Follow) -> None:
                items, _, why = playlist.read_list(f.url, f.got) if f.got is not None else ([], 0, f.why)
                f.why = why
                for a in items:
                    if isinstance(a, playlist.Address):
                        a.depth = 1
                self.followed.emit(n, items, f)
            self.follow_due = True  # (told may be called before take returns)
            self.following = follow.url if follow.take(told) else ""
            if not self.following:
                self.follow_due = False
        session.on_event(self.bridge.event.emit)
        self.follow_window()
        self.place()
        self.show_controls()
        QTimer.singleShot(0, self.find_ffmpeg)  # after the first frame and the controls: for the files after this

    # ---- FFmpeg, for what reelport can't play itself ----
    def find_ffmpeg(self) -> str:
        """FFmpeg's path (engines.find) given to reelport; "" when it isn't installed (reelport then has none)."""
        from . import engines
        path = engines.find("ffmpeg") or ""
        if path:
            try:
                reelport.set_ffmpeg(path)
            except reelport.ReelportError:
                path = ""
        if not path:
            reelport.set_ffmpeg(None)
        return path

    def needs_ffmpeg(self) -> None:
        """The file stopped because reelport can't play it itself and had no FFmpeg: opened again when FFmpeg is
        found now (once a file), else the window says so and offers to install it."""
        path = self.path
        if path is not None and self.ffmpeg_retried != path and self.find_ffmpeg():
            self.ffmpeg_retried = path
            self.open_file(str(path))
            return
        if self.find_ffmpeg():  # FFmpeg was there and the file still asks for it: what reelport said
            self.show_problem(self.error_text or "The player stopped on this file.")
            return
        from . import engines
        self.show_problem("Videos like this one play through FFmpeg, which isn't installed. It's free "
                          f"({engines.size_text('ffmpeg')}) and installs once, right from here.",
                          title="This file needs FFmpeg", action="Install FFmpeg", convert_note=False)

    def install_ffmpeg(self, for_sound: bool = False) -> None:
        """Installs FFmpeg on a thread of its own (engines.install: winget), as the converter does."""
        if self.ffmpeg_installing:
            return
        self.ffmpeg_installing = True
        self.ffmpeg_for = "sound" if for_sound else "file"
        button = self.sound_note.action if for_sound else self.panel.action
        button.setText("Installing FFmpeg…")
        button.setEnabled(False)
        if for_sound:
            self.place_note()
        else:
            self.panel.place_action()

        def run() -> None:
            from . import engines
            try:
                self.installed.emit(engines.install("ffmpeg"), "")
            except Exception as exc:  # noqa: BLE001 - the window must always hear back
                self.installed.emit(False, str(exc))
        threading.Thread(target=run, name="install ffmpeg", daemon=True).start()

    def install_ffmpeg_for_sound(self) -> None:
        self.install_ffmpeg(for_sound=True)

    def ffmpeg_installed(self, ok: bool, why: str) -> None:
        self.ffmpeg_installing = False
        if self.done:
            return
        failed = f"FFmpeg couldn't be installed{': ' + why if why else ''}."
        if self.ffmpeg_for == "sound":
            if ok and self.find_ffmpeg():
                self.ffmpeg_retried = None
                if self.path is not None:
                    # the same file again, where it is, now with its sound (through FFmpeg)
                    self.open_file(str(self.path), at=self.current_position())
                return
            self.show_sound_note("This file's sound needs FFmpeg", failed, action="Try again")
            return
        if ok and self.find_ffmpeg():
            self.ffmpeg_retried = None
            if self.path is not None:
                self.open_file(str(self.path))
            return
        self.show_problem(failed, title="This file needs FFmpeg", action="Try again", convert_note=False)

    # ---- a video whose sound can't be played ----
    def check_sound(self) -> None:
        """A video that plays without its sound (reelport couldn't open its sound track, by itself or through
        FFmpeg): the note says so. When FFmpeg may play the sound and it is installed now (reelport had no path),
        the file opens again once, where it is; else the note offers to install it, as for a whole file."""
        if self.sound_tries <= 0 or self.done or self.sound_only or self.error or self.path is None:
            return
        try:
            sound = str(self.session.stats().get("sound") or "")
        except (reelport.ReelportError, AttributeError, TypeError):
            sound = ""
        if not sound:  # not known yet: looked at again in a moment
            self.sound_tries -= 1
            if self.sound_tries > 0:
                QTimer.singleShot(250, self.check_sound)
            return
        self.sound_tries = 0
        why = sound_problem(sound)
        if why is None:
            self.sound_note.hide()
            return
        self.mark("sound can't be played")
        if FFMPEG_MAY in why:
            path = self.path
            if self.ffmpeg_retried != path and self.find_ffmpeg():
                self.ffmpeg_retried = path
                self.open_file(str(path), at=self.current_position())
                return
            from . import engines
            self.show_sound_note("This file's sound needs FFmpeg",
                                 "The picture plays, but sound like this plays through FFmpeg, which isn't installed. "
                                 f"It's free ({engines.size_text('ffmpeg')}) and installs once, right from here.",
                                 action="Install FFmpeg")
            return
        self.show_sound_note("This file's sound can't be played", "The picture plays without it. " + sound_why(why))

    def show_sound_note(self, title: str, text: str, action: str = "") -> None:
        self.sound_note.show_note(title, text, action)
        self.place_note()
        self.sound_note.show()
        self.place_note()
        self.restack()

    def adopt(self, w: Floating) -> None:
        """One of Latheport's windows over the video: owned by reelport's window, or a part of Latheport's own."""
        w.player = self
        if self.host is not None:
            w.join(self.host)
        else:
            w.own(self.video)

    def put(self, w: QWidget, rect: tuple[int, int, int, int]) -> None:
        """Places one of them, in the units of client_rect."""
        if self.host is not None:
            w.setGeometry(*rect)
        elif self.native:
            user32.SetWindowPos(int(w.winId()), None, *rect, 0x0010 | 0x0004)  # SWP_NOACTIVATE | SWP_NOZORDER

    @property
    def placed(self) -> bool:
        """Whether there is a window to place things over (not in a test without a screen)."""
        return self.native or self.host is not None

    def place_note(self) -> None:
        if not self.placed:
            return
        rect = self.client_rect()
        if rect is None:
            return
        scale = self.scale()
        self.put(self.sound_note, note_layout(rect, scale, self.sound_note.height_for))

    def current_position(self) -> float:
        try:
            return max(0.0, float(self.session.position))
        except (reelport.ReelportError, AttributeError, TypeError, ValueError):
            return 0.0

    # ---- the window ----
    def follow_window(self) -> None:
        """Keeps the bar and panel on the video window as it moves, sizes, goes full screen or is minimised:
        WinEvent hooks on reelport's window thread, delivered to this thread's message loop (no polling)."""
        if not self.native:
            return
        pid = wintypes.DWORD()
        tid = user32.GetWindowThreadProcessId(self.video, ctypes.byref(pid))

        def on_event(_hook, event, hwnd, obj, _child, _thread, _time):
            if hwnd == self.video and obj == 0:
                self.place()
        self._hook_proc = WINEVENTPROC(on_event)
        for lo, hi in ((EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE),
                       (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND)):
            h = user32.SetWinEventHook(lo, hi, None, ctypes.cast(self._hook_proc, ctypes.c_void_p), pid.value, tid, 0)
            if h:
                self._hooks.append(h)

    # ---- the visualizer ----
    def make_visual(self, panel: Panel) -> QWidget | None:
        """The visualizer's window, with reelport drawing into it (None when reelport can't: the note instead)."""
        view = VisualView(panel, self.native and self.host is None)
        if not self.native and self.host is None:
            return view
        try:
            if self.host is None:
                self.session.visual_attach(int(view.winId()))
            else:
                self.session.visual_attach(0, host=True)
            self.session.visual_style(reelport.Visual[self.visual_name.upper()] if self.visual_name != "off"
                                      else reelport.Visual.OFF)
        except (reelport.ReelportError, AttributeError, OSError):  # an older reelport, or no graphics device
            view.deleteLater()
            panel.visual_factory = None
            return None
        self.visual_attached = True
        if self.host is not None:
            view.host(self.session)
        self.send_palettes()
        QGuiApplication.styleHints().colorSchemeChanged.connect(self.send_palettes)
        return view

    def send_palettes(self, *_args) -> None:
        if not self.visual_attached:
            return
        light, dark, is_dark = visual_palettes()
        self._call(self.session.visual_colours, light, dark, reelport.Theme.DARK if is_dark else reelport.Theme.LIGHT)
        self.redraw_visual()

    def redraw_visual(self) -> None:
        if isinstance(self.panel.visual, VisualView):
            self.panel.visual.redraw()

    def set_visualizer(self, name: str) -> None:
        """Picks the visualizer ("bars", "levels" or "off") and keeps the choice in the settings."""
        if name not in VISUALS:
            return
        self.visual_name = name
        self.settings.setValue(VISUAL_KEY, name)
        if self.visual_attached:
            self._call(self.session.visual_style, reelport.Visual[name.upper()])
            self.redraw_visual()
        self.panel.set_visual_wanted(name != "off")
        if self.sound_only:
            self.notice(f"Visualizer: {VISUALS[name].split(' (')[0].lower()}")

    def visual_menu(self, m: QMenu) -> QMenu:
        group = []
        for name, text in VISUALS.items():
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(self.visual_name == name)
            a.triggered.connect(lambda _=False, n=name: self.set_visualizer(n))
            group.append(a)
        return m

    def unhook(self) -> None:
        for h in self._hooks:
            user32.UnhookWinEvent(h)
        self._hooks.clear()

    def client_rect(self) -> tuple[int, int, int, int] | None:
        """The video window's client area on the screen, in physical pixels (None when minimised or gone); in
        Latheport's own window, whose parts are placed inside it, all of it in Qt's pixels."""
        if self.host is not None:
            if not self.host.isVisible() or self.host.isMinimized():
                return None
            return 0, 0, self.host.width(), self.host.height()
        if not self.native or user32.IsIconic(self.video) or not user32.IsWindowVisible(self.video):
            return None
        r, pt = wintypes.RECT(), wintypes.POINT(0, 0)
        if not user32.GetClientRect(self.video, ctypes.byref(r)) or not user32.ClientToScreen(self.video, ctypes.byref(pt)):
            return None
        return pt.x, pt.y, r.right, r.bottom

    def scale(self) -> float:
        return (user32.GetDpiForWindow(self.video) or 96) / 96 * textsize.factor() if self.native else 1.0

    def place(self) -> None:
        if not self.placed:
            return
        rect = self.client_rect()
        if rect is None:
            self.bar.hide()
            self.panel.hide()
            self.sound_note.hide()
            if self.list_panel is not None:
                self.list_panel.hide()
            return
        scale = self.scale()
        self.bar_rect, (px, py, pw, ph) = layout(rect, scale)
        self.put(self.bar, self.bar_rect)
        self.put(self.panel, (px, py, pw, ph))
        if self.sound_note.isVisible():
            self.place_note()
        if self.list_panel is not None:
            self.put(self.list_panel, list_layout(rect, scale))
        if self.menu_pad is not None and self.menu_pad.isVisible():
            self.put(self.menu_pad, rect)
        self.show_controls(restart=False)
        self.restack()

    def restack(self) -> None:
        """Keeps the panel, the playlist, then the bar, just above the video window. Windows can leave an owned
        window behind its owner when the owner is made always-on-top (PowerToys' Always On Top does that, and so
        does the mini player), so the order is checked on every move and each second."""
        if self.host is not None:
            for w in (self.menu_pad, self.panel, self.dropper, self.list_panel, self.sound_note, self.bar):
                if w is not None and w.isVisible():
                    w.raise_()
            return
        if not self.native:
            return
        below = self.video
        for w in (getattr(self, "menu_pad", None), self.panel, getattr(self, "list_panel", None),
                  getattr(self, "sound_note", None), self.bar):
            if w is None or not w.isVisible():
                continue
            h = int(w.winId())
            above = user32.GetWindow(below, GW_HWNDPREV)
            if above != h:
                if not above:
                    top = user32.GetWindowLongW(self.video, GWL_EXSTYLE) & WS_EX_TOPMOST
                    above = HWND_TOPMOST if top else HWND_TOP
                user32.SetWindowPos(h, above, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # NOSIZE, NOMOVE, NOACTIVATE
            below = h

    def focus_video(self) -> None:
        """A click on the controls leaves the keyboard with the video window (where the keys come from)."""
        if self.host is not None:
            self.host.setFocus()
        elif self.native and user32.GetForegroundWindow() != self.video:
            user32.SetForegroundWindow(self.video)

    def show_controls(self, restart: bool = True) -> None:
        """The panel (a song, or a message) and the bar, over the video."""
        if self.placed and self.client_rect() is None:
            return
        want_panel = self.sound_only or bool(self.error)
        if want_panel and not self.panel.isVisible():
            self.panel.show()
            self.bar.raise_()
        elif not want_panel and self.panel.isVisible():
            self.panel.hide()
        if want_panel and not self.panel.words:
            # the cover first: laying the bar out measures its words, which costs Qt its font set-up (0.1 to
            # 0.2 s the first time), so the bar follows the panel's first paint
            self.panel.after_first_paint = lambda: self.show_controls(restart)
            QTimer.singleShot(500, self._panel_late)
        elif not self.bar.isVisible():
            self.bar.show()
            if self.bar_rect:  # Qt shows it at its own idea of its size: put it back in place
                self.put(self.bar, self.bar_rect)
            self.bar.raise_()
        if restart:
            self.idle.start()
        self.update_lift()

    def update_lift(self, force: bool = False) -> None:
        """Subtitles stay above the bar while it shows (reelport moves them up only as far as they need)."""
        lift = 0
        rect = self.client_rect()
        if rect is not None and self.bar_rect and self.bar.isVisible() and not self.sound_only:
            lift = max(0, rect[1] + rect[3] - self.bar_rect[1] + round(8 * self.scale()))
            if self.host is not None:
                lift = self.host.frame_lift(lift)
        if force or lift != self._lift:
            self._lift = lift
            self._call(self.session.set_subtitle_lift, lift)

    def _panel_late(self) -> None:
        """A panel that hasn't painted in 0.5 s (a hidden window, say) doesn't keep the bar away."""
        if not self.panel.words and not self.done:
            self.panel.words = True
            self.panel.after_first_paint = None
            self.show_controls()

    def activity(self) -> None:
        if self.host is not None:
            self.host.unsetCursor()
        self.show_controls()

    def wheel(self, turns: float) -> None:
        self.change_volume(VOLUME_STEP * turns)

    def maybe_hide(self) -> None:
        """After the mouse rests: the bar goes while a video plays (never over a song, a message or a pause)."""
        over = self.bar.isVisible() and self.bar.underMouse()
        if self.state == reelport.State.PLAYING and not self.sound_only and not self.error and not over \
                and not self.bar.seekbar.dragging:
            self.bar.hide()
            self.update_lift()
            if self.host is not None:
                self.host.setCursor(Qt.BlankCursor)
        elif self.bar.isVisible():
            self.idle.start()

    def controls_shown(self) -> None:
        if self.shown_at is None:
            self.shown_at = time.perf_counter()
            self.mark("controls shown")

    def mark(self, name: str) -> None:
        try:
            self.session.mark(name)
        except reelport.ReelportError:
            pass

    def set_title(self) -> None:
        """The window's title (reelport's window, hidden or shown): the file's name; radio: the title playing now and
        the station."""
        if (self.video or self.host is not None) and self.path is not None:
            if self.on_air:
                name = self.radio_name()
                text = f"{self.now_title} - {name}" if self.now_title else name
            else:
                text = self.path.name
            if self.host is not None:
                self.host.setWindowTitle(f"{text} - Latheport")
            else:
                user32.SetWindowTextW(self.video, f"{text} - Latheport")

    def radio_name(self) -> str:
        """The station: its own name (icy-name), else its list's title for it, else the address's name."""
        return self.station or getattr(self.path, "title", "") or (self.path.name if self.path is not None else "")

    def read_radio(self, title: str | None = None) -> None:
        """A radio stream's station and the title playing now: from the METADATA event (`title`), else reelport's
        stats. A new title shows where a song's title goes, in the window's title and in the right-click menu."""
        if not isinstance(self.path, playlist.Address):
            return
        try:
            st = self.session.stats()
        except (reelport.ReelportError, AttributeError, TypeError, ValueError):
            st = {}
        r = st.get("radio") or {}
        if st.get("live") and not self.on_air:
            self.on_air = True
            self.update_time()
        if not self.on_air:
            return
        station = str(r.get("station") or self.station)
        now = title if title is not None else str(r.get("title") or self.now_title)
        if (now, station) != (self.now_title, self.station):
            self.now_title, self.station = now, station
            self.show_radio()

    def show_radio(self) -> None:
        name = self.radio_name()
        song = self.now_title
        self.title = song or name
        self.bar.set_name(f"{song}  ·  {name}" if song else name)
        if self.sound_only:
            self.panel.show_song(song or name, name if song else "Live radio", None)
        self.set_title()

    def notice(self, text: str) -> None:
        """A short word in the bar where the file's name is (a speed, a loop, a chapter, a screenshot saved)."""
        self.bar.set_notice(text)
        self.notice_timer.start(NOTICE_MS)
        self.show_controls()

    def keep_awake(self) -> None:
        """While a video plays the screen stays on; while a song or a station does, the PC doesn't go to sleep."""
        want = None if self.done or self.state != reelport.State.PLAYING else not self.sound_only
        if want == (self.awake.screen if self.awake is not None else None):
            return
        if self.awake is not None:
            self.awake.release()
        self.awake = None if want is None else awake.Hold("Playing a video" if want else "Playing sound", screen=want)

    def _check_open(self) -> None:
        if not self.session.is_open:
            self.finish()
        else:
            self.restack()
            self.read_camera()
            self.keep_awake()

    def read_camera(self) -> None:
        """A camera's connection, from reelport's stats (each second): when it stops answering, reelport reconnects
        on its own (CAMERA_TRIES) and the bar says so until it is back."""
        if not (isinstance(self.path, playlist.Address) and quickplay.is_rtsp(str(self.path))):
            self.camera_state = ""
            return
        try:
            r = (self.session.stats().get("hls") or {}).get("rtsp") or {}
        except (reelport.ReelportError, AttributeError, TypeError, ValueError):
            return
        state = str(r.get("state") or "")
        if state == "reconnecting":
            self.notice(f"The camera stopped answering: reconnecting ({CAMERA_TRIES})")
        elif state == "playing" and self.camera_state == "reconnecting":
            self.notice("The camera is back")
        self.camera_state = state

    def take_credentials(self, p):
        """A camera's address with user:password@ in it: the address without them (what the playlist, the title and
        Recent get), the user name and password kept in memory for it. Anything else comes back as it is."""
        if not isinstance(p, str) or not quickplay.is_rtsp(p):
            return p
        bare, user, password = quickplay.split_credentials(p)
        if not user:
            return p
        self.credentials[bare] = (user, password, False)
        if isinstance(p, playlist.Address):
            a = playlist.Address(bare)
            a.__dict__.update(p.__dict__)  # its list's title and the like
            return a
        return bare

    def ask_password(self, why: str) -> None:
        """The camera wants a user name and password (none given, the ones given refused, or it takes only Basic):
        the box asks; OK opens the address again with them, Cancel leaves the window saying why."""
        url = str(self.path)
        t = (why or "").lower()
        had = self.credentials.get(url)
        got = self.password_box(self.path.name, had[0] if had else "", refused="refused" in t and had is not None,
                                basic="(basic)" in t)
        if got is None:
            self.show_problem("This camera needs a user name and password.", title="Latheport can't open this address",
                              convert_note=False)
            return
        self.credentials[url] = got
        self.open_file(url)

    def password_box(self, name: str, user: str, refused: bool, basic: bool) -> tuple[str, str, bool] | None:
        """The password box (tests answer it themselves): (user, password, allow_basic), None for Cancel."""
        from .camerabox import PasswordBox
        box = PasswordBox(name, user, refused, basic)
        try:
            return box.answer() if box.exec() == QDialog.Accepted else None
        finally:
            box.deleteLater()

    def finish(self) -> None:
        """The video window was closed: end. Where a long file was left is kept (resume.py); the volume was saved
        when it changed; nothing else is kept."""
        if self.done:
            return
        self.remember_place()
        self.done = True
        self.keep_awake()
        self.watch.stop()
        self.idle.stop()
        self.second.stop()
        self.nav_timer.stop()
        self.looper.stop()
        self.unhook()
        self.stop_dropper()
        self.session.on_event(None)
        if self.visual_attached:  # reelport stops drawing before the window it draws into can go
            self.visual_attached = False
            if isinstance(self.panel.visual, VisualView):
                self.panel.visual.stop()
            self._call(self.session.visual_attach, 0)
        self.bar.hide()
        self.panel.hide()
        self.sound_note.hide()
        self.hide_menu_pad()
        if self.list_panel is not None:
            self.list_panel.hide()
        if self.host is not None:
            self.host.stop()
        self.closed.emit()

    # ---- the file ----
    def opened(self) -> None:
        """The session has a new file or address. An address says what it is once its server has answered, which a
        thread waits for: the window doesn't."""
        if not isinstance(self.path, playlist.Address):
            self.file_opened()
            return
        self.file_opened(known=False)
        self.notice(f"Opening {self.path.label}…")
        n = self.opens

        def run() -> None:
            try:
                self.session.media_info()
            except reelport.ReelportError:
                return  # the playback says why it failed
            self.told.emit(n)
        threading.Thread(target=run, name="read address", daemon=True).start()

    def address_told(self, n: int) -> None:
        """An address's server has answered (on Qt's thread): what it is, is known now."""
        if n == self.opens and not self.done and not self.error and self.state != reelport.State.ERROR:
            self.file_opened()

    def file_opened(self, known: bool = True) -> None:
        """A new file in the session: what it is (a song shows the panel), its name, its cover, its chapters. `known`
        False: an address whose server hasn't answered yet; only what its name says."""
        self.error = ""
        self.sound_note.hide()
        self.sound_tries = SOUND_TRIES
        self.position = self.duration = 0.0
        cur = self.playlist.current
        if isinstance(cur, playlist.Address) and str(cur) == str(self.path):
            self.path = cur  # the playlist's entry: its list title and its list
        self.hls = self.path is not None and quickplay.is_stream(str(self.path))
        self.live, self.stream_label = None, ""
        self.stream_kind = "DASH" if self.hls and quickplay.is_dash(str(self.path)) else "HLS" if self.hls else ""
        self.clock_at = time.monotonic()
        self.clear_loop(quiet=True)
        self.bar.seekbar.set_times(0.0, 0.0)
        info: dict = {}
        if known:
            with contextlib.suppress(reelport.ReelportError):
                info = self.session.media_info()
        tracks = info.get("tracks") or []
        radio = info.get("radio") or {}
        self.on_air = bool(info.get("live")) and isinstance(self.path, playlist.Address)
        self.station = str(radio.get("station") or "") if self.on_air else ""
        self.now_title = str(info.get("title") or "") if self.on_air else ""
        has_video = any(t.get("kind") == "video" and t.get("playable", True) for t in tracks)
        self.sound_only = bool(tracks) and not has_video or (not tracks and self.path is not None
                                                             and self.path.suffix.lower().lstrip(".") in quickplay.SOUND)
        self.duration = float(info.get("duration") or 0.0)
        if self.resumed > 0:
            self.position = self.resumed
        self.read_disc()
        self.chapters = []
        if known:
            self.read_chapters()
            self.start_subtitles()
        self.read_stream()
        self.bar.seekbar.set_times(self.position, self.duration)
        self.update_time()
        if self.path is not None:
            title, sub = describe(info, self.path) if not isinstance(self.path, discs.Disc) else self.disc_names()
            self.title = title
            recent.add(self.settings, getattr(self.path, "source", "") or self.path)  # a channel: its list
            self.bar.set_name(title if not sub else f"{title}  ·  {sub}")
            if self.sound_only:
                data = None if isinstance(self.path, playlist.Address) else cover.find(self.path)
                img = QImage.fromData(data) if data else None
                self.panel.show_song(title, sub, img if img is not None and not img.isNull() else None)
            if self.on_air:
                self.show_radio()
        # the main window takes files, not addresses or discs
        local = not isinstance(self.path, (playlist.Address, discs.Disc))
        self.bar.convert.setEnabled(local)
        self.bar.edit.setEnabled(local)
        self.set_title()
        self.show_list()
        self.show_controls()

    def read_chapters(self) -> None:
        try:
            self.chapters = self.session.chapters()
        except reelport.ReelportError:
            self.chapters = []
        self.bar.seekbar.set_marks([c.start for c in self.chapters])
        self.bar.chapters.setVisible(len(self.chapters) > 1 and not self.mini)

    def open_file(self, path: str, at: float | None = None) -> None:
        """Plays another file in the same window (from the playlist, a drop, or a file another launch handed over);
        a long one starts where it was left (or at `at` seconds: the same file opened again). A web address is
        loaded on a thread of its own (reelport reads its first answer first), the window going on meanwhile."""
        self.remember_place()
        path = str(self.take_credentials(path))
        web = quickplay.is_url(path)
        if not web and not quickplay.playable(path) and not discs.looks_like(path):
            self.path = Path(path)
            self.bar.set_name(self.path.name)
            self.show_problem(f"{self.path.name} isn't a video or music file.", title="Not something to play")
            return
        if at is None:
            at = resume.find(self.settings.value(resume.KEY, ""), path)
        self.error_code = 0
        self.opens += 1
        if web:
            cur = self.playlist.current
            self.path = cur if isinstance(cur, playlist.Address) and str(cur) == path.strip() else playlist.item(path)
            self.bar.set_name(self.path.label)
            self.notice(f"Opening {self.path.label}…")
            n, url = self.opens, str(self.path)
            camera = quickplay.is_rtsp(url)
            creds = self.credentials.get(url) if camera else None

            def run() -> None:
                why, code = "", 0
                try:
                    if camera and hasattr(self.session, "set_credentials"):
                        self.session.set_credentials(*creds) if creds else self.session.set_credentials(None)
                    self.session.load(url, start=at)
                except reelport.ReelportError as exc:
                    why, code = exc.message, exc.code
                self.load_code = code
                self.loaded.emit(n, why)
            self.pending_at = at
            threading.Thread(target=run, name="open address", daemon=True).start()
            return
        try:
            self.session.load(discs.source(path) if discs.looks_like(path) else path, start=at)
        except reelport.ReelportError as exc:
            self.path = playlist.item(path)
            self.disc = {}
            self.show_problem(exc.message)
            return
        self.path = playlist.item(path)
        self.loaded_now(at)

    def address_loaded(self, n: int, why: str) -> None:
        """A web address's load returned (on Qt's thread): playing, or why not; an older one opened since is let be."""
        if n != self.opens or self.done:
            return
        if why:
            if quickplay.is_rtsp(str(self.path)) and is_auth_error(self.load_code, why):
                self.ask_password(why)
                return
            if self.try_mirror():
                return
            self.address_failed(address_why(reelport.Code.ARG, why))
            return
        self.loaded_now(getattr(self, "pending_at", 0.0))

    def address_failed(self, why: str) -> None:
        """An address didn't answer and has no other to try: the window says why (a channel of an IPTV list says it
        is the channel, its row in the playlist too); the next entry isn't started."""
        channel = bool(getattr(self.path, "source", ""))
        if self.list_panel is not None and self.path is not None:
            self.list_panel.mark_dead(str(self.path))
        # what played before has gone: its length, chapters and place aren't this address's
        self.on_air, self.live, self.chapters, self.position, self.duration = False, None, [], 0.0, 0.0
        self.bar.seekbar.duration = 0.0
        self.bar.seekbar.set_marks([])
        self.show_problem(why, title="This channel isn't answering" if channel else "Latheport can't open this address",
                          convert_note=False)

    def try_mirror(self) -> bool:
        """An address from a station's list didn't answer: the list's next address plays (False: there is none)."""
        i = self.playlist.next_mirror()
        if i is None:
            return False
        self.mark(f"mirror: {i}")
        QTimer.singleShot(0, lambda: self.play_index(i))
        return True

    def read_address_list(self) -> None:
        """The address is a station's list (reelport said so when it opened it): its entries are read on a thread
        of their own (the list is fetched) and take its place in the playlist; the first that answers plays."""
        depth = getattr(self.path, "depth", 0)
        if depth >= playlist.MAX_DEPTH:
            self.show_problem(f"Lists inside lists, more than {playlist.MAX_DEPTH} deep (or a list that names itself).",
                              title="Latheport can't open this address", convert_note=False)
            return
        self.opens += 1
        n, url = self.opens, str(self.path)
        self.notice("Reading the list…")

        def run() -> None:
            items, _, why = playlist.read_list(url)
            for a in items:
                if isinstance(a, playlist.Address):
                    a.depth = depth + 1
            self.listed.emit(n, items, why)
        threading.Thread(target=run, name="read list", daemon=True).start()

    def address_listed(self, n: int, items: list, why: str) -> None:
        """A station's list was read (on Qt's thread): its entries take its place; the first plays."""
        if n != self.opens or self.done:
            return
        items = [self.take_credentials(i) for i in items]  # a camera's password is kept apart, in memory
        if not items:
            self.show_problem(f"The station's list can't be played: {why}.", title="Latheport can't open this address",
                              convert_note=False)
            return
        cur = self.playlist.current
        if cur is not None and str(cur) == str(self.path):
            i = self.playlist.index
            self.playlist.splice(i, items)
        else:
            i = self.playlist.add(items)
        self.show_channels(items)
        self.play_index(i)

    def address_followed(self, n: int, items: list, f: quickplay.Follow) -> None:
        """The list this window was opened on was read before the window came: its entries take its place; the first
        plays already, unless it was left to this window."""
        self.follow_due = False
        early, self.early = self.early, None
        if n != self.opens or self.done:
            return
        if not items or not f.opened or str(items[0]) != f.opened:
            self.address_listed(n, items, f.why)
            return
        items = [self.take_credentials(i) for i in items]
        self.playlist.splice(self.playlist.index, items)
        self.path = self.playlist.current
        self.show_channels(items)
        self.show_list()
        self.bar.set_name(self.path.label)
        self.notice(f"Opening {self.path.label}…")
        self.opens += 1
        self.error_code, self.pending_at, self.load_code = 0, f.at, f.load_code
        self.address_loaded(self.opens, f.load_why)
        if early is not None and not f.load_why:
            self.error_code, self.error_text = early
            self.failed()

    def show_channels(self, items: list) -> None:
        """An IPTV list's channels came into the playlist: the panel opens on them (their groups)."""
        if any(getattr(a, "source", "") for a in items) and not self.mini and not self.list_wanted:
            self.set_list(True)

    def loaded_now(self, at: float) -> None:
        """The session took the file or address: it opens from `at` seconds."""
        self.state = reelport.State.OPENING
        self.resumed = at
        self.last_open = time.monotonic()
        self.opened()
        if at > 0:
            self.notice(f"Started at {clock(at)}, where you left it (Home: from the start)")

    def open_dropped(self, files: list[str]) -> None:
        """A drop adds its videos and songs to the playlist (a folder's in Explorer's order, a playlist's in its
        own); the first of them plays when nothing is playing. A drop of nothing playable says why."""
        self.open_paths(files, play=False)

    def open_paths(self, paths: list[str], play: bool = True) -> None:
        """Adds files, folders and playlists to the end of the list; plays the first added when asked to, or when
        nothing plays now (an empty window, a message, the end)."""
        if not paths:
            return
        self.following = ""
        paths = [self.take_credentials(p) for p in paths]  # a camera's password is kept apart, in memory
        # a subtitle file dropped or opened with a video playing goes over it
        subs = [p for p in paths if subtitles.is_subtitle_file(p) and Path(p).is_file()]
        if subs and self.path is not None and not self.sound_only and not self.error:
            self.load_subtitle_file(subs[0])
            paths = [p for p in paths if p not in subs]
            if not paths:
                return
        items, skipped = playlist.expand(paths)
        items = [self.take_credentials(i) for i in items]  # a list's camera entries too
        if not items:
            name = playlist.item(paths[0]).name if paths else ""
            if self.state in (reelport.State.PLAYING, reelport.State.PAUSED) and not self.error:
                self.notice(f"{name} isn't a video or music file")
            else:
                self.open_file(str(paths[0]))
            return
        idle = self.error or self.path is None or self.state in (reelport.State.ENDED, reelport.State.STOPPED,
                                                                   reelport.State.ERROR, reelport.State.IDLE)
        first = self.playlist.add(items)
        self.show_channels(items)
        if play or idle or isinstance(items[0], discs.Disc):  # a disc dropped or opened plays now
            self.play_index(first)
        else:
            self.notice(f"Added {len(items)} file{'s' if len(items) != 1 else ''} to the playlist"
                        + (f" ({skipped} left out)" if skipped else ""))
        self.show_list()

    def show_problem(self, text: str, title: str = "Latheport can't play this file", action: str = "",
                     convert_note: bool = True) -> None:
        """Why the file can't be played, over the window; `action`: a button under it (Install FFmpeg)."""
        web = isinstance(self.path, playlist.Address)
        disc = isinstance(self.path, discs.Disc)
        there = self.path is not None and self.path.exists()
        if self.path is not None and not there:
            title, text, action = "Latheport can't find this file", f"{self.path} isn't there any more.", ""
        elif disc:
            # a disc: reelport's sentence alone (a protected one, a damaged one), nothing offered with it
            title, action, web = "Latheport can't play this disc", "", True
            self.hide_menu_pad()
        elif there and convert_note and not web:
            text += "\n\nConvert… and Edit… open it in Latheport's main window, which reads many more kinds of files."
        self.error = text
        self.sound_note.hide()
        self.panel.show_error(title, text, action)
        self.bar.convert.setEnabled(there and not web)
        self.bar.edit.setEnabled(there and not web)
        self.set_title()  # the window says which file or disc it is about, not "reelport"
        self.update_time()
        self.show_controls()

    def handed_over(self, path: str) -> None:
        """A file another launch handed over: several picked together in Explorer come as a burst (the first
        launch plays, the rest are added after it); one on its own plays now, added to the end."""
        now = time.monotonic()
        burst = now - self.last_open < BURST_S
        self.last_open = now
        self.open_paths([path], play=not burst)

    # ---- the playlist ----
    def play_index(self, i: int) -> None:
        if not 0 <= i < len(self.playlist):
            return
        self.playlist.index = i
        self.open_file(str(self.playlist.items[i]))
        self.show_list()

    def next_file(self) -> bool:
        i = self.playlist.next_index()
        if i is None:
            self.notice("That was the last file")
            return False
        self.play_index(i)
        return True

    def prev_file(self) -> bool:
        i = self.playlist.prev_index()
        if i is None:
            self.notice("This is the first file")
            return False
        self.play_index(i)
        return True

    def remove_index(self, i: int) -> None:
        playing = i == self.playlist.index
        self.playlist.remove(i)
        if playing and self.playlist.current is not None:
            self.open_file(str(self.playlist.current))
        self.show_list()

    def show_list_buttons(self) -> None:
        many = len(self.playlist) > 1
        self.bar.prev.setVisible(many)
        self.bar.next.setVisible(many)
        self.bar.prev.setEnabled(self.playlist.prev_index() is not None)
        self.bar.next.setEnabled(self.playlist.next_index() is not None)

    def show_list(self) -> None:
        self.show_list_buttons()
        if self.list_panel is not None:
            self.list_panel.show_list(self.playlist.items, self.playlist.index)

    def toggle_list(self) -> None:
        self.set_list(not self.list_wanted)

    def set_list(self, on: bool) -> None:
        self.list_wanted = on and not self.mini
        if self.list_wanted and self.list_panel is None:
            self.list_panel = ListPanel()
            self.adopt(self.list_panel)
            if not self.placed:
                self.list_panel.resize(LIST_W, 400)
        if self.list_panel is None:
            return
        if self.list_wanted:
            self.list_panel.show_list(self.playlist.items, self.playlist.index)
            self.list_panel.show()
            self.place()
        else:
            self.list_panel.hide()

    def save_playlist(self, path: str | None = None) -> Path | None:
        if not self.playlist.items:
            return None
        if path is None:
            start = str((self.path.parent if self.path else Path.home()) / "Playlist.m3u8")
            path, _ = QFileDialog.getSaveFileName(None, "Save the playlist", start,
                                                  "Playlist (*.m3u8);;Playlist, older players (*.m3u)")
            if not path:
                return None
        try:
            playlist.write_m3u(path, self.playlist.items)
        except OSError as exc:
            self.notice(f"Couldn't save the playlist: {exc.strerror or exc}")
            return None
        self.notice(f"Saved {Path(path).name}")
        return Path(path)

    def load_playlist(self, path: str | None = None) -> bool:
        if path is None:
            start = str(self.path.parent if self.path else Path.home())
            kinds = " ".join(f"*.{e}" for e in ("m3u8", "m3u", *sorted(playlist.RADIO_LISTS)))
            path, _ = QFileDialog.getOpenFileName(None, "Open a playlist", start, f"Playlists ({kinds})")
            if not path:
                return False
        if playlist.is_radio_list(path):
            items, skipped, _ = playlist.read_list(path)
        else:
            items, skipped = playlist.read_m3u(path)
        if not items:
            self.notice(f"{Path(path).name} has nothing Latheport can play")
            return False
        self.remember_place()
        self.playlist.replace(items, 0)
        self.play_index(0)
        if skipped:
            self.notice(f"{skipped} entr{'ies' if skipped != 1 else 'y'} of {Path(path).name} left out "
                        "(missing, or not a video or music file)")
        return True

    def open_files_dialog(self, play: bool = True) -> None:
        start = str(self.path.parent if self.path else Path.home())
        kinds = " ".join(f"*.{e}" for e in sorted(quickplay.PLAYABLE | playlist.LISTS | playlist.RADIO_LISTS | {"iso"}))
        files, _ = QFileDialog.getOpenFileNames(None, "Open videos and music", start, f"Videos, music and discs ({kinds})")
        if files:
            self.open_paths(files, play=play)

    def open_folder_dialog(self) -> None:
        start = str(self.path.parent if self.path else Path.home())
        folder = QFileDialog.getExistingDirectory(None, "Play a folder", start)
        if folder:
            self.open_paths([folder], play=True)

    def open_disc_dialog(self) -> None:
        """Ctrl+D: a folder picker for a disc (its folder, VIDEO_TS or BDMV, or a drive); an .iso image is opened
        with Open files (Ctrl+O) or by dropping it."""
        start = str(self.path.parent if self.path else Path.home())
        folder = QFileDialog.getExistingDirectory(None, "Open a disc (a DVD or Blu-ray folder, or a drive)", start)
        if not folder:
            return
        d = discs.item(folder)
        if d is None:
            self.notice("That folder isn't a DVD or Blu-ray (it holds no VIDEO_TS or BDMV)")
            return
        self.open_paths([d], play=True)

    # ---- the camera window (M15) ----
    def open_camera_window(self) -> None:
        """Open camera...: the camera window (capture.py); a recording it finishes plays here."""
        from . import capture
        w = getattr(self, "camera_window", None)
        try:
            if w is not None and w.isVisible():
                w.raise_()
                w.activateWindow()
                return
        except RuntimeError:  # closed and deleted by Qt
            pass
        self.camera_window = capture.open_window(None, self.settings, self.play_recording)

    def play_recording(self, path: Path) -> None:
        """A recording the camera window finished: played here (Edit... takes it to the editor)."""
        self.open_paths([str(path)], play=True)
        self.bring_to_front()

    # ---- discs ----
    def read_disc(self) -> None:
        """A disc opened: reelport's titles for it. A Blu-ray's title list takes the disc's place in the playlist
        (opened by its path alone: the main feature plays); a DVD's navigation is read."""
        self.disc, self.nav = {}, {}
        self.nav_timer.stop()
        if not isinstance(self.path, discs.Disc):
            self.hide_menu_pad()
            return
        try:
            self.disc = self.session.titles()
        except reelport.ReelportError:
            self.disc = {}
            return
        if self.disc.get("layout") == "bluray":
            self.hide_menu_pad()
            self.show_title_list()
        else:
            self.read_nav()

    def read_nav(self) -> None:
        """A DVD playing as a whole: where its navigation is (a menu with buttons shows the menu pad)."""
        was = (self.nav.get("domain"), self.nav.get("title"), self.nav.get("buttons"))
        try:
            self.nav = self.session.dvd_state()
        except reelport.ReelportError:
            self.nav = {}
        if not self.nav:
            self.nav_timer.stop()
            self.hide_menu_pad()
            return
        if not self.nav_timer.isActive():
            self.nav_timer.start()  # buttons come and go within a menu, with no event: looked at 4 times a second
        if self.nav.get("domain") == "title":
            self.disc["playing"] = self.nav.get("title")
        if self.in_dvd_menu():
            self.show_menu_pad()
        else:
            self.hide_menu_pad()
        if (self.nav.get("domain"), self.nav.get("title"), self.nav.get("buttons")) != was and \
                isinstance(self.path, discs.Disc):
            title, sub = self.disc_names()
            self.title = title
            self.bar.set_name(f"{title}  ·  {sub}" if sub else title)

    def disc_names(self) -> tuple[str, str]:
        """(the disc's name, what plays: "Menu", "Title 2", "Main feature", "Playlist 3"); short, so the bar shows it
        whole."""
        d = self.path
        name = d.disc if isinstance(d, discs.Disc) else str(d)
        if self.disc.get("layout") == "bluray":
            n = self.disc.get("playing", d.number if isinstance(d, discs.Disc) else 0)
            return name, "Main feature" if n == self.disc.get("main") else f"Playlist {n}"
        if self.nav:
            if "menu" in str(self.nav.get("domain", "")):
                return name, "Menu"
            return name, f"Title {self.nav.get('title', 1)}"
        if isinstance(d, discs.Disc) and d.kind == "title":
            return name, f"Title {d.number}"
        return name, ""

    def title_list(self) -> list[discs.Disc]:
        """A Blu-ray's title list as playlist entries: its playlists by length, the main feature first, each with its
        length and chapters."""
        base = discs.Disc(self.path).base if isinstance(self.path, discs.Disc) else ""
        rows = {int(p.get("number", -1)): p for p in self.disc.get("playlists") or []}
        main = self.disc.get("main")
        out = []
        for n in self.disc.get("list") or []:
            p = rows.get(int(n))
            if p is None:
                continue
            d = discs.Disc(f"{base}{discs.PLAYLIST}{int(n)}")
            k = len(p.get("chapters") or [])
            d.title = (f"Playlist {int(n)}  ·  {clock(float(p.get('seconds') or 0))}"
                       + (f"  ·  {k} chapters" if k > 1 else "") + ("  ·  main feature" if n == main else ""))
            out.append(d)
        return out

    def show_title_list(self) -> None:
        """A Blu-ray: its title list in the playlist (where the disc was, once), the panel open on it; the main feature
        plays when the disc was opened by its path alone and played something else."""
        cur = self.path
        items = self.title_list()
        if not items or not isinstance(cur, discs.Disc):
            return
        base = cur.base
        same = [i for i, e in enumerate(self.playlist.items) if isinstance(e, discs.Disc) and e.base == base]
        playing = self.disc.get("playing")
        if len(same) <= 1:
            i = same[0] if same else self.playlist.index
            if same:
                self.playlist.splice(i, items)
            else:
                i = self.playlist.add(items)
            numbers = [d.number for d in items]
            want = playing if playing in numbers else None
            if cur.kind == "" and self.disc.get("main") in numbers and playing != self.disc.get("main"):
                want = self.disc.get("main")  # opened by its path alone: the main feature plays
                self.playlist.index = i + numbers.index(want)
                QTimer.singleShot(0, lambda k=self.playlist.index: self.play_index(k))
            elif want is not None:
                self.playlist.index = i + numbers.index(want)
            if self.playlist.current is not None and want == playing:
                self.path = self.playlist.current
            if not self.mini and not self.list_wanted:
                self.set_list(True)
        elif cur.kind == "playlist":
            for i in same:
                if self.playlist.items[i].number == cur.number:
                    self.playlist.index = i
                    self.path = self.playlist.items[i]
        self.show_list()

    def same_disc_next(self) -> bool:
        """Whether the next entry is another playlist of the disc that just ended (a title list isn't played through)."""
        cur, i = self.playlist.current, self.playlist.next_index()
        if not isinstance(cur, discs.Disc) or i is None:
            return False
        nxt = self.playlist.items[i]
        return isinstance(nxt, discs.Disc) and nxt.base == cur.base

    def in_dvd_menu(self) -> bool:
        """A DVD playing as a whole shows buttons (a menu): the arrows and Enter are its."""
        return bool(self.nav) and int(self.nav.get("buttons") or 0) > 0

    def dvd_key(self, key: str) -> bool:
        """A remote's key for the DVD (up, down, left, right, activate, title_menu, root_menu, resume)."""
        try:
            self.session.dvd_key(key)
        except reelport.ReelportError as exc:
            if exc.code == reelport.Code.NOT_FOUND and key == "resume":
                self.notice("Nothing to resume yet")
            return False
        self.activity()
        QTimer.singleShot(60, self.read_nav)
        return True

    def dvd_menu(self, menu: int) -> None:
        """T (2: the title menu) and D (3: the disc menu). A DVD title opened on its own goes back to the whole disc
        first (its first play, then the menu)."""
        if not isinstance(self.path, discs.Disc) or self.disc.get("layout") != "dvd":
            if isinstance(self.path, discs.Disc):
                self.notice("This disc has no DVD menus (a Blu-ray's titles are in the playlist)")
            return
        if not self.nav:
            whole = self.path.base
            self.playlist.splice(self.playlist.index, [discs.Disc(whole)])
            self.open_file(whole, at=0.0)
            QTimer.singleShot(300, lambda: self._call(self.session.dvd_menu, menu))
            return
        try:
            self.session.dvd_menu(menu)
        except reelport.ReelportError:
            self.notice("This disc has no title menu" if menu == 2 else "This disc has no disc menu")
            return
        QTimer.singleShot(60, self.read_nav)

    def play_title(self, n: int) -> None:
        """Titles: a DVD's title from its start (through its navigation when the disc plays as a whole); a Blu-ray's
        playlist."""
        if self.disc.get("layout") == "bluray":
            for i, e in enumerate(self.playlist.items):
                if isinstance(e, discs.Disc) and e.base == self.path.base and e.number == n:
                    self.play_index(i)
                    return
            self.open_file(discs.Disc(self.path).part("playlist", n))
            return
        if self.nav:
            if self._call(self.session.title, n):
                QTimer.singleShot(60, self.read_nav)
            return
        self.open_file(discs.Disc(self.path).part("title", n))

    def disc_menu(self, m: QMenu, add) -> None:
        """The disc's part of the right-click menu: a DVD's menus and Resume, and the Titles (each with its length)."""
        dvd = self.disc.get("layout") == "dvd"
        if dvd:
            add(m, "Title menu", "T", lambda: self.dvd_menu(2))
            add(m, "Disc menu", "D", lambda: self.dvd_menu(3))
            add(m, "Resume", "", lambda: self.dvd_key("resume"), bool(self.nav) and bool(self.nav.get("resume")))
        t = m.addMenu("Titles")
        playing = self.disc.get("playing")
        if dvd:
            rows = [(int(x.get("title", 0)), float(x.get("length") or 0), len(x.get("chapters") or []))
                    for x in self.disc.get("titles") or []]
            label = "Title"
        else:
            by = {int(x.get("number", -1)): x for x in self.disc.get("playlists") or []}
            rows = [(int(n), float(by[int(n)].get("seconds") or 0), len(by[int(n)].get("chapters") or []))
                    for n in self.disc.get("list") or [] if int(n) in by]
            label = "Playlist"
        in_title = not dvd or not self.nav or "menu" not in str(self.nav.get("domain", ""))
        for n, length, k in rows:
            text = f"{label} {n}   {clock(length)}" + (f"   {k} chapters" if k > 1 else "")
            if not dvd and n == self.disc.get("main"):
                text += "   main feature"
            add(t, text, "", lambda n=n: self.play_title(n), checked=in_title and n == playing)
        t.setEnabled(bool(rows))

    def sound_menu(self, m: QMenu) -> QMenu:
        """The sound tracks, by their names (a disc's say their language and format); the one playing ticked."""
        try:
            tracks = [t for t in self.session.tracks() if t.kind == reelport.TrackKind.SOUND]
        except reelport.ReelportError:
            tracks = []
        for k, t in enumerate(tracks):
            text = t.name or (f"{t.language} ({t.codec})" if t.language else f"Track {k + 1} ({t.codec})")
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(bool(t.selected))
            a.triggered.connect(lambda _=False, i=t.id: self._call(self.session.select_track, reelport.TrackKind.SOUND, i))
        m.setEnabled(len(tracks) > 1)
        return m

    # ---- a DVD's menu under the pointer ----
    def show_menu_pad(self) -> None:
        if not self.placed:
            return
        rect = self.client_rect()
        if rect is None:
            return
        if self.menu_pad is None:
            self.menu_pad = MenuPad()
            self.adopt(self.menu_pad)
        if not self.menu_pad.isVisible():
            self.menu_pad.show()
        self.put(self.menu_pad, rect)
        self.restack()

    def hide_menu_pad(self) -> None:
        if self.menu_pad is not None:
            self.menu_pad.hide()

    def menu_pixel(self, cx: float, cy: float) -> tuple[int, int] | None:
        """The DVD picture's stored pixel (720 x 480 or 576) under client pixel (cx, cy) of the video window."""
        rect = self.client_rect()
        try:
            st = self.session.stats()
            fw, fh = int(st.get("width") or 0), int(st.get("height") or 0)
        except (reelport.ReelportError, TypeError, ValueError):
            return None
        if rect is None or fw <= 0 or fh <= 0:
            return None
        sw, sh = self.shown_shape(fw, fh)
        return frame_pixel(cx, cy, picture_rect(rect[2], rect[3], sw, sh), fw, fh)

    def menu_point(self, cx: float, cy: float, press: bool) -> int:
        """The pointer over a DVD's menu: the button under it lights up, and is pressed when `press`; the button's
        number (0: none there)."""
        at = self.menu_pixel(cx, cy)
        if at is None or not self.in_dvd_menu():
            return 0
        try:
            b = self.session.dvd_point(at[0], at[1], activate=press)
        except reelport.ReelportError:
            return 0
        if press and b:
            QTimer.singleShot(60, self.read_nav)
        return b

    # ---- web addresses ----
    def ask_address(self, initial: str) -> str | None:
        """The Open address box: a field that takes a pasted link (a link copied already is filled in)."""
        from .ask import ask_text
        text, ok = ask_text(None, "Open address", "A link to a video or a song on the web, or a camera's rtsp:// address:", initial, "Open")
        return text.strip() if ok else None

    def open_address_dialog(self) -> None:
        """Ctrl+N: plays the address typed or pasted (added to the playlist, as an opened file is)."""
        clip = (QGuiApplication.clipboard().text() or "").strip()
        url = self.ask_address(clip if quickplay.is_url(clip) else "")
        if not url:
            return
        if not quickplay.is_url(url):
            self.notice("That isn't a web address: it starts with http://, https:// or rtsp://")
            return
        self.open_paths([url], play=True)

    def paste_link(self) -> None:
        """Ctrl+V: plays the link (or the files) copied; says so when there's nothing to play in the clipboard."""
        got = dropped(QGuiApplication.clipboard().mimeData())
        if not got:
            self.notice("Nothing to play in the clipboard (copy a link or a file first)")
            return
        self.open_paths(got, play=True)

    # ---- where a long file was left ----
    def exact_position(self) -> float:
        """The clock as reelport has it now (the frame on screen when paused); the label's guess if it can't say."""
        try:
            pos, _ = self.session.times()
            return pos
        except reelport.ReelportError:
            return self.now_position()

    def remember_place(self) -> None:
        """Keeps where this file is (or forgets it: short, nearly done) in the settings, only when that changes. A live
        stream has no place to come back to."""
        if self.path is None or self.error or self.duration <= 0 or self.live is not None:
            return
        pos = self.duration if self.state == reelport.State.ENDED else self.exact_position()
        where = self.path
        if isinstance(where, discs.Disc):
            # a DVD in a title (not a menu) is kept as that title; Recent keeps the disc with it
            if self.nav and "menu" not in str(self.nav.get("domain", "")) and self.nav.get("title"):
                where = where.part("title", int(self.nav["title"]))
            elif self.nav:
                return
            recent.add(self.settings, where)
        old = str(self.settings.value(resume.KEY, "") or "")
        new = resume.remember(old, where, pos, self.duration)
        if new != old:
            if new:
                self.settings.setValue(resume.KEY, new)
            else:
                self.settings.remove(resume.KEY)

    # ---- chapters ----
    def chapter_at(self, t: float) -> int:
        """The chapter playing at t (-1 before the first)."""
        i = -1
        for k, c in enumerate(self.chapters):
            if c.start <= t + 1e-6:
                i = k
        return i

    def go_chapter(self, i: int) -> None:
        if not 0 <= i < len(self.chapters):
            return
        c = self.chapters[i]
        self.seek_to(c.start, exact=True)
        self.notice(f"Chapter {i + 1} of {len(self.chapters)}: {c.title}" if c.title else
                    f"Chapter {i + 1} of {len(self.chapters)}")

    def next_chapter(self) -> None:
        if not self.chapters:
            self.notice("This file has no chapters")
            return
        pos = self.exact_position()
        later = [k for k, c in enumerate(self.chapters) if c.start > pos + 0.01]
        if later:
            self.go_chapter(later[0])
        else:
            self.notice("This is the last chapter")

    def prev_chapter(self) -> None:
        if not self.chapters:
            self.notice("This file has no chapters")
            return
        pos = self.exact_position()
        i = self.chapter_at(pos)
        if i >= 0 and pos - self.chapters[i].start > CHAPTER_BACK_S:
            self.go_chapter(i)  # back to the start of this one
        else:
            self.go_chapter(max(0, i - 1))

    def chapter_menu(self, m: QMenu | None = None) -> QMenu:
        """The chapters (the one playing ticked); into `m` when given."""
        m = m if m is not None else QMenu()
        now = self.chapter_at(self.now_position())
        for i, c in enumerate(self.chapters):
            a = m.addAction(f"{clock(c.start)}   {c.title or f'Chapter {i + 1}'}")
            a.setCheckable(True)
            a.setChecked(i == now)
            a.triggered.connect(lambda _=False, k=i: self.go_chapter(k))
        return m

    def show_chapter_menu(self) -> None:
        if not self.chapters:
            self.notice("This file has no chapters")
            return
        self._popup(self.chapter_menu(), self.bar.chapters)

    # ---- subtitles ----
    def subtitle_tracks(self) -> list[reelport.Track]:
        try:
            return [t for t in self.session.tracks() if t.kind == reelport.TrackKind.SUBTITLE]
        except reelport.ReelportError:
            return []

    def auto_subtitles(self) -> bool:
        return str(self.settings.value(subtitles.AUTO_KEY, 1)).lower() not in ("0", "false", "")

    def code_page(self) -> int:
        try:
            return int(self.settings.value(subtitles.CODE_PAGE_KEY, 0) or 0)
        except (TypeError, ValueError):
            return 0

    def start_subtitles(self) -> None:
        """A file just opened: the subtitle files beside it are found and, when that is on, the one to show is."""
        self.subs, self.subs_delay = None, 0.0
        self.update_lift(force=True)  # a new file's subtitles start where they are
        video = self.path is not None and not self.sound_only
        local = video and not isinstance(self.path, playlist.Address)  # an address has no folder to look in
        self.subs_files = subtitles.beside(self.path) if local else []
        if not video or not self.auto_subtitles():
            return
        pick = subtitles.auto(self.path, self.subs_files, self.subtitle_tracks(), QLocale.system().name().split("_")[0])
        if pick is not None:
            self.show_subtitles(pick, quiet=True)

    def show_subtitles(self, choice: tuple[str, object] | None, quiet: bool = False) -> bool:
        """Shows a track of the file, a subtitle file, or none (keeping the delay)."""
        try:
            if choice is None:
                self.session.select_track(reelport.TrackKind.SUBTITLE, 0)
            elif choice[0] == "track":
                self.session.select_track(reelport.TrackKind.SUBTITLE, int(choice[1]))
            else:
                self.session.load_subtitles(choice[1], self.code_page())
            self.session.set_subtitle_delay(self.subs_delay)
        except reelport.ReelportError as exc:
            self.notice(f"These subtitles can't be shown: {exc.message}")
            return False
        self.subs = choice
        if not quiet:
            self.notice(f"Subtitles: {self.subtitle_name(choice)}")
        return True

    def subtitle_name(self, choice: tuple[str, object] | None) -> str:
        if choice is None:
            return "off"
        if choice[0] == "file":
            return subtitles.file_label(self.path, Path(choice[1])) if self.path else Path(choice[1]).name
        t = next((t for t in self.subtitle_tracks() if t.id == choice[1]), None)
        return subtitles.track_label(t) if t is not None else f"track {choice[1]}"

    def subtitle_choices(self) -> list[tuple[str, object] | None]:
        return [None, *(("track", t.id) for t in self.subtitle_tracks() if t.playable),
                *(("file", f) for f in self.subs_files)]

    def next_subtitles(self) -> None:
        """V: off, then each of the video's own tracks, then each file beside it, then off again."""
        if self.sound_only or self.path is None:
            self.notice("Subtitles go with videos")
            return
        choices = self.subtitle_choices()
        if len(choices) == 1:
            self.notice("This video has no subtitles: drop a subtitle file on it, or open one from the menu")
            return
        i = choices.index(self.subs) if self.subs in choices else 0
        self.show_subtitles(choices[(i + 1) % len(choices)])

    def set_subtitle_delay(self, ms: float) -> None:
        ms = round(ms)
        if not self._call(self.session.set_subtitle_delay, ms):
            return
        self.subs_delay = ms
        self.notice(f"Subtitle delay: {subtitles.delay_text(ms)}")

    def open_subtitles_dialog(self) -> None:
        start = str(self.path.parent if self.path else Path.home())
        kinds = " ".join(f"*.{e}" for e in sorted(subtitles.EXTS | {"txt"}))
        f, _ = QFileDialog.getOpenFileName(None, "Open a subtitle file", start, f"Subtitles ({kinds})")
        if f:
            self.load_subtitle_file(f)

    def load_subtitle_file(self, f: str | Path) -> None:
        """A subtitle file opened or dropped: shown over the video now, and one of the menu's choices from then on."""
        if self.sound_only or self.path is None or self.error:
            self.notice("Subtitles go with a video: play the video first")
            return
        p = Path(f)
        if self.show_subtitles(("file", p)) and p not in self.subs_files:
            self.subs_files.append(p)

    def set_code_page(self, cp: int) -> None:
        self.settings.setValue(subtitles.CODE_PAGE_KEY, cp)
        name = dict(subtitles.CODE_PAGES).get(cp, "guessed")
        if self.subs is not None and self.subs[0] == "file":
            self.show_subtitles(self.subs, quiet=True)
        self.notice(f"Subtitle files read as {name}" if cp else "The encoding of subtitle files is guessed")

    def set_auto_subtitles(self, on: bool) -> None:
        self.settings.setValue(subtitles.AUTO_KEY, int(on))
        self.notice("Subtitles show when a video opens" if on else "Subtitles stay off until you pick them")

    def subtitle_menu(self, m: QMenu) -> QMenu:
        """Off, the video's own tracks, the files beside it, opening one, the delay, the encoding."""
        def pick(text: str, choice, enabled: bool = True, tip: str = "") -> None:
            a = m.addAction(text)
            a.setCheckable(True)
            a.setChecked(choice == self.subs)
            a.setEnabled(enabled)
            if tip:
                a.setToolTip(tip)
            a.triggered.connect(lambda _=False, c=choice: self.show_subtitles(c))
        m.setToolTipsVisible(True)
        pick("Off\tV", None)
        tracks = self.subtitle_tracks()
        if tracks:
            m.addSection("In this video")
            for t in tracks:
                pick(subtitles.track_label(t), ("track", t.id), t.playable, "" if t.playable else t.why)
        if self.subs_files:
            m.addSection("Files beside it")
            for f in self.subs_files:
                pick(subtitles.file_label(self.path, f) if self.path else f.name, ("file", f))
        m.addSeparator()
        m.addAction("Open a subtitle file…").triggered.connect(lambda _=False: self.open_subtitles_dialog())
        m.addSeparator()
        step = subtitles.DELAY_STEP_MS
        m.addAction(f"{step} ms sooner\tG").triggered.connect(lambda _=False: self.set_subtitle_delay(self.subs_delay - step))
        m.addAction(f"{step} ms later\tH").triggered.connect(lambda _=False: self.set_subtitle_delay(self.subs_delay + step))
        reset = m.addAction(f"No delay (now {subtitles.delay_text(self.subs_delay)})" if self.subs_delay else "No delay")
        reset.setEnabled(bool(self.subs_delay))
        reset.triggered.connect(lambda _=False: self.set_subtitle_delay(0))
        m.addSeparator()
        enc = m.addMenu("Text encoding of subtitle files")
        cp = self.code_page()
        for value, text in [(0, "Guessed (automatic)"), *subtitles.CODE_PAGES]:
            a = enc.addAction(text)
            a.setCheckable(True)
            a.setChecked(value == cp)
            a.triggered.connect(lambda _=False, v=value: self.set_code_page(v))
        auto = m.addAction("Show subtitles when a video opens")
        auto.setCheckable(True)
        auto.setChecked(self.auto_subtitles())
        auto.triggered.connect(lambda on: self.set_auto_subtitles(bool(on)))
        return m

    # ---- speed ----
    def set_speed(self, s: float) -> None:
        if self.is_live() and s != 1.0:
            self.notice("Live: the speed stays normal")
            return
        s = min(max(round(s * 20) / 20, SPEEDS[0]), SPEEDS[-1])  # reelport's steps of 0.05
        self.position, self.clock_at = self.now_position(), time.monotonic()
        if not self._call(setattr, self.session, "speed", s):
            return
        self.speed = s
        self.bar.speed.setText(speed_text(s))
        self.bar.speed.updateGeometry()
        self.notice(f"Speed {speed_text(s)}" + (" (pitch kept)" if s != 1.0 else ""))
        self.update_time()
        self.schedule_loop()

    def faster(self) -> None:
        self.set_speed(next((s for s in SPEEDS if s > self.speed + 1e-9), SPEEDS[-1]))

    def slower(self) -> None:
        self.set_speed(next((s for s in reversed(SPEEDS) if s < self.speed - 1e-9), SPEEDS[0]))

    def speed_menu(self, m: QMenu | None = None) -> QMenu:
        m = m if m is not None else QMenu()
        for s in SPEEDS:
            a = m.addAction(speed_text(s) + ("  (normal)" if s == 1.0 else ""))
            a.setCheckable(True)
            a.setChecked(abs(s - self.speed) < 1e-9)
            a.triggered.connect(lambda _=False, v=s: self.set_speed(v))
        return m

    def show_speed_menu(self) -> None:
        self._popup(self.speed_menu(), self.bar.speed)

    # ---- the A-B loop ----
    def press_loop(self) -> None:
        """L: the first press sets the loop's start, the second its end (playing goes back to the start each time
        it gets there), the third ends the loop."""
        pos = self.exact_position()
        if self.loop_a is None:
            self.loop_a = pos
            self.notice(f"Loop from {clock(pos)}: L again at its end")
        elif self.loop_b is None:
            if pos <= self.loop_a + 0.04:
                self.notice("The loop's end must come after its start")
                return
            self.loop_b = pos
            self.notice(f"Loop {clock(self.loop_a)} to {clock(pos)}")
            self.seek_to(self.loop_a, exact=True)
        else:
            self.clear_loop()
            return
        self.bar.seekbar.set_loop(self.loop_a, self.loop_b)
        self.schedule_loop()

    def set_loop(self, a: float, b: float) -> None:
        self.loop_a, self.loop_b = a, b
        self.bar.seekbar.set_loop(a, b)
        self.schedule_loop()

    def clear_loop(self, quiet: bool = False) -> None:
        had = self.loop_a is not None
        self.loop_a = self.loop_b = None
        self.looper.stop()
        self.bar.seekbar.set_loop(None, None)
        if had and not quiet:
            self.notice("Loop off")

    def schedule_loop(self) -> None:
        """Sets the jump back for the moment the clock reaches B (reelport's ticks come only every 250 ms)."""
        self.looper.stop()
        if self.loop_b is None or self.state != reelport.State.PLAYING:
            return
        left = (self.loop_b - self.now_position()) / max(self.speed, 0.01)
        self.looper.start(max(0, int(left * 1000)))

    def check_loop(self) -> None:
        if self.loop_a is None or self.loop_b is None or self.state != reelport.State.PLAYING:
            return
        pos = self.position = self.exact_position()
        self.clock_at = time.monotonic()  # a wait that is still left is counted from here, not from the last tick
        if pos >= self.loop_b - 0.002:
            self.mark("loop back")
            self.seek_to(self.loop_a, exact=True)
        self.schedule_loop()

    # ---- frames ----
    def frame_step(self, n: int) -> None:
        """One frame on (n = 1) or back (-1), paused; videos only."""
        if self.sound_only or self.error:
            self.notice("Frame steps are for videos")
            return
        if self._call(self.session.frame_step, n):
            self.state = reelport.State.PAUSED
            self.looper.stop()
            QTimer.singleShot(120, self.read_position)
            QTimer.singleShot(400, self.read_position)

    def screenshots_folder(self) -> Path:
        if self.shot_dir is not None:
            return self.shot_dir
        saved = self.settings.value("player/screenshots", "")
        if saved:
            return Path(str(saved))
        pictures = QStandardPaths.writableLocation(QStandardPaths.PicturesLocation)
        return Path(pictures) if pictures else Path.home()

    def screenshot(self, wait: bool = False) -> Path | None:
        """The frame on screen as a PNG at the video's own size, in the Pictures folder (written on a thread of its
        own: a 4K PNG takes a moment). Returns where it goes."""
        if self.sound_only or self.error or self.path is None:
            self.notice("Screenshots are for videos")
            return None
        try:
            w, h, data = self.session.snapshot()
            pos = self.exact_position()
        except reelport.ReelportError as exc:
            self.notice(f"No screenshot: {exc.message}")
            return None
        folder = self.screenshots_folder()
        target = folder / shot_name(self.path.stem, pos)
        n = 2
        while target.exists():
            target = folder / f"{target.stem.rsplit(' (', 1)[0]} ({n}).png"
            n += 1
        img = QImage(data, w, h, w * 4, QImage.Format_RGB32).copy()  # BGRA octets: Qt's RGB32 on this machine

        def write() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            img.save(str(target), "PNG")
        self.shot_thread = threading.Thread(target=write, name="screenshot", daemon=True)
        self.shot_thread.start()
        if wait:
            self.shot_thread.join()
        self.last_shot = target
        self.notice(f"Saved {target.name} ({w} x {h}) in {folder.name}")
        return target

    # ---- Pick a colour: the eyedropper ----
    def start_dropper(self) -> bool:
        """Pauses and lays the eyedropper over the picture. The colour comes from the frame itself (reelport's
        snapshot, at the video's own size), not from the screen, so scaling never changes it."""
        if self.sound_only or self.error or self.path is None or not self.placed:
            self.notice("The eyedropper is for videos")
            return False
        if self.state == reelport.State.PLAYING:
            self.toggle()
        try:
            w, h, data = self.session.snapshot()
        except reelport.ReelportError as exc:
            self.notice(f"No eyedropper: {exc.message}")
            return False
        self.drop_frame = QImage(data, w, h, w * 4, QImage.Format_RGB32).copy()
        self.drop_shape = self.shown_shape(w, h)
        if self.dropper is None:
            self.dropper = Dropper()
            self.adopt(self.dropper)
        rect = self.client_rect()
        if rect is not None:
            self.dropper.show()
            self.put(self.dropper, rect)
            self.restack()
            if self.native:  # over the picture, under the bar
                user32.SetWindowPos(int(self.dropper.winId()), int(self.bar.winId()), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
        self.notice("Click the picture to pick its colour (Esc puts the eyedropper away)")
        return True

    def stop_dropper(self) -> None:
        if self.dropper is not None:
            self.dropper.hide()
            self.dropper.deleteLater()
            self.dropper = None
        self.drop_frame = None

    def dropper_pixel(self, cx: float, cy: float) -> tuple[int, int, tuple[int, int, int]] | None:
        """The frame's pixel (x, y, rgb) under client pixel (cx, cy) of the video window, or None on the bars."""
        img = self.drop_frame
        rect = self.client_rect()
        if img is None or rect is None:
            return None
        sw, sh = self.drop_shape if self.drop_shape[0] > 0 else (img.width(), img.height())
        at = frame_pixel(cx, cy, picture_rect(rect[2], rect[3], sw, sh), img.width(), img.height())
        if at is None:
            return None
        c = img.pixelColor(*at)
        return at[0], at[1], (c.red(), c.green(), c.blue())

    def dropper_at(self, cx: float, cy: float) -> None:
        got = self.dropper_pixel(cx, cy)
        if got is None:
            self.bar.set_notice("Over the picture to pick a colour (Esc puts the eyedropper away)")
        else:
            x, y, rgb = got
            self.bar.set_notice("#{:02X}{:02X}{:02X}".format(*rgb) + f" at {x}, {y} of the frame · click to pick it")
        self.notice_timer.start(NOTICE_MS * 4)
        self.show_controls(restart=False)

    def dropper_pick(self, cx: float, cy: float):
        """Keeps the pixel under the eyedropper in the history and copies it; returns the Pick, or None."""
        got = self.dropper_pixel(cx, cy)
        if got is None or self.path is None:
            return None
        x, y, rgb = got
        from .picker import COPY_DEFAULT, COPY_KEY, copy_text
        from .picker.history import VIDEO, History, Pick
        pick = Pick(rgb, VIDEO, x, y, place=f"{self.path.name} at {clock(self.exact_position())}")
        try:
            pick = History().add(pick)
        except Exception as exc:  # noqa: BLE001 - a locked or unwritable history: the pick is still copied
            self.notice(f"Not kept in the history: {exc}")
        self.last_pick = pick
        text = copy_text(pick, str(self.settings.value(COPY_KEY, COPY_DEFAULT) or COPY_DEFAULT))
        if text:
            QGuiApplication.clipboard().setText(text)
        self.stop_dropper()
        self.notice(f"Picked {pick.hex} at {x}, {y} of the frame" + (f", copied {text}" if text else ""))
        return pick

    # ---- the mini player ----
    def toggle_mini(self) -> None:
        self.set_mini(not self.mini)

    def set_mini(self, on: bool) -> None:
        """A small window of the video, always on top, in the corner of its screen; and back as it was."""
        if on == self.mini:
            return
        if on and self.fullscreen:
            self.set_fullscreen(False)
            QTimer.singleShot(150, lambda: self.set_mini(True))
            return
        self.mini = on
        if on:
            self.set_list(False)
        self.bar.set_mini(on, len(self.chapters) > 1)
        if self.native:
            if on:
                r = wintypes.RECT()
                user32.GetWindowRect(self.video, ctypes.byref(r))
                self.normal_rect = (r.left, r.top, r.right - r.left, r.bottom - r.top)
                x, y, w, h = self.mini_rect()
                user32.SetWindowPos(self.video, HWND_TOPMOST, x, y, w, h, 0x0010)  # NOACTIVATE
            else:
                user32.SetWindowPos(self.video, -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)  # HWND_NOTOPMOST
                if self.normal_rect:
                    user32.SetWindowPos(self.video, None, *self.normal_rect, 0x0010 | 0x0004)
            self.place()
        elif self.host is not None:
            if on:
                self.normal_rect = self.host.geometry().getRect()
                self.host.showNormal()
            self.host.set_on_top(on)
            rect = self.mini_rect() if on else self.normal_rect
            if rect:
                self.host.setGeometry(*rect)
        self.notice("")  # no words: "Mini player" was cut to "Min...yer" in the mini bar, and the window says it

    def shown_shape(self, fw: int, fh: int) -> tuple[int, int]:
        """The size the video shows at (reelport's display size: a DVD stored 720 x 576 shows 1024 x 576 wide), else
        fw x fh."""
        try:
            st = self.session.stats()
            dw, dh = int(st.get("display_width") or 0), int(st.get("display_height") or 0)
        except (reelport.ReelportError, AttributeError, TypeError, ValueError):
            dw = dh = 0
        return (dw, dh) if dw > 0 and dh > 0 else (fw, fh)

    def mini_rect(self) -> tuple[int, int, int, int]:
        """The mini player's outer rectangle: MINI_W wide (at the window's scale) with the video's shape as it shows
        (its display shape), in the bottom right of the work area of its screen."""
        scale = self.scale()
        aspect = 16 / 9
        try:
            for t in self.session.tracks():
                if t.kind == reelport.TrackKind.VIDEO and t.width and t.height:
                    w, h = (t.display_width, t.display_height) if t.display_width and t.display_height else (t.width, t.height)
                    aspect = w / h
                    break
        except reelport.ReelportError:
            pass
        if self.host is not None:
            free = self.host.screen().availableGeometry()
            h = round(MINI_W / aspect) if not self.sound_only else round(MINI_W * 0.75)
            return free.right() + 1 - MARGIN - MINI_W, free.bottom() + 1 - MARGIN - h, MINI_W, h
        r, c = wintypes.RECT(), wintypes.RECT()
        user32.GetWindowRect(self.video, ctypes.byref(r))
        user32.GetClientRect(self.video, ctypes.byref(c))
        frame_w = (r.right - r.left) - c.right
        frame_h = (r.bottom - r.top) - c.bottom
        cw = round(MINI_W * scale)
        ch = round(cw / aspect) if not self.sound_only else round(cw * 0.75)
        info = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
        mon = user32.MonitorFromWindow(self.video, 2)  # MONITOR_DEFAULTTONEAREST
        user32.GetMonitorInfoW(mon, ctypes.byref(info))
        work = info.rcWork
        gap = round(MARGIN * scale)
        w, h = cw + frame_w, ch + frame_h
        return work.right - gap - w, work.bottom - gap - h, w, h

    # ---- the right-click menu ----
    def menu(self) -> QMenu:
        """Everything the player does, with its key."""
        m = QMenu()

        def add(menu: QMenu, text: str, key: str, f, enabled: bool = True, checked: bool | None = None) -> QAction:
            a = menu.addAction(f"{text}\t{key}" if key else text)
            a.triggered.connect(lambda _=False: f())
            a.setEnabled(enabled)
            if checked is not None:
                a.setCheckable(True)
                a.setChecked(checked)
            return a
        playing = self.state == reelport.State.PLAYING
        video = not self.sound_only and not self.error
        add(m, "Pause" if playing else "Play", "Space", self.toggle)
        add(m, "Next file", "N", self.next_file, self.playlist.next_index() is not None)
        add(m, "Previous file", "P", self.prev_file, self.playlist.prev_index() is not None)
        if self.hls and (self.stream_label or self.live is not None):  # HLS or DASH: the variant playing (it changes
            # with the bandwidth), and whether it is live; a DASH stream says so
            live = " (live)" if self.live is not None else ""
            kind = " (DASH)" if self.stream_kind == "DASH" else ""
            add(m, f"Stream{kind}: {self.stream_label}{live}" if self.stream_label else f"Stream{kind}: live", "",
                lambda: None, False)
        if self.on_air:  # radio: the title playing now and the station (as the window's title says them)
            if self.now_title:
                add(m, f"Now playing: {self.now_title}", "", lambda: None, False)
            add(m, f"Station: {self.radio_name()} (live)", "", lambda: None, False)
        m.addSeparator()
        if isinstance(self.path, discs.Disc) and self.disc:
            self.disc_menu(m, add)
            m.addSeparator()
        ch = m.addMenu("Chapters")
        ch.setEnabled(bool(self.chapters))
        if self.chapters:
            add(ch, "Next chapter", "Page Down", self.next_chapter)
            add(ch, "Previous chapter", "Page Up", self.prev_chapter)
            ch.addSeparator()
            self.chapter_menu(ch)
        self.sound_menu(m.addMenu("Sound"))
        subs = self.subtitle_menu(m.addMenu("Subtitles"))
        subs.setEnabled(video and self.path is not None)
        self.speed_menu(m.addMenu(f"Speed ({speed_text(self.speed)})"))
        loop = ("A-B loop: set the start" if self.loop_a is None else "A-B loop: set the end" if self.loop_b is None
                else "A-B loop: off")
        add(m, "Screenshot", "S", self.screenshot, video)
        more = m.addMenu("Tools")
        add(more, loop, "L", self.press_loop)
        add(more, "One frame on", ".", lambda: self.frame_step(1), video)
        add(more, "One frame back", ",", lambda: self.frame_step(-1), video)
        more.addSeparator()
        add(more, "Pick a colour from the picture", "I", self.start_dropper, video)
        add(more, "Edit the sound…", "", self.edit_sound, self.path is not None and self.path.is_file())
        m.addSeparator()
        add(m, "Playlist", "Ctrl+L", self.toggle_list, not self.mini, self.list_wanted)
        add(m, "Mini player", "Ctrl+M", self.toggle_mini, checked=self.mini)
        add(m, "Full screen", "F", self.toggle_fullscreen, checked=self.fullscreen)
        self.visual_menu(m.addMenu("Visualizer for songs without a cover"))
        m.addSeparator()
        add(m, "Open files…", "Ctrl+O", self.open_files_dialog)
        other = m.addMenu("Open something else")
        add(other, "Open address…", "Ctrl+N", self.open_address_dialog)
        add(other, "Paste a link", "Ctrl+V", self.paste_link)
        other.addSeparator()
        add(other, "Play a folder…", "Ctrl+Shift+O", self.open_folder_dialog)
        add(other, "Open a playlist…", "", self.load_playlist)
        add(other, "Open disc…", "Ctrl+D", self.open_disc_dialog)
        add(other, "Open camera…", "", self.open_camera_window)
        add(m, "Save the playlist…", "Ctrl+S", self.save_playlist, bool(self.playlist.items))
        return m

    def show_menu(self, at: QPoint | None = None) -> None:
        m = self.menu()
        self._menus = [m]
        at = at if at is not None else QCursor.pos()
        screen = QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()
        if screen is not None:
            fit_menu(m, screen.availableGeometry().height())
        m.popup(at)

    def _ask(self, m: QMenu, at: QPoint) -> None:
        self._menus = [m]
        m.popup(at)

    def _popup(self, m: QMenu, near: QWidget | None) -> None:
        """A menu above a button of the bar (or at the pointer when the bar is away)."""
        self._menus = [m]
        if near is not None and near.isVisible():
            at = near.mapToGlobal(QPoint(0, 0))
            m.popup(QPoint(at.x(), at.y() - m.sizeHint().height() - 4))
        else:
            m.popup(QCursor.pos())

    # ---- reelport's events ----
    def on_event(self, ev: reelport.Event) -> None:
        kind = ev.kind
        if kind == reelport.EventKind.TICK:
            self.position, self.duration = ev.a, ev.b or self.duration
            self.clock_at = time.monotonic()
            self.read_stream()
            self.read_radio()
            self.update_time()
            self.schedule_loop()
        elif kind == reelport.EventKind.STATE:
            st = reelport.State(ev.code)
            if st == reelport.State.CLOSED:
                self.finish()  # where the file was left is read before anything changes
                self.state = st
                return
            self.state = st
            self.keep_awake()
            if ev.b:
                self.duration = ev.b
            self.position = ev.a
            self.clock_at = time.monotonic()
            self.bar.play.icon = "pause" if st == reelport.State.PLAYING else "play"
            self.bar.play.setToolTip("Pause (Space)" if st == reelport.State.PLAYING else "Play (Space)")
            self.bar.play.update()
            self.update_time()
            self.schedule_loop()
            if st == reelport.State.ENDED:
                self.remember_place()
                if self.playlist.next_index() is not None and not self.same_disc_next():
                    QTimer.singleShot(0, self.next_file)
            if st != reelport.State.PLAYING:
                self.show_controls()
            if st in (reelport.State.PLAYING, reelport.State.PAUSED):
                self.following = ""
                self.check_sound()
        elif kind == reelport.EventKind.ERROR:
            self.error_code = ev.code
            if ev.text:
                self.error_text = ev.text
        elif kind == reelport.EventKind.TRACKS:
            if self.nav or self.disc.get("layout") == "dvd":
                self.read_nav()
                self.read_chapters()
            self.set_title()
            if not self.chapters:
                self.read_chapters()
        elif kind == reelport.EventKind.HANDOVER:
            self.handed_over(ev.text)
            self.focus_video()
        elif kind == reelport.EventKind.INPUT:
            self.on_input(ev)
        elif kind == getattr(reelport.EventKind, "METADATA", -1):
            self.read_radio(ev.text)
        if kind == reelport.EventKind.STATE and ev.code == reelport.State.ERROR:
            if self.follow_due and self.error_code != reelport.Code.PLAYLIST:
                self.early = self.error_code, self.error_text  # the list's first entry, not what this window knows of yet
            else:
                self.failed()

    def failed(self) -> None:
        """What was playing or opening stopped with an error (error_code, error_text): what comes next, or why."""
        if self.error_code == reelport.Code.NEEDS_FFMPEG:
            self.needs_ffmpeg()
        elif self.following and self.error_code == reelport.Code.PLAYLIST and (
                str(self.path) == self.following or self.session.state != reelport.State.ERROR):
            # the list's own, from before this window came: its entries are on their way, or the first plays
            self.following, self.error_code, self.error_text = "", 0, ""
            self.state = self.session.state
        elif isinstance(self.path, playlist.Address) and self.error_code == getattr(reelport.Code, "PLAYLIST", -14):
            self.read_address_list()
        elif isinstance(self.path, playlist.Address) and quickplay.is_rtsp(str(self.path)) \
                and is_auth_error(self.error_code, self.error_text):
            self.ask_password(self.error_text)
        elif isinstance(self.path, playlist.Address) and self.try_mirror():
            pass
        elif isinstance(self.path, playlist.Address):
            self.address_failed(address_why(self.error_code, self.error_text))
        else:
            self.show_problem(self.error_text or "The player stopped on this file.")

    def on_input(self, ev: reelport.Event) -> None:
        code = ev.code
        if code == reelport.Input.KEY:
            self.key(int(ev.a), int(ev.b))
        elif code == reelport.Input.DOUBLE_CLICK:
            self.toggle_fullscreen()
        elif code == reelport.Input.MOUSE_MOVE:
            self.activity()
        elif code == reelport.Input.WHEEL:
            self.wheel(ev.a)
        elif code == reelport.Input.MENU:
            self.show_menu()
        elif code == reelport.Input.DROP:
            self._drops.append(ev.text)
            QTimer.singleShot(0, self._take_drops)  # the files of one drop come as several events
        elif code == reelport.Input.FULLSCREEN:
            self.fullscreen_is(bool(ev.a))

    def fullscreen_is(self, on: bool) -> None:
        """The window went full screen, or came back."""
        if on == self.fullscreen:
            return
        self.fullscreen = on
        self.bar.full.icon = "window" if on else "full"
        self.bar.full.setToolTip("Leave full screen (Esc)" if on else "Full screen (F, double-click)")
        self.bar.full.update()
        self.activity()

    def _take_drops(self) -> None:
        files, self._drops = self._drops, []
        if files:
            self.open_dropped(files)

    def key(self, vk: int, mods: int = 0) -> None:
        """A key pressed in the video window (Space is reelport's own). KEYS lists them."""
        self.activity()
        ctrl = bool(mods & CTRL)
        if self.dropper is not None and vk == VK_ESCAPE:
            self.stop_dropper()
            return
        if self.nav and vk in (VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN, VK_RETURN):
            self.read_nav()  # the buttons as they are now
        if self.in_dvd_menu() and vk in (VK_LEFT, VK_RIGHT, VK_UP, VK_DOWN) and not ctrl:
            self.dvd_key({VK_LEFT: "left", VK_RIGHT: "right", VK_UP: "up", VK_DOWN: "down"}[vk])
        elif vk == VK_RETURN and not mods & ALT:
            if self.in_dvd_menu():
                self.dvd_key("activate")
        elif vk == VK_T and not ctrl:
            self.dvd_menu(2)
        elif vk == VK_D and ctrl:
            self.open_disc_dialog()
        elif vk == VK_D:
            self.dvd_menu(3)
        elif vk in (VK_LEFT, VK_RIGHT):
            step = SEEK_BIG if ctrl else SEEK_STEP
            self.seek_by(step if vk == VK_RIGHT else -step)
        elif vk in (VK_UP, VK_DOWN):
            self.change_volume(VOLUME_STEP if vk == VK_UP else -VOLUME_STEP)
        elif vk == VK_F or (vk == VK_RETURN and mods & ALT):
            self.toggle_fullscreen()
        elif vk == VK_ESCAPE and self.fullscreen:
            self.set_fullscreen(False)
        elif vk == VK_ESCAPE and self.mini:
            self.set_mini(False)
        elif vk == VK_M and ctrl:
            self.toggle_mini()
        elif vk == VK_M:
            self.toggle_mute()
        elif vk == VK_L and ctrl:
            self.toggle_list()
        elif vk == VK_N and ctrl:
            self.open_address_dialog()
        elif vk == VK_V and ctrl:
            self.paste_link()
        elif vk == VK_L:
            self.press_loop()
        elif vk == VK_O and ctrl and mods & SHIFT:
            self.open_folder_dialog()
        elif vk == VK_O and ctrl:
            self.open_files_dialog()
        elif vk == VK_S and ctrl:
            self.save_playlist()
        elif vk == VK_S:
            self.screenshot()
        elif vk == VK_I and not ctrl:
            self.start_dropper()
        elif vk == VK_HOME:
            self.seek_to(0.0, exact=True)
        elif vk == VK_PLAY_PAUSE:
            self.toggle()
        elif vk in (VK_N, VK_MEDIA_NEXT):
            self.next_file()
        elif vk in (VK_P, VK_MEDIA_PREV):
            self.prev_file()
        elif vk == VK_NEXT:
            self.next_chapter()
        elif vk == VK_PRIOR:
            self.prev_chapter()
        elif vk == VK_C:
            self.show_chapter_menu()
        elif vk == VK_V:
            self.next_subtitles()
        elif vk == VK_G:
            self.set_subtitle_delay(self.subs_delay - subtitles.DELAY_STEP_MS)
        elif vk == VK_H:
            self.set_subtitle_delay(self.subs_delay + subtitles.DELAY_STEP_MS)
        elif vk == VK_CLOSE:
            self.faster()
        elif vk == VK_OPEN:
            self.slower()
        elif vk in (VK_EQUALS, VK_BACK):
            self.set_speed(1.0)
        elif vk == VK_PERIOD:
            self.frame_step(1)
        elif vk == VK_COMMA:
            self.frame_step(-1)

    # ---- what the controls do ----
    def _call(self, f, *args) -> bool:
        """A session call; a failure (nothing loaded, the window closing) is not an error to show."""
        try:
            f(*args)
            return True
        except reelport.ReelportError:
            return False

    def toggle(self) -> None:
        if self.state == reelport.State.PLAYING:
            self._call(self.session.pause)
        else:
            self._call(self.session.play)

    def seek_to(self, seconds: float, exact: bool = True) -> None:
        if self.on_air:
            self.notice("Live radio: no seeking" if self.sound_only else "Live: no seeking")
            return
        if self.live is not None:
            seconds = min(max(seconds, self.live[0]), self.live[1])  # a live stream seeks in its window
        elif self.duration > 0:
            seconds = min(max(seconds, 0.0), self.duration)
        if self._call(self.session.seek, max(0.0, seconds), exact):
            self.position = seconds
            self.clock_at = time.monotonic()
            self.update_time()
            # paused, there's no tick to bring the time: read it once the seek has landed
            QTimer.singleShot(150, self.read_position)

    def seek_by(self, delta: float) -> None:
        now = time.monotonic()
        base = self.pending[0] if self.pending and now - self.pending[1] < 0.6 else self.now_position()
        target = min(max(base + delta, 0.0), self.duration or base + delta)
        if self.live is not None:
            target = min(max(base + delta, self.live[0]), self.live[1])
        self.pending = (target, now)
        self.seek_to(target)

    def scrub(self, seconds: float) -> None:
        if self.on_air:
            return
        now = time.monotonic()
        self.position = seconds
        self.clock_at = now
        self.update_time()
        if now - self.last_scrub >= SCRUB_MS / 1000:
            self.last_scrub = now
            self._call(self.session.seek, seconds, False)

    def read_position(self) -> None:
        try:
            self.position, d = self.session.times()
            self.duration = d or self.duration
        except reelport.ReelportError:
            return
        self.clock_at = time.monotonic()
        self.update_time()
        self.schedule_loop()

    def now_position(self) -> float:
        """The clock now: the last position reelport gave, run on at the speed while playing (its ticks are 250 ms
        apart), never past the end or more than a second past the last tick."""
        if self.state != reelport.State.PLAYING:
            return self.position
        ran = min(max(time.monotonic() - self.clock_at, 0.0), 1.0) * self.speed
        t = self.position + ran
        return min(t, self.duration) if self.duration > 0 else t

    def read_stream(self) -> None:
        """An HLS or DASH stream's variant in use and, live, its window (from reelport's stats)."""
        if not self.hls:
            return
        try:
            st = self.session.stats()
            h = st.get("hls") or st.get("dash") or {}
        except (reelport.ReelportError, AttributeError, TypeError, ValueError):
            return
        self.stream_label = str(h.get("variant_label") or "")
        a, b = h.get("window_start"), h.get("window_end")
        self.live = (float(a), float(b)) if h.get("live") and a is not None and b is not None and b > a else None

    def is_live(self) -> bool:
        """A live stream: radio, a live channel (MPEG-TS over HTTP or UDP), or a live HLS or DASH stream."""
        return bool(self.on_air) or self.live is not None

    def update_time(self) -> None:
        """The time line and the time; while playing, the label turns again the moment the next second starts. A live
        stream says "Live" where the length goes, and its line is its window (which slides)."""
        t = self.now_position()
        live = self.is_live()
        self.bar.seekbar.setEnabled(not self.on_air and not self.error)  # nothing plays: nothing to seek or speed up
        self.bar.speed.setEnabled((not live or self.speed != 1.0) and not self.error)
        if self.on_air:  # radio or a live channel: no length and no seeking (the line greyed, no handle)
            self.bar.seekbar.duration = 0.0
            self.bar.seekbar.set_times(0.0, 0.0)
            self.bar.set_time_text(f"{clock(t)} / Live")
        elif self.live is not None:
            self.bar.seekbar.set_times(t, self.live[1], self.live[0])
            self.bar.set_time_text(f"{clock(t)} / Live")
        else:
            self.bar.seekbar.set_times(t, self.duration)
            self.bar.set_time_text(f"{clock(t)} / {clock(self.duration)}")
        self.second.stop()
        if self.state == reelport.State.PLAYING and not self.done:
            left = (math.floor(t) + 1 - t) / max(self.speed, 0.01)
            self.second.start(max(1, int(left * 1000) + 2))

    def read_sound(self) -> None:
        try:
            self.volume, self.muted = self.session.volume, self.session.muted
        except reelport.ReelportError:
            pass
        self._show_sound()

    def _show_sound(self) -> None:
        v = 0.0 if self.muted else self.volume
        self.bar.volume_btn.icon = "mute" if self.muted or v == 0 else "volume0" if v < 0.34 else "volume1" if v < 0.67 else "volume2"
        self.bar.volume_btn.setToolTip("Unmute (M)" if self.muted else "Mute (M)")
        self.bar.volume_btn.update()
        self.bar.volume.set_value(self.volume, self.muted)

    def set_volume(self, v: float) -> None:
        self.volume = round(min(max(v, 0.0), 1.0), 2)
        self._call(setattr, self.session, "volume", self.volume)
        if self.muted:
            self.muted = False
            self._call(setattr, self.session, "muted", False)
        self._show_sound()
        self.save_sound()

    def change_volume(self, delta: float) -> None:
        self.activity()
        self.set_volume(self.volume + delta)

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        self._call(setattr, self.session, "muted", self.muted)
        self._show_sound()
        self.save_sound()

    def save_sound(self) -> None:
        """Kept for the next file (quickplay reads it before the first sound)."""
        self.settings.setValue("player/volume", round(self.volume * 100))
        self.settings.setValue("player/muted", int(self.muted))

    def set_fullscreen(self, on: bool) -> None:
        if on and self.mini:
            self.set_mini(False)
        if self.host is not None:
            self.host.set_fullscreen(on)
            return
        self._call(setattr, self.session, "fullscreen", on)
        if not self.native:  # no window events offscreen: say it ourselves
            self.fullscreen = on

    def toggle_fullscreen(self) -> None:
        self.set_fullscreen(not self.fullscreen)

    def convert(self) -> None:
        from .instance import open_in_window  # QtNetwork, loaded only when it's wanted
        if self.path is not None:
            open_in_window([str(self.path)], "convert")

    def edit(self) -> None:
        from .instance import open_in_window
        if self.path is not None:
            if self.state == reelport.State.PLAYING:
                self._call(self.session.pause)
            open_in_window([str(self.path)], "edit")

    def edit_sound(self) -> None:
        """This file's sound in the sound editor (which never writes to the file)."""
        from .instance import open_in_window
        if self.path is not None:
            if self.state == reelport.State.PLAYING:
                self._call(self.session.pause)
            open_in_window([str(self.path)], "sound")

    # ---- the notification area's controls (instance.ask from Latheport's main process) ----
    def status(self) -> dict:
        """What the notification area's menu shows while something plays."""
        return {"pid": os.getpid(), "file": str(self.path) if self.path is not None else "",
                "title": self.title or (self.path.stem if self.path is not None else ""),
                "playing": self.state == reelport.State.PLAYING, "paused": self.state == reelport.State.PAUSED,
                "has_next": self.playlist.next_index() is not None, "has_prev": self.playlist.prev_index() is not None}

    def remote(self, command: str) -> str:
        """One command from the notification area: "status" answers a JSON line; "toggle", "next", "prev", "show"
        and "close" act and answer "ok". "open FILE" comes from another launch where reelport has no window to hand
        files over to (quickplay._hand_over)."""
        if command.startswith("open ") and not self.done:
            path = command[5:]
            QTimer.singleShot(0, lambda: self.handed_over(path))  # answered first: the other launch waits for it
            QTimer.singleShot(0, self.bring_to_front)
            return "ok"
        if command == "status":
            import json
            return json.dumps(self.status())
        acts = {"toggle": self.toggle, "next": self.next_file, "prev": self.prev_file, "show": self.bring_to_front,
                "close": self.close_window}
        if command not in acts or self.done:
            return "no"
        acts[command]()
        return "ok"

    def bring_to_front(self) -> None:
        """The tray asked (it allowed this process the foreground first): the player's window comes up."""
        if self.host is not None:
            if self.host.isMinimized():
                self.host.showNormal()
            self.host.raise_()
            self.host.activateWindow()
            return
        if self.native:
            if user32.IsIconic(self.video):
                user32.ShowWindow(wintypes.HWND(self.video), 9)  # SW_RESTORE
            user32.SetForegroundWindow(self.video)

    def close_window(self) -> None:
        """Stop from the tray: the window closes as its own close button would close it (where a long file was left
        is kept)."""
        if self.host is not None:
            self.host.close()
        elif self.native:
            user32.PostMessageW(wintypes.HWND(self.video), 0x0010, 0, 0)  # WM_CLOSE
        else:
            self.finish()

    def serve_remote(self) -> None:
        """Start answering the notification area. QtNetwork loads here, after the first picture and the controls."""
        from .instance import player_server
        self.remote_server = player_server(self.remote)


# ---------------------------------------------------------------- the program

def start_app() -> QApplication:
    textsize.follow()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Latheport")
    app.setStyle("Fusion")
    app.setQuitOnLastWindowClosed(False)  # the windows here are tools over reelport's: quit when it closes
    theme.apply_theme(app)
    app.styleHints().colorSchemeChanged.connect(lambda _: _restyle(app))
    return app


def _restyle(app: QApplication) -> None:
    theme.apply_theme(app)
    for w in app.topLevelWidgets():
        w.update()
        for c in w.findChildren(QWidget):
            c.update()


def main(start: quickplay.Start | None = None, path: str = "", paths: list[str] | None = None) -> int:
    """The player: started by gui_entry.py (start: reelport is already playing the first file) or from the
    command line (`latheport play FILE...`: files, folders and playlists, `paths`). Returns the exit code."""
    if start is None and paths:
        start = quickplay.start_list(paths) or quickplay.Start(os.path.abspath(paths[0]), error="There's no video or "
                                                                "music file in what was opened.")
    if start is None:
        start = quickplay.start(path) or quickplay.Start(os.path.abspath(path), error="Latheport plays video and "
                                                         "music files; this one isn't either.")
    if start.handed_over:
        return 0
    app = start_app()
    session = None
    error = start.error
    if start.handle:
        try:
            session = reelport.Player.adopt(start.handle)
        except reelport.ReelportError as exc:
            error = str(exc)
    if session is None:  # nothing playing: an empty window of reelport's, to say why in
        session = reelport.Player(None, accept_handover=True, host_input=True, host_frames=playerwindow.wanted())
    session.mark("Qt attached")
    host = playerwindow.VideoWindow(session) if playerwindow.wanted() and not session.window else None
    if host is not None:
        host.show()
    player = Player(session, start.path, error=error, items=start.items, resumed=start.resumed,
                    credentials=getattr(start, "credentials", None), host=host)
    player.closed.connect(app.quit)
    QTimer.singleShot(0, player.serve_remote)  # the notification area's controls, once the first frame is up
    code = app.exec()
    player.unhook()
    session.on_event(None)
    session.close()
    return code
