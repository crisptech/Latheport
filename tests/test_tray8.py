"""The notification area (tray.py on puretech-tray), the Settings window (settings.py), Start with Windows
(startup.py), the recent list (recent.py) and the player's channel for the tray's controls (instance.ask).

Nothing here touches the user's settings, Run key or Start menu: settings are a temp INI file, Start with Windows
writes under a key of its own (HKCU\\Software\\Latheport-test-run-<random>, removed after), and the right-click
menu, Start menu and Default apps switches are replaced by recorders. No real tray icon is added either: tests
that need one get a stand-in for puretech-tray's Tray."""

import json
import os
import threading
import time
import uuid
import winreg
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtCore = pytest.importorskip("PySide6.QtCore")
from puretech_tray import Menu
from puretech_tray.menu import resolve
from PySide6.QtWidgets import QMessageBox

from latheport import instance, recent, startup, tray

# ---------------------------------------------------------------- helpers


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


def pump(app, until, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.005)
    app.processEvents()
    return bool(until())


@pytest.fixture
def run_key():
    """A Run key of the tests' own, beside the app's (HKCU\\Software\\Latheport-test-run-...); gone again afterwards."""
    key = rf"Software\Latheport-test-run-{uuid.uuid4().hex[:8]}"
    yield key
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)  # only the tests' own key
    except FileNotFoundError:
        pass
    with pytest.raises(FileNotFoundError):
        winreg.OpenKey(winreg.HKEY_CURRENT_USER, key)


class FakeTray:
    """puretech-tray's Tray, minus the icon: records what Latheport asks of it."""

    def __init__(self, *args, **kwargs):
        self.kwargs = kwargs
        self.running = False
        self.notified = []
        self.tooltips = []

    def start(self):
        self.running = True
        return self

    def stop(self):
        self.running = False

    def update(self, icon=None, tooltip=None):
        self.tooltips.append(tooltip)

    def notify(self, title, text="", actions=(), on_click=None):
        self.notified.append((title, text, list(actions), on_click))
        return "toast"


@pytest.fixture
def window(app, tmp_path, monkeypatch, run_key):
    from latheport import gui
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    monkeypatch.setattr(gui, "tray_available", lambda: True)
    import puretech_tray
    monkeypatch.setattr(puretech_tray, "Tray", FakeTray)  # TrayIcon.show() makes a FakeTray, never an icon
    switched = {"context": False, "start": False, "default": False}
    monkeypatch.setattr(gui, "context_menu_installed", lambda: switched["context"])
    monkeypatch.setattr(gui, "start_menu_installed", lambda: switched["start"])
    monkeypatch.setattr(gui, "install_context_menu", lambda: switched.update(context=True))
    monkeypatch.setattr(gui, "remove_context_menu", lambda: switched.update(context=False))
    monkeypatch.setattr(gui, "install_start_menu", lambda: switched.update(start=True))
    monkeypatch.setattr(gui, "remove_start_menu", lambda: switched.update(start=False))
    from latheport import defaults
    monkeypatch.setattr(defaults, "installed", lambda: switched["default"])
    monkeypatch.setattr(defaults, "outdated", lambda: False)
    monkeypatch.setattr(defaults, "problems", list)
    monkeypatch.setattr(defaults, "install", lambda: switched.update(default=True))
    monkeypatch.setattr(defaults, "remove", lambda: switched.update(default=False))
    monkeypatch.setattr(defaults, "open_settings", lambda: None)
    win = gui.Window()
    win.run_key = run_key
    win.switched = switched
    win.app = app
    yield win
    win.quitting = True
    win.close()
    win.tray.hide()
    app.processEvents()


class FakeApp:
    """What items() asks of the tray, without a window."""

    def __init__(self, files=(), watching=0):
        self.files, self.n, self.done = list(files), watching, []

    def recent(self):
        return self.files

    def watching(self):
        return self.n

    def player(self, command):
        self.done.append(("player", command))

    def __getattr__(self, name):  # every other action records its name
        return lambda *a: self.done.append(name)


def shown(app_, playing=None):
    """The menu as Windows would show it: (text, enabled) of each top-level entry, separators as '-'."""
    return [("-" if e.separator else e.text) for e in resolve(Menu(*tray.items(app_, playing)))]


PLAYING = {"pid": 1, "file": r"C:\v\film.mkv", "title": "Film", "playing": True, "paused": False,
           "has_next": True, "has_prev": False}

# ---------------------------------------------------------------- the menu model


def test_the_menu_with_nothing_playing_and_nothing_recent():
    assert shown(FakeApp()) == ["Open Latheport", "Open file…", "-", "Pick a colour", "Watch folders…", "Disk space…",
                                "Open editors", "Settings…", "Check for updates", "About Latheport", "-", "Quit Latheport"]


def test_features_of_later_milestones_are_hidden(monkeypatch):
    """Open web address (network streams) and Open disc (discs) are in the menu, hidden until they exist: the
    control shows them once switched on. Pick a colour is there since M9 (test_picker9)."""
    base = shown(FakeApp())
    assert not {"Open web address…", "Open disc…"} & set(base)
    for flag, text in (("WEB_ADDRESS", "Open web address…"), ("DISC", "Open disc…")):
        monkeypatch.setattr(tray, flag, True)
        assert text in shown(FakeApp())
        monkeypatch.setattr(tray, flag, False)


def test_recent_files_are_a_submenu_only_when_there_are_some(tmp_path):
    a, b = tmp_path / "a & b.mp4", tmp_path / "notes.pdf"
    entries = resolve(Menu(*tray.items(FakeApp(files=[a, b]), None)))
    rec = next(e for e in entries if e.text == "Recent")
    assert [c.text for c in rec.children if not c.separator] == ["a && b.mp4", "notes.pdf", "Clear the list"]
    app_ = FakeApp(files=[a, b])
    pick = next(e for e in resolve(Menu(*tray.items(app_, None))) if e.text == "Recent").children[1]
    pick.item.action()
    assert app_.done == ["open_recent"]
    assert "Recent" not in shown(FakeApp(files=[]))


def test_playback_controls_only_while_something_plays():
    assert not {"Pause", "Play", "Next", "Previous", "Stop", "Show the player"} & set(shown(FakeApp()))
    menu = shown(FakeApp(), PLAYING)
    at = menu.index("Playing: Film")
    assert menu[at - 1] == "-" and menu[at + 1:at + 5] == ["Pause", "Next", "Show the player", "Stop"]
    assert "Previous" not in menu  # the first file of the list
    paused = shown(FakeApp(), {**PLAYING, "playing": False, "paused": True, "has_next": False, "has_prev": True})
    assert "Play" in paused and "Pause" not in paused and "Previous" in paused and "Next" not in paused
    title = next(e for e in resolve(Menu(*tray.items(FakeApp(), PLAYING))) if e.text == "Playing: Film")
    assert not title.enabled


def test_playback_items_send_their_command_to_the_player():
    app_ = FakeApp()
    entries = {e.text: e for e in resolve(Menu(*tray.items(app_, PLAYING)))}
    for text in ("Pause", "Next", "Show the player", "Stop"):
        entries[text].item.action()
    assert app_.done == [("player", "toggle"), ("player", "next"), ("player", "show"), ("player", "close")]


def test_watch_folders_says_how_many_are_watched():
    assert "Watch folders… (2 watched)" in shown(FakeApp(watching=2))


def test_open_latheport_is_the_default_item():
    entries = resolve(Menu(*tray.items(FakeApp(), None)))
    assert [e.text for e in entries if e.default] == ["Open Latheport"]


def test_menu_text_doubles_ampersands_and_cuts_long_names_in_the_middle():
    assert tray.menu_text("Tom & Jerry.mkv") == "Tom && Jerry.mkv"
    long = "a" * 50 + "-episode-12.mkv"
    cut = tray.menu_text(long, 30)
    assert len(cut) == 30 and cut.endswith("12.mkv") and "…" in cut


def test_a_player_status_line_is_read_and_anything_else_is_nothing():
    assert tray.parse_status(json.dumps(PLAYING))["title"] == "Film"
    for bad in (None, "", "no", "[1, 2]", json.dumps({"file": ""})):
        assert tray.parse_status(bad) is None


# ---------------------------------------------------------------- the player's channel (instance.ask)


def test_ask_gets_the_players_answer_from_another_processs_thread(app):
    """The tray asks from puretech-tray's own thread (no event loop there) in Latheport's main process; the
    player answers in its own process. With no player open, ask() says None at once."""
    import subprocess
    import sys
    name = f"Latheport-test-{uuid.uuid4().hex[:8]}"
    heard = []
    server = instance.player_server(lambda cmd: heard.append(cmd) or json.dumps({"echo": cmd}), name)
    assert server is not None
    code = ("import json, threading\nfrom latheport import instance\ngot = []\n"
            f"t = threading.Thread(target=lambda: got.extend(instance.ask(c, {name!r}, 3000) for c in ('status', 'toggle')))\n"
            "t.start(); t.join(); print(json.dumps(got))\n")
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                             cwd=str(Path(__file__).resolve().parents[1]))
    assert pump(app, lambda: child.poll() is not None, 30)
    out, _ = child.communicate(timeout=5)
    got = json.loads(out.strip().splitlines()[-1])
    assert [json.loads(g) for g in got] == [{"echo": "status"}, {"echo": "toggle"}]
    assert heard == ["status", "toggle"]
    server.close()
    t0 = time.perf_counter()
    assert instance.ask("status", name, 250) is None
    assert time.perf_counter() - t0 < 0.5
    assert instance.player_server(lambda c: "", name) is not None  # the name is free again


# ---------------------------------------------------------------- recent files


def test_recent_keeps_ten_newest_first_without_repeats_and_skips_gone_files(tmp_path):
    s = QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat)
    files = []
    for i in range(12):
        f = tmp_path / f"f{i}.mp4"
        f.write_bytes(b"x")
        files.append(f)
        recent.add(s, f)
    recent.add(s, files[3])
    got = recent.items(s)
    assert got[0] == files[3] and len(got) == recent.KEEP and got.count(files[3]) == 1
    assert got[1] == files[11] and files[0] not in got
    files[11].unlink()  # gone: left out, nothing else touched
    assert files[11] not in recent.items(s) and len(recent.items(s)) == recent.KEEP - 1
    recent.clear(s)
    assert recent.items(s) == []


def test_files_opened_in_the_window_are_recent(window, tmp_path):
    f = tmp_path / "pic.png"
    from PIL import Image
    Image.new("RGB", (8, 8)).save(f)
    window.set_files([f])
    assert recent.items(window.settings) == [f]


# ---------------------------------------------------------------- Start with Windows (startup.py)


def test_start_with_windows_writes_reads_and_removes_its_run_value(run_key):
    assert not startup.enabled(run_key) and startup.current(run_key) is None
    startup.enable(run_key)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key) as k:
        value, kind = winreg.QueryValueEx(k, startup.VALUE)
        names = [winreg.EnumValue(k, i)[0] for i in range(winreg.QueryInfoKey(k)[1])]
    assert kind == winreg.REG_SZ and value == startup.command() and names == ["Latheport"]
    assert value.endswith(" --tray") and startup.enabled(run_key)
    startup.disable(run_key)
    assert not startup.enabled(run_key)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key) as k:  # the key stays (Windows' own Run key does)
        assert winreg.QueryInfoKey(k)[1] == 0
    startup.disable(run_key)  # twice is no error


def test_start_with_windows_leaves_other_programs_values_alone(run_key):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, run_key) as k:
        winreg.SetValueEx(k, "SomeoneElse", 0, winreg.REG_SZ, r'"C:\Other\other.exe" /min')
    startup.enable(run_key)
    startup.disable(run_key)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
        assert winreg.QueryValueEx(k, "SomeoneElse")[0] == r'"C:\Other\other.exe" /min'
        winreg.DeleteValue(k, "SomeoneElse")


def test_the_run_command_starts_the_tray(monkeypatch, tmp_path):
    import sys
    exe = tmp_path / "Latheport.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    assert startup.command() == f'"{exe}" --tray'
    assert startup.program(startup.command()) == str(exe)
    assert startup.program(r"C:\a\b.exe --x") == r"C:\a\b.exe"


def test_a_moved_copy_takes_the_value_only_when_the_old_one_is_gone(monkeypatch, tmp_path, run_key):
    import sys
    old, new = tmp_path / "old" / "Latheport.exe", tmp_path / "new" / "Latheport.exe"
    for exe in (old, new):
        exe.parent.mkdir()
        exe.write_bytes(b"MZ")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, run_key) as k:
        winreg.SetValueEx(k, startup.VALUE, 0, winreg.REG_SZ, f'"{old}" --tray')
    monkeypatch.setattr(sys, "executable", str(new))
    assert not startup.follow(run_key) and startup.current(run_key) == f'"{old}" --tray'  # still there: kept
    old.unlink()
    assert startup.follow(run_key) and startup.current(run_key) == f'"{new}" --tray'
    assert not startup.follow(run_key)  # already here
    startup.disable(run_key)


def test_tray_mode_is_a_marker_of_its_own():
    assert instance.MODES["--tray"] == "tray"
    assert instance.parse_message("--tray") == ([], "tray")


# ---------------------------------------------------------------- the Settings window


def test_each_setting_is_saved_and_read_back(window, run_key):
    from latheport import settings as S
    d = window.show_settings()
    assert not d.keep.isChecked() and not d.autostart.isChecked() and d.updates.isChecked()
    assert d.visual.currentData() == "bars" and not d.context.isChecked() and not d.start_menu.isChecked()

    d.keep.setChecked(True)
    d.visual.setCurrentIndex(d.visual.findData("levels"))
    d.updates.setChecked(False)
    d.context.setChecked(True)
    d.start_menu.setChecked(True)
    d.close()
    s = window.settings
    assert s.value(S.KEEP_KEY) == "true" and s.value("player/visualizer") == "levels" and s.value("update/check") == "false"
    assert window.switched["context"] and window.switched["start"]
    assert window.tray.visible  # keeping it there shows the icon now

    again = window.show_settings()  # a new window reads it all back
    assert again.keep.isChecked() and again.visual.currentData() == "levels" and not again.updates.isChecked()
    assert again.context.isChecked() and again.start_menu.isChecked()
    again.context.setChecked(False)
    again.start_menu.setChecked(False)
    assert not window.switched["context"] and not window.switched["start"]
    again.close()


def test_the_subtitle_settings_are_saved_and_read_back(window, run_key):
    from latheport import subtitles
    d = window.show_settings()
    assert d.subs_auto.isChecked() and d.subs_code_page.currentData() == 0  # on, and guessed, unless changed
    d.subs_auto.setChecked(False)
    d.subs_code_page.setCurrentIndex(d.subs_code_page.findData(1253))
    d.close()
    assert str(window.settings.value(subtitles.AUTO_KEY)) == "0"
    assert int(window.settings.value(subtitles.CODE_PAGE_KEY)) == 1253
    again = window.show_settings()
    assert not again.subs_auto.isChecked() and again.subs_code_page.currentText() == "Greek (Windows-1253)"
    again.close()


def test_start_with_windows_from_settings_writes_the_test_key_and_keeps_the_tray(window, run_key):
    d = window.show_settings()
    d.autostart.setChecked(True)
    assert startup.current(run_key) == startup.command()
    assert d.keep.isChecked() and window.settings.value("tray/keep") == "true"  # starting there means keeping it
    d.keep.setChecked(False)  # not kept: nothing would start it there, so Start with Windows goes too
    assert startup.current(run_key) is None and not d.autostart.isChecked()
    d.close()
    assert window.show_settings().autostart.isChecked() is False


@pytest.mark.parametrize("child", ["settings", "close question"])
def test_a_closed_window_whose_settings_were_opened_is_freed(app, tmp_path, monkeypatch, child):
    """Settings and the first-close question are the window's children, so Qt keeps them; were they to hold the
    window, a closed window would never be freed, and Python would free it at exit, after Qt: a crash (test_gui's
    test_a_closed_window_is_freed). This window itself is watched, whatever other tests left behind."""
    import gc
    import weakref

    from latheport import gui
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    win = gui.Window()
    box = win.show_settings() if child == "settings" else win.ask_keep_question()
    box.close()
    win.close()
    app.processEvents()
    gone = weakref.ref(win)
    del win, box
    gc.collect()
    assert gone() is None


def test_the_default_player_buttons_follow_what_windows_has(window):
    d = window.show_settings()
    d.show()
    assert not d.undefault_btn.isVisible()
    d.default_btn.click()
    assert window.switched["default"] and d.undefault_btn.isVisible()
    d.undefault_btn.click()
    assert not window.switched["default"] and not d.undefault_btn.isVisible()
    d.close()


def test_settings_opened_twice_is_one_window(window):
    a = window.show_settings()
    assert window.show_settings() is a
    a.close()


def test_the_menu_button_has_settings_and_no_switches(window):
    from PySide6.QtWidgets import QToolButton
    btn = next(b for b in window.findChildren(QToolButton) if b.menu() is not None)
    texts = [a.text() for a in btn.menu().actions() if a.text()]
    assert texts == ["Photo editor…", "Video editor…", "Sound editor…", "Multitrack…", "Open disc…", "Open camera…", "Watch folders…",
                     "Disk space…", "Pick a colour…", "Settings…", "Engines…", "Help and chat on Discord", "About Latheport"]


@pytest.mark.parametrize("dark", [False, True])
def test_settings_use_the_themes_colours(window, dark, monkeypatch):
    """Light and dark: the window's background, text and a ticked box are the palette's (the screenshots in
    work\\m8\\shots are looked at too)."""
    from latheport import theme
    monkeypatch.setattr(theme, "is_dark", lambda: dark)
    theme.apply_theme(window.app)
    d = window.show_settings()
    d.keep.setChecked(True)
    d.resize(560, 10)
    d.show()
    pump(window.app, lambda: d.isVisible())
    img = d.grab().toImage()
    pal = theme.DARK if dark else theme.LIGHT
    bg = img.pixelColor(d.width() // 2, d.height() - 4).name()
    assert bg == pal["bg"], (bg, pal["bg"])
    at = d.keep.mapTo(d, QtCore.QPoint(0, 0))
    box = [img.pixelColor(at.x() + x, at.y() + y).name() for x in range(20) for y in range(d.keep.height())]
    assert box.count(pal["accent"]) >= 40  # the ticked box is filled with the accent
    d.close()
    monkeypatch.undo()
    theme.apply_theme(window.app)


# ---------------------------------------------------------------- closing: the question, the tray, quitting


def test_the_first_close_asks_and_keep_hides_to_the_tray(window):
    window.ask_keep = True
    window.show()
    window.close()
    box = window.keep_box
    assert box.isVisible() and window.isVisible() and "notification area" in box.text()
    box.button(QMessageBox.Yes).click()
    assert window.settings.value("tray/keep") == "true"
    assert not window.isVisible() and window.tray.visible
    window.close()  # kept: no question again, the window just hides
    assert not window.keep_box.isVisible() or window.keep_box is box
    window.from_tray()
    assert window.isVisible()


def test_the_first_close_answered_quit_closes_and_is_remembered(window):
    window.ask_keep = True
    window.show()
    window.close()
    window.keep_box.button(QMessageBox.Cancel).click()
    assert window.settings.value("tray/keep") == "false" and not window.isVisible() and not window.tray.visible


def test_closing_the_question_with_its_x_closes_nothing_and_asks_again(window):
    window.ask_keep = True
    window.show()
    window.close()
    window.keep_box.reject()  # the X
    assert window.isVisible() and window.settings.value("tray/keep", "") == ""
    window.close()
    assert window.keep_box.isVisible()
    window.keep_box.reject()


def test_without_the_real_app_no_question_is_asked(window):
    window.show()
    window.close()  # tests and `view` mode windows: closing just closes, as before
    assert not window.isVisible() and getattr(window, "keep_box", None) is None


def test_quit_in_the_tray_ends_everything(window, monkeypatch):
    from PySide6.QtWidgets import QApplication
    quit_called = []
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quit_called.append(1)))
    window.settings.setValue("tray/keep", "true")
    window.show()
    window.close()
    assert window.tray.visible and not window.isVisible()
    window.quit_from_tray()
    assert quit_called and not window.tray.visible and window.quitting


def test_one_x_tray_choice_carries_over(app, tmp_path, monkeypatch):
    from latheport import gui
    s = QtCore.QSettings(str(tmp_path / "old.ini"), QtCore.QSettings.IniFormat)
    s.setValue("watch/tray", "true")
    monkeypatch.setattr(gui, "QSettings", lambda *a: s)
    win = gui.Window()
    assert s.value("tray/keep") == "true" and s.value("watch/tray") is None
    win.quitting = True
    win.close()


# ---------------------------------------------------------------- toasts with buttons


def test_a_watched_failure_while_in_the_tray_is_a_toast_whose_buttons_act(window, tmp_path, monkeypatch):
    from latheport import gui
    here = tmp_path / "watched"
    here.mkdir()
    opened = []
    monkeypatch.setattr(tray, "_open_folder", lambda folder: opened.append((folder, threading.current_thread())))
    window.set_watch_list([{"folder": str(here), "target": "pdf"}])
    window.settings.setValue("tray/keep", "true")
    window.show()
    window.close()  # into the notification area
    assert window.tray.visible and not window.isVisible()
    pt = window.tray.tray
    assert pt.kwargs["app_id"] == "Latheport.Latheport" and pt.kwargs["app_shortcut"] is False
    bad = here / "new.png"
    bad.write_bytes(b"not a picture")
    window.job = gui.Job([bad], "pdf", [], out_dir=here / "Converted")
    window.job_done([], ["new.png: the file is damaged"])
    title, text, actions, click = pt.notified[-1]
    assert (title, text) == ("Couldn't convert new.png", "the file is damaged")
    assert [label for label, _ in actions] == ["Show Latheport", "Open the folder"]
    # pressed: puretech-tray runs a button's callable on its own thread; what it does happens on Qt's
    presser = threading.Thread(target=dict(actions)["Open the folder"])
    presser.start()
    presser.join()
    assert pump(window.app, lambda: opened == [(here, threading.main_thread())])
    assert not window.isVisible()
    dict(actions)["Show Latheport"]()
    assert pump(window.app, lambda: window.isVisible())
    window.hide()
    click()  # the body (or the plain notification Windows shows without a shortcut) shows Latheport too
    assert pump(window.app, lambda: window.isVisible())


def test_no_toast_while_the_window_is_open(window, tmp_path):
    from latheport import gui
    window.settings.setValue("tray/keep", "true")
    window.show_tray()
    window.show()
    window.job = gui.Job([tmp_path / "x.png"], "pdf", [], out_dir=tmp_path / "Converted")
    window.job_done([], ["x.png: damaged"])
    assert window.tray.tray.notified == []  # the window's status line says it


def test_the_tray_icon_is_latheports_own_drawing_at_each_size(app):
    icon = tray.load_icon()
    assert icon.size[0] >= 64 and len(icon.tobytes()) == icon.size[0] * icon.size[1] * 4
    for side in (16, 20, 24, 32):
        small = icon.resize((side, side), 4)
        assert small.size == (side, side) and len(small.tobytes()) == side * side * 4
    assert any(b for b in icon.resize((16, 16)).tobytes()[3::4])  # not all transparent


# ---------------------------------------------------------------- opening from the tray


def test_videos_go_to_the_player_and_other_files_to_the_window(window, tmp_path, monkeypatch):
    played = []
    monkeypatch.setattr(instance, "open_in_player", lambda files: played.append(files) or True)
    film, doc = tmp_path / "film.mp4", tmp_path / "doc.txt"
    film.write_bytes(b"x")
    doc.write_text("hello", encoding="utf-8")
    window.open_paths([film])
    assert played == [[str(film)]] and window.files == []
    window.open_paths([film, doc])
    assert played == [[str(film)]] and window.files == [film, doc] and window.isVisible()


def test_tray_actions_run_on_qts_thread(window):
    seen = []
    t = threading.Thread(target=lambda: window.tray.later(lambda: seen.append(threading.current_thread())))
    t.start()
    t.join()
    assert pump(window.app, lambda: seen)
    assert seen == [threading.main_thread()]


# ---------------------------------------------------------------- the player's side of the channel

from .test_player import close_player, needs_reelport, open_player, rp
from .test_player7b import (
    media,  # noqa: F401 - its videos (made by FFmpeg once per module)
)


@needs_reelport
def test_the_player_answers_the_trays_status_and_commands(app, media, tmp_path, monkeypatch):  # noqa: F811
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    p, session = open_player(app, media.coded, settings)
    try:
        p.open_paths([str(media.mkv)], play=False)  # a second file: Next is offered
        assert pump(app, lambda: p.state == rp.State.PLAYING, 8)
        st = json.loads(p.remote("status"))
        assert st["file"] == str(media.coded) and st["playing"] and not st["paused"]
        assert st["has_next"] and not st["has_prev"] and st["pid"] == os.getpid() and st["title"]
        assert p.remote("toggle") == "ok" and pump(app, lambda: p.state == rp.State.PAUSED)
        assert json.loads(p.remote("status"))["paused"]
        assert p.remote("next") == "ok" and pump(app, lambda: p.path == media.mkv, 8)
        after = json.loads(p.remote("status"))
        assert after["has_prev"] and not after["has_next"]  # the last of the list
        assert p.remote("nonsense") == "no"
        assert recent.items(settings)[:2] == [media.mkv, media.coded]  # what played is recent
        served = []
        monkeypatch.setattr(instance, "player_server", lambda handle: served.append(handle) or "server")
        p.serve_remote()
        assert served == [p.remote] and p.remote_server == "server"
        assert p.remote("close") == "ok" and p.done  # Stop: the window closes as its own button closes it
        assert p.remote("toggle") == "no"  # nothing after that
    finally:
        close_player(app, p, session)


def test_making_latheport_the_default_turns_on_the_start_menu_shortcut(window):
    """"Make Latheport the default player" turns the Start menu shortcut on when it's off (the user's call,
    2026-11-24, kept after the real-PC check showed it doesn't decide the Default apps list); removing it from
    Default apps leaves the shortcut to its own switch."""
    s = window.switched
    assert not s["start"] and not s["default"]
    window.choose_default_player()
    assert s["default"] and s["start"]
    window.remove_default_player()
    assert not s["default"] and s["start"]  # the shortcut stays


def test_making_latheport_the_default_leaves_an_existing_shortcut_alone(window, monkeypatch):
    from latheport import gui
    window.switched["start"] = True
    calls = []
    monkeypatch.setattr(gui, "install_start_menu", lambda: calls.append(True))
    window.choose_default_player()
    assert window.switched["default"] and calls == []  # not rewritten when it's there
