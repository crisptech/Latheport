"""What the Export window asks: a preset to begin with, and everything in it to change. The rows fit what is chosen (ProRes has a
kind and no bitrate, a WAV has no picture), so what they give (`preset()`) is always something export.py can make."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict, replace
from fractions import Fraction
from typing import Any

from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QLabel,
    QSpinBox,
    QWidget,
)

from .. import resets
from ..fields import plain
from ..photo.panels import AskGrid
from . import export as ex
from . import sequence as seq

KEY = "video/export"  # the settings of the last export, as JSON
OWN = "Your own settings"
FILES = {"mp4": "MP4", "mov": "MOV", "mkv": "MKV", "webm": "WebM", "gif": "GIF", "png": "PNG, a picture for each frame",
         "wav": "WAV, sound only", "flac": "FLAC, sound only", "mp3": "MP3, sound only", "m4a": "M4A, sound only"}
VIDEOS = {"h264": "H.264", "hevc": "HEVC (H.265)", "vvc": "H.266 (VVC)", "av1": "AV1", "vp9": "VP9", "prores": "ProRes", "dnxhr": "DNxHR", "ffv1": "FFV1, lossless"}
SOUNDS = {"aac": "AAC", "opus": "Opus", "mp3": "MP3", "flac": "FLAC, lossless", "pcm": "PCM, uncompressed", "none": "No sound"}
VIDEO_IN = {"mp4": ("h264", "hevc", "vvc", "av1"), "mov": ("h264", "hevc", "prores", "dnxhr"),
            "mkv": ("h264", "hevc", "vvc", "av1", "vp9", "ffv1"), "webm": ("vp9", "av1")}
SOUND_IN = {"mp4": ("aac", "none"), "mov": ("aac", "pcm", "none"), "mkv": ("aac", "opus", "mp3", "flac", "pcm", "none"), "webm": ("opus", "none"),
            "gif": ("none",), "png": ("none",), "wav": ("pcm",), "flac": ("flac",), "mp3": ("mp3",), "m4a": ("aac",)}
RATED = ("h264", "hevc", "vvc", "av1", "vp9")  # made to a quality or a bitrate; the others are what their kind is
KINDS = {"prores": ((10, "Proxy"), (30, "LT"), (50, "422"), (80, "422 HQ"), (95, "4444")),
         "dnxhr": ((10, "LB"), (30, "SQ"), (60, "HQ"), (85, "HQX (10 bits)"), (97, "444 (10 bits)"))}
HDR = ("hevc", "vvc")
SLOW_KBPS = 10000  # H.266 at 30 Mbit/s takes three times as long as at quality 70 (VMAF 99.77 against 99.55)
ALWAYS_DEEP = ("prores", "vvc")
DEEP = {"hevc": "10 bits", "vvc": "10 bits", "av1": "10 bits", "vp9": "10 bits", "ffv1": "16 bits", "png": "16 bits"}
MOST = {"mp3": 320, "opus": 510}  # kbit/s
SHORT = ((2160, "4K"), (1440, "1440p"), (1080, "1080p"), (720, "720p"), (480, "480p"), (360, "360p"))
RATES = ("23.976", "24", "25", "29.97", "30", "48", "50", "59.94", "60", "120")


def kind_of(p: ex.Preset) -> int:
    return ex._bands(p.quality, ex.EDGES[p.video])


def fit(p: ex.Preset) -> ex.Preset:
    """The nearest settings that go together."""
    v = p.video if p.video in VIDEO_IN.get(p.container, ()) else VIDEO_IN.get(p.container, ("none",))[0]
    s = p.sound if p.sound in SOUND_IN[p.container] else SOUND_IN[p.container][0]
    p = replace(p, video=v, sound=s, sound_kbps=min(p.sound_kbps, MOST.get(s, 640)))
    hdr = p.hdr and v in HDR
    ten = v in ALWAYS_DEEP or (kind_of(p) >= 3 if v == "dnxhr" else hdr or p.ten_bit and (v in DEEP or p.container in DEEP))
    return replace(p, hdr=hdr, ten_bit=ten, kbps=p.kbps if v in RATED else 0, card=p.card and v in ex.CARDS)


def size_in(text: str) -> int | None:
    """The short side somebody typed: "1080", "1080p" or "1920 x 1080"."""
    m = re.fullmatch(r"\s*(\d+)\s*(?:p|[x×*]\s*(\d+))?\s*", text, re.IGNORECASE)
    return min(int(x) for x in m.groups() if x) or None if m else None


def rate_in(text: str) -> Fraction | None:
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*", text)
    return ex._fraction(float(m[1].replace(",", "."))) or None if m else None


def remember(settings: Any, p: ex.Preset) -> None:
    settings.setValue(KEY, json.dumps({**asdict(p), "rate": str(Fraction(p.rate))}))


def last(settings: Any) -> ex.Preset | None:
    """The settings of the last export, or None: never one, or something else is written there."""
    try:
        row = json.loads(str(settings.value(KEY) or ""))
        named = next((p for p in ex.PRESETS if p.name == row["name"]), None)
        return named or fit(ex.Preset(OWN, str(row["container"]), str(row["video"]), int(row["quality"]), max(0, int(row["kbps"])), max(0, int(row["size"])),
                                      max(Fraction(0), Fraction(row["rate"])), bool(row["ten_bit"]), str(row["sound"]), int(row["sound_kbps"]),
                                      bool(row["card"]), bool(row["hdr"])))
    except (ValueError, TypeError, KeyError, ZeroDivisionError):
        return None


class ExportBox:
    """The rows in `grid`. `told(ok)` hears whether what is typed can be made, and that rows came or went."""

    def __init__(self, grid: AskGrid, s: seq.Sequence, begin: ex.Preset | None, told: Callable[[bool], None]) -> None:
        self.s, self.told = s, told
        self.frames = s.end
        self.filling = False
        self.grid, self.labels = grid, {}

        def row(name: str, w: QWidget) -> Any:
            grid.put(name, w)
            self.labels[w] = grid.itemAtPosition(grid.rows - 1, 0).widget()
            return w

        def pick(name: str, items: dict | None = None, typed: bool = False) -> QComboBox:
            w = row(name, QComboBox())
            w.setEditable(typed)
            for k, words in (items or {}).items():
                w.addItem(words, k)
            if typed:
                w.setInsertPolicy(QComboBox.NoInsert)
                w.editTextChanged.connect(self._typed)
            else:
                w.activated.connect(self._picked)
            return w
        self.which = row("Preset", QComboBox())
        for p in ex.PRESETS:
            self.which.addItem(p.name)
        self.which.addItem(OWN)
        self.which.activated.connect(self._begin)
        self.file = pick("Format", FILES)
        self.pictures = grid.part("Picture")
        self.video = pick("Codec", VIDEOS)
        self.kind = pick("Kind")
        self.size = pick("Size", {0: f"Same as the timeline ({s.width} × {s.height})"}, True)
        for n, words in SHORT:
            _, w, h = ex._sizes(s, n)
            self.size.addItem(f"{words} ({w} × {h})", n)
        self.size.setToolTip("Pick one, or type another: 1080, or 1920 x 1080. The shape stays the timeline's")
        self.rate = pick("Frame rate", {0: f"Same as the timeline ({float(s.rate):.6g})"}, True)
        for words in RATES:
            self.rate.addItem(words, ex._fraction(float(words)))
        self.rate.setToolTip("Pick one, or type another")
        self.by = pick("Control", {False: "Quality", True: "Bitrate"})
        self.quality = row("Quality", QSpinBox(minimum=1, maximum=100, singleStep=5))
        self.quality.setSuffix(" of 100")
        self.quality.setToolTip("1 is the smallest file, 100 the best picture")
        self.mbit = row("Bitrate", QDoubleSpinBox(minimum=0.1, maximum=800, decimals=1, suffix=" Mbit/s"))
        self.depth = pick("Colours")
        self.card = pick("Encoder", {True: "The graphics card if it can (faster)", False: "The processor (smaller files)"})
        self.sounds = grid.part("Sound")
        self.sound = pick("Sound codec", SOUNDS)
        self.kbit = row("Sound bitrate", QSpinBox(minimum=32, maximum=640, singleStep=32, suffix=" kbit/s"))
        plain(self.quality, self.mbit, self.kbit)
        for w in (self.quality, self.mbit, self.kbit):
            w.valueChanged.connect(self._typed)
        self.said = QLabel("")
        self.said.setObjectName("muted")
        self.said.setWordWrap(True)
        self.base = begin if begin in ex.PRESETS else ex.PRESETS[0]  # what a right-click on a setting goes back to
        self._defaults()
        self.now = begin or ex.PRESETS[0]
        self._show(self.now)

    # ---- what is chosen

    def preset(self) -> ex.Preset | None:
        """What the rows say, or None while something typed isn't a size or a rate."""
        size, rate = self._of(self.size, size_in), self._of(self.rate, rate_in)
        if size is None or size and not (16 <= size and max(ex._sizes(self.s, size)[1:]) <= 16384):
            return None
        if rate is None or rate and not 1 <= rate <= 240:
            return None
        q = KINDS[self.now.video][self.kind.currentIndex()][0] if self.now.video in KINDS and self.kind.count() else self.quality.value()
        kbps = 0
        if self.by.currentData():
            kbps = round(self.mbit.value() * 1000) if self.now.kbps else self._usual(size, rate)
        return fit(ex.Preset(self.which.currentText(), self.file.currentData(), self.video.currentData() or "none", q, kbps, size, rate,
                             self.depth.currentData() in ("deep", "hdr"), self.sound.currentData() or "none", self.kbit.value(), bool(self.card.currentData()),
                             self.depth.currentData() == "hdr"))

    @staticmethod
    def _of(w: QComboBox, read: Callable[[str], Any]) -> Any:
        i = w.findText(w.currentText())
        return w.itemData(i) if i >= 0 else read(w.currentText())

    def _usual(self, size: int, rate: Fraction | int) -> int:
        """A bitrate to begin with, in kbit/s: 6 Mbit for 1080p at 30."""
        _, w, h = ex._sizes(self.s, size)
        return max(500, round(w * h * float(rate or self.s.rate) / 1e4) // 100 * 100)

    # ---- the rows

    def _usually(self) -> ex.Preset:
        """The preset it began with, as near as the kinds of file and video chosen now allow."""
        p = fit(replace(self.base, container=self.file.currentData()))
        return fit(replace(p, video=self.video.currentData())) if self.video.count() else p

    def _defaults(self) -> None:
        def data(w: QComboBox, of: Callable[[ex.Preset], Any]) -> Callable[[], int]:
            return lambda: max(0, w.findData(of(self._usually())))

        def typed(w: QComboBox, of: Callable[[ex.Preset], Any], words: Callable[[Any], str]) -> Callable[[], str]:
            def text() -> str:
                v = of(self._usually())
                i = next((k for k in range(w.count()) if w.itemData(k) == v), -1)
                return w.itemText(i) if i >= 0 else words(v)
            return text
        for w, default in (
                (self.which, 0), (self.file, lambda: self.file.findData(self.base.container)),
                (self.video, lambda: max(0, self.video.findData(fit(replace(self.base, container=self.file.currentData())).video))),
                (self.kind, lambda: kind_of(self._usually())), (self.size, typed(self.size, lambda p: p.size, str)),
                (self.rate, typed(self.rate, lambda p: p.rate, lambda v: f"{float(v):.6g}")), (self.by, data(self.by, lambda p: bool(p.kbps))),
                (self.quality, lambda: self._usually().quality), (self.mbit, lambda: self._bits() / 1000),
                (self.depth, data(self.depth, lambda p: "hdr" if p.hdr else "deep" if p.ten_bit else "")), (self.card, data(self.card, lambda p: p.card)),
                (self.sound, data(self.sound, lambda p: p.sound)), (self.kbit, lambda: self._usually().sound_kbps)):
            resets.on(w, default, also=(self.labels[w],))

    def _bits(self) -> int:
        size, rate = self._of(self.size, size_in), self._of(self.rate, rate_in)
        return self._usually().kbps or self._usual(size or 0, rate or 0)

    def _begin(self, i: int) -> None:
        if i < len(ex.PRESETS):
            self.base = ex.PRESETS[i]
            self._show(ex.PRESETS[i])

    def _picked(self) -> None:
        """Something that other rows hang on."""
        self.which.setCurrentIndex(len(ex.PRESETS))
        p = self.preset()
        if p is None:  # what is typed stays as it is, for the person to finish
            self._tell()
            return
        self._show(p)

    def _typed(self) -> None:
        if not self.filling:
            self.which.setCurrentIndex(len(ex.PRESETS))
            self._tell()

    def _show(self, p: ex.Preset) -> None:
        self.filling = True
        name, p = p.name, fit(p)
        self.now = p
        self.which.setCurrentIndex(max(0, self.which.findText(name)))
        drawn, rated = not p.sound_only, p.video in RATED
        self._list(self.video, {k: VIDEOS[k] for k in VIDEO_IN.get(p.container, ())}, p.video)
        self._list(self.sound, {k: SOUNDS[k] for k in SOUND_IN[p.container]}, p.sound)
        self._list(self.kind, dict(enumerate(x[1] for x in KINDS.get(p.video, ()))), kind_of(p) if p.video in KINDS else 0)
        deep = DEEP.get(p.video) or DEEP.get(p.container)
        self._list(self.depth, {**({} if p.video in ALWAYS_DEEP else {"": "8 bits"}), "deep": deep, **({"hdr": "10 bits, HDR (HLG)"} if p.video in HDR else {})} if deep else {},
                   "hdr" if p.hdr else "deep" if p.ten_bit else "")
        for w, v in ((self.file, p.container), (self.by, bool(p.kbps)), (self.card, p.card)):
            w.setCurrentIndex(w.findData(v))
        for w, v, other in ((self.size, p.size, str(p.size)), (self.rate, p.rate, f"{float(p.rate):.6g}")):
            i = next((k for k in range(w.count()) if w.itemData(k) == v), -1)
            if i >= 0:
                w.setCurrentIndex(i)
            w.setEditText(w.itemText(i) if i >= 0 else other)
        self.quality.setValue(p.quality)
        self.mbit.setValue((p.kbps or self._usual(p.size, p.rate)) / 1000)
        self.kbit.setMaximum(MOST.get(p.sound, 640))
        self.kbit.setValue(p.sound_kbps)
        for w, on in ((self.video, p.container in VIDEO_IN), (self.kind, p.video in KINDS), (self.size, drawn), (self.rate, drawn), (self.by, rated),
                      (self.quality, rated and not p.kbps), (self.mbit, rated and bool(p.kbps)), (self.depth, bool(deep)), (self.card, p.video in ex.CARDS),
                      (self.sound, len(SOUND_IN[p.container]) > 1), (self.kbit, p.sound in ("aac", "opus", "mp3"))):
            w.setVisible(on)
            self.labels[w].setVisible(on)
        self.pictures.setVisible(drawn)
        self.sounds.setVisible(len(SOUND_IN[p.container]) > 1 or p.sound in ("aac", "opus", "mp3"))
        self.filling = False
        self._tell()

    @staticmethod
    def _list(w: QComboBox, items: dict, now: Any) -> None:
        w.clear()
        for k, words in items.items():
            w.addItem(words, k)
        w.setCurrentIndex(w.findData(now))

    def of(self, frames: int) -> None:
        """How much of the sequence it will be."""
        self.frames = frames
        self._tell()

    def _tell(self) -> None:
        """One line of what will come out, or of what is wrong."""
        p = self.preset()
        if p is None:
            size = self._of(self.size, size_in)
            wrong = size is None or size and not (16 <= size and max(ex._sizes(self.s, size)[1:]) <= 16384)
            self.said.setText("Type a size such as 1080, or 1920 x 1080." if wrong else "Type a frame rate from 1 to 240.")
        else:
            secs = float(self.frames / self.s.rate)
            note = ""
            words = [f"{int(secs) // 60}:{int(secs) % 60:02d} long"]
            if not p.sound_only:
                _, w, h = ex._sizes(self.s, p.size)
                rate = float(p.rate or self.s.rate)
                words = [f"{w} × {h}", f"{rate:.6g} frames a second", *words]
                if rate > float(self.s.rate) + 0.01:
                    note = f" The timeline has {float(self.s.rate):.6g}, so some pictures show more than once."
            if p.kbps:
                size = (p.kbps + (p.sound_kbps if p.sound != "none" else 0)) * secs / 8000
                words.append(f"about {size:.0f} MB" if size >= 1 else "under 1 MB")
            elif p.video in RATED:
                note = " How big the file gets depends on the picture; Bitrate sets it." + note
            if p.video == "vvc":
                note += " Few players, phones and websites play H.266 yet, and it takes much longer than HEVC on a graphics card."
                if p.kbps > SLOW_KBPS:
                    note += " This bitrate makes it slower still: set it by Quality instead."
            self.said.setText(", ".join(words) + "." + note)
        self.told(p is not None)
