"""Latheport's look: the light and dark palettes, the stylesheet built from them, and apply_theme, which
follows the Windows setting. Kept apart from gui.py so the player can use it without loading the main window."""

from __future__ import annotations

import ctypes
import functools
import sys
import tempfile
from pathlib import Path

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QFontDatabase,
    QGuiApplication,
    QImage,
    QPainter,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import QApplication, QWidget

LIGHT = {"bg": "#f7f7f8", "surface": "#ffffff", "text": "#18181b", "muted": "#686870", "border": "#d4d4d8", "off": "#d4d4d8", "off_text": "#686870",
         "accent": "#c2410c", "accent_down": "#9a3412", "accent_text": "#ffffff", "accent_soft": "#fff1e8", "error": "#cb2020", "ok": "#15753a",
         "warn": "#a84d08"}
DARK = {"bg": "#18181b", "surface": "#232326", "text": "#f4f4f5", "muted": "#a1a1aa", "border": "#3f3f46", "off": "#3f3f46", "off_text": "#a1a1aa",
        "accent": "#f0915a", "accent_down": "#f7b48f", "accent_text": "#0b0b10", "accent_soft": "#3d2b23", "error": "#f87171", "ok": "#4ade80",
        "warn": "#fbbf24"}

QSS = """
QWidget {{ background: {bg}; color: {text}; font-family: {fonts}; font-size: 10pt; }}
QToolTip {{ background: {surface}; color: {text}; border: 1px solid {border}; border-radius: 6px; padding: 6px 8px; }}
#title {{ font-size: 15pt; font-weight: 600; }}
#dialogTitle, #dialogBody {{ background: transparent; }}
#dialogName {{ font-size: 10.5pt; font-weight: 600; background: transparent; }}
#message QLabel {{ background: transparent; }}
#message QLabel#answer {{ font-weight: 600; }}
#version {{ color: {muted}; font-size: 9pt; }}
#header {{ background: transparent; }}
#viewerName {{ font-size: 10.5pt; font-weight: 600; background: transparent; }}
#drop {{ background: {surface}; border: 2px dashed {border}; border-radius: 16px; }}
#drop[active="true"] {{ border-color: {accent}; background: {accent_soft}; }}
#drop:focus {{ border-color: {accent}; }}
#drop QLabel, #drop QWidget#badge {{ background: transparent; }}
#dropMain {{ font-size: 12pt; font-weight: 600; }}
#muted, #dropSub, #note {{ color: {muted}; }}
#status {{ font-weight: 600; }}
#status[state="error"] {{ color: {error}; }}
#status[state="ok"] {{ color: {ok}; }}
#status[state="warn"] {{ color: {warn}; }}
#options {{ background: {surface}; border: 1px solid {border}; border-radius: 10px; }}
#options QLabel, #options QWidget#optionsBody {{ background: transparent; }}
#side {{ background: {surface}; border: 1px solid {border}; border-radius: 10px; }}
#side QLabel, #side QWidget#optionsBody, #side QScrollArea {{ background: transparent; border: none; }}
#side QLabel {{ color: {muted}; }}
#side QLabel#sideTitle {{ color: {text}; font-size: 11pt; font-weight: 600; }}
#side QLabel#section {{ color: {text}; padding-top: 6px; }}
QCheckBox {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {muted}; border-radius: 4px; background: {surface}; }}
QCheckBox::indicator:hover {{ border-color: {accent}; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; image: url("{icon_tick}"); }}
#banner {{ background: {accent_soft}; border-radius: 10px; }}
#banner QLabel {{ background: transparent; font-weight: 600; }}
#banner QWidget#bannerButtons {{ background: transparent; }}
#banner QPushButton#link {{ font-weight: 600; }}
#banner QPushButton#quiet {{ background: transparent; border: none; color: {muted}; padding: 1px 0; min-height: 0; }}
#banner QPushButton#quiet:hover {{ color: {text}; }}
#options QLabel {{ color: {muted}; }}
#options QComboBox {{ background: {bg}; }}
#options QLabel#value {{ color: {text}; font-weight: 600; }}
#options QLabel#value[auto="true"] {{ color: {muted}; font-weight: 400; }}
QPushButton#pill {{ background: {bg}; border: 1px solid {border}; border-radius: 13px; padding: 0 12px; min-height: 24px; max-height: 24px; font-size: 9pt; }}
QPushButton#pill:hover {{ border-color: {accent}; }}
QWidget#subjects {{ background: transparent; border-right: 1px solid {border}; }}
QPushButton#subject {{ text-align: left; border: 1px solid transparent; background: transparent; padding: 0 10px; min-height: 28px; border-radius: 6px; }}
QPushButton#subject:hover, QPushButton#subject:checked {{ background: {accent_soft}; }}
QPushButton#subject:checked {{ color: {accent}; font-weight: 600; }}
QPushButton#subject:focus {{ border-color: {accent}; }}
QPushButton#pill:checked {{ background: {accent_soft}; border-color: {accent}; color: {accent}; }}
QPushButton#pill[add="true"] {{ background: transparent; border-style: dashed; color: {muted}; }}
QPushButton#pill[add="true"]:hover {{ color: {accent}; border-color: {accent}; }}
QComboBox QLineEdit {{ background: transparent; border: none; padding: 0; }}
#divider {{ background: {border}; border: none; }}
#details QLabel, #details QWidget#card {{ background: transparent; }}
#details QFrame#card {{ background: {surface}; border: 1px solid {border}; border-radius: 10px; }}
#details QLabel#cardTitle {{ font-weight: 600; }}
#details QLabel#cell {{ padding: 3px 0; }}
#details QLabel#mark {{ border-radius: 9px; padding: 1px 8px; font-size: 8.5pt; font-weight: 600; }}
#details QLabel#mark[state="same"] {{ color: {muted}; background: {bg}; }}
#details QLabel#mark[state="changed"], #details QLabel#mark[state="expected"] {{ color: {accent}; background: {accent_soft}; }}
#details QLabel#mark[state="bad"] {{ color: {bg}; background: {warn}; }}
#uninstall QFrame#card {{ background: {surface}; border: 1px solid {border}; border-radius: 10px; }}
#uninstall QFrame#card QLabel {{ background: transparent; }}
#uninstall QScrollArea, #uninstall QScrollArea > QWidget > QWidget {{ background: transparent; }}
#checkBad {{ color: {warn}; }}
#ok {{ color: {ok}; }}
QPushButton {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; padding: 0 16px; min-height: 30px; }}
QPushButton#picker[open="true"] {{ border-color: {accent}; }}
QLineEdit {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; padding: 6px 10px; selection-background-color: {accent}; selection-color: {accent_text}; }}
QLineEdit:focus {{ border-color: {accent}; }}
QComboBox {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; padding: 0 10px; min-height: 28px; }}
QComboBox:editable {{ padding-left: 4px; }}
QComboBox:hover, QComboBox:focus, QComboBox:on {{ border-color: {accent}; }}
QComboBox:disabled {{ color: {muted}; }}
QComboBox::drop-down {{ border: none; width: 30px; subcontrol-origin: padding; subcontrol-position: center right; }}
QComboBox::down-arrow {{ image: url("{icon_chevron}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {surface}; border: 1px solid {border}; padding: 4px; outline: none; }}
QComboBox QAbstractItemView::item {{ min-height: 28px; padding: 0 8px; border-radius: 6px; color: {text}; }}
QComboBox QAbstractItemView::item:selected, QComboBox QAbstractItemView::item:hover {{ background: {accent_soft}; color: {text}; }}
QSlider::groove:horizontal {{ height: 4px; background: {border}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {accent}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QMessageBox QPushButton, QDialogButtonBox QPushButton {{ min-width: 64px; }}
#popup {{ background: {surface}; border: 1px solid {border}; border-radius: 12px; }}
#popup QWidget {{ background: transparent; }}
#popup QLineEdit {{ background: {bg}; border: 1px solid {border}; border-radius: 8px; padding: 7px 10px; }}
#popup QLineEdit:focus {{ border-color: {accent}; }}
#section {{ font-weight: 600; }}
QLabel#warn {{ color: {warn}; }}
#legend, #empty {{ color: {muted}; font-size: 8.5pt; }}
QPushButton#chip {{ background: {bg}; border: 1px solid {border}; border-radius: 7px; padding: 0; min-height: 30px; max-height: 30px; font-size: 9pt; font-weight: 600; }}
QPushButton#chip:hover, QPushButton#chip:focus {{ border-color: {accent}; outline: none; }}
QPushButton#chip[needs="true"] {{ color: {muted}; border-style: dashed; }}
QPushButton#chip[selected="true"] {{ background: {accent}; color: {accent_text}; border-color: {accent}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {border}; border-radius: 3px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical, QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ height: 0; background: none; }}
QScrollBar:horizontal {{ background: transparent; height: 8px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {border}; border-radius: 3px; min-width: 24px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal, QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ width: 0; background: none; }}
QPushButton:hover {{ border-color: {accent}; }}
QPushButton:checked {{ border-color: {accent}; color: {accent}; background: {accent_soft}; }}
QPushButton:pressed, QPushButton#chip:pressed, QPushButton#pill:pressed {{ background: {accent_soft}; border-color: {accent}; }}
QPushButton:disabled {{ color: {off_text}; }}
QPushButton#primary {{ background: {accent}; color: {accent_text}; border: 1px solid {accent}; font-weight: 600; }}
QPushButton#primary:pressed {{ background: {accent_down}; }}
QPushButton#primary:disabled {{ background: {off}; color: {off_text}; border-color: {off}; }}
QPushButton#primary[cancel="true"] {{ background: {surface}; color: {text}; border: 1px solid {border}; }}
QPushButton#primary[cancel="true"]:hover {{ border-color: {accent}; }}
QPushButton#primary[cancel="true"]:disabled {{ color: {muted}; }}
QPushButton#link {{ background: transparent; border: none; color: {accent}; padding: 1px 0; min-height: 0; }}
QPushButton#link:hover {{ text-decoration: underline; }}
QPushButton#link:pressed {{ color: {text}; background: transparent; }}
QToolButton {{ background: transparent; border: none; font-size: 14pt; color: {muted}; padding: 0 6px; }}
QToolButton:pressed {{ color: {text}; }}
QPushButton, QToolButton, QCheckBox, QSlider {{ outline: none; }}  /* focus.py draws the ring */
QToolButton::menu-indicator {{ image: none; }}
QProgressBar {{ background: {border}; border: none; border-radius: 2px; max-height: 4px; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 2px; }}
QAbstractSpinBox#plain {{ background: {surface}; border: 1px solid {border}; border-radius: 6px; padding: 2px 5px; min-height: 20px; }}
QAbstractSpinBox#plain:focus {{ border-color: {accent}; }}
QAbstractSpinBox#plain::up-button, QAbstractSpinBox#plain::down-button {{ width: 0; border: none; }}
QAbstractSpinBox#plain QLineEdit {{ padding: 0; border: none; background: transparent; }}
QMenu {{ background: {surface}; border: 1px solid {border}; padding: 4px; }}
QMenu::item {{ padding: 7px 28px 7px 20px; border-radius: 6px; }}
QMenu::item:selected {{ background: {accent_soft}; }}
QMenu::item:disabled {{ color: {muted}; background: transparent; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}
QListView#queue {{ background: {surface}; border: 1px solid {border}; border-radius: 8px; padding: 4px; }}
QListView#queue::item {{ padding: 3px 6px; border-radius: 5px; }}
QListView#queue::item:selected {{ background: {accent_soft}; color: {text}; }}
"""


SOUND = "#3C7D50"  # a piece of sound, in the video editor and in Multitrack; what is on it is white
TIME = "#E5484D"  # the marker of the time in the video, sound and multitrack editors
THEME = dict(DARK)  # the palette in use, for widgets that paint themselves


def restyle(widget: QWidget, **properties) -> None:
    """Set properties the stylesheet selects on, and apply it again."""
    for name, value in properties.items():
        widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def contrast_theme() -> dict[str, str] | None:
    """The colours of Windows' contrast theme while one is on (Settings > Accessibility > Contrast themes)."""
    if sys.platform != "win32":
        return None
    user32 = ctypes.windll.user32
    now = _HighContrast(ctypes.sizeof(_HighContrast), 0, None)
    if not user32.SystemParametersInfoW(0x42, now.size, ctypes.byref(now), 0) or not now.flags & 1:  # SPI_GETHIGHCONTRAST
        return None

    def colour(i: int) -> str:
        c = user32.GetSysColor(i)
        return f"#{c & 255:02x}{c >> 8 & 255:02x}{c >> 16 & 255:02x}"
    return {"window": colour(5), "text": colour(8), "highlight": colour(13), "highlight_text": colour(14),
            "off": colour(17)}


class _HighContrast(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint), ("flags", ctypes.c_uint), ("scheme", ctypes.c_wchar_p)]


def _light(colour: str) -> float:
    c = QColor(colour)
    return 0.2126 * c.redF() + 0.7152 * c.greenF() + 0.0722 * c.blueF()


def palette(dark: bool) -> dict[str, str]:
    """The colours to draw with: the dark or light ones, or a contrast theme's own, which goes before both."""
    t = contrast_theme()
    if t is None:
        return DARK if dark else LIGHT
    ground, ink = QColor(t["window"]), QColor(t["highlight"])
    soft = QColor(*(round(a * 0.88 + b * 0.12) for a, b in zip(ground.getRgb()[:3], ink.getRgb()[:3], strict=True))).name()
    return {"bg": t["window"], "surface": t["window"], "accent": t["highlight"], "accent_text": t["highlight_text"],
            "accent_down": t["highlight"], "accent_soft": soft, "off": soft, "off_text": t["off"], **dict.fromkeys(("text", "muted", "border", "error", "ok", "warn"), t["text"])}


def is_dark() -> bool:
    t = contrast_theme()
    if t is not None:
        return _light(t["window"]) < _light(t["text"])
    return QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark


# Small line icons the stylesheet uses (a dropdown's chevron), drawn in
# the theme's colors. PNG, at 1x and 2x: the app ships without Qt's SVG reader.
ICON_LINES = {
    "chevron": [((4, 6), (8, 10), (12, 6))],
    "check": [((3.5, 8.5), (6.5, 11.5), (12.5, 4.5))],
}


def _theme_icons(color: str) -> dict[str, str]:
    folder = Path(tempfile.gettempdir()) / "Latheport-icons"
    folder.mkdir(exist_ok=True)
    paths = {}
    for name, lines in ICON_LINES.items():
        base = folder / f"{name}-{color.lstrip('#')}"
        for scale, suffix in ((1, ""), (2, "@2x")):
            target = base.with_name(base.name + suffix + ".png")
            if target.exists():
                continue
            img = QImage(16 * scale, 16 * scale, QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            pen = QPen(QColor(color), 1.6 * scale)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            for line in lines:
                p.drawPolyline([QPointF(x * scale, y * scale) for x, y in line])
            p.end()
            img.save(str(target))
        paths[f"icon_{name}"] = base.with_name(base.name + ".png").as_posix()
    return paths


FONTS = '"Segoe UI Variable Text", "Segoe UI", sans-serif'
# the scripts Windows 11's interface font hasn't got and "Segoe UI" has (QChar::Script)
SEGOE_SCRIPTS = {"Armenian": 6, "Hebrew": 7, "Arabic": 8, "Georgian": 25}


class _QString(ctypes.Structure):  # Qt 6's: no owner, so Qt reads the letters where they are and frees nothing
    _fields_ = [("owner", ctypes.c_void_p), ("text", ctypes.c_void_p), ("size", ctypes.c_ssize_t)]


_SEGOE = ctypes.create_unicode_buffer("Segoe UI")  # Qt keeps pointing at it


def _segoe_for_scripts() -> bool:
    """Qt takes "Segoe UI" for SEGOE_SCRIPTS where the interface font lacks them (QFontDatabase's
    addApplicationFallbackFontFamily, which PySide leaves out); False when this Qt hasn't got that."""
    try:
        add = getattr(ctypes.WinDLL("Qt6Gui.dll"), "?addApplicationFallbackFontFamily@QFontDatabase@@SAXW4Script@QChar@@AEBVQString@@@Z")
    except (OSError, AttributeError):
        return False
    add.restype, add.argtypes = None, [ctypes.c_int, ctypes.POINTER(_QString)]
    name = _QString(None, ctypes.addressof(_SEGOE), len(_SEGOE.value))
    for script in SEGOE_SCRIPTS.values():
        add(script, ctypes.byref(name))
    return True


@functools.lru_cache(1)
def fonts() -> str:
    """The interface's font for a stylesheet (once there is a QApplication): one name on Windows. With more than one,
    Qt looks up what stands in for missing letters as it loads the font, and Windows then copies the details of every
    installed font into the program: about 17 MB and 0.2 s, before anything needs them. With one it waits for a letter
    the font hasn't got, and finds the same fonts for it."""
    if sys.platform != "win32":
        return FONTS
    if not QFontDatabase.hasFamily("Segoe UI Variable Text"):  # Windows 10
        return '"Segoe UI"'
    return '"Segoe UI Variable Text"' if _segoe_for_scripts() else FONTS


def installed(*names: str) -> list[str]:
    """The first of these fonts this Windows has, alone, for the same reason as fonts(); all of them elsewhere."""
    if sys.platform != "win32":
        return list(names)
    return [next((n for n in names if QFontDatabase.hasFamily(n)), names[-1])]


def css(names: list[str], kind: str) -> str:
    """Font names for a stylesheet, with the kind ("monospace") after them where there is more than one to try."""
    quoted = ", ".join(f'"{n}"' for n in names)
    return quoted if len(names) == 1 else f"{quoted}, {kind}"


def apply_theme(app: QApplication) -> None:
    THEME.update(palette(is_dark()))
    pal = QPalette()
    roles = {"bg": (QPalette.Window, QPalette.AlternateBase), "surface": (QPalette.Base, QPalette.Button, QPalette.ToolTipBase),
             "text": (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.ToolTipText, QPalette.BrightText),
             "accent": (QPalette.Highlight, QPalette.Link, QPalette.LinkVisited), "accent_text": (QPalette.HighlightedText,),
             "muted": (QPalette.PlaceholderText,), "border": (QPalette.Mid, QPalette.Dark, QPalette.Shadow)}
    for key, rs in roles.items():  # dialogs and anything the stylesheet doesn't reach use the same colors
        for r in rs:
            pal.setColor(r, QColor(THEME[key]))
    for r in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, r, QColor(THEME["muted"]))
    app.setPalette(pal)
    icons = _theme_icons(THEME["muted"])
    icons["icon_tick"] = _theme_icons(THEME["accent_text"])["icon_check"]  # on the accent of a ticked box
    app.setStyleSheet(QSS.format(**THEME, **icons, fonts=fonts()))
    from . import focus, textsize
    textsize.made()
    focus.watch(app)
    viewer = sys.modules.get("latheport.viewer")  # 3D views paint their own background
    if viewer is not None:
        for w in app.allWidgets():
            if isinstance(w, viewer.ModelView):
                w.update()
