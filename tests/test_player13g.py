"""Stage 13g of the player: RTSP cameras. A camera of the test's own on 127.0.0.1 (tests/rtsp_camera.py; nothing else
is ever reached) sends H.264 and a G.711 tone; the player takes rtsp:// from Open address, a paste, a drop, the
command line and lists, plays it muted with "Live" and no seeking or speed, asks for a password when the camera wants
one (Basic only with the user's tick) and keeps it in memory only: never in the settings, Recent, the window title
or an error. A camera that stops answering is reconnected and the bar says so. Each check has a control that must
fail."""

import ctypes
import os
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QMimeData, QSettings, QUrl

from latheport import engines, player, playlist, quickplay, recent

from .rtsp_camera import PASSWORD, USER, Camera
from .test_player import close_player, needs_reelport, own_window, pump, rp
from .test_player7b import _ffmpeg


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


@pytest.fixture(scope="module")
def pictures(tmp_path_factory):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    out = tmp_path_factory.mktemp("rtsp") / "cam.h264"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4", "-c:v", "libx264", "-g", "15", "-bf", "0",
            "-pix_fmt", "yuv420p", "-x264-params", "aud=1:repeat-headers=1", "-f", "h264", str(out))
    return out


@pytest.fixture
def camera(pictures):
    cams: list[Camera] = []

    def make(auth=None) -> Camera:
        cams.append(Camera(pictures, auth))
        return cams[-1]

    yield make
    for c in cams:
        c.close()


def _open(url: str, settings):
    s = quickplay.start(url, extra_flags=quickplay.HIDDEN | quickplay.START_MUTED, key=r"Software\Latheport-test\none")
    assert s is not None and not s.handed_over
    session = rp.Player.adopt(s.handle) if s.handle else rp.Player(None, hidden=True, host_input=True)
    p = player.Player(session, s.path, settings=settings, host=own_window(session), error=s.error, items=s.items,
                      credentials=getattr(s, "credentials", None))
    return p, session


def _kept_text(p, settings) -> str:
    """Everything the player keeps or shows: the settings file, Recent, the window's title, the bar, the error."""
    settings.sync()
    ini = Path(settings.fileName()).read_text(encoding="utf-8", errors="replace") if Path(settings.fileName()).is_file() else ""
    title = ""
    if p.video:
        buf = ctypes.create_unicode_buffer(512)
        ctypes.windll.user32.GetWindowTextW(p.video, buf, 512)
        title = buf.value
    return "\n".join([ini, " ".join(str(x) for x in recent.items(settings)), title, p.bar.name_text, p.bar.notice_text,
                      p.error, p.error_text, str(p.path)])


# ---------------------------------------------------------------- rtsp:// wherever an address goes

def test_rtsp_addresses_are_taken_and_kept_without_their_password(tmp_path, settings):
    url = f"rtsp://{USER}:{PASSWORD}@127.0.0.1:9/live/cam1"
    assert quickplay.is_url(url) and quickplay.is_url(" RTSP://h/x") and quickplay.is_rtsp("rtsps://h/x")
    assert quickplay.split_credentials(url) == ("rtsp://127.0.0.1:9/live/cam1", USER, PASSWORD)
    assert quickplay.split_credentials("rtsp://a:p%40ss@h:554/x?y=1") == ("rtsp://h:554/x?y=1", "a", "p@ss")
    assert quickplay.split_credentials("rtsp://h/x@y") == ("rtsp://h/x@y", "", "")  # an @ in the path isn't one
    a = playlist.item("rtsp://127.0.0.1:9/live/cam1")
    assert isinstance(a, playlist.Address) and a.name == "cam1"
    # a drop and a paste
    md = QMimeData()
    md.setUrls([QUrl("rtsp://127.0.0.1:9/live/cam1")])
    assert player.dropped(md) == ["rtsp://127.0.0.1:9/live/cam1"]
    md = QMimeData()
    md.setText("rtsp://127.0.0.1:9/live/cam2\nnot a link")
    assert player.dropped(md) == ["rtsp://127.0.0.1:9/live/cam2"]
    # lists keep camera entries now (the control: mms is still left out)
    lst = tmp_path / "cams.m3u"
    lst.write_text("#EXTM3U\nrtsp://127.0.0.1:9/a\nmms://127.0.0.1/old.wmv\n", encoding="utf-8")
    items, skipped = playlist.read_m3u(lst)
    assert items == ["rtsp://127.0.0.1:9/a"] and skipped == 1
    # Recent keeps the address without the user and password; the control: the address itself is kept
    recent.add(settings, url)
    kept = [str(x) for x in recent.items(settings)]
    assert kept == ["rtsp://127.0.0.1:9/live/cam1"]
    settings.sync()
    assert PASSWORD not in Path(settings.fileName()).read_text(encoding="utf-8")


def test_the_password_box_needs_a_user_and_basics_tick(app):
    from latheport.camerabox import PasswordBox
    b = PasswordBox("cam1", basic=True)
    ok = b.ok
    assert not ok.isEnabled()
    b.user.setText("cam")
    assert not ok.isEnabled()  # Basic: not without the tick
    b.basic.setChecked(True)
    assert ok.isEnabled()
    b.password.setText("x")
    assert b.answer() == ("cam", "x", True) and b.password.echoMode() == b.password.EchoMode.Password
    assert "readable on the network" in b.basic.text() and b.basic_why.text().count(".") == 1  # one plain sentence
    b.deleteLater()
    # the control: a camera that offers Digest has no tick to give
    d = PasswordBox("cam1", user="cam")
    assert d.ok.isEnabled() and not d.basic.isVisibleTo(d)
    assert d.answer()[2] is False
    d.deleteLater()


# ---------------------------------------------------------------- a camera playing

@needs_reelport
def test_a_camera_plays_live_muted_and_its_password_is_kept_nowhere(app, settings, camera):
    cam = camera("digest")
    url = cam.url.replace("rtsp://", f"rtsp://{USER}:{PASSWORD}@")
    p, session = _open(url, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 20), (p.error, p.error_text)
        assert session.muted and str(p.path) == cam.url
        # live: "Live" where the length goes, the line greyed, the speed stays normal
        assert pump(app, lambda: p.bar.time_text.endswith("/ Live"), 5), p.bar.time_text
        assert p.on_air and not p.bar.seekbar.isEnabled() and not p.bar.speed.isEnabled()
        p.set_speed(2.0)
        assert p.speed == 1.0 and session.speed == 1.0
        st = session.stats()
        r = st["hls"]["rtsp"]
        assert (r["video"], r["sound"], r["auth"], r["transport"]) == ("H.264", "G.711 mu-law", "digest MD5", "tcp"), r
        assert p.credentials == {cam.url: (USER, PASSWORD, False)}  # in memory, for this window
        kept = _kept_text(p, settings) + repr(st)
        assert cam.url in kept  # the control: the address is there (Recent, the title's name)
        assert PASSWORD not in kept and USER + ":" not in kept, "never saved or shown"
        assert PASSWORD not in "".join(cam.heads), "never sent readable (Digest)"
    finally:
        close_player(app, p, session)


@needs_reelport
def test_the_camera_asks_the_box_shows_a_wrong_password_asks_again_and_nothing_is_stored(app, settings, camera):
    cam = camera("digest")
    p, session = _open(cam.url, settings)
    asked: list[tuple] = []
    answers = [(USER, "wrong-one-13g", False), (USER, PASSWORD, False)]

    def box(name, user, refused, basic):
        asked.append((name, user, refused, basic))
        return answers.pop(0) if answers else None
    p.password_box = box
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 25), (p.error, asked)
        assert asked == [("cam", "", False, False), ("cam", USER, True, False)], asked
        kept = _kept_text(p, settings)
        assert PASSWORD not in kept and "wrong-one-13g" not in kept
        # the control for the search: a password planted in the settings is found by it
        settings.setValue("planted", PASSWORD)
        assert PASSWORD in _kept_text(p, settings)
        settings.remove("planted")
        # Cancel: the window says why, nothing is played
        p.credentials.clear()
        cam2 = camera("digest")
        p.open_paths([cam2.url], play=True)
        assert pump(app, lambda: bool(p.error), 15), p.state
        assert "needs a user name and password" in p.error and len(asked) == 3
    finally:
        close_player(app, p, session)


@needs_reelport
def test_basic_is_sent_only_after_the_tick(app, settings, camera):
    cam = camera("basic")
    p, session = _open(cam.url, settings)
    asked: list[tuple] = []
    answers = [(USER, PASSWORD, True)]

    def box(name, user, refused, basic):
        asked.append((name, user, refused, basic))
        return answers.pop(0) if answers else None
    p.password_box = box
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 25), (p.error, asked)
        assert asked == [("cam", "", False, True)]  # the box came with the tick
        assert session.stats()["hls"]["rtsp"]["auth"] == "basic"
        # the control: before the tick nothing was sent with a password
        first = cam.schemes.index("Basic")
        assert all(s == "" for s in cam.schemes[:first])
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_camera_that_stops_answering_is_reconnected_and_the_bar_says_so(app, settings, camera):
    cam = camera()
    cam.quiet_after = 2.0
    p, session = _open(cam.url, settings)
    notices: list[str] = []
    real = p.notice
    p.notice = lambda text: (notices.append(text), real(text))[1]
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING, 20), p.error
        cam.refuse_next = 2  # the first two tries are turned away: about 1.5 s of "reconnecting"
        t0 = time.monotonic()
        assert pump(app, lambda: any("reconnecting" in n for n in notices), 15), notices
        assert pump(app, lambda: "The camera is back" in notices, 15), notices
        back = time.monotonic() - t0
        st = session.stats()["hls"]["rtsp"]
        assert st["reconnects"] == 1 and st["state"] == "playing" and cam.sessions == 2, st
        assert "6 tries over about 15 s" in next(n for n in notices if "reconnecting" in n)
        assert not p.error and p.state == rp.State.PLAYING
        print(f"camera quiet after 2 s: reconnecting shown, back {back:.1f} s later")
    finally:
        close_player(app, p, session)
