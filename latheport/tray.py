"""Latheport in the notification area, on puretech-tray (a native icon on its own thread, real Windows menus that
follow the dark or light theme, toasts with buttons).

The menu is built fresh each time it opens (items()): Open Latheport (also what a click on the icon does), Open
file, Recent, the player's controls while something plays (asked from the player's own process over
instance.ask), Pick a colour (the overlay at once, picker/), Watch folders, Settings, Check for updates, About and
Quit. Items whose feature isn't there yet are hidden: Open web address (network streams) and Open disc (discs) come
with later milestones.

puretech-tray runs menu actions and toast buttons on its own thread; everything that touches a window is handed
to Qt's thread (TrayIcon.later). A failure in a watched folder shows a toast with buttons (Show Latheport, Open
the folder). Windows shows toasts for an app only when a Start menu shortcut carries its app id, and Latheport
makes none (app_shortcut=False), so without one the same words come as a notification whose click shows
Latheport (puretech-tray's balloon)."""

from __future__ import annotations

import json
import os
import sys
import weakref
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QImage, QImageReader

from . import instance, recent

APP_ID = "Latheport.Latheport"  # the same id the main window's process takes (gui.run)
ASSETS = Path(__file__).resolve().parent / "assets"
NAME_CHARS = 60  # a longer file name or title is cut in the menu

# Features of later milestones: their items are in the menu, hidden, until the feature exists.
WEB_ADDRESS = False  # Open web address... (network streams, M13)
DISC = False         # Open disc... (discs, M14)
SPACE = sys.platform == "win32"  # Disk space... (diskport reads folders through Windows)
PICK_COLOUR = sys.platform == "win32"  # Pick a colour (picker/ reads the screen through Windows)


def menu_text(text: str, limit: int = NAME_CHARS) -> str:
    """Text as a Windows menu shows it: a literal & doubled (one alone underlines the next letter), long names cut
    in the middle so the end (often the extension or a number) stays."""
    text = str(text).replace("\r", " ").replace("\n", " ")
    if len(text) > limit:
        keep = (limit - 1) // 2
        text = text[:keep] + "…" + text[-(limit - 1 - keep):]
    return text.replace("&", "&&")


def items(app, playing: dict | None) -> list:
    """The menu as it is right now. `app` gives the actions and state (TrayIcon, or a test's stand-in); `playing`
    is the player's status (player.Player.status) or None when nothing is open in the player."""
    from puretech_tray import SEPARATOR, Item, Menu

    def player(command):
        return lambda: app.player(command)

    files = app.recent()
    out = [
        Item("Open Latheport", app.open_window, default=True),
        Item("Open file…", app.open_file),
        Item("Open web address…", app.open_address, visible=WEB_ADDRESS),
        Item("Open disc…", app.open_disc, visible=DISC),
        Item("Recent", Menu(*[Item(menu_text(p.name), (lambda p=p: app.open_recent(p))) for p in files],
                            SEPARATOR, Item("Clear the list", app.clear_recent)), visible=bool(files)),
    ]
    if playing:
        out += [
            SEPARATOR,
            Item(menu_text(f"Playing: {playing.get('title') or Path(playing.get('file', '')).name}"), None,
                 enabled=False),
            Item("Pause" if playing.get("playing") else "Play", player("toggle")),
            Item("Next", player("next"), visible=bool(playing.get("has_next"))),
            Item("Previous", player("prev"), visible=bool(playing.get("has_prev"))),
            Item("Show the player", player("show")),
            Item("Stop", player("close")),
        ]
    watching = app.watching()
    out += [
        SEPARATOR,
        Item("Pick a colour", app.pick_colour, visible=PICK_COLOUR),
        Item(f"Watch folders… ({watching} watched)" if watching else "Watch folders…", app.watch_folders),
        Item("Disk space…", app.open_space, visible=SPACE),
        Item("Open editors", Menu(Item("Sound editor", app.open_sound_editor),
                                  Item("Multitrack", app.open_multitrack),
                                  Item("Photo editor", app.open_photo_editor),
                                  Item("Video editor", app.open_video_editor))),
        Item("Settings…", app.open_settings),
        Item("Check for updates", app.check_updates),
        Item("About Latheport", app.about),
        SEPARATOR,
        Item("Quit Latheport", app.quit),
    ]
    return out


def parse_status(answer: str | None) -> dict | None:
    """The player's status line, or None when there is no player or nothing in it."""
    if not answer:
        return None
    try:
        got = json.loads(answer)
    except ValueError:
        return None
    return got if isinstance(got, dict) and got.get("file") else None


class _Icon:
    """Latheport's icon for puretech-tray: the .ico's own picture at each size the shell asks for (drawn for that
    size, so the 16 px one stays sharp), scaled by Qt only for a size the file doesn't have. QImage, never
    QPixmap: the shell's size is asked for on puretech-tray's thread."""
    mode = "RGBA"

    def __init__(self, frames: dict[int, QImage], size: int):
        self.frames, self.side = frames, size
        img = frames[size]
        self._data = bytes(img.constBits())[: size * size * 4]

    @property
    def size(self):
        return self.side, self.side

    def tobytes(self):
        return self._data

    def resize(self, wh, _filter=None):
        side = int(wh[0])
        if side not in self.frames:
            best = min((s for s in self.frames if s >= side), default=max(self.frames))
            img = self.frames[best].scaled(side, side, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            self.frames[side] = img.convertToFormat(QImage.Format_RGBA8888)
        return _Icon(self.frames, side)


def load_icon(path: Path = ASSETS / "icon.ico") -> _Icon:
    frames: dict[int, QImage] = {}
    reader = QImageReader(str(path))
    for _ in range(max(1, reader.imageCount())):
        img = reader.read()
        if not img.isNull() and img.width() == img.height():
            frames[img.width()] = img.convertToFormat(QImage.Format_RGBA8888)
        if not reader.jumpToNextImage():
            break
    if not frames:  # no .ico reader: the PNG, scaled when asked
        img = QImage(str(ASSETS / "icon.png")).convertToFormat(QImage.Format_RGBA8888)
        frames[img.width()] = img
    return _Icon(frames, max(frames))


class _Bridge(QObject):
    """Calls from puretech-tray's thread, run on Qt's."""
    call = Signal(object)

    @Slot(object)
    def run(self, fn) -> None:
        fn()


class TrayIcon:
    """The notification-area icon of Latheport's main process. `win` is the main window (gui.Window): the actions
    show it, open its dialogs and quit through it. `ask` reaches the player (instance.ask)."""

    def __init__(self, win, app_id: str = APP_ID, ask=instance.ask):
        self._win = weakref.ref(win)  # the window holds this icon; a closed window must still be freed
        self.app_id = app_id
        self._ask = ask
        self.tray = None
        self.bridge = _Bridge()
        self.bridge.call.connect(self.bridge.run, Qt.QueuedConnection)
        self.tooltip = "Latheport"

    @property
    def win(self):
        return self._win()

    # ---- the icon ----
    @property
    def visible(self) -> bool:
        return self.tray is not None and self.tray.running

    def show(self) -> None:
        if self.visible:
            return
        from puretech_tray import Menu, Tray
        self.tray = Tray(load_icon(), self.tooltip, menu=Menu(lambda: items(self, self.now_playing())),
                         app_id=self.app_id, app_name="Latheport", app_icon=str(ASSETS / "icon.ico"),
                         app_shortcut=False)  # never a Start menu shortcut of its own (see the module's note)
        self.tray.start()

    def hide(self) -> None:
        tray, self.tray = self.tray, None
        if tray is not None:
            tray.stop()

    def set_tooltip(self, text: str) -> None:
        self.tooltip = text
        if self.visible and self.tray is not None:
            self.tray.update(tooltip=text)

    def later(self, fn) -> None:
        """Run fn on Qt's thread (the menu's actions arrive on puretech-tray's)."""
        self.bridge.call.emit(fn)

    # ---- what the menu reads ----
    def now_playing(self) -> dict | None:
        return parse_status(self._ask("status"))

    def recent(self) -> list[Path]:
        return recent.items(self.win.settings)

    def watching(self) -> int:
        return len(self.win.watchers)

    # ---- what the menu does ----
    def open_window(self) -> None:
        self.later(self.win.from_tray)

    def open_file(self) -> None:
        self.later(self.win.open_from_tray)

    def open_address(self) -> None:  # hidden until network streams (M13)
        self.later(self.win.from_tray)

    def open_disc(self) -> None:  # hidden until discs (M14)
        self.later(self.win.from_tray)

    def pick_colour(self) -> None:
        """Straight to the overlay: the pick then shows in the Pick a colour window."""
        self.later(lambda: self.win.colour_picker.pick())

    def open_recent(self, path: Path) -> None:
        self.later(lambda: self.win.open_paths([path]))

    def clear_recent(self) -> None:
        self.later(lambda: recent.clear(self.win.settings))

    def player(self, command: str) -> None:
        """A playback control: sent straight to the player's process from this thread (no window involved)."""
        if command == "show" and sys.platform == "win32":
            status = self.now_playing()
            if status and status.get("pid"):  # it may take the foreground: the user asked for it
                import ctypes
                ctypes.windll.user32.AllowSetForegroundWindow(int(status["pid"]))
        self._ask(command)

    def watch_folders(self) -> None:
        self.later(lambda: (self.win.from_tray(), self.win.show_watch()))

    def open_space(self) -> None:
        self.later(self.win.open_space)

    def open_multitrack(self) -> None:
        self.later(self.win.open_mix)

    def open_sound_editor(self) -> None:
        self.later(self.win.open_sound)

    def open_photo_editor(self) -> None:
        self.later(self.win.open_photo)

    def open_video_editor(self) -> None:
        self.later(self.win.open_video)

    def open_settings(self) -> None:
        self.later(lambda: self.win.show_settings(raise_window=True))

    def check_updates(self) -> None:
        self.later(self.win.check_updates_now)

    def about(self) -> None:
        self.later(lambda: (self.win.from_tray(), self.win.about()))

    def quit(self) -> None:
        self.later(self.win.quit_from_tray)

    # ---- notifications ----
    def notify(self, title: str, text: str = "", actions=(), on_click=None) -> str | None:
        """A toast (or, without a shortcut that carries the app id, a plain notification whose click runs on_click).
        Buttons' and the click's callables run on Qt's thread. Returns how it was shown, or None with no icon."""
        if not self.visible:
            return None
        acts = [(label, (lambda f=f: self.later(f))) for label, f in actions]
        click = (lambda: self.later(on_click)) if on_click is not None else None
        return self.tray.notify(title, text, acts, click)

    def failure(self, title: str, why: str, folder: Path | None) -> str | None:
        """A file in a watched folder didn't convert while Latheport was in the notification area."""
        actions = [("Show Latheport", self.win.from_tray)]
        if folder is not None:
            actions.append(("Open the folder", lambda: _open_folder(folder)))
        return self.notify(title, why, actions, on_click=self.win.from_tray)


def _open_folder(folder: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(folder))  # Explorer, on the watched folder
