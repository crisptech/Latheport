"""What the boxes, menus and lists of every window look like and say: number fields without broken arrows, switched-off menu
entries that look switched off, one question for unsaved changes, lists that say why they are empty, and settings that fit."""

from __future__ import annotations

import gc
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from PySide6 import QtCore
from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QLabel,
    QMenu,
    QPushButton,
    QStyle,
    QStyleOptionSpinBox,
)

from latheport import theme


@pytest.fixture
def app():
    from latheport.qtdraw import app as qt_app
    a = qt_app()
    was, colours = a.styleSheet(), dict(theme.THEME)
    theme.apply_theme(a)
    yield a
    a.setStyleSheet(was)
    theme.THEME.update(colours)


@pytest.fixture
def photo(app, monkeypatch):
    pytest.importorskip("pixport.paint", exc_type=Exception)
    pytest.importorskip("pixport.filters", exc_type=Exception)
    from latheport.photo import window as W
    monkeypatch.setattr(W, "_CLIPBOARD", {})
    win = W.PhotoWindow()
    win.resize(1280, 800)
    win.show()
    win.new(200, 150)
    app.processEvents()
    yield win
    win.dirty = False
    win.close()
    app.processEvents()
    W._hand_over()


@pytest.fixture
def video(app, tmp_path, monkeypatch):
    pytest.importorskip("reelport")
    from latheport.video import window as V
    win = V.VideoWindow()
    win.resize(1280, 800)
    win.show()
    app.processEvents()
    yield win
    win.saved = win.project
    win.close()
    app.processEvents()


@pytest.fixture
def main(app, tmp_path, monkeypatch):
    from latheport import gui
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    gc.collect()
    win = gui.Window()
    win.show()
    yield win
    win.close()


def wait(ms: int = 60) -> None:
    QTest.qWait(ms)


def no_arrows(w: QAbstractSpinBox) -> bool:
    o = QStyleOptionSpinBox()
    w.initStyleOption(o)
    return all(w.style().subControlRect(QStyle.CC_SpinBox, o, part, w).width() == 0 for part in (QStyle.SC_SpinBoxUp, QStyle.SC_SpinBoxDown))


def entries(m: QMenu):
    for a in m.actions():
        yield a
        if a.menu() is not None:
            yield from entries(a.menu())


# ---------------------------------------------------------------- menus

def test_a_switched_off_entry_looks_switched_off(app):
    m = QMenu()
    a = m.addAction("Paste")
    m.adjustSize()
    on = m.grab().toImage()
    a.setEnabled(False)
    assert m.grab().toImage() != on


def test_an_and_sign_in_a_menu_is_an_and_sign(photo):
    words = [a.text() for m in photo.findChildren(QMenu) for a in entries(m)]
    black = [w for w in words if w.startswith("Black")]
    assert len(black) == 3 and set(black) == {"Black && white"}, black  # Layer, Picture and the layers' own button


def test_the_clip_menu_is_short_and_its_groups_keep_their_keys(app):
    from latheport.video import window as V
    w = V.VideoWindow()
    clip = next(rows for name, rows in w._menus() if name == "Clip")
    assert len([r for r in clip if r]) <= 12  # there were 18
    keys = {a.shortcut().toString() for a in w.actions()}
    assert {"Ctrl+K", "Ctrl+Shift+K", "Q", "W", "Ctrl+D", "Ctrl+G", "Ctrl+Shift+G", "Shift+E"} <= keys
    for words in ("Cut where the scene changes", "Cut out the silences…", "Hold the picture still", "Keep something in the frame…", "Mask: follow what is under it",
                  "Edit its sound…", "Make a sequence of them", "Fit into the frame", "Fill the frame", "Reset everything"):
        assert words in w.actions_, words
    w.close()


def test_the_players_menu_fits_a_small_screen_in_one_column(app):
    from latheport import player
    m = QMenu()
    for i in range(25):
        m.addAction(f"Entry {i}")
    for i in (4, 8, 14, 18):
        m.insertSeparator(m.actions()[i])
    loose = player.menu_height(m)
    assert loose > 688  # the control: as made, it is too tall for 1080 lines at 150 %
    player.fit_menu(m, 688)
    assert player.menu_height(m) <= 688
    m.popup(QPoint(0, 0))
    assert len({m.actionGeometry(a).x() for a in m.actions()}) == 1  # one column
    m.close()
    roomy = QMenu()
    roomy.addAction("One")
    before = player.menu_height(roomy)
    player.fit_menu(roomy, 688)
    assert player.menu_height(roomy) == before  # room enough: nothing changes


# ---------------------------------------------------------------- the photo editor

def test_the_number_fields_of_every_box_are_whole_and_its_buttons_apart(photo, app):
    photo.picture.select_all() if hasattr(photo.picture, "select_all") else None
    asks = {"new": photo.ask_new, "size": photo.ask_size, "canvas": photo.ask_canvas, "range": photo.ask_range,
            **{k: (lambda k=k: photo.ask_change(k)) for k in ("feather", "grow", "shrink", "border", "smooth", "refine")}}
    seen = 0
    for name, ask in asks.items():
        ask()
        app.processEvents()
        box = photo.box
        fields = box.findChildren(QAbstractSpinBox)
        assert fields and all(no_arrows(w) for w in fields), name
        assert all(w.lineEdit().textMargins().left() >= 5 for w in fields), name
        cancel = next(b for b in box.findChildren(QPushButton) if b.text() == "Cancel")
        assert box.ok.x() - (cancel.x() + cancel.width()) >= 6, name
        box.reject()
        seen += 1
    assert seen == 10


def test_every_form_has_room_and_fields_of_one_height(photo, app):
    from PySide6.QtWidgets import QComboBox
    for ask in (photo.ask_new, photo.ask_size, photo.ask_canvas, photo.ask_range, lambda: photo.ask_change("grow")):
        ask()
        app.processEvents()
        box = photo.box
        name = box.windowTitle()
        fields = [w for w in (*box.findChildren(QAbstractSpinBox), *box.findChildren(QComboBox)) if w.isVisible()]
        assert box.width() >= 400, name  # they were as wide as their longest word: 256 to 304
        assert {w.height() for w in fields} == {32}, name  # they were 26 and 29
        cancel = next(b for b in box.findChildren(QPushButton) if b.text() == "Cancel")
        assert cancel.height() == box.ok.height(), name  # 32 beside 30
        low = max(w.mapTo(box, w.rect().bottomLeft()).y() for w in fields)
        assert box.ok.mapTo(box, box.ok.rect().topLeft()).y() - low >= 18, name
        box.reject()


def test_a_new_picture_from_a_usual_size(photo, app, monkeypatch):
    photo.ask_new()
    rows = photo.box.rows
    names = [rows.sizes.item(i).text() for i in range(rows.sizes.count())]
    assert rows.sizes.currentItem().text() == "Full HD"  # the size it begins with is one of them
    rows.sizes.setCurrentRow(names.index("A4"))
    assert (rows.w.value(), rows.h.value(), rows.dpi.value()) == (2480, 3508, 300)
    assert "8.3 × 11.7 inches" in rows.said.text() and "33 MB" in rows.said.text()
    next(b for b in photo.box.findChildren(QPushButton) if b.accessibleName().startswith("Swap")).click()
    assert (rows.w.value(), rows.h.value()) == (3508, 2480) and rows.sizes.currentItem() is None
    rows.paper.setCurrentIndex(rows.paper.findText("Transparent"))
    made = []
    monkeypatch.setattr(photo, "new", lambda *a: made.append(a))
    photo.box.ok.click()
    assert made == [(3508, 2480, 8, None, 300.0)]


def test_the_depth_menu_ticks_the_depth_the_picture_has(photo):
    depths = [photo.actions_[f"{b} bits a channel"][0] for b in (8, 16, 32)]
    photo._enable()
    assert [a.isChecked() for a in depths] == [True, False, False]
    depths[0].trigger()  # the one it has already: still ticked when the menu opens again
    photo.menus["Picture"].aboutToShow.emit()
    assert [a.isChecked() for a in depths] == [True, False, False]


def test_a_taller_window_gives_its_room_to_the_layers(photo, app):
    photo.resize(1280, 900)
    photo.add_adjustment("levels")
    photo.wait()
    for _ in range(100):  # the form follows a moment later
        wait(50)
        if photo.settings.widget().minimumSizeHint().height() > 250:
            break
    wait(100)
    assert photo.settings.viewport().height() >= photo.settings.widget().minimumSizeHint().height() > 250  # Levels, the tallest, whole
    before = photo.settings.height(), photo.layers_panel.height()
    photo.resize(1280, 1040)
    app.processEvents()
    assert photo.settings.height() - before[0] <= 2 and photo.layers_panel.height() - before[1] >= 138


def test_a_canvas_grows_away_from_the_place_that_stays(photo, monkeypatch):
    from PySide6.QtWidgets import QToolButton
    w, h = photo.picture.size
    got = []
    monkeypatch.setattr(photo, "resize_canvas", lambda *a: got.append(a))
    for words, want in (("The middle", (-50, -20)), ("Top left", (0, 0)), ("Bottom right", (-100, -40)), ("Right", (-100, -20))):
        photo.ask_canvas()
        across, down = photo.box.findChildren(QAbstractSpinBox)
        across.setValue(w + 100)
        down.setValue(h + 40)
        next(b for b in photo.box.findChildren(QToolButton) if b.accessibleName() == words).click()
        photo.box.ok.click()
        assert got.pop() == (*want, w + 100, h + 40), words


def test_an_empty_photo_editor_offers_new_and_open(app):
    from latheport.photo import window as W
    win = W.PhotoWindow()
    win.show()
    assert [b.text() for b in win.start.findChildren(QPushButton)] == ["New…", "Open…"] and win.start.isVisible()
    win.new(20, 10)
    assert not win.start.isVisible()
    win.dirty = False
    win.close()


def test_the_box_for_a_soft_edge_says_one_thing(photo):
    photo.ask_change("feather")
    assert photo.box.windowTitle() == photo.box.ok.text() == "Feather"
    photo.box.reject()


def test_transform_is_lit_while_it_is_the_tool(photo, app):
    lit = lambda: [n for n, b in photo.tool_buttons.items() if b.isChecked()]
    photo.use_tool(photo.tools["Brush"])
    assert lit() == ["Brush"]
    photo.tool_buttons["Transform"].click()
    assert photo.view.tool is photo.tools["Transform"] and lit() == ["Transform"]
    photo.use_tool(photo.tools["Brush"])
    assert lit() == ["Brush"]


def test_transform_without_a_picture_leaves_the_tool_lit(app):
    pytest.importorskip("pixport.paint", exc_type=Exception)
    from latheport.photo import window as W
    win = W.PhotoWindow()
    win.show()
    was = [n for n, b in win.tool_buttons.items() if b.isChecked()]
    win.tool_buttons["Transform"].click()
    assert [n for n, b in win.tool_buttons.items() if b.isChecked()] == was
    win.close()


def test_the_whole_curve_shows_at_1280_by_800(photo, app):
    photo.add_adjustment("curves")
    photo.wait()
    form = photo.settings
    for _ in range(100):  # the form follows a moment later, and later still on a busy PC
        wait(50)
        if any(b.text() == "Straight again" for b in form.findChildren(QPushButton)):
            break
    wait(100)
    assert form.viewport().height() >= form.widget().minimumSizeHint().height()
    assert next(b for b in form.findChildren(QPushButton) if b.text() == "Straight again").height() >= 14


def test_an_adjustment_without_settings_says_so(photo, app):
    photo.add_adjustment("invert")
    photo.wait()
    wait(300)
    assert any(x.text() == "Invert has nothing to set." for x in photo.settings.findChildren(QLabel))


def test_a_tool_without_options_says_what_it_does(photo, app):
    for name in ("Text", "Move"):
        photo.use_tool(photo.tools[name])
        app.processEvents()
        said = [x.text() for x in photo.options.findChildren(QLabel) if x.isVisible()]
        assert photo.tools[name].options or len(said) >= 2, (name, said)


def test_the_names_of_adjustments_are_written_like_the_filters(app):
    from latheport.photo import adjust, panels
    names = [panels.title_of(k.title) for k in adjust.KINDS.values()]
    assert all(n[1:] == n[1:].lower() for n in names), names
    assert "Colour balance" in names and "Hue/saturation" in names


def test_steps_on_files_wait_for_files(photo, app, tmp_path):
    from latheport.photo import steps
    steps.keep("Look", [["add_adjustment", ["invert"], {}]])
    photo.run_on_files()
    b = photo.box
    assert not b.go.isEnabled() and b.list.hint
    b.list.addItem(str(tmp_path / "a.png"))
    assert b.go.isEnabled()
    b.list.clear()
    assert not b.go.isEnabled()
    b.reject()


# ---------------------------------------------------------------- one question for unsaved changes

@pytest.mark.parametrize("answer", ["save", "discard", "cancel"])
def test_photo_and_video_ask_about_changes_as_the_others_do(photo, video, monkeypatch, answer):
    from latheport import ask
    asked = []
    monkeypatch.setattr(ask, "save_first", lambda win, words, save="Save": asked.append((words, save)) or answer)
    saved = []
    monkeypatch.setattr(photo, "save_again", lambda: (saved.append("photo"), setattr(photo, "dirty", False)))
    monkeypatch.setattr(video, "save_again", lambda: (saved.append("video"), setattr(video, "saved", video.project)))
    photo.dirty = True
    assert photo._leave() is (answer != "cancel")
    assert video._leave() is (answer != "cancel")
    assert saved == (["photo", "video"] if answer == "save" else [])
    assert len(asked) == 2 and all(w.startswith("Save the changes to ") and w.endswith("?") for w, _ in asked)


def test_the_question_has_cancel_first_and_save_as_the_main_answer(app):
    from latheport import ask
    seen = {}

    def look():
        box = app.activeModalWidget()
        seen["words"] = [b.text() for b in box.findChildren(QPushButton) if b.text()]
        seen["main"] = [b.text() for b in box.findChildren(QPushButton) if b.objectName() == "primary"]
        next(b for b in box.findChildren(QPushButton) if b.text() == "Don't save").click()
    QtCore.QTimer.singleShot(50, look)
    assert ask.save_first(None, "Save the changes to a.png?", "Save…") == "discard"
    assert seen == {"words": ["Cancel", "Don't save", "Save…"], "main": ["Save…"]}


def test_no_window_asks_with_the_systems_own_box():
    import re
    here = Path(theme.__file__).parent
    found = [f"{p.relative_to(here)}: {m}" for p in here.rglob("*.py")
             for m in re.findall(r"QMessageBox\(|QMessageBox\.question|QInputDialog\.", p.read_text(encoding="utf-8"))]
    assert not found, found


@pytest.mark.parametrize("n,words", [(1, "a.mp4 isn't there. Its place stays black."),
                                     (2, "a.mp4 isn't there, nor is 1 other. Their places stay black."),
                                     (3, "a.mp4 isn't there, nor are 2 others. Their places stay black.")])
def test_missing_files_are_counted_in_words(video, n, words):
    video.ask_missing([f"C:/x/{c}.mp4" for c in "abc"[:n]])
    assert video.status.text() == words
    box = video.box
    assert {b.text() for b in box.findChildren(QPushButton) if b.text()} == {"Leave it", "Show where…"}
    box.reject()


def test_the_cameras_password_box_is_latheports_own(app):
    from latheport.camerabox import PasswordBox
    from latheport.chrome import Dialog
    b = PasswordBox("cam1", basic=True)
    assert isinstance(b, Dialog) and b.ok.objectName() == "primary"
    b.show()
    app.processEvents()
    assert b.width() <= 520  # the sentence about Basic wraps instead of making it 750 wide
    b.deleteLater()


# ---------------------------------------------------------------- fields and lists

def test_the_speed_field_is_whole(video):
    from latheport.video.inspector import Inspector
    speed = next(w for i in video.findChildren(Inspector) for w in i.findChildren(QAbstractSpinBox) if w.accessibleName() == "Speed")
    assert no_arrows(speed)


def test_the_sound_editors_speed_box_looks_like_the_others(app, tmp_path):
    import inspect

    from latheport.sound import speed
    assert "plain(" in inspect.getsource(speed.SpeedBox.__init__)


def test_a_file_without_options_folds_the_panel_and_the_next_opens_it(main, app):
    p = main.options_panel
    narrow = main.width()
    p.show_for(["quality"], "jpg")
    p.head.setChecked(True)
    wait()
    wide = main.width()
    assert wide > narrow + 200 and p.body.isVisible()
    p.show_for([], "xlsx")
    wait(500)
    assert not p.body.isVisible() and main.width() == narrow
    p.show_for(["quality"], "jpg")
    wait()
    assert p.body.isVisible() and main.width() == wide  # as it was left
    p.show_for([], None)  # a moment without options while files change: nothing jumps
    p.show_for(["quality"], "jpg")
    wait(500)
    assert p.body.isVisible() and main.width() == wide
    p.head.setChecked(False)
    wait()
    p.show_for([], "xlsx")
    wait(500)
    p.show_for(["quality"], "jpg")
    wait()
    assert not p.body.isVisible() and main.width() == narrow  # closed by hand: it stays closed


def test_an_empty_playlist_says_what_to_do(app):
    from latheport import player
    panel = player.ListPanel()
    panel.resize(320, 500)
    panel.show_list([], -1)
    assert panel.items.hint()
    panel.show_list([Path("a.mp3")], 0)
    assert not panel.items.hint()
    panel.deleteLater()


def test_the_spaces_lists_show_folders_and_say_when_they_are_empty(app, tmp_path):
    pytest.importorskip("diskport")
    from latheport.space.window import SpaceWindow
    root = tmp_path / "Projects"
    (root / "Films" / "Old").mkdir(parents=True)
    (root / "Films" / "Old" / "a.mp4").write_bytes(b"x" * 3_000_000)
    (root / "b.mp4").write_bytes(b"x" * 2_000_000)
    w = SpaceWindow(str(root))
    w.resize(1100, 700)
    w.show()
    w.start(str(root))
    for _ in range(100):
        wait(50)
        if w.biggest.topLevelItemCount() == 2:
            break
    w.show_tab(1)
    wait()
    h = w.biggest.header()
    assert h.sectionSize(2) >= 150, [h.sectionSize(i) for i in range(4)]
    assert [w.biggest.topLevelItem(i).text(2) for i in (0, 1)] == ["Films\\Old", "Projects"]
    assert w.biggest.topLevelItem(0).toolTip(2) == str(root / "Films" / "Old")
    assert w.old.topLevelItemCount() == 0 and "10 MB" in w.old.hint and "year" in w.old.hint
    w.close()


def test_labels_beside_the_inspectors_sliders_fit(video, app):
    from latheport.video.inspector import Inspector
    from latheport.video.sequence import SETTINGS
    i = video.findChildren(Inspector)[0]
    f = i.fontMetrics()
    assert f.horizontalAdvance(SETTINGS["key_spill"].text) <= 96
