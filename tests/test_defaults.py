"""Latheport as a default app (defaults.py): written into a scratch registry root, read back, taken out, and the
root compared key by key with how it was before. The checkers get controls that must fail."""

import subprocess
import sys

import pytest

from latheport import cli, defaults, quickplay

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")

TEST_ROOT = r"Software\Latheport-test\defaults"


@pytest.fixture
def root(monkeypatch):
    import winreg
    monkeypatch.setattr(defaults, "ROOT", TEST_ROOT)
    subprocess.run(["reg", "delete", rf"HKCU\{TEST_ROOT}", "/f"], capture_output=True, check=False)
    classes = rf"{TEST_ROOT}\Classes"
    # what other programs left: an empty OpenWithProgids (this PC has four), another player's name on .mp4, and
    # an extension key with a value of its own; none of it may change
    for key in (rf"{classes}\.webm\OpenWithProgids", rf"{classes}\.mp4\OpenWithProgids", rf"{classes}\.mkv",
                rf"{TEST_ROOT}\RegisteredApplications", rf"{TEST_ROOT}\Latheport\Latheport\player"):
        winreg.CloseKey(winreg.CreateKey(winreg.HKEY_CURRENT_USER, key))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{classes}\.mp4\OpenWithProgids", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "VLC.mp4", 0, winreg.REG_NONE, b"")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{classes}\.mkv", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "VLC.mkv")
        winreg.SetValueEx(k, "Content Type", 0, winreg.REG_SZ, "video/x-matroska")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{TEST_ROOT}\RegisteredApplications", 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "OtherPlayer", 0, winreg.REG_SZ, r"Software\Other\Capabilities")
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{TEST_ROOT}\Latheport\Latheport\player", 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "volume", 0, winreg.REG_SZ, "0.5")  # the player's own settings live beside it
    yield TEST_ROOT
    subprocess.run(["reg", "delete", r"HKCU\Software\Latheport-test", "/f"], capture_output=True, check=False)


def snapshot(key: str) -> dict[str, list]:
    """Every key under `key`, with its values (name, type, data), for comparing before and after."""
    import winreg
    out: dict[str, list] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            subkeys, count, _ = winreg.QueryInfoKey(k)
            out[key] = sorted((n, t, repr(d)) for n, d, t in (winreg.EnumValue(k, i) for i in range(count)))
            names = [winreg.EnumKey(k, i) for i in range(subkeys)]
    except OSError:
        return out
    for n in names:
        out.update(snapshot(rf"{key}\{n}"))
    return out


def differences(a: dict, b: dict) -> list[str]:
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def value(key: str, name: str = ""):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
        return winreg.QueryValueEx(k, name)[0]


def test_covers_what_the_player_plays_and_markdown():
    exts = defaults.extensions()
    players = {e for e, kind in exts.items() if kind in ("Video", "Sound")}
    assert players == quickplay.PLAYABLE and len(players) == 42
    assert {e for e, kind in exts.items() if kind == "Video"} == quickplay.VIDEO
    assert {e for e, kind in exts.items() if kind == "Markdown"} == {"md", "markdown", "mdown", "mkd", "mkdn", "mdwn"}
    assert len(exts) == 48
    assert defaults.progid("md", "Markdown") == "Latheport.Markdown.md"
    assert defaults.type_name("md", "Markdown") == "Markdown document"
    assert defaults.progid("mp4", "Video") == "Latheport.Video.mp4"
    assert defaults.type_name("mkv", "Video") == "Matroska video"
    assert defaults.type_name("flac", "Sound") == "FLAC audio"


def test_the_open_verb_is_the_player_not_convert(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Apps\Latheport\Latheport.exe")
    # gui_entry.py plays a lone video or song from its first line; --convert would open the main window
    assert defaults.command() == r'"C:\Apps\Latheport\Latheport.exe" "%1"'
    assert defaults.icon() == r"C:\Apps\Latheport\Latheport.exe,0"
    assert defaults.command("Markdown") == r'"C:\Apps\Latheport\Latheport.exe" "%1"'  # instance.py sends it on
    monkeypatch.delattr(sys, "frozen")
    assert defaults.command().endswith(' -m latheport play "%1"')
    assert defaults.command("Markdown").endswith(' -m latheport "%1"')  # cli.py: the Markdown window


def test_registers_reads_back_and_removes_without_a_trace(root):
    before = snapshot(root)
    exts = defaults.install()
    assert len(exts) == 48
    assert defaults.problems() == []
    classes = rf"{root}\Classes"
    cmd = defaults.command()
    assert value(rf"{classes}\Latheport.Video.mp4\shell\open\command") == cmd
    assert "--convert" not in cmd
    assert value(rf"{classes}\Latheport.Sound.flac") == "FLAC audio"
    assert value(rf"{classes}\Latheport.Markdown.md\shell\open\command") == defaults.command("Markdown")
    assert value(rf"{classes}\Latheport.Markdown.md\shell\open\command").endswith(' -m latheport "%1"')  # not play
    assert value(rf"{classes}\Latheport.Markdown.md") == "Markdown document"
    assert value(rf"{root}\Latheport\Capabilities\FileAssociations", ".markdown") == "Latheport.Markdown.markdown"
    assert "Latheport.Markdown.md" in defaults._names(rf"{classes}\.md\OpenWithProgids", values=True)
    assert value(rf"{root}\RegisteredApplications", "Latheport") == rf"{root}\Latheport\Capabilities"
    assert value(rf"{root}\Latheport\Capabilities", "ApplicationName") == "Latheport"
    assert value(rf"{root}\Latheport\Capabilities\FileAssociations", ".opus") == "Latheport.Sound.opus"
    assert value(rf"{classes}\Applications\Latheport.exe\SupportedTypes", ".m2ts") == ""
    assert value(rf"{classes}\.mkv") == "VLC.mkv"  # an extension's own default is never written
    assert value(rf"{root}\RegisteredApplications", "OtherPlayer") == r"Software\Other\Capabilities"
    assert set(defaults._names(rf"{classes}\.mp4\OpenWithProgids", values=True)) == {"VLC.mp4", "Latheport.Video.mp4"}
    assert not defaults.outdated()
    assert defaults.leftovers() != []  # control: the leftover check sees a registration

    defaults.remove()
    assert defaults.leftovers() == []
    assert not defaults.installed()
    after = snapshot(root)
    assert differences(before, after) == []  # the empty .webm OpenWithProgids is still there, the .vob key gone
    assert rf"{classes}\.webm\OpenWithProgids" in after and rf"{classes}\.vob" not in after


def test_the_checkers_fail_on_a_missing_progid_or_capabilities(root):
    import winreg
    defaults.install()
    assert defaults.problems() == []
    defaults._delete_tree(rf"{root}\Classes\Latheport.Sound.ogg")
    assert defaults.problems() == ["no ProgID Latheport.Sound.ogg"]
    defaults._delete_tree(rf"{root}\Latheport\Capabilities")
    found = defaults.problems()
    assert "no Capabilities key" in found
    assert any("FileAssociations" in p for p in found)
    defaults.install()  # run again, it repairs
    assert defaults.problems() == []
    before = snapshot(root)
    defaults.remove()
    # control for the leftover check and the comparison: one value written back must show in both
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{root}\Classes\.mp3\OpenWithProgids") as k:
        winreg.SetValueEx(k, "Latheport.Sound.mp3", 0, winreg.REG_NONE, b"")
    assert defaults.leftovers() == [rf"{root}\Classes\.mp3\OpenWithProgids\Latheport.Sound.mp3 (value)"]
    assert differences(before, snapshot(root)) != []


def test_follows_a_moved_app_and_a_shorter_list(root, monkeypatch):
    before = snapshot(root)
    defaults.install()
    defaults.install()  # twice: the keys it made the first time are still its own to take out
    monkeypatch.setattr(defaults, "command", lambda kind="Video": r'"D:\Moved\Latheport.exe" "%1"')
    assert defaults.outdated()
    defaults.install()
    assert not defaults.outdated() and defaults.problems() == []
    assert value(rf"{root}\Classes\Applications\Latheport.exe\shell\open\command") == r'"D:\Moved\Latheport.exe" "%1"'
    fewer = {e: k for e, k in defaults.extensions().items() if e != "vob"}
    monkeypatch.setattr(defaults, "extensions", lambda: fewer)
    assert defaults.outdated()
    defaults.install()
    assert not defaults._exists(rf"{root}\Classes\Latheport.Video.vob")
    assert "Latheport.Video.vob" not in defaults._names(rf"{root}\Classes\.vob\OpenWithProgids", values=True)
    assert defaults.registered_extensions() == sorted(fewer)
    monkeypatch.setattr(defaults, "command", lambda kind="Video": r'"E:\Old\Latheport.exe" "%1"')
    monkeypatch.setattr(defaults, "__version__", "0.9.0")
    assert not defaults.outdated()  # an older copy elsewhere never takes it back...
    monkeypatch.setattr(defaults, "__version__", "99.0.0")
    assert defaults.outdated()  # ...a newer one does
    defaults.remove()
    assert differences(before, snapshot(root)) == []


def test_never_writes_user_choice_or_a_default(root, monkeypatch):
    writes = []
    real_create, real_set = defaults._create, defaults._set
    monkeypatch.setattr(defaults, "_create", lambda key, *a: (writes.append((key, None)), real_create(key, *a)))
    monkeypatch.setattr(defaults, "_set", lambda key, name, *a: (writes.append((key, name)), real_set(key, name, *a)))
    defaults.install()
    assert len(writes) > 48 * 4
    classes = rf"{root}\Classes"
    for key, name in writes:
        assert key.startswith(root + "\\")
        assert "UserChoice" not in key and "FileExts" not in key and "Explorer" not in key
        tail = key[len(classes) + 1:] if key.startswith(classes + "\\") else ""
        if tail.startswith("."):  # an extension's key: only its OpenWithProgids, with our own ProgID's name
            assert tail.endswith(r"\OpenWithProgids"), key
            assert name is None or name.startswith("Latheport."), (key, name)
    # control: the same check would catch a write of the extension's default
    bad = (rf"{classes}\.mp4", "")
    tail = bad[0][len(classes) + 1:]
    assert not tail.endswith(r"\OpenWithProgids")
    defaults.remove()


def test_cli_offers_and_removes(root, capsys):
    assert cli.main(["defaults"]) == 0
    out = capsys.readouterr().out
    assert "48 kinds of files" in out and "Nothing was made the default" in out and "md, markdown" in out
    assert defaults.problems() == []
    assert cli.main(["defaults", "--remove"]) == 0
    assert "no longer offered" in capsys.readouterr().out
    assert defaults.leftovers() == []


def test_menu_offers_latheport_and_opens_windows_page(root, monkeypatch, tmp_path):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtCore")
    from PySide6 import QtCore

    from latheport import gui
    from latheport.qtdraw import app as qt_app
    qt_app()
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    opened = []
    monkeypatch.setattr(defaults, "open_settings", lambda: opened.append(defaults.SETTINGS_URI))
    win = gui.Window()
    try:
        box = win.show_settings()  # the buttons are in Settings now
        box.show()
        assert not box.undefault_btn.isVisible()  # nothing to remove yet
        box.default_btn.click()
        assert defaults.problems() == [] and opened == ["ms-settings:defaultapps?registeredAppUser=Latheport"]
        assert box.undefault_btn.isVisible()
        box.undefault_btn.click()
        assert defaults.leftovers() == []
        assert not box.undefault_btn.isVisible()
        box.close()
    finally:
        win.close()


def test_settings_offer_markdown_and_nothing_is_written_without_a_yes(root, monkeypatch, tmp_path):
    """Markdown is among what Settings offers; opening Settings, or starting Latheport, writes nothing (outdated()
    is False with nothing registered, so the start-up refresh in gui.run leaves it); the click is the yes."""
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6.QtCore")
    from PySide6 import QtCore

    from latheport import gui
    from latheport.qtdraw import app as qt_app
    qt_app()
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    monkeypatch.setattr(defaults, "open_settings", lambda: None)
    before = snapshot(root)
    win = gui.Window()
    try:
        box = win.show_settings()
        box.show()
        box.refresh()
        assert "Markdown" in box.default_note.text() and "Markdown" in box.default_btn.toolTip()
        assert not defaults.installed() and not defaults.outdated()
        assert differences(before, snapshot(root)) == []  # control below: a click does change it
        box.default_btn.click()
        assert differences(before, snapshot(root)) != []
        assert {"md", "markdown", "mdown", "mkd", "mkdn", "mdwn"} <= set(defaults.registered_extensions())
        box.undefault_btn.click()
        assert differences(before, snapshot(root)) == []
        box.close()
    finally:
        win.close()
