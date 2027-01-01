"""Stage 13e of the player: internet radio. A station of the test's own on 127.0.0.1 (nothing else is ever reached)
sends a tone as MP3 without end with ICY titles in it; the player plays it muted, the title playing now in the
window's title (read through Windows) with the station, "Live" where the length goes and no seeking; the lists
stations hand out (PLS, ASX, XSPF, as files and as addresses, with the content types servers send) put their entries
in the playlist with their titles, and when one address doesn't answer the next of its list plays. Each check has a
control that must fail."""

import contextlib
import ctypes
import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import engines, player, playlist, quickplay, recent

from .test_player import close_player, needs_reelport, own_window, pump, rp
from .test_player7b import _ffmpeg
from .test_player13c import _menu_texts

STATION = "Pure Tech Test Station"
TITLES = ["First Song", "Café à l'heure; part 2", "Third"]
METAINT = 4000


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


def _frames(data: bytes) -> list[bytes]:
    """An MP3's frames (MPEG-1 layer III), anything else left out."""
    kbps = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
    out, i = [], 0
    while i + 4 <= len(data):
        h = data[i:i + 4]
        if h[0] != 0xFF or h[1] & 0xFE != 0xFA or not 0 < h[2] >> 4 < 15 or (h[2] >> 2) & 3 != 0:
            i += 1
            continue
        n = 144000 * kbps[h[2] >> 4] // 44100 + ((h[2] >> 1) & 1)
        out.append(data[i:i + n])
        i += n
    return out


class Radio:
    """The station and its lists. /radio: the MP3's frames on a loop, 1 s ahead and then on the clock, a title block
    every METAINT octets when asked (the title changes every `every` seconds of the stream); /lists/<name>?ct=TYPE:
    the list with {BASE} replaced and that Content-Type."""

    def __init__(self, mp3: Path, lists: dict[str, str], every: float = 2.0):
        self.frames = _frames(mp3.read_bytes())
        assert len(self.frames) > 50
        self.every, self.lists, self.stop = every, lists, False
        self.sent: list[tuple[float, str]] = []  # (time sent, title)
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.base = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c: socket.socket) -> None:
        with contextlib.suppress(OSError), c:
            req = b""
            while b"\r\n\r\n" not in req:
                got = c.recv(4096)
                if not got:
                    return
                req += got
            u = urlparse(req.split(b" ")[1].decode())
            if u.path.startswith("/lists/"):
                body = self.lists.get(u.path[7:], "").replace("{BASE}", self.base).encode("utf-8")
                ct = parse_qs(u.query).get("ct", ["text/plain"])[0]
                status = "200 OK" if body else "404 Not Found"
                c.sendall(f"HTTP/1.1 {status}\r\nContent-Type: {ct}\r\nContent-Length: {len(body)}\r\nConnection: close"
                          "\r\n\r\n".encode() + body)
                return
            if u.path != "/radio":
                c.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            icy = b"icy-metadata: 1" in req.lower()
            head = f"HTTP/1.0 200 OK\r\nContent-Type: audio/mpeg\r\nicy-name: {STATION}\r\nicy-br: 128\r\n"
            c.sendall((head + (f"icy-metaint: {METAINT}\r\n" if icy else "") + "\r\n").encode())
            t0, k, since, last, fs = time.monotonic(), 0, 0, None, 1152 / 44100
            while not self.stop:
                due = t0 + k * fs - 1.0
                if due > time.monotonic():
                    time.sleep(min(due - time.monotonic(), 0.05))
                    continue
                title = TITLES[int(k * fs // self.every) % len(TITLES)]
                out = bytearray()
                for b in self.frames[k % len(self.frames)]:
                    out.append(b)
                    since += 1
                    if icy and since == METAINT:
                        since = 0
                        if title != last:
                            text = f"StreamTitle='{title}';".encode()
                            n = -(-len(text) // 16)
                            out += bytes([n]) + text.ljust(n * 16, b"\0")
                            last = title
                            self.sent.append((time.monotonic(), title))
                        else:
                            out.append(0)
                c.sendall(out)
                k += 1

    def close(self) -> None:
        self.stop = True
        self.sock.close()


LISTS = {
    "s.pls": "[playlist]\nNumberOfEntries=2\nFile1={BASE}/radio\nTitle1=Test Station (MP3)\nLength1=-1\nFile2={BASE}/other\nTitle2=Other\nVersion=2\n",
    "s.asx": '<ASX version="3.0"><Entry><TITLE>Test &amp; Co</TITLE><Ref href="{BASE}/radio"/></Entry></ASX>',
    "s.xspf": '<?xml version="1.0"?><playlist version="1" xmlns="http://xspf.org/ns/0/"><trackList><track><location>{BASE}/radio</location><title>XSPF One</title></track></trackList></playlist>',
    "noext": "[playlist]\nFile1={BASE}/radio\nTitle1=By Its Content\n",
    "mirrors.pls": "[playlist]\nFile1=http://127.0.0.1:9/radio\nTitle1=Nothing answers\nFile2={BASE}/gone\nTitle2=Not found\nFile3={BASE}/radio\nTitle3=This one\n",
    "bomb.asx": '<?xml version="1.0"?><!DOCTYPE asx [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><asx><entry><title>&b;</title><ref href="{BASE}/radio"/></entry></asx>',
}


@pytest.fixture(scope="module")
def radio(tmp_path_factory):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    mp3 = tmp_path_factory.mktemp("radio") / "tone.mp3"
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:r=44100:d=6", "-ac", "2", "-c:a", "libmp3lame", "-b:a", "128k",
            "-write_xing", "0", "-id3v2_version", "0", str(mp3))
    r = Radio(mp3, LISTS)
    yield r
    r.close()


def _open(app, url: str, settings):
    """As player.main opens what it was given (the entries of a list too)."""
    s = quickplay.start(url, extra_flags=quickplay.HIDDEN | quickplay.START_MUTED, key=r"Software\Latheport-test\none")
    assert s is not None and not s.handed_over
    session = rp.Player.adopt(s.handle) if s.handle else rp.Player(None, hidden=True, host_input=True)
    return player.Player(session, s.path, settings=settings, host=own_window(session), error=s.error, items=s.items), session


def _window_title(p) -> str:
    if p.host is not None:
        return p.host.windowTitle()
    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(p.video, buf, 512)
    return buf.value


@pytest.mark.sound_output
@needs_reelport
def test_a_radio_address_plays_muted_with_the_title_in_the_window_title(app, settings, radio, tmp_path):
    p, session = _open(app, f"{radio.base}/radio", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING and p.on_air, 15), p.error
        assert session.muted
        assert pump(app, lambda: p.bar.time_text.endswith("/ Live"), 3), p.bar.time_text
        # every title change reaches the window's title (read through Windows), with the station, in time
        seen: list[tuple[float, str]] = []
        end = time.monotonic() + 10
        while time.monotonic() < end and len({t for _, t in seen}) < 3:
            app.processEvents()
            w = _window_title(p)
            if not seen or seen[-1][1] != w:
                seen.append((time.monotonic(), w))
            time.sleep(0.01)
        want = [f"{t} - {STATION} - Latheport" for t in TITLES]
        shown = [w for _, w in seen if w in want]
        assert shown[:3] == want, seen
        # each within 1.5 s of its block being sent (the station sends 1 s ahead of the sound)
        for title in TITLES[1:]:
            sent = next(t for t, x in radio.sent if x == title)
            at = next(t for t, w in seen if w.startswith(title))
            assert 0 <= at - sent < 1.5, (title, at - sent)
        assert any(t.startswith("Now playing: ") for t in _menu_texts(p)) and f"Station: {STATION} (live)" in _menu_texts(p)
        # no seeking: the time goes on
        before = p.now_position()
        p.seek_to(0.0)
        assert pump(app, lambda: p.now_position() > before + 0.3, 3)
        # the recent list keeps the station once, not each title
        files = [str(x) for x in recent.items(settings)]
        assert files.count(f"{radio.base}/radio") == 1, files
        # the control: a song file has its length, its name in the window's title and no station line
        song = tmp_path / "song.mp3"
        _ffmpeg("-f", "lavfi", "-i", "sine=f=300:d=3", "-c:a", "libmp3lame", str(song))
        p.open_file(str(song))
        assert pump(app, lambda: p.state == rp.State.PLAYING and not p.on_air, 15), p.error
        assert pump(app, lambda: p.bar.time_text.endswith("/ 0:03"), 3), p.bar.time_text
        assert _window_title(p) == "song.mp3 - Latheport"
        assert not any(t.startswith("Station:") for t in _menu_texts(p))
    finally:
        close_player(app, p, session)


@pytest.mark.sound_output
@needs_reelport
@pytest.mark.parametrize("name, ct, title", [
    ("s.pls", "audio/x-scpls", "Test Station (MP3)"),
    ("s.pls", "text/plain", "Test Station (MP3)"),
    ("s.asx", "video/x-ms-asf", "Test & Co"),
    ("s.xspf", "application/xspf+xml", "XSPF One"),
])
def test_each_list_kind_puts_its_entries_in_the_playlist_and_plays_the_first(app, settings, radio, name, ct, title):
    p, session = _open(app, f"{radio.base}/lists/{name}?ct={quote(ct, safe='/')}", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING and p.on_air, 15), p.error
        assert str(p.path) == f"{radio.base}/radio"
        assert p.playlist.items[0].label == title
        assert pump(app, lambda: p.now_title in TITLES, 5)
    finally:
        close_player(app, p, session)


@pytest.mark.sound_output
@needs_reelport
def test_a_list_address_by_its_content_a_mirror_and_a_bomb(app, settings, radio):
    p, session = _open(app, f"{radio.base}/radio", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        # an address with no list name: reelport says it is a list, the player reads it
        p.open_file(f"{radio.base}/lists/noext?ct=application/octet-stream")
        assert pump(app, lambda: any(getattr(i, "label", "") == "By Its Content" for i in p.playlist.items), 10)
        assert pump(app, lambda: p.state == rp.State.PLAYING and p.on_air and str(p.path).endswith("/radio"), 10)
        # mirrors: nothing answers, then not found, then the one that plays (Windows takes 2 s to refuse)
        t0 = time.monotonic()
        p.open_paths([f"{radio.base}/lists/mirrors.pls"])
        assert pump(app, lambda: getattr(p.path, "label", "") == "This one" and p.state == rp.State.PLAYING, 15), p.error
        assert time.monotonic() - t0 < 6.0, time.monotonic() - t0
        assert not p.error
        # the control: an XML bomb is refused by name, nothing plays from it
        p.open_file(f"{radio.base}/lists/bomb.asx?ct=video/x-ms-asf")
        assert pump(app, lambda: bool(p.error), 10)
        assert "DOCTYPE" in p.error and "ASX" in p.error, p.error
    finally:
        close_player(app, p, session)


def test_list_files_are_read_with_titles_and_kept_when_saved(tmp_path):
    pls = tmp_path / "station.pls"
    pls.write_text("[playlist]\nFile1=http://127.0.0.1:9/a\nTitle1=Station A\nFile2=song.mp3\n", encoding="utf-8")
    (tmp_path / "song.mp3").write_bytes(b"\xff\xfb\x90\x00" + bytes(400))
    asx = tmp_path / "station.ASX"
    asx.write_text('<asx><entry><title>Station B</title><ref href="http://127.0.0.1:9/b"/></entry></asx>', encoding="utf-8")
    assert playlist.is_list(pls) and playlist.is_list(asx) and playlist.is_radio_list("http://h/x.xspf?y=1")
    items, skipped = playlist.expand([pls, asx])
    assert [str(i) for i in items] == ["http://127.0.0.1:9/a", str(tmp_path / "song.mp3"), "http://127.0.0.1:9/b"]
    assert (items[0].title, items[0].group, items[2].title, skipped) == ("Station A", str(pls), "Station B", 0)
    # the titles go into a saved playlist
    out = tmp_path / "saved.m3u8"
    playlist.write_m3u(out, items)
    assert "#EXTINF:-1,Station A" in out.read_text(encoding="utf-8")
    # mirrors: the next of the same list, never one of another
    pl = playlist.Playlist(items)
    assert pl.next_mirror() is None  # the next one is a file
    pl2 = playlist.Playlist(playlist.read_list(pls)[0][:1] + playlist.read_list(asx)[0])
    assert pl2.next_mirror() is None  # another list's
    # the control: a file named .pls that isn't one gives nothing, and says so
    bad = tmp_path / "notes.pls"
    bad.write_text("shopping: milk, eggs\n", encoding="utf-8")
    got, _n, why = playlist.read_list(bad)
    assert got == [] and why
