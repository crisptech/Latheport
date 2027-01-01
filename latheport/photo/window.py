"""The photo editor: a picture of layers with its tools, colours and settings round it.

The layers live in pixport's Canvas (compiled, see latheport/photo/document.py); this window turns what is clicked into
steps on it. Everything slow (opening, saving, filters, a new size) runs on a thread of its own: a save reads a snapshot,
so painting goes on meanwhile.

    python -m latheport --photo [picture]
"""

from __future__ import annotations

import atexit
import contextlib
import io
import json
import math
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import (
    QEvent,
    QMimeData,
    QPointF,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QGuiApplication,
    QImage,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import ask, textsize, theme
from ..chrome import CaptionButtons, Dialog, Frameless
from . import (
    adjust,
    document,
    drawn,
    effects,
    icons,
    linked,
    newbox,
    panels,
    tools,
    whole,
)
from . import steps as taken
from .document import FULL, PhotoError, Picture, Selection, note_of, to_type
from .steps import recorded
from .view import View

_OPEN: list[PhotoWindow] = []
_CLIPBOARD: dict[str, Any] = {}  # what Copy took, at its full depth: token, pixels, left, top, linear
LAYER_MIME = "application/x-latheport-photo"
PICTURES = ("psd psb lpphoto png jpg jpeg tif tiff webp avif heic heif jxl bmp gif tga exr hdr xcf ico dng cr2 cr3 crw nef arw "
            "raf rw2 orf pef srw dcr kdc mrw x3f jp2 qoi ppm pgm pnm pcx dds")
SIDE = 272  # pixels, the panels' width


class Job(QThread):
    """Work off the window's thread: work(progress) gives what `done` gets."""
    progress = Signal(float)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, work: Callable[[Callable[[float], None]], Any]) -> None:
        super().__init__()
        self.work = work

    def run(self) -> None:
        try:
            self.done.emit(self.work(self.progress.emit))
        except MemoryError:
            self.failed.emit("There isn't enough memory for that")
        except Exception as e:  # noqa: BLE001 - every failure is shown in the window
            self.failed.emit(str(e) or type(e).__name__)


class PhotoWindow(Frameless, QWidget):
    def __init__(self, path: str | None = None) -> None:
        super().__init__()
        self._runs = 0  # changes of one thing in a row are one step while this stays the same
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Photo editor - Latheport")
        self.resize(1360, 860)
        self.setMinimumSize(900, 630)
        self.setAcceptDrops(True)
        self.picture: Picture | None = None
        self.layer: int | None = None
        self.on_mask = False
        self.colours: list[list[float]] = [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]  # sRGB, front and back
        self.thumbs = panels.Thumbs(self)
        self.dirty = False
        self._jobs: list[Job] = []
        self._busy = ""  # what must be over before anything else is changed
        self._filtering: Job | None = None
        self._gone = False
        self.recording: list | None = None  # the steps written down so far
        self.deep = 0  # inside a step: what it does isn't one of its own
        self.playing = False
        self._told_colours: list | None = None
        self._redrawing: int | None = None  # the layer whose file is being read
        self._again = False  # a filter's setting changed while it was being worked out
        self._bars: tuple[Any, np.ndarray] | None = None
        self._note = ""
        self._before: tools.Tool | None = None  # to go back to when a transform is over
        self.actions_: dict[str, tuple[QAction, str]] = {}
        self._late = QTimer(self, singleShot=True, interval=40)
        self._late.timeout.connect(self._refresh)
        self._build()
        self.frameless(self.header, self.caption)
        self.set_dark(theme.is_dark())
        _OPEN.append(self)
        self.destroyed.connect(lambda *_: _OPEN.remove(self) if self in _OPEN else None)
        if QGuiApplication.instance() is not None:
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_theme)
        self.use_tool(self.tools["Brush"])
        self._refresh()
        if path:
            self.open(path)

    # ---------------------------------------------------------------- the window's parts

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
        self.menus: dict[str, QMenu] = {}
        for title, rows in (*self._menus(), ("Steps", [])):
            b = QToolButton()
            b.setObjectName("tool")
            b.setText(title)
            b.setPopupMode(QToolButton.InstantPopup)
            menu = QMenu(b)
            self._fill(menu, rows)
            menu.aboutToShow.connect(self._enable if rows else self._steps_menu)
            b.setMenu(menu)
            self.menus[title] = menu
            bar.addWidget(b)
        self.title = QLabel("")
        self.title.setObjectName("title")
        self.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.title.setAlignment(Qt.AlignCenter)
        bar.addWidget(self.title, 1)
        self.caption = CaptionButtons(theme.THEME)
        self.caption.closing.connect(self.close)
        bar.addWidget(self.caption)
        root.addWidget(self.header)
        self.options = panels.OptionBar(self)
        self.options.setObjectName("options2")
        self.options.setAttribute(Qt.WA_StyledBackground)
        root.addWidget(self.options)

        self.view = View()
        self.view.moved.connect(self._place)
        self.view.pointed.connect(self._pointed)
        self.tools: dict[str, tools.Tool] = {t.name: t(self) for t in (*tools.TOOLS, tools.Transform)}
        strip = panels.ToolStrip()
        strip.setObjectName("strip")
        strip.setAttribute(Qt.WA_StyledBackground)
        self.tool_buttons: dict[str, QToolButton] = {}
        for t in tools.TOOLS:
            b = QToolButton()
            b.setObjectName("tool")
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setFixedSize(34, 32)
            b.setIconSize(QSize(20, 20))
            b.setToolTip(f"<b>{t.name}</b> ({t.letter})<br>{t.tip}")
            b.setAccessibleName(t.name)
            b.clicked.connect(lambda _=False, n=t.name: self.use_tool(self.tools[n]))
            self.tool_buttons[t.name] = b
            strip.add(b)
            QShortcut(QKeySequence(t.letter), self, lambda n=t.name: self.use_tool(self.tools[n]))
            if t is tools.Move:
                b = QToolButton()
                b.setObjectName("tool")
                b.setCheckable(True)
                b.setAutoExclusive(True)
                b.setFixedSize(34, 32)
                b.setIconSize(QSize(20, 20))
                b.setToolTip(f"<b>Transform</b> (Ctrl+T)<br>{tools.Transform.tip}")
                b.setAccessibleName("Transform")
                b.clicked.connect(self.transform)
                self.tool_buttons["Transform"] = b
                strip.add(b)

        side = QWidget()
        side.setObjectName("sidebar")
        side.setAttribute(Qt.WA_StyledBackground)
        col = QVBoxLayout(side)
        col.setContentsMargins(12, 10, 12, 10)
        col.setSpacing(10)
        self.colour_panel = panels.ColourPanel(self)
        self.settings = panels.SettingsPanel(self)
        self.layers_panel = panels.LayersPanel(self)
        col.addWidget(self.colour_panel)
        split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(9)
        split.addWidget(self.settings)
        split.addWidget(self.layers_panel)
        split.setSizes([312, 280])  # a whole curve at 800 lines, all of Levels at 900
        split.setStretchFactor(0, 0)
        split.setStretchFactor(1, 1)  # what a taller window has to spare goes to the layers
        self.settings.setMinimumHeight(90)
        self.layers_panel.setMinimumHeight(220)
        col.addWidget(split, 1)
        side.setFixedWidth(SIDE)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(strip)
        body.addWidget(self.view, 1)
        self.start = QWidget(self.view)  # an empty window's two ways to begin
        self.start.setObjectName("start")
        start, beside = QVBoxLayout(self.view), QHBoxLayout(self.start)
        beside.setContentsMargins(0, 0, 0, 0)
        beside.setSpacing(8)
        for words, slot in (("New…", self.ask_new), ("Open…", self.choose_file)):
            b = QPushButton(words)
            b.setMinimumWidth(104)
            b.clicked.connect(lambda _=False, slot=slot: slot())
            beside.addWidget(b)
        beside.itemAt(1).widget().setObjectName("primary")
        start.setContentsMargins(0, 0, 0, 24)
        start.addWidget(self.start, 0, Qt.AlignCenter)
        body.addWidget(side)
        root.addLayout(body, 1)

        foot = QWidget()
        foot.setObjectName("foot")
        foot.setAttribute(Qt.WA_StyledBackground)
        bar = QHBoxLayout(foot)
        bar.setContentsMargins(14, 2, 8, 2)
        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.place = QLabel("")
        self.place.setObjectName("status")
        bar.addWidget(self.status, 1)
        bar.addWidget(self.place)
        for text, tip, slot in (("−", "Smaller (Ctrl+-)", lambda: self.view.step_zoom(-1)), ("100 %", "One pixel to one (Ctrl+1)", lambda: self.view.zoom_to(1)),
                                ("+", "Bigger (Ctrl++)", lambda: self.view.step_zoom(1)), ("Whole", "All of it (Ctrl+0)", lambda: self.view.whole())):
            b = QToolButton()
            b.setObjectName("tool")
            b.setText(text)
            b.setToolTip(tip)
            b.setAccessibleName(tip.split(" (")[0])
            b.clicked.connect(slot)
            bar.addWidget(b)
            if text == "100 %":
                self.zoom_button = b
                b.setMinimumWidth(62)
        root.addWidget(foot)
        for keys, slot in (("Ctrl+=", lambda: self.view.step_zoom(1)), ("X", self.swap_colours), ("D", self.plain_colours), ("/", lambda: self.set_keep(None)),
                           ("Alt+Backspace", lambda: self.fill_with(0)), ("Ctrl+Backspace", lambda: self.fill_with(1)), ("Ctrl+Shift+Z", self.redo)):
            QShortcut(QKeySequence(keys), self, slot)

    def _menus(self) -> tuple:
        """(title, rows) of each menu. A row: (words, keys, what it does, what it needs) or None for a line, or
        (words, rows) for a menu in the menu. needs: "" nothing, "p" a picture, "l" a layer, "x" a layer with pixels,
        "s" a selection, "m" a mask."""
        def adjustments():
            return [(panels.title_of(k.title).replace("&", "&&"), "", lambda n=n: self.add_adjustment(n), "p") for n, k in adjust.KINDS.items()]

        def filters():
            rows: list = []
            for g in effects.GROUPS:
                rows.append((g, [(f.title + "…" * bool(f.fields), "", lambda n=n: self.add_filter(n), "x") for n, f in effects.FILTERS.items() if f.group == g]))
            return rows
        return (
            ("File", [("New…", "Ctrl+N", self.ask_new, ""), ("Open…", "Ctrl+O", self.choose_file, ""),
                      ("Put a picture in as a layer…", "", self.choose_layer, "p"), ("Link a picture as a layer…", "", lambda: self.choose_layer(True), "p"), None, ("Save", "Ctrl+S", self.save_again, "p"),
                      ("Save as…", "Ctrl+Shift+S", self.choose_save, "p"), None, ("Close", "Ctrl+W", self.close, "")]),
            ("Edit", [("Undo", "Ctrl+Z", self.undo, "p"), ("Redo", "Ctrl+Y", self.redo, "p"), None, ("Cut", "Ctrl+X", self.cut, "x"), ("Copy", "Ctrl+C", self.copy, "l"),
                      ("Copy all layers", "Ctrl+Shift+C", lambda: self.copy(True), "p"), ("Paste", "Ctrl+V", self.paste, ""), ("Clear", "Delete", self.erase, "x"), None,
                      ("Fill with the front colour", "", lambda: self.fill_with(0), "l"), ("Fill with the back colour", "", lambda: self.fill_with(1), "l"), None,
                      ("Remove and fill the gap", "Shift+Backspace", self.fill_gap, "s"), ("Transform", "Ctrl+T", self.transform, "x")]),
            ("Picture", [("Size…", "Ctrl+Alt+I", self.ask_size, "p"), ("Canvas size…", "Ctrl+Alt+C", self.ask_canvas, "p"), ("Cut to the selection", "", self.crop_to_selection, "s"), None,
                         ("Turn right", "", lambda: self.turn("right"), "p"), ("Turn left", "", lambda: self.turn("left"), "p"), ("Turn upside down", "", lambda: self.turn("half"), "p"),
                         ("Mirror left to right", "", lambda: self.turn("across"), "p"), ("Mirror top to bottom", "", lambda: self.turn("down"), "p"), None,
                         ("Depth", [(f"{b} bits a channel", "", lambda b=b: self.change_depth(b), "p") for b in (8, 16, 32)]), None, ("Flatten all layers", "", self.flatten, "p")]),
            ("Layer", [("New layer", "Ctrl+Shift+N", self.new_layer, "p"), ("Duplicate", "Ctrl+J", self.duplicate, "l"), ("New adjustment", adjustments()),
                       ("Colour fill", "", self.add_fill, "p"), ("Style", [(t, "", lambda k=k: self.add_style(k), "l") for k, t in drawn.TITLES.items()]), None,
                       ("Mask", [("Show everything", "", lambda: self.add_mask("all"), "l"), ("Hide everything", "", lambda: self.add_mask("none"), "l"),
                                 ("Show what is selected", "", lambda: self.add_mask("selection"), "s"), None, ("Use it or not", "", lambda: self.toggle_mask(self.layer), "m"), ("Change its outline", "", self.change_outline, "m"),
                                 ("Make it part of the pixels", "", self.apply_mask, "m"), ("Take it away", "", self.drop_mask, "m")]),
                       ("Clip to the layer below", "Ctrl+Alt+G", self.toggle_clip, "l"), ("Group", "Ctrl+G", self.group, "l"), ("Ungroup", "Ctrl+Shift+G", self.ungroup, "l"), None,
                       ("Up", "Ctrl+]", lambda: self.step_layer(1), "l"), ("Down", "Ctrl+[", lambda: self.step_layer(-1), "l"), None, ("Turn into pixels", "", self.to_pixels, "l"),
                       ("Merge with the layer below", "Ctrl+E", self.merge_down, "l"), ("Merge what is shown into a new layer", "Ctrl+Alt+Shift+E", self.stamp_visible, "p"), None,
                       ("Delete", "", self.delete_layers, "l")]),
            ("Select", [("All", "Ctrl+A", self.select_all, "p"), ("Nothing", "Ctrl+D", self.select_nothing, "s"), ("Invert selection", "Ctrl+Shift+I", self.select_rest, "p"),
                        ("What the layer covers", "", lambda: self.select_layer_shape(self.layer), "l"), ("By colour…", "", self.ask_range, "p"), ("The subject", "", self.select_subject, "p"), None,
                        ("Feather…", "Shift+F6", lambda: self.ask_change("feather"), "s"), ("Grow…", "", lambda: self.ask_change("grow"), "s"), ("Shrink…", "", lambda: self.ask_change("shrink"), "s"),
                        ("Edge only…", "", lambda: self.ask_change("border"), "s"), ("Smooth…", "", lambda: self.ask_change("smooth"), "s"),
                        ("Fit to fine edges (hair)…", "Ctrl+Alt+R", lambda: self.ask_change("refine"), "s")]),
            ("Filter", filters()),
            ("View", [("Bigger", "Ctrl++", lambda: self.view.step_zoom(1), "p"), ("Smaller", "Ctrl+-", lambda: self.view.step_zoom(-1), "p"), ("One pixel to one", "Ctrl+1", lambda: self.view.zoom_to(1), "p"),
                      ("Whole picture", "Ctrl+0", lambda: self.view.whole(), "p")]),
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
        p = self.picture
        n = p.layer(self.layer) if p and self.layer is not None else None
        ok = {"": True, "p": p is not None, "l": n is not None, "x": n is not None and n["kind"] == "pixels", "s": p is not None and p.selection is not None,
              "m": n is not None and n["mask"]}
        for words, (a, needs) in self.actions_.items():
            a.setEnabled(ok[needs])
            if words.endswith(" bits a channel"):  # Picture, Depth: the one it has
                a.setCheckable(True)
                a.setChecked(p is not None and p.bits == int(words.split()[0]))
            if words == "Undo":
                said = p.canvas.steps()[0] if p else []
                a.setEnabled(bool(said))
                a.setText(f"Undo {said[-1][0].lower()}{said[-1][1:]}" if said and said[-1] else "Undo")
            elif words == "Redo":
                said = p.canvas.steps()[1] if p else []
                a.setEnabled(bool(said))
                a.setText(f"Redo {said[-1][0].lower()}{said[-1][1:]}" if said and said[-1] else "Redo")

    # ---------------------------------------------------------------- steps written down

    def _steps_menu(self) -> None:
        menu = self.menus["Steps"]
        menu.clear()
        names = list(taken.kept())
        if self.recording is None:
            menu.addAction("Record", self.record)
        else:
            menu.addAction("Stop and keep them…", self.ask_keep)
            menu.addAction("Stop and forget them", lambda: self.stop_recording(""))
        run = menu.addMenu("Run")
        away = menu.addMenu("Delete")
        for name in names:
            run.addAction(name, lambda n=name: self.play(n))
            away.addAction(name, lambda n=name: taken.forget(n))
        run.setEnabled(bool(names) and self.picture is not None and self.recording is None and not self.playing)
        away.setEnabled(bool(names))
        menu.addSeparator()
        menu.addAction("Run on files…", self.run_on_files)

    def record(self) -> None:
        self.recording, self._told_colours = [], None
        self.say("Recording: menus, adjustments, filters, styles and layers are written down. Painting and selecting by hand aren't")

    def stop_recording(self, name: str) -> None:
        """Ends the recording and keeps it under a name; forgets it without one."""
        got, self.recording = self.recording, None
        if name and got:
            taken.keep(name, got)
            self.say(f"Kept {len(got)} step{'s' * (len(got) != 1)} as {name}")
        else:
            self.say("Nothing was recorded" if name else "Not recording any more")

    def ask_keep(self) -> None:
        box = Dialog(self, "Keep these steps", theme.THEME)
        grid = panels.AskGrid(box.body)
        name = grid.put("Name", QLineEdit(f"Steps {len(taken.kept()) + 1}"))
        name.selectAll()
        self._ask(box, grid, "Keep", lambda: self.stop_recording(name.text().strip() or "Steps"))

    def play(self, name: str) -> None:
        steps = taken.kept().get(name)
        if steps and self._ready():
            self.run_steps = taken.Run(self, steps)
            self.run_steps.over.connect(lambda said: self.say(" · ".join([f"Ran {name}", *said])))
            self.run_steps.start()

    def run_on_files(self) -> None:
        self.box = taken.FilesBox(self, PhotoWindow, " ".join(f"*.{e}" for e in PICTURES.split()))
        self.box.open()

    def at_work(self) -> bool:
        """Whether something is still being worked out."""
        return bool(self._jobs or self._busy or self._filtering)

    @property
    def note(self) -> str:
        return self._note

    @recorded()
    def set_colours(self, front: list[float], back: list[float]) -> None:
        self.colours = [list(front), list(back)]
        self.colour_panel.refresh()

    @recorded()
    def use_named(self, name: str) -> None:
        """Goes to the topmost layer with this name."""
        n = next((n["id"] for n, _ in self.picture.layers() if n["name"] == name and '"made"' not in n["note"]), None)
        if n is None:
            self.say(f"There is no layer called {name}")
        else:
            self.use_layer(n)

    @recorded()
    def select_nothing(self) -> None:
        self.select(None, "Select nothing")

    def set_dark(self, dark: bool) -> None:
        t = theme.palette(dark)
        theme.THEME.update(t)
        self.setStyleSheet(
            f"PhotoWindow, QWidget#header, QWidget#options2 {{ background: {t['bg']}; }}"
            f" QWidget#options2 {{ border-bottom: 1px solid {t['border']}; }}"
            f" QWidget#options2 QLabel, QWidget#options2 QCheckBox, QWidget#options2 QWidget {{ font-size: 9pt; }}"
            f" QWidget#options2 > QWidget {{ background: transparent; }}"
            " QWidget#start { background: transparent; }"
            f" QLabel#toolname {{ font-weight: 600; background: transparent; }}"
            f" QWidget#strip {{ background: {t['bg']}; border-right: 1px solid {t['border']}; }}"
            f" QWidget#sidebar {{ background: {t['bg']}; border-left: 1px solid {t['border']}; }}"
            f" QWidget#sidebar QWidget {{ font-size: 9pt; }}"
            f" QWidget#sidebar QLabel, QWidget#sidebar QScrollArea, QWidget#sidebar QSlider, QWidget#options2 QSlider {{ background: transparent; }}"
            f" QWidget#foot {{ background: {t['bg']}; border-top: 1px solid {t['border']}; }}"
            f" QDoubleSpinBox, QSpinBox {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 6px; padding: 2px 5px; }}"
            f" QDoubleSpinBox:focus, QSpinBox:focus {{ border-color: {t['accent']}; }}"
            " QAbstractSpinBox#plain::up-button, QAbstractSpinBox#plain::down-button { width: 0; border: none; } QDialog QAbstractSpinBox { min-height: 20px; }"
            f" QPlainTextEdit {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; padding: 4px; }}"
            f" QComboBox {{ min-height: 24px; padding: 0 8px; }}"
            f" QLineEdit {{ padding: 3px 8px; }}"
            " QAbstractSpinBox QLineEdit, QComboBox QLineEdit { padding: 0; border: none; background: transparent; }"
            f" QTreeWidget {{ background: {t['surface']}; border: 1px solid {t['border']}; border-radius: 8px; outline: none; }}"
            f" QSplitter::handle {{ background: transparent; border-top: 1px solid {t['border']}; margin-top: 4px; }}"
            f" QLabel#sideTitle {{ font-weight: 600; font-size: 9.5pt; }}"
            f" QToolButton#tool {{ font-size: 9.5pt; color: {t['text']}; padding: 3px 7px; border-radius: 6px; }}"
            f" QToolButton#tool:hover {{ background: {t['accent_soft']}; }} QToolButton#tool:pressed {{ color: {t['accent']}; background: {t['accent_soft']}; }}"
            f" QToolButton#tool:checked {{ background: {t['accent_soft']}; border: 1px solid {t['accent']}; }}"
            f" QToolButton#tool:disabled {{ color: {t['muted']}; }}"
            " QToolButton#tool::menu-indicator { image: none; width: 0; }"
            f" QLabel#title {{ font-size: 9.5pt; font-weight: 600; background: transparent; }}"
            f" QLabel#status {{ font-size: 9pt; font-weight: 400; color: {t['muted']}; background: transparent; }}")
        for name, b in self.tool_buttons.items():
            b.setIcon(icons.icon(name, t["text"]))
        self.colour_panel.set_dark(t)
        self.layers_panel.set_dark(t)
        self.view.set_dark(dark)
        self.caption.update()

    def _follow_theme(self, *_args) -> None:
        self.set_dark(theme.is_dark())

    # ---------------------------------------------------------------- saying things

    def say(self, text: str) -> None:
        """Something to know, until the next change."""
        self._note = text
        self._words()

    def tell(self, text: str) -> None:
        """Something about what the hand is doing."""
        self.status.setText(text)

    def _words(self) -> None:
        p = self.picture
        if p is None:
            self.status.setText(self._busy or self._note or "")
            self.place.setText("")
            return
        about = f"{p.size[0]} x {p.size[1]} · {p.bits} bits{' linear' if p.linear else ''}"
        if p.selection is not None:
            about += f" · {p.selection.box[2]} x {p.selection.box[3]} selected"
        first = self._busy or self._note
        self.status.setText(f"{first} · {about}" if first else about)

    def _pointed(self, x: float, y: float) -> None:
        self.place.setText(f"{math.floor(x)}, {math.floor(y)}")

    def _place(self) -> None:
        if hasattr(self, "zoom_button"):
            z = self.view.zoom * 100
            self.zoom_button.setText(f"{z:.0f} %" if z >= 10 else f"{z:.1f} %")

    # ---------------------------------------------------------------- what changed

    def changed(self, box: tuple[int, int, int, int] | None = None, pixels: bool = True) -> None:
        """After any change: the view, the styles, the panels and the title follow."""
        if self.picture is None:
            return
        self.dirty = True
        if not self.playing:
            self._note = ""
        drawn.refresh(self.picture)
        if self.layer is not None and self.picture.layer(self.layer) is None:
            self._choose_layer()
        if pixels:
            self.view.touched(box)
        if not self._late.isActive():
            self._late.start()

    def _refresh(self) -> None:
        p = self.picture
        self.layers_panel.refresh()
        self.settings.refresh()
        name = p.path.name if p and p.path else "New picture" if p else ""
        self.title.setText(f"{name}{' •' if self.dirty else ''}")
        self.setWindowTitle(f"{name} - Photo editor - Latheport" if name else "Photo editor - Latheport")
        self._words()
        self._enable()

    def _choose_layer(self) -> None:
        """The topmost layer that isn't a style's or a filter's own."""
        self.layer = next((n["id"] for n, _ in self.picture.layers() if '"made"' not in n["note"]), None)
        self.on_mask = False
        self.picture.canvas.work_on(self.layer)

    def step(self, said: str, same: str = "") -> None:
        self.picture.step(said, same and f"{same} {self._runs}")

    def apart(self) -> None:
        """The next change is a step of its own."""
        self._runs += 1

    def _ready(self) -> bool:
        """Whether a change can be made now."""
        if self.picture is None:
            return False
        if self._busy:
            self.say(f"{self._busy} Wait for it first")
            return False
        t = self.view.tool
        if isinstance(t, tools.Transform) and t.corners:
            t.done(self.view)
        return True

    def writable(self, remade: bool = False) -> bool:
        """Whether the layer in use can be painted on; says why not. remade: it is only moved about, so text and shapes do."""
        if not self._ready():
            return False
        n = self.picture.layer(self.layer) if self.layer is not None else None
        if n is None:
            self.say("Choose a layer first")
            return False
        if not n["shown"]:
            self.say("This layer is hidden")
            return False
        note = note_of(n)
        if self.on_mask and n["mask"] and not remade:
            if "vector" in note:
                self.say("This mask is made from an outline. To paint on it, use Layer, Turn into pixels")
            return "vector" not in note
        if n["kind"] != "pixels":
            self.say("This layer has no pixels: choose another one, or add one")
            return False
        if drawn.kind_of(note) and not (remade and self.picture.selection is None):
            self.say("This layer follows its file. To paint on it, use Layer, Turn into pixels" if "file" in note
                     else "Text and shapes are changed at the side. To paint on them, use Layer, Turn into pixels")
            return False
        if "filters" in note:
            self.say("This layer has filters that can still be changed. To paint on it, use Layer, Turn into pixels")
            return False
        return True

    # ---------------------------------------------------------------- work on threads

    def _run(self, words: str, work: Callable, done: Callable[[Any], None], holds: bool = True, failed: Callable[[], None] | None = None) -> None:
        """Does `work` on a thread and gives what it made to `done` here. holds: nothing is changed until it is over."""
        job = Job(work)
        if holds:
            self._busy = words
        self.tell(words)
        job.progress.connect(lambda f: self.tell(f"{words} {f:.0%}"))

        def over(ok: bool, got: Any) -> None:
            if holds:
                self._busy = ""
            self._words()
            if ok:
                done(got)
            else:
                if failed:
                    failed()
                self.say(got)
            self._refresh()
        job.done.connect(lambda got: over(True, got))
        job.failed.connect(lambda why: over(False, why))
        job.finished.connect(lambda: self._jobs.remove(job))
        self._jobs.append(job)
        job.start()

    def wait(self, ms: int = 60000) -> None:
        """Until every job is over, with what comes after it."""
        for job in list(self._jobs):
            job.wait(ms)
        QApplication.processEvents()
        QApplication.processEvents()

    # ---------------------------------------------------------------- files

    def choose_file(self) -> None:
        names = " ".join(f"*.{e}" for e in PICTURES.split())
        f, _ = QFileDialog.getOpenFileName(self, "Open a picture", str(self.picture.path.parent) if self.picture and self.picture.path else "", f"Pictures ({names});;Every file (*)")
        if f:
            self.open(f)

    def open(self, path: str) -> None:
        """Opens a picture here; in another window when there is one here already."""
        if self.picture is not None:
            open_photo(path)
            return
        if self._busy:
            return
        name = Path(path).name
        self._run(f"Opening {name}…", lambda progress: Picture.open(path, progress), self.show_picture)

    def show_picture(self, p: Picture) -> None:
        self.picture = p
        self.start.hide()
        self.dirty = False
        self.thumbs.clear()
        self._bars = None
        self._note = " · ".join(p.told)
        rows = p.canvas.layers()
        if p.path is not None and linked.is_raw(p.path) and len(rows) == 1 and not rows[0]["note"]:  # it can be developed anew
            p.canvas.set(rows[0]["id"], note=json.dumps({"file": linked.about(p.path), "at": list(rows[0]["at"])}))
        self._look()
        self._choose_layer()
        self.view.show_picture(p)
        self.view.use_cursor()
        self._refresh()

    def _look(self) -> None:
        """How this picture's numbers are shown: linear light with the sRGB curve, a profile as this screen needs it."""
        c = self.picture.canvas
        self._shown: Callable[[np.ndarray], np.ndarray] = lambda x: x
        if self.picture.linear:
            from pixport.image import linear_to_srgb
            t = linear_to_srgb(np.linspace(0, 1, c.TABLE, dtype=np.float32))
            c.look("tables", np.tile(np.asarray(t, np.float32), (3, 1)))
            self._shown = lambda x: np.asarray(linear_to_srgb(np.clip(x, 0, 1)), np.float32)
            return
        table = profile_cube(self.picture.icc)
        c.look("cube", table) if table is not None else c.look()

    def ask_new(self) -> None:
        box = Dialog(self, "New picture", theme.THEME)
        lay = QHBoxLayout(box.body)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        side = QVBoxLayout()
        side.setContentsMargins(20, 10, 0, 20)
        lay.addLayout(side)
        form = QWidget()
        lay.addWidget(form, 1)
        grid = panels.AskGrid(form, 440)
        box.rows = got = newbox.NewBox(side, grid, self.colours[1])

        def make() -> None:
            colour = got.paper.currentData()
            colour = tuple(self.colours[1]) if colour == "back" else colour
            self.new(got.w.value(), got.h.value(), got.depth.currentData(), colour, got.dpi.value())
        self._ask(box, grid, "Create", make)

    def new(self, w: int, h: int, bits: int = 8, paper=(1.0, 1.0, 1.0), dpi: float = 72.0) -> None:
        if self.picture is not None:
            open_photo().new(w, h, bits, paper, dpi)
            return
        try:
            p = Picture.new(w, h, bits, paper and tuple(paper), dpi)
        except (PhotoError, MemoryError) as e:
            self.say(str(e) or "There isn't enough memory for that")
            return
        p.linear = bits == 32
        self.show_picture(p)

    def _ask(self, box: Dialog, grid: panels.AskGrid, words: str, do: Callable[[], None]) -> None:
        """Adds Cancel and a button that does it, and shows the box."""
        grid.buttons(box, words, do)
        self.box = box
        box.open()

    def save_again(self) -> None:
        p = self.picture
        if p.path is not None and p.path.suffix.lower() in (".psd", ".psb", ".lpphoto"):
            self.save(str(p.path))
        else:
            self.choose_save()

    def choose_save(self) -> None:
        p = self.picture
        one = sum(1 for _ in p.layers()) == 1
        was = p.path or Path("Picture.png")
        ext = document.SAME.get(was.suffix.lower().lstrip("."), was.suffix.lower().lstrip("."))
        kind = next((k for k in document.KINDS if k.ext == (ext if one else "lpphoto")), document.KINDS[0])
        f, chosen = QFileDialog.getSaveFileName(self, "Save the picture", str(was.with_suffix(f".{kind.ext}")), document.FILTERS, kind.filter)
        if f:
            if not Path(f).suffix:
                f += "." + next((k.ext for k in document.KINDS if k.filter == chosen), "png")
            self.save(f)

    def save(self, path: str) -> None:
        """Saves a snapshot on a thread: painting goes on. Its layers go into a .lpphoto, .psd or .psb."""
        p = self.picture
        if not self._ready():
            return
        try:
            kind = document.kind_of(path)
        except PhotoError as e:
            self.say(str(e))
            return
        copy = document.snapshot(p)
        at = len(p.canvas.steps()[0]), p.canvas.steps()[0][-1:]
        layered = kind.ext in ("psd", "psb", "lpphoto")

        def done(said: list[str]) -> None:
            if layered or sum(1 for _ in p.layers()) == 1:
                p.path = Path(path)
                self.dirty = (len(p.canvas.steps()[0]), p.canvas.steps()[0][-1:]) != at
            self.say(" · ".join([f"Saved {Path(path).name}", *said]))
        self._run(f"Saving {Path(path).name}…", lambda progress: document.save(copy, path, progress), done, holds=False)

    def choose_layer(self, link: bool = False) -> None:
        names = " ".join(f"*.{e}" for e in PICTURES.split())
        f, _ = QFileDialog.getOpenFileName(self, "Put a picture in as a layer", "", f"Pictures ({names});;Every file (*)")
        if f:
            self.place_file(f, link)

    @recorded()
    def place_file(self, path: str, link: bool = False) -> None:
        """Another picture, mixed into one layer, in the middle of this one. link: the layer follows the file."""
        if not self._ready():
            return
        p = self.picture
        if link or linked.is_raw(path):
            s, bits, light = linked.about(path), p.bits, p.linear

            def placed(x: np.ndarray) -> None:
                from PySide6.QtGui import QTransform
                left, top = (p.size[0] - x.shape[1]) // 2, (p.size[1] - x.shape[0]) // 2
                n = self.add_pixels(x, left, top, Path(path).stem, "Link a picture")
                at = list(p.layer(n)["at"])
                p.canvas.set(n, note=json.dumps({"file": {**s, "matrix": drawn.numbers(QTransform.fromTranslate(left, top))}, "at": at}))
                self._refresh()
            self._run(f"Opening {Path(path).name}…", lambda progress: linked.pixels(s, bits, light), placed)
            return

        def work(progress):
            q = Picture.open(path, progress)
            return self._for_here(q.flat(), q.bits, q.linear)

        def done(x: np.ndarray) -> None:
            self.add_pixels(x, (p.size[0] - x.shape[1]) // 2, (p.size[1] - x.shape[0]) // 2, Path(path).stem, "Put in a picture")
        self._run(f"Opening {Path(path).name}…", work, done)

    def _for_here(self, x: np.ndarray, bits: int, linear: bool) -> np.ndarray:
        """Samples of another picture as this one's."""
        p = self.picture
        if (bits, linear) == (p.bits, p.linear):
            return x
        f = x.astype(np.float32) / FULL[bits]
        if linear != p.linear:
            from pixport.image import linear_to_srgb, srgb_to_linear
            f[..., :3] = srgb_to_linear(f[..., :3]) if p.linear else linear_to_srgb(np.clip(f[..., :3], 0, 1))
        return to_type(f, p.bits)

    # ---------------------------------------------------------------- colours

    def shown(self, x: np.ndarray) -> np.ndarray:
        """Colours of the picture as sRGB, for swatches and small pictures."""
        return self._shown(np.asarray(x, np.float32)) if self.picture is not None else x

    def working(self, c) -> list[float]:
        """An sRGB colour in the picture's own numbers."""
        if self.picture is not None and self.picture.linear:
            from pixport.image import srgb_to_linear
            return [float(v) for v in srgb_to_linear(np.array(c[:3], np.float32))]
        return [float(v) for v in c[:3]]

    @property
    def fore(self) -> tuple[float, float, float]:
        return tuple(self.working(self.colours[0]))

    @property
    def back(self) -> tuple[float, float, float]:
        return tuple(self.working(self.colours[1]))

    def fore_list(self) -> list[float]:
        return list(self.fore)

    def set_colour(self, c, back: bool = False) -> None:
        self.colours[1 if back else 0] = [float(v) for v in c[:3]]
        self.colour_panel.refresh()

    def swap_colours(self) -> None:
        self.colours.reverse()
        self.colour_panel.refresh()

    def plain_colours(self) -> None:
        self.colours = [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0]]
        self.colour_panel.refresh()

    def pick(self, at: QPointF, back: bool = False, size: int = 1) -> None:
        """Takes the colour at a point, the mean of size x size pixels."""
        p = self.picture
        x, y = math.floor(at.x()) - size // 2, math.floor(at.y()) - size // 2
        x0, y0, x1, y1 = max(0, x), max(0, y), min(p.size[0], x + size), min(p.size[1], y + size)
        if x1 <= x0 or y1 <= y0:
            return
        x = p.canvas.flat(x0, y0, x1 - x0, y1 - y0)
        a = x[..., 3:]
        if a.sum() > 0:
            self.set_colour(self.shown((x[..., :3] * a).sum((0, 1)) / a.sum()).tolist(), back)

    def sample(self, everything: bool, box: tuple[int, int, int, int] | None = None) -> np.ndarray | None:
        """Pixels to look at (for the wand, say): of the picture or of the layer in use."""
        p = self.picture
        box = box or (0, 0, *p.size)
        if everything:
            return to_type(p.canvas.flat(*box), p.bits)
        n = p.layer(self.layer) if self.layer is not None else None
        if n is None or n["kind"] != "pixels":
            self.say("This layer has no pixels: choose another one, or look at all layers")
            return None
        return p.canvas.get(self.layer, *box)

    # ---------------------------------------------------------------- tools

    def use_tool(self, tool: tools.Tool) -> None:
        self.view.use_tool(tool)
        self.options.show_tool(tool)
        b = self.tool_buttons.get(tool.name)
        if b is not None and b.isCheckable():
            b.setChecked(True)
        self.tell(tool.tip)

    def set_option(self, key: str, value: Any) -> None:
        tool = self.view.tool
        if key in tool.v:
            tool.v[key] = value
            self.options.refresh(key, value)

    def transform(self) -> None:
        tool = self.tools["Transform"]
        if self.view.tool is tool:
            return
        before = self.view.tool
        before.leave(self.view)
        if not tool.begin(self.view):
            self.tool_buttons[before.name].setChecked(True)  # a click had lit Transform
            return
        self._before = before
        self.use_tool(tool)

    def tool_done(self) -> None:
        """A transform is over: back to the tool before it."""
        before, self._before = self._before, None
        if before is not None and self.view.tool is self.tools["Transform"]:
            self.use_tool(before)

    def remade(self, number: int, m, size: tuple[int, int], at: tuple[int, int]) -> None:
        """A layer was transformed: text, shapes and files are drawn again from their settings, sharp at their new size, and
        its mask goes along."""
        from PySide6.QtGui import QTransform
        p = self.picture
        n = p.layer(number)
        m = QTransform.fromTranslate(-at[0], -at[1]) * m  # from the picture to the picture
        if p.selection is None and n["mask"]:
            drawn.warp_mask(p, number, m)
            n = p.layer(number)
        note = drawn.settled(n)
        if what := drawn.kind_of(note):
            s = {**note[what], "matrix": drawn.numbers(drawn.matrix_of(note[what]) * m)}
            try:
                drawn.draw(p, number, what, s)
            except PhotoError as e:  # the file is gone: what was transformed stays
                p.canvas.set(number, note=json.dumps({**note_of(n), what: s, "at": list(n["at"])}))
                self.say(str(e))

    # ---------------------------------------------------------------- undo

    def undo(self) -> None:
        self._back(False)

    def redo(self) -> None:
        self._back(True)

    def _back(self, again: bool) -> None:
        p = self.picture
        if p is None:
            return
        t = self.view.tool
        if isinstance(t, tools.Transform) and t.corners and not again:
            t.cancel()
            return
        if not self._ready():
            return
        size = p.size
        said = p.redo() if again else p.undo()
        if said is None:
            return
        self.dirty = True
        self._note = ""
        if self.layer is None or p.layer(self.layer) is None:
            self._choose_layer()
        elif self.on_mask and not p.layer(self.layer)["mask"]:
            self.on_mask = False
        self.view._moved() if p.size != size else self.view.touched()
        self.view.selection_changed()
        self._refresh()

    # ---------------------------------------------------------------- layers

    def use_layer(self, number: int | None) -> None:
        if number == self.layer or self.picture is None:
            return
        t = self.view.tool
        if isinstance(t, tools.Transform) and t.corners:
            t.done(self.view)
        if self.recording is not None and not self.deep and number is not None:
            taken.add(self, "use_named", [self.picture.layer(number)["name"]], {}, "all")
        self.layer, self.on_mask = number, False
        self.picture.canvas.work_on(number)
        self._bars = None
        self._note = ""
        if not self._late.isActive():
            self._late.start()

    def chosen(self) -> list[int]:
        """The layers chosen in the list, from the bottom up; the one in use when the list is behind."""
        now = self.layers_panel.tree.chosen()
        return now if self.layer in now else [self.layer] if self.layer is not None else []

    def use_mask(self, on: bool) -> None:
        self.on_mask = on
        self.layers_panel.tree.viewport().update()

    def keeps_alpha(self) -> bool:
        n = self.picture.layer(self.layer)
        return bool(n and note_of(n).get("keep"))

    @recorded()
    def set_keep(self, on: bool | None) -> None:
        n = self.picture.layer(self.layer) if self.picture and self.layer is not None else None
        if n is None or n["kind"] != "pixels" or not self._ready():
            return
        note = note_of(n)
        on = not note.get("keep") if on is None else on
        if bool(note.get("keep")) != on:
            self.step("Keep clear parts" if on else "Paint on clear parts")
            self._annotate(self.layer, keep=True if on else None)
            self.changed(pixels=False)

    def _annotate(self, number: int, **new: Any) -> None:
        """Changes entries of a layer's note; None takes one out."""
        note = {**note_of(self.picture.layer(number)), **new}
        note = {k: v for k, v in note.items() if v is not None}
        self.picture.canvas.set(number, note=json.dumps(note) if note else "")

    @recorded("first")
    def change_layer(self, said: str, same: str = "", **what: Any) -> None:
        if self.layer is None or not self._ready():
            return
        chosen = self.chosen()
        self.step(said, f"{same} {chosen}" if same else "")
        for n in chosen:
            self.picture.canvas.set(n, **what)
        self.changed()

    def rename(self, number: int, name: str) -> None:
        if name.strip() and name != self.picture.layer(number)["name"] and self._ready():
            self.step("Rename")
            self.picture.canvas.set(number, name=name.strip())
            self.changed(pixels=False)

    def toggle_shown(self, number: int, alone: bool = False) -> None:
        """Shows or hides a layer; alone: hides all the others beside it, and shows them again the next time."""
        if not self._ready():
            return
        p = self.picture
        if alone:
            group, _ = p.place(number)
            row = p.layer(group)["layers"] if group is not None else p.canvas.layers()
            others = [n for n in row if n["id"] != number and '"made"' not in n["note"]]
            on = not any(n["shown"] for n in others)
            self.step("Show the others" if on else "Show this layer alone")
            for n in others:
                p.canvas.set(n["id"], shown=on)
            p.canvas.set(number, shown=True)
        else:
            on = not p.layer(number)["shown"]
            self.step("Show a layer" if on else "Hide a layer")
            p.canvas.set(number, shown=on)
        self.changed()

    def _above(self) -> tuple[int | None, int]:
        """Where a new layer goes: right above the one in use, or at the top of it when it is an open group."""
        p = self.picture
        if self.layer is None:
            return None, len(p.canvas.layers())
        group, i = p.place(self.layer)
        return group, i + 1

    @recorded()
    def new_layer(self) -> int | None:
        if not self._ready():
            return None
        p = self.picture
        taken = {n["name"] for n, _ in p.layers()}
        name = next(f"Layer {i}" for i in range(1, len(taken) + 2) if f"Layer {i}" not in taken)
        group, i = self._above()
        self.step("New layer")
        self._added(p.canvas.add("pixels", name=name, group=group, index=i))
        return self.layer

    def _added(self, number: int) -> None:
        self.layer, self.on_mask = number, False
        self.picture.canvas.work_on(number)
        self.changed()

    def add_pixels(self, x: np.ndarray, left: int, top: int, name: str, said: str) -> int:
        group, i = self._above()
        self.step(said)
        n = self.picture.canvas.add("pixels", name=name, group=group, index=i)
        self.picture.canvas.put(n, left, top, np.ascontiguousarray(x))
        self._added(n)
        return n

    @recorded()
    def add_fill(self) -> None:
        if self._ready():
            group, i = self._above()
            self.step("Colour fill")
            n = self.picture.canvas.add("fill", (*self.fore, 1.0), name="Colour fill", group=group, index=i)
            self._mask_from_selection(n)
            self._added(n)

    @recorded("all")
    def change_fill(self, c) -> None:
        if self._ready():
            self.step("Colour fill", f"fill {self.layer}")
            self.picture.canvas.set_values(self.layer, "fill", (*self.working(c), 1.0))
            self.changed()

    def _mask_from_selection(self, number: int) -> None:
        sel = self.picture.selection
        if sel is not None:
            self.picture.canvas.set_mask(number, 0.0)
            self.picture.canvas.put(number, sel.x, sel.y, np.ascontiguousarray(to_type(sel.mask, self.picture.bits)[..., None]), mask=True)

    @recorded()
    def duplicate(self) -> None:
        """A copy of the chosen layers; of just what is selected when something is."""
        if not self._ready():
            return
        p = self.picture
        n = p.layer(self.layer)
        if p.selection is not None and n["kind"] == "pixels":
            got = self._taken()
            if got is None:
                self.say("Nothing of this layer is selected")
            else:
                self.add_pixels(*got, n["name"], "Copy to a new layer")
            return
        self.step("Duplicate")
        for number in self.chosen():
            old = p.layer(number)
            new = p.canvas.copy(number)
            pairs: dict[int, int] = {}
            todo = [(old, p.layer(new))]
            while todo:
                a, b = todo.pop()
                pairs[a["id"]] = b["id"]
                todo += list(zip(a.get("layers", []), b.get("layers", [])))
            drawn.relink(p, pairs)
            note = note_of(p.layer(new))
            if "filters" in note:  # its filters' source wasn't copied: the copy has their result
                self._annotate(new, filters=None)
            p.canvas.set(new, name=f"{old['name']} copy")
            self.layer = new
        self._added(self.layer)

    @recorded()
    def delete_layers(self) -> None:
        if self._ready() and (chosen := self.chosen()):
            self.step("Delete layers" if len(chosen) > 1 else "Delete layer")
            group, i = self.picture.place(chosen[0])
            for n in chosen:
                if self.picture.layer(n) is not None:  # it may have been in a group just deleted
                    self.picture.canvas.remove(n)
            row = [n for n in (self.picture.layer(group)["layers"] if group is not None and self.picture.layer(group) else self.picture.canvas.layers())
                   if '"made"' not in n["note"]]
            self.layer = row[min(max(i - 1, 0), len(row) - 1)]["id"] if row else None
            self.on_mask = False
            self.changed()

    def move_layers(self, moving: list[int], target: int | None, where: str) -> None:
        """Puts layers above, below or into another, in the order they have."""
        p = self.picture
        if not moving or target in moving or not self._ready():
            return
        self.step("Move layers" if len(moving) > 1 else "Move layer")
        try:
            anchor = None
            for n in moving:
                if anchor is None:
                    if target is None:
                        group, i = None, 0
                    elif where == "in" and "layers" in p.layer(target):
                        group = target
                        i = len([x for x in p.layer(target)["layers"] if x["id"] != n])
                    else:
                        group, i = self._beside(target, n, above=where != "below")
                else:
                    group, i = self._beside(anchor, n, above=True)
                p.canvas.put_at(n, i, group)
                anchor = n
        except ValueError as e:
            p.undo()
            self.say(str(e).capitalize())
            return
        self.changed()

    def _beside(self, target: int, without: int, above: bool) -> tuple[int | None, int]:
        group, i = self.picture.place(target)
        g2, j = self.picture.place(without)
        i -= g2 == group and j < i
        return group, i + above

    @recorded()
    def step_layer(self, way: int) -> None:
        if not self._ready():
            return
        p = self.picture
        group, _ = p.place(self.layer)
        row = [n["id"] for n in (p.layer(group)["layers"] if group is not None else p.canvas.layers()) if '"made"' not in n["note"]]
        k = row.index(self.layer) + way
        if 0 <= k < len(row):
            self.move_layers([self.layer], row[k], "above" if way > 0 else "below")

    @recorded()
    def group(self) -> None:
        if not self._ready() or self.layer is None:
            return
        p = self.picture
        chosen = self.chosen()
        inside = set()  # what is in a chosen group goes with it
        for n in chosen:
            todo = list(p.layer(n).get("layers", []))
            while todo:
                x = todo.pop()
                inside.add(x["id"])
                todo += x.get("layers", [])
        chosen = [n for n in chosen if n not in inside]
        parent, i = p.place(chosen[-1])
        self.step("Group")
        g = p.canvas.add("pass", name="Group", group=parent, index=i + 1)
        for k, n in enumerate(chosen):
            p.canvas.put_at(n, k, g)
        self._added(g)

    @recorded()
    def ungroup(self) -> None:
        n = self.picture.layer(self.layer) if self._ready() else None
        if n is None:
            return
        if "layers" not in n:
            self.say("This isn't a group")
            return
        p = self.picture
        parent, i = p.place(n["id"])
        self.step("Ungroup")
        for k, x in enumerate(n["layers"]):
            p.canvas.put_at(x["id"], i + 1 + k, parent)
        p.canvas.remove(n["id"])
        self.layer = n["layers"][-1]["id"] if n["layers"] else None
        self.changed()

    @recorded()
    def toggle_clip(self) -> None:
        if self._ready() and self.layer is not None:
            on = not self.picture.layer(self.layer)["clipped"]
            self.change_layer("Clip to the layer below" if on else "Don't clip", clipped=on)

    @recorded()
    def to_pixels(self) -> None:
        """Text, shapes and filters become what they look like."""
        if not self._ready():
            return
        n = self.picture.layer(self.layer)
        note = note_of(n)
        if n["kind"] == "fill":
            group, i = self.picture.place(self.layer)
            self.step("Turn into pixels")
            new = self.picture.canvas.add("pixels", name=n["name"], group=group, index=i + 1)
            self.picture.canvas.flood(new, n["values"][:3], 0, 0, *self.picture.size, opacity=n["values"][3])
            self.picture.canvas.remove(self.layer)
            self._added(new)
        elif self.on_mask and "vector" in note:
            self.step("Turn the mask into pixels")
            self._annotate(self.layer, vector=None, vector_at=None)
            self.changed(pixels=False)
        elif {*drawn.KINDS, "filters"} & note.keys():
            self.step("Turn into pixels")
            self._annotate(self.layer, **dict.fromkeys(drawn.KINDS), filters=None, at=None)
            self.changed()
        else:
            self.say("This layer is of pixels already" if n["kind"] == "pixels" else "Mix it with the layer below instead")

    @recorded()
    def merge_down(self) -> None:
        """The chosen layers as one; just one: with the layer below it; a group: all that is in it."""
        if not self._ready():
            return
        p = self.picture
        chosen = self.chosen()
        group, i = p.place(chosen[-1])
        if any(p.place(n)[0] != group for n in chosen):
            self.say("Choose layers of one group to mix them")
            return
        row = p.layer(group)["layers"] if group is not None else p.canvas.layers()
        if len(chosen) == 1 and "layers" not in p.layer(chosen[0]):
            below = [n for n in row[:i] if '"made"' not in n["note"]]
            if not below:
                self.say("There is no layer below this one")
                return
            if not below[-1]["shown"]:
                self.say("The layer below is hidden")
                return
            chosen = [below[-1]["id"], *chosen]
        every = {n["id"] for n in row if '"made"' in n["note"] and note_of(n)["made"]["of"] in chosen} | set(chosen)
        numbers = [n["id"] for n in row if n["id"] in every]
        name = p.layer(chosen[0])["name"]

        got = whole.merged(p, numbers)
        place = min(k for k, n in enumerate(row) if n["id"] in every)
        self.step("Mix layers")
        new = p.canvas.add("pixels", name=name, group=group, index=place)
        for n in numbers:
            p.canvas.remove(n)
        if got is not None:
            p.canvas.put(new, got[1], got[2], got[0])
        self._added(new)

    @recorded()
    def stamp_visible(self) -> None:
        if self._ready():
            self.add_pixels(self.picture.flat(), 0, 0, "All layers", "Mix into a new layer")

    @recorded()
    def flatten(self) -> None:
        if not self._ready():
            return
        p = self.picture
        x = p.flat()
        self.step("Flatten all layers")
        for n in p.canvas.layers():
            p.canvas.remove(n["id"])
        n = p.canvas.add("pixels", name="Background")
        p.canvas.put(n, 0, 0, x)
        self._added(n)

    # -- masks

    @recorded()
    def add_mask(self, what: str = "") -> None:
        """Gives the layer a mask that shows everything, nothing, or (by default, when something is) what is selected."""
        if not self._ready() or self.layer is None:
            return
        p = self.picture
        what = what or ("selection" if p.selection is not None else "all")
        if p.layer(self.layer)["mask"] and what != "selection":
            self.say("This layer has a mask already")
            return
        self.step("Add a mask")
        p.canvas.set_mask(self.layer, 1.0 if what == "all" else 0.0)
        self._annotate(self.layer, vector=None, vector_at=None)
        if what == "selection":
            p.canvas.clear(self.layer, mask=True)
            self._mask_from_selection(self.layer)
        self.on_mask = True
        self.changed()

    @recorded()
    def drop_mask(self) -> None:
        if self._ready():
            self.step("Take the mask away")
            self.picture.canvas.set_mask(self.layer, None)
            self._annotate(self.layer, vector=None, vector_at=None)
            self.on_mask = False
            self.changed()

    def toggle_mask(self, number: int) -> None:
        if self._ready():
            on = not self.picture.layer(number)["masked"]
            self.step("Use the mask" if on else "Leave the mask out")
            self.picture.canvas.set(number, masked=on)
            self.changed()

    @recorded()
    def apply_mask(self) -> None:
        p = self.picture
        if not self.writable(remade=False) and not self.on_mask:
            return
        n = p.layer(self.layer)
        if n["kind"] != "pixels" or {*drawn.KINDS, "filters"} & note_of(n).keys():
            self.say("Only a layer of pixels can take its mask in")
            return
        self.step("Mask into the pixels")
        if box := p.canvas.bounds(self.layer):
            x = np.array(p.canvas.get(self.layer, *box))
            m = p.canvas.get(self.layer, *box, mask=True)
            full = np.float32(FULL[p.bits])
            x[..., 3:] = to_type(x[..., 3:] / full * (m / full), p.bits)
            p.canvas.put(self.layer, box[0], box[1], x)
        p.canvas.set_mask(self.layer, None)
        self._annotate(self.layer, vector=None, vector_at=None)
        self.on_mask = False
        self.changed()

    def mask_from_path(self, path: dict[str, Any]) -> None:
        """An outline as the layer's mask. It stays an outline: sharp at every size, and the pen can change it."""
        n = self.picture.layer(self.layer) if self._ready() and self.layer is not None else None
        if n is None:
            return
        if n["mask"] and "vector" not in note_of(n):
            self.say("This layer has a mask already. Put it in a group (Ctrl+G) to give it another")
            return
        self.step("Mask from a path")
        drawn.draw_mask(self.picture, self.layer, path)
        self.on_mask = True
        self.changed()

    def change_outline(self) -> None:
        """Gives the mask's outline to the pen."""
        s = drawn.settled(self.picture.layer(self.layer)).get("vector")
        if s is None:
            self.say("This mask is of pixels: paint on it to change it")
            return
        pen = self.tools["Pen"]
        self.use_tool(pen)
        self.set_option("makes", "Mask")
        pen.take(drawn.matrix_of(s).map(drawn.shape_path(s)))
        self.view.update()

    # ---------------------------------------------------------------- layers that follow a file

    def choose_link(self) -> None:
        """Another file for the linked layer in use."""
        names = " ".join(f"*.{e}" for e in PICTURES.split())
        f, _ = QFileDialog.getOpenFileName(self, "Link another picture", "", f"Pictures ({names});;Every file (*)")
        if f:
            self._redraw_file({**drawn.settled(self.picture.layer(self.layer))["file"], **linked.about(f)}, "Another file")

    @recorded("all")
    def change_raw(self, new: dict[str, Any]) -> None:
        """Develops the RAW file of the layer in use with other settings."""
        n = self.picture.layer(self.layer)
        s = drawn.settled(n).get("file")
        if s is None or s.get("raw") is None or all(s["raw"].get(k) == v for k, v in new.items()):
            return
        self._redraw_file({**s, "raw": {**s["raw"], **new}}, "Develop", f"raw {self.layer}")

    def update_links(self, say: bool = False) -> None:
        """Draws linked pictures again whose files have changed. One whose file is gone keeps its pixels."""
        if self.picture is None or self._busy:
            return
        for n, _ in self.picture.layers():
            s = drawn.settled(n).get("file")
            if s is None or s.get("raw") is not None:
                continue
            now = linked.seen(s["path"])
            if now is not None and now != s.get("seen"):
                self._redraw_file({**s, "seen": now}, f"Update {Path(s['path']).name}", number=n["id"], then=lambda: self.update_links(say))
                return
            if now is None and say:
                self.say(f"{Path(s['path']).name} isn't there any more: the layer keeps its pixels")
                return
        if say:
            self.say("Linked pictures are up to date")

    def _redraw_file(self, s: dict[str, Any], said: str, same: str = "", number: int | None = None, then: Callable[[], None] | None = None) -> None:
        """Draws a layer from its file on a thread; the newest settings win."""
        number = self.layer if number is None else number
        if self._filtering is not None and self._redrawing == number:
            self._again = True
        elif not self._ready():
            return
        p = self.picture
        n = p.layer(number)
        self.step(said, same)
        p.canvas.set(number, note=json.dumps({**drawn.settled(n), "file": s, "at": list(n["at"])}))
        if self._again:
            return
        bits, light = p.bits, p.linear

        def done(got) -> None:
            self._filtering = None
            if self._again:
                self._again = False
                now = drawn.settled(p.layer(number))["file"]
                self._start(f"{said}…", lambda progress: drawn.pixels("file", now, bits, light), done, failed)
                return
            drawn.put(p, number, "file", drawn.settled(p.layer(number))["file"], got)
            self.changed()
            if then:
                then()

        def failed() -> None:
            self._filtering, self._again = None, False
            p.undo()
            self.view.touched()
        self._redrawing = number
        self._start(f"{said}…", lambda progress: drawn.pixels("file", s, bits, light), done, failed)

    def _start(self, words: str, work: Callable, done: Callable[[Any], None], failed: Callable[[], None]) -> None:
        self._run(words, work, done, failed=failed)
        self._filtering = self._jobs[-1]

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow() and getattr(self, "picture", None) is not None:
            QTimer.singleShot(0, self.update_links)

    # ---------------------------------------------------------------- adjustments

    @recorded()
    def add_adjustment(self, kind: str) -> None:
        if not self._ready():
            return
        group, i = self._above()
        settings = adjust.defaults(kind)
        self.step(panels.title_of(adjust.KINDS[kind].title))
        n = self.picture.canvas.add(*adjust.engine(kind, settings), name=panels.title_of(adjust.KINDS[kind].title), group=group, index=i)
        self.picture.canvas.set(n, note=json.dumps({"adjust": [kind, settings]}))
        self._mask_from_selection(n)
        self._added(n)
        self._bars = None

    @recorded("all")
    def change_adjustment(self, new: dict[str, Any]) -> None:
        if not self._ready():
            return
        kind, now = note_of(self.picture.layer(self.layer))["adjust"]
        try:
            settings = adjust.clean(kind, {**now, **new})
        except ValueError as e:
            self.say(str(e))
            return
        if settings == now:
            return
        self.step(panels.title_of(adjust.KINDS[kind].title), f"adjust {self.layer}")
        self.picture.canvas.set_values(self.layer, *adjust.engine(kind, settings))
        self._annotate(self.layer, adjust=[kind, settings], psd=None)
        self.changed()

    def load_lut(self, path: str) -> None:
        try:
            if os.path.getsize(path) > adjust.CUBE_BYTES:
                raise ValueError("This colour table is too big")
            got = adjust.read_cube(Path(path).read_text("utf-8", "replace"))
        except (OSError, ValueError) as e:
            self.say(f"Can't use {Path(path).name}: {e}")
            return
        self.change_adjustment({**got, "title": got.get("title") or Path(path).stem})

    def histogram(self) -> np.ndarray:
        """256 x 3 counts of what comes into the layer in use, from a small copy of the picture."""
        p = self.picture
        key = (self.layer, len(p.canvas.steps()[0]))
        if self._bars is None or self._bars[0] != key:
            c = p.canvas.snapshot()
            group, i = p.place(self.layer)
            for n in (p.layer(group)["layers"] if group is not None else c.layers())[i:]:
                c.set(n["id"], shown=False)
            level = 0
            while max(p.size) >> level > 800 and level + 1 < c.LEVELS:
                level += 1
            x = c.flat(0, 0, ((c.width - 1) >> level) + 1, ((c.height - 1) >> level) + 1, level)
            seen = x[x[..., 3] > 0.5][:, :3]
            at = (np.clip(seen, 0, 1) * 255 + 0.5).astype(np.int64)
            self._bars = key, np.stack([np.bincount(at[:, k], minlength=256) for k in range(3)], 1)
        return self._bars[1]

    def stretch_levels(self, channel: str) -> None:
        self._bars = None
        bars = self.histogram()
        which = {"r": [0], "g": [1], "b": [2]}.get(channel, [0, 1, 2])
        n = bars[:, which].sum(1)
        if not n.sum():
            return
        share = np.cumsum(n) / n.sum()
        low, high = int(np.searchsorted(share, 0.001)), int(np.searchsorted(share, 0.999))
        if high - low < 2:
            return
        if channel == "rgb":
            self.change_adjustment({"in_black": low, "in_white": high})
        else:
            names = [f.name for f in adjust.KINDS["levels"].fields]
            now = note_of(self.picture.layer(self.layer))["adjust"][1].get(channel) or {f.name: f.default for f in adjust.KINDS["levels"].fields}
            self.change_adjustment({channel: {**{k: now[k] for k in names}, "in_black": low, "in_white": high}})

    # ---------------------------------------------------------------- text, shapes, styles

    @recorded()
    def add_text(self, at: QPointF | list[float]) -> None:
        if not self._ready():
            return
        at = QPointF(*at) if isinstance(at, list) else at
        settings = {**drawn.TEXT, "text": "Text", "colour": self.fore_list(), "at": [at.x(), at.y()], "size": float(max(12, round(self.picture.size[1] / 15)))}
        group, i = self._above()
        self.step("Text")
        n = self.picture.canvas.add("pixels", name="Text", group=group, index=i)
        drawn.draw(self.picture, n, "text", settings)
        self._added(n)
        self._refresh()
        self.edit_text()

    def edit_text(self) -> None:
        self._refresh()
        w = self.settings.parts.get("text")
        if w is not None:
            w.setFocus()
            w.selectAll()

    @recorded()
    def add_shape(self, path: dict[str, Any], filled: bool = True, line: float = 0) -> None:
        if not self._ready():
            return
        settings = {**drawn.SHAPE, **path, "fill": self.fore_list() if filled else None, "line": float(line), "line_colour": list(self.back)}
        if path["kind"] == "line":
            settings |= {"line": float(line or 2), "line_colour": self.fore_list()}
        group, i = self._above()
        self.step("Shape")
        n = self.picture.canvas.add("pixels", name=path["kind"].capitalize(), group=group, index=i)
        drawn.draw(self.picture, n, "shape", settings)
        self._added(n)

    @recorded("first")
    def change_drawn(self, what: str, new: dict[str, Any]) -> None:
        if not self._ready():
            return
        n = self.picture.layer(self.layer)
        now = drawn.settled(n)
        if what not in now or all(now[what].get(k) == v for k, v in new.items()):
            return
        self.step("Text" if what == "text" else "Shape", f"{what} {self.layer}")
        settings = {**now[what], **new}
        drawn.draw(self.picture, self.layer, what, settings)
        if what == "text" and "text" in new and n["name"] == (now[what]["text"].split("\n")[0][:40] or "Text"):
            self.picture.canvas.set(self.layer, name=settings["text"].split("\n")[0][:40] or "Text")
        self.changed()

    @recorded()
    def add_style(self, kind: str) -> None:
        if not self._ready() or self.layer is None:
            return
        n = self.picture.layer(self.layer)
        if n["kind"] != "pixels":
            self.say("Styles are for layers of pixels, text and shapes")
            return
        style = note_of(n).get("style", {})
        if kind not in style:
            self.step(drawn.TITLES[kind])
            self._annotate(self.layer, style={**style, kind: dict(drawn.STYLES[kind])})
            self.changed()

    @recorded("first")
    def change_style(self, kind: str, new: dict[str, Any]) -> None:
        if self._ready():
            style = note_of(self.picture.layer(self.layer)).get("style", {})
            if kind in style and any(style[kind].get(k) != v for k, v in new.items()):
                self.step(drawn.TITLES[kind], f"style {kind} {self.layer}")
                self._annotate(self.layer, style={**style, kind: {**style[kind], **new}})
                self.changed()

    @recorded()
    def remove_style(self, kind: str) -> None:
        if self._ready():
            style = {k: v for k, v in note_of(self.picture.layer(self.layer))["style"].items() if k != kind}
            self.step(f"No {drawn.TITLES[kind].lower()}")
            self._annotate(self.layer, style=style or None)
            self.changed()

    # ---------------------------------------------------------------- filters

    @recorded()
    def add_filter(self, name: str) -> None:
        """Puts a filter on the layer in use. It stays editable, and keeps to what is selected now."""
        if not self._ready() or self.layer is None:
            return
        p = self.picture
        n = p.layer(self.layer)
        if n["kind"] != "pixels" or p.canvas.bounds(self.layer) is None:
            self.say("Filters are for layers with pixels")
            return
        note = note_of(n)
        now = note.get("filters", [])
        self.step(effects.FILTERS[name].title)
        if drawn.kind_of(note):
            self._annotate(self.layer, **dict.fromkeys(drawn.KINDS), at=None)
        if not now:
            group, i = p.place(self.layer)
            src = p.canvas.copy(self.layer)
            p.canvas.set_mask(src, None)
            p.canvas.set(src, shown=False, clipped=n["clipped"], name=f"{n['name']} before filters")
            p.canvas.put_at(src, i, group)
            self._mask_from_selection(src)
            a, b = p.layer(src), p.layer(self.layer)
            p.canvas.set(src, note=json.dumps({"made": {"of": self.layer, "as": "source", "at": [a["at"][k] - b["at"][k] for k in (0, 1)]}}))
        self._annotate(self.layer, filters=[*now, [name, effects.defaults(name)]], psd=None)
        self._filter()

    @recorded("first")
    def change_filter(self, i: int, new: dict[str, Any]) -> None:
        now = [list(f) for f in note_of(self.picture.layer(self.layer)).get("filters", [])]
        if i >= len(now) or all(now[i][1].get(k) == v for k, v in new.items()):
            return
        if self._filtering is None and not self._ready():
            return
        self.step(effects.FILTERS[now[i][0]].title, f"filter {self.layer} {i}")
        now[i][1] = {**now[i][1], **new}
        self._annotate(self.layer, filters=now)
        self._filter()

    @recorded()
    def remove_filter(self, i: int) -> None:
        if self._ready():
            now = note_of(self.picture.layer(self.layer))["filters"]
            self.step(f"No {effects.FILTERS[now[i][0]].title.lower()}")
            self._annotate(self.layer, filters=now[:i] + now[i + 1:])
            self._filter()

    def _source(self, number: int) -> dict | None:
        return next((n for n, _ in self.picture.layers() if '"source"' in n["note"] and note_of(n).get("made", {}).get("of") == number), None)

    def _filter(self) -> None:
        """Works the filters of the layer in use out from its source, on a thread; the newest settings win."""
        if self._filtering is not None:
            self._again = True
            return
        p, number = self.picture, self.layer
        src = self._source(number)
        filters = note_of(p.layer(number)).get("filters", [])
        c, size = p.canvas.snapshot(), p.size

        def work(progress) -> Any:
            return effects.applied(c, src["id"], filters, size)

        def done(got) -> None:
            self._filtering = None
            if self._again:
                self._again = False
                self._filter()
                return
            x, y, box = got
            c2 = p.canvas
            c2.clear(number)
            if src["mask"]:
                c2.put(number, box[0], box[1], x)
                sel = p.selection
                m = np.asarray(p.canvas.get(src["id"], *box, mask=True))[..., 0].astype(np.float32) / FULL[p.bits]
                c2.select(np.ascontiguousarray(m), box[0], box[1])
                c2.mix(number, box[0], box[1], y, does="replace")
                p._choose(sel)
            else:
                c2.put(number, box[0], box[1], y)
            if not filters:
                c2.remove(src["id"])
                self._annotate(number, filters=None)
            self.changed()

        def failed() -> None:
            self._filtering, self._again = None, False
            p.undo()
            self.view.touched()
        self._redrawing = None
        self._start("Working out the filter…", work, done, failed)

    # ---------------------------------------------------------------- selecting

    def select(self, sel: Selection | None, said: str) -> None:
        if self._ready():
            self.picture.select(sel, said)
            self.view.selection_changed()
            self._refresh()

    @recorded()
    def select_all(self) -> None:
        w, h = self.picture.size
        self.select(Selection(0, 0, np.ones((h, w), np.float32)), "Select all")

    @recorded()
    def select_rest(self) -> None:
        p = self.picture
        w, h = p.size
        now = np.zeros((h, w), np.float32) if p.selection is None else p.selection.within(0, 0, w, h)
        self.select(Selection(0, 0, 1 - now), "Select the rest")

    def select_layer_shape(self, number: int, mask: bool = False) -> None:
        p = self.picture
        n = p.layer(number)
        box = p.canvas.bounds(number, mask=mask) if n["kind"] == "pixels" or mask else None
        if mask:
            box = (0, 0, *p.size)
        if box is None:
            self.say("This layer is empty")
            return
        x = p.canvas.get(number, *box, mask=mask)
        self.select(Selection(box[0], box[1], np.ascontiguousarray(x[..., -1].astype(np.float32) / np.float32(FULL[p.bits]))), "Select what the layer covers")

    def ask_change(self, how: str) -> None:
        words, label, most, value, do = {
            "feather": ("Feather", "By", 1000, 5, "Feather"), "grow": ("Grow", "By", 1000, 5, "Grow"), "shrink": ("Shrink", "By", 1000, 5, "Shrink"),
            "border": ("Edge only", "Wide", 1000, 5, "Edge only"), "smooth": ("Smooth", "Within", 500, 5, "Smooth"),
            "refine": ("Fit to fine edges", "Looks within", 250, 12, "Fit")}[how]
        box = Dialog(self, words, theme.THEME)
        grid = panels.AskGrid(box.body)
        w = grid.put(label, QDoubleSpinBox(minimum=0.5, maximum=most, value=value, decimals=1, suffix=" px"))
        self._ask(box, grid, do, lambda: self.change_selection(how, w.value()))

    @recorded()
    def change_selection(self, how: str, px: float) -> None:
        if not self._ready() or self.picture.selection is None:
            return
        p = self.picture
        s = p.selection
        room = math.ceil(px * 3) + 2
        # what lies outside the picture counts as selected where the selection reaches its edge, so that shrinking leaves that edge alone
        x0, y0 = max(0, s.x - room), max(0, s.y - room)
        x1, y1 = min(p.size[0], s.x + s.mask.shape[1] + room), min(p.size[1], s.y + s.mask.shape[0] + room)
        m = s.within(x0, y0, x1 - x0, y1 - y0)
        look = to_type(p.canvas.flat(x0, y0, x1 - x0, y1 - y0), p.bits) if how == "refine" else None

        def work(progress) -> np.ndarray:
            from pixport import filters
            return {"feather": lambda: filters.feather(m, px), "grow": lambda: filters.grow(m, px), "shrink": lambda: filters.shrink(m, px),
                    "border": lambda: filters.border(m, px), "smooth": lambda: filters.smooth(m, px), "refine": lambda: filters.refine_edge(look, m, px)}[how]()
        self._run("Changing the selection…", work, lambda got: self.select(Selection(x0, y0, np.ascontiguousarray(got, np.float32)), "Change the selection"))

    def ask_range(self) -> None:
        box = Dialog(self, "Select by colour", theme.THEME)
        grid = panels.AskGrid(box.body)
        hint = QLabel("Selects everything in the picture that is like the front colour.")
        hint.setWordWrap(True)
        grid.put("", hint)
        w = grid.put("Likeness", QSpinBox(minimum=1, maximum=255, value=40))
        self._ask(box, grid, "Select", lambda: self.select_range(w.value()))

    @recorded()
    def select_range(self, fuzziness: float) -> None:
        if not self._ready():
            return
        x, colour = self.sample(True), self.fore

        def work(progress) -> np.ndarray:
            from pixport import filters
            return filters.colour_range(x, [[v * 255 for v in colour]], float(fuzziness))
        self._run("Looking for the colour…", work, lambda m: self.select(Selection(0, 0, np.ascontiguousarray(m, np.float32)), "Select by colour"))

    @recorded()
    def select_subject(self) -> None:
        """What the picture is of, found by the smart tool that also removes backgrounds."""
        if not self._ready():
            return
        from .. import smart
        if not (smart.runtime_found() and smart.found("background")):
            self.say("This needs the smart tool that finds subjects: get it from the Smart tools in Settings")
            return
        x = document.encoded(self.picture, self.picture.flat(), 8)

        def work(progress) -> np.ndarray:
            from PIL import Image

            from ..smart import background
            return np.asarray(background.subject(Image.fromarray(x[..., :3])), np.float32)

        def done(a: np.ndarray) -> None:
            self.select(Selection(0, 0, np.ascontiguousarray(a / 255 if a.max() > 1 else a, np.float32)), "Select the subject")
        self._run("Looking for the subject…", work, done)

    # ---------------------------------------------------------------- cut, copy, paste

    def _taken(self, everything: bool = False) -> tuple[np.ndarray, int, int] | None:
        """(pixels, left, top) of what is selected of the layer in use, or of the whole picture."""
        p = self.picture
        box = p.selection.box if p.selection is not None else (0, 0, *p.size)
        x = self.sample(everything, box) if p.selection is not None or everything else None
        if x is None:
            n = p.layer(self.layer)
            if n["kind"] != "pixels" or (box := p.canvas.bounds(self.layer)) is None:
                return None
            x = p.canvas.get(self.layer, *box)
        if p.selection is not None:
            full = np.float32(FULL[p.bits])
            x = np.array(x)
            x[..., 3] = to_type(x[..., 3] / full * p.selection.mask, p.bits)
        rows, cols = np.flatnonzero(x[..., 3].any(1)), np.flatnonzero(x[..., 3].any(0))
        if not len(rows):
            return None
        return np.ascontiguousarray(x[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]), box[0] + int(cols[0]), box[1] + int(rows[0])

    def copy(self, everything: bool = False) -> bool:
        if not self._ready():
            return False
        got = self._taken(everything)
        if got is None:
            self.say("There is nothing to copy there")
            return False
        p = self.picture
        token = os.urandom(8).hex()
        _CLIPBOARD.update(token=token, pixels=got, bits=p.bits, linear=p.linear)
        atexit.unregister(_hand_over)
        atexit.register(_hand_over)
        f = got[0].astype(np.float32) / FULL[p.bits]
        a = np.ascontiguousarray(to_type(np.concatenate([self.shown(f[..., :3]), f[..., 3:]], -1), 8))
        img = QImage(a.data, a.shape[1], a.shape[0], a.shape[1] * 4, QImage.Format_RGBA8888).copy()
        data = QMimeData()
        data.setImageData(img)
        from PIL import Image
        png = io.BytesIO()
        Image.fromarray(a).save(png, "PNG", compress_level=1)  # with its clear parts, for other programs
        data.setData("PNG", png.getvalue())
        data.setData(LAYER_MIME, token.encode())
        QGuiApplication.clipboard().setMimeData(data)
        self.say(f"Copied {a.shape[1]} x {a.shape[0]}")
        return True

    def cut(self) -> None:
        if self.writable() and self.copy():
            self.erase("Cut")

    @recorded()
    def erase(self, said: str = "Clear") -> None:
        if not self.writable():
            return
        p = self.picture
        self.step(said)
        if p.selection is None:
            p.canvas.clear(self.layer, mask=self.on_mask)
        elif self.on_mask:
            p.canvas.flood(self.layer, (0, 0, 0), *p.selection.box, mask=True)
        else:
            p.canvas.flood(self.layer, (0, 0, 0), *p.selection.box, does="erase")
        self.changed()

    @recorded()
    def fill_gap(self) -> None:
        """What is selected of the layer goes, and the gap is made up from what is round it."""
        if not self.writable():
            return
        p, n = self.picture, self.layer
        if p.selection is None:
            self.say("Select what should go first, with a little room round it")
            return
        if self.on_mask:
            self.say("This works on a layer's pixels, not on its mask")
            return
        x, y, w, h = p.selection.box
        far = max(48, round(1.5 * max(w, h)))
        x0, y0, x1, y1 = max(0, x - far), max(0, y - far), min(p.size[0], x + w + far), min(p.size[1], y + h + far)
        was = np.array(p.canvas.get(n, x0, y0, x1 - x0, y1 - y0))
        chosen = np.zeros(was.shape[:2], np.float32)
        chosen[y - y0:y - y0 + h, x - x0:x - x0 + w] = p.selection.mask

        def work(progress) -> np.ndarray:
            from pixport.filters import grow
            from pixport.retouch import fill_gap
            gap = grow(chosen, 2) > 0.01  # the soft edge of what goes would show as a line
            try:
                return fill_gap(was, gap, was[..., 3] >= FULL[p.bits] * 0.999)
            except ValueError:
                raise ValueError("There is too little round it to fill the gap with") from None

        def done(a: np.ndarray) -> None:
            self.step("Remove and fill")
            p.canvas.put(n, x0, y0, np.ascontiguousarray(a))
            self.changed()
        self._run("Filling the gap…", work, done)

    def paste(self) -> None:
        data = QGuiApplication.clipboard().mimeData()
        if data is None:
            return
        if _ours(data):
            x, left, top = _CLIPBOARD["pixels"]
            bits, linear = _CLIPBOARD["bits"], _CLIPBOARD["linear"]
        elif data.hasImage():
            img = QImage(data.imageData()).convertToFormat(QImage.Format_RGBA8888)
            if img.isNull():
                return
            x = np.frombuffer(img.constBits(), np.uint8).reshape(img.height(), img.bytesPerLine())[:, :img.width() * 4].reshape(img.height(), img.width(), 4).copy()
            left = top = None
            bits, linear = 8, False
        else:
            self.say("There is no picture to paste")
            return
        if self.picture is None:
            self.show_picture(Picture.from_pixels(x, "Background", linear=linear))
            self.dirty = True
            self._refresh()
            return
        if not self._ready():
            return
        w, h = self.picture.size
        if left is None or left >= w or top >= h or left + x.shape[1] <= 0 or top + x.shape[0] <= 0:
            left, top = (w - x.shape[1]) // 2, (h - x.shape[0]) // 2
        self.add_pixels(self._for_here(x, bits, linear), left, top, "Pasted", "Paste")

    @recorded()
    def fill_with(self, which: int) -> None:
        if not self.writable():
            return
        p = self.picture
        self.step("Fill")
        box = p.selection.box if p.selection is not None else (0, 0, *p.size)
        p.canvas.flood(self.layer, self.back if which else self.fore, *box, mask=self.on_mask, keep_alpha=self.keeps_alpha())
        self.changed()

    # ---------------------------------------------------------------- the whole picture

    @recorded()
    def turn(self, how: str) -> None:
        if self._ready():
            self.step({"right": "Turn right", "left": "Turn left", "half": "Turn upside down"}.get(how, "Mirror"))
            whole.turn(self.picture, how)
            self._resized()

    def _resized(self) -> None:
        self.changed()
        self.view._moved()
        self.view.selection_changed()

    @recorded()
    def resize_canvas(self, x: int, y: int, w: int, h: int, said: str = "Canvas size") -> None:
        """The picture becomes what is in a box of it, which may reach past its edges."""
        if not self._ready():
            return
        p = self.picture
        try:
            document._fits(w, h)
        except PhotoError as e:
            self.say(str(e))
            return
        self.step(said)
        sel = p.selection
        p.canvas.resize(w, h, -x, -y)
        p._choose(sel and Selection(sel.x - x, sel.y - y, sel.mask).tidy(w, h))
        self._resized()

    @recorded()
    def crop_to_selection(self) -> None:
        if self.picture.selection is not None:
            self.resize_canvas(*self.picture.selection.box, said="Crop")

    def ask_canvas(self) -> None:
        p = self.picture
        box = Dialog(self, "Canvas size", theme.THEME)
        grid = panels.AskGrid(box.body)
        w, h = newbox.pair(grid, *p.size)
        said = QLabel()
        said.setObjectName("muted")

        def tell() -> None:
            more = [f"{abs(d)} px {'more' if d > 0 else 'less'} {way}" for d, way in ((w.value() - p.size[0], "across"), (h.value() - p.size[1], "down")) if d]
            said.setText(", ".join(more).capitalize() if more else f"{p.size[0]} × {p.size[1]} px now")
        at = grid.put("Picture stays", newbox.Anchor(tell))
        grid.put("", said)
        w.valueChanged.connect(tell)
        h.valueChanged.connect(tell)
        tell()

        def do() -> None:
            fx, fy = at.spot()
            self.resize_canvas(round((p.size[0] - w.value()) * fx), round((p.size[1] - h.value()) * fy), w.value(), h.value())
        self._ask(box, grid, "Resize", do)

    def ask_size(self) -> None:
        p = self.picture
        box = Dialog(self, "Picture size", theme.THEME)
        grid = panels.AskGrid(box.body)
        w, h = newbox.pair(grid, *p.size)
        keep = QCheckBox("Keep its shape")
        grid.addWidget(keep, grid.rows, 1)
        grid.rows += 1
        keep.setChecked(True)
        how = grid.put("Method", QComboBox())
        for words, name in (("Sharpest (Lanczos)", "lanczos"), ("Smooth (bicubic)", "bicubic"), ("Nearest, for pixel art", "nearest")):
            how.addItem(words, name)
        dpi = grid.put("Resolution", QDoubleSpinBox(minimum=1, maximum=9600, value=p.dpi, decimals=0, suffix=" pixels per inch"))

        def follow(one, other, share) -> None:
            if keep.isChecked():
                other.blockSignals(True)
                other.setValue(max(1, round(one.value() * share)))
                other.blockSignals(False)
        w.valueChanged.connect(lambda _: follow(w, h, p.size[1] / p.size[0]))
        h.valueChanged.connect(lambda _: follow(h, w, p.size[0] / p.size[1]))
        self._ask(box, grid, "Resize", lambda: self.change_size(w.value(), h.value(), how.currentData(), dpi.value(), keep.isChecked()))

    @recorded()
    def change_size(self, w: int, h: int, how: str = "lanczos", dpi: float | None = None, keep: bool = False) -> None:
        """keep: run again on a picture of another shape, it is made to fit into w x h instead."""
        if not self._ready():
            return
        p = self.picture
        if keep and self.playing:
            k = min(w / p.size[0], h / p.size[1])
            w, h = max(1, round(p.size[0] * k)), max(1, round(p.size[1] * k))
        if dpi:
            p.dpi = dpi
        if (w, h) == p.size:
            self.changed(pixels=False)
            return
        try:
            document._fits(w, h)
        except PhotoError as e:
            self.say(str(e))
            return
        self.step("Picture size")
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            whole.size(p, w, h, how)
        except (ValueError, MemoryError) as e:
            p.undo()
            self.say(str(e) or "There isn't enough memory for that")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._resized()

    @recorded()
    def change_depth(self, bits: int) -> None:
        p = self.picture
        if not self._ready():
            return
        if bits == p.bits:
            self.say(f"This picture has {bits} bits a channel already")
            return
        copy = document.snapshot(p)

        def done(q: Picture) -> None:
            self.show_picture(q)
            self.dirty = True
            self.say("The steps before this can't be undone")
        self._run(f"To {bits} bits…", lambda progress: whole.convert(copy, bits, progress), done)

    # ---------------------------------------------------------------- drops and closing

    def dragEnterEvent(self, e) -> None:
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if files:
            self.place_file(files[0]) if self.picture is not None else self.open(files[0])

    def closeEvent(self, e) -> None:
        if self.dirty and self.isVisible() and not self._leave():
            e.ignore()
            return
        self.view.tool = None
        for job in list(self._jobs):  # a save is finished first
            job.wait(120000)
        self._late.stop()
        if self._gone:
            return super().closeEvent(e)
        self._gone = True
        self.view.picture = None
        self.view._ants.stop()
        self.picture = None
        with contextlib.suppress(RuntimeError):
            QGuiApplication.styleHints().colorSchemeChanged.disconnect(self._follow_theme)
        super().closeEvent(e)

    def _leave(self) -> bool:
        """Asks what to do with changes that weren't saved; whether the window may go."""
        name = self.picture.path.name if self.picture.path else "the picture"
        answer = ask.save_first(self, f"Save the changes to {name}?", "Save…")
        if answer == "save":
            self.save_again()
            self.wait(600000)
            return not self.dirty
        return answer == "discard"


def _ours(data: QMimeData | None) -> bool:
    """Whether the clipboard still holds what was copied here last."""
    return data is not None and data.hasFormat(LAYER_MIME) and bytes(data.data(LAYER_MIME)).decode("ascii", "replace") == _CLIPBOARD.get("token")


def _hand_over() -> None:
    """At the end, what was copied becomes data of Qt's own: Qt lets the clipboard go after Python is gone, and data made
    here would crash it then. Other programs can still paste the picture."""
    if QGuiApplication.instance() is None:
        return
    board = QGuiApplication.clipboard()
    data = board.mimeData()
    if _ours(data):
        board.setImage(QImage(data.imageData()))


def profile_cube(icc: bytes | None, side: int = 33) -> np.ndarray | None:
    """What turns a picture's colours into this screen's: side^3 x 3 indexed by blue, green, red. None when there is nothing
    to turn, or the profile can't be used."""
    if not icc:
        return None
    from PIL import Image, ImageCms
    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
        screen = ImageCms.createProfile("sRGB")
        with contextlib.suppress(Exception):
            screen = ImageCms.get_display_profile() or screen
        grid = np.linspace(0, 255, side).round().astype(np.uint8)
        b, g, r = np.meshgrid(grid, grid, grid, indexing="ij")
        x = np.stack([r, g, b], -1).reshape(side, side * side, 3)
        out = np.asarray(ImageCms.profileToProfile(Image.fromarray(x), source, screen, renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                                                   outputMode="RGB", flags=ImageCms.Flags.BLACKPOINTCOMPENSATION))
    except (ImageCms.PyCMSError, OSError, ValueError, TypeError):
        return None
    if np.abs(out.astype(int) - x).max() <= 2:
        return None
    # what rounding the grid to bytes left is put back, so that grey stays smooth
    exact = np.linspace(0, 1, side, dtype=np.float32)
    b, g, r = np.meshgrid(exact, exact, exact, indexing="ij")
    left = np.stack([r, g, b], -1) - x.reshape(side, side, side, 3).astype(np.float32) / 255
    return np.ascontiguousarray(np.clip(out.reshape(side, side, side, 3).astype(np.float32) / 255 + left, 0, 1))


def open_photo(path: str | None = None) -> PhotoWindow:
    """A photo editor window, brought to the front, with `path` opened in it."""
    win = PhotoWindow(path)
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
    open_photo(args[0] if args else None)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
