"""Uninstall Latheport... (Settings, and Windows' Installed apps through `Latheport.exe --uninstall`): what will be
removed, each line with its size, the Keep choices, the programs winget installed (each with a tick box, off by
default), then the result: Everything was removed, or exactly what couldn't be and why. The work is uninstall.py's;
this window only asks and tells."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import footprint, uninstall
from .chrome import Dialog, Tall
from .footprint import COLOURS, ENGINES, SETTINGS, Roots, text_size
from .theme import THEME

# what each entry is called in the window
TITLES = {
    "settings": "Settings, resume positions and recent files", "presets": "Presets",
    "colours": "Colour history", "default-apps": "Default apps and Open with",
    "context-menu": "Right-click menu", "start-with-windows": "Start with Windows",
    "installed-apps": "Installed apps entry", "notifications": "Notification settings",
    "software": "Latheport's registry key", "appdata-folder": "Latheport's folder in AppData",
    "start-menu": "Start menu shortcut", "engines": "ONNX Runtime (for the smart tools)",
    "models": "Smart tools", "winget-record": "List of programs winget installed",
    "office-profile": "LibreOffice's profile for conversions", "qt-cache": "Cache",
    "local-folder": "Latheport's folder in Local AppData", "lock": "The note that Latheport is open",
    "markdown-drafts": "Unsaved Markdown text", "video-drafts": "Unsaved video projects",
    "video-proxies": "Smaller copies for the video editor",
    "theme-icons": "Small icons for buttons", "temp-work": "Temporary work folders", "update-leftovers": "What updates left",
    "write-probe": "Update check files", "program": "The program",
}

KEEP_TEXT = {SETTINGS: "Keep my settings and presets", ENGINES: "Keep downloaded engines and smart tools",
             COLOURS: "Keep my colour history"}


def lines(traces: list[footprint.Trace]) -> list[tuple[str, int, list[str]]]:
    """(title, size, where) for each entry with something found, in the list's order."""
    out: dict[str, tuple[int, list[str]]] = {}
    for t in traces:
        title = TITLES.get(t.entry, t.entry)
        size, where = out.get(title, (0, []))
        out[title] = (size + (t.size if t.how not in ("empty", "shared") else 0), [*where, t.label])
    return [(k, s, w) for k, (s, w) in out.items()]


class UninstallDialog(Dialog):
    """prepare() closes Latheport's other windows first and returns what it couldn't close; done(outcome) runs when
    the result window is closed (the app ends there, and the launcher's helper removes the program's folder)."""

    def __init__(self, parent, roots: Roots | None = None, prepare: Callable[[], list[str]] | None = None,
                 done: Callable[[uninstall.Outcome | None], None] | None = None, program_now: bool = False,
                 winget: Callable[[str], tuple[int, str]] | None = None):
        super().__init__(parent, "Uninstall Latheport", THEME, resizable=True)
        self.setObjectName("uninstall")
        self.roots = roots or Roots.here()
        self.prepare, self.on_done, self.program_now, self.winget_runner = prepare, done, program_now, winget
        self.outcome: uninstall.Outcome | None = None
        self.lay = QVBoxLayout(self.body)
        self.lay.setContentsMargins(20, 4, 20, 16)
        self.lay.setSpacing(8)
        self.setMinimumWidth(560)
        self.full = uninstall.plan(self.roots, uninstall.Choices())
        self.ask_page()
        self.finished.connect(lambda _r: self._closed())

    # ---- the question
    def _clear(self) -> None:
        _drop(self.lay)

    @staticmethod
    def _section(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("section")
        label.setContentsMargins(0, 10, 0, 2)
        return label

    @staticmethod
    def _muted(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        return label

    def _list(self, rows: list[tuple[str, str, str]]) -> QFrame:
        """A card of lines: what, how big, and the full places in its tooltip."""
        inside = QWidget()
        grid = QGridLayout(inside)
        grid.setContentsMargins(14, 8, 14, 8)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(0, 1)
        for i, (what, size, tip) in enumerate(rows):
            name = QLabel(what)
            name.setToolTip(tip)
            amount = QLabel(size)
            amount.setObjectName("muted")
            grid.addWidget(name, i, 0)
            grid.addWidget(amount, i, 1, Qt.AlignRight)
        card = QFrame()  # its edge stays round the list while that scrolls in it
        card.setObjectName("card")
        around = QVBoxLayout(card)
        around.setContentsMargins(1, 1, 1, 1)
        around.addWidget(Tall(inside, min(90, 30 + 26 * len(rows)), 300))
        return card

    def showEvent(self, e) -> None:
        if not e.spontaneous() and not getattr(self, "_fitted", False):  # Qt would stop at two thirds of the screen
            lay = self.layout()
            self.resize(560, max(lay.totalHeightForWidth(560), lay.totalSizeHint().height()))
        super().showEvent(e)

    def ask_page(self) -> None:
        self._clear()
        full = self.full
        self.lay.addWidget(self._muted("Latheport and what it keeps on this computer are removed. What you made with "
                                       "it stays. Latheport's other windows close first."))
        self.lay.addWidget(self._section("Will be removed"))
        self.rows_area = QWidget()
        self.rows_lay = QVBoxLayout(self.rows_area)
        self.rows_lay.setContentsMargins(0, 0, 0, 0)
        self.lay.addWidget(self.rows_area, 1)
        unsaved = [TITLES[k] for k in ("markdown-drafts", "video-drafts") if any(what == TITLES[k] for what, _s, _w in lines(full.remove))]
        if unsaved:  # work that is nowhere else
            note = QLabel(f"{' and '.join(unsaved).capitalize().replace('markdown', 'Markdown')} would be lost: open "
                          "Latheport and save what you want to keep first.")
            note.setObjectName("warn")
            note.setWordWrap(True)
            self.lay.addWidget(note)
        self.keeps: dict[str, QCheckBox] = {}
        self.lay.addWidget(self._section("Keep"))
        for keep, text in KEEP_TEXT.items():
            size = full.kept_size(keep)
            box = QCheckBox(f"{text} ({text_size(size)})" if size else text)
            box.setEnabled(size > 0)
            box.toggled.connect(self.refresh)
            self.keeps[keep] = box
            self.lay.addWidget(box)
        self.winget_boxes: dict[str, QCheckBox] = {}
        if full.winget:
            self.lay.addWidget(self._section("Installed through winget"))
            for wid, name in full.winget:
                box = QCheckBox(f"Uninstall {name} too")
                box.setToolTip(f"winget uninstall --id {wid}. Other programs may use it.")
                self.winget_boxes[wid] = box
                self.lay.addWidget(box)
            self.lay.addWidget(self._muted("Off unless you tick them: other programs may use them."))
        self.lay.addWidget(self._section("Left alone"))
        self.lay.addWidget(self._muted("What you converted, your screenshots, recordings (Videos\\Latheport), saved "
                                       "playlists and frames, and what Windows notes about programs it ran."))
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 10, 0, 0)
        buttons.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        self.go = QPushButton("Uninstall")
        self.go.setObjectName("primary")
        self.go.setAutoDefault(False)
        cancel.setDefault(True)  # Enter leaves everything as it is
        self.go.clicked.connect(self.start)
        buttons.addWidget(cancel)
        buttons.addWidget(self.go)
        self.lay.addLayout(buttons)
        self.refresh()

    def choices(self) -> uninstall.Choices:
        return uninstall.Choices(frozenset(k for k, b in self.keeps.items() if b.isChecked()),
                                 tuple(w for w, b in self.winget_boxes.items() if b.isChecked()))

    def plan(self) -> uninstall.Plan:
        return uninstall.plan(self.roots, self.choices())

    def refresh(self) -> None:
        p = self.plan()
        _drop(self.rows_lay)
        rows = [(what, text_size(size) if size else "", "\n".join(where[:12]) + (
                 f"\n... and {len(where) - 12} more" if len(where) > 12 else ""))
                for what, size, where in lines(p.remove)]
        if rows:
            rows.append(("In all", text_size(p.size), ""))
            self.rows_lay.addWidget(self._list(rows))
        else:
            self.rows_lay.addWidget(self._muted("Nothing of Latheport's is on this computer."))
        self.go.setEnabled(bool(p.remove))
        self.current = p

    # ---- doing it
    def start(self) -> None:
        self.go.setEnabled(False)
        self.go.setText("Removing…")
        QApplication.processEvents()
        stuck = self.prepare() if self.prepare else []
        if stuck:
            self.go.setText("Uninstall")
            self.go.setEnabled(True)
            from .ask import Message
            Message(self, "Uninstall Latheport", f"Close {' and '.join(stuck)} first.",
                    "Then click Uninstall again.").exec()
            return
        self.outcome = uninstall.run(self.plan(), self.program_now, self.winget_runner)
        self.result_page(self.outcome)

    def result_page(self, out: uninstall.Outcome) -> None:
        self._clear()
        title = QLabel("Everything was removed" if out.ok else
                       f"{len(out.failed)} item{'s' if len(out.failed) != 1 else ''} couldn't be removed")
        title.setObjectName("ok" if out.ok else "checkBad")
        font = title.font()
        font.setPointSizeF(12)
        font.setWeight(font.Weight.DemiBold)
        title.setFont(font)
        self.lay.addWidget(title)
        removed = sum(t.size for t in out.removed if t.how not in ("empty", "shared"))
        said = f"{len(out.removed)} items removed, {text_size(removed)} freed."
        if out.program is not None:
            said += f" Latheport's own folder ({out.program.where}) goes once this window closes."
        kept = self.current.kept
        if kept:
            said += f" Kept as you chose: {text_size(sum(t.size for t in kept if t.how not in ('empty', 'shared')))}."
        self.lay.addWidget(self._muted(said))
        if out.failed:
            self.lay.addWidget(self._section("Not removed"))
            card = QFrame()
            card.setObjectName("card")
            col = QVBoxLayout(card)
            col.setContentsMargins(14, 8, 14, 8)
            col.setSpacing(2)
            for t, why in out.failed[:20]:
                where = QLabel(breakable(t.label))
                where.setWordWrap(True)
                where.setTextInteractionFlags(Qt.TextSelectableByMouse)
                reason = self._muted(why[:1].upper() + why[1:])
                reason.setContentsMargins(0, 0, 0, 6)
                col.addWidget(where)
                col.addWidget(reason)
            if len(out.failed) > 20:
                col.addWidget(self._muted(f"and {len(out.failed) - 20} more"))
            self.lay.addWidget(card)
        for wid, result in out.winget:
            self.lay.addWidget(self._muted(f"winget {wid}: {result}"))
        self.lay.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = QPushButton("Close")
        close.setObjectName("primary")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        self.lay.addLayout(buttons)

    def _closed(self) -> None:
        if self.on_done is not None and self.outcome is not None:
            self.on_done(self.outcome)


def _drop(layout) -> None:
    """Empties a layout: its widgets hidden at once (deleted later, so they'd otherwise still show) and gone."""
    while layout.count():
        item = layout.takeAt(0)
        if item.widget() is not None:
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout() is not None:
            _drop(item.layout())
            item.layout().deleteLater()


def breakable(path: str) -> str:
    """A long path that may wrap after each folder (a zero-width space after each backslash)."""
    return path.replace("\\", "\\\u200b")


def finish(outcome: uninstall.Outcome | None) -> None:
    """After the result is closed: the launcher's helper removes the program's folder once this process ends, and the
    process ends at once (nothing is written again after the check)."""
    if outcome is not None and outcome.program is not None and getattr(sys, "frozen", False):
        from pathlib import Path
        uninstall.start_helper(Path(outcome.program.where), [os.getpid()])
    from .gui import end_now
    end_now(0)
