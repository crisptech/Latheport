"""The sound editor's speed and pitch: a stretch made longer or shorter at the same pitch, higher or lower at the same
length, or both at once as a tape running faster.

`change(tl, a, b, speed, semitones, scratch)`: timeline frames a..b at `speed` (2 is twice as fast) and `semitones`
higher. Returns (first, last, sound): what to put in place of frames first..last.

How: reelport's Stretcher changes the speed and leaves the pitch, one way for a single voice (speech, a solo) and one
for everything else, chosen by `one_voice` unless `voice` says. For the pitch the sound is first
made as many times longer as it shall get higher, then resampled back to its length, which raises everything in it by
that. Where the stretch has a neighbour, 5 ms of the old sound fade into the new and back, so no joint clicks."""

from __future__ import annotations

import contextlib
import gc
import traceback
from collections.abc import Callable, Iterable, Iterator
from fractions import Fraction
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .. import theme
from ..chrome import Dialog
from ..fields import plain
from . import model, resample
from .jobs import Maker
from .play import Playback

SLOWEST, FASTEST = 0.25, 4.0
MOST_SEMITONES = 12.0
JOINT_S = 0.005
PULL = 1 << 16
# One voice: this much of it repeats itself (speech 0.77 to 0.93, chords and mixes to 0.71), and the pitch moves in this
# share of the moments (speech 0.69 to 0.91, played notes to 0.24).
VOICE_REPEATS, VOICE_MOVES = 0.75, 0.6
LISTEN_S = 12.0  # how much of the result is made to listen to


def parts(speed: float, semitones: float, keep: bool = True) -> tuple[float, Fraction]:
    """(the stretcher's speed, how many times faster it is then played) for a speed and a pitch. ValueError when the
    stretcher can't go that far."""
    if not SLOWEST <= speed <= FASTEST or abs(semitones) > MOST_SEMITONES:
        raise ValueError(f"the speed goes from {SLOWEST:.0%} to {FASTEST:.0%}, the pitch {MOST_SEMITONES:g} semitones each way")
    if not keep:
        return 1.0, Fraction(speed).limit_denominator(2000)
    up = Fraction(2 ** (semitones / 12)).limit_denominator(2000)  # within 0.001 semitones
    own = float(speed / up) if up != 1 else speed
    if not SLOWEST <= own <= FASTEST:
        raise ValueError("that is too slow and too high at once" if own < 1 else "that is too fast and too low at once")
    return own, up


def length(n: int, speed: float) -> int:
    return max(1, round(n / speed))


def change(tl: model.Timeline, a: int, b: int, speed: float, semitones: float, scratch: Path,
           progress: Callable[[float], None] | None = None, keep: bool = True,
           voice: bool | None = None) -> tuple[int, int, model.Source]:
    """See the top of this file. `keep` False: the pitch goes with the speed, and `semitones` isn't used. `voice`: one
    voice alone or not; None finds out."""
    a, b = max(0, a), min(len(tl), b)
    if a >= b:
        raise ValueError("an empty stretch")
    own, up = parts(speed, semitones, keep)
    total = length(b - a, speed)
    rate = tl.rate
    if own != 1 and voice is None:
        voice = one_voice(tl, a, b)

    def step(of: int, k: int) -> Callable[[float], None] | None:
        return None if progress is None else lambda f: progress((k + f) / of)
    if up == 1:
        made = _exactly(_stretched(tl, a, b, own, bool(voice)), total) if own != 1 else _as_it_is(tl, a, b)
        return a, b, model.record(_joined(made, total, tl, a, b), total, rate, tl.channels, scratch, progress)
    middle = None
    piece = model.Timeline.of(rate, tl.channels, tl.slice(a, b))
    try:
        if own != 1:
            n = length(b - a, own)
            middle = model.record(_exactly(_stretched(tl, a, b, own, bool(voice)), n), n, rate, tl.channels, scratch, step(2, 0))
            piece = model.Timeline(middle)
        made = resample.pieces(piece, rate, rate * up)[1]
        out = model.record(_joined(_exactly(made, total), total, tl, a, b), total, rate, tl.channels, scratch,
                           step(2, 1) if own != 1 else progress)
    except BaseException as e:
        traceback.clear_frames(e.__traceback__)  # they hold views of the file that goes now
        raise
    finally:
        if middle is not None:  # gone at once: an hour of it is 1.4 GB
            path = middle.path
            made = piece = middle = None
            gc.collect()
            with contextlib.suppress(OSError):
                path.unlink(missing_ok=True)
    return a, b, out


def _as_it_is(tl: model.Timeline, a: int, b: int) -> Iterator[np.ndarray]:
    for i in range(a, b, PULL):
        yield tl.frames(i, min(i + PULL, b))


def one_voice(tl: model.Timeline, a: int, b: int) -> bool:
    """Whether frames a..b are one voice: most of the loud sound repeats itself at one pitch of 60 to 500 Hz, and that
    pitch keeps moving, as in speech and singing; played notes stand still. From up to 300 moments spread over it."""
    n = max(256, round(tl.rate * 2048 / 48000))
    if b - a < 4 * n:
        return False
    size = 2 ** (2 * n - 1).bit_length()
    window = np.hanning(n)
    own = np.fft.irfft(np.abs(np.fft.rfft(window, size)) ** 2)
    first, last = round(tl.rate / 500), round(tl.rate / 60)
    own = own[first:last + 1] / own[0]
    seen = []
    for at in np.unique(np.linspace(a, b - n - n // 2, min(300, (b - a) // n)).astype(np.int64)):
        x = tl.frames(int(at), int(at) + n + n // 2).astype(np.float64)
        two = []
        for part in (x[:n], x[n // 2:n // 2 + n]):  # 21 ms apart, to see the pitch move
            repeats = np.fft.irfft((np.abs(np.fft.rfft(part * window[:, None], size, axis=0)) ** 2).sum(axis=1))
            r = repeats[first:last + 1] / own / max(repeats[0], 1e-12)
            k = int(np.argmax(r))
            two.append((repeats[0], min(1.0, r[k]), first + k))
        seen.append(two)
    loud, same, period = np.array(seen).transpose(2, 0, 1)
    if loud.max() <= 1e-9 or (loud * same).sum() < VOICE_REPEATS * loud.sum():
        return False
    cents = np.abs(1200 * np.log2(period[:, 1] / period[:, 0]))
    clear = (loud.min(axis=1) > loud.max() * 1e-4) & (same[:, 1] > 0.7) & (cents < 200)
    return bool(clear.any() and np.mean(cents[clear] > 8) >= VOICE_MOVES)


def _stretched(tl: model.Timeline, a: int, b: int, speed: float, voice: bool) -> Iterator[np.ndarray]:
    import reelport
    with reelport.Stretcher(tl.rate, tl.channels, speed, "voice" if voice else "music") as s:
        for x in _as_it_is(tl, a, b):
            s.push(np.ascontiguousarray(x, np.float32))
            while len(y := s.pull(PULL)):
                yield y
        s.finish()
        while not s.ended:
            y = s.pull(PULL)
            if len(y):
                yield y
            elif not s.ended:
                raise RuntimeError("the stretcher stopped halfway")


def _exactly(blocks: Iterable[np.ndarray], n: int) -> Iterator[np.ndarray]:
    """The blocks cut off, or filled up with their last frame, at `n` frames (the engines round to a frame or two)."""
    last = None
    for x in blocks:
        if n <= 0:
            return
        x = x[:n]
        n -= len(x)
        last = x[-1:] if len(x) else last
        yield x
    if n > 0 and last is not None:
        yield np.repeat(last, n, axis=0)


def _joined(blocks: Iterable[np.ndarray], n: int, tl: model.Timeline, a: int, b: int) -> Iterator[np.ndarray]:
    """`n` frames that start as the old sound does at a and end as it does at b, where it goes on there."""
    ramp = min(round(tl.rate * JOINT_S), n // 2, (b - a) // 2)
    up = ((np.arange(ramp) + 0.0) / max(1, ramp)).astype(np.float32)[:, None]  # 0 at the joint itself
    old_first = tl.frames(a, a + ramp) if a > 0 else None
    old_last = tl.frames(b - ramp, b) if b < len(tl) else None
    at = 0
    for x in blocks:
        for old, start, share in ((old_first, 0, up), (old_last, n - ramp, up[::-1])):
            s, e = max(at, start), min(at + len(x), start + ramp)
            if old is not None and s < e:
                x = x.copy()
                g = share[s - start:e - start]
                x[s - at:e - at] = x[s - at:e - at] * g + old[s - start:e - start] * (1 - g)
        at += len(x)
        yield x


class SpeedBox(Dialog):
    """Asks for the speed (or the length) and the pitch of frames a..b, and plays how it will sound; the window then
    makes it. `playback` is the window's own, so its effects are heard too."""
    accepted_with = Signal(float, float, bool, object)  # speed, semitones, keep the pitch, one voice (None: find out)

    def __init__(self, parent: QWidget | None, tl: model.Timeline, a: int, b: int, scratch: Path, playback: Playback):
        super().__init__(parent, "Speed and pitch", theme.THEME)
        self.tl, self.a, self.b, self.scratch, self.playback = tl, a, b, scratch, playback
        self.seconds = seconds = (b - a) / tl.rate
        self.job: Maker | None = None
        self._speed = 1.0  # as asked for: the box shows it rounded
        self.heard = QTimer(self, interval=100)  # while what was made to listen to plays
        grid = QGridLayout(self.body)
        grid.setContentsMargins(18, 8, 18, 16)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.speed = QDoubleSpinBox(minimum=SLOWEST * 100, maximum=FASTEST * 100, decimals=1, singleStep=5, value=100)
        self.speed.setSuffix(" %")
        self.length = QDoubleSpinBox(minimum=round(seconds / FASTEST, 3), maximum=round(seconds / SLOWEST, 3) + 0.001,
                                     decimals=3, singleStep=max(0.01, round(seconds / 50, 2)), value=seconds)
        self.length.setSuffix(" s")
        self.pitch = QDoubleSpinBox(minimum=-MOST_SEMITONES, maximum=MOST_SEMITONES, decimals=2, singleStep=1, value=0)
        self.pitch.setSuffix(" semitones")
        plain(self.speed, self.length, self.pitch)
        self.keep = QCheckBox("Keep the pitch when the speed changes")
        self.keep.setChecked(True)
        for row, (name, w) in enumerate((("Speed", self.speed), ("New length", self.length), ("Pitch", self.pitch))):
            label = QLabel(name)
            label.setBuddy(w)
            w.setAccessibleName(name)
            w.setKeyboardTracking(False)
            grid.addWidget(label, row, 0)
            grid.addWidget(w, row, 1)
        grid.addWidget(self.keep, 3, 0, 1, 2)
        self.sound = QComboBox()
        self.sound.setAccessibleName("Kind of sound")
        for text, what in (("Automatic", None), ("Music and everything else", False), ("One voice: speech or a solo", True)):
            self.sound.addItem(text, what)
        label = QLabel("Kind of sound")
        label.setBuddy(self.sound)
        grid.addWidget(label, 4, 0)
        grid.addWidget(self.sound, 4, 1)
        self.said = QLabel("")
        self.said.setWordWrap(True)
        grid.addWidget(self.said, 5, 0, 1, 2)
        row = QHBoxLayout()
        row.setSpacing(8)  # the window's own layouts have none
        self.listen_button = QPushButton("Listen")
        self.listen_button.setToolTip(f"Plays the first {LISTEN_S:g} s as they will be")
        self.cancel = QPushButton("Cancel")
        self.ok = QPushButton("Change")
        self.ok.setDefault(True)
        row.addWidget(self.listen_button)
        row.addStretch(1)
        row.addWidget(self.cancel)
        row.addWidget(self.ok)
        grid.addLayout(row, 6, 0, 1, 2, Qt.AlignBottom)
        grid.setColumnStretch(1, 1)
        self.speed.valueChanged.connect(lambda v: self._set(v / 100, self.speed))
        self.length.valueChanged.connect(lambda v: self._set(min(FASTEST, max(SLOWEST, self.seconds / v)), self.length))
        self.pitch.valueChanged.connect(lambda _: self._fit())
        self.keep.toggled.connect(lambda _: self._fit())
        self.listen_button.clicked.connect(self.listen)
        self.heard.timeout.connect(lambda: self.quiet() if self.playback.ended else None)
        self.finished.connect(lambda _: self._done())
        self.cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self._yes)
        self._fit()

    def values(self) -> tuple[float, float, bool]:
        return self._speed, self.pitch.value() if self.keep.isChecked() else 0.0, self.keep.isChecked()

    def _set(self, speed: float, by: QDoubleSpinBox):
        self._speed = speed
        for box, value in ((self.speed, speed * 100), (self.length, self.seconds / speed)):
            if box is not by:
                box.blockSignals(True)
                box.setValue(value)
                box.blockSignals(False)
        self._fit()

    def _fit(self):
        speed, semitones, keep = self.values()
        self.pitch.setEnabled(keep)
        self.sound.setEnabled(keep)
        why = ""
        try:
            parts(speed, semitones, keep)
        except ValueError as e:
            why = f"{e}".capitalize()
        same = speed == 1 and semitones == 0
        if not why and not keep and not same:
            why = f"The pitch goes {abs(12 * np.log2(speed)):.1f} semitones {'up' if speed > 1 else 'down'} with it, as on a tape"
        self.said.setText(why)
        can = not same and (not why or not keep)
        self.ok.setEnabled(can)
        self.listen_button.setEnabled(can)

    def _yes(self):
        values = *self.values(), self.sound.currentData()
        self.accept()  # ends what plays, so the window is free for the change
        self.accepted_with.emit(*values)

    def listen(self):
        """Plays the first seconds of what is asked for; stops when they play."""
        if self.playback.playing:
            self.quiet()
            return
        if self.job is not None:
            return
        speed, semitones, keep = self.values()
        voice = self.sound.currentData()
        if voice is None and keep:  # as the whole of it will be found, not these first seconds
            voice = one_voice(self.tl, self.a, self.b)
        b = min(self.b, self.a + round(LISTEN_S * speed * self.tl.rate))
        self.job = Maker(lambda progress: change(self.tl, self.a, b, speed, semitones, self.scratch, progress, keep, voice))
        self.job.made.connect(lambda made: self._play(made[2]))
        self.job.failed.connect(lambda e: self.said.setText(f"Can't do that: {e}"))
        self.job.finished.connect(self._made)
        self.job.start()

    def _made(self):
        self.job = None

    def _play(self, source: model.Source):
        if not self.isVisible():
            return
        try:
            self.playback.play(model.Timeline(source), 0)
        except Exception as e:  # noqa: BLE001 - no sound output: said here
            self.said.setText(f"Can't play: {e}")
            return
        self.listen_button.setText("Stop")
        self.heard.start()

    def quiet(self):
        self.heard.stop()
        self.playback.stop()
        self.listen_button.setText("Listen")

    def _done(self):
        if self.job is not None:
            self.job.requestInterruption()
            self.job.wait(30000)
        self.quiet()
