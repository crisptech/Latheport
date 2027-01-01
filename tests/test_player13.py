"""Stage 13b of the player: web addresses. Open address (Ctrl+N), a link pasted (Ctrl+V) or dragged from a browser,
M3U entries on the web, addresses kept with the recent files, the one-line reasons, and a video played over HTTP
from a server on 127.0.0.1 (nothing else is ever reached). Each check has a control that must fail."""

import functools
import http.server
import os
import socket
import threading
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QMimeData, QSettings, QUrl

from latheport import engines, playlist, quickplay, recent

from .test_player import close_player, needs_reelport, open_player, pump, rp
from .test_player7b import _ffmpeg, fake_player


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


@pytest.fixture
def clipboard(app):
    """Qt's clipboard, only when Qt runs off screen (its own clipboard, never the one in Windows)."""
    from PySide6.QtGui import QGuiApplication
    if QGuiApplication.platformName() != "offscreen":
        pytest.skip("the clipboard is only used off screen, where it isn't the user's")
    return QGuiApplication.clipboard()


URL = "http://127.0.0.1:9/films/My%20Film.mp4?token=1"


# ---------------------------------------------------------------- addresses where paths go

def test_an_address_stands_in_for_a_path_with_its_last_part_as_its_name():
    a = playlist.item(URL)
    assert isinstance(a, playlist.Address) and str(a) == URL
    assert (a.name, a.stem, a.suffix) == ("My Film.mp4", "My Film", ".mp4")
    assert a.exists() and a.is_file() and a.parent == Path.home()
    assert playlist.item("HTTPS://example.com/").name == "example.com"  # no last part: the server's name
    assert quickplay.is_url(" https://x/a.mkv ") and quickplay.is_url("HTTP://x/a")
    # the controls: a path stays a Path, and other addresses aren't web addresses
    assert type(playlist.item("C:/films/a.mp4")) is not playlist.Address
    assert not quickplay.is_url("ftp://x/a.mp4") and not quickplay.is_url("C:/http://x")


def test_m3u_web_entries_are_played_and_written_back_as_they_are(tmp_path):
    lst = tmp_path / "web.m3u8"
    lst.write_text("#EXTM3U\n#EXTINF:60,One\nhttp://127.0.0.1:9/one.mp4\nHTTPS://127.0.0.1:9/two%20b.mkv?x=1\n"
                   "rtsp://127.0.0.1:9/live\nudp://127.0.0.1:9\nmms://127.0.0.1/old.wmv\n", encoding="utf-8")
    items, skipped = playlist.read_m3u(lst)
    assert items[:2] == ["http://127.0.0.1:9/one.mp4", "HTTPS://127.0.0.1:9/two%20b.mkv?x=1"]
    assert all(isinstance(i, playlist.Address) for i in items) and [i.name for i in items[:2]] == ["one.mp4", "two b.mkv"]
    assert items[2:] == ["rtsp://127.0.0.1:9/live"]  # a camera (13g)
    assert skipped == 2  # the control: udp and mms are still left out
    out = tmp_path / "saved.m3u8"
    playlist.write_m3u(out, items)
    text = out.read_text(encoding="utf-8")
    assert "\nhttp://127.0.0.1:9/one.mp4" in text.replace("\r", "") and "#EXTINF:-1,two b" in text
    assert playlist.read_m3u(out) == (items, 0)
    # a web address given to expand is played as it is, even one ending in .m3u (never read as a list here)
    assert playlist.expand(["http://127.0.0.1:9/list.m3u"]) == (["http://127.0.0.1:9/list.m3u"], 0)


def test_recent_addresses_are_kept_with_the_files_and_cleared_the_same_way(settings, tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    recent.add(settings, f)
    recent.add(settings, URL)
    got = recent.items(settings)
    assert got == [URL, f] and isinstance(got[0], playlist.Address)
    recent.clear(settings)
    assert recent.items(settings) == []
    # the control: a file that's gone is left out, an address (never checked) is kept
    recent.add(settings, tmp_path / "gone.mp4", URL)
    assert recent.items(settings) == [URL]


def test_latheport_play_hands_a_web_address_to_the_player_as_it_is(tmp_path, monkeypatch):
    """`latheport play URL` from the installed terminal tool: Latheport.exe beside it gets the address unchanged
    (made into a Path it would lose its //). cmd_play is called directly: main() would run the first-start migration."""
    import subprocess
    import sys

    from latheport import cli
    (tmp_path / "Latheport.exe").write_bytes(b"x")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "latheport-cli.exe"))
    started: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: started.append(args))
    assert cli.cmd_play([URL]) == 0
    assert started == [[str(tmp_path / "Latheport.exe"), URL]]
    # the control: a file that isn't there is still refused, and nothing is started
    assert cli.cmd_play([str(tmp_path / "gone.mp4")]) == 2 and len(started) == 1


def test_a_failed_address_says_why_in_one_line():
    from latheport.player import address_why
    cases = {
        (rp.Code.NOT_FOUND, "http://x/a.mp4: the server has no file at this address (404)"): "Not found",
        (-13, "https://x/a.mp4: its certificate isn't trusted by Windows (12175)"): "Certificate not trusted",
        (-12, "http://x/a.mp4: no network, or the server's name isn't known (12007)"): "No network",
        (-12, "http://127.0.0.1:1/a.mp4: the server refused the connection (12029)"): "Refused",
        (-12, "http://x/a.mp4: it redirects more than 10 times or in a loop"): "The address redirects",
    }
    for (code, text), start in cases.items():
        why = address_why(code, text)
        assert why.startswith(start) and "\n" not in why, (text, why)
    # the control: a reason it doesn't know is shown as it came
    assert address_why(-12, "something else") == "something else"


# ---------------------------------------------------------------- Open address, paste and drop

def _recording(app, settings, monkeypatch):
    p, _s = fake_player(app, settings)
    played: list[str] = []
    monkeypatch.setattr(p, "open_file", lambda path, at=None: played.append(path))
    return p, played


def test_open_address_plays_what_is_typed(app, settings, monkeypatch, clipboard):
    from latheport import player
    p, played = _recording(app, settings, monkeypatch)
    asked: list[str] = []
    answer = [URL]
    monkeypatch.setattr(p, "ask_address", lambda initial: asked.append(initial) or answer[0])
    try:
        clipboard.setText("https://127.0.0.1:9/copied.mp4")
        p.key(player.VK_N, player.CTRL)
        assert asked == ["https://127.0.0.1:9/copied.mp4"]  # a link copied already is filled in
        assert played == [URL] and isinstance(p.playlist.current, playlist.Address)
        assert p.playlist.current.name == "My Film.mp4"
        # the controls: something that isn't a web address says so, and Cancel does nothing
        clipboard.setText("just words")
        answer[0] = "ftp://127.0.0.1/a.mp4"
        p.key(player.VK_N, player.CTRL)
        assert asked[-1] == "" and played == [URL] and "isn't a web address" in p.bar.notice_text
        answer[0] = None
        p.key(player.VK_N, player.CTRL)
        assert played == [URL]
    finally:
        p.finish()


def test_ctrl_v_plays_the_link_copied(app, settings, monkeypatch, clipboard):
    from latheport import player
    p, played = _recording(app, settings, monkeypatch)
    try:
        clipboard.setText(URL)
        p.key(player.VK_V, player.CTRL)
        assert played == [URL]
        # the control: text without a link plays nothing and says so
        clipboard.setText("not a link")
        p.key(player.VK_V, player.CTRL)
        assert played == [URL] and "Nothing to play in the clipboard" in p.bar.notice_text
    finally:
        p.finish()


def test_a_link_dragged_from_a_browser_is_read(tmp_path):
    from latheport.player import dropped
    f = tmp_path / "a.mp4"
    f.write_bytes(b"x")
    md = QMimeData()
    md.setUrls([QUrl(URL), QUrl.fromLocalFile(str(f))])  # text/uri-list, as a browser and Explorer give it
    got = dropped(md)
    assert got[0] == QUrl(URL).toString() and Path(got[1]) == f and playlist.item(got[0]).name == "My Film.mp4"
    text = QMimeData()
    text.setText("see\n  http://127.0.0.1:9/b.webm \nthere")  # a link copied as text
    assert dropped(text) == ["http://127.0.0.1:9/b.webm"]
    # the controls: other addresses and plain text give nothing
    other = QMimeData()
    other.setUrls([QUrl("ftp://127.0.0.1/a.mp4")])
    assert dropped(other) == [] and dropped(QMimeData()) == [] and dropped(None) == []


# ---------------------------------------------------------------- played over HTTP from 127.0.0.1

class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a) -> None:
        pass


@pytest.fixture
def server(tmp_path):
    """Python's own HTTP server on 127.0.0.1 for tmp_path (no ranges: reelport plays it from the start)."""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(tmp_path)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@needs_reelport
def test_a_video_over_http_plays_and_a_missing_one_says_not_found(app, settings, server, tmp_path):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=3", "-c:v", "libx264", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", str(tmp_path / "clip one.mp4"))
    url = f"{server}/clip%20one.mp4"
    p, session = open_player(app, url, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert p.bar.name_text == "clip one" and not p.error  # as for a file: its name without the extension
        stats = session.stats()
        assert stats.get("network") is True and stats.get("bytes_read", 0) > 0
        assert recent.items(settings)[0] == url
        # a 404: one line saying why, the window kept
        p.open_file(f"{server}/missing.mp4")
        assert pump(app, lambda: bool(p.error), 15)
        assert p.error.startswith("Not found") and "\n" not in p.error and session.is_open and not p.done
        # nothing listening: refused
        p.open_file(f"http://127.0.0.1:{_closed_port()}/a.mp4")
        assert pump(app, lambda: p.error.startswith("Refused"), 15), p.error
        # the control: the same file over HTTP plays again after them
        p.open_file(url)
        assert pump(app, lambda: p.state == rp.State.PLAYING and not p.error, 15), p.error
    finally:
        close_player(app, p, session)
