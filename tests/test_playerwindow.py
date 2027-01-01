"""The player in a window of Latheport's own (playerwindow.py), as it is on Linux: reelport opens none and hands its
pictures over, Qt paints them, and the bar and panels are parts of the window. Run on Windows too: it needs no screen."""

import subprocess

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QImage, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QWidget

from .conftest import needs
from .test_player import (  # noqa: F401 - fixtures
    app,
    needs_reelport,
    pump,
    rp,
    samples,
    settings,
)

pytestmark = [needs_reelport, needs("ffmpeg")]


class Open:
    """One player in its own window."""

    def __init__(self, app, path, settings, **more):  # noqa: F811
        from latheport import player, playerwindow
        self.app = app
        self.session = rp.Player(str(path), host_frames=True, muted=True, **more)
        assert not self.session.window
        self.host = playerwindow.VideoWindow(self.session)
        self.host.show()
        self.p = player.Player(self.session, str(path), settings=settings, host=self.host)
        self.closed = []
        self.p.closed.connect(lambda: self.closed.append(True))

    def wait(self, until, timeout=10.0):
        return pump(self.app, until, timeout)

    def end(self):
        self.p.finish()
        self.session.on_event(None)
        self.session.close()
        self.host.deleteLater()
        self.app.processEvents()


@pytest.fixture
def opening(app, settings):  # noqa: F811
    made = []

    def make(path, **more):
        made.append(Open(app, path, settings, **more))
        return made[-1]
    yield make
    for o in made:
        o.end()


@pytest.fixture
def film(tmp_path):
    """4 s, 320 x 180, four quarters of different colours (upside down or mirrored would show), a second's sound."""
    out = tmp_path / "film.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    ("color=red:s=160x90:r=25:d=4[a];color=lime:s=160x90:r=25:d=4[b];color=blue:s=160x90:r=25:d=4[c];"
                     "color=white:s=160x90:r=25:d=4[d];[a][b]hstack[t];[c][d]hstack[u];[t][u]vstack"),
                    "-f", "lavfi", "-i", "sine=440:d=4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-g", "25", str(out)], check=True)
    return out


def quarters(img: QImage, at) -> list[str]:
    """The main colour in the middle of each quarter of `at`."""
    out = []
    for fy in (0.25, 0.75):
        for fx in (0.25, 0.75):
            c = img.pixelColor(round(at.x() + at.width() * fx), round(at.y() + at.height() * fy))
            v = (c.red(), c.green(), c.blue())
            out.append("".join(n for n, x in zip("rgb", v, strict=True) if x > 128))
    return out


def test_the_picture_is_painted_where_it_belongs_whatever_the_windows_shape(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.host.taken >= 3 and o.p.state == rp.State.PLAYING)
    assert (o.host.width(), o.host.height()) == (360, 200)  # the video is smaller than the smallest window
    o.p.toggle()
    assert o.wait(lambda: o.p.state == rp.State.PAUSED)
    for size in ((640, 360), (900, 300), (300 + 60, 500)):
        o.host.resize(*size)
        o.wait(lambda: False, 0.1)
        o.p.bar.hide()
        shown = QImage(*size, QImage.Format_RGB32)
        shown.fill(Qt.magenta)  # (what isn't painted shows)
        o.host.render(shown)
        at = o.host.picture_rect()
        assert abs(at.width() / at.height() - 16 / 9) < 0.02 and (at.width() == size[0] or at.height() == size[1])
        assert quarters(shown, at) == ["r", "g", "b", "rgb"], size
        if at.x() > 2:  # the bars beside it are black
            assert shown.pixelColor(at.x() // 2, 5).lightness() == shown.pixelColor(size[0] - 3, size[1] - 3).lightness() == 0
        assert o.p.client_rect() == (0, 0, *size)


def test_the_window_takes_a_videos_size_once_and_no_more_than_the_screen_has(opening, tmp_path):
    big = tmp_path / "big.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=2560x1440:r=5:d=2", "-c:v", "libx264",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(big)], check=True)
    o = opening(big)
    assert o.wait(lambda: o.host.sized)
    free = o.host.screen().availableGeometry()
    assert o.host.width() <= free.width() * 0.8 + 1 and o.host.height() <= free.height() * 0.8 + 1
    assert abs(o.host.width() / o.host.height() - 16 / 9) < 0.02
    o.host.resize(500, 400)
    o.wait(lambda: False, 0.4)
    assert (o.host.width(), o.host.height()) == (500, 400)  # the user's size stays


def test_the_bar_and_panels_are_parts_of_the_window_and_take_no_keys_from_it(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING and o.p.bar.isVisible())
    o.p.set_list(True)
    parts = [o.p.bar, o.p.panel, o.p.sound_note, o.p.list_panel]
    assert all(w.parentWidget() is o.host and not w.isWindow() for w in parts)
    keys = [w for part in parts for w in part.findChildren(QWidget) if w.focusPolicy() != Qt.NoFocus]
    assert keys and all(isinstance(w, QLineEdit) for w in keys)
    o.host.resize(800, 450)
    o.wait(lambda: False, 0.1)
    b = o.p.bar.geometry()
    assert o.host.rect().contains(b) and b.bottom() < 449 and abs(b.center().x() - 400) <= 1
    assert o.host.rect().contains(o.p.list_panel.geometry())


def test_keys_clicks_the_wheel_and_drops_do_what_they_do_in_reelports_window(opening, film, monkeypatch, tmp_path):
    o = opening(film)
    p, s, host = o.p, o.session, o.host
    assert o.wait(lambda: p.state == rp.State.PLAYING)
    QTest.keyClick(host, Qt.Key_Space)
    assert o.wait(lambda: p.state == rp.State.PAUSED)
    QTest.keyClick(host, Qt.Key_End)
    QTest.keyClick(host, Qt.Key_Home)
    assert o.wait(lambda: s.position < 0.1)
    s.seek(2.0)
    assert o.wait(lambda: abs(s.position - 2.0) < 0.1 and abs(host.seconds - 2.0) < 0.05), (s.position, host.seconds)
    QTest.keyClick(host, Qt.Key_Down)
    assert s.volume == pytest.approx(0.95)
    wheel = QWheelEvent(QPointF(50, 50), QPointF(50, 50), QPoint(), QPoint(0, -240), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    host.wheelEvent(wheel)
    assert s.volume == pytest.approx(0.85)
    muted = s.muted
    QTest.keyClick(host, Qt.Key_M)
    assert s.muted != muted
    QTest.keyClick(host, Qt.Key_F)
    assert o.wait(lambda: host.isFullScreen() and p.fullscreen and p.bar.full.icon == "window")
    QTest.keyClick(host, Qt.Key_Escape)
    assert o.wait(lambda: not host.isFullScreen() and not p.fullscreen and p.bar.full.icon == "full")
    QTest.mouseDClick(host, Qt.LeftButton, pos=QPoint(40, 40))
    assert o.wait(lambda: host.isFullScreen())
    p.toggle_fullscreen()
    assert o.wait(lambda: not host.isFullScreen())
    asked = []
    monkeypatch.setattr(p, "show_menu", lambda at=None: asked.append(at))
    monkeypatch.setattr(p, "open_dropped", lambda files: asked.append(files))

    class Drop:
        def mimeData(self):
            m = QMimeData()
            m.setUrls([QUrl.fromLocalFile(str(film)), QUrl("https://example.invalid/a.mp4")])
            return m

        def acceptProposedAction(self):
            asked.append("taken")
    host.dropEvent(Drop())
    assert asked[0] == "taken" and [f.replace("\\", "/") for f in asked[1]] == [str(film).replace("\\", "/")]


@pytest.mark.sound_output
def test_a_song_shows_the_visualizer_painted_by_qt(opening, tmp_path):
    song = tmp_path / "song.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=1000:d=30", "-af", "volume=12dB", str(song)], check=True)
    o = opening(song)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING and o.p.panel.isVisible() and o.p.bar.isVisible())
    view = o.p.panel.visual
    assert o.p.panel.geometry() == o.host.rect() and o.p.panel.visual_shown() and not view.testAttribute(Qt.WA_NativeWindow)
    assert o.wait(lambda: view.feed.shown >= 10)

    def bars() -> list[int]:
        """The columns of the view where a bar stands higher than a third of it."""
        img = view.grab().toImage()
        return [x for x in range(img.width()) if (c := img.pixelColor(x, img.height() * 2 // 3)).red() - c.blue() > 50]
    # 1 kHz is the middle of the spectrum
    assert o.wait(lambda: bars()), "no bar"
    at = bars()
    assert abs(sum(at) / len(at) - view.width() / 2) < view.width() * 0.08, at
    assert view.feed.image.width() == round(view.width() * view.devicePixelRatioF())
    # paused it rests; a change is drawn all the same
    o.p.toggle()
    assert o.wait(lambda: o.p.state == rp.State.PAUSED)
    o.wait(lambda: False, 0.4)
    n = view.feed.shown
    o.wait(lambda: False, 0.5)
    assert view.feed.shown == n
    o.p.set_visualizer("levels")
    assert o.wait(lambda: view.feed.shown > n) and view.feed.shown <= n + 2
    # hidden it isn't drawn at all
    o.p.toggle()
    assert o.wait(lambda: view.feed.shown > n + 10)
    view.hide()
    o.wait(lambda: False, 0.3)
    n = view.feed.shown
    o.wait(lambda: False, 0.4)
    assert view.feed.shown == n
    view.show()
    assert o.wait(lambda: view.feed.shown > n + 3)
    o.p.set_visualizer("off")
    o.wait(lambda: False, 0.3)
    n = view.feed.shown
    o.wait(lambda: False, 0.4)
    assert view.feed.shown == n and not o.p.panel.visual_shown()
    # the bar lies over the panel
    assert o.host.childAt(o.p.bar.geometry().center()) is not None
    top = o.host.childAt(o.p.bar.geometry().center())
    assert top is o.p.bar or o.p.bar.isAncestorOf(top)


def test_the_mini_player_and_back(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING and o.host.sized)
    o.host.resize(700, 500)
    before = o.host.geometry()
    o.p.set_mini(True)
    o.wait(lambda: False, 0.2)
    from latheport import player
    free = o.host.screen().availableGeometry()
    g = o.host.geometry()
    assert g.width() == player.MINI_W and abs(g.width() / g.height() - 16 / 9) < 0.03
    assert free.contains(g) and free.right() - g.right() <= player.MARGIN + 1 and o.host.windowFlags() & Qt.WindowStaysOnTopHint
    taken = o.host.taken
    assert o.host.isVisible() and o.wait(lambda: o.host.taken > taken)  # it plays on
    o.p.set_mini(False)
    o.wait(lambda: False, 0.2)
    assert o.host.geometry() == before and not o.host.windowFlags() & Qt.WindowStaysOnTopHint and o.host.isVisible()


def test_the_pointer_and_the_bar_rest_while_it_plays_and_come_back(opening, film, monkeypatch):
    o = opening(film)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING)
    monkeypatch.setattr(o.p.bar, "underMouse", lambda: False)
    o.p.idle.setInterval(150)
    o.p.activity()
    assert o.wait(lambda: not o.p.bar.isVisible(), 3) and o.host.cursor().shape() == Qt.BlankCursor
    at = QPointF(30, 30)
    o.host.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, at, at, Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert o.p.bar.isVisible() and o.host.cursor().shape() != Qt.BlankCursor


def test_the_eyedropper_reads_the_pixel_under_it(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.host.taken >= 1 and o.p.state == rp.State.PLAYING)
    o.host.resize(640, 360)
    assert o.p.start_dropper()
    assert o.p.dropper.parentWidget() is o.host and o.p.dropper.geometry() == o.host.rect()
    assert o.wait(lambda: o.p.state == rp.State.PAUSED)
    got = [o.p.dropper_pixel(x, y) for x, y in ((160, 90), (480, 90), (160, 270), (480, 270))]
    assert [g[:2] for g in got] == [(80, 45), (240, 45), (80, 135), (240, 135)]
    assert ["".join(n for n, v in zip("rgb", g[2], strict=True) if v > 128) for g in got] == ["r", "g", "b", "rgb"]
    # the pointer's place in the window is the client's, on a screen of any scale; the bar stays over the eyedropper
    at = []
    o.p.dropper_at = lambda x, y: at.append((x, y))
    o.p.dropper.devicePixelRatioF = lambda: 1.5
    where = QPointF(200, 100)
    o.p.dropper.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, where, where, Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert at == [(200.0, 100.0)]
    o.p.show_controls()
    o.p.place()
    top = o.host.childAt(o.p.bar.geometry().center())
    assert top is o.p.bar or o.p.bar.isAncestorOf(top)


def test_nothing_laid_over_the_picture_takes_it_out(opening, film):
    """The see-through windows of the player clear themselves first; here that would leave black in the picture."""
    o = opening(film)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING and o.host.taken >= 1 and o.p.bar.isVisible())
    o.host.resize(640, 360)
    assert o.p.start_dropper()
    o.p.show_menu_pad()
    assert o.wait(lambda: o.p.state == rp.State.PAUSED)
    o.p.show_controls()
    shown = o.host.grab().toImage()
    assert o.p.bar.isVisible() and quarters(shown, o.host.rect().adjusted(0, 0, 0, -80)) == ["r", "g", "b", "rgb"]
    # the bar's rounded corners show the picture: blue on the left, white on the right
    b = o.p.bar.geometry()
    left, right = shown.pixelColor(b.left(), b.bottom()), shown.pixelColor(b.right(), b.bottom())
    assert left.blue() > 128 > left.red() and right.red() > 128 and right.blue() > 128
    # the control: the bar itself covers what is under it
    assert shown.pixelColor(b.center().x(), b.top() + 3) != shown.pixelColor(b.center().x(), b.top() - 6)


def test_a_dvd_menus_window_lies_under_the_bar(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.p.bar.isVisible())
    o.p.show_menu_pad()  # made after the bar, so Qt lays it on top
    assert o.p.menu_pad.isVisible() and o.p.menu_pad.geometry() == o.host.rect()
    top = o.host.childAt(o.p.bar.geometry().center())
    assert top is o.p.bar or o.p.bar.isAncestorOf(top)
    assert o.host.childAt(QPoint(5, 5)) is o.p.menu_pad


def test_subtitles_are_lifted_over_the_bar_in_the_pictures_own_pixels(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.host.taken >= 1)
    o.host.resize(640, 360)
    # twice the video's size: 100 pixels up in the window are 50 in the picture (180 lines)
    assert o.host.image.height() == 180 and o.host.frame_lift(100) == 50 and o.host.frame_lift(0) == 0
    o.host.resize(640, 560)  # 100 black pixels under the picture count for nothing
    o.wait(lambda: False, 0.05)
    assert o.host.frame_lift(100) == 0 and o.host.frame_lift(180) == 40


def test_closing_the_window_ends_the_player_once(opening, film):
    o = opening(film)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING)
    assert o.host.windowTitle() == "film.mp4 - Latheport"
    o.p.close_window()
    assert o.closed == [True] and o.p.done and not o.host.isVisible()
    o.p.finish()
    assert o.closed == [True]


def test_another_launch_hands_its_file_to_the_open_player(opening, film, tmp_path):
    """Where reelport has no window, over the player's own channel: the file is taken and played, and the launch ends.
    With no player open it isn't, and the launch plays it itself."""
    import os
    import shutil
    import sys
    import uuid
    from pathlib import Path

    from latheport import instance, player
    name = f"Latheport-test-{uuid.uuid4().hex}"
    second = tmp_path / "the second é.mp4"
    shutil.copy(film, second)
    code = ("import sys; from latheport import instance, quickplay; real = instance.ask; "
            f"instance.ask = lambda c, wait_ms: real(c, {name!r}, wait_ms); "
            "s = quickplay.start(sys.argv[1], extra_flags=quickplay.START_MUTED, key='Latheport-test'); "
            "print(s.handed_over, bool(s.handle), s.error)")

    def launch() -> str:
        child = subprocess.Popen([sys.executable, "-c", code, str(second)], stdout=subprocess.PIPE, text=True,
                                 cwd=str(Path(__file__).resolve().parents[1]), env={**os.environ, "LATHEPORT_QT_PLAYER": "1"})
        assert o.wait(lambda: child.poll() is not None, 30)
        return child.communicate(timeout=5)[0].strip()
    o = opening(film)
    assert o.wait(lambda: o.p.state == rp.State.PLAYING)
    assert launch() == "False True"  # nobody answers yet: its own player
    server = instance.player_server(o.p.remote, name)
    try:
        o.p.last_open -= player.BURST_S + 1  # a launch of its own, not one of several files opened together
        assert launch() == "True False"
        assert o.wait(lambda: str(o.p.path) == str(second) and o.p.state == rp.State.PLAYING), o.p.path
        assert len(o.p.playlist) == 2 and o.host.windowTitle().startswith(second.name)
    finally:
        server.close()


def test_settings_are_read_where_there_is_no_registry(tmp_path, monkeypatch, film):
    import sys

    from PySide6.QtCore import QSettings

    from latheport import quickplay, resume
    monkeypatch.setitem(sys.modules, "winreg", None)  # importing it fails, as off Windows
    s = QSettings(str(tmp_path / "Latheport.conf"), QSettings.IniFormat)
    monkeypatch.setattr(quickplay, "_qt_settings", lambda: QSettings(s.fileName(), QSettings.IniFormat))
    assert quickplay.saved_sound() == (1.0, False) and quickplay.resume_at(str(film)) == 0.0
    s.setValue("player/volume", 35)
    s.setValue("player/muted", 1)
    s.setValue(resume.KEY, resume.remember("", str(film), 600.0, 7200.0))
    s.sync()
    assert quickplay.saved_sound() == (0.35, True) and quickplay.resume_at(str(film)) == 600.0
    s.setValue("player/volume", "loud")
    s.sync()
    assert quickplay.saved_sound() == (1.0, True)


def test_qts_keys_as_the_players():
    from latheport import player, playerwindow
    for key, vk in ((Qt.Key_F, player.VK_F), (Qt.Key_Left, player.VK_LEFT), (Qt.Key_BracketLeft, player.VK_OPEN),
                    (Qt.Key_Equal, player.VK_EQUALS), (Qt.Key_Enter, player.VK_RETURN), (Qt.Key_MediaNext, player.VK_MEDIA_NEXT)):
        assert playerwindow.virtual_key(key) == vk
    known = {v for k, v in vars(player).items() if k.startswith("VK_")}
    ours = set(playerwindow.KEYS.values()) | set(playerwindow.LETTERS.values())
    assert not known - ours, known - ours  # every key the player knows can be pressed here
    assert playerwindow.virtual_key(Qt.Key_CapsLock) == 0
