"""M15 15g: the camera window (capture.py), Open camera... in the player's right-click menu and in the main window's
menu. The window runs on reelport's test pattern and test tone (LATHEPORT_TEST_CAMERA=1): no real camera or
microphone is opened, so no camera light and nothing private. Recordings go to each test's own folder."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QRect, QSettings, Qt
from PySide6.QtTest import QTest

from latheport import capture

from .test_player import needs_reelport, pump, rp
from .test_player7b import fake_player


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    s = QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own
    s.setValue(capture.FOLDER_KEY, str(tmp_path / "Recordings"))
    return s


@pytest.fixture
def test_devices(monkeypatch):
    monkeypatch.setenv(capture.TEST_ENV, "1")


def f(w, h, fps, sub):
    return {"width": w, "height": h, "fps": fps, "subtype": sub}


def test_the_default_format_is_the_largest_at_30_fps_or_more():
    formats = [f(640, 480, 30, "YUY2"), f(1920, 1080, 5, "YUY2"), f(1920, 1080, 30, "MJPG"), f(1280, 720, 30, "NV12"),
               f(1920, 1080, 30, "NV12"), f(3840, 2160, 15, "MJPG")]
    assert capture.pick_format(formats) == f(1920, 1080, 30, "NV12")  # NV12 before MJPEG at the same size and rate
    # the control: 4K at 15 fps and 1080p at 5 fps are larger but slower than 30, so never the default
    assert capture.pick_format([f(3840, 2160, 15, "MJPG"), f(640, 480, 30, "YUY2")]) == f(640, 480, 30, "YUY2")
    # a camera with nothing at 30 fps: its largest
    assert capture.pick_format([f(640, 480, 15, "YUY2"), f(1280, 720, 10, "MJPG")]) == f(1280, 720, 10, "MJPG")
    assert capture.pick_format([]) is None
    assert capture.format_text(f(1920, 1080, 29.97, "MJPG")) == "1920 x 1080, 29.97 fps (MJPEG)"


def test_names_never_take_a_file_that_is_there(tmp_path):
    first = capture.free_name(tmp_path, "Recording 2026-12-06 07-50-12", ".mp4")
    assert first.name == "Recording 2026-12-06 07-50-12.mp4"
    first.write_bytes(b"x")
    second = capture.free_name(tmp_path, "Recording 2026-12-06 07-50-12", ".mp4")
    assert second.name == "Recording 2026-12-06 07-50-12 (2).mp4"
    second.write_bytes(b"x")
    assert capture.free_name(tmp_path, "Recording 2026-12-06 07-50-12", ".mp4").name.endswith("(3).mp4")
    assert capture.clock_text(75.9) == "1:15" and capture.clock_text(3725) == "1:02:05"


def test_the_recordings_folder_is_videos_latheport_unless_set(tmp_path):
    s = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    assert capture.folder(s).name == "Latheport" and capture.folder(s).parent.name.lower() in ("videos", "movies")
    s.setValue(capture.FOLDER_KEY, str(tmp_path / "mine"))
    assert capture.folder(s) == tmp_path / "mine"
    # the window names a folder in the home folder from there (no user name on screen), any other whole
    assert capture.shown_path(Path.home() / "Videos" / "Latheport") == str(Path("Videos") / "Latheport")
    assert capture.shown_path(Path("D:/Recordings")) == str(Path("D:/Recordings"))


def test_open_camera_is_in_the_players_right_click_menu(app, settings, monkeypatch):
    p, _s = fake_player(app, settings)
    try:
        opened = []
        monkeypatch.setattr(p, "open_camera_window", lambda: opened.append(True))
        m = p.menu()
        other = next(a.menu() for a in m.actions() if a.text() == "Open something else")
        acts = {a.text().split("\t")[0]: a for a in other.actions() if not a.isSeparator()}
        assert "Open camera…" in acts
        names = list(acts)
        assert names.index("Open a playlist…") < names.index("Open disc…") < names.index("Open camera…")
        acts["Open camera…"].trigger()
        assert opened == [True]
    finally:
        p.finish()


def open_test_window(app, settings, played: list) -> capture.CameraWindow:
    w = capture.CameraWindow(None, settings, played.append)
    w.show()
    pump(app, lambda: False, 0.2)
    w.start()
    assert pump(app, lambda: w.camera is not None and w.camera.state() == rp.State.PLAYING, 8), w.problem
    return w


@needs_reelport
def test_the_window_shows_the_test_pattern_snapshots_and_records_into_the_player(app, settings, test_devices,
                                                                                    tmp_path):
    settings.setValue(capture.CAMERA_KEY, rp.PATTERN)
    settings.setValue(capture.FORMAT_KEY, "1280x720@30/NV12")
    settings.setValue(capture.MIC_KEY, rp.TONE)
    played: list[Path] = []
    w = open_test_window(app, settings, played)
    try:
        assert w.camera_box.currentText() == "Test pattern" and w.mic_box.currentText() == "Test tone"
        assert w.format_box.currentText() == "1280 x 720, 30 fps (NV12)"
        # the level meter follows the tone (-20 dBFS, clicks every second)
        assert pump(app, lambda: w.meter.peak > 0.05, 3), w.meter.peak
        # S: a snapshot as PNG in the folder (with a list holding the focus: the window's keys still come first)
        w.activateWindow()
        w.mic_box.setFocus()
        QTest.keyClick(w.mic_box, Qt.Key_S)
        shots = tmp_path / "Recordings"
        assert pump(app, lambda: any(shots.glob("Snapshot *.png")), 6)
        # Space: record, the time running; Space again: stop, and the file plays in the player
        QTest.keyClick(w.mic_box, Qt.Key_Space)
        assert pump(app, lambda: w.recording is not None, 8)
        assert not w.mic_box.view().isVisible()  # Space recorded; it didn't open the list
        assert w.record_btn.text() == "Stop" and not w.camera_box.isEnabled()
        pump(app, lambda: False, 1.6)
        assert w.time.text().startswith("● 0:01"), w.time.text()
        QTest.keyClick(w.record_btn, Qt.Key_Space)
        assert pump(app, lambda: w.recording is None and not w.busy, 15)
        res = w.last_result
        assert res["finished"] and res["frames"] >= 30 and res["sound"] and res["error"] is None, res
        assert len(played) == 1 and played[0].parent == shots and played[0].name.startswith("Recording ")
        info = rp.probe(played[0])
        assert sorted(t["kind"] for t in info["tracks"]) == ["sound", "video"] and info["duration"] > 1.2
        assert w.record_btn.text() == "Record" and w.camera_box.isEnabled()
        # a second recording in the same second never takes the first one's file
        w.toggle_record()
        assert pump(app, lambda: w.recording is not None, 8)
        pump(app, lambda: False, 0.4)
        w.toggle_record()
        assert pump(app, lambda: w.recording is None and not w.busy, 15)
        assert len(played) == 2 and played[0] != played[1] and played[0].exists() and played[1].exists()
    finally:
        w.finish()
        w.close()
    assert rp.debug_recordings() == 0
    assert rp.debug_capture() == {"cameras": 0, "camera_threads": 0, "mics": 0, "mic_threads": 0}


def pattern_number(img, box) -> int | None:
    """The frame number of reelport's test pattern as painted in `box` (16 x 9 cells; None: it doesn't read)."""
    bits = []
    for i in range(80):
        v = img.pixelColor(int(box.x() + (i % 16 + 0.5) / 16 * box.width()), int(box.y() + (i // 16 + 0.5) / 9 * box.height())).lightness()
        if 90 < v < 165:
            return None
        bits.append(v >= 165)
    b = bytes(sum(bits[8 * k + j] << (7 - j) for j in range(8)) for k in range(10))
    crc = 0xFFFF
    for x in b[:8]:
        crc ^= x << 8
        for _ in range(8):
            crc = (crc << 1 ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return int.from_bytes(b[:4], "little") if crc == int.from_bytes(b[8:], "little") else None


@needs_reelport
def test_qt_paints_the_camera_where_reelport_has_no_window(app, settings, test_devices):
    from latheport import livepicture
    settings.setValue(capture.CAMERA_KEY, rp.PATTERN)
    settings.setValue(capture.FORMAT_KEY, "1280x720@30/NV12")
    settings.setValue(capture.MIC_KEY, capture.NO_MIC)
    w = open_test_window(app, settings, [])
    try:
        view = w.picture
        assert not view.native and pump(app, lambda: view.feed.shown >= 3, 5)
        box = livepicture.fitted(view.rect(), 1280, 720)
        assert abs(box.width() * 9 - box.height() * 16) <= 16 and view.rect().contains(box)
        for room in (QRect(0, 0, 900, 300), QRect(0, 0, 300, 900)):  # in the middle, as wide or as high as there is room
            at = livepicture.fitted(room, 1280, 720)
            assert (at.center() - room.center()).manhattanLength() <= 1 and (at.width() == 300 or at.height() == 300)
        numbers = []

        def look() -> bool:
            numbers.append(pattern_number(view.grab().toImage(), box))
            return False
        pump(app, look, 1.5)
        assert None not in numbers and numbers == sorted(numbers) and numbers[-1] - numbers[0] >= 30, numbers
        assert len(set(numbers)) >= 15, numbers  # it moves
        # another format: the pictures of the camera opened anew
        w.format_box.setCurrentIndex(next(i for i in range(w.format_box.count()) if "1920" in w.format_box.itemText(i)))
        w.format_chosen()
        assert pump(app, lambda: w.camera.stats()["width"] == 1920 and view.feed.shown >= 3, 5)
        # no larger than it is shown
        scale = view.devicePixelRatioF()
        assert view.feed.image.width() <= round(view.width() * scale) and view.feed.image.height() <= round(view.height() * scale)
        assert pattern_number(view.grab().toImage(), livepicture.fitted(view.rect(), 1920, 1080)) is not None
        # out of sight nothing is taken
        w.hide()
        pump(app, lambda: False, 0.4)
        n = view.feed.shown
        pump(app, lambda: False, 0.4)
        assert view.feed.shown == n
    finally:
        w.finish()
        w.close()
    assert view.feed is None and rp.debug_capture() == {"cameras": 0, "camera_threads": 0, "mics": 0, "mic_threads": 0}


@needs_reelport
def test_no_microphone_records_the_picture_alone(app, settings, test_devices):
    settings.setValue(capture.CAMERA_KEY, rp.PATTERN)
    settings.setValue(capture.FORMAT_KEY, "1280x720@30/YUY2")
    settings.setValue(capture.MIC_KEY, capture.NO_MIC)
    played: list[Path] = []
    w = open_test_window(app, settings, played)
    try:
        assert w.mic_box.currentText() == "No microphone" and w.mic is None and not w.meter.on
        w.toggle_record()
        assert pump(app, lambda: w.recording is not None, 8)
        pump(app, lambda: False, 0.8)
        w.toggle_record()
        assert pump(app, lambda: w.recording is None and not w.busy, 15)
        assert not w.last_result["sound"] and [t["kind"] for t in rp.probe(played[0])["tracks"]] == ["video"]
    finally:
        w.finish()
        w.close()


class _Taken:
    """A camera another app took: it opened, then its first frame failed (what reelport reports: RP_E_BUSY)."""

    def __init__(self):
        self.closed = False

    def state(self):
        return rp.State.ERROR

    def stats(self):
        return {"error": "The camera is in use by another app. Close that app (or stop it using the camera) and try "
                         "again (0xc00d3704).", "code": rp.Code.BUSY}

    def close(self):
        self.closed = True


@needs_reelport
def test_a_camera_taken_by_another_app_is_said_in_words_and_a_recording_is_kept(app, settings, test_devices):
    settings.setValue(capture.CAMERA_KEY, rp.PATTERN)
    settings.setValue(capture.FORMAT_KEY, "1280x720@30/NV12")
    settings.setValue(capture.MIC_KEY, capture.NO_MIC)
    played: list[Path] = []
    w = open_test_window(app, settings, played)
    try:
        w.toggle_record()
        assert pump(app, lambda: w.recording is not None, 8)
        pump(app, lambda: False, 0.6)
        # the control: while the camera works, no words are shown
        assert w.pages.currentWidget() is w.picture and not w.problem
        real = w.camera
        taken = _Taken()
        w.camera = taken
        real.close()
        assert pump(app, lambda: w.pages.currentWidget() is w.message, 2)
        assert "in use by another app" in w.message.text() and taken.closed
        # the recording running then is finished and kept, and the buttons say there is no camera
        assert pump(app, lambda: w.recording is None and not w.busy, 15)
        assert w.last_result.get("finished") and len(played) == 1
        assert not w.record_btn.isEnabled() and not w.snap_btn.isEnabled()
    finally:
        w.finish()
        w.close()


def test_no_camera_says_so(app, settings, monkeypatch):
    monkeypatch.delenv(capture.TEST_ENV, raising=False)
    monkeypatch.setattr(capture.reelport, "cameras", list)
    monkeypatch.setattr(capture.reelport, "mics", list)
    w = capture.CameraWindow(None, settings)
    try:
        w.start()
        assert w.pages.currentWidget() is w.message and "No camera found" in w.message.text()
        assert not w.record_btn.isEnabled() and not w.snap_btn.isEnabled()
    finally:
        w.finish()
        w.close()


def test_the_windows_menu_points_to_framekeep_for_screen_recording(app, settings, monkeypatch):
    opened = []
    monkeypatch.setattr(capture.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    w = capture.CameraWindow(None, settings)
    try:
        acts = {a.text(): a for a in w.menu.actions() if not a.isSeparator()}
        assert "Record the screen with FrameKeep" in acts
        acts["Record the screen with FrameKeep"].trigger()
        assert opened == ["https://github.com/crisptech/framekeep"]
        assert "Nothing is sent anywhere" in w.where.text()
    finally:
        w.close()


def test_framekeep_and_the_capture_section_are_in_the_docs():
    readme = (Path(__file__).resolve().parents[1] / "docs" / "camera.md").read_text(encoding="utf-8")
    assert "Record the screen with FrameKeep" in readme and "https://github.com/crisptech/framekeep" in readme
    assert "Open camera…" in readme
    for keys, what in capture.KEYS:
        assert f"| {keys} | {what} |" in readme, keys


def test_closing_the_window_while_recording_finishes_the_file(app, settings, test_devices):
    if rp is None:
        pytest.skip("reelport isn't installed")
    settings.setValue(capture.CAMERA_KEY, rp.PATTERN)
    settings.setValue(capture.FORMAT_KEY, "1280x720@30/NV12")
    settings.setValue(capture.MIC_KEY, rp.TONE)
    w = open_test_window(app, settings, [])
    w.toggle_record()
    assert pump(app, lambda: w.recording is not None, 8)
    pump(app, lambda: False, 0.6)
    t = time.perf_counter()
    w.close()
    assert w.last_result.get("finished") and w.last_result["frames"] > 5, w.last_result
    assert time.perf_counter() - t < 10
    assert rp.debug_recordings() == 0
