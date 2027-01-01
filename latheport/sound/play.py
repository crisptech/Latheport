"""The sound editor's playback: the timeline (the edit, not the file) pushed to the sound output as it plays.

A thread reads the timeline a chunk at a time and pushes it into a reelport SoundFeed, which holds a quarter second
and plays it on the default output; where the speakers are comes from the device's own clock (feed.now), so the
play head follows what is heard. The effects rack (`rack`) is applied on the way, and a
rack set while playing is heard from the next chunk. The feed is made by `make_feed(rate, channels)`, so tests can watch what is
pushed."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from typing import Any

import numpy as np

from . import model
from . import rack as fxrack

CHUNK = 4096  # frames read from the timeline at a time


def reelport_feed(rate: int, channels: int) -> Any:
    import reelport
    return reelport.SoundFeed(rate, channels)


class Playback:
    """Plays a timeline's frames start..end. `frame()` is where the speakers are; `ended` turns true once the
    last frame has been heard."""

    def __init__(self, make_feed: Callable[[int, int], Any] = reelport_feed):
        self.make_feed = make_feed
        self.feed: Any = None
        self._format: tuple[int, int] | None = None
        self._gen = 0
        self._thread: threading.Thread | None = None
        self.playing = False
        self.ended = False
        self.start = self.end = 0
        self.rate = 1
        self.rack: fxrack.Rack = ()  # read by the pushing thread before every chunk
        self._ahead: deque[tuple[int, np.ndarray]] = deque(maxlen=64)  # (first frame, sound) pushed, for `heard`

    def play(self, tl: model.Timeline, start: int, end: int | None = None) -> None:
        """Plays from frame `start` to `end` (default: the end of the timeline). Raises reelport's error when there
        is no sound output."""
        end = len(tl) if end is None else min(end, len(tl))
        self.play_chunks(fxrack.stream(tl, start, end, self.rack, CHUNK, live=lambda: self.rack), tl.rate, tl.channels,
                         start, end)

    def play_chunks(self, chunks: Iterator[np.ndarray], rate: int, channels: int, start: int, end: int) -> None:
        """Plays sound made as it is needed: `chunks` gives frames start..end in order."""
        self.stop()
        if start >= end:
            return
        fmt = (rate, channels)
        if self.feed is None or self._format != fmt:
            self.close()
            self.feed = self.make_feed(*fmt)
            self._format = fmt
        self.rate, self.start, self.end = rate, start, end
        self._gen += 1
        self._ahead.clear()
        self.feed.play(start / rate)
        # only now: a recording's thread asks the feed where the speakers are as soon as `playing` is true, and a feed
        # not yet told to play would answer with where it last stopped
        self.playing, self.ended = True, False
        self._thread = threading.Thread(target=self._push, args=(self._gen, self.feed, chunks, start, end),
                                        name="sound editor playback", daemon=True)
        self._thread.start()

    def _push(self, gen: int, feed: Any, chunks: Iterator[np.ndarray], pos: int, end: int) -> None:
        buf: np.ndarray | None = None
        off = 0
        while gen == self._gen:
            if pos >= end:
                if feed.now() * self.rate >= end - 0.5:  # its clock may lose a hair to rounding
                    self.ended = True
                    return
                time.sleep(0.01)
                continue
            if buf is None:
                buf = np.ascontiguousarray(next(chunks), np.float32)
                off = 0
                self._ahead.append((pos, buf))
            took = feed.push(buf[off:]) if gen == self._gen else 0
            off += took
            if off >= len(buf):
                pos += len(buf)
                buf = None
            elif took == 0:
                time.sleep(0.01)

    def frame(self) -> int:
        """The frame the speakers are playing (the start until the sound comes)."""
        if not self.playing or self.feed is None:
            return self.start
        return int(min(max(self.feed.now() * self.rate, self.start), self.end))

    def heard(self) -> list[np.ndarray]:
        """The sound the speakers have played since the last call (a meter's input), at most the last 5 s of it."""
        out, now = [], self.frame()
        while self._ahead and self._ahead[0][0] < now:
            at, buf = self._ahead.popleft()
            if at >= now:  # the pushing thread dropped older ones meanwhile
                self._ahead.appendleft((at, buf))
                break
            out.append(buf[:now - at])
            if at + len(buf) > now:
                self._ahead.appendleft((now, buf[now - at:]))
                break
        return out

    def stop(self) -> None:
        if not self.playing:
            return
        self._gen += 1
        if self._thread is not None:
            self._thread.join(2)
            self._thread = None
        self.playing = False
        if self.feed is not None:
            self.feed.stop(self.start / self.rate)

    def close(self) -> None:
        self.stop()
        if self.feed is not None:
            self.feed.close()
            self.feed = None
            self._format = None
