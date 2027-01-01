"""The Windows-only spots guarded for macOS and Linux (M22 step 2): each guarded path, run with sys.platform patched
to darwin and to linux, takes its fallback and raises nothing; and every module of the package imports in a fresh
process with the platform patched and winreg, msvcrt and ctypes.windll made unusable."""

import ctypes
import json
import os
import pathlib
import signal
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from unittest import mock

import pytest

from latheport import (
    cancel,
    engines,
    footprint,
    mdfile,
    paths,
    quickplay,
    selfupdate,
    smart,
    uninstall,
)

ROOT = Path(__file__).resolve().parent.parent
OTHERS = ["darwin", "linux"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


# ---------------------------------------------------------------- the data folder

def test_data_folder_per_platform(monkeypatch, home):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert paths.data_dir() == str(home / "Library" / "Application Support" / "Latheport")
    monkeypatch.setattr(sys, "platform", "linux")
    assert paths.data_dir() == str(home / ".local" / "share" / "Latheport")
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "xdg"))
    assert paths.data_dir() == str(home / "xdg" / "Latheport")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(home / "local"))
    assert paths.data_dir() == str(home / "local" / "Latheport")  # Windows unchanged
    monkeypatch.delenv("LOCALAPPDATA")
    assert paths.data_dir() == str(home / "Latheport")


@pytest.mark.parametrize("plat", OTHERS)
def test_drafts_folder_is_in_the_data_folder_not_the_home_folder(monkeypatch, home, plat):
    monkeypatch.setattr(sys, "platform", plat)
    assert mdfile.drafts_dir() == Path(paths.data_dir()) / "drafts"
    assert mdfile.drafts_dir().parent != home / "Latheport"


def test_engines_and_models_use_the_data_folder():
    assert engines.ENGINE_HOME == os.path.join(paths.data_dir(), "engines")
    assert smart.HOME == paths.data_dir()


@pytest.mark.parametrize("plat,name", [("win32", "onnxruntime.dll"), ("darwin", "libonnxruntime.dylib"),
                                       ("linux", "libonnxruntime.so")])
def test_the_onnxruntime_library_name(monkeypatch, plat, name):
    monkeypatch.setattr(sys, "platform", plat)
    assert smart._runtime_library() == name


@pytest.mark.parametrize("plat", OTHERS)
def test_the_runtime_download_says_it_needs_the_package(monkeypatch, plat):
    monkeypatch.setattr(sys, "platform", plat)
    with pytest.raises(smart.ConversionError, match="onnxruntime package"):
        smart.download_runtime()


# ---------------------------------------------------------------- footprint and uninstall

@pytest.mark.parametrize("plat", OTHERS)
def test_footprint_off_windows_has_no_registry_or_start_menu_rows(monkeypatch, home, plat):
    monkeypatch.setattr(sys, "platform", plat)
    roots = footprint.Roots.here()
    assert roots.appdata == home / ".config" and roots.local == Path(paths.data_base())
    left = {e.key for e in uninstall.entries(None)}
    assert "start-menu" not in left and "settings" not in left and "presets" in left
    assert all(e.kind not in ("registry", "registry value") for e in uninstall.entries(None))
    assert footprint.found(roots) == [] or all(t.kind in ("file", "folder") for t in footprint.found(roots))


def test_footprint_on_windows_keeps_every_entry(monkeypatch):
    assert [e for e in footprint.ENTRIES if not e.here] == []
    assert len(uninstall.entries(None)) == len([e for e in footprint.ENTRIES if not e.left])


@pytest.mark.parametrize("plat", OTHERS)
def test_uninstall_is_windows_only(monkeypatch, tmp_path, capsys, plat):
    monkeypatch.setattr(sys, "platform", plat)
    assert uninstall.start_helper(tmp_path, [1]) is None
    assert uninstall.main([]) == 2
    assert "for Windows" in capsys.readouterr().err


@pytest.mark.parametrize("plat", OTHERS)
def test_restart_for_an_update_is_windows_only(monkeypatch, tmp_path, plat):
    monkeypatch.setattr(sys, "platform", plat)
    with mock.patch("subprocess.Popen") as popen, pytest.raises(selfupdate.UpdateError, match="for Windows"):
        selfupdate.restart(tmp_path, "9.9.9")
    popen.assert_not_called()


# ---------------------------------------------------------------- qtdraw

@pytest.mark.parametrize("plat,offscreen", [("linux", True), ("darwin", False)])
def test_qtdraw_goes_offscreen_only_on_a_headless_linux(monkeypatch, plat, offscreen):
    import PySide6.QtWidgets as widgets

    from latheport import qtdraw

    class Fake:
        @staticmethod
        def instance():
            return None

        def __init__(self, args):
            pass

    monkeypatch.setattr(widgets, "QApplication", Fake)
    monkeypatch.setattr(qtdraw, "_APP", [])
    monkeypatch.setattr(sys, "platform", plat)
    for var in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM"):
        monkeypatch.delenv(var, raising=False)
    qtdraw.app()
    assert ("QT_QPA_PLATFORM" in os.environ) is offscreen
    os.environ.pop("QT_QPA_PLATFORM", None)


# ---------------------------------------------------------------- the player's loader

@pytest.mark.parametrize("plat,name", [("win32", "reelport.dll"), ("darwin", "libreelport.dylib"),
                                       ("linux", "libreelport.so")])
def test_the_player_library_name(monkeypatch, plat, name):
    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setattr(sys, "_MEIPASS", "/bundle", raising=False)
    assert os.path.basename(quickplay.dll_path()) == name


@pytest.mark.parametrize("plat", OTHERS)
def test_handover_never_touches_windll_off_windows(monkeypatch, plat):
    class NoWindll:
        def __getattr__(self, name):
            raise AssertionError("windll touched")
    fake = mock.MagicMock()
    fake.rp_handover.return_value = 0
    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setattr(ctypes, "windll", NoWindll(), raising=False)
    monkeypatch.setattr(ctypes, "CDLL", lambda path: fake)
    monkeypatch.setattr(quickplay, "_disc", lambda p: None)
    started = quickplay.start("song.mp3", handover=True)
    assert started is not None and started.handed_over


@pytest.mark.parametrize("plat", OTHERS)
def test_ffmpeg_is_found_by_path_and_in_the_usual_mac_places(monkeypatch, tmp_path, plat):
    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setattr(quickplay.shutil, "which", lambda name: "/somewhere/ffmpeg")
    assert quickplay.find_ffmpeg() == "/somewhere/ffmpeg"
    monkeypatch.setattr(quickplay.shutil, "which", lambda name: None)
    monkeypatch.setattr(os.path, "isfile", lambda p: p.replace("\\", "/") == "/opt/homebrew/bin/ffmpeg")
    assert quickplay.find_ffmpeg().replace("\\", "/") == ("/opt/homebrew/bin/ffmpeg" if plat == "darwin" else "")


# ---------------------------------------------------------------- Cancel ends the process group

@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_cancel_ends_the_group_so_the_children_go_too():
    proc = subprocess.Popen(["sh", "-c", "sleep 60 & wait"], start_new_session=True)
    cancel._kill(proc)
    assert proc.wait(timeout=5) is not None


def test_cancel_off_windows_signals_the_group_with_term_then_kill(monkeypatch):
    calls = []
    proc = mock.MagicMock(pid=4242)
    proc.poll.return_value = None  # never exits
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "getpgid", lambda pid: 4242 if pid == 4242 else 1, raising=False)
    monkeypatch.setattr(os, "killpg", lambda g, sig: calls.append((g, sig)), raising=False)
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)  # Windows has none
    cancel._kill_group(proc, grace=0.1)
    assert [c[0] for c in calls] == [4242, 4242] and calls[0][1] != calls[1][1]


def test_cancel_never_signals_its_own_group(monkeypatch):
    proc = mock.MagicMock(pid=77)
    proc.poll.return_value = None
    monkeypatch.setattr(os, "getpgid", lambda pid: 5, raising=False)
    killed = []
    monkeypatch.setattr(os, "killpg", lambda g, sig: killed.append(g), raising=False)
    cancel._kill_group(proc, grace=0.1)
    assert killed == []


@pytest.mark.skipif(sys.platform == "win32", reason="the Windows run is the other branch")
def test_engines_run_starts_in_its_own_session():
    with mock.patch("subprocess.Popen") as popen:
        popen.return_value.__enter__.return_value.communicate.return_value = ("", "")
        popen.return_value.__enter__.return_value.returncode = 0
        engines.run(["true"])
    assert popen.call_args.kwargs["start_new_session"] is True


# ---------------------------------------------------------------- reveal, and the Settings controls

@pytest.mark.parametrize("plat,command", [("darwin", ["open", "-R", "/a/b.mp4"]),
                                          ("linux", ["xdg-open", "/a"])])
def test_reveal_uses_the_platforms_opener_and_falls_back(monkeypatch, plat, command):
    from latheport import gui
    monkeypatch.setattr(sys, "platform", plat)
    seen, opened = [], []
    monkeypatch.setattr("subprocess.Popen", lambda args, **kw: seen.append(args))
    gui.reveal(pathlib.PurePosixPath("/a/b.mp4"))
    assert seen == [command]

    def missing(args, **kw):
        raise FileNotFoundError(args[0])
    monkeypatch.setattr("subprocess.Popen", missing)
    monkeypatch.setattr(gui.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()))
    gui.reveal(pathlib.PurePosixPath("/a/b.mp4"))
    assert opened == ["/a"]


@pytest.mark.parametrize("plat", OTHERS)
def test_main_window_says_uninstall_is_for_windows(monkeypatch, plat):
    from latheport import gui
    monkeypatch.setattr(sys, "platform", plat)
    shown = []
    monkeypatch.setattr(gui, "Message", lambda *a, **k: types.SimpleNamespace(open=lambda: shown.append(a[2])))
    gui.Window.show_uninstall(types.SimpleNamespace())
    assert shown == ["Uninstalling from here is for Windows."]


def test_settings_and_menu_source_hide_the_windows_only_controls():
    """The two controls are built inside Qt windows that need a display; their guards are checked in the source."""
    settings = (ROOT / "latheport" / "settings.py").read_text(encoding="utf-8")
    assert "self.default_note, self.uninstall_btn, *self.picker_widgets" in settings
    gui_src = (ROOT / "latheport" / "gui.py").read_text(encoding="utf-8")
    assert 'if sys.platform == "win32":  # these read the disk and the screen' in gui_src


# ---------------------------------------------------------------- every module imports, off Windows

PRELUDE = textwrap.dedent("""
    import sys, importlib, ctypes, json
    import subprocess, tempfile, shutil, zipfile, tarfile, sqlite3, http.client, urllib.request, ssl, socket
    import hashlib, concurrent.futures, getpass, locale, platform, uuid, mimetypes, plistlib, multiprocessing
    import logging, pathlib, glob, configparser, tomllib, zlib, bz2, lzma, xml.etree.ElementTree, html.parser
    import email.parser, difflib, asyncio
    import numpy, PIL.Image, PySide6.QtCore, PySide6.QtGui, PySide6.QtWidgets  # before the patch
    sys.platform = PLATFORM
    for name in ("winreg", "msvcrt", "_winapi"):
        sys.modules[name] = None
    class _NoWindows:
        def __getattr__(self, name):
            raise AttributeError("no windll here")
    ctypes.windll = _NoWindows()
    ctypes.WinDLL = _NoWindows()
    failed = {}
    for module in MODULES:
        try:
            importlib.import_module(module)
        except BaseException as exc:
            failed[module] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(failed))
""")


def modules(root: Path = ROOT / "latheport") -> list[str]:
    out = []
    for p in sorted(root.rglob("*.py")):
        rel = p.relative_to(root.parent).with_suffix("")
        parts = rel.parts[:-1] if rel.name == "__init__" else rel.parts
        if rel.name != "__main__":
            out.append(".".join(parts))
    return out


def import_off_windows(names: list[str], platform: str, cwd: Path = ROOT) -> dict[str, str]:
    """The modules that fail to import in a fresh process with this sys.platform (patched after the standard library
    and Qt are in: patching first breaks them) and winreg, msvcrt and ctypes.windll unusable."""
    code = f"PLATFORM, MODULES = {platform!r}, {names!r}\n{PRELUDE}"
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    r = subprocess.run([sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, timeout=300,
                       check=False)
    assert r.returncode == 0, r.stderr[-600:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("platform", OTHERS)
def test_every_module_imports_with_windows_pieces_unavailable(platform):
    names = modules()
    assert len(names) > 90  # the check looked at the whole package
    assert import_off_windows(names, platform) == {}


def test_the_import_check_can_fail(tmp_path):
    """Control: a copy of the package with an unguarded `import winreg` added fails the same check."""
    import shutil
    copy = tmp_path / "latheport"
    shutil.copytree(ROOT / "latheport", copy, ignore=shutil.ignore_patterns("__pycache__"))
    target = copy / "safety.py"
    target.write_bytes(target.read_bytes() + b"\nimport winreg\n")
    bad = import_off_windows(["latheport.safety"], "darwin", cwd=tmp_path)
    assert "winreg" in bad.get("latheport.safety", "")
    assert import_off_windows(["latheport.safety"], "darwin", cwd=ROOT) == {}
