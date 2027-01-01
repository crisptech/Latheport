"""The video editor's window: the files on the left, the picture in the middle, the chosen clip's settings on the right and the
timeline below. The project is one value (sequence.Project); every change goes through `step`, which keeps the old one for
Undo, and the picture, the sound and the timeline always show the newest."""

from __future__ import annotations

import contextlib
import gc
import math
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import (
    QMimeData,
    QSignalBlocker,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QGuiApplication,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPixmap,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import ask, paths, resets, reveal, textsize, theme
from ..chrome import CaptionButtons, Dialog, Frameless
from ..photo.newbox import pair
from ..photo.panels import AskGrid
from ..sound import bars, model, presets
from ..sound import session as ses
from ..sound.levels import LevelsPanel
from ..sound.play import CHUNK, Playback
from ..sound.rackpanel import START, RackPanel
from . import (
    captions,
    edits,
    files,
    finding,
    grade,
    icons,
    media,
    picture,
    proxies,
    sending,
    titles,
)
from . import sequence as seq
from .inspector import Inspector
from .scopes import ScopesPanel
from .sound import Sounds, two
from .timeline import HEAD, SEQUENCES, TOOLS, Timeline, timecode
from .viewer import Renderer, Thumbs, Viewer

_OPEN: list[VideoWindow] = []
_CLIPBOARD: list[tuple[str, int, seq.Clip]] = []  # (kind of track, which of them, clip), counted from the first
FOLDER_KEY = "video/export_folder"  # whether a finished export's folder opens
MERGE_S = 1.5  # changes of one thing within this time are one step
STEPS = 300
AUTOSAVE_MS = 20000
CHANGES = (("dissolve", "Dissolve", 0), ("black", "Through black", 0), ("white", "Through white", 0), ("wipe", "Wipe", 0), ("push", "Push", 0), ("slide", "Slide over", 0),
           ("circle", "Circle", 0), ("clock", "Clock", 0), ("doors", "Doors", 0))
RATES = [("23.976", Fraction(24000, 1001)), ("24", Fraction(24)), ("25", Fraction(25)), ("29.97", Fraction(30000, 1001)), ("30", Fraction(30)), ("50", Fraction(50)),
         ("59.94", Fraction(60000, 1001)), ("60", Fraction(60)), ("120", Fraction(120))]
SIZES = [("Full HD, 1920 x 1080", 1920, 1080), ("4K, 3840 x 2160", 3840, 2160), ("HD, 1280 x 720", 1280, 720), ("Upright, 1080 x 1920", 1080, 1920),
         ("Square, 1080 x 1080", 1080, 1080), ("Portrait, 1080 x 1350", 1080, 1350), ("Wide screen, 2560 x 1080", 2560, 1080)]
PROJECTS = "Video projects (*.lpvideo)"
EXCHANGE = "Timelines (*.edl *.otio *.xml)"


class Job(QThread):
    """Work off the window's thread: work(progress) gives what `done` gets. `stopping` is how it hears it isn't wanted."""
    progress = Signal(float)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[Job], Any]) -> None:
        super().__init__()
        self.work = work
        self.stopping = False

    def run(self) -> None:
        try:
            self.done.emit(self.work(self))
        except MemoryError:
            self.failed.emit("There isn't enough memory for that")
        except Exception as e:  # noqa: BLE001 - every failure is shown in the window
            self.failed.emit(str(e) or type(e).__name__)


class Media(QListWidget):
    """The project's files and sequences. They are dragged to the timeline."""
    opened = Signal(object)  # a path, or a sequence's id

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("media")
        self.setAccessibleName("Files")
        self.setIconSize(QSize(72, 41))
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragOnly)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.ElideMiddle)
        self.itemDoubleClicked.connect(lambda i: self.opened.emit(i.data(Qt.UserRole)))

    def hint(self) -> str:
        return "" if self.count() else "Add videos, sounds and pictures, or drop them here"

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if self.hint():
            p = QPainter(self.viewport())
            p.setPen(QColor(theme.THEME["muted"]))
            p.drawText(self.viewport().rect().adjusted(14, 14, -14, -14), Qt.AlignCenter | Qt.TextWordWrap, self.hint())

    def mimeData(self, items) -> QMimeData:
        m = QMimeData()
        what = [i.data(Qt.UserRole) for i in items]
        m.setUrls([QUrl.fromLocalFile(w) for w in what if isinstance(w, str)])
        if len(what) == 1 and isinstance(what[0], int):
            m.setData(SEQUENCES, str(what[0]).encode())
        return m


class Clock:
    """Playing without sound: at another speed, or with no sound output."""

    def __init__(self, start: int, rate: Fraction, speed: float) -> None:
        self.start, self.rate, self.speed, self.t = start, float(rate), speed, time.perf_counter()

    def frame(self) -> int:
        return math.floor(self.start + (time.perf_counter() - self.t) * self.rate * self.speed)


class VideoWindow(Frameless, QWidget):
    _sounded = Signal()  # from a thread: more of the sound is there
    _copied = Signal(str, float)  # from a thread: how far a smaller copy is

    def __init__(self, path: str | None = None) -> None:
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Video editor - Latheport")
        self.resize(1440, 900)
        self.setMinimumSize(980, 620)
        self.setAcceptDrops(True)
        self.scratch = Path(tempfile.mkdtemp(prefix="latheport-video-"))
        first = seq.new_sequence()
        self.project = seq.Project((first,), first.id)
        self.saved = self.project
        self.path: Path | None = None
        self.facts: dict[str, media.About | None] = {}  # what each file is (None: it can't be read)
        self._undo: list[tuple[str, seq.Project]] = []  # (what was done, the project before it)
        self._redo: list[tuple[str, seq.Project]] = []
        self._same: tuple[str, float] = ("", 0.0)
        self.head = 0
        self.sounds = Sounds(self.scratch, self._sounded.emit)
        self.heard = ses.State()  # the sequence's sound as far as it is there
        self.playback = Playback()
        self.mixer: ses.Mixer | None = None
        self.silent: Clock | None = None
        self._jobs: list[Job] = []
        self._gone = False
        self._note = ""
        self.grid, self._there, self._picking, self._framed = False, [], False, ()
        self.settings: Any = None  # where the last export's settings are kept; None: Latheport's settings
        self._rack_tall = 0  # what it took from the picture
        self._racked: tuple = ()  # the track and the rack its panel shows
        self._sampling, self._show_range = "key", False
        self.actions_: dict[str, tuple[QAction, str]] = {}
        self.thumbs = Thumbs()
        self.proxies = proxies.Proxies(self._copied.emit)
        self._copied.connect(self._copy_came)
        self._sounded.connect(self._more_sound)
        self._build()
        self.renderer = Renderer(int(self.viewer.winId()) if self.viewer.native else 0, self.proxies.swap)
        self.renderer.drawn.connect(self._drawn)
        self.renderer.scoped.connect(self.scopes.set_picture)
        self.renderer.failed.connect(lambda p: self.say(f"{Path(p).name} can't be shown."))
        self.renderer.died.connect(lambda why: self.say(f"There is no picture: {why}"))
        self._tick = QTimer(self, interval=30)
        self._tick.timeout.connect(self._follow)
        self._auto = QTimer(self, interval=AUTOSAVE_MS, singleShot=True)
        self._auto.timeout.connect(self.autosave)
        self.frameless(self.header, self.caption)
        self.set_dark(theme.is_dark())
        _OPEN.append(self)
        self.destroyed.connect(lambda *_: _OPEN.remove(self) if self in _OPEN else None)
        if QGuiApplication.instance() is not None:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_theme)
        self._changed()
        self.timeline.whole()
        if path:
            self.open(path)

    @property
    def sequence(self) -> seq.Sequence:
        return self.project.sequence

    # ---------------------------------------------------------------- the window's parts

    def _button(self, row, text: str, tip: str, slot: Callable, check: bool = False) -> QToolButton:
        b = QToolButton()
        b.setObjectName("tool")
        b.setText(text)
        b.setToolTip(tip)
        b.setAccessibleName(tip.split(" (")[0].split(".")[0])
        b.setCheckable(check)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(lambda _=False: slot())
        row.addWidget(b)
        return b

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.header = QWidget()
        self.header.setObjectName("header")
        self.header.setAttribute(Qt.WA_StyledBackground)
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(10, 6, 6, 4)
        bar.setSpacing(2)
        for title, rows in self._menus():
            b = QToolButton()
            b.setObjectName("tool")
            b.setText(title)
            b.setFocusPolicy(Qt.NoFocus)
            b.setPopupMode(QToolButton.InstantPopup)
            menu = QMenu(b)
            self._fill(menu, rows)
            menu.aboutToShow.connect(self._enable)
            b.setMenu(menu)
            bar.addWidget(b)
        self.title = QLabel("")
        self.title.setObjectName("title")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title.setAlignment(Qt.AlignCenter)
        bar.addWidget(self.title, 1)
        self.export_button = self._button(bar, "Export…", "Make a video file of it (Ctrl+M)", self.ask_export)
        self.caption = CaptionButtons(theme.THEME)
        self.caption.closing.connect(self.close)
        bar.addWidget(self.caption)
        root.addWidget(self.header)

        left = QWidget()
        left.setObjectName("left")
        left.setAttribute(Qt.WA_StyledBackground)
        col = QVBoxLayout(left)
        col.setContentsMargins(10, 8, 8, 8)
        col.setSpacing(6)
        add = QPushButton("Add files…")
        add.setToolTip("Videos, sounds and pictures (Ctrl+I). Or drop them here or on the timeline")
        add.setFocusPolicy(Qt.NoFocus)
        add.clicked.connect(self.choose_files)
        col.addWidget(add)
        self.media = Media()
        self.media.opened.connect(self._use)
        self.media.setContextMenuPolicy(Qt.CustomContextMenu)
        self.media.customContextMenuRequested.connect(self._media_menu)
        col.addWidget(self.media, 1)

        middle = QWidget()
        col = QVBoxLayout(middle)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.viewer = Viewer()
        self.viewer.size_of = self.size_of
        self.viewer.chosen.connect(self._choose_on_picture)
        self.viewer.adjusted.connect(self._by_hand)
        self.viewer.sampled.connect(self._sampled)
        self.viewer.resized.connect(self._resized)
        self.viewer.opened.connect(self._open_clip)
        alone = QWidget()  # Qt gives everything beside a widget with a window of its own one too, and from there the top bar,
        whole = QVBoxLayout(alone)  # which Windows then can't drag the window by (tests/test_video_moving.py)
        whole.setContentsMargins(0, 0, 0, 0)
        whole.addWidget(self.viewer)
        col.addWidget(alone, 1)
        row = QHBoxLayout()
        row.setContentsMargins(10, 5, 10, 5)
        row.setSpacing(2)
        self.time = QLabel("")
        self.time.setObjectName("time")
        self.time.setMinimumWidth(96)
        row.addWidget(self.time)
        row.addStretch(1)
        for name, tip, slot in (("start", "To the start (Home)", lambda: self.go(0)), ("back", "One frame back (Left)", lambda: self.go(self.head - 1)),
                                ("play", "Play or stop (Space)", self.play), ("on", "One frame on (Right)", lambda: self.go(self.head + 1)),
                                ("end", "To the end (End)", lambda: self.go(self.sequence.end))):
            b = self._button(row, "", tip, slot)
            b.drawing = name
            if name == "play":
                self.play_button = b
        row.addStretch(1)
        self.length = QLabel("")
        self.length.setObjectName("time")
        self.length.setMinimumWidth(96)
        self.length.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.length)
        col.addLayout(row)

        right = QWidget()
        right.setObjectName("sidebar")
        right.setAttribute(Qt.WA_StyledBackground)
        col = QVBoxLayout(right)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self.scopes = ScopesPanel()
        self.scopes.setFixedHeight(210)
        self.scopes.hide()
        col.addWidget(self.scopes)
        self.inspector = Inspector()
        self.inspector.asked.connect(self._ask_clips)
        self.inspector.track_asked.connect(self._ask_track)
        self.inspector.rack_asked.connect(self.toggle_rack)
        self.inspector.speed_asked.connect(self.set_speed)
        self.inspector.sample.connect(self._sample)
        self.inspector.look_asked.connect(self.choose_look)
        self.inspector.range_shown.connect(self._range_shown)
        self.inspector.job.connect(self._job_for)
        self.inspector.jumped.connect(self.go)
        col.addWidget(self.inspector, 1)

        self.top = QSplitter(Qt.Horizontal)
        self.top.setChildrenCollapsible(False)
        for w, low in ((left, 170), (middle, 380), (right, 270)):
            w.setMinimumWidth(low)
            self.top.addWidget(w)
        self.top.setStretchFactor(1, 1)
        self.top.setSizes([210, 880, 330])

        below = QWidget()
        col = QVBoxLayout(below)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(10, 4, 10, 4)
        row.setSpacing(2)
        self.tools: dict[str, QToolButton] = {}
        for name, (words, key, tip) in TOOLS.items():
            b = self._button(row, words, f"<b>{words}</b> ({key})<br>{tip}", lambda n=name: self.use_tool(n), True)
            b.setAccessibleName(words)
            b.setAutoExclusive(True)
            b.setText("")
            b.drawing = f"tool {name}"
            self.tools[name] = b
            QShortcut(QKeySequence(key), self, lambda n=name: self.use_tool(n))
        self.tools["select"].setChecked(True)
        row.addSpacing(8)
        self.snap_button = self._button(row, "", "Cuts, markers and the play head pull what is dragged (S)", self.toggle_snap, True)
        self.snap_button.setChecked(True)
        self.snap_button.setAutoExclusive(False)
        self.snap_button.drawing = "snap"
        row.addSpacing(10)
        self.tabs = QTabBar()
        self.tabs.setObjectName("sequences")
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setFocusPolicy(Qt.NoFocus)
        self.tabs.setAccessibleName("Sequences")
        self.tabs.currentChanged.connect(self._tab)
        row.addWidget(self.tabs)
        row.addStretch(1)
        self._button(row, "−", "Zoom out (-)", lambda: self.timeline.zoom(1 / 1.5))
        self._button(row, "+", "Zoom in (+)", lambda: self.timeline.zoom(1.5))
        self._button(row, "Whole", "See all of it (0)", lambda: self.timeline.whole())
        col.addLayout(row)
        self.timeline = Timeline()
        self.timeline.thumb = self._thumb
        self.timeline.waves = self._wave
        self.timeline.edit.connect(lambda words, how: self.step(words, how))
        self.timeline.moved.connect(self.go)
        self.timeline.peek.connect(self._peek)
        self.timeline.picked.connect(self._picked)
        self.timeline.asked.connect(self._menu_for)
        self.timeline.opened.connect(self._open_clip)
        self.timeline.dropped.connect(self._dropped)
        self.timeline.said.connect(self.tell)
        self.thumbs.came.connect(self._thumbs_came)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        lay = QVBoxLayout()
        lay.setSpacing(0)
        lay.addWidget(self.timeline, 1)
        self.along = bars.Along()
        self.along.slid.connect(self.timeline.look)
        self.timeline.looked.connect(lambda: self.along.show_view(*self.timeline.view()))
        under = QHBoxLayout()
        under.addSpacing(HEAD)
        under.addWidget(self.along)
        lay.addLayout(under)
        row.addLayout(lay, 1)
        self.levels = LevelsPanel()
        self.levels.hide()
        self.levels.measure.connect(self.measure)
        row.addWidget(self.levels)
        col.addLayout(row, 1)
        self.rack_panel = RackPanel()
        self.rack_panel.apply_button.hide()
        self.rack_panel.hide()
        self.rack_panel.changed.connect(self._rack_changed)
        col.addWidget(self.rack_panel)

        self.split = QSplitter(Qt.Vertical)
        self.split.setChildrenCollapsible(False)
        self.split.addWidget(self.top)
        self.split.addWidget(below)
        self.split.setStretchFactor(0, 1)
        self.split.setSizes([540, 320])
        root.addWidget(self.split, 1)

        foot = QWidget()
        foot.setObjectName("foot")
        foot.setAttribute(Qt.WA_StyledBackground)
        bar = QHBoxLayout(foot)
        bar.setContentsMargins(14, 2, 8, 2)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.status.setMinimumHeight(24)
        bar.addWidget(self.status, 1)
        self.stop_button = self._button(bar, "Stop", "Stop making the file", self.stop_jobs)
        self.stop_button.hide()
        root.addWidget(foot)
        for keys, slot in (("Space", self.play), ("K", self.stop), ("L", lambda: self.shuttle(1)), ("J", lambda: self.shuttle(-1)),
                           ("Left", lambda: self.go(self.head - 1)), ("Right", lambda: self.go(self.head + 1)),
                           ("Shift+Left", lambda: self.go(self.head - self._second())), ("Shift+Right", lambda: self.go(self.head + self._second())),
                           ("Up", lambda: self.next_cut(-1)), ("Down", lambda: self.next_cut(1)), ("Home", lambda: self.go(0)), ("End", lambda: self.go(self.sequence.end)),
                           ("+", lambda: self.timeline.zoom(1.5)), ("=", lambda: self.timeline.zoom(1.5)), ("-", lambda: self.timeline.zoom(1 / 1.5)),
                           *((str(k + 1), lambda k=k: self.switch(k)) for k in range(9)), ("0", self.timeline.whole), ("S", self.toggle_snap), ("Esc", self._escape), ("Ctrl+Shift+Z", self.redo)):
            QShortcut(QKeySequence(keys), self, slot)

    def _menus(self) -> tuple:
        """(title, rows) of each menu. A row: (words, keys, what it does, what it needs) or None for a line, or (words, rows)
        for a menu in the menu. needs: "" nothing, "c" chosen clips, "o" one chosen clip, "t" something on the timeline."""
        changes = [(words, "Ctrl+D" if k == "dissolve" else "", lambda k=k, a=a: self.add_change(k, a), "t") for k, words, a in CHANGES]
        return (
            ("File", [("New", "Ctrl+N", lambda: open_video(), ""), ("Open…", "Ctrl+O", self.choose_project, ""), ("Open what wasn't saved…", "", self.recover, ""), None,
                      ("Add files…", "Ctrl+I", self.choose_files, ""), ("Open a timeline from another editor…", "", self.choose_exchange, ""), None,
                      ("Save", "Ctrl+S", self.save_again, ""), ("Save as…", "Ctrl+Shift+S", self.choose_save, ""),
                      ("Save the timeline for another editor…", "", self.choose_exchange_out, "t"), None,
                      ("Export…", "Ctrl+M", self.ask_export, "t"), ("Save this picture…", "", self.choose_still, "t"), ("Save the captions…", "", self.choose_captions_out, "t"), None, ("Close", "Ctrl+W", self.close, "")]),
            ("Edit", [("Undo", "Ctrl+Z", self.undo, "u"), ("Redo", "Ctrl+Y", self.redo, "r"), None, ("Cut", "Ctrl+X", lambda: (self.copy(), self.delete()), "c"),
                      ("Copy", "Ctrl+C", self.copy, "c"), ("Paste", "Ctrl+V", self.paste, "v"), ("Paste and make room", "Ctrl+Shift+V", lambda: self.paste(True), "v"),
                      ("Paste the settings only", "Ctrl+Alt+V", self.paste_settings, "cv"), None, ("Delete", "Del", self.delete, "c"),
                      ("Delete and close the gap", "Shift+Del", lambda: self.delete(True), "c"), ("Close the gap here", "", self.close_gap, "t"), None,
                      ("Choose all", "Ctrl+A", self.choose_all, "t"), ("Choose everything from here on", "A", self.choose_after, "t")]),
            ("Clip", [("Cut at the play head", "Ctrl+K", self.cut, "t"), ("Cut on every track", "Ctrl+Shift+K", lambda: self.cut(True), "t"),
                      ("Start it here", "Q", lambda: self.trim_to_head(True), "t"), ("End it here", "W", lambda: self.trim_to_head(False), "t"), None,
                      ("Transition", changes),
                      ("Cut by itself", [("Cut where the scene changes", "", self.cut_scenes, "c"), ("Cut out the silences…", "", self.cut_silences, "c")]),
                      ("Steady and follow", [("Hold the picture still", "", lambda: self._job_for("steady"), "c"), ("Keep something in the frame…", "", self.ask_framing, "c"),
                                             ("Mask: follow what is under it", "", lambda: self._job_for("follow"), "c")]),
                      ("Size in the frame", [("Fit into the frame", "", lambda: self.fit(False), "c"), ("Fill the frame", "", lambda: self.fit(True), "c")]),
                      ("Group", [("Join as a group", "Ctrl+G", lambda: self.group(True), "c"), ("Take the group apart", "Ctrl+Shift+G", lambda: self.group(False), "c"), None,
                                 ("Make a sequence of them", "", self.nest, "c")]), None,
                      ("On or off", "Shift+E", self.toggle_clips, "c"), ("Edit its sound…", "", self.edit_sound, "c"), ("Reset everything", "", self.reset_clips, "c")]),
            ("Insert", [*((f"{n}", "Ctrl+T" if n == "Title" else "", lambda n=n: self.add_title(n), "") for n in titles.LOOKS), None,
                        ("Plain colour", "", self.add_colour, ""), ("Adjustment over everything below", "", self.add_adjustment, ""), None,
                        ("Captions from a file…", "", self.choose_captions, ""), ("Captions from what is said…", "", self.ask_speech, "t"), None,
                        ("Marker", "M", self.mark, "")]),
            ("Sequence", [("Size and rate…", "", self.ask_sequence, ""), ("New sequence", "", self.new_sequence, ""), None,
                          ("Add a video track", "", lambda: self.step("Add a track", lambda s: seq.add_track(s, seq.VIDEO)), ""),
                          ("Add a sound track", "", lambda: self.step("Add a track", lambda s: seq.add_track(s, seq.SOUND)), ""),
                          ("Remove this track", "", lambda: self.step("Remove a track", lambda s: seq.remove_track(s, self.timeline.track)), ""), None,
                          ("In here", "I", lambda: self.set_mark(0), "t"), ("Out here", "O", lambda: self.set_mark(1), "t"), ("Clear in and out", "Alt+X", self.clear_marks, "")]),
            ("View", [("Every camera at once", "Ctrl+Shift+M", self.toggle_grid, ""), ("Smaller copies for heavy files", "", self.toggle_proxies, ""), None, ("Scopes", "Ctrl+Shift+W", self.toggle_scopes, ""), ("Sound levels", "Ctrl+L", self.toggle_levels, "")]),
        )

    def _fill(self, menu: QMenu, rows: list) -> None:
        for row in rows:
            if row is None:
                menu.addSeparator()
            elif len(row) == 2:
                self._fill(menu.addMenu(row[0]), row[1])
            else:
                words, keys, slot, needs = row
                a = menu.addAction(words)
                a.triggered.connect(lambda _=False, slot=slot: slot())
                if keys:
                    a.setShortcut(QKeySequence(keys))
                    self.addAction(a)  # the keys work while the menu is shut
                self.actions_[words] = (a, needs)

    def _enable(self) -> None:
        n = len(self.timeline.chosen)
        ok = {"": True, "c": n > 0, "o": n == 1, "t": self.sequence.end > 0, "u": bool(self._undo), "r": bool(self._redo), "v": bool(_CLIPBOARD), "cv": n > 0 and bool(_CLIPBOARD)}
        for words, (a, needs) in self.actions_.items():
            a.setEnabled(ok[needs])
            if words in ("Undo", "Redo"):
                steps = self._undo if words == "Undo" else self._redo
                a.setText(f"{words} {steps[-1][0][0].lower()}{steps[-1][0][1:]}" if steps else words)
        # shortcuts of actions that can't be done now must still reach `step`, which says why
        QTimer.singleShot(0, lambda: [a.setEnabled(True) for a, _ in self.actions_.values()] if not self._gone else None)

    def set_dark(self, dark: bool) -> None:
        t = theme.palette(dark)
        theme.THEME.update(t)
        self._dark = dark
        self.setStyleSheet(
            f"VideoWindow, QWidget#header {{ background: {t['bg']}; }}"
            f" QWidget#left {{ background: {t['bg']}; border-right: 1px solid {t['border']}; }}"
            f" QWidget#sidebar {{ background: {t['bg']}; border-left: 1px solid {t['border']}; }}"
            f" QWidget#sidebar QWidget {{ font-size: 9pt; }} QScrollArea#inspector, QWidget#inspectorBody {{ background: {t['bg']}; border: none; }}"
            f" QWidget#sidebar QLabel, QWidget#sidebar QSlider, QWidget#sidebar QCheckBox {{ background: transparent; }}"
            f" QWidget#foot {{ background: {t['bg']}; border-top: 1px solid {t['border']}; }}"
            f" QListWidget#media {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; outline: none; font-size: 9pt; }}"
            f" QListWidget#media::item {{ padding: 4px; }} QListWidget#media::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}"
            f" QDoubleSpinBox, QSpinBox {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 6px; padding: 2px 5px; }}"
            f" QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {t['accent']}; }}"
            " QAbstractSpinBox#plain::up-button, QAbstractSpinBox#plain::down-button { width: 0; border: none; }"
            " QDialog QAbstractSpinBox { min-height: 20px; }"
            f" QPlainTextEdit {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; padding: 4px; }}"
            " QComboBox { min-height: 24px; padding: 0 8px; } QAbstractSpinBox QLineEdit, QComboBox QLineEdit { padding: 0; border: none; background: transparent; }"
            f" QSplitter::handle {{ background: {t['border']}; }} QSplitter::handle:horizontal {{ width: 1px; }} QSplitter::handle:vertical {{ height: 1px; }}"
            f" QLabel#sideTitle {{ font-weight: 600; font-size: 9.5pt; }} QLabel#muted {{ color: {t['muted']}; }}"
            f" QLabel#time {{ font-size: 10pt; font-weight: 600; background: transparent; }}"
            f" QToolButton#section {{ color: {t['text']}; font-weight: 600; border: none; background: transparent; padding: 3px 0; text-align: left; }}"
            f" QToolButton#quiet {{ color: {t['muted']}; border: none; background: transparent; }} QToolButton#quiet:hover {{ color: {t['text']}; }}"
            " QToolButton#key { border: none; background: transparent; }"
            f" QToolButton#tool {{ font-size: 9.5pt; color: {t['text']}; padding: 3px 7px; border-radius: 6px; }}"
            f" QToolButton#tool:hover {{ background: {t['accent_soft']}; }} QToolButton#tool:pressed {{ color: {t['accent']}; background: {t['accent_soft']}; }}"
            f" QToolButton#tool:checked {{ background: {t['accent_soft']}; border: 1px solid {t['accent']}; }}"
            f" QToolButton#tool:disabled {{ color: {t['muted']}; }}"
            " QToolButton#tool::menu-indicator { image: none; width: 0; }"
            f" QTabBar#sequences::tab {{ background: transparent; color: {t['muted']}; padding: 4px 10px; border: none; border-bottom: 2px solid transparent; font-size: 9pt; }}"
            f" QTabBar#sequences::tab:selected {{ color: {t['text']}; border-bottom-color: {t['accent']}; }}"
            f" QLabel#title {{ font-size: 9.5pt; font-weight: 600; background: transparent; }}"
            f" QLabel#status {{ font-size: 9pt; font-weight: 400; color: {t['muted']}; background: transparent; }}"
            + bars.along_style(t) + self.levels.style_for(t) + self.scopes.style_for(t) + self.rack_panel.style_for(t))
        self._draw_buttons()
        for w in (self.timeline, self.caption, self.levels.bars):
            w.update()
        self._resized()

    def _draw_buttons(self) -> None:
        t = theme.THEME
        for b in self.findChildren(QToolButton):
            if name := getattr(b, "drawing", ""):
                b.setIconSize(QSize(18, 18))
                b.setIcon(icons.icon(name, t["text"], dim=t["muted"]))

    def _follow_theme(self, *_args) -> None:
        self.set_dark(theme.is_dark())

    # ---------------------------------------------------------------- saying things

    def say(self, text: str) -> None:
        """Something to know, until the next change."""
        self._note = text
        self.status.setText(text)

    def tell(self, text: str) -> None:
        """What the hand is doing."""
        self.status.setText(text or self._note)

    # ---------------------------------------------------------------- changes

    def step(self, words: str, how: Callable[[seq.Sequence], seq.Sequence], same: str = "") -> bool:
        """Changes the sequence on show; whether anything changed. Steps in a row with one `same` are one for Undo."""
        try:
            new = how(self.sequence)
        except seq.CantDo as e:
            self.say(str(e))
            return False
        return self.step_project(words, self.project.with_sequence(new), same)

    def step_project(self, words: str, p: seq.Project, same: str = "") -> bool:
        if p == self.project:
            return False
        now = time.perf_counter()
        if not (same and self._same[0] == same and now - self._same[1] < MERGE_S and self._undo):
            self._undo.append((words, self.project))
            del self._undo[:-STEPS]
        self._same = (same, now)
        self._redo.clear()
        self.project = p
        self._note = ""
        self._changed()
        if not self._auto.isActive():
            self._auto.start()
        return True

    def apart(self) -> None:
        """The next change is a step of its own."""
        self._same = ("", 0.0)

    def undo(self) -> None:
        self._back(self._undo, self._redo)

    def redo(self) -> None:
        self._back(self._redo, self._undo)

    def _back(self, take: list, give: list) -> None:
        self.timeline.cancel()
        if not take:
            return
        words, p = take.pop()
        give.append((words, self.project))
        self.project = p
        self._same = ("", 0.0)
        self._changed()
        self._auto.start()

    def _changed(self) -> None:
        """After any change of the project: everything shows the new one."""
        s = self.sequence
        self.timeline.show_sequence(s)
        self.viewer.sequence = s
        self.heard, _ = self.sounds.state(self.project, s)
        self.levels.still((self.project, None, ()))
        self.timeline.follow(self.head, False)
        self._show()
        self._picked()
        self._lists()
        name = self.path.stem if self.path else "New project"
        dirty = self.project != self.saved
        self.title.setText(name + (" •" if dirty else ""))
        self.setWindowTitle(f"{'*' if dirty else ''}{name} - Video editor - Latheport")
        self.length.setText(timecode(s.end, s.rate))
        self.status.setText(self._note)

    def _lists(self) -> None:
        """The files and the sequences, where they changed."""
        p = self.project
        want: list = [*(s.id for s in p.sequences if len(p.sequences) > 1), *p.files]
        if want != [self.media.item(i).data(Qt.UserRole) for i in range(self.media.count())]:
            self.media.clear()
            for w in want:
                i = QListWidgetItem()
                i.setData(Qt.UserRole, w)
                self.media.addItem(i)
        for i in range(self.media.count()):
            self._dress(self.media.item(i))
        with QSignalBlocker(self.tabs):
            while self.tabs.count() > len(p.sequences):
                self.tabs.removeTab(self.tabs.count() - 1)
            for k, s in enumerate(p.sequences):
                if k >= self.tabs.count():
                    self.tabs.addTab("")
                self.tabs.setTabText(k, s.name)
                self.tabs.setTabData(k, s.id)
                if s.id == self.sequence.id:
                    self.tabs.setCurrentIndex(k)
        self.tabs.setVisible(len(p.sequences) > 1)

    def _dress(self, i: QListWidgetItem) -> None:
        w = i.data(Qt.UserRole)
        if isinstance(w, int):
            s = self.project.find(w)
            i.setText(f"{s.name}\n{timecode(s.end, s.rate)}")
            return
        a = self.facts.get(w)
        said = "can't be read" if w in self.facts and a is None else "" if a is None else (
            f"{a.width} x {a.height}" if a.kind == seq.STILL else "  ".join(x for x in (f"{int(a.seconds // 60)}:{a.seconds % 60:04.1f}", f"{a.height}p" if a.width else "sound") if x))
        i.setText(f"{Path(w).name}\n{said}")
        i.setToolTip(w)
        if a and a.width:
            pm = self.thumbs.get(seq.Clip(0, 1, a.kind, w, id=0), min(1.0, a.seconds / 2), (16, 9))
            if pm is not None and i.icon().isNull():
                i.setIcon(QIcon(pm))
        elif w in self.facts and i.icon().isNull():  # read, and it has none (before that, its picture may still come)
            blank = QPixmap(72, 41)
            blank.fill(Qt.transparent)
            i.setIcon(QIcon(blank))

    # ---------------------------------------------------------------- the picture

    def size_of(self, c: seq.Clip) -> tuple[float, float]:
        """How large a clip's picture is."""
        s = self.sequence
        if c.kind in (seq.FILE, seq.STILL):
            a = self.facts.get(c.source)
            if a and a.width:
                return float(a.width), float(a.height)
        elif c.kind == seq.SEQUENCE and (inner := self.project.find(int(c.source))):
            return float(inner.width), float(inner.height)
        return float(s.width), float(s.height)

    def _show(self) -> None:
        self.viewer.frame = self.head
        p, s = self._seen()
        self.viewer.sampling = self._picking or bool(self.grid and self._there)
        if not self.playing:
            self.renderer.show(p, s, max(0, self.head - (self.head == s.end)), self._round_camera() if s is not self.sequence and self.grid else self.viewer.lines())
        else:
            self._framed = self._round_camera()
            self.renderer.show(p, s, self.head, self._framed)
        self.time.setText(timecode(self.head, self.sequence.rate))

    def _round_camera(self) -> tuple:
        """With every camera on show: a frame around the one that is on."""
        if not self.grid or not self._there:
            return ()
        s = self.sequence
        c = next((c for t in reversed(s.tracks) if t.kind == seq.VIDEO and not t.hidden and (c := t.at(self.head)) and c.get("camera")), None)
        k = next((k for k, t in enumerate(self._there) if c is not None and t.id == c.get("camera")), None)
        if k is None:
            return ()
        n = math.ceil(math.sqrt(len(self._there)))
        w, h, wide = s.width / n, s.height / n, s.height / 180
        x, y = k % n * w + wide, k // n * h + wide
        a, b, c_, d = (x, y), (x + w - 2 * wide, y), (x + w - 2 * wide, y + h - 2 * wide), (x, y + h - 2 * wide)
        ink = theme.THEME["accent"].lstrip("#")
        colour = (*(int(ink[i:i + 2], 16) / 255 for i in (0, 2, 4)), 1.0)
        return tuple((p, q, wide, colour) for p, q in ((a, b), (b, c_), (c_, d), (d, a)))

    def _copy_came(self, path: str, part: float) -> None:
        if self._gone:
            return
        name = Path(path).name
        if part == 1.0:
            self.renderer.again(path)
            self.tell("")
        elif part < 0:
            self.say(f"No smaller copy of {name} could be made, so playing it may stutter.")
        elif not self.playing and not self._jobs:
            self.tell(f"Making a smaller copy of {name} for playing: {part:.0%}")

    def toggle_proxies(self) -> None:
        self.proxies.on = not self.proxies.on
        for p, a in self.facts.items():
            if a:
                self.renderer.again(p)
                self.proxies.look(a)
        self.say("Heavy files are played from smaller copies. Export always uses the files themselves." if self.proxies.on else "The files themselves are played.")

    def _keeps_up(self) -> None:
        """After playing: files that came late get a smaller copy."""
        s, frames = self.sequence, abs(self.head - self._began)
        if frames < 2 * s.rate or self.renderer.late < 0.1 * frames:
            return
        for c in self._playing_files(self.project, s, min(self._began, self.head), max(self._began, self.head)):
            a = self.facts.get(c)
            if a and a.height > 1080:
                self.proxies.look(a, True)

    def _playing_files(self, p: seq.Project, s: seq.Sequence, a: int, b: int, deep: int = 0) -> set[str]:
        out = set()
        for t in s.tracks:
            for c in t.clips if t.kind == seq.VIDEO else ():
                if c.at < b and c.end > a:
                    if c.kind == seq.FILE:
                        out.add(c.source)
                    elif c.kind == seq.SEQUENCE and deep < 8 and (inner := p.find(int(c.source))):
                        out |= self._playing_files(p, seq.camera(inner, c.get("camera")), 0, inner.end, deep + 1)
        return out

    def _resized(self) -> None:
        if hasattr(self, "renderer"):
            self.renderer.resize(*self.viewer.pixels(), self._dark)
            self._show()

    def _peek(self, s: seq.Sequence | None, frame: int) -> None:
        """The frame at a cut while it is being moved; None: back to the play head."""
        if s is None:
            self._show()
        elif not self.playing:
            self.renderer.show(self.project.with_sequence(s), s, frame)

    def _drawn(self, frame: int) -> None:
        pass

    def _thumb(self, c: seq.Clip, t: float) -> QPixmap | None:
        w, h = self.size_of(c)
        return self.thumbs.get(c, t, (round(w), round(h)))

    def _thumbs_came(self) -> None:
        self.timeline.update()
        for i in range(self.media.count()):
            if self.media.item(i).icon().isNull():
                self._dress(self.media.item(i))

    def _wave(self, c: seq.Clip):
        return self.sounds.raw(c.source, c.stream) if c.kind == seq.FILE else None

    # ---------------------------------------------------------------- playing

    @property
    def playing(self) -> bool:
        return self.mixer is not None or self.silent is not None

    def _second(self) -> int:
        return round(self.sequence.rate)

    def go(self, frame: int) -> None:
        """Puts the play head on a frame, also after the last one."""
        again = self.playing and self.silent is None
        self.stop()
        self.head = min(max(0, frame), max(self.sequence.end, 24 * 3600 * self._second()))
        self.timeline.away = False
        self.timeline.follow(self.head)
        self.timeline.bring()
        self._show()
        self.inspector.refresh(self.head)
        if again:
            self.play()

    def play(self) -> None:
        if self.playing:
            self.stop()
            return
        s = self.sequence
        if not s.end:
            return
        a, b = self.marks()
        if self.head >= s.end or self.timeline.marks != (None, None) and not a <= self.head < b:
            self.head = a
        self.heard, _ = self.sounds.state(self.project, s)
        rate, begin = s.sound_rate, round(self.head * s.sound_rate / s.rate)
        end = round((b if self.head < b else s.end) * s.sound_rate / s.rate)
        self.mixer = ses.Mixer(lambda: self.heard, rate)
        mixer = self.mixer

        def chunks():
            for i in range(begin, end, CHUNK):
                yield mixer.frames(i, min(i + CHUNK, end))
        try:
            self.playback.play_chunks(chunks(), rate, 2, begin, end)
        except Exception as e:  # noqa: BLE001 - no sound output: it plays without
            self._no_mixer()
            self.say(f"Playing without sound: {e}")
            self._silent(1.0)
            return
        self.levels.start(rate, 2)
        last = max(0, s.end - 1)
        self.renderer.play(lambda: min(math.floor(self.playback.frame() * s.rate / rate + Fraction(1, 1000)), last))
        self._started()

    def _silent(self, speed: float) -> None:
        s = self.sequence
        self.silent = clock = Clock(self.head, s.rate, speed)
        last = max(0, s.end - 1)
        self.renderer.play(lambda: min(max(clock.frame(), 0), last))
        self._started()

    def _started(self) -> None:
        self._began = self.head
        self.timeline.away = False
        self.play_button.drawing = "stop"
        self._draw_buttons()
        self._tick.start()

    def shuttle(self, way: int) -> None:
        """J and L: backwards and on; again: twice as fast."""
        if not self.sequence.end:
            return
        was = self.silent.speed if self.silent else 1.0 if self.playing else 0.0
        speed = float(way) if was * way <= 0 else max(-16.0, min(16.0, was * 2))
        if speed == 1.0 and not self.playing:
            self.play()
            return
        self.stop()
        self._silent(speed)
        self.tell(f"{speed:g} times the speed")

    def _no_mixer(self) -> None:
        if self.mixer is not None:
            self.mixer.close()
            self.mixer = None

    def stop(self) -> None:
        if not self.playing:
            return
        self.head = self._now()
        self._tick.stop()
        self.renderer.stop()
        self.playback.stop()
        self._no_mixer()
        self.silent = None
        self.play_button.drawing = "play"
        self._draw_buttons()
        self._keeps_up()
        self.timeline.follow(self.head)
        self._show()
        self.inspector.refresh(self.head)
        self.tell("")

    def _now(self) -> int:
        s = self.sequence
        f = self.silent.frame() if self.silent else math.floor(self.playback.frame() * s.rate / s.sound_rate + Fraction(1, 1000))
        return min(max(f, 0), s.end)

    def _follow(self) -> None:
        f, s = self._now(), self.sequence
        if self.silent is None:
            self.levels.hear(self.playback.heard())
            over = self.playback.ended
        else:
            over = f >= s.end if self.silent.speed > 0 else f <= 0
        self.head = self.viewer.frame = f
        self.timeline.follow(f)
        self.time.setText(timecode(f, s.rate))
        if not self.inspector.isHidden():
            self.inspector.refresh(f)
        if self.grid and self._round_camera() != self._framed:
            self._show()
        if over:
            self.stop()

    def _more_sound(self) -> None:
        if self._gone:
            return
        self.heard, _ = self.sounds.state(self.project, self.sequence)
        self.timeline.update()
        for p, _why in list(self.sounds.broken.items()):
            a = self.facts.get(p)
            if a and a.sounds:
                self.say(f"The sound of {Path(p).name} can't be read.")

    # ---------------------------------------------------------------- what is chosen

    def _picked(self) -> None:
        ids, s = self.timeline.chosen, self.sequence
        got = [(t, c) for t, c in s.clips() if c.id in ids]
        got.sort(key=lambda x: (x[0].kind != seq.VIDEO, x[1].at))
        t, c = got[0] if got else (None, None)
        self.inspector.show_clip(t, c, self.head, len(got), s.track(self.timeline.track))
        self._show_rack()
        self.viewer.clip = c if c is not None and t.kind == seq.VIDEO and not t.locked else None
        if not self.playing:
            self._show()

    def _choose_on_picture(self, cid: int | None) -> None:
        self.timeline.pick(seq.together(self.sequence, [cid]) if cid is not None else set())

    def choose_all(self) -> None:
        self.timeline.pick({c.id for _, c in self.sequence.clips()})

    def choose_after(self) -> None:
        self.timeline.pick({c.id for _, c in self.sequence.clips() if c.end > self.head})

    def _ask_clips(self, words: str, how: Callable, same: str) -> None:
        """A setting of the panel: for every chosen clip on tracks of the kind shown."""
        kind = self.inspector.track.kind if self.inspector.track else seq.VIDEO
        ids = [c.id for t, c in self.sequence.clips() if c.id in self.timeline.chosen and t.kind == kind]
        self.step(words, lambda s: seq.change(s, ids, how), same and f"{same} {sorted(ids)}")

    def _ask_track(self, words: str, how: Callable, same: str) -> None:
        tid = self.timeline.track
        self.step(words, lambda s: replace(s, tracks=tuple(how(t) if t.id == tid else t for t in s.tracks)), f"{same} {tid}")

    def toggle_rack(self) -> None:
        """The effects of the sound track picked, under the timeline."""
        on = self.rack_panel.isHidden()
        self.rack_panel.setVisible(on)
        self._show_rack()
        # its height comes from the picture above, not from the tracks
        above, below = self.split.sizes()
        tall = self.rack_panel.sizeHint().height() if on else self._rack_tall
        self.split.setSizes([above - tall, below + tall] if on else [above + tall, below - tall])
        if on:  # less where the picture is as small as it goes; closing gives back just that
            self._rack_tall = above - self.split.sizes()[0]

    def _show_rack(self) -> None:
        t = self.sequence.track(self.timeline.track)
        if self.rack_panel.isHidden() or t is None:
            return
        self.rack_panel.setEnabled(t.kind == seq.SOUND and not t.locked)
        if t.kind == seq.SOUND and self._racked != (t.id, t.rack):  # not while its own change comes back
            self._racked = (t.id, t.rack)
            self.rack_panel.rate = self.sequence.sound_rate
            self.rack_panel._show(t.rack or START)

    def _rack_changed(self, rack: tuple) -> None:
        self._racked = (self.timeline.track, rack)
        self._ask_track("Track's effects", lambda t: replace(t, rack=rack), "track rack")

    def _by_hand(self, cid: int, what: dict, done: bool) -> None:
        """The hand on the picture."""
        def change(c: seq.Clip) -> seq.Clip:
            for n, v in what.items():
                c = self.inspector._put(c, n, v)
            return c
        self._same = (self._same[0], time.perf_counter())  # however long the hand rests, it is one step
        self.step("Move on the picture", lambda s: seq.change(s, [cid], change), f"hand {cid}")
        if done:
            self._same = ("", 0.0)
            self._show()

    def _sample(self, what: str = "key") -> None:
        self.viewer.sampling = self._picking = True
        self._sampling = what
        self.tell({"key": "Click on the colour to take out", "only": "Click on the colour to change"}.get(what, "Click on what should stay in the frame"))

    def ask_framing(self) -> None:
        """For a frame of another shape, a phone's say: the clip fills it and goes after what is clicked on."""
        c = self.inspector.clip
        if c is None or c.kind != seq.FILE or not c.at <= self.head < c.end:
            self.say("Choose a video clip under the play head first.")
            return
        self._sample("frame")

    def _range_shown(self, on: bool) -> None:
        self._show_range = on
        self._show()

    def _seen(self) -> tuple[seq.Project, seq.Sequence]:
        """What the picture shows: the project, or with what isn't in the chosen colour range in grey."""
        if self.grid:
            s, there = edits.side_by_side_view(self.project, self.sequence, self.head)
            self._there = there
            if there:
                return self.project.with_sequence(s), s
            s = self.sequence
        c = self.inspector.clip
        if not self._show_range or c is None or not c.get("only"):
            return self.project, self.sequence
        s = seq.change(self.sequence, [c.id], lambda k: k.with_data(only_show=True))
        return self.project.with_sequence(s), s

    def _sampled(self, x: float, y: float) -> None:
        if self.grid and self._there and not self._picking:
            n = math.ceil(math.sqrt(len(self._there)))
            k = int(y * n) * n + int(x * n)
            if 0 <= x < 1 and 0 <= y < 1 and k < len(self._there):
                self.switch(k)
            return
        self.viewer.sampling = self._picking = False
        c = self.inspector.clip
        if c is None or not (0 <= x < 1 and 0 <= y < 1):
            return
        if self._sampling == "frame":
            self.tell("")
            at = np.linalg.inv(picture.place(c, self.head, self.size_of(c), self.sequence)) @ (x * self.sequence.width, y * self.sequence.height, 1.0)
            if 0 <= at[0] < 1 and 0 <= at[1] < 1:
                self._job_for("frame", (float(at[0]), float(at[1])))
            return
        ranged = self._sampling == "only"  # the colour before this clip's settings change it, or before it is taken out
        plain = seq.change(self.sequence, [c.id], lambda k: replace(k, key=None, curves=(), look="", settings=tuple(
            p for p in k.settings if p[0] not in grade.NAMES)) if ranged else replace(k, key=None))
        im = self.renderer.grab(self.project.with_sequence(plain), plain, min(self.head, plain.end - 1), min(1.0, 960 / plain.width))
        if im is None:
            return
        px, py = int(x * im.width()), int(y * im.height())
        near = [im.pixelColor(min(max(px + i, 0), im.width() - 1), min(max(py + j, 0), im.height() - 1)) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        key = tuple(sum(getattr(q, n)() for q in near) / 9 for n in ("redF", "greenF", "blueF"))
        if ranged:
            self._ask_clips("Colour range", lambda k: k.with_data(only=key), "")
        else:
            im = im.convertToFormat(QImage.Format.Format_RGB888)
            rows = np.frombuffer(im.constBits(), np.uint8).reshape(im.height(), im.bytesPerLine())[:, :im.width() * 3]
            key = picture.screen_colour(rows.reshape(im.height(), im.width(), 3) / 255, key)
            self._ask_clips("Green screen", lambda k: replace(k, key=key), "")

    def _job_for(self, what: str, point: tuple[float, float] = (0.5, 0.5)) -> None:
        """Holding still, a mask that follows, or a frame that does: the clip is looked at on a thread."""
        from . import motion
        c, s = self.inspector.clip, self.sequence
        if c is None or c.kind != seq.FILE:
            self.say("Choose a video clip first.")
            return
        a = self.facts.get(c.source)
        if a is None or not a.width:
            return
        size, fps, frame = (float(a.width), float(a.height)), float(a.rate or s.rate), min(max(self.head, c.at), c.end - 1)

        def work(job: Job) -> seq.Clip:
            if what == "clean":
                return c.with_setting("clean", finding.noise_of(c, s.rate, (a.width, a.height), frame - c.at))
            if what == "steady":
                return motion.steadied(c, s.rate, size, fps, job.progress.emit, lambda: job.stopping)
            if what == "frame":
                return motion.framed(c, s, size, frame, point, job.progress.emit, lambda: job.stopping)
            return motion.follow(c, s.rate, size, frame, job.progress.emit, lambda: job.stopping)

        def done(new: seq.Clip) -> None:
            now = next((x for q in self.project.sequences for _, x in q.clips() if x.id == c.id), None)
            if now is None or now.source != c.source:
                return  # it went away meanwhile
            names = [n for n, x in seq.SETTINGS.items() if x.group == "Mask"]

            def put(k: seq.Clip) -> seq.Clip:
                if what == "steady":
                    return k.with_data(steady=new.get("steady"))
                for n in {"follow": names, "clean": ("clean",)}.get(what, ("x", "y", "scale")):
                    k = k.with_setting(n, new.setting(n))
                return k
            home = next(q for q in self.project.sequences if any(x.id == c.id for _, x in q.clips()))
            self.step_project({"steady": "Hold still", "follow": "Follow", "clean": "Noise taken out"}.get(what, "Keep in the frame"), self.project.with_sequence(seq.change(home, [c.id], put)))
        self._run("Looking at the movement…" if what != "clean" else "Measuring the noise…", work, done, stops=True)

    # ---------------------------------------------------------------- editing

    def use_tool(self, name: str) -> None:
        self.timeline.tool = name
        self.tools[name].setChecked(True)

    def toggle_snap(self) -> None:
        self.timeline.snapping = not self.timeline.snapping
        self.snap_button.setChecked(self.timeline.snapping)

    def _escape(self) -> None:
        if self._picking:
            self.viewer.sampling = self._picking = False
            self.tell("")
        elif not self.timeline.cancel():
            self.timeline.pick(set())

    def next_cut(self, way: int) -> None:
        all_ = seq.cuts(self.sequence)
        there = [f for f in all_ if (f - self.head) * way > 0]
        if there:
            self.go(there[0] if way > 0 else there[-1])

    def cut(self, everywhere: bool = False) -> None:
        here = {c.id for _, c in self.sequence.clips() if c.at < self.head < c.end}
        only = set() if everywhere else here & self.timeline.chosen
        self.step("Cut", lambda s: seq.cut(s, self.head, only))

    def trim_to_head(self, left: bool) -> None:
        """Takes away what is before (or after) the play head of the chosen clips there, or of all; the gap closes."""
        here = [c for t, c in self.sequence.clips() if c.at < self.head < c.end and not t.locked]
        mine = [c for c in here if c.id in self.timeline.chosen] or here
        if not mine:
            return
        c = mine[0]
        f, own = self.head, {k.id for k in mine}
        if self.step("Trim", lambda s: edits.trimmed(s, own, c.id, left, f - (c.at if left else c.end), True)) and left:
            self.go(c.at)

    def delete(self, close: bool = False) -> None:
        ids = set(self.timeline.chosen)
        if ids:
            self.step("Delete", lambda s: seq.remove(s, ids, close))

    def close_gap(self) -> None:
        s = self.sequence
        t = s.track(self.timeline.track)
        if t is None or t.at(self.head):
            self.say("There is no gap here on this track.")
            return
        a = max((c.end for c in t.clips if c.end <= self.head), default=0)
        b = min((c.at for c in t.clips if c.at > self.head), default=None)
        if b is not None and not self.step("Close the gap", lambda q: seq.close_gap(q, a, b)):
            self.say("Something on another track is in the way.")

    def set_speed(self, speed: float, ripple: bool) -> None:
        ids = [c.id for _, c in self.sequence.clips() if c.id in self.timeline.chosen and c.kind in (seq.FILE, seq.SEQUENCE)]

        def change(s: seq.Sequence) -> seq.Sequence:
            if not ripple:
                for i in ids:
                    s = seq.set_speed(s, i, speed)
                return s
            return edits.sped(s, ids, speed)
        self.step("Speed", change)

    def toggle_clips(self) -> None:
        ids = self.timeline.chosen
        on = any(not c.off for _, c in self.sequence.clips() if c.id in ids)
        self.step("On or off", lambda s: seq.change(s, ids, lambda c: replace(c, off=on)))

    def group(self, on: bool) -> None:
        n, ids = seq.new_id() if on else 0, set(self.timeline.chosen)
        self.step("Group" if on else "Take the group apart", lambda s: seq.change(s, ids, lambda c: replace(c, group=n)))

    def fit(self, fill: bool) -> None:
        s = self.sequence

        def change(c: seq.Clip) -> seq.Clip:
            w, h = self.size_of(c)
            a, b = s.width / w, s.height / h
            size = max(a, b) / min(a, b) * 100 if fill else 100.0
            for n, v in (("x", 0.0), ("y", 0.0), ("scale", size)):
                c = c.with_setting(n, v)
            return c
        self._pictures("Fill the frame" if fill else "Fit into the frame", change)

    def _pictures(self, words: str, how: Callable) -> None:
        ids = [c.id for t, c in self.sequence.clips() if c.id in self.timeline.chosen and t.kind == seq.VIDEO]
        self.step(words, lambda s: seq.change(s, ids, how))

    def reset_clips(self) -> None:
        self.step("Reset everything", lambda s: seq.change(s, self.timeline.chosen,
                                                           lambda c: replace(c, settings=(), blend="normal", look="", curves=(), key=None, mask="", mask_turned=False).with_data(only=None, steady=None)))

    def add_change(self, kind: str, angle: float = 0.0) -> None:
        """A transition at the chosen clip's cut (or the nearest one to the play head on this track)."""
        s = self.sequence
        pairs = [(t, a, b) for t in s.tracks if not t.locked for a, b in zip(t.clips, t.clips[1:], strict=False) if a.end == b.at]
        mine = [p for p in pairs if p[1].id in self.timeline.chosen and p[2].id in self.timeline.chosen] or [
            p for p in pairs if p[1].id in self.timeline.chosen or p[2].id in self.timeline.chosen] or [p for p in pairs if p[0].id == self.timeline.track] or pairs
        if not mine:
            self.say("A transition goes between two clips that touch.")
            return
        cut = min((a.end for _, a, _ in mine), key=lambda f: abs(f - self.head))

        def change(q: seq.Sequence) -> seq.Sequence:
            for t, a, _ in mine:
                if a.end == cut:
                    q = seq.join(q, a.id, kind if t.kind == seq.VIDEO else "dissolve", angle=angle)
            return q
        if self.step("Transition", change) and any(min(a.beyond, b.before) < s.rate / 2 and a.kind == seq.FILE for _, a, b in mine if a.end == cut):
            self.say("A clip has no hidden frames there: its first or last picture stands still for the transition.")

    def add_title(self, look: str = "Title") -> None:
        n = media.STILL_SECONDS * self._second()
        self._over([seq.Clip(self.head, n, seq.TITLE).with_data(title=titles.to_note(titles.LOOKS[look]))], "Title")

    def add_colour(self) -> None:
        self._over([seq.Clip(self.head, media.STILL_SECONDS * self._second(), seq.COLOUR).with_data(colour=(0.0, 0.0, 0.0))], "Plain colour", True)

    def add_adjustment(self) -> None:
        end = max((c.end for t, c in self.sequence.clips() if t.kind == seq.VIDEO and c.at <= self.head < c.end), default=0)
        self._over([seq.Clip(self.head, max(end - self.head, media.STILL_SECONDS * self._second()), seq.ADJUST)], "Adjustment")

    def _over(self, clips: list[seq.Clip], words: str, here: bool = False) -> None:
        """Puts clips on the lowest video track above everything there (a new one if need be), or on the chosen one."""
        c = clips[0]
        tid = None

        def change(s: seq.Sequence) -> seq.Sequence:
            nonlocal tid
            video = [t for t in s.tracks if t.kind == seq.VIDEO]
            used = [k for k, t in enumerate(video) if any(x.at < c.end and x.end > c.at for x in t.clips)]
            k = max(used, default=-1) + 1
            t = s.track(self.timeline.track)
            if here and t is not None and t.kind == seq.VIDEO and not any(x.at < c.end and x.end > c.at for x in t.clips):
                k = video.index(t)
            while k < len(video) and video[k].locked:
                k += 1
            if k == len(video):
                s = seq.add_track(s, seq.VIDEO)
                video = [t for t in s.tracks if t.kind == seq.VIDEO]
            tid = video[k].id
            return seq.put(s, tid, clips)
        if self.step(words, change):
            self.timeline.track = tid
            self.timeline.pick({k.id for k in clips})

    def nest(self) -> None:
        ids = set(self.timeline.chosen)
        try:
            p, new = edits.nested(self.project, self.sequence, ids, f"Sequence {len(self.project.sequences) + 1}")
        except seq.CantDo as e:
            self.say(str(e))
            return
        if self.step_project("Make a sequence of them", p):
            self.timeline.pick(new)

    def mark(self) -> None:
        f, s = self.head, self.sequence
        if any(m.at == f for m in s.markers):
            self._ask_marker(f)
        else:
            self.step("Marker", lambda q: replace(q, markers=tuple(sorted((*q.markers, seq.Marker(f)), key=lambda m: m.at))))

    def _ask_marker(self, f: int) -> None:
        m = next(m for m in self.sequence.markers if m.at == f)
        box = Dialog(self, "Marker", theme.THEME)
        grid = AskGrid(box.body)
        line = grid.put("Words", QLineEdit(m.text))
        line.setMinimumWidth(260)
        away = grid.put("", QPushButton("Take this marker away"))

        def put(new: tuple) -> None:
            self.step("Marker", lambda q: replace(q, markers=tuple(sorted((*(x for x in q.markers if x.at != f), *new), key=lambda x: x.at))))
        away.clicked.connect(lambda: (box.reject(), put(())))
        self._ask(box, grid, "Keep", lambda: put((replace(m, text=line.text().strip()),)))

    # ---- in and out

    def marks(self) -> tuple[int, int]:
        """The stretch between the marks, or all of it."""
        a, b = self.timeline.marks
        end = self.sequence.end
        a = min(a or 0, max(end - 1, 0))
        return a, max(min(b if b is not None else end, end), a + 1)

    def set_mark(self, which: int) -> None:
        m = list(self.timeline.marks)
        m[which] = self.head + which if which else self.head
        if m[0] is not None and m[1] is not None and m[0] >= m[1]:
            m[1 - which] = None
        self.timeline.marks = (m[0], m[1])
        self.timeline.update()

    def clear_marks(self) -> None:
        self.timeline.marks = (None, None)
        self.timeline.update()

    # ---- copy and paste

    def copy(self) -> None:
        s, ids = self.sequence, self.timeline.chosen
        got = [(t, c) for t, c in s.clips() if c.id in ids]
        if not got:
            return
        first = min(c.at for _, c in got)
        rows = {t.id: k for kind in (seq.VIDEO, seq.SOUND) for k, t in enumerate(t for t in s.tracks if t.kind == kind)}
        _CLIPBOARD[:] = [(t.kind, rows[t.id], replace(c, at=c.at - first)) for t, c in got]

    def paste(self, insert: bool = False) -> None:
        if not _CLIPBOARD:
            return
        at, groups = self.head, {}
        new = [(kind, row, replace(c, at=c.at + at, id=seq.new_id(), group=groups.setdefault(c.group, seq.new_id()) if c.group else 0)) for kind, row, c in _CLIPBOARD]
        here = {s.id for s in self.project.sequences}
        new = [x for x in new if x[2].kind != seq.SEQUENCE or int(x[2].source) in here and int(x[2].source) != self.sequence.id]

        def change(s: seq.Sequence) -> seq.Sequence:
            if insert:
                s = seq.open_up(s, at, max(c.end for _, _, c in new) - at)
            for kind, row, c in new:
                while sum(t.kind == kind for t in s.tracks) <= row:
                    s = seq.add_track(s, kind)
                s = seq.put(s, [t.id for t in s.tracks if t.kind == kind][row], [c])
            return s
        if new and self.step("Paste", change):
            self.timeline.pick({c.id for _, _, c in new})
            self.go(max(c.end for _, _, c in new))

    def paste_settings(self) -> None:
        for kind in (seq.VIDEO, seq.SOUND):
            frm = next((c for k, _, c in _CLIPBOARD if k == kind), None)
            ids = [c.id for t, c in self.sequence.clips() if t.kind == kind and c.id in self.timeline.chosen]
            if frm and ids:
                self.step("Paste the settings", partial(seq.change, ids=ids, how=partial(edits.dressed, like=frm)), "paste settings")
        self._same = ("", 0.0)

    # ---------------------------------------------------------------- files

    def _run(self, words: str, work: Callable[[Job], Any], done: Callable[[Any], None], failed: Callable[[str], None] | None = None, stops: bool = False) -> Job:
        """Does `work` on a thread and gives what it made to `done` here."""
        job = Job(work)
        job.stops = stops
        self.tell(words)
        job.progress.connect(lambda f: self.tell(f"{words} {f:.0%}"))

        def over(then: Callable, got: Any) -> None:
            if self._gone:
                return
            self.tell("")
            then(got)
        job.done.connect(lambda got: over(done, got))
        job.failed.connect(lambda why: over(failed or self.say, why))

        def finished() -> None:
            self._jobs.remove(job)
            if not self._gone:
                self.stop_button.setVisible(any(j.stops for j in self._jobs))
        job.finished.connect(finished)
        self._jobs.append(job)
        self.stop_button.setVisible(any(j.stops for j in self._jobs))
        job.start()
        return job

    def stop_jobs(self) -> None:
        for j in self._jobs:
            j.stopping = True

    def wait(self, ms: int = 60000) -> None:
        """Until every job is over, with what comes after it (for tests)."""
        end = time.perf_counter() + ms / 1000
        while (self._jobs or self.sounds.waiting) and time.perf_counter() < end:
            QApplication.processEvents()
            time.sleep(0.005)
        QApplication.processEvents()

    def choose_files(self) -> None:
        got, _ = QFileDialog.getOpenFileNames(self, "Add videos, sounds and pictures", "", "Every file (*)")
        if got:
            self.add(got)

    def add(self, paths: Iterable[str], then: Callable[[list[media.About]], None] | None = None) -> None:
        """Looks at files and puts those the editor can use on the list; `then` gets what they are."""
        paths = [str(Path(p)) for p in paths]

        def work(job: Job) -> list[tuple[str, media.About | str]]:
            out = []
            for p in paths:
                try:
                    out.append((p, self.facts.get(p) or media.about(p)))
                except ValueError as e:
                    out.append((p, str(e)))
            return out

        def done(got: list) -> None:
            good = [(p, a) for p, a in got if isinstance(a, media.About)]
            self.facts.update(good)
            for _, a in good:
                self.proxies.look(a)
            bad = [a for _, a in got if isinstance(a, str)]
            if good:
                new = tuple(p for p, _ in good if p not in self.project.files)
                if then:
                    then([a for _, a in good])
                elif new:
                    self.step_project("Add files", replace(self.project, files=(*self.project.files, *new)))
            if bad:
                self.say(bad[0] if len(bad) == 1 else f"{bad[0]} {len(bad) - 1} more can't be used.")
        self._run("Looking at the files…", work, done)

    def _use(self, what: Any) -> None:
        """A double click on the list: a file goes on the timeline at the play head, a sequence is opened."""
        if isinstance(what, int):
            self.show_sequence(what)
        else:
            self.add([what], lambda got: self.place(got, self.timeline.track, self.head, False))

    def _dropped(self, what: list, tid: int, frame: int, insert: bool) -> None:
        if what and isinstance(what[0], int):
            self._place_sequence(what[0], tid, frame, insert)
        elif what and what[0].lower().endswith(".lpvideo"):
            self.open(what[0])
        elif what:
            self.add(what, lambda got: self.place(got, tid, frame, insert))

    def place(self, got: list[media.About], tid: int, frame: int, insert: bool) -> None:
        """Puts files on the timeline one after another: the picture on a video track, its sound on the sound track of the same
        number. The first file of an empty sequence gives it its size and rate."""
        p, s = self.project, self.sequence
        first = next((a for a in got if a.width), None)
        if not s.end and first and len(p.sequences) == 1:
            s = replace(s, **media.fitting(first))
        new: list[seq.Clip] = []
        try:
            at = frame
            for a in got:
                video, sound = media.clips(a, s, at)
                both = [*video, *sound]
                if not both:
                    continue
                if insert:
                    s = seq.open_up(s, at, both[0].length)
                s = edits.side_by_side(s, tid, video, sound)
                new += both
                at = both[0].end
        except seq.CantDo as e:
            self.say(str(e))
            return
        listed = tuple(a.path for a in got if a.path not in p.files)
        if self.step_project("Put on the timeline", replace(p.with_sequence(s), files=(*p.files, *listed))):
            self.timeline.pick({c.id for c in new})
            if not frame and len(new) == len(list(s.clips())):
                self.timeline.whole()

    def cameras(self, paths: list[str]) -> None:
        """Puts files that show one event in step by their sound, as one clip: the keys 1 to 9 choose the camera from the play
        head on, also while it plays."""
        about = [self.facts[p] for p in paths]

        def work(job: Job) -> tuple[list[float], list[str]]:
            from . import sync
            at, unsure, home = [0.0] * len(about), [], None
            for k, a in enumerate(about):
                src = None
                while a.sounds and src is None and a.path not in self.sounds.broken and not job.stopping:
                    src = self.sounds.raw(a.path)
                    if src is None:
                        time.sleep(0.02)
                if src is None:
                    unsure.append(Path(a.path).name)
                elif home is None:
                    home = src, k
                else:
                    d, sure = sync.offset(home[0], src)
                    if sure < sync.SURE:
                        unsure.append(Path(a.path).name)
                    else:
                        at[k] = d
                job.progress.emit((k + 1) / len(about))
            return at, unsure

        def done(got: tuple) -> None:
            at, unsure = got
            p, s = self.project, self.sequence
            if not s.end and len(p.sequences) == 1:
                s = replace(s, **media.fitting(about[0]))
            try:
                p, video, sound = edits.cameras(p.with_sequence(s), s, list(zip(about, at, strict=True)), "Cameras")
                f = self.head
                s = edits.side_by_side(s, self.timeline.track, [replace(video, at=f)], [replace(sound, at=f)] if sound else [])
            except seq.CantDo as e:
                self.say(str(e))
                return
            if self.step_project("Several cameras", p.with_sequence(s)):
                self.timeline.pick({c.id for c in (video, sound) if c})
                self.timeline.whole()
                if not self.grid:
                    self.toggle_grid()
                self.say(f"{unsure[0]} has no sound in common with the first, so it begins with it." if len(unsure) == 1 else
                         f"{len(unsure)} files have no sound in common with the first, so they begin with it." if unsure else
                         "The keys 1 to 9, or a click on a camera, choose who is on from here.")
        self._run("Listening to the cameras…", work, done, stops=True)

    def switch(self, k: int) -> None:
        self.step(f"Camera {k + 1}", lambda s: edits.switched(self.project, s, min(self._now() if self.playing else self.head, s.end - 1), k))

    def toggle_grid(self) -> None:
        """Every camera of the clip under the play head at once, or the picture as it is."""
        self.grid = not self.grid
        self._show()

    def _place_sequence(self, sid: int, tid: int, frame: int, insert: bool) -> None:
        inner = self.project.find(sid)
        if inner is None or sid == self.sequence.id or self.sequence.id in seq.inside(self.project, sid):
            self.say("A sequence can't be put into itself.")
            return
        n = max(1, math.ceil(inner.end / inner.rate * self.sequence.rate))
        c = seq.Clip(frame, n, seq.SEQUENCE, str(sid), total=n, name=inner.name, group=seq.new_id())
        sound = replace(c, id=seq.new_id())

        def change(s: seq.Sequence) -> seq.Sequence:
            return edits.side_by_side(seq.open_up(s, frame, n) if insert else s, tid, [c], [sound])
        if self.step("Put on the timeline", change):
            self.timeline.pick({c.id, sound.id})

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        got = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if len(got) == 1 and got[0].lower().endswith(".lpvideo"):
            self.open(got[0])
        elif got:
            self.add(got)

    # ---- projects

    def choose_project(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Open a video project", str(self.path.parent) if self.path else "", f"{PROJECTS};;Every file (*)")
        if f:
            self.open(f)

    def open(self, path: str) -> None:
        """A project, or a file to begin one with; in another window when there is work in this one."""
        if self._busy():
            open_video(path)
            return
        if not path.lower().endswith(".lpvideo"):
            self.add([path], lambda got: self.place(got, 0, 0, False))
            return
        self._run(f"Opening {Path(path).name}…", lambda job: files.load(Path(path)), lambda p: self._opened(p, Path(path)))

    def _busy(self) -> bool:
        """Whether another project here would take the place of something: a file's, or work (brought back or from another
        editor, too: that has no steps to undo and is nowhere else)."""
        return bool(self._undo or self.path or self.project != self.saved)

    def _opened(self, p: seq.Project, path: Path | None) -> None:
        self.project, self.path = p, path
        self.saved = p if path else seq.Project()
        self.head = 0
        self._changed()
        self.timeline.whole()
        used = [*dict.fromkeys([*p.files, *(c.source for s in p.sequences for _, c in s.clips() if c.kind in (seq.FILE, seq.STILL))])]
        missing = [f for f in used if not Path(f).is_file()]

        def work(job: Job) -> dict:
            out: dict = {}
            for f in used:
                try:
                    out[f] = media.about(f)
                except ValueError:
                    out[f] = None
            return out

        def done(got: dict) -> None:
            self.facts.update(got)
            for a in got.values():
                if a:
                    self.proxies.look(a)
            self._changed()
            if missing:
                self.ask_missing(missing)
        self._run("Looking at the files…", work, done)

    def ask_missing(self, missing: list[str]) -> None:
        """Files that aren't where they were: the user may say where one is, and the others are looked for beside it."""
        more = len(missing) - 1
        self.say(f"{Path(missing[0]).name} isn't there" + ("" if not more else ", nor is 1 other" if more == 1 else f", nor are {more} others") + (". Their places stay black." if more else ". Its place stays black."))
        box = ask.Message(self, "Files that aren't there", f"{len(missing)} of the project's files can't be found, such as {Path(missing[0]).name}." if more else f"{Path(missing[0]).name} can't be found.",
                          "Show where it is now, and the others are looked for beside it." if more else "", answer="Show where…", cancel="Leave it")
        box.accepted.connect(lambda: self._find(missing))
        self.box = box
        box.open()

    def _find(self, missing: list[str]) -> None:
        f, _ = QFileDialog.getOpenFileName(self, f"Where is {Path(missing[0]).name}?", "", "Every file (*)")
        if f:
            near = Path(f).parent
            self.relink({missing[0]: f, **{m: str(near / Path(m).name) for m in missing[1:] if (near / Path(m).name).is_file()}})

    def relink(self, where: dict[str, str]) -> None:
        """Uses other files in the place of some, everywhere in the project."""
        p = edits.relinked(self.project, where)

        def done(got: list[media.About]) -> None:
            self.step_project("Show where files are", p)
        self.add(where.values(), done)

    def edit_sound(self) -> None:
        """Opens the sound of the chosen clip in the sound editor, from where it can come back."""
        s = self.sequence
        t, c = next(((t, c) for t, c in s.clips() if c.id in self.timeline.chosen and t.kind == seq.SOUND and c.kind == seq.FILE), (None, None))
        if c is None:
            return self.say("Choose a clip with sound from a file.")
        if t.locked:
            return self.say("A locked track can't be changed.")
        if self.path is None:
            self.choose_save()  # what comes back is kept beside the project
            if self.path is None:
                return self.say("Save the project first: the edited sound is kept beside it.")
        from ..sound.window import SoundWindow
        win = SoundWindow()
        name = c.name.removesuffix(Path(c.source).suffix) or Path(c.source).stem
        out = win.scratch / f"{sending.named(name)}.wav"

        def work(job: Job) -> sending.Part:
            src = self.sounds.ready(c.source, c.stream) or two(model.open_source(c.source, self.scratch, 4, track=c.stream or None), self.scratch)
            return sending.send(c, s.rate, src, out, job.progress.emit)

        def done(p: sending.Part) -> None:
            given: set[str] = set()
            win.show()
            win.hand(str(out), lambda: sending.new_file(self.path, name), lambda f, seconds: self._sound_back(c.id, p, f, seconds, given))

        def failed(why: str) -> None:
            win.close()
            self.say(why)
        self._run("Getting the sound…", work, done, failed)

    def _sound_back(self, cid: int, p: sending.Part, path: str, seconds: float, given: set[str]) -> str:
        """Puts a sound that comes back from the sound editor in its clip's place; what the sound editor says then."""
        if self._gone:
            return f"The video editor is closed. The sound is kept as {path}"
        s = next((s for s in self.project.sequences if s.find(cid)), None)
        try:
            if s is None:
                raise seq.CantDo("The clip isn't there any more.")
            if s.find(cid)[0].locked:
                raise seq.CantDo("The clip's track is locked.")
            new = sending.back(s.find(cid)[1], p, path, seconds, given)
        except seq.CantDo as e:
            return f"{e} The sound is kept as {path}"
        given.add(path)
        self.facts[path] = media.About(path, seq.FILE, seconds, sounds=((0, "Sound"),))
        p2 = self.project.with_sequence(seq.change(s, [cid], lambda _c: new))
        self.step_project("Edit the sound", replace(p2, files=(*p2.files, path)))
        return "The video uses the sound as it is now"

    def choose_save(self) -> None:
        f, _ = QFileDialog.getSaveFileName(self, "Save the project", str(self.path or "Project.lpvideo"), PROJECTS)
        if f:
            self.save(f if f.lower().endswith(".lpvideo") else f"{f}.lpvideo")

    def save_again(self) -> None:
        if self.path:
            self.save(str(self.path))
        else:
            self.choose_save()

    def save(self, path: str) -> bool:
        try:
            files.save(self.project, Path(path))
        except (OSError, ValueError) as e:
            self.say(f"It wasn't saved: {e}")
            return False
        self.path, self.saved = Path(path), self.project
        self._drop_autosave()
        self._changed()
        self.say("Saved.")
        return True

    # ---- what wasn't saved

    @staticmethod
    def rescue_folder() -> Path:
        return Path(paths.data_dir()) / "video-drafts"

    def _autosave_name(self) -> Path:
        return self.rescue_folder() / f"{self.path.stem if self.path else 'New project'} {os.getpid()}-{id(self) % 100000}.lpvideo"

    def autosave(self) -> None:
        """Keeps a copy of unsaved work aside, for when the computer or Latheport stops."""
        if self.project == self.saved or self._gone:
            return
        with contextlib.suppress(OSError, ValueError):
            self._kept = getattr(self, "_kept", None) or self._autosave_name()
            self._kept.parent.mkdir(parents=True, exist_ok=True)
            files.save(self.project, self._kept)

    def _drop_autosave(self) -> None:
        self._auto.stop()
        if getattr(self, "_kept", None):
            with contextlib.suppress(OSError):
                self._kept.unlink(missing_ok=True)
            self._kept = None

    def left_behind(self) -> list[Path]:
        """Copies of unsaved work no open window looks after, the newest first."""
        ours = {w._kept for w in _OPEN if getattr(w, "_kept", None)}
        try:
            return sorted((f for f in self.rescue_folder().glob("*.lpvideo") if f not in ours), key=lambda f: -f.stat().st_mtime)
        except OSError:
            return []

    def recover(self) -> None:
        got = self.left_behind()
        if not got:
            self.say("There is nothing that wasn't saved.")
            return
        box = Dialog(self, "What wasn't saved", theme.THEME)
        grid = AskGrid(box.body)
        which = grid.put("Project", QComboBox())
        for f in got:
            which.addItem(f"{f.stem.rsplit(' ', 1)[0]}, {time.strftime('%d %b %H:%M', time.localtime(f.stat().st_mtime))}", str(f))

        def bring() -> None:
            f = Path(which.currentData())
            w = open_video() if self._busy() else self
            try:
                w._opened(files.load(f), None)
            except (OSError, ValueError) as e:
                self.say(str(e))
                return
            w._kept = f  # looked after from now on
        self._ask(box, grid, "Open", bring)

    # ---- timelines of other editors

    def choose_exchange(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Open a timeline from another editor", "", f"{EXCHANGE};;Every file (*)")
        if f:
            self.open_exchange(f)

    def open_exchange(self, path: str) -> None:
        from . import exchange

        def probe(p: str) -> tuple[float, int, int]:
            a = media.about(p)
            return a.seconds, a.width, a.height

        def done(got: tuple) -> None:
            p, said = got
            w = open_video() if self._busy() else self
            w._opened(p, None)
            if said:
                w.say(" ".join(said))
        self._run(f"Opening {Path(path).name}…", lambda job: exchange.read(Path(path), probe), done)

    def choose_exchange_out(self) -> None:
        f, _ = QFileDialog.getSaveFileName(self, "Save the timeline for another editor", self.sequence.name,
                                           "Final Cut XML, for Premiere Pro and DaVinci Resolve (*.xml);;OpenTimelineIO (*.otio);;Edit decision list (*.edl)")
        if f:
            from . import exchange
            try:
                said = exchange.write(self.project, self.sequence.id, Path(f))
            except (OSError, ValueError) as e:
                self.say(f"It wasn't saved: {e}")
            else:
                self.say(" ".join(["Saved.", *said]))

    # ---------------------------------------------------------------- sequences

    def show_sequence(self, sid: int) -> None:
        if self.project.find(sid) is None or sid == self.sequence.id:
            return
        self.stop()
        self.project = replace(self.project, active=sid)
        self.timeline.marks = (None, None)
        self.head = 0
        self._changed()
        self.timeline.whole()

    def _tab(self, k: int) -> None:
        if k >= 0 and self.tabs.tabData(k) is not None:
            self.show_sequence(self.tabs.tabData(k))

    def new_sequence(self) -> None:
        s = self.sequence
        new = replace(seq.new_sequence(f"Sequence {len(self.project.sequences) + 1}", s.width, s.height, s.rate), sound_rate=s.sound_rate)
        self.stop()
        self.step_project("New sequence", replace(self.project, sequences=(*self.project.sequences, new), active=new.id))

    def ask_sequence(self) -> None:
        s = self.sequence
        box = Dialog(self, "Size and rate", theme.THEME)
        grid = AskGrid(box.body)
        name = grid.put("Name", QLineEdit(s.name))
        usual = grid.put("Usual sizes", QComboBox())
        usual.addItem("Another size")
        for words, w, h in SIZES:
            usual.addItem(words, (w, h))
        width, height = pair(grid, s.width, s.height, 16, 16384)
        width.setSingleStep(2)
        height.setSingleStep(2)
        usual.setCurrentIndex(next((k + 1 for k, x in enumerate(SIZES) if x[1:] == (s.width, s.height)), 0))
        usual.activated.connect(lambda _i: usual.currentData() and (width.setValue(usual.currentData()[0]), height.setValue(usual.currentData()[1])))
        rate = grid.put("Frame rate", QComboBox())
        rates = RATES if any(r == s.rate for _, r in RATES) else [(f"{float(s.rate):g}", s.rate), *RATES]
        for words, r in rates:
            rate.addItem(words, r)
        rate.setCurrentIndex(next(k for k, (_, r) in enumerate(rates) if r == s.rate))

        def do() -> None:
            new = replace(edits.at_rate(self.sequence, rates[rate.currentIndex()][1]), name=name.text().strip() or s.name, width=width.value(), height=height.value())
            self.step_project("Size and rate", self.project.with_sequence(new))
        self._ask(box, grid, "Change", do)

    def _ask(self, box: Dialog, grid: AskGrid, words: str, do: Callable[[], None]) -> None:
        """Adds Cancel and a button that does it, and shows the box."""
        grid.buttons(box, words, do)
        self.box = box
        box.open()

    # ---------------------------------------------------------------- menus where the pointer is

    def _open_clip(self, cid: int) -> None:
        got = self.sequence.find(cid)
        if got is None:
            return
        c = got[1]
        self.timeline.pick(seq.together(self.sequence, [cid]))
        if c.kind == seq.SEQUENCE:
            self.show_sequence(int(c.source))
        elif c.kind == seq.TITLE:
            self.inspector.text.setFocus()
            self.inspector.text.selectAll()

    def _menu_for(self, what: Any, where: Any) -> None:
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        if isinstance(what, seq.Track):
            tid = what.id
            m.addAction("Rename…", lambda: self._rename_track(tid))
            m.addAction("Add a track", lambda: self.step("Add a track", lambda s: seq.add_track(s, what.kind)))
            m.addAction("Remove this track", lambda: self.step("Remove a track", lambda s: seq.remove_track(s, tid)))
        elif isinstance(what, seq.Clip):
            j = next((j for t in self.sequence.tracks for j in t.joins if j.left == what.id), None)
            for words in ("Cut at the play head", "Edit its sound…", "On or off", "Join as a group", "Take the group apart", "Make a sequence of them", None, "Copy", "Paste the settings only", None,
                          "Delete", "Delete and close the gap"):
                m.addAction(self.actions_[words][0]) if words else m.addSeparator()
            if what.kind == seq.FILE:
                a = self.facts.get(what.source)
                if a and len(a.sounds) > 1:
                    sub = m.addMenu("Sound track")
                    for k, (tid, words) in enumerate(a.sounds):
                        act = sub.addAction(words, lambda n=tid if k else 0, i=what.id: self.step("Sound track", lambda s: seq.change(s, [i], lambda c: replace(c, stream=n))))
                        act.setCheckable(True)
                        act.setChecked(what.stream == (tid if k else 0))
            if j:
                m.addSeparator()
                m.addAction("Take the transition away", lambda: self.step("No transition", lambda s: seq.unjoin(s, j.left)))
        else:
            for words in ("Paste", "Close the gap here", "Marker"):
                m.addAction(self.actions_[words][0])
        m.popup(where)

    def _rename_track(self, tid: int) -> None:
        t = self.sequence.track(tid)
        box = Dialog(self, "Rename the track", theme.THEME)
        grid = AskGrid(box.body)
        line = grid.put("Name", QLineEdit(t.name))
        self._ask(box, grid, "Rename", lambda: self.step("Rename a track", lambda s: edits.with_track(s, tid, name=line.text().strip() or t.name)))

    def _media_menu(self, at) -> None:
        got = [i.data(Qt.UserRole) for i in self.media.selectedItems()]
        if not got:
            return
        m = QMenu(self)
        m.setAttribute(Qt.WA_DeleteOnClose)
        paths = [g for g in got if isinstance(g, str)]
        if paths:
            m.addAction("Put on the timeline", lambda: self.add(paths, lambda a: self.place(a, self.timeline.track, self.head, False)))
            m.addAction("Put on the timeline and make room", lambda: self.add(paths, lambda a: self.place(a, self.timeline.track, self.head, True)))
        used = {c.source for s in self.project.sequences for _, c in s.clips()}
        films = [p for p in paths if (a := self.facts.get(p)) and a.width and a.kind == seq.FILE]
        if len(films) > 1:
            m.addAction("Cut them as several cameras", lambda: self.cameras(films)).setToolTip("They are put in step by their sound")
        m.addAction("Take off the list", lambda: self._unlist(got)).setEnabled(not any(str(g) in used for g in got))
        m.popup(self.media.mapToGlobal(at))

    def _unlist(self, what: list) -> None:
        p = self.project
        left = tuple(s for s in p.sequences if s.id not in what) or p.sequences[:1]
        self.step_project("Take off the list", replace(p, files=tuple(f for f in p.files if f not in what), sequences=left,
                                                       active=p.active if any(s.id == p.active for s in left) else left[0].id))

    # ---------------------------------------------------------------- panels

    def toggle_scopes(self) -> None:
        self.scopes.setVisible(self.scopes.isHidden())
        self.renderer.wants_scope = not self.scopes.isHidden()
        self._show()

    def toggle_levels(self) -> None:
        self.levels.setVisible(self.levels.isHidden())

    def measure(self) -> None:
        """Reads the loudness of all of it, or from in to out."""
        s = self.sequence
        if not s.end:
            return
        from ..sound import meters, model
        self.stop()
        p, rate = self.project, s.sound_rate
        a, b = (round(f * rate / s.rate) for f in self.marks())

        def work(job: Job) -> Any:
            while True:
                st, whole = self.sounds.state(p, s)
                if whole or self.sounds.broken or job.stopping:
                    break
                time.sleep(0.02)
            src = ses.mixdown(st, rate, self.scratch, progress=lambda f: job.progress.emit(f * 0.7))
            return meters.of_timeline(model.Timeline(src), a, min(b, len(src)), progress=lambda f: job.progress.emit(0.7 + f * 0.3))
        about = "From in to out" if self.timeline.marks != (None, None) else "All of it"
        self._run("Measuring…", work, lambda r: self.levels.show_readings(r, about, (p, None, ())))

    def _sounding(self, only: set[int] | None = None, rate: int = 0) -> Callable[[Job], Any]:
        """A job's work: the sound of all of it, or of these clips alone, as one source."""
        p, s = self.project, self.sequence
        if only is not None:
            s = replace(s, tracks=tuple(replace(t, hidden=False, solo=False, clips=tuple(c for c in t.clips if c.id in only), joins=()) for t in s.tracks))

        def work(job: Job) -> Any:
            while True:
                st, whole = self.sounds.state(p, s)
                if whole or self.sounds.broken or job.stopping:
                    break
                time.sleep(0.02)
            return ses.mixdown(st, rate or s.sound_rate, self.scratch, 0, round(s.end * (rate or s.sound_rate) / s.rate), progress=lambda f: job.progress.emit(f * 0.8))
        return work

    def cut_scenes(self) -> None:
        """Cuts the chosen videos wherever a new scene begins in them."""
        s = self.sequence
        todo = [(c, a) for _, c in s.clips() if c.id in self.timeline.chosen and c.kind == seq.FILE and (a := self.facts.get(c.source)) and a.width]
        todo = [(c, a) for c, a in todo if s.find(c.id)[0].kind == seq.VIDEO]
        if not todo:
            self.say("Choose a video clip first.")
            return

        def work(job: Job) -> list[tuple[int, list[int]]]:
            out = []
            for k, (c, a) in enumerate(todo):
                at = finding.looked_at(c, s.rate, float(a.rate or s.rate))
                got = finding.cuts(finding.pictures(c, s.rate, at), len(at), lambda f, k=k: job.progress.emit((k + f) / len(todo)), lambda: job.stopping)
                out.append((c.id, [c.at + at[n] for n in got]))
            return out

        def done(got: list[tuple[int, list[int]]]) -> None:
            n = sum(len(f) for _, f in got)
            if not n:
                self.say("No cuts were found.")
                return

            def change(now: seq.Sequence) -> seq.Sequence:
                for cid, frames in got:
                    if now.find(cid):
                        now = edits.cut_at(now, [cid], frames)
                return now
            if self.step("Cut where the scene changes", change):
                self.say(f"{n} cut{'s' * (n != 1)} found.")
        self._run("Looking for cuts…", work, done, stops=True)

    def cut_silences(self) -> None:
        """Takes the pauses out of the chosen clips, after showing how many there are."""
        s = self.sequence
        own = seq.together(s, self.timeline.chosen)
        heard = [c for t, c in s.clips() if c.id in own and t.kind == seq.SOUND and not c.off]
        if not heard:
            self.say("Choose a clip with sound first.")
            return
        sound = self._sounding({c.id for c in heard})

        def work(job: Job) -> np.ndarray:
            from ..sound import model
            src = sound(job)
            tl, minute = model.Timeline(src), src.rate * 60
            return np.concatenate([np.zeros(0), *(finding.levels(tl.frames(i, min(i + minute, len(src))), src.rate) for i in range(0, len(src), minute))])
        self._run("Listening…", work, lambda db: self._ask_silences(s, heard, db), stops=True)

    def _ask_silences(self, s: seq.Sequence, heard: list[seq.Clip], db: np.ndarray) -> None:
        box = Dialog(self, "Cut out the silences", theme.THEME)
        grid = AskGrid(box.body)

        def number(words: str, value: float, low: float, high: float, step: float, unit: str) -> QDoubleSpinBox:
            return grid.put(words, QDoubleSpinBox(minimum=low, maximum=high, singleStep=step, decimals=2 if step < 1 else 0, value=value, suffix=unit))
        step = finding.STEP
        own = np.zeros(len(db), bool)
        for c in heard:
            own[round(float(c.at / s.rate) / step):round(float(c.end / s.rate) / step)] = True
        limit = number("Quieter than", round(finding.threshold(db[own])), -90, 0, 1, " dB")
        least = number("And longer than", 0.5, 0.1, 10, 0.1, " s")
        keep = number("Leave at each side", 0.12, 0, 1, 0.02, " s")
        said = QLabel("")
        grid.put("", said)
        spans: list[tuple[int, int]] = []

        def look() -> None:
            spans.clear()
            edges = np.flatnonzero(np.diff(np.concatenate(([0], own, [0]))))
            for a, b in zip(edges[::2], edges[1::2], strict=True):
                for x, y in finding.quiet(db[a:b], least.value(), keep.value(), limit.value()):
                    x, y = math.ceil((x + a * step) * s.rate), math.floor((y + a * step) * s.rate)
                    if y > x:
                        spans.append((x, y))
            n = len(spans)
            said.setText(f"{n} silence{'s' * (n != 1)}, {sum(y - x for x, y in spans) / float(s.rate):.1f} s in all" if n else "No silences like that")
            if hasattr(box, "ok"):
                box.ok.setEnabled(n > 0)
        for w in (limit, least, keep):
            w.valueChanged.connect(look)

        def do() -> None:
            if self.sequence is not s and self.sequence != s:
                self.say("The timeline has changed meanwhile. Look for the silences again.")
                return
            n = len(spans)
            if self.step("Cut out the silences", lambda now: edits.without(now, spans)):
                self.say(f"{n} silence{'s' * (n != 1)} cut out.")
        self._ask(box, grid, "Cut them out", do)
        look()

    # ---------------------------------------------------------------- captions

    def choose_captions(self) -> None:
        kinds = " ".join(f"*.{k}" for k in (*captions.FORMATS, "ssa", "sub"))
        f, _ = QFileDialog.getOpenFileName(self, "Captions from a file", "", f"Subtitles ({kinds});;Every file (*)")
        if f:
            self.add_captions(f)

    def add_captions(self, path: str, at: int = 0) -> None:
        from ..errors import ConversionError
        try:
            lines = captions.read(path)
        except (OSError, ConversionError) as e:
            self.say(str(e))
            return
        self._put_captions(lines, at)

    def _put_captions(self, lines: list[captions.Line], at: int = 0) -> None:
        n = 0

        def change(s: seq.Sequence) -> seq.Sequence:
            nonlocal n
            s, _, n = captions.placed(s, lines, at)
            return s
        if self.step("Captions", change):
            self.say(f"{n} caption{'s' * (n != 1)} on a track of their own.")

    def choose_captions_out(self) -> None:
        if not captions.lines(self.sequence):
            self.say("There are no captions on the timeline.")
            return
        f, _ = QFileDialog.getSaveFileName(self, "Save the captions", f"{self.sequence.name}.srt", ";;".join(f"{n} (*.{k})" for k, n in captions.FORMATS.items()))
        if f:
            self.save_captions(f)

    def save_captions(self, path: str) -> None:
        lines = captions.lines(self.sequence)
        try:
            captions.write(path, lines)
        except (OSError, ValueError) as e:
            self.say(f"The captions weren't saved: {e}")
            return
        self.say(f"{len(lines)} caption{'s' * (len(lines) != 1)} saved.")

    def ask_speech(self) -> None:
        from .. import smart
        if not (smart.runtime_found() and smart.found("speech")):
            self.say("This needs the smart tool that writes down speech: get it from the Smart tools in Settings.")
            return
        from ..smart import languages
        box = Dialog(self, "Captions from what is said", theme.THEME)
        grid = AskGrid(box.body)
        which = grid.put("Language", QComboBox())
        which.addItem("Find out", None)
        for code, name in sorted(languages.LANGUAGES.items(), key=lambda x: x[1]):
            which.addItem(str(name).capitalize(), code)
        self._ask(box, grid, "Write them", lambda: self.caption_speech(which.currentData()))

    def caption_speech(self, language: str | None = None) -> None:
        """Writes down what is said on the timeline, with the smart tool for speech."""
        from .. import cancel
        from ..sound import model
        s, sound = self.sequence, self._sounding(rate=16000)
        most = 42 if s.width >= s.height else 22

        def work(job: Job) -> list[captions.Line]:
            src = sound(job)
            x = model.Timeline(src).frames(0, len(src)).mean(1).astype(np.float32)

            def progress(a: float, b: float) -> None:
                if job.stopping:
                    raise cancel.Cancelled
                job.progress.emit(0.8 + 0.2 * a / max(b, 1))
            return captions.short(captions.heard(x, language, progress), most)
        self._run("Writing down what is said…", work, lambda lines: self._put_captions(lines) if lines else self.say("Nothing was said, as far as the tool can hear."), stops=True)

    def choose_look(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "Choose a look", "", "Looks (*.cube);;Every file (*)")
        if f:
            self.use_look(f)

    def use_look(self, path: str) -> None:
        try:
            grade.table({}, path)
        except (OSError, ValueError) as e:
            self.say(str(e))
            return
        self._pictures("Look", lambda c: replace(c, look=path))

    # ---------------------------------------------------------------- making files

    def ask_export(self) -> None:
        from . import export, exportbox
        if not self.sequence.end:
            self.say("There is nothing on the timeline yet.")
            return
        threading.Thread(target=export.encoders, daemon=True).start()  # takes 2 s the first time, gone before Export is clicked
        box = Dialog(self, "Export", theme.THEME)
        grid = AskGrid(box.body, 500)
        settings = self.settings or presets.store()

        def told(ok: bool) -> None:
            if hasattr(box, "ok"):
                box.ok.setEnabled(ok)
                QTimer.singleShot(0, box, box.hug)  # rows came or went
        box.rows = rows = exportbox.ExportBox(grid, self.sequence, exportbox.last(settings), told)
        what = QComboBox()
        if self.timeline.marks != (None, None):
            grid.put("What", what)
            what.addItems(["From in to out", "All of it"])

            def part() -> None:
                a, b = self.marks() if what.currentIndex() == 0 else (0, self.sequence.end)
                rows.of(b - a)
            what.activated.connect(part)
            part()
        grid.put("", rows.said)
        box.then = then = QCheckBox("Open its folder when it's done")
        then.setChecked(settings.value(FOLDER_KEY, False, bool))
        resets.on(then, False)
        grid.put("", then)

        def do() -> None:
            p = rows.preset()
            name = self.path.stem if self.path else self.sequence.name
            f, _ = QFileDialog.getSaveFileName(self, "Export", str((self.path.parent if self.path else Path.home() / "Videos") / f"{name}.{p.container}"), f"*.{p.container}")
            if f:
                exportbox.remember(settings, p)
                settings.setValue(FOLDER_KEY, then.isChecked())
                a, b = self.marks() if what.count() and what.currentIndex() == 0 else (0, self.sequence.end)
                self.export(p, f, a, b, then.isChecked())
        self._ask(box, grid, "Export…", do)
        box.hug()

    def export(self, preset: Any, out: str, a: int = 0, b: int | None = None, folder: bool = False) -> Job:
        """Makes a file of the sequence as it is now; editing goes on meanwhile. `folder`: shows the file in its folder once it is made."""
        from . import export
        p, s = self.project, self.sequence
        self.stop()
        t = time.perf_counter()

        def work(job: Job) -> list[str]:
            return export.export(p, s, preset, Path(out), a, b, job.progress.emit, lambda: job.stopping)

        def done(said: list[str]) -> None:
            n = (b if b is not None else s.end) - a
            took = time.perf_counter() - t
            self.say(" ".join([f"{Path(out).name} is ready ({took:.0f} s, {float(n / s.rate) / max(took, 0.01):.1f} times as fast as playing).", *(said or [])]))
            if folder:
                made = Path(out)
                if preset.pictures:  # they are in a folder of their own
                    made = made.with_suffix("") if made.suffix.lower() == ".png" else made
                    made /= f"{made.name}-00001.png"
                reveal.reveal(made)
        return self._run(f"Making {Path(out).name}…", work, done, stops=True)

    def choose_still(self) -> None:
        f, _ = QFileDialog.getSaveFileName(self, "Save this picture", "Picture.png", "PNG (*.png);;JPEG (*.jpg)")
        if f:
            from . import export
            p, s, at = self.project, self.sequence, min(self.head, self.sequence.end - 1)  # from the files, not their smaller copies
            self._run("Saving the picture…", lambda job: export.still(p, s, at, Path(f)), lambda said: self.say(" ".join(["Saved.", *(said or [])])))

    # ---------------------------------------------------------------- closing

    def closeEvent(self, e) -> None:
        if self._gone:
            return super().closeEvent(e)
        if self.project != self.saved and self.isVisible() and not self._leave():
            e.ignore()
            return
        if any(j.stops for j in self._jobs) and self.isVisible() and ask.choose(
                self, "Video editor", "A file is still being made. Stop it and close?", (("Keep going", "cancel"), ("Stop and close", "stop"))) != "stop":
            e.ignore()
            return
        self.stop()
        self._gone = True
        self._drop_autosave()
        self.stop_jobs()
        for job in list(self._jobs):
            job.wait(60000)
        self.playback.close()
        self.renderer.close()
        self.thumbs.close()
        self.proxies.close()
        self.sounds.close()
        self.heard = ses.State()
        self.timeline.waves = lambda c: None
        self.timeline._waves.clear()
        gc.collect()  # the sound's files are still mapped until then
        shutil.rmtree(self.scratch, ignore_errors=True)
        with contextlib.suppress(RuntimeError):
            QGuiApplication.styleHints().colorSchemeChanged.disconnect(self._follow_theme)
        super().closeEvent(e)

    def _leave(self) -> bool:
        """Asks what to do with changes that weren't saved; whether the window may go."""
        answer = ask.save_first(self, f"Save the changes to {self.path.name if self.path else 'the project'}?", "Save…")
        if answer == "save":
            self.save_again()
            return self.project == self.saved
        return answer == "discard"


def open_video(path: str | None = None) -> VideoWindow:
    """A video editor window, brought to the front, with `path` (a project, or a file to begin with) opened in it."""
    win = VideoWindow(path)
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
    open_video(args[0] if args else None)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
