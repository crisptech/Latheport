"""The camera window (M15): Open camera... in the player's right-click menu and in the main window's menu.

A camera (or capture card) shown through reelport's renderer into the window's picture, its format, the microphone
(or none) with a level meter, Snapshot (a PNG of the next frame), Record and Stop with the time running. Recordings
and snapshots go to Videos\\Latheport (or the folder in Settings, "capture/folder"), named by the time, never over a
file. reelport records (H.264 and AAC in a fragmented MP4, on the graphics card's encoder when it has one), so a
recording cut off by a crash still plays up to its last second. A finished recording opens in the player, where
Edit... takes it to the editor. Nothing is sent anywhere: the picture and the sound stay on this PC.

Keys: Space records or stops, S takes a snapshot. The window watches the camera: one taken by another app, unplugged,
or switched off in Windows' privacy settings says so in words (reelport's sentences), and a recording running then is
finished and kept. Screen recording is FrameKeep's: the window's menu points to it.

LATHEPORT_TEST_CAMERA=1 adds reelport's test pattern and test tone to the lists (for tests and screenshots)."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import reelport
from PySide6.QtCore import QRectF, QSettings, QStandardPaths, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QGuiApplication,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import awake, livepicture, resets
from .chrome import Dialog
from .theme import THEME

FOLDER_KEY = "capture/folder"  # where recordings and snapshots go ("": Videos\Latheport)
CAMERA_KEY = "capture/camera"  # the camera last used (its id)
FORMAT_KEY = "capture/format"  # its format last chosen ("1920x1080@30/NV12")
MIC_KEY = "capture/mic"  # the microphone last used (its id; "none": no microphone)
FRAMEKEEP = "https://github.com/crisptech/framekeep"
TEST_ENV = "LATHEPORT_TEST_CAMERA"
WATCH_MS = 250  # how often the camera's state, the time and the level are read
NO_MIC = "none"
# The window's keys, as docs/camera.md lists them
KEYS = [("Space", "Record or stop"), ("S", "Snapshot (PNG, the camera's own size)")]
KEYS_ACTS = [(Qt.Key_Space, "toggle_record"), (Qt.Key_S, "snapshot")]


def default_folder() -> Path:
    """Videos\\Latheport (the Videos folder Windows names; the home folder's Videos when it names none)."""
    videos = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation)
    return Path(videos or Path.home() / "Videos") / "Latheport"


def folder(settings: QSettings) -> Path:
    saved = str(settings.value(FOLDER_KEY, "") or "")
    return Path(saved) if saved else default_folder()


def free_name(where: Path, stem: str, ext: str) -> Path:
    """`where/stem.ext`, or `stem (2).ext`, `stem (3).ext` ... when that is taken: never a file that is there."""
    target = where / f"{stem}{ext}"
    n = 2
    while target.exists():
        target = where / f"{stem} ({n}){ext}"
        n += 1
    return target


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now().astimezone()).strftime("%Y-%m-%d %H-%M-%S")


def format_key(f: dict) -> str:
    return f"{f['width']}x{f['height']}@{round(f['fps'], 2):g}/{f['subtype']}"


def format_text(f: dict) -> str:
    kind = {"MJPG": "MJPEG"}.get(f["subtype"], f["subtype"])
    return f"{f['width']} x {f['height']}, {round(f['fps'], 2):g} fps ({kind})"


def pick_format(formats: list[dict]) -> dict | None:
    """The sensible default: the largest picture at 30 fps or more (any rate when the camera has none that fast), then
    the faster, then NV12 before YUY2 before MJPEG (the ones that need no decoding first)."""
    if not formats:
        return None
    fast = [f for f in formats if f["fps"] >= 29.9] or formats
    rank = {"NV12": 0, "YUY2": 1, "MJPG": 2}
    return max(fast, key=lambda f: (f["width"] * f["height"], f["fps"], -rank.get(f["subtype"], 3)))


def shown_path(p: Path) -> str:
    """A folder as the window names it: inside the home folder, from there (`Videos\\Latheport`), else whole."""
    try:
        return str(p.relative_to(Path.home()))
    except ValueError:
        return str(p)


def clock_text(seconds: float) -> str:
    s = int(max(0.0, seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def problem_text(code: int, message: str) -> str:
    """A camera's or microphone's failure in words: reelport's sentence, which already names the cause."""
    if message:
        return message
    return {reelport.Code.BUSY: "The camera is in use by another app. Close that app and try again.",
            reelport.Code.DENIED: "Windows refused access to the camera (Settings > Privacy & security > Camera).",
            reelport.Code.GONE: "The camera was unplugged or switched off.",
            reelport.Code.NOT_FOUND: "The camera isn't connected."}.get(code, "The camera stopped.")


class Screen(QWidget):
    """Where the camera's picture is. On Windows a native child window reelport draws into whole, which Qt paints only
    until the first frame (black, with what is happening in the theme's muted colour); elsewhere Qt paints the pictures
    too, taken from the camera one after another (`show_camera`)."""

    def __init__(self, parent: QWidget, native: bool):
        super().__init__(parent)
        self.native = native
        self.feed: livepicture.Feed | None = None
        self.seen, self.room = False, (1, 1)  # on screen, and its size in real pixels (the feed's thread reads them)
        if native:
            self.setAttribute(Qt.WA_NativeWindow)
            self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setMinimumSize(320, 180)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.text = ""

    def show_camera(self, camera: reelport.Camera | None) -> None:
        """The camera whose pictures Qt paints (None: none any more, before that one is closed)."""
        if self.feed is not None:
            self.feed.stop()
            self.feed = None
        if camera is None or self.native:
            return

        self.feed = livepicture.Feed(lambda: camera.frame(*self.room), lambda: self.seen, self)
        self.feed.changed.connect(self.update)

    def showEvent(self, e) -> None:
        self.seen = True
        if self.feed is not None:
            self.feed.kick()

    def hideEvent(self, e) -> None:
        self.seen = False

    def resizeEvent(self, e) -> None:
        scale = self.devicePixelRatioF()
        self.room = (round(self.width() * scale), round(self.height() * scale))

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#000000"))
        image = self.feed.image if self.feed is not None else None
        if image is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(livepicture.fitted(self.rect(), image.width(), image.height()), image)
        elif self.text:
            p.setPen(QColor(THEME["muted"]))
            p.drawText(QRectF(self.rect()), Qt.AlignCenter | Qt.TextWordWrap, self.text)
        p.end()


class Meter(QWidget):
    """The microphone's level: a bar for the RMS and a line for the peak, in decibels from -60 to 0."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(8)
        self.setMinimumWidth(120)
        self.peak = self.rms = 0.0
        self.on = False
        self.setToolTip("The microphone's level")

    @staticmethod
    def fraction(v: float) -> float:
        import math
        if v <= 0.001:
            return 0.0
        return max(0.0, min(1.0, (20 * math.log10(v) + 60) / 60))

    def set_level(self, peak: float, rms: float, on: bool = True) -> None:
        self.peak, self.rms, self.on = peak, rms, on
        self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(THEME["border"]))
        p.drawRoundedRect(r, 4, 4)
        if self.on:
            w = r.width() * self.fraction(self.rms)
            hot = self.peak >= 0.98
            p.setBrush(QColor(THEME["error"] if hot else THEME["accent"]))
            p.drawRoundedRect(QRectF(r.left(), r.top(), w, r.height()), 4, 4)
            x = r.left() + r.width() * self.fraction(self.peak)
            p.setPen(QPen(QColor(THEME["text"]), 2))
            p.drawLine(int(x), int(r.top()), int(x), int(r.bottom()))
        p.end()


class CameraWindow(Dialog):
    """Open camera...: see the module's words. `open_recording(path)` plays a finished recording (the player's
    open_paths, or instance.open_in_player from the main window)."""

    started = Signal(object, str)  # a recording's start (on a thread of its own) ended: the recording or None, why not
    stopped = Signal(dict)  # a recording finished (on a thread of its own): rp_record_stop's numbers
    snapped = Signal(str, str)  # a snapshot written (on a thread of its own): its path, or "" and why not

    def __init__(self, parent: QWidget | None = None, settings: QSettings | None = None,
                 open_recording: Callable[[Path], None] | None = None):
        super().__init__(parent, "Camera", THEME, resizable=True)
        self.setObjectName("camera")
        self.settings = settings if settings is not None else QSettings("Latheport", "Latheport")
        self.open_recording = open_recording
        self.camera: reelport.Camera | None = None
        self.mic: reelport.Mic | None = None
        self.recording: reelport.Recording | None = None
        self.awake: awake.Hold | None = None  # the PC and its screen, while recording
        self.record_started = 0.0
        self.busy = False  # a recording starting or stopping on its thread
        self.problem = ""
        self.last_file: Path | None = None
        self.last_result: dict = {}
        self.cameras: list[dict] = []
        self.formats: list[dict] = []
        self.mics: list[dict] = []
        self.threads: list[threading.Thread] = []

        lay = QVBoxLayout(self.body)
        lay.setContentsMargins(14, 4, 14, 12)
        lay.setSpacing(8)
        self.pages = QStackedWidget()
        # Qt's offscreen platform (the tests) has no real window to draw into, and off Windows reelport draws into none
        self.picture = Screen(self, QGuiApplication.platformName() == "windows")
        self.message = QLabel()
        self.message.setObjectName("cameraMessage")
        self.message.setAlignment(Qt.AlignCenter)
        self.message.setWordWrap(True)
        self.message.setMinimumSize(320, 180)
        self.pages.addWidget(self.picture)
        self.pages.addWidget(self.message)
        lay.addWidget(self.pages, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.camera_box = QComboBox()
        self.camera_box.setToolTip("The camera")
        self.format_box = QComboBox()
        self.format_box.setToolTip("The picture's size and rate")
        self.mic_box = QComboBox()
        self.mic_box.setToolTip("The microphone recorded with the picture")
        for label, box in (("Camera", self.camera_box), ("Format", self.format_box), ("Microphone", self.mic_box)):
            t = QLabel(label)
            t.setObjectName("muted")
            t.setBuddy(box)
            row.addWidget(t)
            row.addWidget(box, 1)
        lay.addLayout(row)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.meter = Meter()
        row.addWidget(self.meter, 1)
        self.time = QLabel("")
        self.time.setObjectName("recordTime")
        self.time.setMinimumWidth(70)
        self.time.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.time)
        self.snap_btn = QPushButton("Snapshot")
        self.snap_btn.setToolTip("A picture of the camera as a PNG (S)")
        self.record_btn = QPushButton("Record")
        self.record_btn.setObjectName("primary")
        self.record_btn.setToolTip("Record the camera and the microphone (Space)")
        self.more = QToolButton()
        self.more.setText("⋯")
        self.more.setToolTip("More")
        self.more.setAccessibleName("More")
        self.more.setPopupMode(QToolButton.InstantPopup)
        self.menu = QMenu(self)
        self.menu.addAction("Open the recordings folder", self.open_folder)
        self.menu.addAction("Choose another folder…", self.choose_folder)
        self.menu.addSeparator()
        self.menu.addAction("Record the screen with FrameKeep", self.framekeep)
        self.more.setMenu(self.menu)
        row.addWidget(self.snap_btn)
        row.addWidget(self.record_btn)
        row.addWidget(self.more)
        lay.addLayout(row)
        self.where = QLabel()
        self.where.setObjectName("muted")
        self.where.setWordWrap(True)
        lay.addWidget(self.where)

        self.camera_box.activated.connect(lambda _i: self.camera_chosen())
        self.format_box.activated.connect(lambda _i: self.format_chosen())
        self.mic_box.activated.connect(lambda _i: self.mic_chosen())
        resets.on(self.camera_box, 0)
        resets.on(self.format_box, self._usual_format)
        resets.on(self.mic_box, self._usual_mic)
        self.snap_btn.clicked.connect(self.snapshot)
        self.record_btn.clicked.connect(self.toggle_record)
        self.started.connect(self._started)
        self.stopped.connect(self._stopped)
        self.snapped.connect(self._snapped)
        self.watch = QTimer(self)
        self.watch.setInterval(WATCH_MS)
        self.watch.timeout.connect(self.tick)
        self.notice_timer = QTimer(self)
        self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.show_where)
        # the window's keys, ahead of whatever control has the focus (a list or a button would take Space itself)
        for key, act in KEYS_ACTS:
            QShortcut(QKeySequence(key), self, getattr(self, act), context=Qt.WindowShortcut)
        self.resize(820, 600)
        self.show_where()

    # ---- the lists ----
    def list_devices(self) -> None:
        """The cameras and microphones Windows lists (and the test ones when LATHEPORT_TEST_CAMERA=1)."""
        test = os.environ.get(TEST_ENV) == "1"
        try:
            cams = reelport.cameras()
        except reelport.ReelportError as exc:
            cams, self.problem = [], problem_text(exc.code, exc.message)
        try:
            mics = reelport.mics()
        except reelport.ReelportError:
            mics = []
        if test:
            cams = [{"id": reelport.PATTERN, "name": "Test pattern"}, *cams]
            mics = [*mics, {"id": reelport.TONE, "name": "Test tone", "default": False}]
        self.cameras, self.mics = cams, mics
        self.camera_box.clear()
        for c in cams:
            self.camera_box.addItem(c["name"], c["id"])
        self.mic_box.clear()
        self.mic_box.addItem("No microphone", NO_MIC)
        for m in mics:
            self.mic_box.addItem(m["name"] + ("  (default)" if m.get("default") else ""), m["id"])
        saved = str(self.settings.value(CAMERA_KEY, "") or "")
        i = self.camera_box.findData(saved)
        self.camera_box.setCurrentIndex(max(i, 0))
        saved_mic = str(self.settings.value(MIC_KEY, "") or "")
        j = self.mic_box.findData(saved_mic) if saved_mic else -1
        if j < 0:
            j = self._usual_mic()
        self.mic_box.setCurrentIndex(j)

    def _usual_mic(self) -> int:
        """The row of Windows' own choice."""
        return next((k + 1 for k, m in enumerate(self.mics) if m.get("default")), 1 if self.mics else 0)

    def _usual_format(self) -> int:
        best = pick_format(self.formats)
        return max(0, self.format_box.findData(format_key(best))) if best is not None else 0

    def fill_formats(self, cam_id: str) -> None:
        try:
            self.formats = reelport.camera_formats(cam_id)
        except reelport.ReelportError as exc:
            self.formats = []
            self.show_problem(problem_text(exc.code, exc.message))
            return
        self.format_box.clear()
        seen = set()
        for f in sorted(self.formats, key=lambda f: (-f["width"] * f["height"], -f["fps"], f["subtype"])):
            k = format_key(f)
            if k not in seen:
                seen.add(k)
                self.format_box.addItem(format_text(f), k)
        saved = str(self.settings.value(FORMAT_KEY, "") or "")
        i = self.format_box.findData(saved)
        self.format_box.setCurrentIndex(i if i >= 0 else self._usual_format())

    def chosen_format(self) -> dict | None:
        k = self.format_box.currentData()
        return next((f for f in self.formats if format_key(f) == k), None)

    # ---- opening ----
    def start(self) -> None:
        """Lists the devices and opens the camera (the last one used, else the first)."""
        self.list_devices()
        if not self.cameras:
            self.show_problem(self.problem or "No camera found. Plug one in, then open the camera again.")
            self.set_buttons()
            return
        self.fill_formats(str(self.camera_box.currentData()))
        self.open_camera()
        self.open_mic()
        self.watch.start()

    def open_camera(self) -> None:
        self.close_camera()
        cam_id = str(self.camera_box.currentData() or "")
        f = self.chosen_format()
        if not cam_id or f is None:
            self.set_buttons()
            return
        self.problem = ""
        self.picture.text = "Opening the camera…"
        self.pages.setCurrentWidget(self.picture)
        self.picture.update()
        native = self.picture.native
        try:
            self.camera = reelport.Camera(cam_id, hwnd=int(self.picture.winId()) if native else 0, width=f["width"],
                                          height=f["height"], fps=f["fps"], subtype=f["subtype"],
                                          flags=0 if native else reelport.Camera.HIDDEN)
        except reelport.ReelportError as exc:
            self.camera = None
            self.show_problem(problem_text(exc.code, exc.message))
        self.picture.show_camera(self.camera)
        self.set_buttons()

    def open_mic(self) -> None:
        if self.mic is not None:
            self.mic.close()
            self.mic = None
        mic_id = str(self.mic_box.currentData() or NO_MIC)
        if mic_id != NO_MIC:
            try:
                self.mic = reelport.Mic(mic_id)
            except reelport.ReelportError as exc:
                self.notice(f"The microphone isn't recorded: {problem_text(exc.code, exc.message)}")
        self.meter.set_level(0.0, 0.0, self.mic is not None)

    def close_camera(self) -> None:
        self.picture.show_camera(None)
        if self.camera is not None:
            self.camera.close()
            self.camera = None

    def camera_chosen(self) -> None:
        if self.recording is not None or self.busy:
            return
        cam_id = str(self.camera_box.currentData() or "")
        self.settings.setValue(CAMERA_KEY, cam_id)
        self.fill_formats(cam_id)
        self.open_camera()

    def format_chosen(self) -> None:
        if self.recording is not None or self.busy:
            return
        self.settings.setValue(FORMAT_KEY, str(self.format_box.currentData() or ""))
        self.open_camera()

    def mic_chosen(self) -> None:
        if self.recording is not None or self.busy:
            return
        self.settings.setValue(MIC_KEY, str(self.mic_box.currentData() or NO_MIC))
        self.open_mic()

    # ---- watching ----
    def tick(self) -> None:
        """Four times a second: the camera's state (a failure in words), the level, the recording's time."""
        cam = self.camera
        if cam is not None:
            try:
                st = cam.state()
                stats = cam.stats() if st == reelport.State.ERROR else {}
            except reelport.ReelportError:
                st, stats = reelport.State.ERROR, {}
            if st == reelport.State.ERROR:
                self.camera_failed(problem_text(int(stats.get("code") or 0), str(stats.get("error") or "")))
            elif st == reelport.State.PLAYING and self.picture.text:
                self.picture.text = ""
        if self.mic is not None:
            try:
                peak, rms = self.mic.level()
                self.meter.set_level(peak, rms)
            except reelport.ReelportError as exc:
                self.meter.set_level(0.0, 0.0, False)
                self.notice(f"The microphone stopped: {problem_text(exc.code, exc.message)}")
                self.mic.close()
                self.mic = None
        if self.recording is not None:
            self.time.setText("● " + clock_text(time.monotonic() - self.record_started))

    def camera_failed(self, why: str) -> None:
        """The camera failed while open (taken by another app, unplugged): said in words; a recording running is
        finished and kept."""
        self.close_camera()
        self.show_problem(why)
        if self.recording is not None:
            self.stop_recording()
        self.set_buttons()

    def show_problem(self, text: str) -> None:
        self.problem = text
        self.message.setText(text)
        self.pages.setCurrentWidget(self.message)

    # ---- snapshot ----
    def snapshot(self) -> None:
        cam = self.camera
        if cam is None:
            return
        where = folder(self.settings)
        try:
            where.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.notice(f"No snapshot: the folder can't be made ({exc.strerror or exc})")
            return
        target = free_name(where, f"Snapshot {stamp()}", ".png")

        def run() -> None:
            try:
                cam.snapshot_png(target)
                self.snapped.emit(str(target), "")
            except reelport.ReelportError as exc:
                self.snapped.emit("", exc.message)
        self._thread(run, "snapshot")

    def _snapped(self, path: str, why: str) -> None:
        if path:
            self.last_shot = Path(path)
            self.notice(f"Saved {Path(path).name}")
        else:
            self.notice(f"No snapshot: {why}")

    # ---- recording ----
    def toggle_record(self) -> None:
        if self.busy:
            return
        if self.recording is None:
            self.start_recording()
        else:
            self.stop_recording()

    def start_recording(self) -> None:
        cam = self.camera
        if cam is None:
            return
        where = folder(self.settings)
        try:
            where.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.notice(f"Can't record there: {exc.strerror or exc}")
            return
        target = free_name(where, f"Recording {stamp()}", ".mp4")
        mic = self.mic
        self.busy = True
        self.set_buttons()
        self.time.setText("Starting…")

        def run() -> None:
            try:
                self.started.emit(reelport.Recording(cam, target, mic), "")
            except reelport.ReelportError as exc:
                self.started.emit(None, exc.message)
        self._thread(run, "recording start")

    def _started(self, rec, why: str) -> None:
        self.busy = False
        if rec is None:
            self.time.setText("")
            self.notice(f"Recording didn't start: {why}")
        elif self.camera is None:
            # the camera failed while the recording started: finish it at once
            self.recording = rec
            self.stop_recording()
            return
        else:
            self.recording = rec
            self.awake = awake.Hold("Recording a camera", screen=True)
            self.record_started = time.monotonic()
            self.time.setText("● 0:00")
        self.set_buttons()

    def stop_recording(self) -> None:
        rec = self.recording
        if rec is None:
            return
        self.busy = True
        if self.awake is not None:
            self.awake.release()
        self.set_buttons()

        def run() -> None:
            self.stopped.emit(rec.stop())
        self._thread(run, "recording stop")

    def _stopped(self, result: dict) -> None:
        self.busy = False
        self.recording = None
        self.last_result = result
        self.time.setText("")
        path = Path(str(result.get("path", ""))) if result.get("path") else None
        if result.get("finished") and path is not None and path.exists():
            self.last_file = path
            secs = clock_text(float(result.get("seconds") or 0))
            self.notice(f"Saved {path.name} ({secs})")
            if self.open_recording is not None:
                self.open_recording(path)
        else:
            self.notice(f"Nothing was kept: {result.get('error') or 'the recording failed'}")
        self.set_buttons()

    def _thread(self, run: Callable[[], None], name: str) -> None:
        t = threading.Thread(target=run, name=f"camera {name}", daemon=True)
        self.threads = [x for x in self.threads if x.is_alive()] + [t]
        t.start()

    # ---- the rest ----
    def set_buttons(self) -> None:
        live = self.camera is not None
        rec = self.recording is not None
        self.record_btn.setText("Stop" if rec else "Record")
        self.record_btn.setToolTip("Stop and keep the recording (Space)" if rec else
                                   "Record the camera and the microphone (Space)")
        self.record_btn.setEnabled(not self.busy and (live or rec))
        self.snap_btn.setEnabled(live)
        for box in (self.camera_box, self.format_box, self.mic_box):
            box.setEnabled(not rec and not self.busy)

    def show_where(self) -> None:
        where = folder(self.settings)
        self.where.setText(f"Recordings and snapshots go to {shown_path(where)}. Nothing is sent anywhere.")
        self.where.setToolTip(str(where))

    def notice(self, text: str) -> None:
        self.where.setText(text)
        self.notice_timer.start(6000)

    def open_folder(self) -> None:
        where = folder(self.settings)
        where.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(where)))

    def choose_folder(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        chosen = QFileDialog.getExistingDirectory(self, "Recordings and snapshots go to", str(folder(self.settings)))
        if chosen:
            self.settings.setValue(FOLDER_KEY, chosen)
            self.show_where()

    def framekeep(self) -> None:
        QDesktopServices.openUrl(QUrl(FRAMEKEEP))

    def finish(self, wait: float = 15.0) -> None:
        """Everything closed: a recording running is stopped and its file finished first (waits for it)."""
        self.watch.stop()
        rec = self.recording
        if rec is not None:
            self.last_result = rec.stop()
            self.recording = None
        for t in self.threads:
            t.join(wait)
        if self.mic is not None:
            self.mic.close()
            self.mic = None
        self.close_camera()

    def closeEvent(self, e) -> None:
        self.finish()
        super().closeEvent(e)

    def done(self, r: int) -> None:  # Esc and the title bar's close
        self.finish()
        super().done(r)


def open_window(parent: QWidget | None = None, settings: QSettings | None = None,
                open_recording: Callable[[Path], None] | None = None) -> CameraWindow:
    """Open camera...: the window, shown, its camera opening."""
    w = CameraWindow(parent, settings, open_recording)
    w.setAttribute(Qt.WA_DeleteOnClose)
    w.show()
    w.raise_()
    w.activateWindow()
    QTimer.singleShot(0, w.start)  # shown first (its picture's window made), then the camera opened into it
    return w
