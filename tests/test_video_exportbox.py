"""The Export window (latheport/video/exportbox.py): its presets and every setting in them, what goes with what, sizes and rates
somebody types, and that whatever can be chosen is really made (read back with ffprobe). The last settings come back."""

from __future__ import annotations

import time
from dataclasses import replace
from fractions import Fraction

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QFileDialog, QSpinBox, QWidget

pytest.importorskip("reelport")
from latheport.photo.panels import AskGrid
from latheport.video import export as ex
from latheport.video import exportbox as eb
from latheport.video import sequence as seq
from tests.test_video_export import FF, NO_H266, colour, probe, project_of, wav

pytestmark = pytest.mark.skipif(not FF, reason="no FFmpeg")


@pytest.fixture
def make():
    QApplication.instance() or QApplication([])
    kept = []

    def one(begin=None, w=1920, h=1080, rate=Fraction(30), frames=300):
        s = replace(project_of(colour(0, frames, (0.2, 0.4, 0.6)), rate=rate)[1], width=w, height=h)
        host = QWidget()
        said = []
        box = eb.ExportBox(AskGrid(host), s, begin, said.append)
        box.heard = said
        kept.append((host, box))
        return box
    yield one
    for host, _ in kept:
        host.deleteLater()


def choose(w, data):
    w.setCurrentIndex(w.findData(data))
    w.activated.emit(w.currentIndex())


def seen(box):
    return {label.text() for w, label in box.labels.items() if not w.isHidden()}


def test_each_preset_shows_as_it_is(make):
    box = make()
    for i, p in enumerate(ex.PRESETS):
        assert eb.fit(p) == p
        box.which.setCurrentIndex(i)
        box.which.activated.emit(i)
        got = box.preset()
        assert got == p, p.name
        assert box.heard[-1] is True


def test_only_the_rows_that_matter_are_there(make):
    box = make()
    assert {"Codec", "Size", "Frame rate", "Control", "Quality", "Encoder", "Sound codec"} <= seen(box) and not {"Kind", "Bitrate"} & seen(box)
    choose(box.by, True)
    assert "Bitrate" in seen(box) and "Quality" not in seen(box) and box.preset().kbps == 6200 and box.which.currentText() == eb.OWN
    choose(box.file, "mov")
    choose(box.video, "prores")
    assert "Kind" in seen(box) and not {"Bitrate", "Control", "Encoder", "Colours"} & seen(box)
    assert box.preset().ten_bit and box.preset().kbps == 0
    choose(box.file, "wav")
    assert seen(box) == {"Preset", "Format"} and box.preset().sound == "pcm" and box.preset().sound_only
    choose(box.file, "gif")
    assert seen(box) == {"Preset", "Format", "Size", "Frame rate"}


def test_a_size_and_a_rate_can_be_typed(make):
    box = make()
    box.rate.setEditText("48")
    box.size.setEditText("1280 x 720")
    p = box.preset()
    assert (p.rate, p.size, p.name) == (48, 720, eb.OWN) and "1280 × 720, 48 frames a second" in box.said.text() and "more than once" in box.said.text()
    for text, rate in (("29,97", Fraction(30000, 1001)), ("23.98", Fraction(24000, 1001)), ("12.5", Fraction(25, 2)), ("60", 60)):
        box.rate.setEditText(text)
        assert box.preset().rate == rate
    for bad in ("", "fast", "0", "1000", "-5"):
        box.rate.setEditText(bad)
        assert box.preset() is None and box.heard[-1] is False and "frame rate" in box.said.text(), bad
        choose(box.sound, "none")
        assert box.rate.currentText() == bad  # left for the person to finish
    box.rate.setEditText("30")
    for bad in ("big", "5", "99999"):
        box.size.setEditText(bad)
        assert box.preset() is None and "size" in box.said.text()
    box.size.setCurrentIndex(0)
    assert box.preset().size == 0 and box.heard[-1] is True


def test_h266_is_always_ten_bits_and_says_who_can_play_it(make):
    box = make()
    assert "H.266" not in box.said.text()
    choose(box.video, "vvc")
    p = box.preset()
    assert (p.container, p.video, p.ten_bit, p.hdr) == ("mp4", "vvc", True, False)
    assert [box.depth.itemData(i) for i in range(box.depth.count())] == ["deep", "hdr"]
    assert "play H.266 yet" in box.said.text() and not box.card.isVisibleTo(box.card.parentWidget())
    choose(box.depth, "hdr")
    assert box.preset().hdr and box.preset().ten_bit
    choose(box.video, "h264")
    assert not box.preset().ten_bit and not box.preset().hdr and "H.266" not in box.said.text()


def test_h266_says_that_it_is_slow_and_slower_at_a_high_bitrate(make):
    box = make()
    choose(box.video, "vvc")
    assert "takes much longer than HEVC on a graphics card" in box.said.text() and "Quality" not in box.said.text()
    choose(box.by, True)
    box.mbit.setValue(4)
    assert "Quality" not in box.said.text()
    box.mbit.setValue(30)
    assert "set it by Quality instead" in box.said.text()
    choose(box.video, "hevc")
    assert "Quality" not in box.said.text() and "longer" not in box.said.text()


def test_a_bitrate_says_how_big_the_file_will_be(make):
    box = make(frames=1800)
    choose(box.by, True)
    box.mbit.setValue(8)
    assert box.preset().kbps == 8000 and "about 61 MB" in box.said.text()  # (8000 + 192) kbit x 60 s
    box.of(900)
    assert "about 31 MB" in box.said.text() and "0:30 long" in box.said.text()


def test_the_last_settings_come_back_and_nonsense_does_not(make, tmp_path):
    kept = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    assert eb.last(kept) is None
    eb.remember(kept, ex.PRESETS[4])
    assert eb.last(kept) == ex.PRESETS[4]
    own = ex.Preset(eb.OWN, "mkv", "av1", 55, 0, 1440, Fraction(60000, 1001), True, "opus", 128, True)
    eb.remember(kept, own)
    assert eb.last(kept) == own and make(eb.last(kept)).preset() == own
    for bad in ("x", "[]", '{"name": "Your own settings"}', '{"name": 1, "container": "exe", "video": "", "quality": 1, "kbps": 0, "size": 0, "rate": "1/0"}'):
        kept.setValue(eb.KEY, bad)
        assert eb.last(kept) is None, bad


ALL = [pytest.param(c, v, d, marks=NO_H266 if v == "vvc" else ()) for c, vs in eb.VIDEO_IN.items() for v in vs for d in (("", "deep", "hdr") if v == "hevc" else ("deep", "hdr") if v == "vvc" else ("", "deep") if v in eb.DEEP else ("",))]


@pytest.mark.graphics_card
@pytest.mark.parametrize(("container", "video", "depth"), ALL)
def test_every_picture_that_can_be_chosen_is_made(container, video, depth, tmp_path):
    p, s = project_of(colour(0, 6, (0.2, 0.4, 0.6)), w=320, h=180)
    pr = eb.fit(ex.Preset("x", container, video, 50, rate=Fraction(24000, 1001), sound="none", ten_bit=depth == "deep", hdr=depth == "hdr"))
    assert (pr.container, pr.video) == (container, video)
    ex.export(p, s, pr, tmp_path / f"a.{container}", scratch=tmp_path)
    v = probe(tmp_path / f"a.{container}")["streams"][0]
    assert v["codec_name"] == {"dnxhr": "dnxhd"}.get(video, video) and v["r_frame_rate"] == "24000/1001" and (v["width"], v["height"]) == (320, 180)
    assert ("10le" in v["pix_fmt"] or "16le" in v["pix_fmt"]) == pr.ten_bit
    assert (v.get("color_transfer") == "arib-std-b67") == pr.hdr


@pytest.mark.graphics_card
@pytest.mark.parametrize(("container", "sound"), [(c, k) for c, ks in eb.SOUND_IN.items() for k in ks if k != "none"])
def test_every_sound_that_can_be_chosen_is_made(container, sound, tmp_path):
    import numpy as np
    f = wav(tmp_path / "in.wav", 0.3 * np.sin(np.arange(24000) / 20))
    p, s = project_of(colour(0, 12, (0.2, 0.4, 0.6)), w=320, h=180, sound=[seq.Clip(0, 12, source=f, total=12)])
    pr = eb.fit(ex.Preset("x", container, eb.VIDEO_IN.get(container, ("none",))[0], 30, sound=sound, sound_kbps=96))
    assert pr.sound == sound
    ex.export(p, s, pr, tmp_path / f"a.{container}", scratch=tmp_path)
    a = next(x for x in probe(tmp_path / f"a.{container}")["streams"] if x["codec_type"] == "audio")
    assert a["codec_name"] == {"pcm": "pcm_s24le"}.get(sound, sound)


@pytest.mark.graphics_card
def test_the_window_makes_what_was_set_and_remembers_it(tmp_path, monkeypatch):
    from latheport.video import window
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(window.paths, "data_dir", lambda: str(tmp_path / "data"))
    w = window.VideoWindow()
    try:
        w.settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
        w.show()
        w.step("x", lambda s: seq.put(s, s.tracks[0].id, [colour(0, 60, (0.2, 0.4, 0.6))]))
        w.ask_export()
        rows, ok = w.box.rows, w.box.ok
        rows.rate.setEditText("quick")
        assert not ok.isEnabled()
        rows.rate.setEditText("12.5")
        rows.size.setEditText("180")
        choose(rows.card, False)
        assert ok.isEnabled()
        out = tmp_path / "made.mp4"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: (str(out), ""))
        ok.click()
        t = time.time()
        while not out.exists() and time.time() - t < 30:
            QApplication.processEvents()
            time.sleep(0.01)
        v = probe(out)["streams"][0]
        assert v["r_frame_rate"] == "25/2" and (v["width"], v["height"]) == (320, 180)
        w.wait()
        w.ask_export()
        assert w.box.rows.preset().rate == Fraction(25, 2) and w.box.rows.which.currentText() == eb.OWN
        w.box.reject()
    finally:
        w.saved = w.project
        w.close()


def test_the_numbers_can_be_read(tmp_path, monkeypatch):
    from latheport.video import window
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(window.paths, "data_dir", lambda: str(tmp_path / "data"))
    w = window.VideoWindow()
    try:
        w.settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
        w.show()
        w.step("x", lambda s: seq.put(s, s.tracks[0].id, [colour(0, 60, (0.2, 0.4, 0.6))]))
        for ask, boxes in ((w.ask_export, lambda: (w.box.rows.quality, w.box.rows.kbit)), (w.ask_sequence, lambda: w.box.findChildren(QSpinBox))):
            ask()
            QApplication.processEvents()
            assert len(boxes()) == 2
            for b in boxes():
                room = b.lineEdit()  # a style can leave it no width at all
                assert room.width() > room.fontMetrics().horizontalAdvance(b.text()) + 11 and room.height() >= room.fontMetrics().height() - 2
            w.box.reject()
    finally:
        w.saved = w.project
        w.close()
