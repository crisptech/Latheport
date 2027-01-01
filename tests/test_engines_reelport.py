"""engines.to_reelport: the editors' files may come through FFmpeg, and nothing else that asks reelport changes by it."""

from __future__ import annotations

import subprocess

import pytest

reelport = pytest.importorskip("reelport")
from latheport import engines
from latheport.converters import media
from latheport.editor import playback

pytestmark = pytest.mark.skipif(not engines.find("ffmpeg"), reason="it is about FFmpeg")


@pytest.fixture
def dnxhr(tmp_path):
    f = tmp_path / "a.mov"
    subprocess.run([engines.require("ffmpeg"), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25", "-t", "1", "-c:v", "dnxhd", "-profile:v", "dnxhr_lb", "-pix_fmt", "yuv422p", str(f)],
                   check=True, creationflags=engines.NO_WINDOW)
    return f


def test_the_editors_see_it_and_the_trimmer_still_sends_it_to_ffmpeg(dnxhr):
    from latheport.video import media as video_media
    assert not any(t["playable"] for t in reelport.probe(dnxhr)["tracks"])  # nobody told reelport yet
    before = media.reelport_streams(dnxhr)
    a = video_media.about(str(dnxhr))
    assert reelport.ffmpeg() and (a.width, a.height, a.slow) == (320, 180, True)
    assert reelport.probe(dnxhr)["tracks"][0]["playable"]
    playback._probed.clear()
    assert playback.probe(dnxhr)["engine"] == "ffmpeg"
    assert before is None and media.reelport_streams(dnxhr) is None


def test_without_ffmpeg_it_is_said_why(dnxhr, without_engine):
    from latheport.video import media as video_media
    without_engine("ffmpeg")
    with pytest.raises(ValueError, match=r"needs FFmpeg, which isn't installed"):
        video_media.about(str(dnxhr))


def test_a_picture_stays_a_picture_and_a_moving_one_moves(tmp_path):
    from latheport.video import media as video_media
    from latheport.video import sequence as seq
    for name, more in (("a.png", ("-frames:v", "1")), ("a.jpg", ("-frames:v", "1")), ("a.bmp", ("-frames:v", "1")), ("a.gif", ("-t", "1"))):
        f = tmp_path / name
        subprocess.run([engines.require("ffmpeg"), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10", *more, str(f)], check=True,
                       creationflags=engines.NO_WINDOW)
        a = video_media.about(str(f))
        assert (a.width, a.height, a.kind) == (320, 180, seq.FILE if name == "a.gif" else seq.STILL)
