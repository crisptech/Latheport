"""Stage 13c of the player: HLS. A .m3u8 address or an HLS playlist file is one stream (not a list of files); it plays
from a server on 127.0.0.1 (nothing else is ever reached), the variant playing is named in the menu, and a live stream
says "Live" where the length goes, its seek bar following the window. Each check has a control that must fail."""

import functools
import http.server
import os
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import engines, playlist, quickplay, resume

from .test_player import close_player, needs_reelport, open_player, pump, rp
from .test_player7b import _ffmpeg

MEDIA = "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:2.0,\na.ts\n#EXT-X-ENDLIST\n"


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


# ---------------------------------------------------------------- what is a stream and what is a list

def test_an_hls_playlist_is_one_stream_and_a_plain_list_still_a_list(tmp_path):
    hls = tmp_path / "stream" / "index.m3u8"
    hls.parent.mkdir()
    hls.write_text("﻿" + MEDIA, encoding="utf-8")
    master = tmp_path / "master.m3u8"
    master.write_text("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nstream/index.m3u8\n", encoding="utf-8")
    plain = tmp_path / "songs.m3u8"
    (tmp_path / "a.mp3").write_bytes(b"x")
    plain.write_text("#EXTM3U\n#EXTINF:60,A\na.mp3\n", encoding="utf-8")
    assert quickplay.is_hls(str(hls)) and quickplay.is_hls(str(master)) and quickplay.playable(str(hls))
    assert quickplay.is_hls("https://127.0.0.1:9/live/index.m3u8?token=1")
    assert not playlist.is_list(hls) and playlist.is_list(plain)
    # opened or dropped: the stream as one item; inside a list of files: one item too
    assert playlist.expand([hls]) == ([hls], 0)
    outer = tmp_path / "outer.m3u"
    outer.write_text(f"{hls}\n{plain}\n", encoding="utf-8")
    items, skipped = playlist.read_m3u(outer)
    assert items == [hls, tmp_path / "a.mp3"] and skipped == 0
    # the controls: a plain list is read as before, an address that isn't .m3u8 isn't HLS, nor is a .m3u
    assert playlist.expand([plain]) == ([tmp_path / "a.mp3"], 0)
    assert not quickplay.is_hls(str(plain)) and not quickplay.is_hls("http://127.0.0.1:9/a.mp4")
    old = tmp_path / "old.m3u"
    old.write_text(MEDIA, encoding="utf-8")
    assert not quickplay.is_hls(str(old)) and not quickplay.is_hls(str(tmp_path / "gone.m3u8"))


def test_latheport_play_takes_an_hls_file_as_one_video(tmp_path, monkeypatch):
    """`latheport play index.m3u8`: Latheport.exe gets the stream itself, not --play with a list."""
    import subprocess
    import sys

    from latheport import cli
    hls = tmp_path / "index.m3u8"
    hls.write_text(MEDIA, encoding="utf-8")
    (tmp_path / "Latheport.exe").write_bytes(b"x")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "latheport-cli.exe"))
    started: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: started.append(args))
    assert cli.cmd_play([str(hls)]) == 0
    assert started == [[str(tmp_path / "Latheport.exe"), str(hls.resolve())]]
    # the control: a plain .m3u8 list goes as a list (--play), its files in turn
    plain = tmp_path / "songs.m3u8"
    (tmp_path / "a.mp3").write_bytes(b"x")
    plain.write_text("#EXTM3U\na.mp3\n", encoding="utf-8")
    assert cli.cmd_play([str(plain)]) == 0
    assert started[-1] == [str(tmp_path / "Latheport.exe"), "--play", str(plain.resolve())]


# ---------------------------------------------------------------- played from 127.0.0.1

class _Hls(http.server.SimpleHTTPRequestHandler):
    """tmp_path's files, and /live.m3u8: the VOD playlist live/index.m3u8 served as a live one on the clock (a window
    of 6 segments, one more each segment's length, no #EXT-X-ENDLIST)."""
    started = 0.0

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.split("?")[0] != "/live.m3u8":
            return super().do_GET()
        lines = (Path(self.directory) / "live" / "index.m3u8").read_text(encoding="utf-8").splitlines()
        segs = [(float(lines[i][8:].split(",")[0]), lines[i + 1]) for i in range(len(lines) - 1)
                if lines[i].startswith("#EXTINF:")]
        out = min(len(segs), 6 + int((time.monotonic() - self.started) / segs[0][0]))
        first = out - 6
        text = f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:1\n#EXT-X-MEDIA-SEQUENCE:{first}\n"
        text += "".join(f"#EXTINF:{d:.6f},\nlive/{u}\n" for d, u in segs[first:out])
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server(tmp_path):
    handler = type("H", (_Hls,), {"started": time.monotonic()})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler, directory=str(tmp_path)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)


def _hls(out: Path, size: str, seconds: int) -> None:
    """testsrc2 cut into 1 s MPEG-TS segments (a keyframe each second) with index.m3u8."""
    out.mkdir(parents=True)
    _ffmpeg("-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d={seconds}", "-c:v", "libx264", "-preset", "veryfast",
            "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-pix_fmt", "yuv420p", "-f", "hls",
            "-hls_time", "1", "-hls_list_size", "0", "-hls_playlist_type", "vod", "-hls_segment_filename",
            str(out / "seg%d.ts"), str(out / "index.m3u8"))


def _menu_texts(p) -> list[str]:
    m = p.menu()  # kept while it is read (its actions go with it)
    return [a.text() for a in m.actions()]


@needs_reelport
def test_an_m3u8_address_plays_with_its_variant_named_and_its_length(app, settings, server, tmp_path):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    _hls(tmp_path / "hi", "320x180", 4)
    _hls(tmp_path / "lo", "160x90", 4)
    (tmp_path / "master.m3u8").write_text(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=400000,RESOLUTION=320x180\nhi/index.m3u8\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=150000,RESOLUTION=160x90\nlo/index.m3u8\n", encoding="utf-8")
    p, session = open_player(app, f"{server}/master.m3u8", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert pump(app, lambda: bool(p.stream_label), 5)
        assert p.hls and p.live is None and not p.error
        assert p.stream_label.endswith("Mbit/s") and "x" in p.stream_label
        assert any(t.startswith("Stream: ") and "(live)" not in t for t in _menu_texts(p))
        # a stream on demand shows its length (the control for "Live")
        assert pump(app, lambda: p.bar.time_text.endswith("/ 0:04"), 5), p.bar.time_text
        assert p.bar.seekbar.start == 0.0
        # the control: a plain video has no stream line
        p.open_file(str(tmp_path / "hi" / "seg0.ts"))
        assert pump(app, lambda: p.state == rp.State.PLAYING and not p.hls, 15), p.error
        assert not any(t.startswith("Stream: ") for t in _menu_texts(p))
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_live_stream_says_live_and_its_seek_bar_follows_the_window(app, settings, server, tmp_path):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    _hls(tmp_path / "live", "160x90", 30)
    p, session = open_player(app, f"{server}/live.m3u8", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert pump(app, lambda: p.live is not None, 5)
        a, b = p.live
        assert 5.5 < b - a < 6.5, p.live
        assert pump(app, lambda: p.bar.time_text.endswith("/ Live"), 3), p.bar.time_text
        assert "Stream: live" in _menu_texts(p)  # a media playlist alone names no variant
        # the line is the window: its start and end
        assert p.bar.seekbar.start == pytest.approx(p.live[0]) and p.bar.seekbar.duration == pytest.approx(p.live[1])
        # it slides as segments come
        assert pump(app, lambda: p.live[1] > b + 0.5, 6), (p.live, b)
        # a seek past either end stays in the window
        p.seek_to(p.live[1] + 100)
        assert p.position <= p.live[1] + 1e-6
        p.seek_to(-100)
        assert p.position >= p.live[0] - 1e-6
        # nothing is kept to come back to
        p.remember_place()
        assert not settings.value(resume.KEY, "")
    finally:
        close_player(app, p, session)
