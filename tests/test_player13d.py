"""Stage 13d of the player: DASH. A .mpd address or a DASH manifest file is one stream (not a list of files); it plays
from a server on 127.0.0.1 (nothing else is ever reached), the representation playing is named in the menu as a DASH
stream, and a live one says "Live" where the length goes, its seek bar following the window. Each check has a control
that must fail."""

import calendar
import functools
import http.server
import os
import re
import subprocess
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
from .test_player13c import _menu_texts

MPD = ('<?xml version="1.0"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" '
       'mediaPresentationDuration="PT2S"><Period><AdaptationSet mimeType="video/mp4"><Representation id="v" '
       'bandwidth="1"><SegmentTemplate duration="1" media="$Number$.m4s"/></Representation></AdaptationSet>'
       '</Period></MPD>\n')


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


# ---------------------------------------------------------------- what is a DASH stream

def test_a_dash_manifest_is_one_stream_and_other_files_are_not(tmp_path):
    mpd = tmp_path / "stream" / "manifest.mpd"
    mpd.parent.mkdir()
    mpd.write_text(MPD, encoding="utf-8")
    assert quickplay.is_dash(str(mpd)) and quickplay.is_stream(str(mpd)) and quickplay.playable(str(mpd))
    assert quickplay.is_dash("https://127.0.0.1:9/live/manifest.MPD?token=1#t=5")
    assert not quickplay.is_hls(str(mpd)) and not playlist.is_list(mpd)
    # opened or dropped: one item, as an HLS playlist is
    assert playlist.expand([mpd]) == ([mpd], 0)
    # the controls: a .mpd that holds no MPD, an address that isn't .mpd, a file that isn't there, an HLS playlist
    junk = tmp_path / "notes.mpd"
    junk.write_text("Microsoft Project export\n", encoding="utf-8")
    assert not quickplay.is_dash(str(junk)) and not quickplay.playable(str(junk))
    assert not quickplay.is_dash("http://127.0.0.1:9/a.mp4") and not quickplay.is_dash("http://127.0.0.1:9/a.mpd.mp4")
    assert not quickplay.is_dash(str(tmp_path / "gone.mpd"))
    hls = tmp_path / "index.m3u8"
    hls.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
    assert quickplay.is_stream(str(hls)) and not quickplay.is_dash(str(hls))


def test_latheport_play_takes_a_dash_file_as_one_video(tmp_path, monkeypatch):
    """`latheport play manifest.mpd`: Latheport.exe gets the stream itself."""
    import subprocess
    import sys

    from latheport import cli
    mpd = tmp_path / "manifest.mpd"
    mpd.write_text(MPD, encoding="utf-8")
    (tmp_path / "Latheport.exe").write_bytes(b"x")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "latheport-cli.exe"))
    started: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: started.append(args))
    assert cli.cmd_play([str(mpd)]) == 0
    assert started == [[str(tmp_path / "Latheport.exe"), str(mpd.resolve())]]
    # the control: a .mpd that isn't DASH isn't played
    junk = tmp_path / "notes.mpd"
    junk.write_text("not a manifest\n", encoding="utf-8")
    started.clear()
    assert cli.cmd_play([str(junk)]) == 2 and started == []


# ---------------------------------------------------------------- played from 127.0.0.1

def _iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(int(t))) + f".{int((t % 1) * 1000):03d}Z"


class _Dash(http.server.SimpleHTTPRequestHandler):
    """tmp_path's files, and /live.mpd: the static live/manifest.mpd served as a live one on the clock (started with
    6 segments out, a 6 s window, read again every second, the server's time given in a UTCTiming)."""
    started = 0.0

    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.split("?")[0] != "/live.mpd":
            return super().do_GET()
        text = (Path(self.directory) / "live" / "manifest.mpd").read_text(encoding="utf-8")
        now = time.time()
        text = re.sub(r'\s+mediaPresentationDuration="[^"]*"', "", text, count=1)
        text = text.replace('type="static"', f'type="dynamic" availabilityStartTime="{_iso(self.started - 6.0)}" '
                            f'publishTime="{_iso(now)}" minimumUpdatePeriod="PT1S" timeShiftBufferDepth="PT6S"', 1)
        text = text.replace("<BaseURL>", "<BaseURL>live/", 1) if "<BaseURL>" in text else text.replace(
            "<Period", "<BaseURL>live/</BaseURL>\n\t<Period", 1)
        text = text.replace("</MPD>", f'<UTCTiming schemeIdUri="urn:mpeg:dash:utc:direct:2014" value="{_iso(now)}"/>'
                            "\n</MPD>", 1)
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/dash+xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server(tmp_path):
    handler = type("H", (_Dash,), {"started": time.time()})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(handler, directory=str(tmp_path)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)


def _dash(out: Path, seconds: int, sizes: tuple[str, ...]) -> None:
    """testsrc2 at each size in 1 s fMP4 segments by $Number$ (a keyframe each second), one AdaptationSet."""
    out.mkdir(parents=True)
    args: list[str] = []
    for size in sizes:
        args += ["-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d={seconds}"]
    for i in range(len(sizes)):
        args += ["-map", f"{i}:v", f"-b:v:{i}", f"{150 * (len(sizes) - i)}k"]
    # FFmpeg's dash muxer writes the segments in its working folder: run it in `out`
    subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args, "-c:v", "libx264",
                    "-preset", "veryfast", "-g", "30", "-keyint_min", "30", "-sc_threshold", "0", "-pix_fmt",
                    "yuv420p", "-f", "dash", "-seg_duration", "1", "-use_template", "1", "-use_timeline", "0",
                    "-adaptation_sets", "id=0,streams=v", "manifest.mpd"], check=True, timeout=300, cwd=out)
    assert (out / "init-stream0.m4s").is_file()


@needs_reelport
def test_an_mpd_address_plays_with_its_representation_named_and_its_length(app, settings, server, tmp_path):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    _dash(tmp_path / "vod", 4, ("320x180", "160x90"))
    p, session = open_player(app, f"{server}/vod/manifest.mpd", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert pump(app, lambda: bool(p.stream_label), 5)
        assert p.hls and p.stream_kind == "DASH" and p.live is None and not p.error
        assert p.stream_label.endswith("Mbit/s") or p.stream_label.endswith("kbit/s"), p.stream_label
        assert "x" in p.stream_label
        assert any(t.startswith("Stream (DASH): ") and "(live)" not in t for t in _menu_texts(p)), _menu_texts(p)
        # a stream on demand shows its length (the control for "Live")
        assert pump(app, lambda: p.bar.time_text.endswith("/ 0:04"), 5), p.bar.time_text
        # the control: a plain video has no stream line
        plain = tmp_path / "plain.mp4"
        _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                str(plain))
        p.open_file(str(plain))
        assert pump(app, lambda: p.state == rp.State.PLAYING and not p.hls, 15), p.error
        assert not any(t.startswith("Stream") for t in _menu_texts(p))
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_dash_file_on_disk_plays_as_one_video(app, settings, tmp_path):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    _dash(tmp_path / "disk", 3, ("160x90",))
    p, session = open_player(app, str(tmp_path / "disk" / "manifest.mpd"), settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert p.hls and p.stream_kind == "DASH" and not p.error
        assert pump(app, lambda: p.bar.time_text.endswith("/ 0:03"), 5), p.bar.time_text
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_live_dash_stream_says_live_and_its_seek_bar_follows_the_window(app, settings, server, tmp_path):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    _dash(tmp_path / "live", 40, ("160x90",))
    p, session = open_player(app, f"{server}/live.mpd", settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert pump(app, lambda: p.live is not None, 5)
        a, b = p.live
        assert 5.0 < b - a < 7.5, p.live
        assert pump(app, lambda: p.bar.time_text.endswith("/ Live"), 3), p.bar.time_text
        assert any(t.startswith("Stream (DASH): ") and t.endswith("(live)") for t in _menu_texts(p)), _menu_texts(p)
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


def test_the_live_servers_times_are_utc():
    # the helper the live server's MPD is made with (a wrong zone would put every segment hours away)
    assert _iso(calendar.timegm((2026, 12, 1, 6, 12, 34)) + 0.5) == "2026-12-01T06:12:34.500Z"
