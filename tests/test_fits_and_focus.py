"""Every window fits the screen it opens on, says where the keyboard is, and can be read: sizes, focus, names, contrast."""
import itertools
import os
import subprocess
import sys

import pytest
from PySide6.QtCore import QRect, QSettings, QSize, Qt
from PySide6.QtGui import QAccessible, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSlider,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from latheport import chrome, gui, theme

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMALL = QRect(0, 0, 1280, 688)  # a 1080p screen at 150 %, without the taskbar
MIDDLE = QRect(0, 0, 1536, 826)  # and at 125 %


@pytest.fixture
def app(monkeypatch, tmp_path):
    from latheport.qtdraw import app as qt_app
    a = qt_app()
    a.setStyle("Fusion")
    s = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *_a: s)
    monkeypatch.setattr(chrome, "room_of", lambda _w: QRect(0, 0, 1920, 1032), raising=False)
    theme.apply_theme(a)
    yield a
    for w in a.topLevelWidgets():
        if w.isVisible():
            w.close()
    a.processEvents()


def settle(app, n=8):
    for _ in range(n):
        app.processEvents()


def editors():
    from latheport.photo.window import PhotoWindow
    from latheport.sound.mixwindow import MixWindow
    from latheport.sound.window import SoundWindow
    from latheport.space.window import SpaceWindow
    from latheport.video.window import VideoWindow
    return {"photo": PhotoWindow, "mix": MixWindow, "sound": SoundWindow, "space": SpaceWindow, "video": VideoWindow}


# ---------------------------------------------------------------- the screen

@pytest.mark.parametrize("room", [SMALL, MIDDLE], ids=["150 %", "125 %"])
@pytest.mark.parametrize("name", ["photo", "mix", "sound", "space", "video"])
def test_every_editor_opens_inside_the_screen(app, monkeypatch, name, room):
    monkeypatch.setattr(chrome, "room_of", lambda _w: QRect(room), raising=False)
    w = editors()[name]()
    w.show()
    settle(app)
    assert room.contains(w.geometry()), (w.geometry(), room)
    assert not cut_off(w), cut_off(w)


@pytest.mark.parametrize("room", [SMALL, MIDDLE, QRect(0, 0, 1920, 1032)], ids=["150 %", "125 %", "100 %"])
def test_settings_fits_the_screen_and_all_of_it_can_be_reached(app, monkeypatch, room):
    monkeypatch.setattr(chrome, "room_of", lambda _w: QRect(room), raising=False)
    w = gui.Window()
    w.show()
    d = w.show_settings()
    settle(app)
    assert room.contains(d.geometry()), (d.geometry(), room)
    for b in (d.watch_btn, d.engines_btn, d.uninstall_btn):  # these stay in view, whatever is scrolled
        assert d.rect().contains(QRect(b.mapTo(d, b.rect().topLeft()), b.size())), b.text()
    d.activateWindow()
    d.start_menu.setFocus(Qt.TabFocusReason)
    QTest.keyClick(d.start_menu, Qt.Key_Tab)  # to the last switch: it comes into view
    assert d.updates.hasFocus()
    settle(app)
    at = QRect(d.updates.mapTo(d, d.updates.rect().topLeft()), d.updates.size())
    assert at.top() >= 0 and at.bottom() < d.watch_btn.mapTo(d, d.watch_btn.rect().topLeft()).y(), at


def test_the_uninstall_window_fits_a_small_screen(app, monkeypatch):
    from latheport import uninstall_window as uw
    monkeypatch.setattr(chrome, "room_of", lambda _w: QRect(SMALL), raising=False)
    rows = [(f"Thing {i}", "1 KB", "") for i in range(20)]
    monkeypatch.setattr(uw, "lines", lambda _t: [(a, 1024, [c]) for a, _b, c in rows])
    d = uw.UninstallDialog(None, prepare=lambda: ["nothing"], program_now=False)
    d.show()
    settle(app)
    assert SMALL.contains(d.geometry()), d.geometry()
    assert d.rows_area.height() >= 200, d.rows_area.height()  # and uses the room there is
    assert not d.go.isDefault()  # Enter doesn't uninstall
    assert any(b.isDefault() and b.text() == "Cancel" for b in d.findChildren(QPushButton))


def cut_off(w) -> list[str]:
    """What sticks out of its window or lies over its neighbour in the same row."""
    out = []
    for c in w.findChildren(QWidget):
        if not c.isVisible() or not isinstance(c, (QAbstractButton, QComboBox, QLineEdit, QLabel)) or c.window() is not w:
            continue
        if c.objectName() in ("title", "here"):  # a name or a path gives way first
            continue
        r = QRect(c.mapTo(w, c.rect().topLeft()), c.size())
        name = f"{type(c).__name__} {c.objectName()} {getattr(c, 'text', lambda: '')()[:30]!r} {r.getRect()}"
        if c.visibleRegion().boundingRect() != c.rect() and not under_scroll(c):
            out.append("hidden in part: " + name)
        if isinstance(c, (QPushButton, QToolButton)) and c.text() and c.sizeHint().width() > c.width() + 2:
            out.append("words cut: " + name)
    return out


def under_scroll(c) -> bool:
    from PySide6.QtWidgets import QAbstractScrollArea
    p = c.parentWidget()
    while p is not None:
        if isinstance(p, QAbstractScrollArea):
            return True
        p = p.parentWidget()
    return False


@pytest.mark.parametrize("name", ["photo", "mix", "sound", "space", "video"])
def test_nothing_is_cut_off_at_the_smallest_size_a_window_can_have(app, name):
    w = editors()[name]()
    w.show()
    w.resize(1, 1)
    settle(app)
    assert w.width() <= 1000 and w.height() <= 640, w.size()  # small enough for a 1080p screen at 150 %
    assert not cut_off(w), (w.size(), cut_off(w))


def test_every_photo_tool_keeps_its_options_apart_in_a_narrow_window(app):
    w = editors()["photo"]()
    w.show()
    w.resize(w.minimumSize())
    for t in w.tools.values():
        w.use_tool(t)
        settle(app, 3)
        bar = w.options
        shown = sorted((p.geometry() for p in bar.findChildren(QWidget, options=Qt.FindDirectChildrenOnly) if p.isVisible()),
                       key=QRect.left)
        for a, b in itertools.pairwise(shown):
            assert a.right() < b.left(), (t.name, a, b)
        assert not shown or shown[-1].right() <= bar.width(), (t.name, shown[-1])
        for p in bar.parts.values():  # what has no room is behind "More", not lost
            assert p.isVisible() or p in bar.hidden_parts, (t.name, p)


# ---------------------------------------------------------------- the keyboard

def pixels(w) -> bytes:
    i = w.grab().toImage().convertToFormat(QImage.Format_RGB32)
    return bytes(i.constBits())


@pytest.mark.parametrize("kind", ["plain", "primary", "link", "check", "tool"])
def test_the_keyboard_shows_where_it_is_and_the_mouse_does_not(app, kind):
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(20, 20, 20, 20)
    first = QComboBox()
    b = {"check": QCheckBox, "tool": QToolButton}.get(kind, QPushButton)()
    b.setText("Convert")
    b.setObjectName(kind if kind in ("primary", "link") else "")
    b.setFocusPolicy(Qt.StrongFocus)
    lay.addWidget(first)
    lay.addWidget(b)
    box.show()
    box.activateWindow()
    QTest.mouseRelease(box, Qt.LeftButton)  # one an earlier test left down
    first.setFocus(Qt.TabFocusReason)
    settle(app)
    before = pixels(box)
    b.setFocus(Qt.TabFocusReason)
    settle(app)
    after = pixels(box)
    ring = theme.THEME["text"].lstrip("#")
    want = bytes.fromhex(ring)[::-1]
    count = [sum(p[i:i + 3] == want for i in range(0, len(p), 4)) for p in (before, after)]
    assert count[1] - count[0] > 60, count  # a ring round it
    first.setFocus(Qt.TabFocusReason)
    settle(app)
    assert pixels(box) == before  # and it goes when the keyboard moves on
    QTest.mousePress(b, Qt.LeftButton)
    if kind != "tool":
        assert b.hasFocus()
    from latheport import focus
    assert not focus.shown_on(b)
    QTest.mouseRelease(b, Qt.LeftButton)


def test_a_button_looks_pressed_while_it_is(app):
    for name in ("", "primary", "chip", "pill"):
        b = QPushButton("Convert")
        b.setObjectName(name)
        b.resize(120, 34)
        b.show()
        settle(app)
        up = pixels(b)
        b.setDown(True)
        settle(app)
        assert pixels(b) != up, name or "plain"
        b.close()


@pytest.mark.parametrize("name", ["photo", "mix", "sound", "space", "video", "settings", "camera"])
def test_every_control_has_a_name_for_a_screen_reader(app, monkeypatch, tmp_path, name):
    if name == "settings":
        main = gui.Window()
        main.show()
        w = main.show_settings()
    elif name == "camera":
        from latheport import capture
        w = capture.CameraWindow(None, QSettings(str(tmp_path / "c.ini"), QSettings.IniFormat))
        w.show()
    else:
        w = editors()[name]()
        w.show()
    settle(app)
    bare = []
    for c in w.findChildren(QWidget):
        if not c.isVisible() or isinstance(c, QScrollBar) or isinstance(c.parent(), QComboBox) or "Spin" in type(c.parent()).__name__:
            continue
        if isinstance(c, (QAbstractButton, QComboBox, QAbstractSlider, QLineEdit)):
            said = QAccessible.queryAccessibleInterface(c).text(QAccessible.Name).strip()
            if len(said) < 2:
                bare.append((type(c).__name__, c.toolTip()[:40], said))
    assert not bare, bare


# ---------------------------------------------------------------- reading it

def contrast(a: str, b: str) -> float:
    def light(c):
        v = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        v = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in v]
        return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
    x, y = sorted((light(a), light(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


@pytest.mark.parametrize("name", ["LIGHT", "DARK"])
@pytest.mark.parametrize("ink", ["text", "muted", "accent", "error", "ok", "warn"])
def test_words_stand_out_from_every_ground_they_are_put_on(name, ink):
    t = getattr(theme, name)
    for ground in ("bg", "surface", "accent_soft"):
        assert contrast(t[ink], t[ground]) >= 4.5, (ground, round(contrast(t[ink], t[ground]), 2))


def test_a_contrast_theme_of_windows_is_followed(app, monkeypatch):
    aquatic = {"window": "#202020", "text": "#ffffff", "highlight": "#8ee3f0", "highlight_text": "#263b50", "off": "#a6a6a6"}
    monkeypatch.setattr(theme, "contrast_theme", lambda: aquatic)
    theme.apply_theme(app)
    try:
        assert theme.is_dark()
        assert theme.THEME["bg"] == "#202020" and theme.THEME["text"] == theme.THEME["muted"] == "#ffffff"
        assert theme.THEME["accent"] == "#8ee3f0" and theme.THEME["border"] == "#ffffff"
        for ink in ("text", "muted", "accent", "error", "ok", "warn"):
            for ground in ("bg", "surface", "accent_soft"):
                assert contrast(theme.THEME[ink], theme.THEME[ground]) >= 7, (ink, ground)
        for dark in (True, False):  # an editor's own switch takes it too
            assert theme.palette(dark)["bg"] == "#202020"
    finally:
        monkeypatch.undo()
        theme.apply_theme(app)


def test_windows_text_size_makes_everything_bigger_as_far_as_the_screen_has_room():
    from latheport import textsize
    full = (1920.0, 1032.0)
    assert textsize.wanted(100, full) == 1.0
    assert textsize.wanted(130, full) == 1.3
    assert textsize.wanted(225, full) == pytest.approx(1032 / textsize.NEED[1], abs=0.01)  # the editors still fit
    assert textsize.wanted(225, (1280.0, 600.0)) == 1.0  # never smaller than it was
    code = ("from latheport import textsize; textsize.windows_percent = lambda: 125; textsize.room = lambda: (1920.0, 1032.0);"
            "textsize.follow(); from PySide6.QtWidgets import QApplication; a = QApplication([]);"
            "from latheport import theme; theme.apply_theme(a); import os;"  # and a program it opens doesn't grow by it
            "print('RATIO', a.primaryScreen().devicePixelRatio(), textsize.factor(), os.environ.get('QT_SCALE_FACTOR'))")
    env = {k: v for k, v in os.environ.items() if k != "QT_SCALE_FACTOR"} | {"QT_QPA_PLATFORM": "offscreen"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, env=env, timeout=60, check=False)
    assert "RATIO 1.25 1.25 None" in out.stdout, out.stdout + out.stderr


def test_settings_subjects_go_to_their_headings_and_its_lists_line_up(app):
    w = gui.Window()
    w.show()
    d = w.show_settings()
    settle(app)
    assert d.height() <= 700  # it was 1,032 pixels high
    assert [b.text() for b in d.subjects] == [t.text() for t in d.sections]
    for k, b in enumerate(d.subjects):
        if b.isVisible():
            b.click()
            settle(app)
            assert 0 <= d.sections[k].mapTo(d.column, d.sections[k].rect().topLeft()).y() <= 4, b.text()
            assert [x.text() for x in d.subjects if x.isChecked()] == [b.text()]
    lists = (d.visual, d.subs_code_page, d.md_layout, d.shortcut, d.copy_choice, d.zoom)
    assert len({x.mapTo(d, x.rect().topLeft()).x() for x in lists}) == 1  # they began at six places
    d.column.verticalScrollBar().setValue(0)
    assert d.subjects[0].isChecked()


# ---------------------------------------------------------------- what the windows say

def test_section_names_are_written_as_words(app):
    w = gui.Window()
    w.show()
    d = w.show_settings()
    heads = [x.text() for x in d.findChildren(QLabel) if x.objectName() == "section"]
    assert "Notification area" in heads and not [h for h in heads if h.isupper()]


def test_the_menu_is_in_groups_with_the_editors_first(app):
    w = gui.Window()
    menu = next(m for m in w.findChildren(QMenu) if any(a.text() == "Settings…" for a in m.actions()))
    groups, here = [], []
    for a in menu.actions():
        if a.isSeparator():
            groups.append(here)
            here = []
        else:
            here.append(a.text())
    groups.append(here)
    assert groups[0] == ["Photo editor…", "Video editor…", "Sound editor…", "Multitrack…"]
    assert groups[1] == ["Open disc…", "Open camera…"]
    assert groups[-1] == ["Help and chat on Discord", "About Latheport"]
    assert ["Settings…", "Engines…"] in groups and max(map(len, groups)) <= 4


def test_the_empty_video_editor_says_how_to_begin(app):
    w = editors()["video"]()
    w.show()
    settle(app)
    assert "drop" in w.media.hint().lower() and "drop" in w.timeline.hint().lower()
    blank = pixels(w.media)
    w.media.addItem("film.mp4")
    settle(app)
    assert w.media.hint() == "" and pixels(w.media) != blank


def test_the_uninstall_list_names_the_drafts_in_words():
    from latheport import footprint
    from latheport.uninstall_window import TITLES
    bare = [e.key for e in footprint.ENTRIES if not e.left and e.key not in TITLES]
    assert not bare, bare


def test_the_rack_has_one_name(app):
    e = editors()
    assert e["mix"]().rack_button.text() == e["sound"]().rack_button.text() == "Rack"


@pytest.mark.parametrize("window", [880, 1000, 1280, 1900])
def test_the_kinds_under_the_map_are_never_cut_off(app, tmp_path, window):
    from latheport.space.window import KIND_NAMES, SpaceWindow
    for i, name in enumerate(["a.mp4", "b.jpg", "c.mp3", "d.pdf", "e.zip", "f.exe", "g.sys", "h.zzz"]):
        (tmp_path / name).write_bytes(b"x" * 300_000 * (i + 1))
    w = SpaceWindow(str(tmp_path))
    w.show()
    for _ in range(400):
        app.processEvents()
        if w.pages.currentWidget() is w.result:
            break
        import time
        time.sleep(0.01)
    w.resize(window, 600)
    settle(app)
    width = w.legend_row.width()
    kinds = [k for k, _s, _n in w.kinds_here]
    assert len(kinds) >= 7
    for k in kinds:
        b = w.legend_buttons[k]
        if b.isVisible():
            assert b.width() >= b.sizeHint().width() and b.geometry().right() <= width, (k, b.geometry())
            assert KIND_NAMES[k] in b.text() and "B" in b.toolTip()  # the size is always in its tip
        else:
            assert k in w.legend_more_actions, k
    assert not cut_off(w), cut_off(w)
    hidden = [k for k in kinds if not w.legend_buttons[k].isVisible()]
    assert w.legend_more.isVisible() == bool(hidden) and (window != 880 or hidden) and (window != 1900 or not hidden)
    if hidden:  # one under More filters the map as its button does
        assert w.legend_more.geometry().right() <= width
        w.legend_more_actions[hidden[0]].setChecked(True)
        assert w.only == {hidden[0]}


def test_minimum_of_a_small_screen_is_never_bigger_than_it(app, monkeypatch):
    tiny = QRect(0, 0, 900, 500)
    monkeypatch.setattr(chrome, "room_of", lambda _w: QRect(tiny), raising=False)
    w = editors()["video"]()
    w.show()
    settle(app)
    assert w.minimumSize().boundedTo(tiny.size()) == w.minimumSize() and w.size() != QSize(1440, 900)


def test_the_copy_buttons_of_pick_a_colour_show_their_sign(app, tmp_path):
    from latheport.picker import Picker
    from latheport.picker.window import PickerWindow
    d = PickerWindow(Picker(QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat)))
    d.show()
    settle(app)
    copies = [b for b in d.findChildren(QPushButton) if b.text() == "⧉"]
    assert len(copies) >= 9
    for b in copies:
        i = b.grab().toImage()
        assert len({i.pixel(x, y) for x in range(8, i.width() - 8) for y in range(6, i.height() - 6)}) > 1, b.toolTip()


def test_the_uninstall_window_says_when_unsaved_work_would_go(app, monkeypatch):
    from latheport import uninstall_window as uw
    said = []
    for found in (["Settings"], ["Settings", uw.TITLES["video-drafts"]], [uw.TITLES["markdown-drafts"], uw.TITLES["video-drafts"]]):
        monkeypatch.setattr(uw, "lines", lambda _t, found=found: [(x, 10, []) for x in found])
        d = uw.UninstallDialog(None, prepare=lambda: ["nothing"], program_now=False)
        said.append([x.text() for x in d.findChildren(QLabel) if x.objectName() == "warn"])
    assert said[0] == []
    assert said[1][0].startswith("Unsaved video projects would be lost")
    assert said[2][0].startswith("Unsaved Markdown text and unsaved video projects would be lost")


@pytest.mark.parametrize("many", ["2", "3", "120"])
def test_the_stack_of_files_is_drawn_whole(app, many):
    b = gui.Badge()
    b.set("many", many)
    b.resize(200, b.ICON)
    i = b.grab().toImage()
    ground = i.pixel(0, 0)
    assert all(i.pixel(x, 0) == ground for x in range(200)), "cut at the top"
    assert any(i.pixel(x, y) != ground for x in range(200) for y in (2, 3))


def test_a_button_qt_thinks_is_down_does_not_hide_the_ring(monkeypatch):
    from latheport import focus
    if sys.platform != "win32":
        pytest.skip("asks Windows")
    monkeypatch.setattr(focus.QGuiApplication, "mouseButtons", lambda: Qt.LeftButton)
    monkeypatch.setattr(focus.QGuiApplication, "platformName", lambda: "windows")
    down = [0]
    monkeypatch.setattr(focus.ctypes.windll.user32, "GetAsyncKeyState", lambda _k: down[0])
    assert not focus.pressing()
    down[0] = -32768
    assert focus.pressing()


def test_a_window_with_a_slider_called_size_still_opens(app):
    from PySide6.QtWidgets import QSlider

    class Odd(chrome.Dialog):
        def __init__(self):
            super().__init__(None, "Odd", theme.THEME)
            self.size = QSlider()
    d = Odd()
    d.show()
    settle(app)
    assert d.isVisible()


@pytest.mark.parametrize("name", ["photo", "mix", "sound", "space", "video", "main"])
def test_building_an_editor_opens_no_other_window(app, monkeypatch, name):
    """A button shown before it is in its row is a window for a moment: 40 of them cost the video editor 2 seconds."""
    from PySide6.QtCore import QEvent, QObject

    seen = []

    class Look(QObject):
        def eventFilter(self, o, e):
            if e.type() == QEvent.Show and isinstance(o, QWidget) and o.isWindow():
                seen.append(type(o).__name__)
            return False
    look = Look()
    app.installEventFilter(look)
    try:
        w = {**editors(), "main": gui.Window}[name]()
    finally:
        app.removeEventFilter(look)
    shown = w.isVisible()
    w.close()  # its threads end with it: left open, the video editor's went on through every later test
    assert not shown and seen == []
