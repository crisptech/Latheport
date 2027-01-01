"""Steps recorded in the photo editor, kept by name in Latheport's settings, and run again: on the picture that is open or
on many files.

A step is [what, args, named args], `what` being one of the window's methods marked `@recorded`; nothing else is ever run.
What is done by hand with a tool (a brush stroke, a selection drawn) isn't recorded: it belongs to one picture."""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import theme
from ..chrome import Dialog
from ..fields import Filled
from ..sound.presets import store

KEY = "photo/steps"
RECORDED: dict[str, str] = {}  # the methods that can be steps -> how one after another of them count as one
COLOURED = ("add_fill", "fill_with", "add_text", "add_shape", "select_range")  # steps that use the colours in hand
WAIT = 15  # milliseconds between looks at whether a step is over


def recorded(one: str = "") -> Callable:
    """Marks a method of the window as a step that can be recorded. one: "all": of several in a row only the last counts, its
    settings laid over those before; "first": the same when their first argument is the same."""
    def mark(method: Callable) -> Callable:
        RECORDED[method.__name__] = one

        @functools.wraps(method)
        def call(self, *args, **named):
            if self.recording is None or self.deep:
                return method(self, *args, **named)
            if method.__name__ in COLOURED and self.colours != self._told_colours:
                self._told_colours = [list(c) for c in self.colours]
                add(self, "set_colours", self._told_colours, {}, "all")
            self.deep += 1
            try:
                return method(self, *args, **named)
            finally:
                self.deep -= 1
                add(self, method.__name__, list(args), named, one)
        return call
    return mark


def add(win: Any, what: str, args: list, named: dict[str, Any], one: str = "") -> None:
    steps = win.recording
    try:
        step = json.loads(json.dumps([what, args, named], default=lambda o: [o.x(), o.y()]))
    except (AttributeError, TypeError, ValueError):
        return  # a step with something that can't be written down
    if steps and one and steps[-1][0] == what and (one == "all" or steps[-1][1][:1] == step[1][:1]):
        before = steps[-1]
        both = [{**a, **b} if isinstance(a, dict) and isinstance(b, dict) else b for a, b in zip(before[1], step[1])]
        steps[-1] = [what, both, {**before[2], **step[2]}]
    else:
        steps.append(step)


def kept() -> dict[str, list]:
    """The recordings by name. What can't be used (made by a newer Latheport) is left out."""
    try:
        rows = json.loads(str(store().value(KEY) or "{}"))
    except ValueError:
        return {}
    return {str(k): v for k, v in rows.items() if usable(v)} if isinstance(rows, dict) else {}


def usable(steps: Any) -> bool:
    return isinstance(steps, list) and bool(steps) and all(
        isinstance(s, list) and len(s) == 3 and s[0] in RECORDED and isinstance(s[1], list) and isinstance(s[2], dict) for s in steps)


def keep(name: str, steps: list) -> None:
    store().setValue(KEY, json.dumps({**kept(), name: steps}, ensure_ascii=False))


def forget(name: str) -> None:
    store().setValue(KEY, json.dumps({k: v for k, v in kept().items() if k != name}, ensure_ascii=False))


class Run(QObject):
    """Runs steps on a window, each after the one before is over."""
    over = Signal(list)  # what couldn't be done

    def __init__(self, win: Any, steps: list) -> None:
        super().__init__(win)
        self.win, self.left, self.said = win, list(steps), []
        self.timer = QTimer(self, interval=WAIT)
        self.timer.timeout.connect(self.next)

    def start(self) -> None:
        self.win.playing = True
        self.win.say("")
        self.timer.start()

    def stop(self) -> None:
        self.left = []

    def next(self) -> None:
        w = self.win
        if w.at_work():
            return
        if w.note and w.note not in self.said:
            self.said.append(w.note)
        w.say("")
        if not self.left or w.picture is None:
            self.timer.stop()
            w.playing = False
            self.over.emit(self.said)
            return
        what, args, named = self.left.pop(0)
        try:
            getattr(w, what)(*args, **named)
        except Exception as e:  # noqa: BLE001 - a step that doesn't fit this picture is told and the rest goes on
            self.said.append(f"{what.replace('_', ' ').capitalize()}: {e or type(e).__name__}")


class Files(QObject):
    """Runs steps on many files, one at a time, and saves each result as a new file."""
    moved = Signal(int, str)  # how many are done, and which is next
    over = Signal(list)  # (file, what went wrong) of those that had something

    def __init__(self, make: Callable[[], Any], files: list[str], steps: list, folder: str, ext: str) -> None:
        super().__init__()
        self.make, self.files, self.steps, self.folder, self.ext = make, list(files), steps, Path(folder), ext
        self.done, self.said, self.made = 0, [], []
        self.win: Any = None
        self.stage = ""
        self.timer = QTimer(self, interval=WAIT)
        self.timer.timeout.connect(self.next)

    def start(self) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self.said.append((str(self.folder), e.strerror or str(e)))
            self.files = []
        self.timer.start()

    def stop(self) -> None:
        """Leaves the files that haven't begun."""
        self.files = self.files[:self.done + (self.win is not None)]

    def next(self) -> None:
        if self.win is None:
            if self.done >= len(self.files):
                self.timer.stop()
                self.over.emit(self.said)
                return
            self.path = Path(self.files[self.done])
            self.moved.emit(self.done, self.path.name)
            self.win, self.stage = self.make(), "open"
            self.win.open(str(self.path))
        elif self.win.at_work() or self.win.playing:
            return
        elif self.stage == "open":
            if self.win.picture is None:
                self.finish(self.win.note or "It couldn't be opened")
                return
            self.stage = "run"
            self.run = Run(self.win, self.steps)
            self.run.start()
        elif self.stage == "run":
            self.said += [(self.path.name, s) for s in self.run.said]
            self.stage, self.to = "save", self.free()
            self.win.say("")
            self.win.save(str(self.to))
        else:
            if self.to.exists():
                self.made.append(str(self.to))
                self.finish("")
            else:
                self.finish(self.win.note or "It couldn't be saved")

    def free(self) -> Path:
        """A name nothing has yet: no file is ever written over."""
        to, n = self.folder / f"{self.path.stem}.{self.ext}", 2
        while to.exists():
            to, n = self.folder / f"{self.path.stem} ({n}).{self.ext}", n + 1
        return to

    def finish(self, why: str) -> None:
        if why:
            self.said.append((self.path.name, why))
        self.win.dirty = False
        self.win.close()
        self.win = None
        self.done += 1


class FilesBox(Dialog):
    """Asks for the recording, the files, where to and as what, and runs it."""

    def __init__(self, parent: QWidget, make: Callable[[], Any], names: str) -> None:
        super().__init__(parent, "Run steps on files", theme.THEME)
        from .document import KINDS
        self.make_window, self.names, self.work = make, names, None
        col = QVBoxLayout(self.body)
        col.setContentsMargins(18, 8, 18, 16)
        col.setSpacing(8)

        def row(label: str, *widgets: QWidget) -> None:
            r = QHBoxLayout()
            head = QLabel(label)
            head.setMinimumWidth(54)
            r.addWidget(head)
            for w in widgets:
                r.addWidget(w, 1 if isinstance(w, (QComboBox, QLabel)) else 0)
            col.addLayout(r)
        self.which = QComboBox()
        self.which.addItems(list(kept()))
        row("Steps", self.which)
        self.list = Filled("Add the files to run the steps on")
        self.list.setObjectName("queue")
        self.list.setMinimumSize(440, 160)
        col.addWidget(self.list)
        pick = QPushButton("Add files…")
        pick.clicked.connect(self.pick)
        clear = QPushButton("Clear")
        clear.clicked.connect(self.list.clear)
        r = QHBoxLayout()
        r.addWidget(pick)
        r.addWidget(clear)
        r.addStretch(1)
        col.addLayout(r)
        self.where = QLabel("A folder \"Edited\" beside the first file")
        self.where.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.folder = ""
        change = QPushButton("Choose…")
        change.clicked.connect(self.choose)
        row("Into", self.where, change)
        self.kind = QComboBox()
        for k in KINDS:
            self.kind.addItem(k.name, k.ext)
        self.kind.setCurrentIndex(max(0, self.kind.findData("jpg")))
        row("As", self.kind)
        self.bar = QProgressBar()
        self.bar.hide()
        col.addWidget(self.bar)
        self.told = QLabel("")
        self.told.setWordWrap(True)
        col.addWidget(self.told)
        r = QHBoxLayout()
        r.addStretch(1)
        self.shut = QPushButton("Close")
        self.shut.clicked.connect(self.reject)
        self.go = QPushButton("Run")
        self.go.setObjectName("primary")
        self.go.clicked.connect(self.run)
        for changed in (self.list.model().rowsInserted, self.list.model().rowsRemoved, self.list.model().modelReset):
            changed.connect(lambda *_: self.ready())
        self.ready()
        r.addWidget(self.shut)
        r.addWidget(self.go)
        col.addLayout(r)

    def ready(self) -> None:
        if self.work is None:
            self.go.setEnabled(bool(self.list.count() and self.which.count()))

    def pick(self) -> None:
        got, _ = QFileDialog.getOpenFileNames(self, "Files to run the steps on", "", f"Pictures ({self.names});;Every file (*)")
        self.list.addItems(got)

    def choose(self) -> None:
        if f := QFileDialog.getExistingDirectory(self, "Where the new files go"):
            self.folder = f
            self.where.setText(f)

    def run(self) -> None:
        if self.work is not None:
            self.work.stop()
            self.go.setEnabled(False)
            return
        files = [self.list.item(i).text() for i in range(self.list.count())]
        steps = kept().get(self.which.currentText())
        if not files or not steps:
            self.told.setText("Add files first" if steps else "Record steps first: Steps, Record")
            return
        self.work = Files(self.make_window, files, steps, self.folder or str(Path(files[0]).parent / "Edited"), self.kind.currentData())
        self.bar.setRange(0, len(files))
        self.bar.show()
        self.go.setText("Stop")
        self.shut.setEnabled(False)

        def moved(done: int, name: str) -> None:
            self.bar.setValue(done)
            self.told.setText(name)
        self.work.moved.connect(moved)
        self.work.over.connect(self.ended)
        self.work.start()

    def ended(self, said: list) -> None:
        made = len(self.work.made)
        words = f"{made} file{'s' * (made != 1)} made in {self.work.folder}"
        self.told.setText("\n".join([words, *(f"{name}: {why}" for name, why in said[:8]), *([f"and {len(said) - 8} more"] if len(said) > 8 else [])]))
        self.bar.setValue(self.work.done)
        self.work = None
        self.go.setText("Run")
        self.ready()
        self.shut.setEnabled(True)

    def reject(self) -> None:
        if self.work is None:
            super().reject()
