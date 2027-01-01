"""An address that turns out to be a list (an IPTV provider's, a station's) is read and its first entry opened by
quickplay.Follow while Qt still loads. Whenever the player's window comes, before the list has answered, while its
first entry is opened or long after, the playlist holds the entries, the first plays, and exactly one of the two
opened it. A server of the test's own on 127.0.0.1; nothing else is reached."""

import contextlib
import socket
import threading
import time

import pytest

from latheport import player, quickplay

from .test_player import close_player, needs_reelport, own_window, pump, rp
from .test_player13f import Channels, app, channels, settings  # noqa: F401 - fixtures

KEY = r"Software\Latheport-test\none"


def _start(url: str):
    s = quickplay.start(url, extra_flags=quickplay.HIDDEN | quickplay.START_MUTED, key=KEY)
    assert s is not None and s.handle and not s.error
    return s


def _window(s, settings):  # noqa: F811
    session = rp.Player.adopt(s.handle)
    return player.Player(session, s.path, settings=settings, host=own_window(session), error=s.error, items=s.items), session


class Fresh(Channels):
    """The same channels on a port of its own: reelport keeps an address's connection a few seconds, so one test's
    would serve the next."""

    def __init__(self, like: Channels):
        self.ts, self.stop, self.log, self.rate = like.ts, False, [], like.rate
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.base = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()


@needs_reelport
@pytest.mark.parametrize("wait", [0.0, 0.004, 0.02, 0.1, 1.5])
def test_the_first_channel_plays_whenever_the_window_comes(app, settings, channels, wait):  # noqa: F811
    srv = Fresh(channels)
    s = _start(f"{srv.base}/list.m3u8")
    time.sleep(wait)
    before = list(srv.log)
    p, session = _window(s, settings)
    try:
        assert pump(app, lambda: len(p.playlist) == 4 and p.state == rp.State.PLAYING, 20), (p.error, len(p.playlist))
        assert [i.label for i in p.playlist.items] == ["Channel One", "Nothing Answers", "Channel Two", "Not Found"]
        assert str(p.path) == f"{srv.base}/live/one.ts" and p.on_air and p.playlist.index == 0
        assert p.path.label == "Channel One" and session.muted and not p.error
        # what came before the window (the list's own "this is a list") changes nothing once it plays
        pump(app, lambda: False, 1.0)
        assert p.state == rp.State.PLAYING and not p.error and len(p.playlist) == 4
        assert srv.log.count("/live/one.ts") == 1 and srv.log.count("/list.m3u8") == 1, srv.log
        assert wait < 1 or "/live/one.ts" in before, before  # asked for long before the window
    finally:
        close_player(app, p, session)
        srv.close()
    assert not quickplay.FOLLOWS


@needs_reelport
@pytest.mark.parametrize("wait", [0.0, 0.1, 1.5])
@pytest.mark.parametrize("first,said", [("{BASE}/gone.ts", "Not found"), ("rtsp://user:secret@127.0.0.1:9/cam", "Refused")])
def test_a_first_channel_that_fails_says_so_and_a_camera_is_left_to_the_window(app, settings, channels, monkeypatch, first, said, wait):  # noqa: F811
    from . import test_player13f
    monkeypatch.setattr(test_player13f, "LIST", "#EXTM3U\n#EXTINF:-1 group-title=\"G\",First\n" + first
                        + "\n#EXTINF:-1 group-title=\"G\",Second\n{BASE}/live/two.ts\n")
    srv = Fresh(channels)
    s = _start(f"{srv.base}/list.m3u8")
    time.sleep(wait)
    p, session = _window(s, settings)
    try:
        assert pump(app, lambda: bool(p.error), 20), (p.state, len(p.playlist))
        assert said.lower() in p.error.lower(), p.error
        assert p.panel.title == "This channel isn't answering" and len(p.playlist) == 2 and p.playlist.index == 0
        assert not any("secret" in str(i) for i in [p.path, p.error, *p.playlist.items]) and "/live/two.ts" not in srv.log
        # the window goes on as ever: the next channel plays
        p.next_file()
        assert pump(app, lambda: p.state == rp.State.PLAYING and str(p.path).endswith("/two.ts"), 15), p.error
    finally:
        close_player(app, p, session)
        srv.close()


@needs_reelport
def test_a_first_channel_that_fails_before_its_list_is_told_of(app, settings, channels, monkeypatch):  # noqa: F811
    """The first channel's failure can overtake the word that the address was a list: it is still the channel that isn't
    answering, in a playlist of them, not the list's address that can't be opened."""
    from . import test_player13f
    monkeypatch.setattr(test_player13f, "LIST", "#EXTM3U\n#EXTINF:-1 group-title=\"G\",First\n{BASE}/gone.ts"
                        "\n#EXTINF:-1 group-title=\"G\",Second\n{BASE}/live/two.ts\n")
    real = quickplay.Follow.follow

    def slowly(self):
        real(self)
        time.sleep(1.5)
    monkeypatch.setattr(quickplay.Follow, "follow", slowly)
    srv = Fresh(channels)
    s = _start(f"{srv.base}/list.m3u8")
    end = time.monotonic() + 10
    while not quickplay.FOLLOWS[s.handle].reading and time.monotonic() < end:
        time.sleep(0.002)
    p, session = _window(s, settings)
    try:
        assert pump(app, lambda: session.state == rp.State.ERROR and "/gone.ts" in srv.log, 5)
        assert len(p.playlist) == 1  # not told of yet, or nothing is tested
        assert pump(app, lambda: bool(p.error), 10)
        assert p.panel.title == "This channel isn't answering" and "not found" in p.error.lower(), (p.panel.title, p.error)
        assert len(p.playlist) == 2 and str(p.path).endswith("/gone.ts") and srv.log.count("/gone.ts") == 1, srv.log
        p.next_file()
        assert pump(app, lambda: p.state == rp.State.PLAYING and str(p.path).endswith("/two.ts"), 15), p.error
        assert not p.error
    finally:
        close_player(app, p, session)
        srv.close()


@needs_reelport
@pytest.mark.parametrize("wait", [0.0, 1.0])
def test_an_address_that_is_no_list_is_left_alone(app, settings, channels, wait):  # noqa: F811
    srv = Fresh(channels)
    s = _start(f"{srv.base}/live/one.ts")
    time.sleep(wait)
    p, session = _window(s, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 15), p.error
        assert len(p.playlist) == 1 and not p.following and srv.log == ["/live/one.ts"], srv.log
    finally:
        close_player(app, p, session)
        srv.close()


@needs_reelport
@pytest.mark.parametrize("wait", [0.0, 0.8])
def test_a_list_with_nothing_to_play_says_so_once(app, settings, channels, monkeypatch, wait):  # noqa: F811
    from . import test_player13f
    monkeypatch.setattr(test_player13f, "LIST", "#EXTM3U\n#EXTINF:-1,Local\nC:\\nothing\\here.mp4\n")
    srv = Fresh(channels)
    s = _start(f"{srv.base}/list.m3u8")
    time.sleep(wait)
    p, session = _window(s, settings)
    try:
        assert pump(app, lambda: bool(p.error), 10), p.state
        assert "can't be played" in p.error, p.error
        n = srv.log.count("/list.m3u8")
        pump(app, lambda: False, 0.5)
        assert srv.log.count("/list.m3u8") == n and len(p.playlist) == 1
    finally:
        close_player(app, p, session)
        srv.close()


class Slow(Fresh):
    """Answers the paths in `waits` only after so many seconds."""

    def __init__(self, like: Channels, **waits: float):
        self.waits = {f"/{k}": v for k, v in waits.items()}
        super().__init__(like)

    def _serve(self, c: socket.socket) -> None:
        with contextlib.suppress(OSError, IndexError):
            time.sleep(self.waits.get(c.recv(4096, socket.MSG_PEEK).split(b" ")[1].decode(), 0))
        super()._serve(c)


def standstill(app, until, timeout: float = 15.0) -> float:  # noqa: F811
    """The longest the window took no input for until `until` came true (it must)."""
    worst, last, end = 0.0, time.perf_counter(), time.monotonic() + timeout
    while not until():
        assert time.monotonic() < end
        app.processEvents()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        time.sleep(0.002)
    return worst


@needs_reelport
@pytest.mark.parametrize("path", ["live/two.ts", "list.m3u8"])
def test_a_slow_address_holds_nothing_up(app, settings, channels, path):  # noqa: F811
    """The window and its controls come before the server has said a word, take input all the while, and show what the
    address is once it has."""
    srv = Slow(channels, **{path: 1.5})
    t0 = time.perf_counter()
    s = _start(f"{srv.base}/{path}")
    p, session = _window(s, settings)
    came = time.perf_counter() - t0
    try:
        assert came < 0.75, came
        assert not p.error and p.state != rp.State.PLAYING
        assert standstill(app, lambda: p.state == rp.State.PLAYING and p.on_air) < 0.5
        assert time.perf_counter() - t0 >= 1.5  # the control: the server did think that long
        assert srv.log.count(f"/{path}") == 1, srv.log
    finally:
        close_player(app, p, session)
        srv.close()


@needs_reelport
def test_a_channel_that_doesnt_answer_is_left_at_once(app, settings, channels):  # noqa: F811
    """Another channel, or closing, while a server is still thinking: neither waits for it."""
    srv = Slow(channels, **{"live/one.ts": 8.0})
    s = _start(f"{srv.base}/list.m3u8")
    t0 = time.perf_counter()
    p, session = _window(s, settings)
    closed = False
    try:
        assert pump(app, lambda: len(p.playlist) == 4 and "/live/one.ts" in str(p.path), 10)
        pump(app, lambda: False, 0.3)
        assert p.state != rp.State.PLAYING and time.perf_counter() - t0 < 4  # half of what the server takes
        t0 = time.perf_counter()
        p.play_index(2)
        assert standstill(app, lambda: p.state == rp.State.PLAYING and str(p.path).endswith("/two.ts")) < 0.5
        assert time.perf_counter() - t0 < 3
        srv.waits["/live/one.ts"] = 8.0
        t0 = time.perf_counter()
        p.play_index(0)
        pump(app, lambda: False, 0.5)
        assert p.state != rp.State.PLAYING and time.perf_counter() - t0 < 3  # the window went on all the while
        t0 = time.perf_counter()
        close_player(app, p, session)
        closed = True
        assert time.perf_counter() - t0 < 3
    finally:
        if not closed:
            close_player(app, p, session)
        srv.close()
