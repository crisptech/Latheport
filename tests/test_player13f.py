"""Stage 13f of the player: IPTV lists. A server of the test's own on 127.0.0.1 (nothing else is ever reached) hands
out an extended M3U and sends two live MPEG-TS channels on the clock; the player puts the channels in the playlist
in their groups (the panel opens on them, groups fold, a filter keeps what is typed), plays the first muted with
"Live" and no seeking or speed, switches with Next, Previous and a double-click, says when a channel doesn't answer
without starting the next, and Recent keeps the list, not its channels. Each check has a control that must fail."""

import contextlib
import os
import socket
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import engines, player, playlist, quickplay, recent

from .test_player import close_player, needs_reelport, own_window, pump, rp
from .test_player7b import _ffmpeg

LIST = """#EXTM3U x-tvg-url="{BASE}/guide.xml"
#EXTINF:-1 tvg-id="one" tvg-name="One" tvg-logo="{BASE}/logo/one.png" group-title="News",Channel One
{BASE}/live/one.ts
#EXTINF:-1 tvg-id="dead" group-title="News",Nothing Answers
http://127.0.0.1:9/dead.ts
#EXTINF:-1 group-title="Films",Channel Two
{BASE}/live/two.ts
#EXTINF:-1 group-title="Films",Not Found
{BASE}/gone.ts
"""


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


class Channels:
    """/list.m3u8 (the list, {BASE} replaced, as application/vnd.apple.mpegurl), /live/<name>.ts (a channel: the
    TS from the start, 1 s ahead and then on the clock, no length), anything else 404; every path asked is logged."""

    def __init__(self, ts: Path):
        self.ts, self.stop, self.log = ts.read_bytes(), False, []
        self.rate = len(self.ts) / 10.0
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
            self.log.append(u.path)
            if u.path == "/list.m3u8":
                body = LIST.replace("{BASE}", self.base).encode()
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/vnd.apple.mpegurl\r\nContent-Length: "
                          + str(len(body)).encode() + b"\r\nConnection: close\r\n\r\n" + body)
                return
            if not u.path.startswith("/live/"):
                c.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\nConnection: close\r\n\r\n")
            at = int(parse_qs(u.query).get("at", ["0"])[0])
            t0, sent = time.monotonic(), 0
            while not self.stop:
                if sent >= self.rate * (time.monotonic() - t0 + 1.0):
                    time.sleep(0.01)
                    continue
                n = min(16384, len(self.ts) - at)
                c.sendall(self.ts[at:at + n])
                sent, at = sent + n, (at + n) % len(self.ts)

    def close(self) -> None:
        self.stop = True
        self.sock.close()


@pytest.fixture(scope="module")
def channels(tmp_path_factory):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    ts = tmp_path_factory.mktemp("iptv") / "ch.ts"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=10", "-f", "lavfi", "-i", "sine=f=440:r=48000:d=10",
            "-c:v", "libx264", "-g", "15", "-bf", "2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "64k", "-ac", "2",
            "-f", "mpegts", str(ts))
    s = Channels(ts)
    yield s
    s.close()


def _open(app, url: str, settings):
    s = quickplay.start(url, extra_flags=quickplay.HIDDEN | quickplay.START_MUTED, key=r"Software\Latheport-test\none")
    assert s is not None and not s.handed_over
    session = rp.Player.adopt(s.handle) if s.handle else rp.Player(None, hidden=True, host_input=True)
    return player.Player(session, s.path, settings=settings, host=own_window(session), error=s.error, items=s.items), session


def _big(n: int, groups: int = 40) -> list:
    out = []
    for i in range(n):
        a = playlist.Address(f"http://127.0.0.1:9/c/{i}.ts")
        a.title, a.category, a.source = f"Channel {i}", f"Group {i % groups}", "http://127.0.0.1:9/big.m3u8"
        out.append(a)
    return out


def test_an_iptv_list_on_disk_keeps_groups_names_and_udp_and_a_tag_further_down_is_no_hls(tmp_path):
    f = tmp_path / "tv.m3u8"
    f.write_text("#EXTM3U\n#EXTINF:-1 group-title=\"B\",b1\nhttp://127.0.0.1:9/b1\n#EXTINF:-1,loose\nhttp://127.0.0.1:9/l\n"
                 "#EXTINF:-1 tvg-name=\"A One\" tvg-chno=\"5\" group-title=\"A\",\nudp://@127.0.0.1:5004\n"
                 "#EXT-X-ENDLIST\n#EXTINF:-1 group-title=\"B\",b2\nhttp://127.0.0.1:9/b2\n", encoding="utf-8")
    assert not quickplay.is_hls(f) and playlist.is_list(f)
    items, skipped = playlist.expand([f])
    # the channels of a group together, groups in the order first named (the ungrouped as one): the first stays first
    assert [i.label for i in items] == ["b1", "b2", "loose", "A One"], [i.label for i in items]
    assert [i.category for i in items] == ["B", "B", "", "A"] and skipped == 0
    assert str(items[3]) == "udp://@127.0.0.1:5004" and items[3].chno == "5" and items[3].source == str(f)
    # channels are not mirrors: one that doesn't answer leaves the next alone
    pl = playlist.Playlist(items, 1)
    assert pl.next_mirror() is None
    assert playlist.MAX_FILES == 100_000
    # the controls: an HLS playlist (its tags first) is a stream, and a plain M3U of files is read as before
    hls = tmp_path / "v.m3u8"
    hls.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
    assert quickplay.is_hls(hls)
    plain = tmp_path / "plain.m3u"
    plain.write_text("#EXTM3U\n#EXTINF:-1,Web\nhttp://127.0.0.1:9/x.mp4\n", encoding="utf-8")
    got, _ = playlist.read_m3u(plain)
    assert [getattr(i, "category", None) for i in got] == [""] and not playlist.is_iptv_text(plain.read_text())


def test_the_panel_shows_50000_channels_in_groups_folds_them_and_filters_each_keystroke_fast(app):
    items = _big(50_000)
    panel = player.ListPanel()
    try:
        t0 = time.perf_counter()
        panel.show_list(items, 0)
        app.processEvents()
        took = time.perf_counter() - t0
        m = panel.model
        assert m.grouped and panel.items.count() == 50_000 + 40, panel.items.count()
        assert panel.items.item(0).text().startswith("▾  Group 0  (1250)")
        assert panel.count.text() == "50,000 channels" and not panel.filter.isHidden()
        assert took < 0.5, took
        # the current one in the accent; showing the same list again only moves the accent (fast)
        assert panel.items.item(1).foreground().color() == player.colour("accent")
        t0 = time.perf_counter()
        panel.show_list(items, 7)
        again = time.perf_counter() - t0
        assert again < 0.05, again
        r7 = m.row_of_entry(7)
        assert panel.items.item(r7).foreground().color() == player.colour("accent")
        assert panel.items.item(1).foreground().color() != player.colour("accent")
        # fold a group with a click on its heading: its 1,250 channels go, the next heading follows it
        m.toggle(0)
        assert panel.items.count() == 50_000 + 40 - 1250 and panel.items.item(0).text().startswith("▸")
        assert m.entry_at(1) is None and panel.items.item(1).text().startswith("▾  Group 1")
        m.toggle(0)
        assert panel.items.count() == 50_000 + 40
        # the filter, one keystroke at a time: each well under 100 ms (no stall in the window)
        worst = 0.0
        for k in range(1, len("channel 4999") + 1):
            t0 = time.perf_counter()
            panel.filter.setText("channel 4999"[:k])
            app.processEvents()
            worst = max(worst, time.perf_counter() - t0)
        shown = [m.entry_at(r) for r in range(panel.items.count()) if m.entry_at(r) is not None]
        # every word typed is in the name (or the group): "channel" and "4999"
        assert sorted(items[i].label for i in shown) == sorted(f"Channel {i}" for i in range(50_000) if "4999" in str(i))
        assert len(shown) == 15  # 4999, 14999, 24999, 34999, 44999 and 49990 to 49999
        assert panel.count.text() == "15 of 50,000 channels", panel.count.text()
        assert worst < 0.1, worst
        # words in any order, the group's name too
        panel.filter.setText("group 7 channel 7")
        app.processEvents()
        assert all("7" in items[m.entry_at(r)].label for r in range(panel.items.count()) if m.entry_at(r) is not None)
        # the control: a name that isn't there leaves no row
        panel.filter.setText("no such channel")
        app.processEvents()
        assert panel.items.count() == 0 and panel.count.text() == "0 of 50,000 channels"
        panel.filter.clear()
        app.processEvents()
        assert panel.count.text() == "50,000 channels"
        assert panel.items.count() == 50_000 + 40
        print(f"panel: 50,000 channels shown in {took * 1000:.0f} ms, again {again * 1000:.1f} ms, "
              f"slowest keystroke {worst * 1000:.1f} ms")
    finally:
        panel.close()


def test_a_list_of_files_shows_as_before(app, tmp_path):
    """The control for the groups: files (no groups) are rows of their own, numbered, with no filter for a few."""
    files = [tmp_path / f"{n}.mp4" for n in ("a", "b", "c")]
    panel = player.ListPanel()
    try:
        panel.show_list(files, 1)
        assert panel.items.count() == 3 and panel.items.item(1).text() == "2.  b.mp4"
        assert panel.count.text() == "3 files" and panel.filter.isHidden() and not panel.model.grouped
    finally:
        panel.close()


@needs_reelport
def test_channels_play_live_switch_and_a_dead_one_says_so(app, settings, channels):
    p, session = _open(app, f"{channels.base}/list.m3u8", settings)
    try:
        # the list's channels in the playlist, in their groups; the panel opens on them; the first plays, muted
        assert pump(app, lambda: len(p.playlist) == 4 and p.state == rp.State.PLAYING, 20), (p.error, len(p.playlist))
        assert session.muted
        assert [i.label for i in p.playlist.items] == ["Channel One", "Nothing Answers", "Channel Two", "Not Found"]
        assert p.list_panel is not None and p.list_panel.isVisible() and p.list_panel.model.grouped
        assert str(p.path) == f"{channels.base}/live/one.ts" and p.on_air
        # live: "Live" where the length goes, the line greyed and not taken, the speed stays normal
        assert pump(app, lambda: p.bar.time_text.endswith("/ Live"), 5), p.bar.time_text
        assert not p.bar.seekbar.isEnabled() and not p.bar.speed.isEnabled()
        p.set_speed(2.0)
        assert p.speed == 1.0 and session.speed == 1.0
        before = p.now_position()
        p.seek_to(0.0)
        assert pump(app, lambda: p.now_position() > before + 0.3, 3)
        # nothing the list names was fetched but what was played: no logo, no guide
        assert "/logo/one.png" not in channels.log and "/guide.xml" not in channels.log
        # Next skips nothing: the dead channel says so, and the one after it isn't started
        t0 = time.monotonic()
        p.next_file()
        assert pump(app, lambda: bool(p.error), 15), p.state
        assert p.playlist.index == 1 and "Refused" in p.error, p.error
        assert p.panel.title == "This channel isn't answering", p.panel.title
        # nothing plays: no "Live", nothing to seek or to speed up
        assert not p.bar.seekbar.isEnabled() and not p.bar.speed.isEnabled() and not p.on_air
        assert p.bar.time_text == "0:00 / 0:00" and p.duration == p.bar.seekbar.duration == 0.0, p.bar.time_text
        time.sleep(1.0)
        app.processEvents()
        assert p.playlist.index == 1  # not moved on
        assert "no answer" in p.list_panel.items.item(p.list_panel.model.row_of_entry(1)).text()
        # Next again: the second channel, then Previous back past the dead one by a double-click on the first
        # (loaded_now sets OPENING: PLAYING after it is the new channel's first picture)
        t0 = time.monotonic()
        p.next_file()
        assert pump(app, lambda: p.last_open >= t0 and p.state == rp.State.PLAYING and str(p.path).endswith("/two.ts"), 15), p.error
        switch = time.monotonic() - t0
        assert not p.error and p.playlist.index == 2
        lp = p.list_panel
        t1 = time.monotonic()
        lp.items.itemDoubleClicked.emit(lp.items.item(lp.model.row_of_entry(0)))
        assert pump(app, lambda: p.last_open >= t1 and p.state == rp.State.PLAYING and str(p.path).endswith("/one.ts"), 15), p.error
        # a channel not found says so too
        p.play_index(3)
        assert pump(app, lambda: bool(p.error), 15)
        assert "Not found" in p.error and p.playlist.index == 3
        # an address refused before anything of it opened: the length and place of what played before go too
        p.on_air, p.position, p.duration = True, 30.0, 60.0
        p.bar.seekbar.set_times(30.0, 60.0)
        p.address_failed("gone")
        assert p.bar.time_text == "0:00 / 0:00" and p.bar.seekbar.duration == 0.0, p.bar.time_text
        # Recent keeps the list once, never its channels
        files = [str(x) for x in recent.items(settings)]
        assert files.count(f"{channels.base}/list.m3u8") == 1 and not any("/live/" in f for f in files), files
        print(f"channel switch (live TS over HTTP, Next): {switch:.2f} s")
        assert switch < 5.0
    finally:
        close_player(app, p, session)
