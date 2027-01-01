"""A right-click on a value puts it back to its default (latheport/resets.py): every value in every window has that menu, and what it
offers is the default, goes the way a person's own change goes, and can be undone."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QContextMenuEvent, QMouseEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QScrollBar,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

pytest.importorskip("reelport")
from latheport import chrome, gui, resets, theme
from latheport.editor.look import Segmented
from latheport.photo import adjust, drawn, effects
from latheport.photo.panels import CurveEdit, Slide, Swatch
from latheport.player import VolumeSlider
from latheport.sound import rack as fx
from latheport.sound.rackpanel import CONTROLS, Card
from latheport.video import sequence as seq
from latheport.video import titles
from latheport.video.inspector import Wheel
from tests.test_fits_and_focus import app, editors, settle  # noqa: F401 - fixture

VALUES = (QSlider, QAbstractSpinBox, QComboBox, QCheckBox, Segmented, CurveEdit, Swatch, Wheel, VolumeSlider)


@pytest.fixture
def asked(monkeypatch):
    """The menus a right-click opens, instead of on the screen."""
    got = []
    monkeypatch.setattr(resets.Reset, "ask", lambda self, _at: got.append(self.menu()))
    return got


def right(w, asked, at=None):
    """Right-clicks a widget as Windows does; the menu it opened, or None."""
    asked.clear()
    at = at or w.rect().center()
    QApplication.sendEvent(w, QContextMenuEvent(QContextMenuEvent.Mouse, at, w.mapToGlobal(at)))
    return asked[-1] if asked else None


def first(m):
    return m.actions()[0]


def without(w, leave=()):
    """The values in a window that a right-click has no default for."""
    kinds = {c for k in VALUES for c in w.findChildren(k)}
    return sorted(f"{type(c).__name__} {c.accessibleName() or c.toolTip() or c.objectName()}" for c in kinds
                  if not isinstance(c, QScrollBar) and not c.property(resets.MARK) and c not in leave)


# ---------------------------------------------------------------- every window

@pytest.mark.parametrize("name", ["photo", "mix", "sound", "space", "video", "main", "settings", "camera"])
def test_every_value_in_every_window_can_be_put_back(app, tmp_path, name):  # noqa: F811
    leave = ()
    if name in ("main", "settings"):
        main = gui.Window()
        main.show()
        w = main.show_settings() if name == "settings" else main
    elif name == "camera":
        from latheport import capture
        w = capture.CameraWindow(None, QSettings(str(tmp_path / "c.ini"), QSettings.IniFormat))
        w.show()
    else:
        w = editors()[name]()
        w.show()
        leave = (w.inspector.which,) if name == "video" else ()  # which part of a title is shown: not a value
    leave += tuple(card.on for card in w.findChildren(Card))  # an effect's tick has the effect's own menu, with its reset
    settle(app)
    found = without(w, leave)
    assert not found, found
    if name not in ("space", "main"):
        assert any(w.findChildren(k) for k in VALUES)


def test_every_option_of_every_format_can_be_put_back(app, asked):  # noqa: F811
    from latheport import options
    p = gui.OptionsPanel(QSettings("nobody", "nothing"))
    p.store = QSettings()
    seen = set()
    for st in options.SETTINGS.values():
        kind = gui.RackSetting if st.form == "rack" else gui.SliderSetting if st.slider else gui.TextSetting if st.text else gui.ChoiceSetting
        w = kind(st, st.auto)
        w.show_value(None)
        heard = []
        w.changed.connect(heard.append)
        assert not first(right(w, asked)).isEnabled(), st
        some = "hello" if st.text else st.high if st.slider else (st.choices or st.common or (None,))[-1]
        if some is None or kind is gui.RackSetting:
            continue
        w.setValue(some)
        a = first(right(w.bar if kind is gui.SliderSetting else w, asked))
        assert a.isEnabled() and a.text().startswith("Reset to "), st
        a.trigger()
        assert w.value() is None and heard[-1] is None, st
        seen.add(kind)
    assert seen == {gui.SliderSetting, gui.ChoiceSetting, gui.TextSetting}


def test_the_editor_and_the_pages_window_can_be_put_back(app, tmp_path, asked):  # noqa: F811
    from PIL import Image

    from latheport.editor.pages import PagesWindow
    from latheport.editor.window import EditorWindow
    pic = tmp_path / "p.png"
    Image.new("RGB", (64, 48), (90, 120, 30)).save(pic)
    e = EditorWindow([(pic, "png")])
    try:
        assert not without(e), without(e)
        s = e.adjust_sliders[next(iter(e.adjust_sliders))][0]
        s.setValue(40)
        assert e.edit().look.get("adjust")
        a = first(right(s, asked))
        assert a.text() == "Reset to 0"
        a.trigger()
        assert s.value() == 0 and not e.edit().look.get("adjust")
        e.undo()
        assert e.edit().look.get("adjust")
        e.colour.set("sepia", emit=True)
        right(e.colour.buttons["bw"], asked)
        assert e.edit().look["colour"] == "sepia"
        a = first(right(e.colour, asked))
        assert a.text() == "Reset to Original"
        a.trigger()
        assert not e.edit().look.get("colour")
        first(right(e.mark_opacity, asked))
        e.mark_opacity.setValue(20)
        first(right(e.mark_opacity, asked)).trigger()
        assert e.mark_opacity.value() == 60
    finally:
        e.close()
    from tests.test_gui import _pdf
    p = PagesWindow([_pdf(tmp_path)], False, None)
    try:
        assert not without(p), without(p)
    finally:
        p.close()


def test_a_dialog_goes_back_to_what_it_opened_with(app, asked):  # noqa: F811
    box = chrome.Dialog(None, "x", theme.THEME)
    lay = QVBoxLayout(box.body)
    much, which, tick, name = QSpinBox(maximum=500, value=40, suffix=" px"), QComboBox(), QCheckBox("t"), QLabel("Much")
    which.addItems(["a", "b", "c"])
    which.setCurrentIndex(1)
    name.setBuddy(much)
    for w in (name, much, which, tick):
        lay.addWidget(w)
    box.show()
    settle(app)
    much.setValue(90)
    which.setCurrentIndex(2)
    tick.setChecked(True)
    heard = []
    which.activated.connect(heard.append)
    assert first(right(name, asked)).text() == "Reset to 40 px"
    for w, words in ((much, "40 px"), (which, "b"), (tick, "off")):
        a = first(right(w, asked))
        assert a.text() == f"Reset to {words}" and a.isEnabled()
        a.trigger()
        assert not first(right(w, asked)).isEnabled()
    assert (much.value(), which.currentIndex(), tick.isChecked(), heard) == (40, 1, False, [1])
    box.hide()
    much.setValue(77)
    box.show()  # shown again: the default stays
    assert first(right(much, asked)).text() == "Reset to 40 px"
    box.close()


def test_a_number_keeps_copy_and_paste_in_its_menu(app, asked):  # noqa: F811
    s = QDoubleSpinBox(maximum=10, decimals=1, value=3)
    line = QLineEdit("words")
    usual = [a.text() for a in line.createStandardContextMenu().actions() if a.text()]
    resets.on(s, 3.0)
    s.setValue(8)
    texts = [a.text() for a in right(s, asked).actions() if a.text()]
    assert texts[0] == "Reset to 3.0" and [t.split("\t")[0] for t in texts[1:]] == [t.split("\t")[0] for t in usual] and len(usual) >= 5


def test_a_click_on_a_part_of_the_control_and_the_menu_key_open_it_too(app, asked):  # noqa: F811
    much, typed, group, line = QSpinBox(value=4), QComboBox(editable=True), Segmented([("A", 1), ("B", 2)], "x"), QLineEdit("w")
    typed.addItems(["a", "b"])
    for w, more in ((much, {}), (typed, {}), (line, {"now": line.text, "put": line.setText})):
        resets.on(w, **more)
    for inside, menu in ((much.lineEdit(), "Reset to 4"), (typed.lineEdit(), "Reset to a"), (group.buttons[2], "Reset to A"), (line, "Reset to w")):
        for why in (QContextMenuEvent.Mouse, QContextMenuEvent.Keyboard):
            asked.clear()
            QApplication.sendEvent(inside, QContextMenuEvent(why, QPoint(3, 3), inside.mapToGlobal(QPoint(3, 3))))
            assert [first(m).text() for m in asked] == [menu], (menu, why)


def test_a_disabled_value_offers_nothing(app, asked):  # noqa: F811
    s = QSlider(Qt.Horizontal)
    r = resets.on(s, 0, words="none")
    s.setValue(9)
    s.setEnabled(False)
    assert not first(r.menu()).isEnabled()


# ---------------------------------------------------------------- the video editor

def test_a_clips_setting_goes_back_and_undo_brings_it_again(app, asked):  # noqa: F811
    w = editors()["video"]()
    w.show()
    v = next(t for t in w.sequence.tracks if t.kind == seq.VIDEO)
    w.step("x", lambda s: seq.put(s, v.id, [seq.Clip(0, 50, kind=seq.COLOUR)]))
    c = next(c for _, c in w.sequence.clips())
    w.timeline.pick({c.id})
    ins = w.inspector

    def value():
        return next(c for _, c in w.sequence.clips()).value("opacity", 0)
    try:
        row = ins.rows["opacity"]
        row.box.setValue(30)
        assert value() == 30
        for part in (row, row.box, row.slider):
            m = right(part, asked)
            assert first(m).text() == "Reset to 100.0 %" and first(m).isEnabled()
        first(m).trigger()
        assert value() == 100
        w.undo()  # a step of its own, however soon after the drag it came
        assert value() == 30
        w.redo()
        row.box.setValue(55)  # and the next drag isn't part of it
        w.undo()
        assert value() == 100
    finally:
        w.saved = w.project
        w.close()


def panel(clip, frame=5):
    from latheport.video.inspector import Inspector
    w = Inspector()
    w.show()
    w.now = clip
    t = seq.Track(kind=seq.VIDEO, name="V", clips=(clip,))

    def change(_words, how, _same):
        w.now = how(w.now)
        w.show_clip(replace(t, clips=(w.now,)), w.now, frame)
    w.asked.connect(change)
    w.show_clip(t, clip, frame)
    return w


def test_a_setting_with_keyframes_goes_back_here_or_altogether(app, asked):  # noqa: F811
    c = seq.Clip(0, 50, source="a.mp4").with_setting("opacity", seq.with_key(seq.with_key(50.0, 0, 20.0), 5, 60.0))
    w = panel(c)
    m = right(w.rows["opacity"], asked)
    assert [a.text() for a in m.actions()[:2]] == ["Reset to 100.0 % at this moment", "Reset all of it: its keyframes go"]
    first(m).trigger()
    assert [k.value for k in w.now.setting("opacity")] == [20.0, 100.0]
    right(w.rows["opacity"], asked).actions()[1].trigger()
    assert w.now.setting("opacity") == 100.0
    m = right(w.rows["opacity"], asked)
    assert first(m).text() == "Reset to 100.0 %" and "keyframes" not in " ".join(a.text() for a in m.actions())


def test_wheels_curves_colours_and_lists_of_a_clip_go_back(app, asked):  # noqa: F811
    c = replace(seq.Clip(0, 50, source="a.mp4"), blend="multiply", mask="ellipse", mask_turned=True, key=(0.1, 0.8, 0.2), curves=(("rgb", ((0.0, 0.1), (1.0, 0.9))),))
    c = c.with_setting("lift_hue", 90.0).with_setting("lift_much", 40.0).with_data(only=(0.5, 0.1, 0.1))
    w = panel(c)
    for part, words in ((w.wheels["lift"], "no colour"), (w.curve, "a straight line"), (w.blend, "Normal"), (w.mask, "No mask"), (w.turned, "off"),
                        (w.key_colour, "no green screen"), (w.only_colour, "every colour")):
        a = first(right(part, asked))
        assert a.text() == f"Reset to {words}" and a.isEnabled(), words
        a.trigger()
        assert not first(right(part, asked)).isEnabled(), words
    n = w.now
    assert (n.value("lift_much", 5), n.curves, n.blend, n.mask, n.mask_turned, n.key, n.get("only")) == (0.0, (), "normal", "", False, None, None)


@pytest.mark.parametrize("look", list(titles.LOOKS))
def test_a_title_goes_back_to_the_look_it_was_added_with(app, asked, look):  # noqa: F811
    was = titles.LOOKS[look]
    w = panel(seq.Clip(0, 50, kind=seq.TITLE).with_data(title=titles.to_note(was)))
    k = next(k for k, i in enumerate(was) if "text" in i)
    w.size_box.setValue(200)
    w.outline.setValue(9)
    w.ink.picked.emit([1.0, 0.0, 0.0])
    w.align.setCurrentIndex(2)
    w.align.activated.emit(2)
    for part in (w.size_box, w.outline, w.ink, w.align):
        first(right(part, asked)).trigger()
    now = titles.from_note(w.now.get("title"))[k]
    for key in ("size", "align", "colour"):
        assert now["text"][key] == was[k]["text"][key], key
    assert now.get("outline", 0.0) == was[k].get("outline", 0.0)


def test_the_right_button_no_longer_moves_what_it_opens_a_menu_for(app):  # noqa: F811
    wheel, curve = Wheel("Dark"), CurveEdit()
    for w, now in ((wheel, lambda: (wheel.hue, wheel.much)), (curve, lambda: list(curve.points))):
        w.resize(200, 200)
        was = now()
        for button, moves in ((Qt.RightButton, False), (Qt.LeftButton, True)):  # the left one is the control
            at = QPointF(60, 40)
            QApplication.sendEvent(w, QMouseEvent(QMouseEvent.MouseButtonPress, at, w.mapToGlobal(at), button, button, Qt.NoModifier))
            assert (now() != was) is moves, (type(w).__name__, button)


def test_the_export_settings_go_back_to_the_preset_they_began_with(app, asked):  # noqa: F811
    from latheport.photo.panels import AskGrid
    from latheport.video import export as ex
    from latheport.video import exportbox as eb
    host = QWidget()
    s = replace(seq.new_sequence("s", 1920, 1080, 30), id="s")
    box = eb.ExportBox(AskGrid(host), s, None, lambda _ok: None)
    i = next(k for k, p in enumerate(ex.PRESETS) if p.name == "Small to send (720p H.264)")
    box.which.setCurrentIndex(i)
    box.which.activated.emit(i)
    box.size.setEditText("500")
    box.rate.setEditText("12.5")
    box.quality.setValue(90)
    box.kbit.setValue(256)
    assert first(right(box.size, asked)).text().startswith("Reset to 720p") and first(right(box.quality, asked)).text() == "Reset to 40 of 100"
    for w in (box.size, box.rate, box.quality, box.kbit):
        assert first(right(w, asked)).isEnabled()
        first(right(w, asked)).trigger()
    assert replace(box.preset(), name="") == replace(ex.PRESETS[i], name="")
    box.video.setCurrentIndex(box.video.findData("vvc"))
    box.video.activated.emit(0)
    assert first(right(box.depth, asked)).text() == "Reset to 10 bits"
    assert first(right(box.video, asked)).text() == "Reset to H.264"
    host.deleteLater()


# ---------------------------------------------------------------- the photo editor

@pytest.fixture
def photo(app):  # noqa: F811
    from latheport.photo.window import PhotoWindow
    w = PhotoWindow()
    w.show()
    w.new(80, 60)
    yield w
    w.dirty = False
    w.close()


def test_every_tools_options_go_back_to_the_tools_own(photo, asked):
    n = 0
    for tool in photo.tools.values():
        photo.options.show_tool(tool)
        for o in tool.options:
            part = photo.options.parts[o.key]
            w = part if isinstance(part, (Slide, QCheckBox)) else part.box
            if isinstance(part, Slide):
                w.box.setValue(o.high if o.default != o.high else o.low)
            elif isinstance(w, QCheckBox):
                w.setChecked(not o.default)
            elif w.count() > 1:
                k = (w.currentIndex() + 1) % w.count() or 1
                w.setCurrentIndex(k)
                w.activated.emit(k)
                w.textActivated.emit(w.itemText(k))
            else:
                continue
            assert tool.v[o.key] != o.default, (tool.name, o.key)
        photo.options.show_tool(tool)  # shown anew with the changed values: the default is still the tool's
        for o in tool.options:
            part = photo.options.parts[o.key]
            a = first(right(part, asked))
            a.trigger()
            assert tool.v[o.key] == pytest.approx(o.default) if isinstance(o.default, float) else tool.v[o.key] == o.default, (tool.name, o.key)
            n += 1
    assert n >= 40


def test_every_setting_of_every_adjustment_style_and_filter_goes_back(photo, asked):
    def there():
        return without(photo.settings) if hasattr(photo, "settings") else without(photo)
    ground = photo.layer
    for kind in adjust.KINDS:
        photo.layer = ground
        photo.add_adjustment(kind)
        photo.settings.refresh()
        assert photo.settings.parts or kind == "invert", kind
        assert not there(), (kind, there())
    for kind in drawn.TITLES:
        photo.layer = ground
        photo.add_style(kind)
        photo.settings.refresh()
        assert not there(), (kind, there())
    assert effects.FILTERS


def test_an_adjustment_goes_back_and_undo_brings_it_again(photo, asked):
    photo.add_adjustment("vibrance")
    photo.settings.refresh()
    s = photo.settings.parts["saturation"]

    def now():
        from latheport.photo.document import note_of
        return note_of(photo.picture.layer(photo.layer))["adjust"][1].get("saturation", 0)
    s.box.setValue(35)
    assert now() == 35
    a = first(right(s, asked))
    assert a.text().startswith("Reset to 0")
    a.trigger()
    assert now() == 0
    photo.undo()
    assert now() == 35


# ---------------------------------------------------------------- the sound editors

def test_every_effects_settings_go_back_to_a_new_ones(app, asked):  # noqa: F811
    for kind in CONTROLS:
        card = Card(kind(), 48000)
        assert not without(card, (card.on,)), kind
        new = card.setting()
        for w in card.fields.values():
            w.setChecked(not w.isChecked()) if isinstance(w, QCheckBox) else w.setValue(w.maximum() if w.value() != w.maximum() else w.minimum())
        for freq, gain in card.bands:
            freq.setValue(333)
            gain.setValue(7)
        for s in card.sliders:
            s.setValue(50)
        assert card.setting() != new, kind
        for w in (*card.fields.values(), *(x for b in card.bands for x in b), *card.sliders):
            first(right(w, asked)).trigger()
        assert card.setting() == new, kind


def test_an_effect_is_put_back_whole_from_its_own_menu(app):  # noqa: F811
    from latheport.sound.rackpanel import RackPanel
    p = RackPanel()
    card = p.card(fx.Compress)
    card.on.setChecked(True)
    card.fields["ratio"].setValue(9)
    heard = []
    p.changed.connect(heard.append)
    a = next(a for a in p.card_menu(card).actions() if a.text() == "Reset its settings")
    assert a.isEnabled()
    a.trigger()
    assert card.setting() == replace(fx.Compress(), on=True) and len(heard) == 1  # still on, one change
    assert not next(a for a in p.card_menu(card).actions() if a.text() == "Reset its settings").isEnabled()


def test_a_tracks_volume_and_pan_go_back_in_one_step(app, asked):  # noqa: F811
    w = editors()["mix"]()
    w.ask_close = lambda: "discard"
    w.show()
    try:
        w.session.add_track() if hasattr(w.session, "add_track") else None
        w.edited()
        strip = next(s for s in w.findChildren(QWidget) if type(s).__name__ == "Strip" and s.kind == "track")

        def track():
            return w.session.state.track(strip.sid)
        strip.volume.setValue(-120)
        strip.pan.setValue(40)
        assert (track().volume_db, track().pan) == (-12.0, 0.4)
        a = first(right(strip.volume, asked))
        assert a.text() == "Reset to 0 dB"
        a.trigger()
        a = first(right(strip.pan, asked))
        assert a.text() == "Reset to the middle"
        a.trigger()
        assert (track().volume_db, track().pan) == (0.0, 0.0)
        w.undo()
        assert (track().volume_db, track().pan) == (0.0, 0.4)
    finally:
        w.close()


# ---------------------------------------------------------------- settings

def test_settings_go_back_to_what_a_new_latheport_has(app, asked):  # noqa: F811
    from latheport.quickplay import VISUAL_DEFAULT, VISUAL_KEY
    w = gui.Window()
    w.show()
    s = w.show_settings()
    settle(app)
    fresh = {name: getattr(s, name).currentData() for name in ("visual", "md_layout", "copy_choice", "zoom", "subs_code_page")}
    for name in fresh:
        box = getattr(s, name)
        box.setCurrentIndex((box.currentIndex() + 1) % box.count())
    s.subs_auto.setChecked(False)
    s.dim.setValue(30)
    for name in fresh:
        first(right(getattr(s, name), asked)).trigger()
    first(right(s.subs_auto, asked)).trigger()
    first(right(s.dim, asked)).trigger()
    assert {name: getattr(s, name).currentData() for name in fresh} == fresh
    assert s.subs_auto.isChecked() and s.dim.value() == 0
    assert w.settings.value(VISUAL_KEY) == VISUAL_DEFAULT


def test_the_players_volume_and_speed_go_back(app, tmp_path):  # noqa: F811
    from tests.test_player import Samples, close_player, open_player, pump
    p, session = open_player(app, Samples(tmp_path / "samples")("mp4"), QSettings(str(tmp_path / "p.ini"), QSettings.IniFormat))
    try:
        assert pump(app, lambda: p.duration > 0)
        p.set_volume(0.3)
        p.set_speed(1.5)
        for w, words, now in ((p.bar.volume, "100%", lambda: session.volume), (p.bar.speed, "normal speed", lambda: p.speed)):
            right(w, [])
            m = p._menus[-1]  # its own menu, not the player's big one
            assert first(m).text() == f"Reset to {words}" and first(m).isEnabled() and len(m.actions()) == 1
            assert now() != 1.0
            first(m).trigger()
            m.close()
            assert now() == pytest.approx(1.0)
    finally:
        close_player(app, p, session)


def test_the_markdown_and_3d_windows_can_be_put_back(app, tmp_path):  # noqa: F811
    from meshport import Animation, Channel, Node, Scene

    from latheport import mdwindow, viewer
    from tests.test_viewer import cube, np
    (tmp_path / "a.md").write_text("# Words\n", encoding="utf-8")
    m = mdwindow.MarkdownWindow(tmp_path / "a.md", settings=QSettings(str(tmp_path / "m.ini"), QSettings.IniFormat), layout="side")
    m.ask_close = lambda: "discard"
    a = Node("a", mesh=cube())
    v = viewer.ViewerWindow({"bg": "#202020"}, Path("a.glb"), "glb", viewer.flatten(Scene([a], [Animation("A", [Channel(
        a, "translation", np.array([0.0, 1.0]), np.array([[0, 0, 0], [1, 0, 0.0]]))])])))
    try:
        assert m.findChildren(QCheckBox) and not without(m), without(m)
        assert not without(v, (v.timeline,)), without(v, (v.timeline,))  # where it is in time: not a value
    finally:
        m.close()
        v.close()


def test_a_menu_goes_away_after_it_is_used(app):  # noqa: F811
    s = QSlider(Qt.Horizontal)
    s.setValue(5)
    r = resets.on(s, 0)
    s.show()
    for _ in range(3):
        r.ask(s.mapToGlobal(QPoint(2, 2)))
        settle(app)
        m = QApplication.activePopupWidget()
        assert m is not None and m.actions()[0].text() == "Reset to 0"
        m.close()
        settle(app)
        QApplication.sendPostedEvents(None, 52)  # DeferredDelete
    from PySide6.QtWidgets import QMenu
    assert len(s.findChildren(QMenu)) == 0
