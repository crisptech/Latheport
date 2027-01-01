"""Pick a colour: any pixel of any monitor, with its place on the screen, from the notification area's menu, the main
window's menu or a shortcut anywhere (Win+Alt+C unless changed in Settings).

    overlay.py   the see-through overlay over every monitor and its loupe
    grab.py      reading the screen's pixels (real pixels, the overlay left out)
    screens.py   the monitors and where a pixel is on them
    hotkey.py    the shortcut, through Windows' RegisterHotKey
    history.py   the picks kept, and ChromaClick's picks copied in
    window.py    the Pick a colour window: the colour in nine formats, its name, its place, history,
                 harmonies and the colour index
The colour maths and the named colours are pixport's (pixport.colour).

The eyedropper of a picture (the photo editor, still to come, and the player's paused video, player.py) makes a
Pick with from_picture() and hands it to Picker.take(), or, from another process, to History.add().

Settings (Settings window, "Pick a colour"):
  picker/shortcut_on  "true"/"false": the shortcut anywhere (on unless turned off)
  picker/shortcut     the shortcut, as "Win+Alt+C"
  picker/copy         what a pick copies: one of the nine formats, "xy" (desktop x, y), "monitor_xy", or "none"
  picker/zoom         the loupe's zoom (1 is no loupe)
  picker/dim          how much the overlay darkens the screen, 0 to 60 (percent)
"""

from __future__ import annotations

import weakref

from pixport import colour
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from .history import EDITOR, History, Pick

SHORTCUT_ON_KEY, SHORTCUT_KEY = "picker/shortcut_on", "picker/shortcut"
COPY_KEY, ZOOM_KEY, DIM_KEY = "picker/copy", "picker/zoom", "picker/dim"
SHORTCUT_DEFAULT = "Win+Alt+C"
COPY_DEFAULT = "hex"
COPY_CHOICES = {**colour.FORMATS, "xy": "Desktop x, y", "monitor_xy": "Monitor x, y", "none": "Nothing"}
SHORTCUT_PRESETS = ("Win+Alt+C", "Ctrl+Alt+C", "Ctrl+Shift+F12", "Win+Shift+X", "Pause")


def copy_text(pick: Pick, what: str) -> str:
    """The text a pick copies for this choice (COPY_CHOICES); "" for none, or for a place the pick doesn't have."""
    if what in colour.FORMATS:
        return colour.format(pick.rgb, what)
    if what == "xy":
        return pick.xy()
    if what == "monitor_xy":
        return pick.monitor_xy()
    return ""


def from_picture(image, x: int, y: int, place: str = "", source: str = EDITOR) -> Pick:
    """The eyedropper of a picture: the pick of pixel (x, y) of image, a QImage or an (h, w, 3 or 4) uint8 array
    of RGB(A). A ValueError for a pixel outside it."""
    import numpy as np
    from PySide6.QtGui import QImage
    if isinstance(image, QImage):
        if not (0 <= x < image.width() and 0 <= y < image.height()):
            raise ValueError(f"{x}, {y} is outside the {image.width()} x {image.height()} picture")
        c = image.pixelColor(x, y)
        rgb = (c.red(), c.green(), c.blue())
    else:
        arr = np.asarray(image)
        if arr.ndim != 3 or arr.shape[2] < 3 or not (0 <= y < arr.shape[0] and 0 <= x < arr.shape[1]):
            raise ValueError(f"{x}, {y} is outside the picture")
        rgb = tuple(int(v) for v in arr[y, x, :3])
    return Pick(rgb, source, int(x), int(y), place=place)


class Picker(QObject):
    """Pick a colour for one process (the main window's): the shortcut, the overlay, the window, the history."""
    changed = Signal()  # a pick was kept or the history changed

    def __init__(self, settings, history: History | None = None, open_settings=None):
        super().__init__()
        self.settings = settings
        self.history = history if history is not None else History()
        self._open_settings = open_settings  # Settings at Pick a colour (the main window's), when there's one
        self.hotkeys = None
        self.shortcut_id = None
        self.shortcut_error: str | None = None
        self.overlay = None
        self.window = None
        self.last: Pick | None = None

    # ---- settings ----
    def value(self, key: str, default: str) -> str:
        v = self.settings.value(key, default)
        return default if v in (None, "") else str(v)

    @property
    def shortcut(self) -> str:
        return self.value(SHORTCUT_KEY, SHORTCUT_DEFAULT)

    @property
    def shortcut_on(self) -> bool:
        return self.value(SHORTCUT_ON_KEY, "true") != "false"

    def apply_shortcut(self) -> str | None:
        """Takes (or frees) the shortcut as Settings has it; returns why it couldn't be taken, or None."""
        from . import hotkey
        if self.hotkeys is None:
            self.hotkeys = hotkey.Hotkeys()
        self.hotkeys.unregister(self.shortcut_id)
        self.shortcut_id = None
        self.shortcut_error = None
        if self.shortcut_on:
            me = weakref.ref(self)
            self.shortcut_id, self.shortcut_error = self.hotkeys.register(
                self.shortcut, lambda: me() is not None and me().pick())
        return self.shortcut_error

    def set_shortcut(self, text: str | None = None, on: bool | None = None) -> str | None:
        if text is not None:
            self.settings.setValue(SHORTCUT_KEY, text)
        if on is not None:
            self.settings.setValue(SHORTCUT_ON_KEY, "true" if on else "false")
        return self.apply_shortcut()

    def release(self) -> None:
        """Frees the shortcut and closes the overlay (the process is ending)."""
        if self.overlay is not None:
            self.overlay.close()
            self.overlay = None
        if self.hotkeys is not None:
            self.hotkeys.close()
            self.hotkeys = None
        self.shortcut_id = None

    # ---- picking ----
    def pick(self) -> None:
        from .overlay import ZOOM_DEFAULT, Overlay
        if self.overlay is None:
            if self.hotkeys is None:
                from . import hotkey
                self.hotkeys = hotkey.Hotkeys()
            self.overlay = Overlay(hotkeys=self.hotkeys)
            self.overlay.picked.connect(self.take)
            self.overlay.cancelled.connect(self._cancelled)
        if self.overlay.active:
            return
        try:
            self.overlay.zoom = int(self.value(ZOOM_KEY, str(ZOOM_DEFAULT)))
        except ValueError:
            self.overlay.zoom = ZOOM_DEFAULT
        try:
            self.overlay.dim = min(max(int(self.value(DIM_KEY, "0")), 0), 60) / 100
        except ValueError:
            self.overlay.dim = 0.0
        if self.window is not None and self.window.isVisible():
            self.window.hide_for_pick()
        self.overlay.start()

    def _keep_zoom(self) -> None:
        if self.overlay is not None and self.overlay.zoom_changed:
            self.settings.setValue(ZOOM_KEY, str(self.overlay.zoom))

    def _cancelled(self) -> None:
        self._keep_zoom()
        if self.window is not None:
            self.window.back_from_pick()

    def take(self, pick: Pick, record: bool = True, show: bool = True) -> Pick:
        """A pick from anywhere (the overlay, an eyedropper, the window's own lists): kept in the history (record),
        copied as Settings says, and shown."""
        self._keep_zoom()
        if record:
            pick = self.history.add(pick)
            self.changed.emit()
        self.last = pick
        if record:
            text = copy_text(pick, self.value(COPY_KEY, COPY_DEFAULT))
            if text:
                QApplication.clipboard().setText(text)
        if show:
            self.show_window(pick)
        return pick

    # ---- the window ----
    def show_window(self, pick: Pick | None = None):
        from .window import PickerWindow
        if self.window is None:
            self.window = PickerWindow(self)
        if pick is not None:
            self.window.show_pick(pick)
        self.window.present()
        return self.window

    def open_settings(self) -> None:
        if self._open_settings is not None:
            self._open_settings()
