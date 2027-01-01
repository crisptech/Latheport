"""Stage 7b of the player: playlists and folders, M3U/M3U8, resume, chapters, speed, the A-B loop, frame steps,
screenshots, the mini player, the keys, and the time label that turns with the clock.

Positions are checked against the frame itself: the test videos carry their frame number in 16 black and white
blocks along the top (made here with FFmpeg), read back from reelport's snapshot of the frame on screen. Each check
has a control that is one frame off and must fail."""

import itertools
import json
import os
import struct
import subprocess
import time
import uuid
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import engines, playlist, quickplay, resume

from .conftest import needs
from .test_player import close_player, needs_reelport, open_player, pump, rp

ROOT = Path(__file__).resolve().parents[1]
FPS = 30
CHAPTERS = [(0.0, "Opening"), (1.5, "Middle part"), (3.2, "Third"), (4.7, "Last one")]


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


# ---------------------------------------------------------------- test media (FFmpeg)

def _ffmpeg(*args) -> None:
    subprocess.run([engines.find("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *args], check=True,
                   timeout=300)


def _coded(out: Path, w: int, h: int, seconds: float, band: int, tone: bool = True) -> Path:
    """testsrc2 with the frame number in 16 blocks across the top (block k white = bit k); H.264, a keyframe
    every second, B-frames; a 440 Hz tone when asked."""
    col = w // 16
    code = (f"[1]format=gray,geq=lum='255*bitand(floor(N/pow(2\\,floor(X/{col})))\\,1)'[code];"
            f"[0][code]overlay=0:0:shortest=1,format=yuv420p[v]")
    args = ["-f", "lavfi", "-i", f"testsrc2=s={w}x{h}:r={FPS}:d={seconds}",
            "-f", "lavfi", "-i", f"color=c=black:s={w}x{band}:r={FPS}:d={seconds}"]
    if tone:
        args += ["-f", "lavfi", "-i", f"sine=f=440:sample_rate=48000:d={seconds}"]
    args += ["-filter_complex", code, "-map", "[v]"]
    if tone:
        args += ["-map", "2:a", "-c:a", "aac", "-b:a", "96k"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "14", "-bf", "2",
             "-x264-params", f"keyint={FPS}:min-keyint={FPS}:scenecut=0", str(out)]
    _ffmpeg(*args)
    return out


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not engines.available("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("media7b")
    m = SimpleNamespace(dir=d)
    m.coded = _coded(d / "coded.mp4", 640, 360, 6, 48)
    meta = d / "chapters.txt"
    lines = [";FFMETADATA1"]
    ends = [s for s, _ in CHAPTERS[1:]] + [6.0]
    for (start, title), end in zip(CHAPTERS, ends):
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(start * 1000)}", f"END={round(end * 1000)}",
                  f"title={title}"]
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for ext in ("mkv", "mp4"):
        _ffmpeg("-i", str(m.coded), "-i", str(meta), "-map", "0", "-map_metadata", "1", "-map_chapters", "1",
                "-c", "copy", str(d / f"coded-ch.{ext}"))
    m.mkv, m.mp4 = d / "coded-ch.mkv", d / "coded-ch.mp4"
    m.long = _coded(d / "long.mp4", 160, 96, 190, 16, tone=False)  # over 3 minutes: resumes
    return m


def frame_of(session, band: int) -> int:
    """The frame number in the picture on screen (reelport's snapshot)."""
    w, _h, px = session.snapshot()
    col, v = w // 16, 0
    for k in range(16):
        i = ((band // 2) * w + k * col + col // 2) * 4
        if px[i] + px[i + 1] + px[i + 2] > 3 * 128:
            v |= 1 << k
    return v


def lands(expected: int, got: int) -> bool:
    """The check every position test uses: exactly the expected frame."""
    return got == expected


def settle(app, session, band: int, timeout: float = 5.0) -> int:
    """The frame on screen once it has stopped changing (a seek or step has landed)."""
    last, same, end = None, 0, time.monotonic() + timeout
    while time.monotonic() < end:
        pump(app, lambda: False, 0.06)
        f = frame_of(session, band)
        same = same + 1 if f == last else 0
        last = f
        if same >= 3:
            break
    return last


def paused_at(app, p, session, frame: int, band: int) -> int:
    """Pauses and seeks exactly to a frame's time; the frame then on screen."""
    pump(app, lambda: p.state in (rp.State.PLAYING, rp.State.PAUSED, rp.State.ENDED))  # a file just opened
    if p.state != rp.State.PAUSED:
        session.pause()
        assert pump(app, lambda: p.state == rp.State.PAUSED)
    p.seek_to(frame / FPS, exact=True)
    return settle(app, session, band)


# ---------------------------------------------------------------- a stand-in session for the controls alone

class FakeSession:
    """What Player asks of reelport's session, without a window or a file."""

    def __init__(self, duration: float = 10.0, chapters=()):
        self.window = 0
        self.volume, self.muted, self.speed = 1.0, False, 1.0
        self.is_open = True
        self.calls: list = []
        self._duration = duration
        self._chapters = [rp.Chapter(s, e, t) for s, e, t in chapters]
        self.pos = 0.0

    def media_info(self):
        return {"duration": self._duration, "tracks": [{"kind": "video", "playable": True}]}

    def chapters(self):
        return self._chapters

    def tracks(self):
        return []

    def on_event(self, f):
        pass

    def times(self):
        return self.pos, self._duration

    def mark(self, name):
        pass

    def __getattr__(self, name):  # play, pause, seek, frame_step, load, snapshot...: recorded
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **k: self.calls.append((name, a))


def fake_player(app, settings, **kw):
    from latheport import player
    s = FakeSession(**kw)
    return player.Player(s, "C:/nowhere/film.mp4", settings=settings), s


# ---------------------------------------------------------------- the 7a check: the time label

def test_the_time_label_turns_with_the_clock_between_ticks(app, settings):
    """The 7a screenshot read 0:01 while the frame on screen was 2.167 s. The label only moved on reelport's ticks
    (every 250 ms), so for up to a quarter of a second after each second it showed the one before (measured:
    16% of moments, up to 0.30 s late). It now runs on from the last tick at the playing speed and turns at the
    second itself."""
    p, _s = fake_player(app, settings)
    try:
        p.on_event(rp.Event(rp.EventKind.STATE, rp.State.PLAYING, 1.95, 10.0, ""))
        assert p.bar.time_text == "0:01 / 0:10"
        pump(app, lambda: False, 0.3)  # 1.95 s + 0.3 s of playing: the clock is past 2 s, no tick came
        assert p.bar.time_text == "0:02 / 0:10"
        # at 2x, the same wait is 0.6 s of film
        p.speed = 2.0
        p.on_event(rp.Event(rp.EventKind.TICK, 0, 3.5, 10.0, ""))
        pump(app, lambda: False, 0.3)
        assert p.bar.time_text == "0:04 / 0:10"
        # the control: paused, the clock stands still and so does the label
        p.on_event(rp.Event(rp.EventKind.STATE, rp.State.PAUSED, 1.95, 10.0, ""))
        pump(app, lambda: False, 0.3)
        assert p.bar.time_text == "0:01 / 0:10"
    finally:
        p.finish()


def test_the_label_never_runs_past_the_end_or_far_past_a_tick(app, settings):
    p, _s = fake_player(app, settings, duration=5.0)
    try:
        p.on_event(rp.Event(rp.EventKind.STATE, rp.State.PLAYING, 4.9, 5.0, ""))
        pump(app, lambda: False, 0.4)
        assert p.now_position() == 5.0 and p.bar.time_text == "0:05 / 0:05"
        p.on_event(rp.Event(rp.EventKind.STATE, rp.State.PLAYING, 1.0, 50.0, ""))
        p.clock_at -= 10  # no tick for 10 s (a stalled file): at most a second past the last one
        assert p.now_position() == pytest.approx(2.0)
    finally:
        p.finish()


# ---------------------------------------------------------------- playlists and folders

def test_folders_are_listed_in_explorers_order(tmp_path):
    names = ["Track 10.mp3", "track 2.mp3", "Track 1.flac", "b.MKV", "a.txt", "clip (3).mp4", "clip (12).mp4"]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    sub = tmp_path / "Disc 1"
    sub.mkdir()
    (sub / "01 intro.mp3").write_bytes(b"x")
    hidden = tmp_path / "secret.mp4"
    hidden.write_bytes(b"x")
    import ctypes
    ctypes.windll.kernel32.SetFileAttributesW(str(hidden), 0x2)  # hidden, as Explorer hides it
    got = [p.relative_to(tmp_path).as_posix() for p in playlist.folder(tmp_path)]
    # folders first (each opened in place), then files; numbers by value, case ignored; not-media and hidden out
    assert got == ["Disc 1/01 intro.mp3", "b.MKV", "clip (3).mp4", "clip (12).mp4", "Track 1.flac", "track 2.mp3",
                   "Track 10.mp3"]
    # the control: a plain sort puts 10 before 2 and capitals first, which is not Explorer's order
    plain = sorted(n for n in names if quickplay.playable(n))
    assert plain != got[1:]
    assert playlist.explorer_order(["a10", "a2", "A1"]) == ["A1", "a2", "a10"]


def test_m3u_and_m3u8_read_and_write(tmp_path):
    music = tmp_path / "music"
    music.mkdir()
    a, b, c = music / "a.mp3", music / "bé ü.flac", tmp_path / "elsewhere.mp4"
    for f in (a, b, c):
        f.write_bytes(b"x")
    inner = music / "inner.m3u8"
    inner.write_text("#EXTM3U\nbé ü.flac\n", encoding="utf-8")
    lst = music / "list.m3u8"
    lst.write_bytes(b"\xef\xbb\xbf" + "\n".join([
        "#EXTM3U", "#EXTINF:123,Song A", "a.mp3",  # relative to the list
        str(c),  # absolute
        "file:///" + str(b).replace("\\", "/").replace(" ", "%20"),  # a file:// address
        "https://example.com/radio.mp3",  # a web address: played as it is (never fetched here)
        "rtsp://example.com/live",  # a camera's address: played as it is (13g)
        "mms://example.com/live",  # another kind of address: left out
        "gone.mp3",  # missing
        "notes.txt",  # not a video or song
        "inner.m3u8",  # a list in a list
    ]).encode("utf-8"))
    items, skipped = playlist.read_m3u(lst)
    assert items == [a, c, b, "https://example.com/radio.mp3", "rtsp://example.com/live", b] and skipped == 3
    assert isinstance(items[3], playlist.Address) and items[3].name == "radio.mp3"
    assert isinstance(items[4], playlist.Address)
    # written, then read back: the same files; inside the list's folder relative, outside in full
    out = music / "saved.m3u8"
    playlist.write_m3u(out, [a, b, c])
    text = out.read_text(encoding="utf-8")
    assert "#EXTM3U" in text and "\na.mp3" in text.replace("\r", "") and str(c) in text and "bé ü.flac" in text
    assert playlist.read_m3u(out) == ([a, b, c], 0)
    # .m3u: the system's code page when every name fits, else UTF-8 (still read back right)
    old = music / "saved.m3u"
    playlist.write_m3u(old, [a, b])
    assert playlist.read_m3u(old) == ([a, b], 0)
    wide = music / "日本.mp3"
    wide.write_bytes(b"x")
    playlist.write_m3u(old, [a, wide])
    assert playlist.read_m3u(old) == ([a, wide], 0)
    # the control: a list written with the wrong base is not read back as the same files
    (tmp_path / "moved.m3u8").write_bytes(out.read_bytes())
    assert playlist.read_m3u(tmp_path / "moved.m3u8")[0] != [a, b, c]


def test_expand_and_the_playlists_next_and_previous(tmp_path):
    for n in ("1.mp4", "2.mp4", "x.txt"):
        (tmp_path / n).write_bytes(b"x")
    items, skipped = playlist.expand([tmp_path, tmp_path / "x.txt", tmp_path / "1.mp4"])
    assert [p.name for p in items] == ["1.mp4", "2.mp4", "1.mp4"] and skipped == 1
    pl = playlist.Playlist(items[:1])
    assert pl.prev_index() is None and pl.next_index() is None
    assert pl.add(items[1:]) == 1 and pl.next_index() == 1
    pl.index = 2
    assert pl.next_index() is None and pl.prev_index() == 1
    pl.remove(0)
    assert pl.index == 1 and pl.current.name == "1.mp4"
    pl.remove(1)
    assert pl.index == 0 and pl.current.name == "2.mp4"


@needs_reelport
@needs("ffmpeg")
def test_the_playlist_plays_on_and_steps_back(app, media, settings, tmp_path):
    from latheport import player
    short = tmp_path / "short.mp4"
    _ffmpeg("-i", str(media.coded), "-t", "1", "-c", "copy", str(short))
    p, session = open_player(app, short, settings)
    try:
        p.open_paths([str(media.coded)], play=False)
        assert len(p.playlist) == 2 and p.playlist.index == 0 and p.bar.next.isVisible()
        assert pump(app, lambda: p.path == media.coded, 8)  # the end of the first plays the next
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        p.key(player.VK_P)
        assert pump(app, lambda: p.path == short)
        p.key(player.VK_N)
        assert pump(app, lambda: p.path == media.coded)
        p.key(player.VK_N)  # the last: says so, plays on
        assert p.bar.notice_text == "That was the last file" and p.path == media.coded
        # the panel: the list, the one playing marked; a double-click plays one; saved and opened again
        p.key(player.VK_L, player.CTRL)
        lp = p.list_panel
        assert lp is not None and lp.isVisible() and lp.items.count() == 2
        assert lp.items.item(1).foreground().color() == player.colour("accent")
        lp.items.itemDoubleClicked.emit(lp.items.item(0))
        assert pump(app, lambda: p.path == short)
        saved = p.save_playlist(str(tmp_path / "list.m3u8"))
        assert playlist.read_m3u(saved) == ([short, media.coded], 0)
        p.remove_index(0)
        assert len(p.playlist) == 1
        assert p.load_playlist(str(saved)) and len(p.playlist) == 2 and p.path == short
    finally:
        close_player(app, p, session)


def test_several_files_picked_together_are_added_one_alone_plays(app, settings, monkeypatch, tmp_path):
    from latheport import player
    files = []
    for n in ("a.mp4", "b.mp4", "c.mp4"):
        (tmp_path / n).write_bytes(b"x")
        files.append(str(tmp_path / n))
    p, _s = fake_player(app, settings)
    played = []
    monkeypatch.setattr(p, "open_file", lambda path: played.append(Path(path).name))
    try:
        p.state = rp.State.PLAYING
        p.on_event(rp.Event(rp.EventKind.HANDOVER, 0, 0, 0, files[0]))
        p.on_event(rp.Event(rp.EventKind.HANDOVER, 0, 0, 0, files[1]))
        assert played == [] and len(p.playlist) == 3  # picked with the first: added after it
        p.last_open -= player.BURST_S + 0.1
        p.on_event(rp.Event(rp.EventKind.HANDOVER, 0, 0, 0, files[2]))
        assert played == ["c.mp4"] and p.playlist.index == 3  # the control: on its own, it plays
    finally:
        p.finish()


# ---------------------------------------------------------------- resume

def test_resume_rules(tmp_path):
    f = tmp_path / "film.mkv"
    f.write_bytes(b"x" * 100)
    t = resume.remember("", f, 600.0, 3600.0)
    assert resume.find(t, f) == 600.0
    assert resume.find(resume.remember(t, f, 100.0, 179.0), f) == 0.0  # under 3 minutes: never
    assert resume.find(resume.remember(t, f, 3500.0, 3600.0), f) == 0.0  # in the last 5%: from the start
    assert resume.find(resume.remember(t, f, 3410.0, 3600.0), f) == 3410.0  # just before the last 5%: kept
    f.write_bytes(b"x" * 101)
    assert resume.find(t, f) == 0.0  # another file under the same name
    # the cap: the newest KEEP files, within MAX_CHARS
    text = ""
    for i in range(resume.KEEP + 50):
        text = resume.remember(text, tmp_path / f"f{i:04d}.mp4", 300.0 + i, 3600.0)
    kept = resume.entries(text)
    assert len(kept) == resume.KEEP and kept[0][3].endswith("f0249.mp4") and len(text) <= resume.MAX_CHARS
    long_name = tmp_path / ("n" * 350 + ".mp4")
    text = ""
    for i in range(400):
        text = resume.remember(text, Path(str(long_name).replace("nnnn", f"{i:04d}", 1)), 300.0, 3600.0)
    assert len(text) <= resume.MAX_CHARS and 0 < len(resume.entries(text)) < resume.KEEP


@needs_reelport
@needs("ffmpeg")
def test_a_long_file_starts_on_the_frame_where_it_was_left(app, media, settings):
    """Left paused on frame 1234 (41.133 s) of a 190 s file; opened again it shows frame 1234. A short file and a
    file left in its last 5% start at frame 0."""
    band = 16
    p, session = open_player(app, media.long, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        assert lands(1234, paused_at(app, p, session, 1234, band))
        p.open_file(str(media.coded))  # leaving it keeps the place
        assert resume.find(settings.value(resume.KEY), media.long) == pytest.approx(1234 / FPS, abs=1e-6)
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        p.open_file(str(media.long))
        session.pause()  # hold the first picture
        assert p.resumed == pytest.approx(1234 / FPS, abs=1e-6) and "where you left it" in p.bar.notice_text
        got = settle(app, session, band)
        assert lands(1234, got) and not lands(1235, got) and not lands(1233, got)  # the control: one frame off
        # quickplay (the first line of the built app) reads the same place from the registry
        org, name = "Latheport-test", f"stage7b-{uuid.uuid4().hex}"
        reg = QSettings(org, name)
        reg.setValue(resume.KEY, settings.value(resume.KEY))
        reg.sync()
        key = rf"Software\{org}\{name}\player"
        try:
            assert quickplay.resume_at(str(media.long), key) == pytest.approx(1234 / FPS, abs=1e-6)
            assert quickplay.resume_at(str(media.coded), key) == 0.0
        finally:
            reg.clear()
            reg.sync()
            import winreg
            for k in (key, rf"Software\{org}\{name}", rf"Software\{org}"):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, k)
                except OSError:
                    pass
        # the last 5%: forgotten, the next opening starts at frame 0
        assert lands(5500, paused_at(app, p, session, 5500, band))
        p.open_file(str(media.coded))
        assert resume.find(settings.value(resume.KEY, ""), media.long) == 0.0
        # a short file is never kept
        assert lands(150, paused_at(app, p, session, 150, 48))
        p.open_file(str(media.long))
        session.pause()
        assert not str(settings.value(resume.KEY, "") or "")
        assert lands(0, settle(app, session, band))
    finally:
        close_player(app, p, session)


@needs_reelport
@needs("ffmpeg")
def test_a_short_file_closed_writes_no_settings(app, media, settings):
    """Resume writes only when there's a place to keep: closing a 6 s film leaves the settings empty."""
    p, session = open_player(app, media.coded, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        p.seek_to(3.0)
        pump(app, lambda: False, 0.3)
    finally:
        close_player(app, p, session)
    settings.sync()
    assert settings.allKeys() == ["recent/files"]  # only the recent list (the notification area's menu)


# ---------------------------------------------------------------- chapters

def ffprobe_chapters(path: Path) -> list[tuple[float, float, str]]:
    probe = str(Path(engines.find("ffmpeg")).with_name("ffprobe.exe"))
    out = json.loads(subprocess.run([probe, "-v", "error", "-show_chapters", "-of", "json", str(path)],
                                    capture_output=True, text=True, check=True).stdout)
    return [(float(c["start_time"]), float(c["end_time"]), c.get("tags", {}).get("title", "")) for c in out["chapters"]]


@needs_reelport
@needs("ffmpeg")
@pytest.mark.parametrize("kind", ["mkv", "mp4"])
def test_chapters_match_ffprobe_and_jumps_land_on_their_frames(app, media, settings, kind):
    from latheport import player
    path = getattr(media, kind)
    band = 48
    p, session = open_player(app, path, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        ours = [(round(c.start, 3), round(c.end, 3), c.title) for c in p.chapters]
        assert ours == [(round(s, 3), round(e, 3), t) for s, e, t in ffprobe_chapters(path)]
        assert len(ours) == 4 and p.bar.chapters.isVisible() and p.bar.seekbar.marks == [1.5, 3.2, 4.7]
        assert lands(0, paused_at(app, p, session, 0, band))
        expected = []
        for _ in range(3):  # Page Down: 1.5 s, 3.2 s, 4.7 s = frames 45, 96, 141
            p.key(player.VK_NEXT)
            expected.append(settle(app, session, band))
        assert expected == [45, 96, 141]
        assert p.bar.notice_text == "Chapter 4 of 4: Last one"
        p.key(player.VK_NEXT)
        assert p.bar.notice_text == "This is the last chapter"
        # Page Up just after a chapter's start goes to the one before; well into it, to its own start
        p.key(player.VK_PRIOR)
        got = settle(app, session, band)
        assert lands(96, got) and not lands(97, got) and not lands(95, got)  # the control: one frame off fails
        assert lands(95, paused_at(app, p, session, 95, band))  # 3.167 s: 1.67 s into chapter 2 (from 1.5 s)
        p.key(player.VK_PRIOR)
        assert lands(45, settle(app, session, band))  # its own start
        assert lands(50, paused_at(app, p, session, 50, band))  # 1.667 s: 0.17 s into chapter 2
        p.key(player.VK_PRIOR)
        assert lands(0, settle(app, session, band))  # the chapter before
        # the menu lists them, the playing one ticked; picking one goes there
        assert lands(50, paused_at(app, p, session, 50, band))
        m = p.chapter_menu()
        acts = m.actions()
        assert [a.text().split("   ")[1] for a in acts] == [t for _, t in CHAPTERS]
        assert [a.isChecked() for a in acts] == [False, True, False, False]
        acts[2].trigger()
        assert lands(96, settle(app, session, band))
    finally:
        close_player(app, p, session)


# ---------------------------------------------------------------- speed

@needs_reelport
@needs("ffmpeg")
def test_speed_keys_and_the_clock_runs_at_the_speed(app, media, settings):
    from latheport import player
    p, session = open_player(app, media.long, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        for _ in range(4):
            p.key(player.VK_CLOSE)
        assert p.speed == 2.0 and session.speed == pytest.approx(2.0) and p.bar.speed.text() == "2×"
        assert p.bar.notice_text == "Speed 2× (pitch kept)"
        pump(app, lambda: False, 0.5)
        a, t0 = session.times()[0], time.perf_counter()
        pump(app, lambda: False, 2.0)
        b, t1 = session.times()[0], time.perf_counter()
        rate = (b - a) / (t1 - t0)
        assert rate == pytest.approx(2.0, rel=0.03), rate
        for _ in range(20):
            p.key(player.VK_CLOSE)
        assert p.speed == 4.0  # the top
        for _ in range(20):
            p.key(player.VK_OPEN)
        assert p.speed == 0.25 and session.speed == pytest.approx(0.25)  # the bottom
        p.key(player.VK_EQUALS)
        assert p.speed == 1.0 and session.speed == pytest.approx(1.0)
        p.set_speed(1.5)
        p.key(player.VK_BACK)
        assert p.speed == 1.0
        # the control: the clock at 1x does not run at 2x
        pump(app, lambda: False, 0.5)
        a, t0 = session.times()[0], time.perf_counter()
        pump(app, lambda: False, 1.0)
        rate = (session.times()[0] - a) / (time.perf_counter() - t0)
        assert rate != pytest.approx(2.0, rel=0.03) and rate == pytest.approx(1.0, rel=0.05)
        # the menu: every step, the one playing ticked
        m = p.speed_menu()
        acts = m.actions()
        assert len(acts) == len(player.SPEEDS) and [a.isChecked() for a in acts].count(True) == 1
        acts[0].trigger()
        assert session.speed == pytest.approx(0.25)
    finally:
        close_player(app, p, session)


# ---------------------------------------------------------------- the A-B loop

@needs_reelport
@needs("ffmpeg")
def test_the_ab_loop_goes_back_to_its_start_frame_at_its_end(app, media, settings, monkeypatch):
    """A at frame 30 (1.0 s), B at frame 75 (2.5 s), both set with L while paused on them. Playing, the jump back
    is made as the clock reaches B (within a frame: reelport's ticks alone would be up to 250 ms late) and lands
    on frame 30."""
    from latheport import player
    band = 48
    p, session = open_player(app, media.coded, settings)
    jumps = []
    real_seek = p.seek_to

    def seek_and_note(seconds, exact=True):
        if p.loop_b is not None and seconds == p.loop_a:
            jumps.append(session.times()[0])
            real_seek(seconds, exact)
            session.pause()  # stop on the frame the jump lands on
            p.state = rp.State.PAUSED
            return
        real_seek(seconds, exact)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        assert lands(30, paused_at(app, p, session, 30, band))
        p.key(player.VK_L)
        assert p.loop_a == pytest.approx(1.0, abs=1e-6) and p.bar.seekbar.loop == (p.loop_a, None)
        assert lands(75, paused_at(app, p, session, 75, band))
        p.key(player.VK_L)
        assert p.loop_b == pytest.approx(2.5, abs=1e-6)
        assert lands(30, settle(app, session, band))  # setting B goes back to A
        monkeypatch.setattr(p, "seek_to", seek_and_note)
        turns = [time.monotonic()]
        p.toggle()
        assert pump(app, lambda: turns.append(time.monotonic()) or bool(jumps), 5)
        late = jumps[0] - p.loop_b
        held = max(b - a for a, b in itertools.pairwise(turns))  # how long this thread was kept from its events
        assert -0.003 <= late < 1 / FPS, (late, held)
        got = settle(app, session, band)
        assert lands(30, got) and not lands(31, got)  # the control: one frame off fails
        p.key(player.VK_L)
        assert p.loop_a is None and p.bar.notice_text == "Loop off"
    finally:
        close_player(app, p, session)


@needs_reelport
@needs("ffmpeg")
def test_the_ab_loops_wait_is_counted_from_the_clock_not_from_the_labels_guess(app, media, settings, monkeypatch):
    """A tick that was read late leaves the guessed time behind the clock (by a second here): the wait still left
    before B must not carry that second."""
    p, session = open_player(app, media.coded, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        session.pause()
        assert pump(app, lambda: p.state == rp.State.PAUSED)
        p.state = rp.State.PLAYING  # as far as the loop knows; nothing moves, so the clock is what this test says
        p.set_loop(1.0, 2.5)
        clock = 2.5 - 0.05
        monkeypatch.setattr(p, "exact_position", lambda: clock)
        p.position, p.clock_at = clock - 1.0, time.monotonic()
        p.schedule_loop()
        assert p.looper.interval() > 900  # the control: what the guess alone gives
        p.check_loop()
        assert 20 <= p.looper.interval() <= 50
    finally:
        p.looper.stop()
        close_player(app, p, session)


# ---------------------------------------------------------------- frame steps and screenshots

@needs_reelport
@needs("ffmpeg")
def test_frame_steps_on_and_back(app, media, settings):
    from latheport import player
    band = 48
    p, session = open_player(app, media.coded, settings)
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        assert lands(44, paused_at(app, p, session, 44, band))  # just before a keyframe (frame 30, 60...)
        seen = []
        for vk in (player.VK_PERIOD, player.VK_PERIOD, player.VK_PERIOD, player.VK_COMMA, player.VK_COMMA,
                   player.VK_COMMA, player.VK_COMMA):
            p.key(vk)
            seen.append(settle(app, session, band))
        assert seen == [45, 46, 47, 46, 45, 44, 43]
        assert [lands(e, g) for e, g in zip([46, 47, 48, 47, 46, 45, 44], seen)] == [False] * 7  # the control
        assert p.state == rp.State.PAUSED
        # a step back shows one picture, the frame before; never the keyframe it decodes from (which flashed an
        # earlier picture between the two). The control: an exact seek to the same frame shows the keyframe first.
        assert lands(45, paused_at(app, p, session, 45, band))
        before = session.stats()["shown"]
        p.key(player.VK_COMMA)
        assert lands(44, settle(app, session, band))
        assert session.stats()["shown"] - before == 1
        before = session.stats()["shown"]
        p.seek_to(43 / FPS)
        assert lands(43, settle(app, session, band))
        assert session.stats()["shown"] - before == 2
        # playing, '.' pauses and steps
        p.toggle()
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        p.key(player.VK_PERIOD)
        assert pump(app, lambda: session.state == rp.State.PAUSED)
    finally:
        close_player(app, p, session)


def psnr(a, b) -> float:
    import numpy as np
    d = np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)
    mse = float((d * d).mean())
    return float("inf") if mse == 0 else 10 * np.log10(255 * 255 / mse)


def yuv_to_rgb(raw: bytes, w: int, h: int):
    """FFmpeg's decoded YUV 4:2:0 frame to RGB as the player converts it (BT.601 below 1280 wide, limited range,
    the colours looked up between their samples, which lie in line with the left one of their two pixels and between two
    rows), so the two pictures can be compared exactly."""
    import numpy as np
    y = np.frombuffer(raw, np.uint8, w * h).reshape(h, w).astype(np.float64)

    def whole(at):
        c = np.frombuffer(raw, np.uint8, w * h // 4, at).reshape(h // 2, w // 2).astype(np.float64)
        p = np.pad(c, 1, "edge")
        rows = np.repeat(c, 2, 0) * 0.75
        rows[0::2] += 0.25 * p[:-2, 1:-1]
        rows[1::2] += 0.25 * p[2:, 1:-1]
        out = np.repeat(rows, 2, 1)
        out[:, 1:-1:2] = (rows[:, :-1] + rows[:, 1:]) / 2
        return out
    u, v = whole(w * h), whole(w * h * 5 // 4)
    kr, kb = 0.299, 0.114
    yy, cb, cr = (y - 16) / 219, (u - 128.0) / 224, (v - 128.0) / 224
    r = yy + 2 * (1 - kr) * cr
    b = yy + 2 * (1 - kb) * cb
    g = (yy - kr * r - kb * b) / (1 - kr - kb)
    return np.clip(np.round(np.stack([r, g, b], -1) * 255), 0, 255).astype(np.uint8)


@needs_reelport
@needs("ffmpeg")
def test_a_screenshot_is_the_frame_at_the_videos_own_size(app, media, settings, tmp_path):
    """Frame 100 saved as a PNG: 640 x 360 like the video, and FFmpeg's decode of frame 100 to the pixel (its YUV
    turned to RGB the player's way: no pixel more than 1 off; against FFmpeg's own RGB, PSNR over 35 dB). The
    control, FFmpeg's frame 101, does not match."""
    import numpy as np
    from PIL import Image

    from latheport import player
    from latheport.editor import playback
    p, session = open_player(app, media.coded, settings)
    p.shot_dir = tmp_path / "shots"
    try:
        assert pump(app, lambda: p.state == rp.State.PLAYING)
        assert lands(100, paused_at(app, p, session, 100, 48))
        shot = p.screenshot(wait=True)
        assert shot.name == "coded 00-00-03.333.png" and "640 x 360" in p.bar.notice_text
        ours = np.asarray(Image.open(shot).convert("RGB"))
        assert ours.shape == (360, 640, 3)
        off, score = {}, {}
        for n in (100, 101):
            raw = tmp_path / f"ff{n}.yuv"
            _ffmpeg("-i", str(media.coded), "-vf", rf"select=eq(n\,{n})", "-frames:v", "1", "-f", "rawvideo",
                    "-pix_fmt", "yuv420p", str(raw))
            off[n] = int(np.abs(ours.astype(int) - yuv_to_rgb(raw.read_bytes(), 640, 360).astype(int)).max())
            rgb = tmp_path / f"ff{n}.png"
            _ffmpeg("-i", str(media.coded), "-vf", rf"select=eq(n\,{n}),scale={playback.SMOOTH},format=rgb24", "-frames:v", "1",
                    str(rgb))
            score[n] = psnr(ours, Image.open(rgb).convert("RGB"))
        assert off[100] <= 1 and score[100] > 35, (off, score)
        assert off[101] > 100 and score[101] < score[100] - 10, (off, score)  # the control: the next frame
        # S takes another, never over the first
        p.key(player.VK_S)
        p.shot_thread.join()
        assert p.last_shot.name == "coded 00-00-03.333 (2).png" and p.last_shot.is_file()
    finally:
        close_player(app, p, session)


def test_shot_names():
    from latheport import player
    assert player.shot_name("film", 3723.0333) == "film 01-02-03.033.png"
    assert player.shot_name("x", 0) == "x 00-00-00.000.png"


# ---------------------------------------------------------------- the mini player, the menu and the keys

def test_the_mini_player_keeps_only_what_fits(app, settings):
    from latheport import player
    p, _s = fake_player(app, settings, chapters=[(0, 1, "a"), (1, 2, "b")])
    try:
        p.set_list(True)
        assert p.list_panel.isVisible()
        p.notice("Speed 2×")
        p.key(player.VK_M, player.CTRL)
        b = p.bar
        assert p.mini and b.is_mini and b.mini.icon == "unmini" and not p.list_panel.isVisible()
        # no notice in the mini bar's narrow name slot (the screenshot showed "Mini player" cut to "Min...yer")
        assert b.notice_text == ""
        assert all(not w.isVisibleTo(b) for w in (b.convert, b.edit, b.volume, b.speed, b.list, b.full, b.chapters))
        assert all(w.isVisibleTo(b) for w in (b.play, b.time, b.mini, b.volume_btn))
        p.key(player.VK_ESCAPE)  # Esc leaves it too
        assert not p.mini and b.convert.isVisibleTo(b) and b.chapters.isVisibleTo(b) and b.mini.icon == "mini"
    finally:
        p.finish()


def test_every_key_does_what_the_list_says(app, settings, monkeypatch):
    """Each key of player.KEYS reaches its action (recorded here), and docs/player.md lists every one."""
    from latheport import player
    p, _s = fake_player(app, settings)
    got = []
    for name in ("toggle", "seek_by", "change_volume", "toggle_mute", "toggle_fullscreen", "seek_to", "next_file",
                 "prev_file", "next_chapter", "prev_chapter", "show_chapter_menu", "faster", "slower", "set_speed",
                 "press_loop", "frame_step", "screenshot", "toggle_list", "toggle_mini", "open_files_dialog",
                 "open_folder_dialog", "save_playlist", "next_subtitles", "set_subtitle_delay", "open_address_dialog",
                 "paste_link", "dvd_menu", "open_disc_dialog"):
        monkeypatch.setattr(p, name, lambda *a, _n=name, **k: got.append((_n, a)))
    try:
        table = [((player.VK_RIGHT, 0), ("seek_by", (5.0,))), ((player.VK_LEFT, player.CTRL), ("seek_by", (-30.0,))),
                 ((player.VK_UP, 0), ("change_volume", (0.05,))), ((player.VK_M, 0), ("toggle_mute", ())),
                 ((player.VK_F, 0), ("toggle_fullscreen", ())), ((player.VK_RETURN, player.ALT), ("toggle_fullscreen", ())),
                 ((player.VK_HOME, 0), ("seek_to", (0.0,))), ((player.VK_N, 0), ("next_file", ())),
                 ((player.VK_P, 0), ("prev_file", ())), ((player.VK_NEXT, 0), ("next_chapter", ())),
                 ((player.VK_PRIOR, 0), ("prev_chapter", ())), ((player.VK_C, 0), ("show_chapter_menu", ())),
                 ((player.VK_CLOSE, 0), ("faster", ())), ((player.VK_OPEN, 0), ("slower", ())),
                 ((player.VK_EQUALS, 0), ("set_speed", (1.0,))), ((player.VK_BACK, 0), ("set_speed", (1.0,))),
                 ((player.VK_L, 0), ("press_loop", ())), ((player.VK_PERIOD, 0), ("frame_step", (1,))),
                 ((player.VK_COMMA, 0), ("frame_step", (-1,))), ((player.VK_S, 0), ("screenshot", ())),
                 ((player.VK_L, player.CTRL), ("toggle_list", ())), ((player.VK_M, player.CTRL), ("toggle_mini", ())),
                 ((player.VK_N, player.CTRL), ("open_address_dialog", ())), ((player.VK_V, player.CTRL), ("paste_link", ())),
                 ((player.VK_O, player.CTRL), ("open_files_dialog", ())),
                 ((player.VK_O, player.CTRL | player.SHIFT), ("open_folder_dialog", ())),
                 ((player.VK_S, player.CTRL), ("save_playlist", ())), ((player.VK_PLAY_PAUSE, 0), ("toggle", ())),
                 ((player.VK_MEDIA_NEXT, 0), ("next_file", ())), ((player.VK_MEDIA_PREV, 0), ("prev_file", ())),
                 ((player.VK_V, 0), ("next_subtitles", ())), ((player.VK_G, 0), ("set_subtitle_delay", (-50.0,))),
                 ((player.VK_H, 0), ("set_subtitle_delay", (50.0,))), ((player.VK_T, 0), ("dvd_menu", (2,))),
                 ((player.VK_D, 0), ("dvd_menu", (3,))), ((player.VK_D, player.CTRL), ("open_disc_dialog", ()))]
        for (vk, mods), want in table:
            got.clear()
            p.key(vk, mods)
            assert got[:1] == [want], (hex(vk), mods, got)
        # the control: a key the player doesn't use does nothing
        got.clear()
        p.key(0x51)  # Q
        assert got == []
    finally:
        p.finish()
    readme = (ROOT / "docs" / "player.md").read_text(encoding="utf-8")
    for keys, what in player.KEYS:
        assert f"| {keys} | {what} |" in readme, keys


def test_the_right_click_menu_reaches_everything(app, settings):
    p, _s = fake_player(app, settings, chapters=[(0, 1, "a"), (1, 2, "b")])
    try:
        m = p.menu()
        rows = [a for a in m.actions() if not a.isSeparator()]
        assert len(rows) <= 17  # there were 23
        named = {a.text(): a.menu() for a in rows if a.menu() is not None}
        texts = [a.text().split("\t")[0] for a in (*rows, *named["Tools"].actions(), *named["Open something else"].actions())]
        for want in ("Play", "Next file", "Previous file", "Chapters", "Subtitles", "Speed (1×)", "A-B loop: set the start",
                     "One frame on", "One frame back", "Pick a colour from the picture", "Edit the sound…", "Open address…", "Paste a link",
                     "Open camera…", "Screenshot", "Playlist", "Mini player", "Full screen",
                     "Open files…", "Play a folder…", "Open disc…", "Open a playlist…", "Save the playlist…"):
            assert want in texts, want
        p.on_input(rp.Event(rp.EventKind.INPUT, rp.Input.MENU, 5, 5, ""))
        assert p._menus and p._menus[0].isVisible()
        p._menus[0].close()
    finally:
        p.finish()


# ---------------------------------------------------------------- how it is started

def test_the_command_line_takes_folders_and_playlists(tmp_path, capsys):
    from latheport.cli import main
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "a.txt").write_text("x")
    assert main(["play", str(empty)]) == 2
    assert "There's no video or music file in empty" in capsys.readouterr().err
    lst = tmp_path / "l.m3u8"
    lst.write_text("#EXTM3U\ngone.mp4\n", encoding="utf-8")
    assert main(["play", str(lst)]) == 2
    with pytest.raises(SystemExit):
        main(["play", "--help"])
    out = capsys.readouterr().out
    assert "folders" in out and "M3U" in out


def test_gui_entry_hands_several_files_to_the_player():
    src = (ROOT / "packaging" / "gui_entry.py").read_text(encoding="utf-8")
    assert src.index("len(sys.argv) == 2") < src.index('sys.argv[1] == "--play"') < src.index('"--cli"')
    assert "start_list" in src


def test_quickplay_starts_a_playlist_on_its_first_file(tmp_path, monkeypatch):
    a = tmp_path / "a.mp4"
    a.write_bytes(b"x")
    lst = tmp_path / "l.m3u8"
    lst.write_text("#EXTM3U\na.mp4\n", encoding="utf-8")
    seen = []
    real = quickplay.start

    def fake(path, extra_flags=0, key=quickplay.SETTINGS_KEY, handover=True):
        if path.endswith(".m3u8"):
            return real(path, extra_flags, key, handover)
        seen.append((Path(path), handover))
        return quickplay.Start(path, handle=1)
    monkeypatch.setattr(quickplay, "start", fake)
    s = quickplay.start(str(lst))
    assert seen == [(a, True)] and s.items == [str(a)]
    # the control: a list with nothing playable starts nothing
    lst.write_text("#EXTM3U\nb.txt\n", encoding="utf-8")
    assert quickplay.start(str(lst)) is None


def test_m3u_reading_survives_damage(tmp_path):
    bad = tmp_path / "bad.m3u"
    bad.write_bytes(bytes(range(256)) * 4 + b"\n\xff\xfe\x00junk\n" + struct.pack("<I", 7) + zlib.compress(b"x"))
    items, skipped = playlist.read_m3u(bad)
    assert items == [] and skipped >= 1
    assert playlist.read_m3u(tmp_path / "missing.m3u8") == ([], 0)
