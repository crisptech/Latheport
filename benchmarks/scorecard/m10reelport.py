"""The reelport side of m10editor.py: a Playback with the interface of latheport.editor.playback.Playback over
reelport's frames for the host (the draft 10b wires into the editor), the probe as media.probe answers, and the
timeline pictures as timeline_pictures gives them (Pillow pictures, 48 tall)."""

from __future__ import annotations

from pathlib import Path

import reelport
import shiboken6
from PySide6.QtCore import QObject, QWinEventNotifier, Signal
from PySide6.QtGui import QImage

STATES = {reelport.State.OPENING: "loading", reelport.State.PLAYING: "playing", reelport.State.PAUSED: "paused",
          reelport.State.STOPPED: "paused", reelport.State.ENDED: "ended", reelport.State.ERROR: "error",
          reelport.State.CLOSED: "closed", reelport.State.IDLE: "idle"}


class ReelportPlayback(QObject):
    """One video, playing through reelport with no window: frame(QImage, seconds) for each frame handed over,
    state("playing", "paused", "ended"...). Every call returns at once. reelport keeps only the newest frame; the
    window's thread takes it when the frame event fires (a QWinEventNotifier), copying it straight into a new
    QImage (the one copy on the processor)."""
    frame = Signal(object, float)
    state = Signal(str)
    _state = Signal(str)
    _ready = Signal()

    def __init__(self, path: Path, muted: bool = False):
        super().__init__()
        self.player = reelport.Player(path, host_frames=True, paused=True, muted=muted)
        self.playing = False
        self.ended = False
        self.until = None
        self._size: tuple[int, int] | None = None
        # PySide6 takes the HANDLE as a pointer, not an int
        self._notifier = QWinEventNotifier(shiboken6.VoidPtr(self.player.frames_event))
        # activated(HANDLE) can't reach Python (no conversion for HANDLE): signal to signal, the argument dropped
        self._notifier.activated.connect(self._ready)
        self._ready.connect(self._take)
        self._notifier.setEnabled(True)
        self._state.connect(self._changed)
        self.player.on_event(self._event)   # a Python thread of the player's: queued to the window's

    def _event(self, ev) -> None:
        if ev.kind == reelport.EventKind.STATE:
            self._state.emit(STATES.get(ev.state, "loading"))

    def _take(self, *_):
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
                self.frame.emit(image, got.pts)
                return
            self._size = (got.width, got.height)

    def _changed(self, state: str) -> None:
        if state == "playing":
            self.playing = True
        elif state != "loading":
            self.playing = False
        self.ended = state == "ended"
        self.state.emit(state)

    def set_size(self, w: int, h: int) -> None:
        self.player.frames_size(int(w), int(h))

    def play(self, until: float | None = None) -> None:
        self.playing = True
        self.until = until
        self.player.pause_at(until)
        self.player.play()

    def pause(self) -> None:
        self.playing = False
        self.until = None
        self.player.pause()

    def seek(self, seconds: float) -> None:
        self.until = None
        self.player.seek(max(0.0, seconds))

    def step(self, frames: int) -> None:
        self.playing = False
        self.until = None
        self.player.frame_step(1 if frames > 0 else -1)

    def set_speed(self, speed: float) -> None:
        self.player.speed = min(4.0, max(0.25, round(speed * 20) / 20))

    def stats(self) -> dict:
        s = self.player.stats()
        s["frames_drawn"], s["frames_replaced"] = self.player.frames_counts()
        return s

    def close(self) -> None:
        self._notifier.setEnabled(False)
        self.player.on_event(None)
        self.player.close()


def probe_facts(path: Path) -> dict:
    """reelport's probe as media.probe answers: duration (s), width, height (turned as shown), fps, audio, rate."""
    m = reelport.probe(path)
    facts = {"duration": float(m.get("duration") or 0.0), "audio": False, "rate": 48000}
    for t in m.get("tracks", []):
        if t["kind"] == "video" and t.get("width") and "width" not in facts:
            w, h = int(t["width"]), int(t["height"])
            if int(t.get("rotation") or 0) % 180 == 90:
                w, h = h, w
            facts["width"], facts["height"] = w, h
            fps = float(t.get("fps") or 0.0)
            facts["fps"] = fps if 0 < fps <= 1000 else 25.0
        elif t["kind"] == "sound" and not facts["audio"]:
            facts["audio"] = True
            facts["rate"] = int(t.get("rate") or 48000)
    return facts


def strip_pictures(path: Path, duration: float, size: tuple[int, int], count: int = 24, tall: int = 48) -> list:
    """timeline_pictures through reelport: Pillow RGB pictures, `tall` pixels tall."""
    from PIL import Image
    return [Image.frombytes("RGB", (p.width, p.height), p.bgra, "raw", "BGRX") for p in reelport.strip(path, count, tall)]
