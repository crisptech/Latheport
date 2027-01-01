"""Captions (latheport/video/captions.py): in from subtitle files, from speech, and out again."""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
from itertools import pairwise

import pytest

pytest.importorskip("reelport")
pytest.importorskip("PySide6")
from latheport.errors import ConversionError
from latheport.video import captions, titles
from latheport.video import sequence as seq
from latheport.video.captions import Line


@pytest.fixture(autouse=True)
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def empty(w=1920, h=1080, rate=25):
    return seq.Sequence("", w, h, Fraction(rate), tracks=(seq.Track(seq.VIDEO, "Video 1"), seq.Track(seq.SOUND, "Sound 1")))


SAID = [Line(0.4, 1.2, "Hello there"), Line(2.0, 3.0, "Two\nrows"), Line(3.0, 4.0, "Grüße, 世界 <b>&")]


@pytest.mark.parametrize("fmt", list(captions.FORMATS))
def test_through_the_timeline_and_every_format(tmp_path, fmt):
    said = [replace(x, text=x.text.replace("<b>", "b")) for x in SAID] if fmt == "sbv" else SAID  # SBV has no way to write a <
    s, tid, n = captions.placed(empty(), said)
    assert n == 3 and s.track(tid).name == "Captions" and s.tracks[1].id == tid  # over the video, under nothing
    f = tmp_path / f"a.{fmt}"
    captions.write(f, captions.lines(s))
    back = captions.read(f)
    assert [(round(x.start, 2), round(x.end, 2), x.text) for x in back] == [(x.start, x.end, x.text) for x in said]


def test_lines_that_overlap_follow_each_other():
    s, tid, n = captions.placed(empty(), [Line(0, 4, "a"), Line(2, 3, "b"), Line(2, 5, "c"), Line(-3, -1, "gone")], at=25)
    assert [(c.at, c.end, captions.text_of(c)) for c in s.track(tid).clips] == [(25, 75, "a"), (75, 100, "b"), (100, 150, "c")]
    assert n == len(s.track(tid).clips)


def test_a_second_file_gets_its_own_track_and_what_is_hidden_stays_in():
    s, one, _ = captions.placed(empty(), SAID[:1])
    s, two, _ = captions.placed(s, SAID[1:])
    assert [s.track(t).name for t in (one, two)] == ["Captions", "Captions 2"]
    s = seq._put(s, replace(s.track(one), hidden=True))
    assert [x.text for x in captions.lines(s)] == [x.text for x in SAID[1:]]
    with pytest.raises(seq.CantDo):
        captions.placed(s, [])


def test_rows_end_where_one_row_does_and_fit():
    s = empty()
    foot = [titles.path_of(titles.from_note(captions.note(t, s))[0]).boundingRect().bottom() for t in ("HHH", "HHH\nHHH", "HHH\nHHH\nHHH")]
    assert max(foot) - min(foot) < 0.01
    tall = empty(1080, 1920)
    line = "A long line that would never fit next to itself on a phone"
    for s, text, rows in ((empty(), f"{line} {line}", 2), (tall, line, 2), (tall, f"{line} {line}", 4)):
        got = titles.from_note(captions.note(text, s))[0]
        assert got["text"]["text"].count("\n") + 1 >= rows and got["text"]["text"].split() == text.split()
        assert titles.path_of(got).boundingRect().width() < 1080 * s.width / s.height


def test_speech_is_parted_where_it_stops():
    got = captions.short([Line(10, 22, "This is the first thing that was said, and it took a while. Then came another one, which was longer than anybody in the room had thought it would be.")])
    assert len(got) >= 2 and got[0].text.endswith(("while.", "said,")) and got[0].start == 10 and got[-1].end == pytest.approx(22)
    assert all(len(x.text) <= 84 and x.end - x.start <= 7.5 for x in got)
    assert all(a.end == pytest.approx(b.start) for a, b in pairwise(got))
    got = captions.short([Line(0, 5, "Whoever comes to the house first, has to find the key that is under one of the flower pots")])
    assert got[0].text.endswith("first,") and len(got) == 2
    assert [len(x.text) for x in captions.short([Line(0, 11, "It went on and on")])] == [7, 9]  # shown too long in one
    words = "word " * 80
    got = captions.short([Line(0, 20, words)], most=20)
    assert " ".join(x.text for x in got) == words.strip() and max(len(x.text) for x in got) <= 40
    long = captions.short([Line(0, 5, "x" * 300)])
    assert "".join(x.text for x in long) == "x" * 300 and len(long) > 1


def test_a_short_word_stays_long_enough_where_there_is_room():
    got = captions.short([Line(0, 0.2, "Yes."), Line(0.5, 0.6, "No."), Line(5, 5.1, " ")])
    assert got == [Line(0, 0.5, "Yes."), Line(0.5, 1.3, "No.")]


def test_no_subtitles(tmp_path):
    f = tmp_path / "b.srt"
    f.write_text("1\n00:00:01,000 --> 00:00:01,000\nnever\n\n2\n00:00:02,000 --> 00:00:03,000\nseen\n", encoding="utf-8")
    assert [x.text for x in captions.read(f)] == ["seen"]
    f = tmp_path / "a.srt"
    f.write_text("nothing", encoding="utf-8")
    with pytest.raises(ConversionError):
        captions.read(f)
