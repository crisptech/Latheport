"""The player and video whose pixels aren't square (M12, stage 12b-2): reelport draws a DVD, HDV or VCD at its display
shape; the player's own sums that depend on the picture's shape (the mini player's shape, which frame pixel the
eyedropper is over) use that shape too, while screenshots keep the frame's own pixels. And songs end: a playlist of
songs plays on (a song stayed PLAYING at its end, so the next never started)."""

import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6 import QtCore
from PySide6.QtGui import QImage

from .test_player import close_player, needs_reelport, open_player, pump, rp

ROOT = Path(__file__).resolve().parents[1]
FX = ROOT.parent / "reelport" / "reelport" / "fixtures"
# b64.mp4 (64 x 48) copied by FFmpeg with -aspect 16:9: its Matroska display size makes the pixels 4:3, 85 x 48 shown
WIDE = FX / "b64-disp.mkv"
needs_fixture = pytest.mark.skipif(not WIDE.is_file(), reason="reelport's fixtures aren't beside this repository")


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)  # never the user's own


def test_the_eyedropper_finds_the_pixel_on_a_wide_shown_frame(app, tmp_path):
    from latheport import player
    # a 72 x 48 frame whose pixels are 4:3 shows 96 x 48 (2:1): in a 400 x 200 window it fills it
    img = QImage(72, 48, QImage.Format_RGB32)
    img.fill(0)
    img.setPixelColor(18, 10, QtCore.Qt.GlobalColor.green)
    fake = SimpleNamespace(drop_frame=img, drop_shape=(96, 48), client_rect=lambda: (0, 0, 400, 200))
    # window pixel (100, 42) is frame pixel (18, 10) at the display shape
    assert player.Player.dropper_pixel(fake, 100, 42) == (18, 10, (0, 255, 0))
    # the control: at the stored shape (300 x 200, bars left and right) the same window pixel is frame pixel (12, 10)
    fake.drop_shape = (72, 48)
    assert player.Player.dropper_pixel(fake, 100, 42) == (12, 10, (0, 0, 0))
    # no shape known: the frame's own
    fake.drop_shape = (0, 0)
    assert player.Player.dropper_pixel(fake, 100, 42)[:2] == (12, 10)


@needs_reelport
@needs_fixture
def test_the_player_takes_the_display_shape_for_the_mini_player_and_keeps_screenshots_stored(app, settings, tmp_path):
    from latheport import player
    p, session = open_player(app, WIDE, settings)
    try:
        assert pump(app, lambda: session.stats()["shown"] > 0)
        assert p.shown_shape(64, 48) == (85, 48)
        v = next(t for t in session.tracks() if t.kind == player.reelport.TrackKind.VIDEO)
        assert (v.width, v.height, v.display_width, v.display_height, v.sar) == (64, 48, 85, 48, "4:3")
        # the mini player has the shape the picture shows at: 400 wide, 400 * 48 / 85 tall (300 at the stored 4:3)
        _, _, w, h = p.mini_rect()
        r, c = player.wintypes.RECT(), player.wintypes.RECT()
        player.user32.GetWindowRect(p.video, player.ctypes.byref(r))
        player.user32.GetClientRect(p.video, player.ctypes.byref(c))
        cw, ch = w - ((r.right - r.left) - c.right), h - ((r.bottom - r.top) - c.bottom)
        assert (cw, ch) == (round(player.MINI_W * p.scale()), round(round(player.MINI_W * p.scale()) * 48 / 85))
        # a screenshot is the frame's own pixels, as FFmpeg's picture of it
        p.shot_dir = tmp_path
        shot = p.screenshot(wait=True)
        assert shot is not None and QImage(str(shot)).size() == QtCore.QSize(64, 48)
    finally:
        close_player(app, p, session)


@needs_reelport
@needs_fixture
def test_a_playlist_of_songs_plays_on_to_the_last_and_ends(app, settings, tmp_path):
    first, second = tmp_path / "one.flac", tmp_path / "two.flac"
    for f in (first, second):
        shutil.copy(FX / "s64.flac", f)  # 0.25 s of FLAC
    p, session = open_player(app, first, settings)
    try:
        p.open_paths([str(second)], play=False)
        assert len(p.playlist) == 2 and p.path == first
        assert pump(app, lambda: p.path == second, 5)  # the end of the first plays the next
        assert pump(app, lambda: p.state == rp.State.ENDED, 5)  # the last one ends there
        assert p.path == second
    finally:
        close_player(app, p, session)
