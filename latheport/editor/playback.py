"""Playing a video in the editor. reelport decodes it on the graphics card and hands each frame, already scaled
to the stage, to the window (its frames for the host), with its sound; a file reelport can't play goes through
puretech-player (FFmpeg decodes, WASAPI plays the sound) as before, with nothing different to see. FFmpeg makes
the still shown when it's paused and the saved frames, with the edits exactly as the conversion will make them.
The timeline's pictures and the video's length come from reelport, or from FFmpeg and ffprobe for a file
reelport can't read.

Frames arrive on another thread. Only the newest one is kept: the window takes it when it gets to it, so a slow
screen skips frames instead of falling behind.

Colours: a video that names no colour matrix is shown with BT.709 when it's 1280 or more wide or has more than 576
lines, and BT.601 below (media.hd_colours: reelport's rule, what players and browsers show, and what Latheport's
conversions to pictures use). FFmpeg's own guess for such a video is BT.601 at every size, so for a video reelport
plays its stills are told BT.709 there, and a paused still matches the playing frame. A video that names its matrix
keeps it everywhere. A video FFmpeg plays keeps FFmpeg's colours throughout (puretech-player shows it with FFmpeg's
guess, so its stills and saved frames do too, and match what plays).
"""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtGui import QImage

from .. import engines

SOUND = True        # tests turn the speakers off
ENGINE = None       # None: reelport when it plays the file, else FFmpeg; "ffmpeg": always FFmpeg (tests, a way out)
STILL_LONGEST = 2400  # pixels: as big as the stage's own pictures (frames.PREVIEW)
THUMB_TALL = 48      # the timeline's pictures
THUMBS = 24


def available() -> bool:
    """Whether videos can play here: FFmpeg is installed (the stills) and a player imports."""
    if not engines.find("ffmpeg"):
        return False
    if _reelport() is not None:
        return True
    try:
        import puretech_player  # noqa: F401 - only whether it imports
    except ImportError:
        return False
    return True


# ---------------------------------------------------------------- reelport: there, warmed, what it reads

_rp: list = []           # [module or None], once looked for
_rp_lock = threading.Lock()


def _reelport():
    """reelport with frames for the host (interface version 5), or None."""
    with _rp_lock:
        if not _rp:
            try:
                import reelport
                reelport.api_version()  # loads the DLL: an old or missing one raises here
                _rp.append(reelport if hasattr(reelport, "FrameInfo") and hasattr(reelport, "warm") else None)
            except (ImportError, OSError, RuntimeError):
                _rp.append(None)
        return _rp[0]


_warming: list[threading.Thread] = []


def warm() -> threading.Thread | None:
    """Makes reelport's graphics device on a thread of its own, once a process, so the first video the editor
    opens doesn't wait for it (about 200 ms; a video opened meanwhile waits for it and takes it). The thread, or
    None when there's no reelport."""
    rp = _reelport()
    if rp is None:
        return None
    with _rp_lock:
        if not _warming:
            def run() -> None:
                try:
                    rp.warm()
                except (OSError, RuntimeError):  # no graphics device: the first open finds out again
                    pass
            t = threading.Thread(target=run, name="reelport warm-up", daemon=True)
            t.start()
            _warming.append(t)
        return _warming[0]


def _key(path: Path):
    try:
        st = path.stat()
        return str(path), st.st_mtime_ns, st.st_size
    except OSError:
        return str(path), 0, 0


_probed: dict = {}
_matrices: dict = {}


def _reelport_facts(path: Path) -> dict | None:
    """reelport's facts as media.probe gives them (duration, width and height as shown, fps, audio, rate), with
    whether reelport plays the picture ("playable"); None when reelport can't read the file (RP_E_IO)."""
    rp = _reelport()
    if rp is None:
        return None
    try:
        m = rp.probe(path)
    except (OSError, RuntimeError):  # ReelportError: reelport can't read this file
        return None
    facts = {"duration": float(m.get("duration") or 0.0), "audio": False, "rate": 48000, "playable": False}
    for t in m.get("tracks", []):
        if t.get("kind") == "video" and t.get("width") and "width" not in facts:
            w, h = int(t["width"]), int(t["height"])
            if int(t.get("rotation") or 0) % 180 == 90:  # a phone's upright video: shown turned
                w, h = h, w
            facts["width"], facts["height"] = w, h
            fps = float(t.get("fps") or 0.0)
            facts["fps"] = fps if 0 < fps <= 1000 else 25.0
            facts["playable"] = bool(t.get("playable")) and not t.get("ffmpeg")  # not through FFmpeg, whose path the video editor sets
        elif t.get("kind") == "sound" and not facts["audio"]:
            facts["audio"] = True
            facts["rate"] = int(t.get("rate") or 48000)
    return facts


def probe(path: Path) -> dict:
    """The video's duration, width, height (as shown), fps, audio and rate, as media.probe gives them, read by
    reelport (a millisecond or two) or by ffprobe when reelport can't read the file; "engine" says which plays it:
    "reelport" when reelport reads the file and decodes its picture, else "ffmpeg". Kept for the file as it is."""
    key = _key(path)
    if key in _probed:
        return dict(_probed[key])
    facts = _reelport_facts(path) if ENGINE != "ffmpeg" else None
    if facts is not None and facts.get("width") and facts["duration"] > 0:
        facts["engine"] = "reelport" if facts.pop("playable") else "ffmpeg"
    else:
        from ..converters import media
        facts = dict(media.probe(path), engine="ffmpeg")
    _probed[key] = facts
    return dict(facts)


def engine_for(path: Path) -> str:
    """"reelport" or "ffmpeg": which plays this file (probe's answer)."""
    return "ffmpeg" if ENGINE == "ffmpeg" else probe(path)["engine"]


def ffmpeg_matrix(path: Path) -> str:
    """"bt709" when FFmpeg would turn this video's picture into RGB with another matrix than players and reelport
    show it with: it names none and is HD (media.guessed_matrix: 1280 or more wide, or more than 576 lines, as
    stored; FFmpeg guesses BT.601 at every size). "" when FFmpeg's own is right: a matrix named, or SD. Asked of
    ffprobe once for the file as it is."""
    key = _key(path)
    if key in _matrices:
        return _matrices[key]
    from ..assurance import _ffprobe
    from ..converters import media
    exe, found = _ffprobe(), ""
    if exe:
        out = subprocess.run([exe, "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0",
                              "-show_entries", "stream=width,height,color_space", "-of", "json", str(path)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                             timeout=60, creationflags=engines.NO_WINDOW, stdin=subprocess.DEVNULL)
        try:
            st = (json.loads(out.stdout or "{}").get("streams") or [{}])[0]
        except (json.JSONDecodeError, IndexError, AttributeError):
            st = {}
        found = media.guessed_matrix(st.get("width"), st.get("height"), st.get("color_space"))
    _matrices[key] = found
    return found


def colour_filters(matrix: str) -> list[str]:
    """The filter that makes FFmpeg read the picture with `matrix` (media.matrix_filters), or none."""
    from ..converters import media
    return media.matrix_filters(matrix)


def player_matrix(path: Path, engine: str) -> str:
    """The matrix FFmpeg's stills of this file must be told so they match what plays: ffmpeg_matrix for a file
    reelport plays, none for one FFmpeg plays (its own colours, playing and paused)."""
    return ffmpeg_matrix(path) if engine == "reelport" else ""


# ---------------------------------------------------------------- playing: FFmpeg (puretech-player)

def _presenter_class():
    from puretech_player import Presenter

    class QtPresenter(Presenter):
        """Frames from the player's thread to the window's: the newest one only."""
        pixel_format = "bgra"

        def __init__(self, bridge: FFmpegPlayback):
            self.bridge = bridge
            self._size = (960, 540)
            self._lock = threading.Lock()
            self._latest = None
            self._waiting = False

        def set_size(self, w: int, h: int) -> None:
            with self._lock:
                self._size = (max(2, w), max(2, h))

        def size(self):
            with self._lock:
                return self._size

        def present(self, frame) -> None:
            bridge = self.bridge
            held = bridge._held
            if held is not None and frame.wall > held + 1e-3:  # past where it stopped: frames already on their way
                frame.release()
                return
            until = bridge.until
            if until is not None and frame.wall >= until - 1e-3:
                # the end of the part kept: stopped here, on the player's thread, so a busy window can't miss it
                bridge.until, bridge._held = None, frame.wall
                bridge.player.pause()
            n = frame.w * frame.h * 4
            image = QImage(frame.w, frame.h, QImage.Format_RGB32)  # its rows are w * 4 bytes, as the frame's are
            memoryview(image.bits())[:n] = memoryview(frame.buf)[:n]  # one copy (it was two: to bytes, then .copy())
            wall = frame.wall
            frame.release()
            with self._lock:
                self._latest = (image, wall)
                if self._waiting:
                    return
                self._waiting = True
            self.bridge._arrived.emit()

        def take(self):
            with self._lock:
                got, self._latest, self._waiting = self._latest, None, False
            return got

    return QtPresenter


class FFmpegPlayback(QObject):
    """One video, playing through puretech-player (FFmpeg): frame(QImage, seconds) for each shown,
    state("playing", "paused", "ended"...). Every call returns at once."""
    frame = Signal(object, float)
    state = Signal(str)
    _arrived = Signal()
    _state = Signal(str)
    engine = "ffmpeg"

    def __init__(self, path: Path, ffprobe: str | None = None):
        super().__init__()
        from puretech_player import Chunk, Player, Source
        ffmpeg = engines.find("ffmpeg")
        self.presenter = _presenter_class()(self)
        self.player = Player(Source([Chunk(str(path), 0.0, ffprobe=ffprobe or _ffprobe())]), ffmpeg=ffmpeg,
                             presenter=self.presenter, audio=SOUND)
        self.playing = False  # asked to play and not paused since: a moment of loading doesn't change it
        self.ended = False
        self.until = None     # where to stop (the end of the part kept), read on the player's thread
        self._held = None     # where it stopped there: later frames already on their way are dropped
        self._arrived.connect(self._show)
        self._state.connect(self._changed)
        self.player.on_state = lambda s, _info: self._state.emit(s)  # the player's thread: queued to the window's

    def _show(self) -> None:
        got = self.presenter.take()
        if got is not None:
            self.frame.emit(*got)

    def _changed(self, state: str) -> None:
        # "loading" and "gap" come and go while it plays (a slow PC waiting on the decoder): still playing then,
        # so Pause pauses and the end of the part kept still stops it
        if state == "playing":
            self.playing = True
        elif state not in ("loading", "gap"):
            self.playing = False
        self.ended = state == "ended"
        self.state.emit(state)

    @property
    def player_playing(self) -> bool:
        return bool(self.player.playing)

    @property
    def player_position(self) -> float:
        return float(self.player.position)

    def set_size(self, w: int, h: int) -> None:
        self.presenter.set_size(w, h)
        self.player.resize()

    def play(self, until: float | None = None) -> None:
        """Play on from here, stopping at until (seconds) when given."""
        self.playing = True
        self.until, self._held = until, None
        self.player.play()

    def pause(self) -> None:
        self.playing = False
        self.until = None
        self.player.pause()

    def seek(self, seconds: float) -> None:
        self.until, self._held = None, None
        self.player.seek(max(0.0, seconds))

    def step(self, frames: int) -> None:
        self.playing = False
        self.until, self._held = None, None
        self.player.step(frames)

    def set_speed(self, speed: float) -> None:
        self.player.set_speed(speed)

    def close(self) -> None:
        self.player.on_state = None
        self.player.close()


def _ffprobe() -> str | None:
    from ..assurance import _ffprobe as find
    return find() or None


# ---------------------------------------------------------------- playing: reelport (frames for the host)

class ReelportPlayback(QObject):
    """One video, playing through reelport with no window of its own: frame(QImage, seconds) for each frame
    handed over, preview(QImage, seconds) for a seek's keyframe shown while the seek decodes on to its own frame
    (not the time asked for: it moves nothing), state("playing", "paused", "ended", "error"...). Every call returns
    at once. reelport keeps only the newest frame, scaled on the graphics card to the size set, and once a seek is
    asked hands over nothing drawn for an earlier one; the window's thread takes it when the frame event fires
    (playerwindow.Waiting), copying it straight into a new QImage (the one copy on the processor)."""
    frame = Signal(object, float)
    preview = Signal(object, float)
    state = Signal(str)
    _state = Signal(str)
    engine = "reelport"

    def __init__(self, path: Path, muted: bool = False, start: float = 0.0):
        super().__init__()
        self.path = path
        rp = _reelport()
        if rp is None:
            raise OSError("reelport isn't there")
        self._states = {rp.State.OPENING: "loading", rp.State.PLAYING: "playing", rp.State.PAUSED: "paused",
                        rp.State.STOPPED: "paused", rp.State.ENDED: "ended", rp.State.ERROR: "error",
                        rp.State.CLOSED: "closed", rp.State.IDLE: "idle"}
        self._kind_state = rp.EventKind.STATE
        self._rp_playing = rp.State.PLAYING
        self.player = rp.Player(path, host_frames=True, paused=True, muted=muted, start=max(0.0, start))
        self.playing = False
        self.ended = False
        self.until = None
        self._frame_seconds = 0.0  # one frame's length, for a play with an until
        self._going_back = False   # it stopped past until: on the way back to the right frame
        self._size: tuple[int, int] | None = None
        from ..playerwindow import Waiting
        self._waiting = Waiting(self.player, self)
        self._waiting.ready.connect(self._take)
        self._state.connect(self._changed)
        self.player.on_event(self._event)   # a Python thread of the player's: queued to the window's

    def _event(self, ev) -> None:
        if ev.kind == self._kind_state:
            self._state.emit(self._states.get(ev.state, "loading"))

    def _take(self, *_) -> None:
        p = self.player
        if p.closed:
            return
        for _ in range(3):
            if self._size is None:
                peek = p.take_frame_into(None)
                if peek is None:
                    return
                self._size = (peek.width, peek.height)
            image = QImage(*self._size, QImage.Format_RGB32)   # rows of width * 4 octets, as the frame's
            got = p.take_frame_into(image.bits())
            if got is None:
                return
            if got.copied:
                if (got.width, got.height) != (image.width(), image.height()):
                    # the box got smaller: the frame fitted in the old size's picture, packed in rows of its own width
                    self._size = (got.width, got.height)
                    image = QImage(image.constBits(), got.width, got.height, got.width * 4, QImage.Format_RGB32).copy()
                if not got.preview and self._past_until(got.pts):
                    return
                (self.preview if got.preview else self.frame).emit(image, got.pts)
                return
            self._size = (got.width, got.height)   # another size (the box changed): again at that size

    def _past_until(self, seconds: float) -> bool:
        """Whether this frame is to be kept from the window because the stop went past until. reelport pauses on the
        first frame it shows at or after until, and on a busy PC it drops late frames, that one among them (seen:
        frame 43 for a stop at frame 40). A frame a whole frame or more past until is such a stop: seek back to
        until, then step on if the frame there is from before it."""
        if self.until is None:
            return False
        if self._going_back:
            if seconds < self.until - 1e-3:  # until falls between two frames: the one wanted is the next
                self.player.frame_step(1)
                return True
            self.until, self._going_back = None, False
            return False
        if seconds < self.until + self._frame_seconds - 1e-3:
            return False
        self._going_back = True
        self.player.pause()  # it may not have paused yet, and a seek while playing plays on
        self.player.seek(self.until)
        return True

    def _changed(self, state: str) -> None:
        if state == "playing":
            self.playing = True
        elif state != "loading":
            self.playing = False
        self.ended = state == "ended"
        self.state.emit(state)

    @property
    def player_playing(self) -> bool:
        return not self.player.closed and self.player.state == self._rp_playing

    @property
    def player_position(self) -> float:
        return float(self.player.position)

    def set_size(self, w: int, h: int) -> None:
        self.player.frames_size(int(w), int(h))

    def play(self, until: float | None = None) -> None:
        """Play on from here, pausing on the frame at until (seconds) when given (reelport's own thread stops it
        there, so a busy window can't miss it)."""
        self.playing = True
        self.until, self._going_back = until, False
        if until is not None:
            self._frame_seconds = 1.0 / (probe(self.path).get("fps") or 25.0)
        self.player.pause_at(until)
        self.player.play()

    def pause(self) -> None:
        self.playing = False
        self.until, self._going_back = None, False
        self.player.pause()

    def seek(self, seconds: float) -> None:
        self.until, self._going_back = None, False
        self.player.seek(max(0.0, seconds))

    def step(self, frames: int) -> None:
        self.playing = False
        self.until, self._going_back = None, False
        self.player.frame_step(1 if frames > 0 else -1)

    def set_speed(self, speed: float) -> None:
        self.player.speed = min(4.0, max(0.25, round(speed * 20) / 20))

    def stats(self) -> dict:
        s = self.player.stats()
        s["frames_drawn"], s["frames_replaced"] = self.player.frames_counts()
        return s

    def close(self) -> None:
        self._waiting.stop()
        self.player.on_event(None)
        self.player.close()


# ---------------------------------------------------------------- the editor's Playback: either, and the way back

class Playback(QObject):
    """One video, playing: frame(QImage, seconds) for each shown, preview(QImage, seconds) for a seek's keyframe on
    its way to the frame asked for (reelport only), state("playing", "paused", "ended"...). Every call returns at
    once. reelport plays it when it can (engine "reelport"), else puretech-player and FFmpeg (engine "ffmpeg");
    should reelport fail on the file after all, FFmpeg takes over where it was, at the size, speed and play or pause
    it had, and the window sees only frames. start: where reelport opens it (its first frame is from there; FFmpeg's
    player opens at 0 and is sought on first use, as before)."""
    frame = Signal(object, float)
    preview = Signal(object, float)
    state = Signal(str)
    _fall = Signal()

    def __init__(self, path: Path, engine: str | None = None, start: float = 0.0):
        super().__init__()
        self.path = Path(path)
        self.start = max(0.0, start)
        self.fell_back = False  # reelport failed on it and FFmpeg took over
        self._size: tuple[int, int] | None = None
        self._speed = 1.0
        self._at: float | None = None      # the last frame's time, or where it was sent
        self._wants: float | bool = False  # play() asked (with its until), not paused since
        self._fall.connect(self._fall_back, Qt.QueuedConnection)  # after the player's own signal is done
        self._open(engine or engine_for(self.path))

    def _open(self, engine: str) -> None:
        inner = None
        if engine == "reelport":
            try:
                inner = ReelportPlayback(self.path, muted=not SOUND, start=self.start)
            except (OSError, RuntimeError):  # no reelport, no graphics device: FFmpeg plays it
                engine, self.fell_back = "ffmpeg", True
        if inner is None:
            inner = FFmpegPlayback(self.path)
        self.engine, self.inner = engine, inner
        self.at_start = engine == "reelport"  # opened where start says (FFmpeg's opens at 0)
        inner.frame.connect(self._frame)
        if engine == "reelport":
            inner.preview.connect(self.preview)
        inner.state.connect(self._state)

    @property
    def player(self):
        return self.inner.player

    @property
    def playing(self) -> bool:
        return self.inner.playing

    @property
    def ended(self) -> bool:
        return self.inner.ended

    @property
    def player_playing(self) -> bool:
        """Whether the engine itself plays (not only asked to)."""
        return self.inner.player_playing

    @property
    def player_position(self) -> float:
        return self.inner.player_position

    def _frame(self, image, seconds: float) -> None:
        self._at = seconds
        self.frame.emit(image, seconds)

    def _state(self, state: str) -> None:
        if state == "error" and self.engine == "reelport":
            self._fall.emit()
            return
        if state in ("ended", "paused") and not self.inner.playing:
            self._wants = False
        self.state.emit(state)

    def _fall_back(self) -> None:
        if self.engine != "reelport":
            return
        old = self.inner
        old.frame.disconnect(self._frame)
        old.preview.disconnect(self.preview)
        old.state.disconnect(self._state)
        old.close()
        self.fell_back = True
        self._open("ffmpeg")
        inner = self.inner
        if self._size is not None:
            inner.set_size(*self._size)
        inner.set_speed(self._speed)
        if self._at is not None or self.start:
            inner.seek(self._at if self._at is not None else self.start)
        if self._wants is not False:
            inner.play(until=None if self._wants is True else self._wants)

    def set_size(self, w: int, h: int) -> None:
        self._size = (int(w), int(h))
        self.inner.set_size(w, h)

    def play(self, until: float | None = None) -> None:
        """Play on from here, stopping at until (seconds) when given."""
        self._wants = True if until is None else until
        self.inner.play(until=until)

    def pause(self) -> None:
        self._wants = False
        self.inner.pause()

    def seek(self, seconds: float) -> None:
        self._at = max(0.0, seconds)
        self.inner.seek(seconds)

    def step(self, frames: int) -> None:
        self._wants = False
        self.inner.step(frames)

    def set_speed(self, speed: float) -> None:
        self._speed = speed
        self.inner.set_speed(speed)

    def stats(self) -> dict:
        s = getattr(self.inner, "stats", None)
        return s() if callable(s) else {}

    def close(self) -> None:
        self.inner.close()


# ---------------------------------------------------------------- stills, saved frames, the timeline's pictures

def _seek(seconds: float) -> str:
    """FFmpeg's -ss for the frame shown at seconds (its own time, as the player hands it over): half a millisecond
    early, as a conversion's cut (media.SEEK_SLACK). FFmpeg drops every frame before the time it's given, so a time
    rounded up past the frame's took the next one (frame 47 of a 30 fps video is at 1.56667 s: "1.567" gave 48)."""
    from ..converters import media
    return f"{max(0.0, seconds - media.SEEK_SLACK):.6f}"


# FFmpeg repeats a video's halved colours over 2 x 2 pixels unless told to look them up between their samples, as the player does
SMOOTH = "flags=bicubic+accurate_rnd+full_chroma_int:in_h_chr_pos=0:in_v_chr_pos=128"


def still(path: Path, seconds: float, look: dict, size: tuple[int, int], matrix: str = ""):
    """The frame at seconds with the look (turned, straightened, hidden, adjusted, recoloured) made by FFmpeg
    with the conversion's own filters, no bigger than STILL_LONGEST: a Pillow picture. size: the frame's own
    width and height, as stored. matrix: the colour matrix to read it with (player_matrix), or FFmpeg's own."""
    from PIL import Image

    from ..converters import media
    filters, w, h = media.look_filters(look, *size)
    scale = min(1.0, STILL_LONGEST / max(w, h))
    sw, sh = max(2, round(w * scale) // 2 * 2), max(2, round(h * scale) // 2 * 2)
    graph = media._graph(colour_filters(matrix) + filters, "", f"scale={sw}:{sh}:{SMOOTH}")
    raw = subprocess.run([engines.require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
                          "-protocol_whitelist", "file", "-ss", _seek(seconds), "-i", str(path),
                          "-frames:v", "1", "-vf", graph, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True, timeout=60, creationflags=engines.NO_WINDOW,
                         stdin=subprocess.DEVNULL).stdout
    if len(raw) < sw * sh * 3:
        raise OSError("FFmpeg made no frame there")
    return Image.frombytes("RGB", (sw, sh), raw[:sw * sh * 3])


def timeline_pictures(path: Path, duration: float, size: tuple[int, int], count: int = THUMBS) -> list:
    """count pictures spread along the video, THUMB_TALL pixels tall (Pillow pictures), made by FFmpeg. A long
    video is read by its keyframes only, which is much quicker."""
    from PIL import Image
    w, h = size
    tw = max(2, round(THUMB_TALL * w / max(1, h)) // 2 * 2)
    rate = count / max(duration, 0.1)
    fast = ["-skip_frame", "nokey"] if duration > 60 else []
    raw = subprocess.run([engines.require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
                          "-protocol_whitelist", "file", *fast, "-i", str(path), "-an",
                          "-vf", f"fps={rate:.6f},scale={tw}:{THUMB_TALL}", "-frames:v", str(count),
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True, timeout=300, creationflags=engines.NO_WINDOW,
                         stdin=subprocess.DEVNULL).stdout
    one = tw * THUMB_TALL * 3
    return [Image.frombytes("RGB", (tw, THUMB_TALL), raw[i:i + one]) for i in range(0, len(raw) - one + 1, one)]


def strip_pictures(path: Path, duration: float, size: tuple[int, int], count: int = THUMBS) -> tuple[list, str]:
    """The timeline's pictures (Pillow, THUMB_TALL tall) and who made them: reelport (the graphics card decodes and
    scales, the frame nearest each slot's middle), or FFmpeg (timeline_pictures) for a file reelport can't
    read or decode (RP_E_IO)."""
    rp = _reelport() if ENGINE != "ffmpeg" else None
    if rp is not None:
        try:
            got = rp.strip(path, count, THUMB_TALL)
        except (OSError, RuntimeError):  # ReelportError: reelport can't read or decode it
            got = None
        if got:
            from PIL import Image
            return [Image.frombytes("RGB", (p.width, p.height), p.bgra, "raw", "BGRX") for p in got], "reelport"
    return timeline_pictures(path, duration, size, count), "ffmpeg"


def frame_name(path: Path, seconds: float) -> Path:
    """Where a saved frame goes: next to the video, named for when it is ("talk at 0-12.4.png"), never over
    a file already there."""
    from ..pipeline import unique_path
    from .timeline import clock
    return unique_path(path.with_name(f"{path.stem} at {clock(seconds).replace(':', '-')}.png"))


def save_frame(path: Path, seconds: float, settings: dict, matrix: str = "") -> Path:
    """The frame at seconds as a PNG next to the video, with every edit the conversion would make (turned,
    cropped, hidden, adjusted, drawn on, texts, the watermark), at the video's own size. matrix: the colour matrix
    to read it with (player_matrix), or FFmpeg's own."""
    import tempfile

    from .. import options, registry
    from ..converters import media
    out = frame_name(path, seconds)
    with tempfile.TemporaryDirectory(prefix="latheport-frame-") as work:
        tokens = registry.running(options.clean(settings), [], [])
        try:
            filters, png, _ = media.picture_effects(media.probe(path), Path(work), sized_later=True)
        finally:
            registry.reset(tokens)
        filters = colour_filters(matrix) + filters
        graph = ["-vf", media._graph(filters, png, "")] if filters or png else []
        subprocess.run([engines.require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin",
                        "-protocol_whitelist", "file", "-ss", _seek(seconds), "-i", str(path),
                        "-frames:v", "1", *graph, "-update", "1", str(out)],
                       capture_output=True, check=True, timeout=120, creationflags=engines.NO_WINDOW,
                       stdin=subprocess.DEVNULL)
    if not out.exists():
        raise OSError("FFmpeg made no frame there")
    return out


class FrameJob(QThread):
    """save_frame() off the window's thread: done(the file written, or None, and why not). engine: who plays the
    file (its colours are the saved frame's)."""
    done = Signal(object, str)

    def __init__(self, path: Path, seconds: float, settings: dict, engine: str = "ffmpeg"):
        super().__init__()
        self.path, self.seconds, self.settings, self.engine = path, seconds, dict(settings), engine

    def run(self) -> None:
        from ..errors import ConversionError
        try:
            matrix = player_matrix(self.path, self.engine)
            self.done.emit(save_frame(self.path, self.seconds, self.settings, matrix), "")
        except ConversionError as exc:
            self.done.emit(None, str(exc))
        except (OSError, subprocess.SubprocessError, ValueError):
            self.done.emit(None, "That frame couldn't be saved")


class StillJob(QThread):
    """still() off the window's thread: done(token, seconds, Pillow picture or None). engine: who plays the file
    (the still takes its colours)."""
    done = Signal(int, float, object)

    def __init__(self, token: int, path: Path, seconds: float, look: dict, size: tuple[int, int], engine: str = "ffmpeg"):
        super().__init__()
        self.token, self.path, self.seconds, self.look, self.size = token, path, seconds, dict(look), size
        self.engine = engine

    def run(self) -> None:
        from ..errors import ConversionError
        try:
            got = still(self.path, self.seconds, self.look, self.size, player_matrix(self.path, self.engine))
        except (ConversionError, OSError, subprocess.SubprocessError, ValueError):  # FFmpeg missing, or the look
            got = None
        self.done.emit(self.token, self.seconds, got)


class StripJob(QThread):
    """strip_pictures() off the window's thread: got(path, [QImage])."""
    got = Signal(object, object)

    def __init__(self, path: Path, duration: float, size: tuple[int, int]):
        super().__init__()
        self.path, self.duration, self.size = path, duration, size
        self.engine = ""  # who made them, once done

    def run(self) -> None:
        from ..errors import ConversionError
        from .frames import qimage
        try:
            pictures, self.engine = strip_pictures(self.path, self.duration, self.size)
            pictures = [qimage(p) for p in pictures]
        except (ConversionError, OSError, subprocess.SubprocessError, ValueError):  # FFmpeg missing: no strip
            pictures = []
        self.got.emit(self.path, pictures)
