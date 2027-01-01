"""The player and FFmpeg (M12, stage 12b): reelport plays what it can't read or decode itself through FFmpeg, whose
path Latheport gives it (quickplay.find_ffmpeg before the first file, engines.find once Qt is up); without FFmpeg the
window says the file needs it and offers to install it."""

import os
import shutil
import subprocess

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import engines, quickplay

from .conftest import needs
from .test_player import close_player, needs_reelport, open_player, pump, rp

pytestmark = [needs_reelport, needs("ffmpeg")]


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


@pytest.fixture(autouse=True)
def no_ffmpeg_to_start_with():
    """reelport's FFmpeg path is the process's: each test starts without one and leaves it as it was."""
    before = rp.ffmpeg()
    rp.set_ffmpeg(None)
    yield
    rp.set_ffmpeg(before or None)


@pytest.fixture
def wmv(tmp_path):
    """A 3 s WMV (ASF), which reelport doesn't read itself, made by FFmpeg in the test's folder."""
    out = tmp_path / "clip.wmv"
    r = subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-nostdin", "-v", "error", "-threads", "2",
                        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=3", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=3", "-c:v", "wmv2", "-c:a", "wmav2", str(out)],
                       capture_output=True, creationflags=engines.NO_WINDOW, check=False)
    assert r.returncode == 0, r.stderr[-300:]
    return out


def test_wmv_dv_and_ogv_open_in_the_player():
    assert all(quickplay.playable(f"a.{e}") for e in ("wmv", "asf", "dv", "ogv", "3gp", "wma"))
    assert not quickplay.playable("a.txt")  # the control


def opened_code(handle: int) -> int | None:
    """The ERROR event's code of a session quickplay opened (None when it plays)."""
    with rp.Player.adopt(handle) as p:
        code = None
        for ev in p.events(timeout=10):
            if ev.kind == rp.EventKind.ERROR:
                code = ev.code
            if ev.kind == rp.EventKind.STATE and ev.code in (rp.State.ERROR, rp.State.PLAYING):
                break
        return code


def test_quickplay_gives_reelport_ffmpegs_path_before_the_first_file(wmv, tmp_path, monkeypatch):
    real = engines.find("ffmpeg")
    empty = tmp_path / "empty"
    empty.mkdir()
    for var in ("LOCALAPPDATA", "ProgramFiles"):
        monkeypatch.setenv(var, str(empty))
    # FFmpeg on the PATH: found with os alone, given to reelport before the file opens, and the file plays
    monkeypatch.setenv("PATH", os.pathsep.join([str(empty), os.path.dirname(real)]))
    assert os.path.samefile(quickplay.find_ffmpeg(), real)
    started = quickplay.start(str(wmv), extra_flags=quickplay.HIDDEN | quickplay.START_MUTED)
    assert started is not None and started.handle and os.path.samefile(rp.ffmpeg(), real)
    assert opened_code(started.handle) is None
    # a Chocolatey launcher is left to engines.find (it gave no frames started without a console)
    shim = tmp_path / "choco" / "bin"
    shim.mkdir(parents=True)
    (shim / "ffmpeg.exe").write_bytes(b"")
    (tmp_path / "choco" / "choco.exe").write_bytes(b"")
    monkeypatch.setenv("PATH", str(shim))
    assert quickplay.find_ffmpeg() == ""
    # the control: no FFmpeg anywhere, no path given, and the file stops needing FFmpeg
    rp.set_ffmpeg(None)
    monkeypatch.setenv("PATH", str(empty))
    assert quickplay.find_ffmpeg() == ""
    started = quickplay.start(str(wmv), extra_flags=quickplay.HIDDEN | quickplay.START_MUTED)
    assert rp.ffmpeg() == "" and opened_code(started.handle) == rp.Code.NEEDS_FFMPEG


def test_the_player_finds_ffmpeg_gives_reelport_its_path_and_plays_the_file(app, wmv, settings, monkeypatch):
    # quickplay finds no FFmpeg (as for a Chocolatey launcher): the file stops needing FFmpeg, the player finds it
    # (engines.find), gives reelport the path and opens the file again
    monkeypatch.setattr(quickplay, "find_ffmpeg", lambda: "")
    p, session = open_player(app, wmv, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING and p.ffmpeg_retried == wmv), (p.state, p.error)
        assert not p.error and "FFmpeg" in session.stats()["decoder"]
        assert rp.ffmpeg() == engines.find("ffmpeg")
    finally:
        close_player(app, p, session)


def test_without_ffmpeg_the_window_says_so_and_offers_to_install_it(app, wmv, settings, monkeypatch):
    real = engines.find("ffmpeg")
    have = {"ffmpeg": None}
    monkeypatch.setattr(engines, "find", lambda key: have.get(key))
    calls = []

    def install(key, log=None):
        calls.append(key)
        have["ffmpeg"] = real if len(calls) > 1 else None  # the first try fails, the second works
        return have["ffmpeg"] is not None
    monkeypatch.setattr(engines, "install", install)
    monkeypatch.setattr(quickplay, "find_ffmpeg", lambda: "")
    p, session = open_player(app, wmv, settings)
    try:
        assert pump(app, lambda: p.panel.title == "This file needs FFmpeg"), (p.state, p.error)
        assert "isn't installed" in p.error and "Convert" not in p.error
        assert not p.panel.action.isHidden() and p.panel.action.text() == "Install FFmpeg"
        assert rp.ffmpeg() == ""
        # an install that fails says so and offers to try again
        p.panel.action.click()
        assert pump(app, lambda: "couldn't be installed" in p.error), p.error
        assert p.panel.action.text() == "Try again" and calls == ["ffmpeg"]
        # one that works: the path goes to reelport and the file plays
        p.panel.action.click()
        assert pump(app, lambda: p.state == rp.State.PLAYING and not p.error), (p.state, p.error)
        assert calls == ["ffmpeg", "ffmpeg"] and rp.ffmpeg() == real
        assert p.panel.action.isHidden() or not p.panel.isVisible()
    finally:
        close_player(app, p, session)


def test_a_file_reelport_plays_itself_never_needs_ffmpeg(app, settings, tmp_path, monkeypatch):
    # with no FFmpeg at all, an H.264 MP4 still plays (the control for the test above: the offer is for files
    # reelport can't play itself)
    monkeypatch.setattr(engines, "find", lambda key: None)
    monkeypatch.setattr(quickplay, "find_ffmpeg", lambda: "")
    mp4 = tmp_path / "clip.mp4"
    fixtures = quickplay.dll_path()  # reelport's repository: its fixtures beside the build
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(fixtures))), "reelport", "fixtures", "b64.mp4")
    if not os.path.isfile(src):
        pytest.skip("reelport's fixtures aren't beside its build")
    shutil.copyfile(src, mp4)
    p, session = open_player(app, mp4, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING), (p.state, p.error)
        assert not p.error and "FFmpeg" not in session.stats()["decoder"]
    finally:
        close_player(app, p, session)
