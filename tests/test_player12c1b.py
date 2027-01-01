"""The player and a video's sound (M12, stage 12c-1b): when the picture plays but reelport can't play the sound
track, a note at the top says so: the sound needs FFmpeg (Install FFmpeg, then the file plays on with its sound), or
why it can't be played when FFmpeg can't help. A file whose sound plays shows no note."""

import os
import subprocess
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import engines, quickplay

from .conftest import needs
from .test_player import close_player, needs_reelport, open_player, pump, rp

pytestmark = [needs_reelport, needs("ffmpeg")]


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


@pytest.fixture(autouse=True)
def no_ffmpeg_to_start_with():
    """reelport's FFmpeg path is the process's: each test starts without one and leaves it as it was."""
    before = rp.ffmpeg()
    rp.set_ffmpeg(None)
    yield
    rp.set_ffmpeg(before or None)


def make(out, video: list[str], sound: list[str]):
    """A 3 s clip made by FFmpeg in the test's folder: a test picture and a tone, coded as asked."""
    r = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-v", "error", "-threads", "2",
                        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=3", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=3", *video, *sound, str(out)],
                       capture_output=True, creationflags=engines.NO_WINDOW, check=False)
    assert r.returncode == 0, r.stderr[-300:]
    return out


FFMPEG = engines.find("ffmpeg")  # found before any test hides it
H264 = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast"]


@pytest.fixture
def wma_mkv(tmp_path):
    """H.264, which reelport plays itself, with WMA sound (A_MS/ACM in Matroska), which only FFmpeg decodes."""
    return make(tmp_path / "wma.mkv", H264, ["-c:a", "wmav2"])


def sound_line(session) -> str:
    return str(session.stats().get("sound") or "")


def test_a_videos_sound_that_needs_ffmpeg_says_so_and_offers_to_install_it(app, wma_mkv, settings, monkeypatch):
    real = engines.find("ffmpeg")
    have = {"ffmpeg": None}
    monkeypatch.setattr(engines, "find", lambda key: have.get(key))
    calls = []

    def install(key, log=None):
        calls.append(key)
        time.sleep(0.3)  # an install takes a while: nothing below may count on it being done at once
        have["ffmpeg"] = real if len(calls) > 1 else None  # the first try fails, the second works
        return have["ffmpeg"] is not None
    monkeypatch.setattr(engines, "install", install)
    monkeypatch.setattr(quickplay, "find_ffmpeg", lambda: "")
    p, session = open_player(app, wma_mkv, settings)
    try:
        # the picture plays (no message over it), the note says the sound needs FFmpeg
        assert pump(app, lambda: p.sound_note.isVisible()), (p.state, sound_line(session))
        assert p.state == rp.State.PLAYING and not p.error and not p.panel.isVisible()
        assert p.sound_note.title.text() == "This file's sound needs FFmpeg"
        assert "isn't installed" in p.sound_note.text.text()
        assert not p.sound_note.action.isHidden() and p.sound_note.action.text() == "Install FFmpeg"
        assert sound_line(session).startswith("none (") and rp.ffmpeg() == ""
        # an install that fails says so in the note and offers to try again
        p.sound_note.action.click()
        assert pump(app, lambda: "couldn't be installed" in p.sound_note.text.text()), p.sound_note.text.text()
        assert p.sound_note.action.text() == "Try again" and calls == ["ffmpeg"] and not p.error
        # one that works: the path goes to reelport, the file plays on with its sound (FFmpeg's), the note goes
        p.sound_note.action.click()
        # ("none (... FFmpeg may play it ...)" is the line without sound, so the name alone proves nothing)
        assert pump(app, lambda: p.state == rp.State.PLAYING and "FFmpeg" in sound_line(session)
                    and not sound_line(session).startswith("none")), sound_line(session)
        assert calls == ["ffmpeg", "ffmpeg"] and rp.ffmpeg() == real
        assert pump(app, lambda: not p.sound_note.isVisible(), timeout=3)
        assert "FFmpeg" not in session.stats()["decoder"]  # the picture is still reelport's own
    finally:
        close_player(app, p, session)
        p.sound_note.close()


def test_a_videos_sound_ffmpeg_cant_play_says_why(app, wma_mkv, settings, tmp_path, monkeypatch):
    # an "FFmpeg" that isn't one: reelport has a path, but neither it nor FFmpeg can play the sound
    fake = tmp_path / "fake" / "ffmpeg.exe"
    fake.parent.mkdir()
    fake.write_bytes(b"not a program")
    monkeypatch.setattr(engines, "find", lambda key: str(fake) if key == "ffmpeg" else None)
    monkeypatch.setattr(quickplay, "find_ffmpeg", lambda: str(fake))
    rp.set_ffmpeg(str(fake))
    p, session = open_player(app, wma_mkv, settings)
    try:
        assert pump(app, lambda: p.sound_note.isVisible()), (p.state, sound_line(session))
        assert p.state == rp.State.PLAYING and not p.error
        assert p.sound_note.title.text() == "This file's sound can't be played"
        text = p.sound_note.text.text()
        assert text == "The picture plays without it. Its sound is in a format Latheport can't play (A_MS/ACM).", text
        assert "FFmpeg can't either" not in text and len(text) < 260
        assert p.sound_note.action.isHidden()  # nothing to install
        # the cross puts it away
        p.sound_note.close_btn.click()
        assert not p.sound_note.isVisible()
    finally:
        close_player(app, p, session)
        p.sound_note.close()


@pytest.mark.parametrize("name,video,sound", [
    ("mp2.mkv", H264, ["-c:a", "mp2", "-b:a", "192k"]),
    ("mpeg2-mp2.vob", ["-c:v", "mpeg2video", "-q:v", "4"], ["-c:a", "mp2", "-b:a", "192k"]),
    ("silent.mp4", H264, ["-an"]),
])
def test_a_video_whose_sound_plays_or_that_has_none_shows_no_note(app, settings, tmp_path, monkeypatch, name, video, sound):
    # the control: MP2 (reelport's own since 12c-1b, through Windows' decoder) with no FFmpeg at all, and a file
    # with no sound track, play with no note
    monkeypatch.setattr(engines, "find", lambda key: None)
    monkeypatch.setattr(quickplay, "find_ffmpeg", lambda: "")
    path = make(tmp_path / name, video, sound)
    p, session = open_player(app, path, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING and p.sound_tries == 0), (p.state, sound_line(session), p.sound_tries)
        line = sound_line(session)
        if name == "silent.mp4":
            assert line.startswith("none (no sound track")
        else:
            assert line.startswith("MP2 in") and "FFmpeg" not in line, line
        assert not p.sound_note.isVisible() and not p.error
    finally:
        close_player(app, p, session)
        p.sound_note.close()


def test_sound_problems_are_read_from_reelports_sound_line():
    from latheport.player import FFMPEG_MAY, sound_problem, sound_why
    assert sound_problem("MP2 in MPEG-PS, 48000 Hz, 2 channels") is None
    assert sound_problem("none (no sound track)") is None
    why = sound_problem(f"none (no sound track in a codec reelport decodes (A_MS/ACM found); {FFMPEG_MAY}: give reelport its path (rp_set_ffmpeg))")
    assert why is not None and FFMPEG_MAY in why
    # in the user's words: no "reelport" or "codec", the kind named as the file names it
    assert sound_why(why) == "Its sound is in a format Latheport can't play (A_MS/ACM)."
    assert sound_why("MPEG audio layer I (MP1) is recognised but not decoded; FFmpeg can't either: it crashed") == \
        "Its sound is in a format Latheport can't play (MPEG audio layer I (MP1))."
    assert sound_why("damaged file: the first MP3 frame's header does not parse") == "Its sound is damaged."
    assert sound_why("x; FFmpeg can't either: it crashed") == "Its sound is in a format Latheport can't play."
    assert len(sound_why("y" * 400 + " (" + "z" * 300 + " found)")) <= 200
    for w in (why, "x", "damaged"):
        assert "reelport" not in sound_why(w) and "codec" not in sound_why(w)


@pytest.mark.parametrize("ext", ["mp2", "mpa"])
def test_mp2_and_mpa_files_are_the_players_and_play(tmp_path, ext):
    """The two kinds added with MP2 sound (Open with, Default apps): each is the player's and plays, its sound
    decoded by Windows' MPEG audio decoder, with no FFmpeg path set."""
    path = tmp_path / f"tone.{ext}"
    made = subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                           "sine=frequency=440:duration=1", "-c:a", "mp2", "-b:a", "128k", "-f", "mp2", str(path)],
                          capture_output=True, check=False)
    assert made.returncode == 0, made.stderr
    assert quickplay.playable(str(path))
    rp.set_ffmpeg(None)
    sound = [t for t in rp.probe(str(path))["tracks"] if t["kind"] == "sound"]
    assert len(sound) == 1 and sound[0]["playable"] and not sound[0]["ffmpeg"], sound
