"""The Markdown window: one Markdown file, shown as GitHub shows it (mdview), written in its coloured source
(mdedit), or both side by side. Three layouts and one key (Ctrl+L) to go round them, with a slim switch in the
title bar: View (the page only), Side by side (source left, page right, scrolling together by source line, the
page following the typing) and Write (the source only). The layout is remembered.

Following on long files: Qt lays out a whole rich-text page again after any change (0.8 s for a 1 MB file) and
holds Python's lock while it does, so no other thread can help. In Side by side the page therefore shows a part of
the document, about PART_CHARS of source around the place being read or typed, cut at top-level blocks; bookport
reads that part (with the link and footnote definitions from the rest added after it, their output cut off) and
Qt lays it out, so a keypress costs the same on a 1 MB file as on a small one. Scrolling past the part's edge
moves the part. View shows the whole page, put in a piece at a time so the window goes on answering.

Saving is the user's (Ctrl+S, atomic, the file's encoding and line endings kept, mdfile.save). Unsaved changes are
marked in the title and asked about on close; a draft is kept every few seconds in %LOCALAPPDATA%\\Latheport\\drafts
and offered back when the file is opened again after a crash. A change, deletion or rename by another program is
noticed (a file watcher and a check when the window comes back to the front): reloaded when nothing here is unsaved,
asked about otherwise, never written over silently.

Nothing on another computer's share is touched unless the file itself was opened from that share (mdview's
on_this_computer): not pictures dropped in, not files linked to, not files watched.

The way in: a Markdown file opened by a double-click (defaults.py offers Latheport for MARKDOWN_EXTS), `latheport
FILE.md`, Open file or Recent in the notification area goes through the one running Latheport (instance.py, the
"markdown" mode): one window per file (window_for), a file already open comes to the front. In the process that
becomes Latheport the window is shown before the rest loads (open_first). A long file shows its first screen
first: only its first blocks are read (Reading.read_start) and, in View, only the part around the place read is
on the page (FIRST_SCREEN_FIRST); the rest follows the first paint (_settle), a piece at a time (mdview).

For testing alone: python -m latheport.mdwindow FILE"""

from __future__ import annotations

import bisect
import contextlib
import difflib
import math
import os
import re
import sys
import threading
import time
from pathlib import Path

from PySide6.QtCore import (
    QBuffer,
    QByteArray,
    QEvent,
    QFileSystemWatcher,
    QIODevice,
    QSettings,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QImage,
    QKeySequence,
    QShortcut,
    QTextCursor,
    QTextFormat,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTextEdit,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import ask, mdfile, resets, textsize, theme
from .chrome import CaptionButtons, Frameless
from .mdedit import PICTURE_EXTS, SourceEditor, count_words, find_pattern, source_css
from .mdview import MarkdownView, PageRead, on_this_computer, read_page, take_maths
from .safety import is_junction

LAYOUTS = ("view", "side", "write")
LAYOUT_NAMES = {"view": "View", "side": "Side by side", "write": "Write"}
LAYOUT_KEY, NUMBERS_KEY, OUTLINE_KEY, WRAP_KEY = mdfile.LAYOUT_KEY, mdfile.NUMBERS_KEY, mdfile.OUTLINE_KEY, mdfile.WRAP_KEY
MARKDOWN_EXTS = mdfile.MARKDOWN_EXTS
PART_CHARS = 16_000  # source characters on the page in Side by side, around the place read or typed
FOLLOW_MS = 100  # the page follows typing at most this often (longer when an update takes longer: FOLLOW_SHARE)
FOLLOW_SHARE = 4  # ... so the page takes at most a quarter of the time: the rest is the typing's
DRAFT_MS = 3000  # a draft of unsaved text is kept this long after the last change
COUNT_MS = 300
WATCH_SETTLE_MS = 200  # another program's save often comes in steps: look once it settles
FIRST_SCREEN_FIRST = True  # a long file's first screen before the rest (False: all at once, as before 19d)
START_CHARS = 2 * PART_CHARS  # on opening a long file, only its first blocks are read before the first screen
FIRST_FALLBACK_MS = 1000  # the rest of the page comes after the first paint, or after this if nothing paints
_DEFS = re.compile(r"^ {0,3}\[(?:[^\]\\\n]|\\.){1,999}\]:.*(?:\n(?: {2,}|\t).*)*", re.MULTILINE)
_NOTE_DEF = re.compile(r"^ {0,3}\[\^([^\]\s]{1,999})\]:", re.MULTILINE)
_NOTE_REF = re.compile(r"\[\^([^\]\s]{1,999})\](?!:)")

_OPEN: list = []  # windows open (Qt deletes a window on close; Python must not before)


def _note_key(label: str) -> str:
    """A footnote label as the reader matches it: case and runs of spaces don't count."""
    return " ".join(label.split()).casefold()


def window_for(path: str | Path):
    """The open Markdown window showing `path`, or None (one window per file)."""
    try:
        want = Path(path).resolve()
    except OSError:
        return None
    for w in _OPEN:
        try:
            if w.path == want and not w.closed:
                return w
        except RuntimeError:  # deleted by Qt meanwhile
            continue
    return None


def settings_changed() -> None:
    """The Markdown choices were changed in Settings: open windows take line numbers, soft wrap and the outline
    at once (the layout a file opens in is for the next file)."""
    for w in _OPEN:
        try:
            w.apply_settings()
        except RuntimeError:
            continue


def _link_elsewhere(path: Path, base: Path) -> bool:
    """Whether a symbolic link or junction on the way to `path` (a path on this computer) points at another
    computer. Each folder on the way is looked at without following it (lstat), and a link's target read as text
    (readlink): neither goes to where it points, as resolve() would."""
    p = Path(os.path.abspath(path))
    cur = Path(p.parts[0]) if p.parts else p
    for part in p.parts[1:]:
        cur = cur / part
        try:
            if (cur.is_symlink() or is_junction(cur)) and not on_this_computer(os.readlink(cur), base):
                return True
        except (OSError, ValueError):
            return False
    return False


def _convert_in_main_window(path: Path) -> None:
    from .instance import open_in_window
    open_in_window([str(path)], "convert")


class Reading:
    """The whole document's top-level blocks [(first line, last line)] and headings (bookport's, with source
    lines), kept up to date between full readings: each part read in Side by side or Write puts its own in, and
    an edit moves the ones after it by the lines it added or took away."""

    def __init__(self):
        self.blocks: list[tuple[int, int]] = []
        self.headings: list = []
        self.whole = True  # every block of the document is known (False: only those up to known_to, read_start)
        self.known_to = 0

    def read_all(self, text: str) -> None:
        from bookport.fmt import gfm
        self.take(gfm.render(take_maths(text)[0], "gfm", tagfilter=False))

    def take(self, rendered) -> None:
        """The whole document as bookport read it."""
        self.blocks = [(a, b) for a, b, _ in rendered.blocks]
        self.headings = list(rendered.headings)
        self.whole = True

    def read_start(self, text: str, chars: int) -> bool:
        """Only the blocks that start the document: those in its first `chars` characters, less the last (it may go
        on). Enough for a first part, at a fraction of the cost of reading a long document; the rest is read once
        the first screen is up. False when it wouldn't save anything (a short document, one long first block)."""
        if len(text) <= 2 * chars:
            return False
        cut = text.rfind("\n", 0, chars)
        if cut <= 0:
            return False
        from bookport.fmt import gfm
        r = gfm.render(take_maths(text[:cut + 1])[0], "gfm", tagfilter=False)
        blocks = [(a, b) for a, b, _ in r.blocks]
        if len(blocks) < 2:
            return False
        self.known_to = blocks[-1][0] - 1
        self.blocks = blocks[:-1]
        self.headings = [h for h in r.headings if h.line <= self.known_to]
        self.whole = False
        return True

    def put(self, first: int, last: int, blocks: list[tuple[int, int]], headings: list) -> None:
        """A part's own blocks and headings, from source lines first..last, in place of what was known there."""
        firsts = [a for a, _ in self.blocks]
        i = bisect.bisect_left(firsts, first)
        j = bisect.bisect_right(firsts, last)
        self.blocks[i:j] = [b for b in blocks if first <= b[0] <= last]
        hl = [h.line for h in self.headings]
        i = bisect.bisect_left(hl, first)
        j = bisect.bisect_right(hl, last)
        self.headings[i:j] = [h for h in headings if first <= h.line <= last]

    def moved(self, line: int, delta: int) -> None:
        """Lines were added (delta > 0) or taken away at source line `line`."""
        if not delta:
            return
        if not self.whole and line <= self.known_to:
            self.known_to = max(line, self.known_to + delta)
        out = []
        for a, b in self.blocks:
            if a > line:
                a, b = a + delta, b + delta
            elif b >= line:
                b = max(a, b + delta)
            if a >= 1 and (not out or a > out[-1][1] or a > out[-1][0]):
                out.append((a, b))
        self.blocks = out
        self.headings = [h._replace(line=h.line + delta) if h.line > line else h for h in self.headings
                         if h.line <= line or h.line + delta > line]


class _Banner(QFrame):
    """A question or note across the top of the window, with its answers."""

    def __init__(self):
        super().__init__()
        self.setObjectName("banner")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 10, 8)
        lay.setSpacing(8)
        self.text = QLabel()
        self.text.setWordWrap(True)
        lay.addWidget(self.text, 1)
        self.row = QHBoxLayout()
        self.row.setSpacing(6)
        holder = QWidget()
        holder.setObjectName("bannerButtons")
        holder.setLayout(self.row)
        lay.addWidget(holder)
        self.kind = ""
        self.hide()

    def ask(self, kind: str, text: str, answers: list[tuple[str, object]]) -> None:
        self.kind = kind
        self.text.setText(text)
        while self.row.count():
            w = self.row.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        self.buttons = {}
        for label, fn in answers:
            b = QPushButton(label)
            b.clicked.connect(fn)
            self.row.addWidget(b)
            self.buttons[label] = b
        self.show()

    def done(self) -> None:
        self.kind = ""
        self.hide()


class _FindBar(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("findBar")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(6)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find")
        self.replace = QLineEdit()
        self.replace.setPlaceholderText("Replace with")
        self.case = QCheckBox("Match case")
        self.word = QCheckBox("Whole word")
        resets.on(self.case, False)
        resets.on(self.word, False)
        self.count = QLabel("")
        self.count.setObjectName("muted")
        self.count.setMinimumWidth(90)
        self.prev = QPushButton("Previous")
        self.next = QPushButton("Next")
        self.one = QPushButton("Replace")
        self.all = QPushButton("Replace all")
        self.close_btn = QToolButton()
        self.close_btn.setText("\u00d7")  # a cross the interface font has: any other brings every font in (theme.fonts)
        self.close_btn.setStyleSheet("font-size: 15pt; padding: 0px 8px 2px 8px;")
        self.close_btn.setObjectName("tool")
        self.close_btn.setToolTip("Close (Esc)")
        for w in (self.find, self.case, self.word, self.count, self.prev, self.next, self.replace, self.one, self.all,
                  self.close_btn):
            lay.addWidget(w)
        self.find.setMinimumWidth(180)
        self.replace.setMinimumWidth(160)
        self.hide()

    def set_replacing(self, on: bool) -> None:
        for w in (self.replace, self.one, self.all):
            w.setVisible(on)


class MarkdownWindow(Frameless, QWidget):
    """One Markdown file. `settings` (QSettings) keeps the layout and the switches; `open_web(url)` opens a web or
    mail address in the default browser (replaced in tests); `fetch` gets a held web picture after its click;
    `convert(path)` is Convert... in the title bar: the file to Latheport's main window, to be converted (by default
    through the one running Latheport, instance.open_in_window)."""

    _was_read = Signal(str, object)  # the text and its PageRead, from the reading thread

    def __init__(self, path: str | Path, settings: QSettings | None = None, fetch=None, open_web=None,
                 layout: str | None = None, convert=None):
        super().__init__()
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.settings = settings if settings is not None else QSettings("Latheport", "Latheport")
        self.open_web = open_web or (lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.convert = convert or _convert_in_main_window
        self.ask_close = self._ask_close  # replaced in tests: gives "save", "discard" or "cancel"
        self.ask_save_first = self._ask_save_first  # Convert... with unsaved changes: "save", "saved" or "cancel"
        self._view_partial = False  # View shows only its first screen; the rest comes after the first paint
        self._painted = False
        self.closed = False
        self.path = Path(path).resolve()
        self.loaded = mdfile.Loaded("")
        self.reading = Reading()
        self.history: list[tuple[Path, float]] = []  # files left by a link (Back), with the line read
        self.dark = theme.is_dark() if QGuiApplication.instance() else False
        self.part: tuple[int, int] = (0, 0)  # the source lines the page holds in Side by side (0, 0: none yet)
        self.follow_times: list[float] = []  # seconds each page update took (for the delay measurements)
        self._syncing = False
        self._loading = False
        self._revision = -1
        self._replacing = False
        self._page_stale = True
        self._lines = 1
        self._last_follow = 0.0
        self._being_read = False  # a long file is being read on another thread
        self._find_cache: tuple[int, str, list] = (-1, "", [])
        self._defs: tuple[tuple[int, int], list[str]] | None = None
        self._notes: tuple[int, list[str]] | None = None
        self.resize(1280, 860)
        self.setMinimumSize(640, 420)
        self.setAttribute(Qt.WA_StyledBackground)
        self._build()
        self.frameless(self.header, self.caption)
        self._shortcuts()
        self._timers()
        self.layout_name = ""
        self.watcher = QFileSystemWatcher(self)
        self.watcher.fileChanged.connect(lambda _p: self._outside_soon.start())
        self.set_dark(self.dark)
        self._open(self.path)
        want = layout or str(self.settings.value(LAYOUT_KEY, "side") or "side")
        self.set_layout(want if want in LAYOUTS else "side", remember=False)
        _OPEN.append(self)
        self.destroyed.connect(lambda *_: _OPEN.remove(self) if self in _OPEN else None)
        for view in (self.page.viewport(), self.editor.viewport()):
            view.installEventFilter(self)  # the first paint: the rest of a long document is read after it
        if QGuiApplication.instance() is not None:  # the window follows Windows' light or dark mode
            QGuiApplication.styleHints().colorSchemeChanged.connect(self._follow_theme)

    # ---------------------------------------------------------------- building it

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.header = QWidget()
        self.header.setObjectName("header")
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(14, 6, 6, 4)
        bar.setSpacing(8)
        self.back = QToolButton()
        self.back.setObjectName("tool")
        self.back.setText("\u2190 Back")
        self.back.setToolTip("Back to the file you came from (Alt+Left)")
        self.back.clicked.connect(self.go_back)
        self.back.hide()
        bar.addWidget(self.back)
        self.name = QLabel()
        self.name.setObjectName("viewerName")
        bar.addWidget(self.name)
        bar.addStretch(1)
        self.convert_btn = QToolButton()
        self.convert_btn.setObjectName("tool")
        self.convert_btn.setText("Convert…")
        self.convert_btn.setToolTip("Convert this file: to a PDF, a Word file, a web page and more, in Latheport's "
                                    "main window (unsaved changes are saved first if you say so)")
        self.convert_btn.clicked.connect(self.convert_file)
        bar.addWidget(self.convert_btn)
        bar.addSpacing(6)
        self.switch = QWidget()
        self.switch.setObjectName("switch")
        row = QHBoxLayout(self.switch)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.switch_group = QButtonGroup(self)
        self.switch_buttons = {}
        for name in LAYOUTS:
            b = QPushButton(LAYOUT_NAMES[name])
            b.setObjectName("pill")
            b.setCheckable(True)
            b.setToolTip(f"{LAYOUT_NAMES[name]} (Ctrl+L goes round View, Side by side and Write)")
            b.clicked.connect(lambda _c=False, n=name: self.set_layout(n))
            self.switch_group.addButton(b)
            self.switch_buttons[name] = b
            row.addWidget(b)
        bar.addWidget(self.switch)
        bar.addSpacing(10)
        self.caption = CaptionButtons(theme.THEME)
        bar.addWidget(self.caption)
        root.addWidget(self.header)

        self.tools = QWidget()
        self.tools.setObjectName("tools")
        tl = QHBoxLayout(self.tools)
        tl.setContentsMargins(10, 2, 10, 4)
        tl.setSpacing(2)
        self.tool_buttons = {}
        for key, label, tip, fn in (
                ("bold", "B", "Bold (Ctrl+B)", lambda: self.editor.bold()),
                ("italic", "I", "Italic (Ctrl+I)", lambda: self.editor.italic()),
                ("link", "Link", "Link (Ctrl+K)", lambda: self.editor.link()),
                ("list", "List", "Bulleted list (Ctrl+Shift+8)", lambda: self.editor.bullet_list()),
                ("task", "Task", "Task list (Ctrl+Shift+9)", lambda: self.editor.task_list()),
                ("table", "Table", "Table (Ctrl+Alt+T)", lambda: self.editor.table()),
                ("picture", "Picture", "Picture: one from this computer, saved next to the file (Ctrl+Shift+P)",
                 lambda: self.choose_picture()),
                ("code", "Code", "Code (Ctrl+E)", lambda: self.editor.code())):
            b = QToolButton()
            b.setObjectName("tool")
            b.setText(label)
            b.setToolTip(tip)
            b.setAccessibleName(tip.split(" (")[0])
            b.clicked.connect(fn)
            if key == "bold":
                f = b.font()
                f.setBold(True)
                b.setFont(f)
            elif key == "italic":
                # a sloped sans "I" reads as a slash; a serif one doesn't (on the button itself: the house style
                # sheet's font for the tool buttons would win over setFont)
                serif = theme.css(theme.installed("Georgia", "Times New Roman"), "serif")
                b.setStyleSheet(f"font-family: {serif}; font-style: italic; font-size: 10.5pt;")
            self.tool_buttons[key] = b
            tl.addWidget(b)
            if key in ("italic", "link", "table", "code"):
                tl.addSpacing(6)
        tl.addStretch(1)
        for key, label, tip in (("find", "Find", "Find and replace (Ctrl+F, Ctrl+H)"),
                                ("outline", "Outline", "Headings down the side (Ctrl+Shift+O)"),
                                ("numbers", "Line numbers", "Line numbers beside the source")):
            b = QToolButton()
            b.setObjectName("tool")
            b.setText(label)
            b.setToolTip(tip)
            b.setCheckable(key != "find")
            self.tool_buttons[key] = b
            tl.addWidget(b)
        self.tool_buttons["find"].clicked.connect(lambda: self.show_find(False))
        self.tool_buttons["outline"].toggled.connect(self.set_outline)
        self.tool_buttons["numbers"].toggled.connect(self.set_line_numbers)
        root.addWidget(self.tools)

        self.banner = _Banner()
        root.addWidget(self.banner)
        self.findbar = _FindBar()
        root.addWidget(self.findbar)

        self.split = QSplitter(Qt.Horizontal)
        self.split.setObjectName("split")
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(1)
        self.outline = QTreeWidget()
        self.outline.setObjectName("outline")
        self.outline.setHeaderHidden(True)
        self.outline.setIndentation(12)
        self.outline.setMinimumWidth(160)
        self.outline.itemClicked.connect(self._outline_clicked)
        self.editor = SourceEditor(dark=self.dark)
        self.page = MarkdownView()
        self.compare = QPlainTextEdit()  # their version, beside mine, when another program changed the file
        self.compare.setReadOnly(True)
        self.compare.setFont(self.editor.font())
        self.compare.hide()
        for w in (self.outline, self.editor, self.page, self.compare):
            self.split.addWidget(w)
        self.split.setStretchFactor(0, 0)
        for i in (1, 2, 3):
            self.split.setStretchFactor(i, 1)
        root.addWidget(self.split, 1)

        self.status = QWidget()
        self.status.setObjectName("statusLine")
        sl = QHBoxLayout(self.status)
        sl.setContentsMargins(14, 3, 14, 5)
        self.message = QLabel("")
        self.message.setObjectName("muted")
        self.counts = QLabel("")
        self.counts.setObjectName("muted")
        sl.addWidget(self.message, 1)
        sl.addWidget(self.counts)
        root.addWidget(self.status)

        self.editor.document().contentsChange.connect(self._changed)
        self.editor.document().modificationChanged.connect(lambda _m: self._title())
        self.editor.scrolled.connect(self._editor_scrolled)
        self.editor.cursorPositionChanged.connect(self._show_counts_soon)
        self.editor.picture_wanted.connect(self.add_pictures)
        self.page.verticalScrollBar().valueChanged.connect(self._page_scrolled)
        self.page.task_clicked.connect(self.tick)
        self.page.grown.connect(self._page_grown)
        self._was_read.connect(self._read_done)
        self.page.file_link.connect(self.follow_link)
        self.page.web_link.connect(self._web)
        fb = self.findbar
        fb.find.textChanged.connect(lambda _t: self._find_soon.start())
        fb.case.toggled.connect(lambda _t: self._find_soon.start())
        fb.word.toggled.connect(lambda _t: self._find_soon.start())
        fb.find.returnPressed.connect(lambda: self.find_next(1))
        fb.next.clicked.connect(lambda: self.find_next(1))
        fb.prev.clicked.connect(lambda: self.find_next(-1))
        fb.one.clicked.connect(self.replace_one)
        fb.all.clicked.connect(self.replace_all)
        fb.close_btn.clicked.connect(self.hide_find)
        self.apply_settings()

    def apply_settings(self) -> None:
        """Line numbers, soft wrap and the outline as the settings say (Settings changes them too)."""
        on = str(self.settings.value(NUMBERS_KEY, "false")) == "true"
        self.tool_buttons["numbers"].setChecked(on)
        self.editor.set_line_numbers(on)
        outline_on = str(self.settings.value(OUTLINE_KEY, "false")) == "true"
        self.tool_buttons["outline"].setChecked(outline_on)
        self.outline.setVisible(outline_on)
        self.editor.set_wrap(str(self.settings.value(WRAP_KEY, "true")) != "false")

    def _shortcuts(self) -> None:
        e = self.editor
        for keys, fn in (("Ctrl+L", self.next_layout), ("Ctrl+S", self.save), ("Ctrl+F", lambda: self.show_find(False)),
                         ("Ctrl+H", lambda: self.show_find(True)), ("F3", lambda: self.find_next(1)),
                         ("Shift+F3", lambda: self.find_next(-1)), ("Alt+Left", self.go_back),
                         ("Ctrl+B", e.bold), ("Ctrl+I", e.italic), ("Ctrl+K", lambda: e.link()),
                         ("Ctrl+Shift+8", e.bullet_list), ("Ctrl+Shift+9", e.task_list), ("Ctrl+Alt+T", e.table),
                         ("Ctrl+Shift+P", self.choose_picture), ("Ctrl+E", e.code),
                         ("Ctrl+Shift+O", lambda: self.tool_buttons["outline"].toggle())):
            s = QShortcut(QKeySequence(keys), self)
            s.setContext(Qt.WindowShortcut)
            s.activated.connect(fn)
        esc = QShortcut(QKeySequence("Esc"), self.findbar)
        esc.setContext(Qt.WidgetWithChildrenShortcut)
        esc.activated.connect(self.hide_find)

    def _timers(self) -> None:
        def single(ms: int, fn) -> QTimer:
            t = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(ms)
            t.timeout.connect(fn)
            return t
        self._follow = single(FOLLOW_MS, self._follow_now)
        self._repart = single(60, self._repart_now)
        self._draft = single(DRAFT_MS, self.keep_draft)
        self._count = single(COUNT_MS, self._show_counts)
        self._find_soon = single(150, self._find_changed)
        self._outside_soon = single(WATCH_SETTLE_MS, self.check_outside)
        self._settle_soon = single(FIRST_FALLBACK_MS, self._settle)  # in case nothing paints

    def set_dark(self, dark: bool) -> None:
        self.dark = dark
        t = theme.palette(dark)
        self.setStyleSheet(
            f"MarkdownWindow {{ background: {t['bg']}; }}"
            f" QToolButton#tool {{ font-size: 9.5pt; color: {t['text']}; padding: 3px 9px; border-radius: 6px; }}"
            f" QToolButton#tool:hover {{ background: {t['accent_soft']}; }}"
            f" QToolButton#tool:checked {{ background: {t['accent_soft']}; color: {t['accent']}; }}"
            f" #tools, #statusLine, #findBar {{ background: {t['bg']}; }}"
            f" QSplitter#split::handle {{ background: {t['border']}; }}"
            f" QTreeWidget#outline {{ background: {t['bg']}; border: none; padding: 6px 2px; }}"
            f" QTreeWidget#outline::item {{ padding: 3px 4px; border-radius: 5px; }}"
            f" QTreeWidget#outline::item:selected {{ background: {t['accent_soft']}; color: {t['text']}; }}"
            f" QPlainTextEdit {{ border: none; font-family: {source_css()}; font-size: 14px; }}")
        self.editor.set_dark(dark)
        self.page.set_dark(dark)
        self.compare.setStyleSheet(f"QPlainTextEdit {{ background: {t['surface']}; color: {t['text']}; }}")

    # ---------------------------------------------------------------- files

    def _open(self, path: Path, line: float = 1.0) -> None:
        """Loads path into the editor (one undo history per file) and offers back a draft kept by a crash."""
        self.path = path
        self._offered = None  # the draft offered back and not answered yet: it stays on disk until it is
        try:
            self.loaded = mdfile.load(path)
        except OSError as exc:
            self.loaded = mdfile.Loaded("")
            self.say(f"Can't open {path.name}: {exc.strerror or exc}.")
        self.watcher.removePaths(self.watcher.files())
        self._watch()
        self._set_text(self.loaded.text, undoable=False)
        if not (FIRST_SCREEN_FIRST and self.reading.read_start(self.loaded.text, START_CHARS)):  # long: the rest later
            self.reading.read_all(self.loaded.text)
        elif self._painted:  # a link followed in an open window: once the new page is painted
            self._settle_after_paint()
        self._defs = self._notes = None
        self.part = (0, 0)
        self._page_stale = True
        self.banner.done()
        self._close_compare()
        self.back.setVisible(bool(self.history))
        self._title()
        draft = mdfile.read_draft(path)
        if draft is not None and any(t != self.loaded.text for t in mdfile.draft_texts(draft)):
            self._offered = draft
            when = time.strftime("%d %b %Y at %H:%M", time.localtime(float(draft.get("time", 0) or 0)))
            note = " The file has changed since then." if draft.get("digest") != self.loaded.digest else ""
            self.banner.ask("draft", f"Unsaved changes to {path.name} from {when} were kept when the window last "
                                     f"closed without saving.{note}",
                            [("Restore them", self.restore_draft), ("Throw them away", self.discard_draft)])
        elif draft is not None:
            mdfile.remove_draft(path)
        if line > 1:
            QTimer.singleShot(0, lambda: self.editor.scroll_to_line(line))

    def _watch(self) -> None:
        if self.path.exists() and on_this_computer(self.path, self.path.parent):
            self.watcher.addPath(str(self.path))

    def _set_text(self, text: str, undoable: bool) -> None:
        self._lines = text.count("\n") + 1
        if undoable:  # the user can undo back to what was there
            cur = QTextCursor(self.editor.document())
            cur.beginEditBlock()
            cur.select(QTextCursor.Document)
            cur.insertText(text)
            cur.endEditBlock()
        else:
            self._loading = True
            try:
                self.editor.setPlainText(text)
            finally:
                self._loading = False
            self.editor.document().setModified(False)
            self._lines = self.editor.blockCount()
        self._show_counts()

    def text(self) -> str:
        return self.editor.toPlainText()

    @property
    def modified(self) -> bool:
        return self.editor.document().isModified()

    def _title(self) -> None:
        mark = "\u25cf " if self.modified else ""
        self.name.setText(f"{mark}{self.path.name}")
        self.name.setToolTip(str(self.path) + (" (unsaved changes)" if self.modified else ""))
        self.setWindowTitle(f"{mark}{self.path.name} \u00b7 Latheport")

    def save(self) -> bool:
        """Ctrl+S: writes the file (atomically, its encoding and line endings kept) and drops the draft."""
        try:
            before = self.loaded.encoding
            self.loaded = mdfile.save(self.path, self.text(), self.loaded)
        except mdfile.SaveError as exc:
            self.say(str(exc))
            return False
        self.editor.document().setModified(False)
        self._draft.stop()
        self._drop_draft()
        if not self.watcher.files():
            self._watch()
        if self.banner.kind == "gone":
            self.banner.done()
        note = ""
        if self.loaded.encoding != before:
            note = (f" as {mdfile.ENCODING_NAMES[self.loaded.encoding]}: "
                    f"{mdfile.ENCODING_NAMES.get(before, before)} has no room for some of its characters")
        self.say(f"Saved{note}.")
        return True

    def keep_draft(self) -> None:
        if self.modified:
            try:
                mdfile.write_draft(self.path, self.text(), self.loaded.digest, self._offered)
            except OSError:
                pass  # no draft this time; the next change tries again

    def _drop_draft(self) -> None:
        """This window's own draft goes. One it offered back and got no answer about stays, for the next time."""
        if self._offered is None:
            mdfile.remove_draft(self.path)
            return
        try:
            mdfile.put_draft(self.path, self._offered)
        except OSError:
            pass  # the one on disk holds it too

    def restore_draft(self) -> None:
        draft, self._offered = self._offered, None
        self.banner.done()
        if draft is not None:
            typed, texts = self.modified, mdfile.draft_texts(draft)
            for text in texts:
                self._set_text(text, undoable=True)
            back = "what was here" if typed else "the file as saved" if len(texts) == 1 else "the changes kept before them"
            self.say(f"Unsaved changes restored. Ctrl+Z goes back to {back}.")

    def discard_draft(self) -> None:
        self._offered = None
        mdfile.remove_draft(self.path)
        self.banner.done()

    # -- changes by another program

    def check_outside(self) -> None:
        """Was the file changed, deleted or renamed by another program? Reload it when nothing here is unsaved;
        ask otherwise. Never writes over it."""
        what = mdfile.changed_on_disk(self.path, self.loaded)
        if self.path.exists() and str(self.path) not in self.watcher.files():
            self._watch()  # a save by replacing the file ends the watch on the old one
        if what == "gone":
            if self.banner.kind != "gone":
                self.banner.ask("gone", f"{self.path.name} was deleted or renamed by another program. Your text "
                                        f"is still here: Save writes it back.", [("Save", self.save)])
            return
        if self.banner.kind == "gone":
            self.banner.done()
        if what != "changed":
            return
        if not self.modified:
            line = self.editor.top_line()
            self._reload()
            self.editor.scroll_to_line(line)
            self.say(f"Reloaded: {self.path.name} was changed by another program.")
        elif self.banner.kind != "outside":
            self.banner.ask("outside", f"{self.path.name} was changed by another program, and you have unsaved "
                                       f"changes here.",
                            [("Keep mine", self.keep_mine), ("Load theirs", self.load_theirs),
                             ("Compare side by side", self.compare_versions)])

    def _reload(self) -> None:
        try:
            self.loaded = mdfile.load(self.path)
        except OSError as exc:
            self.say(f"Can't read {self.path.name}: {exc.strerror or exc}.")
            return
        self._set_text(self.loaded.text, undoable=True)
        self.editor.document().setModified(False)
        self.reading.read_all(self.loaded.text)
        self._page_stale = True
        self._defs = self._notes = None
        self.part = (0, 0)
        self._update_page(force=True)

    def keep_mine(self) -> None:
        """Their version stays on disk until Save writes mine over it (the user's choice, so it's not silent)."""
        try:
            theirs = mdfile.load(self.path)
            self.loaded.digest, self.loaded.mtime_ns, self.loaded.size = theirs.digest, theirs.mtime_ns, theirs.size
        except OSError:
            pass
        self.banner.done()
        self._close_compare()
        self.say("Keeping your text. Save writes it over the other program's version.")

    def load_theirs(self) -> None:
        self.banner.done()
        self._close_compare()
        self._drop_draft()
        self._reload()
        self.say(f"Loaded the other program's version of {self.path.name}. Ctrl+Z gets yours back.")

    def compare_versions(self) -> None:
        """Their version beside mine (in the page's place), the lines that differ marked on both sides."""
        try:
            theirs = mdfile.load(self.path).text
        except OSError as exc:
            self.say(f"Can't read {self.path.name}: {exc.strerror or exc}.")
            return
        self.compare.setPlainText(theirs)
        mine_lines, their_lines = self.text().split("\n"), theirs.split("\n")
        mine_marks, their_marks = [], []
        sm = difflib.SequenceMatcher(None, mine_lines, their_lines, autojunk=False)
        for tag, a0, a1, b0, b1 in sm.get_opcodes():
            if tag != "equal":
                mine_marks.extend(range(a0, a1))
                their_marks.extend(range(b0, b1))
        self.diff = (mine_marks, their_marks)
        self._mark_lines(self.compare, their_marks)
        self._mark_lines(self.editor, mine_marks, keep=True)
        self.compare.show()
        self.page.hide()
        self.editor.show()
        self.say(f"Yours on the left, theirs on the right: {len(mine_marks)} of your lines and {len(their_marks)} "
                 f"of theirs differ.")

    def _mark_lines(self, edit, numbers: list[int], keep: bool = False) -> None:
        colour = QColor("#5a3a22" if self.dark else "#ffe8d6")
        sels = []
        doc = edit.document()
        for n in numbers[:5000]:
            block = doc.findBlockByNumber(n)
            if not block.isValid():
                continue
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(colour)
            sel.format.setProperty(QTextFormat.FullWidthSelection, True)
            sel.cursor = QTextCursor(block)
            sels.append(sel)
        if keep:
            edit._find_selections = sels
            edit._current_line()
        else:
            edit.setExtraSelections(sels)

    def _close_compare(self) -> None:
        if self.compare.isVisible() or getattr(self, "diff", None):
            self.compare.hide()
            self.diff = None
            self.editor.set_find_marks([])
            if self.layout_name:
                self.set_layout(self.layout_name, remember=False)

    # ---------------------------------------------------------------- layouts

    def set_layout(self, name: str, remember: bool = True) -> None:
        line = self.reading_line()
        self.layout_name = name
        for n, b in self.switch_buttons.items():
            b.setChecked(n == name)
        comparing = self.compare.isVisible()
        self.editor.setVisible(name != "view" or comparing)
        self.page.setVisible(name != "write" and not comparing)
        self.tools.setVisible(name != "view")
        self.tool_buttons["numbers"].setVisible(name != "view")
        if remember:
            self.settings.setValue(LAYOUT_KEY, name)
        self.findbar.set_replacing(self.findbar.isVisible() and name != "view" and self._replacing)
        self.page.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self._update_page(force=True, line=line)
        self._fill_outline()
        if name == "view":
            self.page.setFocus()
        else:
            self.editor.setFocus()
        QTimer.singleShot(0, lambda: self.scroll_to(line))

    def next_layout(self) -> None:
        self.set_layout(LAYOUTS[(LAYOUTS.index(self.layout_name) + 1) % len(LAYOUTS)])

    def reading_line(self) -> float:
        """The source line at the top of what is being read: the source's in Side by side and Write, the page's in
        View."""
        if not self.layout_name:
            return 1.0
        if self.layout_name == "view":
            got = self.page.line_at_y(self.page.verticalScrollBar().value())
            return got if got is not None else 1.0
        return self.editor.top_line()

    def scroll_to(self, line: float) -> None:
        if self._view_partial and not self.part[0] <= line <= self.part[1]:
            self.finish_page()  # View's first screen doesn't reach it: the whole page now
        if self.layout_name == "view" and not self.page.whole and self.page.y_for_line(line) is None:
            self.page.grow_to(line)  # the page hasn't grown that far yet
        self._syncing = True
        try:
            if self.layout_name != "view":
                self.editor.scroll_to_line(line)
            if self.layout_name != "write":
                self._page_to(line)
        finally:
            self._syncing = False

    # ---------------------------------------------------------------- the page following the source

    def _changed(self, pos: int, removed: int, added: int) -> None:
        rev = self.editor.document().revision()
        if self._loading or rev == self._revision:  # colouring changes formats only: not an edit
            return
        self._revision = rev
        lines = self.editor.blockCount()
        delta = lines - self._lines
        self._lines = lines
        at = self.editor.document().findBlock(pos).blockNumber() + 1
        if delta:
            self.reading.moved(at, delta)
        first, last = self.part
        inside = self.part != (0, 0) and first <= at <= last
        if self.part != (0, 0):
            if at < first:
                self.part = (first + delta, last + delta)
            elif at <= last:
                self.part = (first, max(first, last + delta))
        if not inside:
            self._defs = None  # an edit outside the part: the definitions from outside it are looked for again
            self._notes = None  # ... and the footnotes referred to before it
        elif self._defs is not None and self._defs[0] == (first, last):
            self._defs = (self.part, self._defs[1])
        self._page_stale = True
        self._find_cache = (-1, "", [])
        if not self._follow.isActive():
            wait = max(FOLLOW_MS, int(FOLLOW_SHARE * 1000 * (self.follow_times[-1] if self.follow_times else 0)))
            self._follow.start(wait)
        if self.modified and not self._draft.isActive():
            self._draft.start()
        self._count.start()

    def _follow_now(self) -> None:
        if self.layout_name == "view":  # a task box ticked on the page: the page shows it already
            return
        t = time.perf_counter()
        if self._update_page():
            self.follow_times.append(time.perf_counter() - t)
        self._fill_outline()

    def _update_page(self, force: bool = False, line: float | None = None) -> bool:
        """The page made again from the source: the whole document in View, a part around `line` (by default the
        place being read) in Side by side; in Write only the headings are read (for the outline)."""
        if not (self._page_stale or force):
            return False
        self._page_stale = False
        base = self.path.parent
        if self._view_partial or not self.page.whole:  # View left before the rest came: its scroll bar's room goes
            self.page.hold_bar(False)
        self._view_partial = False
        if self.layout_name == "view":
            if FIRST_SCREEN_FIRST and self.editor.document().characterCount() > 2 * PART_CHARS:
                # a long page: the first screen first (the part around the place being read, as Side by side
                # shows it), the whole page once that is painted (_view_rest); Qt lays the whole page out at once
                first, last = self._part_around(line if line is not None else 1.0)
                text, n, end, skip = self._part_text(first, last, notes=True)
                if not (first == 1 and end):
                    was, self._syncing = self._syncing, True
                    try:
                        self.page.set_markdown(text, base, first_line=first, part=True, lines=n, end=end, skip=skip)
                    finally:
                        self._syncing = was
                    self.part = (first, last)
                    self._view_partial = True
                    self.page.hold_bar(True)
                    self._settle_after_paint()
                    return True
            self._view_whole()
            return True
        if line is None and self.part != (0, 0) and self.layout_name == "side" and self._in_middle(
                self._part_middle()):
            first, last = self.part  # typing inside the part: the same part, made again
        else:
            if line is None:
                line = self.editor.top_line() if self.part == (0, 0) or self.layout_name == "write" else None
            first, last = self._part_around(line if line is not None else self._part_middle())
        writing = self.layout_name == "write"
        text, n, end, skip = self._part_text(first, last, notes=not writing)
        if writing:
            self._read_only(text, first, n)
            return True
        # the scroll bar jumps as the text is replaced: that is not the reader scrolling the page
        was, self._syncing = self._syncing, True
        try:
            self.page.set_markdown(text, base, first_line=first, part=(first > 1 or not end), lines=n, end=end,
                                   skip=skip)
            self.part = (first, last)
            self.reading.put(first, last, self.page.lines, self.page.headings)
            whole = first == 1 and end
            self.page.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded if whole else Qt.ScrollBarAlwaysOff)
        finally:
            self._syncing = was
        self._page_to(self.editor.top_line())
        return True

    def _view_whole(self, shown: int = 0, apart: bool = False, read: PageRead | None = None) -> None:
        """The whole document on the page (View); the reading from it. The rest: as mdview's set_markdown."""
        self.page.set_markdown(self.text(), self.path.parent, shown=shown, apart=apart, read=read)
        self.reading.blocks = list(self.page.lines)
        self.reading.headings = list(self.page.headings)
        self.reading.whole = True
        self.part = (1, self._lines)
        if self.page.whole or not apart:
            self.page.hold_bar(False)

    def _view_rest(self, read: PageRead) -> None:
        """View's first screen is painted: now the whole page, at the same place, with its scroll bar."""
        if not self._view_partial:
            return
        self._view_partial = False
        if self.layout_name != "view":
            return
        first, last = self.part
        self._view_whole(shown=last if first == 1 else 0, apart=first > 1, read=read)
        self._fill_outline()

    def _page_grown(self) -> None:
        """A long page is all there: a search goes over all of it."""
        self._find_cache = (-1, "", [])
        if self.findbar.isVisible() and self.layout_name == "view":
            self._find_changed()

    def finish_page(self) -> None:
        """Whatever still waits for the first paint, now (a jump, a find or an anchor needs the whole page)."""
        if self._view_partial or not self.reading.whole:
            self._settle(at_once=True)
        if self.layout_name == "view":
            self.page.grow_to()

    def _settle_after_paint(self) -> None:
        self.page._after_paint = self._settle
        self._settle_soon.start(FIRST_FALLBACK_MS)

    def _settle(self, at_once: bool = False) -> None:
        """After the first screen is painted: the rest of a long page in View, and the rest of the reading. The file
        is read on another thread, the window answering meanwhile (at_once: here, now)."""
        self._settle_soon.stop()
        if self.page._after_paint == self._settle:
            self.page._after_paint = None
        if not self._view_partial and self.reading.whole:
            return
        if at_once:
            self._read_in(read_page(self.text()))
        elif not self._being_read:
            self._being_read = True
            text = self.text()

            def run() -> None:
                read = read_page(text)
                with contextlib.suppress(RuntimeError):  # the window was closed meanwhile
                    self._was_read.emit(text, read)
            threading.Thread(target=run, daemon=True).start()

    def _read_done(self, text: str, read: PageRead) -> None:
        self._being_read = False
        if not self._view_partial and self.reading.whole:
            return  # it couldn't wait and was read here
        if text == self.text():
            self._read_in(read)
        else:
            self._settle()  # typed in meanwhile, or another file by now

    def _read_in(self, read: PageRead) -> None:
        if self._view_partial:
            self._view_rest(read)
        if not self.reading.whole:
            self.reading.take(read.rendered)
            self._fill_outline()

    def eventFilter(self, obj, event) -> bool:
        if not self._painted and event.type() == QEvent.Paint:
            self._painted = True
            QTimer.singleShot(0, self._settle)
        return super().eventFilter(obj, event)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        if not self._painted:
            self._settle_soon.start(FIRST_FALLBACK_MS)

    def _read_only(self, text: str, first: int, n: int) -> None:
        from bookport.fmt import gfm
        r = gfm.render(take_maths(text)[0], "gfm", tagfilter=False)
        shift = first - 1
        blocks = [(a + shift, b + shift) for a, b, _ in r.blocks if a <= n]
        heads = [h._replace(line=h.line + shift) for h in r.headings if h.line <= n]
        self.reading.put(first, first + n - 1, blocks, heads)

    def _part_middle(self) -> float:
        """Where the next part goes: around the cursor while typing, else around the top of the source shown."""
        cur_line = self.editor.textCursor().blockNumber() + 1
        first, last = self.editor.visible_lines()
        return cur_line if first + 1 <= cur_line <= last + 1 else self.editor.top_line()

    def _part_around(self, line: float) -> tuple[int, int]:
        """Source lines first..last of the top-level blocks around `line`, about PART_CHARS of them, more after it
        than before (the screen shows what follows the top line)."""
        if not self.reading.whole and (not self.reading.blocks or line > self.reading.known_to - 1):
            self.reading.read_all(self.text())  # beyond what was read on opening: read it all now
        blocks = self.reading.blocks
        total = self._lines
        if not blocks:
            return 1, total
        doc = self.editor.document()

        def pos(n: int) -> int:  # where source line n starts (past the end: the end)
            b = doc.findBlockByNumber(n - 1)
            return b.position() if b.isValid() else doc.characterCount()
        if doc.characterCount() <= PART_CHARS:
            return 1, total
        firsts = [a for a, _ in blocks]
        i = max(0, bisect.bisect_right(firsts, int(line)) - 1)
        lo, hi = i, i
        size = pos(blocks[i][1] + 1) - pos(blocks[i][0])
        while size < PART_CHARS and (lo > 0 or hi < len(blocks) - 1):
            grow_down = hi < len(blocks) - 1 and (lo == 0 or (hi - i) <= 2 * (i - lo))
            if grow_down:
                hi += 1
                size += pos(blocks[hi][1] + 1) - pos(blocks[hi - 1][1] + 1)
            else:
                lo -= 1
                size += pos(blocks[lo + 1][0]) - pos(blocks[lo][0])
        first = 1 if lo == 0 else blocks[lo][0]
        if hi < len(blocks) - 1:
            last = blocks[hi + 1][0] - 1
        else:  # the last block known: the document's, or the last read on opening
            last = total if self.reading.whole else self.reading.known_to
        return first, max(first, last)

    def _part_text(self, first: int, last: int, notes: bool = False) -> tuple[str, int, bool, int]:
        """(the part's source with the definitions from the rest of the document after it, its line count, whether
        it reaches the end, the lines put before it). With notes: a line before the part refers to each footnote
        the document refers to before it, in order, so the part's footnotes get the numbers the whole page gives
        them (GitHub numbers them by first reference) and a part at the end lists them all."""
        doc = self.editor.document()
        a = doc.findBlockByNumber(first - 1)
        b = doc.findBlockByNumber(last - 1)
        end = last >= self._lines
        if first == 1 and end:
            text = self.text()
            return text, self._lines, True, 0
        cur = QTextCursor(doc)
        cur.setPosition(a.position())
        cur.setPosition(b.position() + b.length() - 1, QTextCursor.KeepAnchor)
        part = cur.selectedText().replace("\u2029", "\n")
        n = last - first + 1
        defs = self._outside_defs(first, last)
        if defs:
            part = part + "\n\n\n" + "\n\n".join(defs) + "\n"
        skip = 0
        before = self._notes_before(first, a.position()) if notes and first > 1 else []
        if before:
            part = "".join(f"[^{label}]" for label in before) + "\n\n" + part
            skip = 2
        return part, n, end, skip

    def _notes_before(self, first: int, start: int) -> list[str]:
        """The footnote labels the document refers to before source line `first` (at text position `start`), each
        once, in the order first referred to; only those with a definition (a reference without one is text)."""
        if self._notes is not None and self._notes[0] == first:  # typing in or after the part can't change them
            return self._notes[1]
        whole = self.text()
        found: list[str] = []
        if "[^" in whole:
            defined = {_note_key(m.group(1)) for m in _NOTE_DEF.finditer(whole)}
            seen: set[str] = set()
            for m in _NOTE_REF.finditer(whole, 0, start):
                key = _note_key(m.group(1))
                if key in defined and key not in seen:
                    seen.add(key)
                    found.append(m.group(1))
        self._notes = (first, found)
        return found

    def _outside_defs(self, first: int, last: int) -> list[str]:
        """The link and footnote definitions outside source lines first..last. Found by one look through the whole
        text per part (typing inside the part can't change the ones outside it)."""
        if self._defs is None or self._defs[0] != (first, last):
            doc = self.editor.document()
            found: list[str] = []
            if not doc.find("]:").isNull():
                whole = self.text()
                start = doc.findBlockByNumber(first - 1).position()
                b = doc.findBlockByNumber(last - 1)
                stop = b.position() + b.length()
                found = [m.group() for m in _DEFS.finditer(whole) if m.start() < start or m.start() >= stop]
            self._defs = ((first, last), found)
        return self._defs[1]

    def _page_to(self, line: float) -> None:
        """Scroll the page so source line `line` is at its top; a line outside the part moves the part."""
        if not self.page.isVisible() and self.layout_name != "view":
            return
        y = self.page.y_for_line(line)
        if y is None:
            if self.layout_name == "side":
                self._repart.start(0)
            return
        self._syncing = True
        try:
            # up, not to the nearest: a pixel short of a block is still the block before it
            self.page.verticalScrollBar().setValue(max(0, math.ceil(y - 13)))
        finally:
            self._syncing = False

    def _editor_scrolled(self) -> None:
        self._highlight_outline()
        if self._syncing or self.layout_name != "side" or self.compare.isVisible():
            return
        line = self.editor.top_line()
        if self.part != (0, 0) and not self._in_middle(line):
            self._repart.start()
        self._page_to(line)

    def _in_middle(self, line: float) -> bool:
        first, last = self.part
        if first == 1 and last >= self._lines:
            return True
        span = max(1, last - first)
        lo = first + span // 5 if first > 1 else 1
        hi = last - span // 3 if last < self._lines else self._lines
        return lo <= line <= hi

    def _repart_now(self) -> None:
        if self.layout_name != "side":
            return
        self._page_stale = True
        self._update_page(line=self.editor.top_line())

    def _page_scrolled(self, value: int) -> None:
        if self._syncing:
            return
        line = self.page.line_at_y(value + 13)
        if line is None:
            return
        if self.layout_name == "side" and not self.compare.isVisible():
            self._syncing = True
            try:
                self.editor.scroll_to_line(line)
            finally:
                self._syncing = False
            if not self._in_middle(line):
                self._repart.start()
        self._highlight_outline(line)

    # ---------------------------------------------------------------- the page's clicks

    def tick(self, line: int, ticked: bool) -> None:
        """A task box clicked on the page: the source line changes (one undo step) and the box shows it at once."""
        if self.editor.set_task(line, ticked):
            self.page.tick(line, ticked)
        else:
            self.say("That task box has moved in the source; the page is being made again.")
            self._update_page(force=True)

    def follow_link(self, target: str, fragment: str) -> None:
        """A link to another file: a Markdown file opens here (Back returns); anything else is said, not opened.
        Nothing on another computer is touched unless this file came from that same share."""
        path = Path(target)
        if not on_this_computer(target, self.path.parent) or _link_elsewhere(path, self.path.parent):
            self.say(f"Not opened: {path.name} is on another computer.")
            return
        if path.suffix.lower() not in MARKDOWN_EXTS:
            self.say(f"{path.name} is not a Markdown file: open it from Explorer.")
            return
        if not path.is_file():
            self.say(f"{path.name} isn't there.")
            return
        if path.resolve() == self.path and fragment:
            self.finish_page()
            self.page.scroll_to_id(fragment)
            return
        if not self._may_leave():
            return
        self.history.append((self.path, self.reading_line()))
        self._open(path.resolve())
        self.set_layout(self.layout_name, remember=False)
        if fragment:
            QTimer.singleShot(0, lambda: self.page.scroll_to_id(fragment))

    def go_back(self) -> None:
        if not self.history or not self._may_leave():
            return
        path, line = self.history.pop()
        self._open(path)
        self.set_layout(self.layout_name, remember=False)
        QTimer.singleShot(0, lambda: self.scroll_to(line))

    def _web(self, url: str) -> None:
        if url.lower().startswith(("http://", "https://", "mailto:")):
            self.open_web(url)

    def _may_leave(self) -> bool:
        """Before this file goes (a link, Back, closing): unsaved changes are saved, thrown away, or it stays."""
        if not self.modified:
            self._drop_draft()
            return True
        answer = self.ask_close()
        if answer == "save":
            return self.save()
        if answer == "discard":
            self._drop_draft()
            self.editor.document().setModified(False)
            return True
        return False

    def convert_file(self) -> bool:
        """Convert... in the title bar: the file goes to Latheport's main window, where it is converted as any file
        is (to a PDF, a Word file, a web page...). Unsaved changes: saved first, or the file converted as last
        saved, or nothing done, as the user answers."""
        if self.modified:
            answer = self.ask_save_first()
            if answer == "cancel" or answer == "save" and not self.save():
                return False
        if not self.path.is_file():
            self.say(f"{self.path.name} isn't there to convert: Save writes it back first.")
            return False
        self.convert(self.path)
        self.say(f"{self.path.name} is in Latheport's main window, to be converted.")
        return True

    def _ask_save_first(self) -> str:
        return self._ask_close(f"Save the changes to {self.path.name} before converting it?",
                               (("Cancel", "cancel"), ("Convert as last saved", "saved"), ("Save and convert", "save")))

    def _follow_theme(self, *_args) -> None:
        self.set_dark(theme.is_dark())

    def _ask_close(self, question: str = "", answers=None) -> str:
        words = question or f"Save the changes to {self.path.name}?"
        return ask.choose(self, "Unsaved changes", words, answers) if answers else ask.save_first(self, words)

    def closeEvent(self, e) -> None:
        if not self._may_leave():
            e.ignore()
            return
        self._draft.stop()
        self.closed = True  # Qt deletes it soon: a double-click on its file now opens a new window (window_for)
        super().closeEvent(e)

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            self._outside_soon.start(0)  # back to the front: has anything changed the file meanwhile?

    # ---------------------------------------------------------------- pictures

    def choose_picture(self) -> None:
        got, _ = QFileDialog.getOpenFileName(self, "A picture to put in", str(self.path.parent),
                                             "Pictures (" + " ".join(f"*{e}" for e in PICTURE_EXTS) + ")")
        if got:
            self.add_picture_files([Path(got)])

    def add_pictures(self, mime) -> None:
        """Pictures pasted or dropped: files from this computer linked (copied next to the file when they are
        elsewhere), a picture on the clipboard saved next to the file as picture-N.png."""
        if mime.hasUrls() and all(u.isLocalFile() for u in mime.urls()):
            self.add_picture_files([Path(u.toLocalFile()) for u in mime.urls()])
            return
        img = QImage(mime.imageData()) if mime.hasImage() else QImage()
        if img.isNull():
            self.say("Nothing to put in: the clipboard holds no picture.")
            return
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.WriteOnly)
        img.save(buf, "PNG")
        buf.close()
        self._put_picture(bytes(data), "", "png")

    def add_picture_files(self, files: list[Path]) -> None:
        folder = self.path.parent
        for f in files:
            if not on_this_computer(f, folder):
                self.say(f"Not put in: {f.name} is on another computer.")
                continue
            if f.suffix.lower() not in PICTURE_EXTS or not f.is_file():
                self.say(f"Not put in: {f.name} is not a picture.")
                continue
            try:
                inside = f.resolve().is_relative_to(folder)
            except OSError:
                inside = False
            if inside:
                self.editor.insert_picture_link(mdfile.relative_link(folder, f.resolve()), f.stem)
                continue
            try:
                data = f.read_bytes()
            except OSError as exc:
                self.say(f"Can't read {f.name}: {exc.strerror or exc}.")
                continue
            self._put_picture(data, f.name, f.suffix)

    def _put_picture(self, data: bytes, hint: str, ext: str) -> None:
        try:
            saved = mdfile.save_picture(self.path.parent, data, hint, ext)
        except OSError as exc:
            self.say(f"The picture can't be saved next to {self.path.name}: {exc.strerror or exc}.")
            return
        self.editor.insert_picture_link(mdfile.relative_link(self.path.parent, saved), saved.stem)
        self.say(f"Saved {saved.name} next to {self.path.name}.")

    # ---------------------------------------------------------------- find and replace

    def show_find(self, replacing: bool) -> None:
        self.finish_page()  # find in View searches the whole page
        self._replacing = replacing
        fb = self.findbar
        fb.show()
        fb.set_replacing(replacing and self.layout_name != "view")
        target = self._find_target()
        sel = target.textCursor().selectedText()
        if sel and "\u2029" not in sel:
            fb.find.setText(sel)
        fb.find.setFocus()
        fb.find.selectAll()
        self._find_changed()

    def hide_find(self) -> None:
        self.findbar.hide()
        self.editor.set_find_marks([])
        self.page.setExtraSelections([])
        (self.page if self.layout_name == "view" else self.editor).setFocus()

    def _find_target(self):
        return self.page if self.layout_name == "view" else self.editor

    def matches(self) -> list[tuple[int, int]]:
        """Every match of the find box in the source (the page in View): (start, end) positions."""
        fb = self.findbar
        pat = find_pattern(fb.find.text(), fb.case.isChecked(), fb.word.isChecked())
        if pat is None:
            return []
        target = self._find_target()
        key = (target.document().revision(), f"{pat.pattern}/{pat.flags}/{id(target)}")
        if self._find_cache[:2] == key:
            return self._find_cache[2]
        text = target.toPlainText()
        spans = [m.span() for m in pat.finditer(text)]
        self._find_cache = (*key, spans)
        return spans

    def _find_changed(self) -> None:
        spans = self.matches()
        target = self._find_target()
        if target is self.editor:
            self.editor.set_find_marks(spans)
        self._show_find_count(spans)

    def _show_find_count(self, spans, current: int | None = None) -> None:
        fb = self.findbar
        if not fb.find.text():
            fb.count.setText("")
        elif not spans:
            fb.count.setText("No results")
        elif current is None:
            fb.count.setText(f"{len(spans):,} found")
        else:
            fb.count.setText(f"{current + 1:,} of {len(spans):,}")

    def find_next(self, step: int = 1) -> None:
        if not self.findbar.isVisible():
            self.show_find(False)
        spans = self.matches()
        if not spans:
            self._show_find_count(spans)
            return
        target = self._find_target()
        cur = target.textCursor()
        here = cur.selectionEnd() if step > 0 else cur.selectionStart()
        starts = [a for a, _ in spans]
        if step > 0:
            i = bisect.bisect_left(starts, here)
            i = 0 if i >= len(spans) else i
        else:
            i = bisect.bisect_left(starts, here) - 1
            i = len(spans) - 1 if i < 0 else i
        a, b = spans[i]
        c = QTextCursor(target.document())
        c.setPosition(a)
        c.setPosition(b, QTextCursor.KeepAnchor)
        target.setTextCursor(c)
        target.ensureCursorVisible()
        self._show_find_count(spans, i)

    def replace_one(self) -> None:
        if self.layout_name == "view":
            return
        spans = self.matches()
        cur = self.editor.textCursor()
        if (cur.selectionStart(), cur.selectionEnd()) in spans:
            cur.insertText(self.findbar.replace.text())
        self.find_next(1)

    def replace_all(self) -> int:
        """Every match replaced, as one undo step; says how many."""
        if self.layout_name == "view":
            return 0
        spans = self.matches()
        if not spans:
            self._show_find_count(spans)
            return 0
        new = self.findbar.replace.text()
        cur = QTextCursor(self.editor.document())
        cur.beginEditBlock()
        for a, b in reversed(spans):
            cur.setPosition(a)
            cur.setPosition(b, QTextCursor.KeepAnchor)
            cur.insertText(new)
        cur.endEditBlock()
        self.reading.read_all(self.text())  # matches anywhere in the document: read it all once
        self._defs = self._notes = None
        self._page_stale = True
        self._update_page(force=True)
        self.say(f"Replaced {len(spans):,}.")
        self._find_changed()
        return len(spans)

    # ---------------------------------------------------------------- the outline

    def set_outline(self, on: bool) -> None:
        self.outline.setVisible(on)
        self.settings.setValue(OUTLINE_KEY, "true" if on else "false")
        if on:
            self._fill_outline()

    def set_line_numbers(self, on: bool) -> None:
        self.editor.set_line_numbers(on)
        self.settings.setValue(NUMBERS_KEY, "true" if on else "false")

    def _fill_outline(self) -> None:
        if self.outline.isHidden():  # not isVisible(): that is False until the window is shown
            return
        heads = [(h.level, h.text, h.line) for h in self.reading.headings]
        if heads == getattr(self, "_outline_heads", None):
            self._highlight_outline()
            return
        self._outline_heads = heads
        self.outline.clear()
        stack: list[tuple[int, QTreeWidgetItem]] = []
        self._outline_items = []
        for level, text, line in heads:
            while stack and stack[-1][0] >= level:
                stack.pop()
            item = QTreeWidgetItem([text])
            item.setData(0, Qt.UserRole, line)
            item.setToolTip(0, text)
            (stack[-1][1].addChild(item) if stack else self.outline.addTopLevelItem(item))
            stack.append((level, item))
            self._outline_items.append((line, item))
        self.outline.expandAll()
        self._highlight_outline()

    def _highlight_outline(self, line: float | None = None) -> None:
        """The heading of the section being read is picked out (it follows scrolling)."""
        items = getattr(self, "_outline_items", None)
        if not items or self.outline.isHidden():
            return
        line = self.reading_line() if line is None else line
        i = bisect.bisect_right([n for n, _ in items], line + 0.5) - 1
        item = items[max(0, i)][1]
        if self.outline.currentItem() is not item:
            self.outline.blockSignals(True)
            self.outline.setCurrentItem(item)
            self.outline.blockSignals(False)

    def _outline_clicked(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        line = int(item.data(0, Qt.UserRole))
        if self.layout_name != "view":
            block = self.editor.document().findBlockByNumber(line - 1)
            cur = QTextCursor(block)
            self.editor.setTextCursor(cur)
        self.scroll_to(line)
        if self.layout_name == "side":
            self._page_stale = True
            self._update_page(line=line)
            self.scroll_to(line)

    # ---------------------------------------------------------------- the status line

    def say(self, text: str) -> None:
        self.message.setText(text)

    def _show_counts_soon(self) -> None:
        if not self._count.isActive():
            self._count.start()

    def _show_counts(self) -> None:
        text = self.text()
        words, chars = count_words(text)
        cur = self.editor.textCursor()
        sel = cur.selectedText().replace("\u2029", "\n")
        where = f"Ln {cur.blockNumber() + 1:,}, Col {cur.positionInBlock() + 1:,}"
        counted = f"{words:,} words \u00b7 {chars:,} characters"
        if sel:
            sw, sc = count_words(sel)
            counted = f"{sw:,} of {words:,} words \u00b7 {sc:,} of {chars:,} characters"
        self.counts.setText(f"{where}   {counted}   {self.loaded.describe()}")
        self.word_count = (words, chars)


def open_first(paths: list[str]) -> list:
    """A double-clicked Markdown file, before the rest of Latheport loads (instance.main, in the process that becomes
    Latheport): the application made as gui.run makes it (its name, style, app id and theme), a window per file,
    shown and painted. gui.run finds the application and these windows, and points their Convert... at the main
    window once that is built."""
    textsize.follow()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Latheport")
    app.setStyle("Fusion")
    if sys.platform == "win32":
        import ctypes

        from .tray import APP_ID
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    theme.apply_theme(app)
    from PySide6.QtGui import QIcon
    icon = QIcon(str(Path(__file__).resolve().parent / "assets" / "icon.png"))
    shown = []
    for p in paths:
        if not Path(p).is_file():
            continue
        w = window_for(p) or MarkdownWindow(p)
        w.setWindowIcon(icon)
        w.show()
        shown.append(w)
    app.processEvents()  # painted now: loading the rest takes a while
    return shown


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: python -m latheport.mdwindow FILE.md", file=sys.stderr)
        return 2
    path = Path(argv[0])
    if not path.is_file():
        print(f"{path} isn't a file", file=sys.stderr)
        return 2
    textsize.follow()
    app = QApplication.instance() or QApplication(["latheport"])
    theme.apply_theme(app)
    app.styleHints().colorSchemeChanged.connect(lambda _s: theme.apply_theme(app))  # the window follows by itself
    win = MarkdownWindow(path)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
