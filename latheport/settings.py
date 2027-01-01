"""The Settings window: what used to be spread over the main window's menu, in one place, plus the notification area
and Start with Windows. Every control acts as it changes (no OK button) and shows what is true now each time the
window opens: the settings store for Latheport's own choices, the registry and the Start menu for Windows' side.

Settings it holds:
  tray/keep           Keep Latheport in the notification area when its window is closed (asked the first close)
  Start with Windows  the HKCU Run value (startup.py), starting Latheport in the notification area
  player/visualizer   what a song without a cover shows in the player (quickplay.VISUALS)
  player/subs_auto    show subtitles when a video opens: a file beside it, else the video's default track
  player/subs_code_page  the encoding subtitle files in an old encoding are read in (0: guessed)
  picker/...          Pick a colour: its shortcut anywhere (on or off, and which keys), what a pick copies, the
                      loupe's zoom and how much the screen darkens while picking (picker/__init__.py)
  update/check        Check for updates once a day
  capture/folder      where the camera window's recordings and snapshots go ("": Videos\\Latheport; capture.py)
  markdown/...        the Markdown window: the layout a file opens in, line numbers, soft wrap, the outline
                      (mdfile.py's keys; open windows take them at once, mdwindow.settings_changed)
and the buttons and switches that change Windows: the right-click menu, the Start menu shortcut, Default apps; and
Uninstall Latheport... (uninstall_window.py), which removes it all."""

from __future__ import annotations

import sys
import weakref

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from . import defaults, resets, startup, subtitles
from .chrome import Dialog, Tall
from .mdfile import DEFAULTS as MD_DEFAULTS
from .mdfile import LAYOUT_KEY, NUMBERS_KEY, OUTLINE_KEY, WRAP_KEY
from .picker import (
    COPY_CHOICES,
    COPY_DEFAULT,
    COPY_KEY,
    DIM_KEY,
    SHORTCUT_DEFAULT,
    SHORTCUT_PRESETS,
    ZOOM_KEY,
)
from .picker.overlay import ZOOM_DEFAULT, ZOOMS
from .quickplay import VISUAL_DEFAULT, VISUAL_KEY, VISUALS
from .theme import THEME

KEEP_KEY = "tray/keep"  # "true", "false", or not there: not asked yet


class SettingsDialog(Dialog):
    """☰ → Settings, or Settings in the notification area's menu. `win` is the main window (gui.Window): the
    switches that change Windows go through its own methods, which also say what happened on its status line."""

    def __init__(self, win):
        super().__init__(win, "Settings", THEME, resizable=True)
        # weakly: Qt keeps this dialog (the window's child) and so its Python side alive, and a strong reference
        # back would keep a closed window from ever being freed (Python then frees it at exit, after Qt: a crash)
        self._win = weakref.ref(win)
        self.setObjectName("settings")
        outer = QVBoxLayout(self.body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.sections, self.subjects = [], []  # the headings, and the button at the left that goes to each
        inside = QWidget()  # the settings scroll where the screen is shorter than they are; the buttons stay in view
        lay = QVBoxLayout(inside)
        lay.setContentsMargins(20, 0, 20, 12)
        lay.setSpacing(8)

        lay.addWidget(self._section("Notification area"))
        self.keep = QCheckBox("Keep Latheport in the notification area when its window is closed")
        lay.addWidget(self.keep)
        lay.addWidget(self._note("Watched folders go on converting, and what's playing can be paused or skipped "
                                 "from its icon's menu."))
        self.autostart = QCheckBox("Start with Windows, in the notification area")
        lay.addWidget(self.autostart)

        lay.addWidget(self._section("Player"))
        self.visual = QComboBox()
        for name, text in VISUALS.items():
            self.visual.addItem(text, name)
        lay.addLayout(self._row("A song without a cover shows", self.visual))
        self.subs_auto = QCheckBox("Show subtitles when a video opens")
        lay.addWidget(self.subs_auto)
        lay.addWidget(self._note("The subtitle file beside the video, else the video's own default."))
        self.subs_code_page = QComboBox()
        for value, text in [(0, "Guessed (automatic)"), *subtitles.CODE_PAGES]:
            self.subs_code_page.addItem(text, value)
        self.subs_code_page.setToolTip("How subtitle files in an old encoding are read")
        lay.addLayout(self._row("Old subtitle files are read as", self.subs_code_page))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.default_btn = QPushButton("Make Latheport a default app…")
        self.default_btn.setToolTip("Offers Latheport to Windows for videos, music and Markdown files and opens "
                                    "Windows' Default apps page, where you pick the kinds of files it opens. "
                                    "Nothing changes until you pick them there.")
        self.undefault_btn = QPushButton("Remove from Default apps")
        row.addWidget(self.default_btn)
        row.addWidget(self.undefault_btn)
        row.addStretch(1)
        self.player_row = QWidget()
        self.player_row.setLayout(row)
        row.setContentsMargins(0, 4, 0, 0)
        lay.addWidget(self.player_row)
        self.default_note = self._note("For videos, music and Markdown files. Windows asks you which kinds; "
                                       "nothing changes until you choose.", 0)
        self.default_note.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.default_note)

        lay.addWidget(self._section("Markdown"))
        self.md_layout = QComboBox()
        for name, text in (("view", "View (the finished page only)"),
                           ("side", "Side by side (the source and the page)"),
                           ("write", "Write (the source only)")):
            self.md_layout.addItem(text, name)
        lay.addLayout(self._row("A Markdown file opens in", self.md_layout))
        lay.addWidget(self._note("The window also remembers the layout you last switched to (Ctrl+L goes round the "
                                 "three).", self.LEFT + 12))
        self.md_numbers = QCheckBox("Line numbers beside the source")
        self.md_wrap = QCheckBox("Wrap long lines of the source at the window's edge")
        self.md_outline = QCheckBox("Show the outline (the headings, down the side)")
        for box in (self.md_numbers, self.md_wrap, self.md_outline):
            lay.addWidget(box)

        lay.addWidget(self._section("Camera"))
        row = QHBoxLayout()
        row.setSpacing(10)
        self.capture_folder = QLabel()
        self.capture_folder.setWordWrap(True)
        self.capture_folder_btn = QPushButton("Change…")
        self.capture_folder_btn.setToolTip("Where the camera window (Open camera… in the player and in ☰) puts "
                                           "recordings and snapshots")
        row.addWidget(self.capture_folder, 1)
        row.addWidget(self.capture_folder_btn)
        lay.addLayout(row)
        lay.addWidget(self._note("Recordings are MP4 files (H.264 and AAC) named by the time, never written over "
                                 "another file. Nothing is sent anywhere.", 0))

        self.picker_title = self._section("Pick a colour")
        lay.addWidget(self.picker_title)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.shortcut_on = QCheckBox("Pick a colour anywhere with")
        self.shortcut = QComboBox()
        self.shortcut.setEditable(True)
        self.shortcut.addItems(SHORTCUT_PRESETS)
        self.shortcut.setAccessibleName("The keys that pick a colour")
        self.shortcut.setToolTip("Ctrl, Alt, Shift or Win with a key, as Win+Alt+C; or a function key on its own")
        self.shortcut_on.setFixedWidth(self.LEFT)
        row.setSpacing(12)
        row.addWidget(self.shortcut_on)
        row.addWidget(self.shortcut, 1)
        lay.addLayout(row)
        self.shortcut_note = self._note("", self.LEFT + 12)
        lay.addWidget(self.shortcut_note)
        self.copy_choice = QComboBox()
        for key, text in COPY_CHOICES.items():
            self.copy_choice.addItem(text, key)
        copies = self._row("A pick copies", self.copy_choice)
        label = copies.itemAt(0).widget()
        lay.addLayout(copies)
        self.zoom = QComboBox()
        for z in ZOOMS:
            self.zoom.addItem("Off" if z == 1 else f"{z}x", z)
        loupe = self._row("The loupe enlarges", self.zoom)
        zlabel = loupe.itemAt(0).widget()
        lay.addLayout(loupe)
        self.dim = QSlider(Qt.Horizontal)
        self.dim.setRange(0, 60)
        self.dim.setSingleStep(5)
        self.dim.setPageStep(10)
        self.dim_value = QLabel("0%")
        self.dim_value.setMinimumWidth(36)
        darker = self._row("Darken the screen while picking", self.dim)
        dlabel = darker.itemAt(0).widget()
        darker.addWidget(self.dim_value)
        lay.addLayout(darker)
        self.picker_btn = QPushButton("Open Pick a colour…")
        lay.addWidget(self.picker_btn, 0, Qt.AlignLeft)
        self.picker_widgets = [self.picker_title, self.shortcut_on, self.shortcut, self.shortcut_note, label,
                               self.copy_choice, zlabel, self.zoom, dlabel, self.dim, self.dim_value, self.picker_btn]

        self.windows_title = self._section("Windows")
        lay.addWidget(self.windows_title)
        self.context = QCheckBox("“Open with Latheport” in the right-click menu of files and folders")
        self.start_menu = QCheckBox("A shortcut in the Start menu")
        lay.addWidget(self.context)
        lay.addWidget(self.start_menu)

        lay.addWidget(self._section("Updates"))
        self.updates = QCheckBox("Check for updates once a day")
        lay.addWidget(self.updates)

        self.last = QWidget()  # room under the last subject, so that each can come to the top
        lay.addWidget(self.last)
        lay.addStretch(1)
        self.column = Tall(inside, 240)
        both = QHBoxLayout()
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(0)
        side = QWidget()
        side.setObjectName("subjects")
        side.setAttribute(Qt.WA_StyledBackground)
        side.setFixedWidth(168)
        names = QVBoxLayout(side)
        names.setContentsMargins(12, 8, 12, 12)
        names.setSpacing(2)
        for k, title in enumerate(self.sections):
            b = QPushButton(title.text())
            b.setObjectName("subject")
            b.setCheckable(True)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, k=k: self._go(k))
            names.addWidget(b)
            self.subjects.append(b)
        names.addStretch(1)
        both.addWidget(side)
        both.addWidget(self.column, 1)
        outer.addLayout(both, 1)
        self.column.verticalScrollBar().valueChanged.connect(self._at)
        line = QFrame()
        line.setObjectName("divider")
        line.setFixedHeight(1)
        outer.addWidget(line)
        row = QHBoxLayout()
        row.setContentsMargins(20, 12, 20, 16)
        row.setSpacing(8)
        self.watch_btn = QPushButton("Watch folders…")
        self.engines_btn = QPushButton("Engines…")
        self.uninstall_btn = QPushButton("Uninstall Latheport…")
        self.uninstall_btn.setToolTip("Remove Latheport and what it keeps on this computer: you choose what to keep "
                                      "first")
        close = QPushButton("Close")
        close.setDefault(True)
        row.addWidget(self.watch_btn)
        row.addWidget(self.engines_btn)
        row.addWidget(self.uninstall_btn)
        row.addStretch(1)
        row.addWidget(close)
        outer.addLayout(row)

        windows = sys.platform == "win32"
        for w in (self.autostart, self.windows_title, self.context, self.start_menu, self.player_row,
                  self.default_note, self.uninstall_btn, *self.picker_widgets):
            w.setVisible(windows)
        for title, b in zip(self.sections, self.subjects, strict=True):
            b.setVisible(windows or title not in (self.picker_title, self.windows_title))
        self.refresh()
        self._defaults()
        self.keep.toggled.connect(self._keep)
        self.autostart.toggled.connect(self._autostart)
        self.visual.currentIndexChanged.connect(lambda _i: self.win.set_visualizer(str(self.visual.currentData())))
        self.subs_auto.toggled.connect(lambda on: self.win.settings.setValue(subtitles.AUTO_KEY, int(on)))
        self.subs_code_page.currentIndexChanged.connect(
            lambda _i: self.win.settings.setValue(subtitles.CODE_PAGE_KEY, int(self.subs_code_page.currentData())))
        self.md_layout.currentIndexChanged.connect(
            lambda _i: self._markdown(LAYOUT_KEY, str(self.md_layout.currentData())))
        self.md_numbers.toggled.connect(lambda on: self._markdown(NUMBERS_KEY, "true" if on else "false"))
        self.md_wrap.toggled.connect(lambda on: self._markdown(WRAP_KEY, "true" if on else "false"))
        self.md_outline.toggled.connect(lambda on: self._markdown(OUTLINE_KEY, "true" if on else "false"))
        self.default_btn.clicked.connect(self._default)
        self.undefault_btn.clicked.connect(self._undefault)
        self.context.toggled.connect(self._context)
        self.start_menu.toggled.connect(self._start_menu)
        self.updates.toggled.connect(lambda on: self.win.toggle_updates(on))
        self.shortcut_on.toggled.connect(lambda on: self._shortcut(on=on))
        self.shortcut.lineEdit().editingFinished.connect(lambda: self._shortcut(text=self.shortcut.currentText()))
        self.shortcut.activated.connect(lambda _i: self._shortcut(text=self.shortcut.currentText()))
        self.copy_choice.currentIndexChanged.connect(
            lambda _i: self.win.settings.setValue(COPY_KEY, str(self.copy_choice.currentData())))
        self.zoom.currentIndexChanged.connect(lambda _i: self.win.settings.setValue(ZOOM_KEY, str(self.zoom.currentData())))
        self.dim.valueChanged.connect(self._dim_moved)
        self.dim.sliderReleased.connect(self._dim_kept)
        self.picker_btn.clicked.connect(lambda: self.win.colour_picker.show_window())
        self.capture_folder_btn.clicked.connect(self._capture_folder)
        self.watch_btn.clicked.connect(lambda: self.win.show_watch())
        self.engines_btn.clicked.connect(lambda: self.win.show_engines())
        self.uninstall_btn.clicked.connect(self._uninstall)
        close.clicked.connect(self.accept)
        self.setMinimumWidth(700)
        self._light(0)

    def showEvent(self, e) -> None:
        self.refresh()
        if not e.spontaneous() and not getattr(self, "_fitted", False):
            wide = max(self.minimumWidth(), self.sizeHint().width())  # all of it, as far as the screen has room (fit_screen)
            self.resize(wide, 660)  # the subjects at the left reach the rest
        super().showEvent(e)

    def _defaults(self) -> None:
        """What a right-click puts each setting back to: what a new Latheport has."""
        for box, on in ((self.keep, False), (self.autostart, False), (self.updates, True), (self.context, True), (self.start_menu, True),
                        (self.subs_auto, True), (self.shortcut_on, True), *((b, MD_DEFAULTS[k] == "true") for b, k in (
                            (self.md_numbers, NUMBERS_KEY), (self.md_wrap, WRAP_KEY), (self.md_outline, OUTLINE_KEY)))):
            resets.on(box, on)
        for box, data in ((self.visual, VISUAL_DEFAULT), (self.subs_code_page, 0), (self.md_layout, MD_DEFAULTS[LAYOUT_KEY]),
                          (self.copy_choice, COPY_DEFAULT), (self.zoom, ZOOM_DEFAULT)):
            resets.on(box, resets.row_of(box, data))
        resets.on(self.shortcut, SHORTCUT_DEFAULT)
        resets.on(self.dim, 0, also=(self.dim_value,), words="0%")
        for label in self.findChildren(QLabel):  # a name beside a list has its menu too
            r = getattr(label.buddy(), "resets", None)
            if r is not None:
                r.share(label)

    @property
    def win(self):
        return self._win()

    def _go(self, k: int) -> None:
        """A subject's heading at the top, and its button lit."""
        self.column.verticalScrollBar().setValue(self.sections[k].y())
        self._light(k)

    def _at(self, *_a) -> None:
        """Lights the subject that is at the top."""
        y = self.column.verticalScrollBar().value() + 24
        self._light(max((k for k, t in enumerate(self.sections) if t.y() <= y and not t.isHidden()), default=0))

    def _light(self, now: int) -> None:
        for k, b in enumerate(self.subjects):
            b.setChecked(k == now)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        if self.sections:
            inside = self.column.widget().layout()
            inside.activate()
            after = self.last.y() - self.sections[-1].y()
            self.last.setFixedHeight(max(0, self.column.viewport().height() - after - 12))

    LEFT = 200  # the names' column: every list begins at the same place

    def _row(self, words: str, w: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(12)
        label = QLabel(words)
        label.setFixedWidth(self.LEFT)
        label.setBuddy(w)
        row.addWidget(label)
        row.addWidget(w, 1)
        return row

    def _section(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("section")
        label.setContentsMargins(0, 12, 0, 2)
        self.sections.append(label)
        return label

    @staticmethod
    def _note(text: str, left: int = 24) -> QLabel:
        label = QLabel(text)
        label.setObjectName("muted")
        label.setWordWrap(True)
        label.setContentsMargins(left, 0, 0, 4)  # under its tick box's words
        return label

    def _markdown(self, key: str, value: str) -> None:
        """A Markdown choice: kept, and taken by the Markdown windows already open (the layout by the next file)."""
        self.win.settings.setValue(key, value)
        mdwindow = sys.modules.get("latheport.mdwindow")
        if mdwindow is not None:  # loaded only once a Markdown window has opened
            mdwindow.settings_changed()

    def _capture_folder(self) -> None:
        from PySide6.QtWidgets import QFileDialog

        from . import capture
        chosen = QFileDialog.getExistingDirectory(self, "Recordings and snapshots go to",
                                                  str(capture.folder(self.win.settings)))
        if chosen:
            self.win.settings.setValue(capture.FOLDER_KEY, chosen)
            self.refresh()

    def refresh(self) -> None:
        """Every control as things are now (another window, Explorer or the registry may have changed them)."""
        s = self.win.settings
        from . import capture
        where = capture.folder(s)
        self.capture_folder.setText(f"Recordings and snapshots go to {capture.shown_path(where)}")
        self.capture_folder.setToolTip(str(where))
        for box, on in ((self.keep, s.value(KEEP_KEY, "") == "true"),
                        (self.autostart, startup.enabled(self.win.run_key)),
                        (self.updates, s.value("update/check", "true") != "false"),
                        (self.context, self.win.context_menu_installed()),
                        (self.start_menu, self.win.start_menu_installed())):
            box.blockSignals(True)
            box.setChecked(on)
            box.blockSignals(False)
        picker = self.win.colour_picker
        self.shortcut_on.blockSignals(True)
        self.shortcut_on.setChecked(picker.shortcut_on)
        self.shortcut_on.blockSignals(False)
        self.shortcut.blockSignals(True)
        self.shortcut.setCurrentText(picker.shortcut)
        self.shortcut.blockSignals(False)
        self._shortcut_note()
        for box, key, default in ((self.copy_choice, COPY_KEY, COPY_DEFAULT), (self.zoom, ZOOM_KEY, ZOOM_DEFAULT)):
            v = str(s.value(key, default) or default)
            box.blockSignals(True)
            box.setCurrentIndex(max(0, box.findData(int(v) if box is self.zoom and v.isdigit() else v)))
            box.blockSignals(False)
        try:
            dim = int(s.value(DIM_KEY, 0) or 0)
        except (TypeError, ValueError):
            dim = 0
        self.dim.blockSignals(True)
        self.dim.setValue(dim)
        self.dim.blockSignals(False)
        self.dim_value.setText(f"{self.dim.value()}%")
        name = str(s.value(VISUAL_KEY, VISUAL_DEFAULT) or "")
        self.visual.blockSignals(True)
        self.visual.setCurrentIndex(max(0, self.visual.findData(name if name in VISUALS else VISUAL_DEFAULT)))
        self.visual.blockSignals(False)
        self.subs_auto.blockSignals(True)
        self.subs_auto.setChecked(str(s.value(subtitles.AUTO_KEY, 1)).lower() not in ("0", "false", ""))
        self.subs_auto.blockSignals(False)
        try:
            cp = int(s.value(subtitles.CODE_PAGE_KEY, 0) or 0)
        except (TypeError, ValueError):
            cp = 0
        self.subs_code_page.blockSignals(True)
        self.subs_code_page.setCurrentIndex(max(0, self.subs_code_page.findData(cp)))
        self.subs_code_page.blockSignals(False)
        self.undefault_btn.setVisible(defaults.installed())
        layout = str(s.value(LAYOUT_KEY, MD_DEFAULTS[LAYOUT_KEY]) or MD_DEFAULTS[LAYOUT_KEY])
        self.md_layout.blockSignals(True)
        self.md_layout.setCurrentIndex(max(0, self.md_layout.findData(layout)))
        self.md_layout.blockSignals(False)
        for box, key in ((self.md_numbers, NUMBERS_KEY), (self.md_wrap, WRAP_KEY), (self.md_outline, OUTLINE_KEY)):
            box.blockSignals(True)
            box.setChecked(str(s.value(key, MD_DEFAULTS[key])) == "true")
            box.blockSignals(False)

    def _shortcut(self, text: str | None = None, on: bool | None = None) -> None:
        picker = self.win.colour_picker
        if text is not None:
            from .picker import hotkey
            try:
                text = hotkey.normal(text)
            except hotkey.ShortcutError as exc:
                self.shortcut_note.setText(f"{exc}. Still {picker.shortcut}.")
                return
            if text == picker.shortcut and on is None:
                self._shortcut_note()
                return
        picker.set_shortcut(text, on)
        self.shortcut.blockSignals(True)
        self.shortcut.setCurrentText(picker.shortcut)
        self.shortcut.blockSignals(False)
        self._shortcut_note()

    def _shortcut_note(self) -> None:
        picker = self.win.colour_picker
        if not picker.shortcut_on:
            text = "Off: pick from the notification area's menu, ☰ → Pick a colour, or F12 in its window."
        elif picker.shortcut_error:
            text = f"Not taken: {picker.shortcut_error}. Choose other keys."
        elif picker.shortcut_id is not None:
            text = f"{picker.shortcut} works in every program while Latheport is open or in the notification area."
        else:
            text = f"{picker.shortcut} works in every program once Latheport is open."
        self.shortcut_note.setText(text)

    def _dim_moved(self, v: int) -> None:
        self.dim_value.setText(f"{v}%")
        if not self.dim.isSliderDown():  # the keys or a click: kept at once; a drag when it's let go
            self._dim_kept()

    def _dim_kept(self) -> None:
        self.win.settings.setValue(DIM_KEY, str(self.dim.value()))

    def _keep(self, on: bool) -> None:
        self.win.set_keep(on)
        self.refresh()  # turning it off also stops Start with Windows

    def _autostart(self, on: bool) -> None:
        self.win.set_autostart(on)
        self.refresh()  # turning it on also keeps Latheport in the notification area

    def _default(self) -> None:
        self.win.choose_default_player()
        self.refresh()

    def _undefault(self) -> None:
        self.win.remove_default_player()
        self.refresh()

    def _uninstall(self) -> None:
        self.accept()
        self.win.show_uninstall()

    def _context(self, on: bool) -> None:
        if on != self.win.context_menu_installed():
            self.win.toggle_context_menu()
        self.refresh()

    def _start_menu(self, on: bool) -> None:
        if on != self.win.start_menu_installed():
            self.win.toggle_start_menu()
        self.refresh()
