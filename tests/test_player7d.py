"""Stage 7d: what a song without a cover shows. The visualizer setting (player/visualizer: bars, levels or off), the
panel that holds reelport's visualizer window or the note, the calls the player makes to reelport for it, and the
menus that change it (the player's right-click menu and the main window's). reelport's own drawing is checked in
reelport's tests and work/m7/stage7d (it needs a window on screen); here the session is a stand-in."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from .test_player import pump
from .test_player7b import FakeSession, rp

pytestmark = pytest.mark.skipif(rp is None, reason="reelport isn't installed")


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


class SongSession(FakeSession):
    """A stand-in session playing a song (sound only), recording the visualizer calls."""

    def media_info(self):
        return {"duration": self._duration, "tracks": [{"kind": "sound", "playable": True}]}


class RefusingSession(SongSession):
    """A reelport that can't draw the visualizer (an older DLL, no graphics device)."""

    def visual_attach(self, *a):
        raise rp.ReelportError(rp.Code.DEVICE, "no graphics device")


def song_player(app, settings, session_cls=SongSession, path="C:/nowhere/plain tune.flac"):
    from latheport import player
    s = session_cls()
    p = player.Player(s, path, settings=settings)
    p.panel.resize(1000, 640)
    p.panel.show()
    app.processEvents()
    return p, s


def calls(s, name):
    return [a for n, a in s.calls if n == name]


def note_at_centre(app, panel) -> bool:
    """Whether the note is drawn: the accent colour at the middle of where the cover goes (the note's stem)."""
    from latheport import theme
    pump(app, lambda: panel.words, 2.0)
    img = panel.grab().toImage()
    side, top, _ = panel.layout_art()
    accent = theme.THEME["accent"].lstrip("#")
    want = tuple(int(accent[i:i + 2], 16) for i in (0, 2, 4))
    cx, cy = int(panel.width() / 2), int(top + side / 2)
    for dx in range(-int(side * 0.18), int(side * 0.18)):
        for dy in range(-int(side * 0.18), int(side * 0.18), 3):
            c = img.pixelColor(cx + dx, cy + dy)
            if max(abs(c.red() - want[0]), abs(c.green() - want[1]), abs(c.blue() - want[2])) <= 24:
                return True
    return False


def test_the_setting_defaults_to_bars_and_takes_only_its_three_values(settings):
    from latheport import player
    assert player.visual_choice(settings) == "bars"
    for v in ("levels", "off", "bars"):
        settings.setValue(player.VISUAL_KEY, v)
        assert player.visual_choice(settings) == v
    # the control: anything else is the default, not taken as given
    settings.setValue(player.VISUAL_KEY, "fireworks")
    assert player.visual_choice(settings) == "bars"


def test_a_song_without_a_cover_shows_the_visualizer_and_off_shows_the_note(app, settings):
    p, _s = song_player(app, settings)
    try:
        assert p.sound_only and p.panel.picture is None
        assert p.panel.visual_shown()
        r = p.panel.visual_rect()
        side, top, _ = p.panel.layout_art()
        assert (r.height(), r.top()) == (round(side), round(top)) and r.width() > side * 1.5, (r, side)
        assert p.panel.visual.geometry() == r
        assert not note_at_centre(app, p.panel)  # the visualizer covers where the note would be
        p.set_visualizer("off")
        assert not p.panel.visual_shown() and settings.value("player/visualizer") == "off"
        assert note_at_centre(app, p.panel)  # the control: the same reading finds the note
        p.set_visualizer("levels")
        assert p.panel.visual_shown() and settings.value("player/visualizer") == "levels"
    finally:
        p.finish()


def test_a_cover_is_shown_whatever_the_setting(app, settings, tmp_path):
    from PySide6.QtGui import QImage
    p, _s = song_player(app, settings)
    try:
        img = QImage(40, 40, QImage.Format_RGB32)
        img.fill(0x336699)
        p.panel.show_song("With a cover", "", img)
        assert not p.panel.visual_shown()
        p.set_visualizer("levels")
        assert not p.panel.visual_shown()
        p.panel.show_song("Without", "", None)
        assert p.panel.visual_shown()
        p.panel.show_error("Can't play", "why")
        assert not p.panel.visual_shown()
    finally:
        p.finish()


def test_the_player_hands_reelport_the_window_the_style_and_the_theme(app, settings):
    from latheport import player, theme
    settings.setValue("player/visualizer", "levels")
    p, s = song_player(app, settings)
    try:
        p.native = True  # as on Windows: reelport draws into the view's own window
        view = p.make_visual(p.panel)
        assert isinstance(view, player.VisualView)
        (hwnd,), = calls(s, "visual_attach")
        assert hwnd == int(view.winId()) and hwnd != 0
        assert calls(s, "visual_style") == [(rp.Visual.LEVELS,)]
        (light, dark, which), = calls(s, "visual_colours")
        assert light.bar == int(theme.LIGHT["accent"][1:], 16) and dark.surface == int(theme.DARK["surface"][1:], 16)
        assert which == (rp.Theme.DARK if theme.is_dark() else rp.Theme.LIGHT)
        p.set_visualizer("bars")
        p.set_visualizer("off")
        assert calls(s, "visual_style")[1:] == [(rp.Visual.BARS,), (rp.Visual.OFF,)]
        # closing: reelport stops drawing before the window can go
        p.finish()
        assert calls(s, "visual_attach")[-1] == (0,)
    finally:
        p.finish()


def test_a_reelport_that_cant_draw_it_leaves_the_note(app, settings):
    p, s = song_player(app, settings, RefusingSession)
    try:
        # as on Windows from the start: the panel asks for the visualizer the first time a coverless song shows
        old, p.panel.visual = p.panel.visual, None
        old.hide()
        old.setParent(None)
        p.native = True
        p.panel.visual_factory = p.make_visual
        p.panel.show_song("Plain", "", None)
        assert calls(s, "visual_attach") == [] and calls(s, "visual_style") == []  # it raised at once
        assert p.panel.visual_factory is None and p.panel.visual is None
        assert not p.panel.visual_shown() and note_at_centre(app, p.panel)
    finally:
        p.finish()


def test_the_right_click_menu_picks_the_visualizer(app, settings):
    p, _s = song_player(app, settings)
    try:
        m = p.menu()
        sub = [a.menu() for a in m.actions() if a.menu() and a.text().startswith("Visualizer")]
        assert len(sub) == 1
        items = {a.text(): a for a in sub[0].actions()}
        assert list(items) == ["Bars (the spectrum)", "Levels (a meter a channel)", "Off (a music note)"]
        assert items["Bars (the spectrum)"].isChecked() and not items["Off (a music note)"].isChecked()
        items["Levels (a meter a channel)"].trigger()
        assert p.visual_name == "levels" and settings.value("player/visualizer") == "levels"
        assert p.bar.notice_text == "Visualizer: levels"
        m2 = p.menu()  # kept: Qt deletes a menu's actions with it
        again = next(a.menu() for a in m2.actions() if a.menu() and a.text().startswith("Visualizer"))
        assert [a.text() for a in again.actions() if a.isChecked()] == ["Levels (a meter a channel)"]
    finally:
        p.finish()


def test_the_settings_window_sets_what_the_next_player_shows(app, tmp_path, monkeypatch):
    from latheport import gui, player
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    win = gui.Window()
    try:
        box = win.show_settings()  # the main window's menu had it; Settings has it now
        assert box.visual.currentData() == "bars"
        assert [box.visual.itemData(i) for i in range(box.visual.count())] == ["bars", "levels", "off"]
        box.visual.setCurrentIndex(box.visual.findData("off"))
        assert settings.value("player/visualizer") == "off"
        box.close()
        assert win.show_settings().visual.currentData() == "off"
        p = player.Player(SongSession(), "C:/nowhere/tune.flac", settings=settings)
        try:
            assert p.visual_name == "off" and not p.panel.visual_shown()
        finally:
            p.finish()
    finally:
        win.close()
