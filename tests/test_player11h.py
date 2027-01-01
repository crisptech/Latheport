"""Stage 11h of the player: subtitles. The files found beside a video, how they and the video's own tracks are
named, which one shows when a video opens, the Subtitles menu, V, G and H, a dropped subtitle file, the encoding
and the settings; and with reelport, a video opened with a subtitle file beside it and one with a picture track.
Each choice rule has a case that must pick otherwise."""

import os
import shutil
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import subtitles

from .test_player import close_player, needs_reelport, open_player, pump, rp
from .test_player7b import fake_player

ROOT = Path(__file__).resolve().parents[1]
FX = ROOT.parent / "reelport" / "reelport" / "fixtures"


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


def touch(*paths: Path) -> None:
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("1\n00:00:00,500 --> 00:00:01,000\nHi\n", encoding="utf-8")


class T:
    """A subtitle track as reelport lists it."""

    def __init__(self, id, language="", name="", codec="subrip", default=False, forced=False, playable=True, why=""):
        self.kind, self.id, self.language, self.name, self.codec = rp.TrackKind.SUBTITLE if rp else 3, id, language, name, codec
        self.default, self.forced, self.playable, self.why, self.selected = default, forced, playable, why, False


# ---------------------------------------------------------------- the files beside a video

def test_the_files_beside_a_video_are_found_by_its_name(tmp_path):
    v = tmp_path / "Film (2020).mkv"
    v.write_bytes(b"")
    mine = [tmp_path / "Film (2020).srt", tmp_path / "Film (2020).en.srt", tmp_path / "film (2020).DE.forced.ass",
            tmp_path / "Subs" / "Film (2020).fr.vtt", tmp_path / "subtitles" / "Film (2020)" / "2_English.srt",
            tmp_path / "Film (2020).idx"]
    others = [tmp_path / "Film (2020) extras.srt", tmp_path / "Other.srt", tmp_path / "Film (2020).txt",
              tmp_path / "Film (2020).sub", tmp_path / "Subs" / "Other.srt", tmp_path / "Film (2020).nfo"]
    touch(*mine, *others)
    got = subtitles.beside(v)
    assert {f.name for f in got} == {f.name for f in mine}
    assert got[0].name == "Film (2020).srt"  # named exactly after the video comes first
    # a .sub without an .idx is MicroDVD text: listed
    (tmp_path / "Film (2020).idx").unlink()
    assert "Film (2020).sub" in {f.name for f in subtitles.beside(v)}
    assert subtitles.beside(tmp_path / "missing" / "x.mkv") == []


def test_names_say_the_language_and_the_menu_names_tracks():
    assert [subtitles.language_name(c) for c in ("en", "eng", "pt-BR", "DE", "forced", "x", "sdh")] == [
        "English", "English", "Portuguese", "German", "", "", ""]
    v = Path("C:/v/Film.mkv")
    assert subtitles.tags(v, Path("C:/v/Film.en.forced.srt")) == ["en", "forced"]
    assert subtitles.file_label(v, Path("C:/v/Subs/Film.fr.vtt")) == str(Path("Subs/Film.fr.vtt"))
    assert subtitles.track_label(T(3, "eng", "SDH", forced=True)) == "English, SDH (forced)  ·  SRT"
    assert subtitles.track_label(T(4, "und", "", "hdmv_pgs_subtitle")) == "Track 4  ·  Blu-ray"
    assert subtitles.track_label(T(5, "fre", "French", "dvd_subtitle")) == "French  ·  DVD"
    assert subtitles.track_label(T(6, "eng", "Blu-ray", "hdmv_pgs_subtitle")) == "English, Blu-ray"  # not twice
    assert [subtitles.delay_text(x) for x in (0, 50, -100, 1250)] == [
        "none", "+0.05 s (later)", "-0.1 s (sooner)", "+1.25 s (later)"]


def test_what_shows_when_a_video_opens():
    v = Path("C:/v/Film.mkv")
    files = [Path("C:/v/Film.srt"), Path("C:/v/Film.de.srt"), Path("C:/v/Film.en.forced.srt")]
    tracks = [T(2, "eng"), T(3, "ger", default=True), T(4, "eng", forced=True)]
    # a file beside the video wins; the one in the person's language first, a forced one last
    assert subtitles.auto(v, files, tracks, "de") == ("file", Path("C:/v/Film.de.srt"))
    assert subtitles.auto(v, files, tracks, "fr") == ("file", Path("C:/v/Film.srt"))
    assert subtitles.auto(v, files[2:], tracks, "en") == ("file", Path("C:/v/Film.en.forced.srt"))
    # without files: the track marked default, else forced, else none; tracks reelport can't show are passed over
    assert subtitles.auto(v, [], tracks, "en") == ("track", 3)
    assert subtitles.auto(v, [], [tracks[0], tracks[2]], "en") == ("track", 4)
    assert subtitles.auto(v, [], [T(3, default=True, playable=False), tracks[2]], "en") == ("track", 4)
    assert subtitles.auto(v, [], [tracks[0]], "en") is None


# ---------------------------------------------------------------- the menu, the keys, the settings (no window)

def subs_player(app, settings, tracks=()):
    p, s = fake_player(app, settings)
    s.tracks = lambda: list(tracks)
    return p, s


def test_v_goes_through_off_the_tracks_and_the_files(app, settings, tmp_path):
    p, s = subs_player(app, settings, [T(2, "eng"), T(3, "jpn", codec="dvb_teletext", playable=False), T(4, "fre")])
    try:
        p.path = tmp_path / "film.mkv"
        p.subs_files = [tmp_path / "film.srt"]
        seen = []
        for _ in range(4):
            s.calls.clear()
            p.next_subtitles()
            seen.append((p.subs, [c for c in s.calls if c[0] in ("select_track", "load_subtitles")]))
        T3 = rp.TrackKind.SUBTITLE
        assert seen == [(("track", 2), [("select_track", (T3, 2))]), (("track", 4), [("select_track", (T3, 4))]),
                        (("file", tmp_path / "film.srt"), [("load_subtitles", (tmp_path / "film.srt", 0))]),
                        (None, [("select_track", (T3, 0))])]
        # each choice carries the delay along
        assert s.calls[-1] == ("set_subtitle_delay", (0.0,))
        # with nothing to show, V says how to get some and changes nothing
        p.subs_files = []
        s.tracks = list
        s.calls.clear()
        p.next_subtitles()
        assert s.calls == [] and "no subtitles" in p.bar.notice_text
    finally:
        p.finish()


def test_g_and_h_move_the_subtitles_and_the_delay_is_kept(app, settings, tmp_path):
    from latheport import player
    p, s = subs_player(app, settings)
    try:
        p.path = tmp_path / "film.mkv"
        for vk in (player.VK_H, player.VK_H, player.VK_H, player.VK_G):
            p.key(vk)
        assert p.subs_delay == 100
        assert [c for c in s.calls if c[0] == "set_subtitle_delay"] == [
            ("set_subtitle_delay", (50,)), ("set_subtitle_delay", (100,)), ("set_subtitle_delay", (150,)),
            ("set_subtitle_delay", (100,))]
        # a new choice keeps the delay
        s.calls.clear()
        p.show_subtitles(("file", tmp_path / "film.srt"))
        assert ("set_subtitle_delay", (100,)) in s.calls
        # a new file starts with none
        p.start_subtitles()
        assert p.subs_delay == 0 and p.subs is None
    finally:
        p.finish()


def test_the_subtitles_menu_and_its_settings(app, settings, tmp_path):
    p, s = subs_player(app, settings, [T(2, "eng", default=True), T(3, "jpn", codec="eia_608", playable=False,
                                                                  why="reelport does not show this kind of subtitles yet")])
    try:
        p.path = tmp_path / "film.mkv"
        p.subs_files = [tmp_path / "film.srt"]
        p.subs = ("track", 2)
        whole = p.menu()
        top = [a.text().split("\t")[0] for a in whole.actions() if not a.isSeparator()]
        # Chapters, then the sound tracks (14f), then Subtitles
        assert "Subtitles" in top and top.index("Subtitles") == top.index("Sound") + 1 == top.index("Chapters") + 2
        m = p.subtitle_menu(p.menu().__class__())
        acts = {a.text().split("\t")[0]: a for a in m.actions() if not a.isSeparator() and a.text()}
        assert acts["English  ·  SRT"].isChecked() and acts["English  ·  SRT"].isEnabled()
        assert not acts["Japanese  ·  captions"].isEnabled() and "yet" in acts["Japanese  ·  captions"].toolTip()
        assert not acts["Off"].isChecked() and "film.srt" in acts
        for want in ("Open a subtitle file…", "50 ms sooner", "50 ms later", "No delay",
                     "Text encoding of subtitle files", "Show subtitles when a video opens"):
            assert want in acts, want
        assert acts["Show subtitles when a video opens"].isChecked()
        # the encoding: saved, and the file shown is read again in it
        p.subs = ("file", tmp_path / "film.srt")
        s.calls.clear()
        p.set_code_page(1251)
        assert int(settings.value(subtitles.CODE_PAGE_KEY)) == 1251
        assert ("load_subtitles", (tmp_path / "film.srt", 1251)) in s.calls
        m2 = p.subtitle_menu(m.__class__())
        enc = next(a for a in m2.actions() if a.text() == "Text encoding of subtitle files").menu()
        assert [a.text() for a in enc.actions() if a.isChecked()] == ["Cyrillic (Windows-1251)"]
        # off: nothing is shown on its own when the next video opens
        p.set_auto_subtitles(False)
        s.calls.clear()
        p.start_subtitles()
        assert p.subs is None and not [c for c in s.calls if c[0] in ("select_track", "load_subtitles")]
        p.set_auto_subtitles(True)
        p.start_subtitles()
        assert p.subs == ("track", 2)  # the control: on again, the default track shows
    finally:
        p.finish()


def test_a_dropped_subtitle_file_goes_over_the_video(app, settings, tmp_path):
    p, _s = subs_player(app, settings)
    try:
        p.path = tmp_path / "film.mkv"
        p.state = rp.State.PLAYING
        srt = tmp_path / "other name.srt"
        touch(srt)
        before = len(p.playlist.items)
        p.open_dropped([str(srt)])
        assert p.subs == ("file", srt) and srt in p.subs_files
        assert len(p.playlist.items) == before  # not added to the playlist
        # a .txt counts when it reads as subtitles (MicroDVD here); a .txt of notes doesn't (test_player.py)
        micro = tmp_path / "micro.txt"
        micro.write_text("{1}{1}25\n{25}{50}Hello\n", encoding="utf-8")
        notes = tmp_path / "notes.txt"
        notes.write_text("buy milk\n", encoding="utf-8")
        assert subtitles.is_subtitle_file(micro) and not subtitles.is_subtitle_file(notes)
        p.open_dropped([str(micro)])
        assert p.subs == ("file", micro)
        # with nothing playing it isn't taken as subtitles
        p.path = None
        p.subs = None
        p.open_dropped([str(srt)])
        assert p.subs is None
    finally:
        p.finish()


# ---------------------------------------------------------------- with reelport

@needs_reelport
def test_a_video_opens_with_the_subtitle_file_beside_it_shown(app, settings, tmp_path):
    if not (FX / "t64.mkv").exists():
        pytest.skip("reelport's fixtures aren't here")
    v = tmp_path / "clip.mkv"
    shutil.copy(FX / "t64.mkv", v)
    touch(tmp_path / "clip.en.srt")
    p, session = open_player(app, v, settings)
    try:
        assert pump(app, lambda: p.state in (rp.State.PLAYING, rp.State.PAUSED))
        assert p.subs == ("file", tmp_path / "clip.en.srt")
        session.pause()
        p.seek_to(0.6, exact=True)
        assert pump(app, lambda: session.stats().get("subs_drawn", 0) > 0, 5), session.stats()
        # the control: turned off, no more overlays are drawn
        p.show_subtitles(None)
        pump(app, lambda: False, 0.5)  # an overlay already being drawn is let finish
        drawn = session.stats().get("subs_drawn", 0)
        p.seek_to(0.7, exact=True)
        pump(app, lambda: False, 0.5)
        assert session.stats().get("subs_drawn", 0) == drawn
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_video_with_a_picture_track_shows_it(app, settings, tmp_path):
    if not (FX / "t64-pgs.mkv").exists():
        pytest.skip("reelport's fixtures aren't here")
    v = tmp_path / "pgs.mkv"
    shutil.copy(FX / "t64-pgs.mkv", v)
    p, session = open_player(app, v, settings)
    try:
        assert pump(app, lambda: p.state in (rp.State.PLAYING, rp.State.PAUSED))
        track = next(t for t in session.tracks() if t.kind == rp.TrackKind.SUBTITLE)
        if track.default:
            assert p.subs == ("track", track.id)
        else:
            p.show_subtitles(("track", track.id))
        end = time.monotonic() + 10
        while time.monotonic() < end and not any(t.selected for t in session.tracks() if t.kind == rp.TrackKind.SUBTITLE):
            pump(app, lambda: False, 0.05)
        assert any(t.selected and t.id == track.id for t in session.tracks())
        assert subtitles.track_label(track) == "English  ·  Blu-ray"  # untitled in the fixture
    finally:
        close_player(app, p, session)
