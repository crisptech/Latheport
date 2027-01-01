"""Smaller copies of heavy videos, for playing only: export and saved pictures always read the files themselves.

A copy is made by itself when a file is one the graphics card can't decode (DNxHR, H.264 in 4:2:2 and the like from full HD
up, ProRes above it), is larger than 4K, or when playing it fell behind. It has every frame at its own time, half as high (540 to 1080 lines),
a keyframe every half second. Copies lie in Latheport's data folder, named after the file's path, size and date, and the ones
used longest ago go when together they take more than MOST."""

from __future__ import annotations

import contextlib
import hashlib
import os
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .. import engines, paths
from ..errors import EngineMissingError
from . import media
from . import sequence as seq

MOST = 20 << 30  # bytes


def folder() -> Path:
    return Path(paths.data_dir()) / "video-proxies"


def place(path: str) -> Path:
    s = os.stat(path)
    key = f"{os.path.normcase(os.path.abspath(path))}|{s.st_size}|{s.st_mtime_ns}"
    return folder() / (hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:24] + ".mp4")


def heavy(a: media.About) -> bool:
    """Whether a file is too much to play as it is, from what is known about it."""
    if a.kind != seq.FILE or not a.width:
        return False
    size = a.width * a.height
    if size > 4096 * 2304 * 1.2:
        return True
    if size < 1920 * 1080:
        return False
    return a.slow


# FFmpeg that gets no further for this long (seconds) is stopped: on the graphics card, which now and then freezes it while
# other programs use the card too, and without the card. To start it always gets the longer time: it runs below normal
# priority, and on a full processor its first word took 8.8 s. At the end it says nothing while it moves the whole file to put
# its table in front: it gets the time a slow disk takes for that as well (octets a second).
SILENT = (10.0, 60.0)
SLOW_DISK = 20e6


def command(src: str, out: str, high: int, card: bool, writes: bool = True) -> list[str]:
    """`card`: whether the graphics card reads the film, and writes the copy too if it `writes`."""
    from ..editor.playback import colour_filters, ffmpeg_matrix
    to = max(360, min(1080, high // 2)) // 2 * 2
    # a file that names no matrix is read as HD; its copy is small, so it has to name it
    chain = ",".join([*colour_filters(ffmpeg_matrix(Path(src))), f"scale=-2:{to}:flags=area"])
    video = ["-c:v", "h264_nvenc", "-preset", "p3", "-cq", "24", "-bf", "0"] if card and writes else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-bf", "0"]
    return [engines.require("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-hwaccel", "auto" if card else "none", "-i", src,
            # a little sound too, never heard: the time of a file counts from whichever of them begins first
            "-map", "0:v:0", "-map", "0:a?", "-c:a", "pcm_s16le", "-ac", "1", "-ar", "8000", "-vf", chain, "-pix_fmt", "yuv420p", *video, "-g", "15", "-fps_mode", "passthrough", "-enc_time_base", "demux",
            "-avoid_negative_ts", "disabled", "-movflags", "+faststart", "-progress", "pipe:1", "-f", "mp4", out]


class Proxies:
    """Makes copies on a thread, one at a time. `changed(path, part)` is called from there: how far it is, 1 when it is
    there, below 0 when it couldn't be made."""

    def __init__(self, changed: Callable[[str, float], None] = lambda p, f: None) -> None:
        self.changed, self.on = changed, True
        self._card = True  # until it freezes
        self._ready: dict[str, str] = {}
        self._failed: set[str] = set()
        self._todo: deque[media.About] = deque()
        self._now: tuple[str, subprocess.Popen] | None = None
        self._cond = threading.Condition()
        self._closed = False
        self._thread: threading.Thread | None = None

    def swap(self, path: str) -> str:
        """The file to open for playing `path`."""
        return self._ready.get(path, path) if self.on else path

    def look(self, a: media.About, always: bool = False) -> None:
        """Takes the copy of a file that is there, or makes one if it is heavy (or `always`)."""
        with contextlib.suppress(OSError):
            at = place(a.path)
            if at.is_file():
                os.utime(at)
                if a.path not in self._ready:
                    self._ready[a.path] = str(at)
                    self.changed(a.path, 1.0)
                return
            if a.path in self._failed or not self.on or not (always or heavy(a)) or a.height <= 720:
                return
            with self._cond:
                if self._closed or any(x.path == a.path for x in self._todo) or self._now and self._now[0] == a.path:
                    return
                self._todo.append(a)
                if self._thread is None:
                    self._thread = threading.Thread(target=self._run, name="video proxies", daemon=True)
                    self._thread.start()
                self._cond.notify()

    @property
    def waiting(self) -> bool:
        return bool(self._todo or self._now)

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._todo.clear()
            if self._now:
                self._now[1].kill()
            self._cond.notify()
        if self._thread:
            self._thread.join(10)

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._todo and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                a = self._todo[0]
            done = False
            try:
                done = self._make(a)
            except (OSError, EngineMissingError, RuntimeError):
                pass
            with self._cond:
                self._now = None
                if self._todo and self._todo[0] is a:
                    self._todo.popleft()
                if self._closed:
                    return
            if not done:
                self._failed.add(a.path)
            self.changed(a.path, 1.0 if done else -1.0)

    def _make(self, a: media.About) -> bool:
        from .export import encoders
        at = place(a.path)
        at.parent.mkdir(parents=True, exist_ok=True)
        self._tidy(at.parent)
        part = at.with_suffix(f".{os.getpid()}.part")
        slow = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        try:
            for card in (True, False) if self._card else (False,):
                with self._cond:
                    if self._closed:
                        return False
                    p = subprocess.Popen(command(a.path, str(part), a.height, card, "h264_nvenc" in encoders()), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         text=True, creationflags=engines.NO_WINDOW | slow)
                    self._now = a.path, p
                told, far, size, heard, over = 0.0, "", 0, [0, SILENT[1]], threading.Event()
                watch = threading.Thread(target=self._watch, args=(p, heard, over, card), name="video proxies watch", daemon=True)
                watch.start()
                for line in p.stdout:
                    k, _, v = line.strip().partition("=")
                    if k == "total_size" and v.isdigit():
                        size = int(v)
                    if k == "out_time_us" and v.lstrip("-").isdigit():
                        if v != far:
                            far = v
                            heard[0] += 1
                            heard[1] = SILENT[not card]
                            if int(v) / 1e6 > a.seconds - 0.2:
                                heard[1] = SILENT[not card] + size / SLOW_DISK
                        if time.perf_counter() - told > 0.3:
                            told = time.perf_counter()
                            self.changed(a.path, min(0.99, max(0.0, int(v) / 1e6 / max(a.seconds, 0.1))))
                p.stdout.close()
                p.wait()
                over.set()
                watch.join()
                if p.returncode == 0 and self._fits(a, part):
                    os.replace(part, at)
                    self._ready[a.path] = str(at)
                    return True
            return False
        finally:
            with contextlib.suppress(OSError):
                part.unlink(missing_ok=True)

    def _watch(self, p: subprocess.Popen, heard: list, over: threading.Event, card: bool) -> None:
        """Stops FFmpeg when it gets no further. `heard`: how often it did, and the seconds it may take. (Counted in short
        waits: the time the PC sleeps doesn't count.)"""
        quiet, was, step = 0.0, -1, 0.1
        while not over.wait(step):
            quiet = quiet + step if heard[0] == was else 0.0
            was = heard[0]
            if quiet > heard[1]:
                self._card = self._card and not card
                p.kill()
                return

    @staticmethod
    def _fits(a: media.About, part: Path) -> bool:
        """Whether the copy lasts as long as the file."""
        with contextlib.suppress(ValueError):
            b = media.about(str(part))
            return bool(b.width) and abs(b.width / b.height - a.width / a.height) < 0.02 * a.width / a.height
        return False

    @staticmethod
    def _tidy(at: Path) -> None:
        """Takes away the copies used longest ago when there are too many."""
        all_ = sorted(((f.stat().st_mtime, f.stat().st_size, f) for f in at.glob("*.mp4")), reverse=True)
        total = 0
        for _, size, f in all_:
            total += size
            if total > MOST:
                with contextlib.suppress(OSError):
                    f.unlink()
        for f in at.glob("*.part"):
            with contextlib.suppress(OSError):
                if time.time() - f.stat().st_mtime > 3600:
                    f.unlink()
