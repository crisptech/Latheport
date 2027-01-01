"""M14 14f: DVDs and Blu-rays in the player. Every way of opening one (a disc folder, its VIDEO_TS or BDMV folder, an
.iso, a drive, a drop, the command line, Open with), a DVD's menus and keys (arrows, Enter, a click on a button, T and
D, Resume, Titles), a Blu-ray's title list and chapters, the disc's names for its sound and subtitle tracks, Recent and
resume with the title or playlist, and the protected disc's one sentence. Each check has a control that must fail.

The discs are the M14 test kit's (work/m14/discs, made by work/m14/make_discs.py: git-ignored) and reelport's own
fixtures (../reelport/reelport/fixtures); the tests that need them are skipped when they aren't there. Nothing here
writes the user's settings: every player gets an .ini in the test's folder."""

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtCore")
from PySide6.QtCore import QSettings

from latheport import playlist, quickplay, recent, resume

try:
    from latheport import discs
except ImportError:  # Latheport before 14f had no discs: each test below fails on what it checks
    discs = None

from .test_player import close_player, needs_reelport, open_player, own_window, pump, rp

ROOT = Path(__file__).resolve().parents[1]
KIT = Path(os.environ.get("LATHEPORT_M14_KIT") or ROOT / "work" / "m14" / "discs")  # the kit made elsewhere: its folder
FX = ROOT.parent / "reelport" / "reelport" / "fixtures"
SENTENCE = "This disc is copy-protected, and Latheport doesn't play protected discs."


def kit(name: str) -> Path:
    p = KIT / name
    if not p.exists():
        pytest.skip(f"the M14 test kit's {name} isn't here (work/m14/make_discs.py makes it)")
    return p


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    return qt_app()


@pytest.fixture
def settings(tmp_path):
    return QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat)  # never the user's own


def fake_dvd(root: Path) -> Path:
    (root / "VIDEO_TS").mkdir(parents=True)
    (root / "VIDEO_TS" / "VIDEO_TS.IFO").write_bytes(b"DVDVIDEO-VMG")
    return root


def fake_bd(root: Path) -> Path:
    (root / "BDMV").mkdir(parents=True)
    (root / "BDMV" / "index.bdmv").write_bytes(b"INDX0200")
    return root


# ---------------------------------------------------------------- what a disc is (no player)

def test_a_disc_is_told_by_its_folders_and_kept_by_a_path_that_says_so(tmp_path):
    dvd, bd = fake_dvd(tmp_path / "Film"), fake_bd(tmp_path / "Show")
    iso = tmp_path / "Old film.iso"
    iso.write_bytes(b"\0" * 4096)
    plain = tmp_path / "Holiday"
    plain.mkdir()
    (plain / "a.vob").write_bytes(b"\0\0\1\xba")
    (plain / "VIDEO_TS").mkdir()  # a VIDEO_TS with no VIDEO_TS.IFO is no disc
    assert discs.canonical(dvd) == str(dvd / "VIDEO_TS")
    assert discs.canonical(dvd / "VIDEO_TS") == str(dvd / "VIDEO_TS")
    assert discs.canonical(dvd / "VIDEO_TS" / "VIDEO_TS.IFO") == str(dvd / "VIDEO_TS" / "VIDEO_TS.IFO")
    assert discs.canonical(bd) == str(bd / "BDMV")
    assert discs.canonical(str(bd / "BDMV") + "|playlist=3") == str(bd / "BDMV") + "|playlist=3"
    assert discs.canonical(iso) == str(iso)
    assert discs.canonical("\\\\?\\Volume{0a1b2c3d-1111-2222-3333-444455556666}\\") == \
        "\\\\?\\Volume{0a1b2c3d-1111-2222-3333-444455556666}"
    assert discs.canonical("\\\\.\\E:") == "\\\\.\\E:"
    # the controls: a plain folder of video files, a missing folder and a text file are no disc
    assert discs.canonical(plain) is None and discs.canonical(tmp_path / "gone") is None
    (tmp_path / "notes.txt").write_text("x")
    assert discs.canonical(tmp_path / "notes.txt") is None
    # its kept path says it is a disc without looking at the disk; the name is the disc's folder or image
    for text in (str(dvd / "VIDEO_TS"), str(bd / "BDMV") + "|playlist=3", str(iso), "\\\\.\\E:"):
        assert discs.looks_like(text), text
    assert not discs.looks_like(str(plain)) and not discs.looks_like(str(plain / "a.vob"))
    d = playlist.item(str(bd / "BDMV") + "|playlist=3")
    assert isinstance(d, discs.Disc) and (d.disc, d.kind, d.number, d.name) == ("Show", "playlist", 3, "Show (playlist 3)")
    assert discs.Disc(str(iso)).disc == "Old film" and discs.Disc("\\\\.\\E:").disc == "Disc in E:"
    assert d.exists() and d.parent == tmp_path and not discs.Disc(str(tmp_path / "x" / "VIDEO_TS")).exists()


def test_reelport_is_given_the_discs_own_folder(tmp_path):
    """Where a disc's other folders are (a Blu-ray's AACS beside BDMV): reelport gets the folder holding VIDEO_TS or
    BDMV, whichever was opened."""
    bd = fake_bd(tmp_path / "Show")
    for given in (bd / "BDMV", bd / "BDMV" / "index.bdmv"):
        assert discs.source(discs.canonical(given)) == str(bd)
    assert discs.source(str(bd / "BDMV") + "|playlist=2") == str(bd) + "|playlist=2"
    assert discs.source("E:\\VIDEO_TS|title=1") == "E:\\|title=1"
    # the controls: an image and a drive are given as they are
    assert discs.source(str(tmp_path / "a.iso")) == str(tmp_path / "a.iso")
    assert discs.source("\\\\.\\E:|title=3") == "\\\\.\\E:|title=3"


def data_iso(path: Path, files: dict[str, bytes]) -> None:
    """A plain ISO 9660 image (ECMA-119: a primary volume descriptor, its terminator, a path table and the root
    folder with `files`), as a program's installer image is: no VIDEO_TS, no BDMV."""
    def both16(v):
        return v.to_bytes(2, "little") + v.to_bytes(2, "big")

    def both32(v):
        return v.to_bytes(4, "little") + v.to_bytes(4, "big")

    def record(name: bytes, extent: int, size: int, folder: bool) -> bytes:
        body = both32(extent) + both32(size) + bytes(7) + bytes([2 if folder else 0, 0, 0]) + both16(1)
        body += bytes([len(name)]) + name
        r = bytes([33 + len(name) + (len(name) + 1) % 2, 0]) + body
        return r + bytes(len(r) % 2)
    first = 21
    sectors, entries, at = [], b"", first
    for name, data in files.items():
        n = max(1, -(-len(data) // 2048))
        entries += record(name.encode() + b";1", at, len(data), False)
        sectors.append(data + bytes(n * 2048 - len(data)))
        at += n
    root = record(b"\0", 20, 2048, True) + record(b"\1", 20, 2048, True) + entries
    total = at
    pvd = bytearray(2048)
    pvd[0:7] = b"\x01CD001\x01"
    pvd[40:72] = b"INSTALLER".ljust(32)
    pvd[80:88] = both32(total)
    pvd[120:124] = both16(1)
    pvd[124:128] = both16(1)
    pvd[128:132] = both16(2048)
    pvd[132:140] = both32(10)
    pvd[140:144] = (18).to_bytes(4, "little")
    pvd[148:152] = (19).to_bytes(4, "big")
    pvd[156:190] = record(b"\0", 20, 2048, True)
    pvd[881] = 1
    term = bytearray(2048)
    term[0:7] = b"\xffCD001\x01"
    lpt = bytes([1, 0]) + (20).to_bytes(4, "little") + (1).to_bytes(2, "little") + b"\0\0"
    mpt = bytes([1, 0]) + (20).to_bytes(4, "big") + (1).to_bytes(2, "big") + b"\0\0"
    image = bytes(16 * 2048) + bytes(pvd) + bytes(term) + lpt.ljust(2048, b"\0") + mpt.ljust(2048, b"\0")
    image += root.ljust(2048, b"\0") + b"".join(sectors)
    path.write_bytes(image)


def test_an_optical_drive_letter_is_read_as_the_drive(monkeypatch, tmp_path):
    monkeypatch.setattr(discs, "drive_type", lambda root: discs.DRIVE_CDROM if root == "E:\\" else 3)
    assert discs.canonical("E:\\") == "\\\\.\\E:" and discs.canonical("e:") == "\\\\.\\E:"
    assert discs.canonical("E:\\|title=2") == "\\\\.\\E:|title=2"
    # the control: a hard drive's root without a disc's folders is no disc
    monkeypatch.setattr(discs.os.path, "isdir", lambda p: True)
    monkeypatch.setattr(discs.os.path, "isfile", lambda p: False)
    assert discs.canonical("C:\\") is None


def test_a_disc_folder_is_one_entry_and_a_plain_folder_still_its_files(tmp_path):
    dvd = fake_dvd(tmp_path / "Film")
    plain = tmp_path / "Clips"
    plain.mkdir()
    for n in ("b.mp4", "a.mkv"):
        (plain / n).write_bytes(b"x")
    items, skipped = playlist.expand([dvd, plain])
    assert items[0] == str(dvd / "VIDEO_TS") and isinstance(items[0], discs.Disc)
    assert [Path(i).name for i in items[1:]] == ["a.mkv", "b.mp4"] and skipped == 0  # the control: as before


def test_recent_keeps_a_disc_with_its_title_and_drops_it_when_gone(settings, tmp_path):
    bd = fake_bd(tmp_path / "Show")
    kept = str(bd / "BDMV") + "|playlist=3"
    recent.add(settings, discs.Disc(kept), discs.Disc("\\\\.\\E:|title=1"))
    got = recent.items(settings)
    assert [str(g) for g in got] == [kept, "\\\\.\\E:|title=1"] and all(isinstance(g, discs.Disc) for g in got)
    (bd / "BDMV" / "index.bdmv").unlink()
    (bd / "BDMV").rmdir()
    assert [str(g) for g in recent.items(settings)] == ["\\\\.\\E:|title=1"]  # gone from the disk: left out


def test_the_command_line_takes_a_disc(tmp_path, monkeypatch, capsys):
    """`latheport play <disc>`: a disc folder plays as the disc (today: its VOB files as a list), an .iso too
    (today: refused as not a video file)."""
    from latheport import cli, player
    got = []
    monkeypatch.setattr(player, "main", lambda paths=None, **_: got.append(paths) or 0)
    dvd = fake_dvd(tmp_path / "Film")
    iso = tmp_path / "Old film.iso"
    iso.write_bytes(b"\0" * 4096)
    assert cli.main(["play", str(dvd)]) == 0 and cli.main(["play", str(iso)]) == 0
    assert got == [[str(dvd / "VIDEO_TS")], [str(iso)]], got
    # the control: a text file is still refused
    (tmp_path / "a.txt").write_text("x")
    assert cli.main(["play", str(tmp_path / "a.txt")]) == 2
    assert "isn't a video or music file" in capsys.readouterr().err


# ---------------------------------------------------------------- opening in the player (reelport and the kit)

WAYS = [("dvd-ntsc", "folder", "dvd"), ("dvd-ntsc/VIDEO_TS", "VIDEO_TS", "dvd"), ("dvd-ntsc.iso", "image", "dvd"),
        ("bd-h264", "folder", "bluray"), ("bd-h264/BDMV", "BDMV", "bluray"), ("bd-h264.iso", "image", "bluray"),
        ("bd-h264/BDMV/index.bdmv", "index.bdmv", "bluray")]


@needs_reelport
@pytest.mark.parametrize("rel,way,layout", WAYS, ids=[f"{w[1]}-{w[2]}" for w in WAYS])
def test_open_with_and_latheport_exe_play_a_disc(app, settings, rel, way, layout):
    """Open with (Latheport.exe <path>: gui_entry's quickplay.start) plays the disc instead of leaving it to the main
    window (today: None, or a refusal)."""
    path = kit(rel)
    p, session = open_player(app, path, settings)
    try:
        assert pump(app, lambda: p.disc.get("layout") == layout, 8), (p.error, p.disc)
        assert isinstance(p.path, discs.Disc) and not p.error
        if layout == "dvd":
            # its first play: the root menu, its 4 buttons
            assert pump(app, lambda: p.nav.get("domain") == "vmgm menu" and p.nav.get("buttons") == 4, 5), p.nav
        else:
            assert p.disc.get("playing") == p.disc.get("main") == 0 and p.path.number == 0
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_dropped_disc_plays_and_a_plain_folder_is_added(app, settings, tmp_path):
    """A drop of a disc folder on the player plays the disc now; a plain folder's files are added as before."""
    folder = kit("bd-h264")
    session = rp.Player(None, hidden=True, host_input=True)
    from latheport import player
    p = player.Player(session, "", settings=settings, host=own_window(session))
    try:
        p.open_dropped([str(folder)])
        assert pump(app, lambda: p.disc.get("layout") == "bluray", 8), (p.error, p.disc)
        assert [d.number for d in p.playlist.items] == [0, 3, 1] and p.playlist.index == 0
        assert p.list_wanted, "the title list opens the playlist panel"
        clips = tmp_path / "Clips"
        clips.mkdir()
        (clips / "a.mp4").write_bytes(b"x")
        p.open_dropped([str(clips)])  # the control: a plain folder is added, not played, the disc plays on
        assert [str(i) for i in p.playlist.items][-1] == str(clips / "a.mp4") and p.playlist.index == 0
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_dvd_plays_its_menus_with_keys_and_clicks(app, settings, monkeypatch):
    from latheport import player
    p, session = open_player(app, kit("dvd-ntsc"), settings)
    try:
        # the menu's buttons come a moment after the menu itself: a key before them isn't the menu's
        assert pump(app, lambda: p.nav.get("domain") == "vmgm menu" and p.in_dvd_menu(), 8), p.nav
        # Down picks the next button; Up goes back; Enter on "play" plays title 1 (chapters on the time line)
        p.key(player.VK_DOWN)
        assert pump(app, lambda: p.nav.get("button") == 2, 3), p.nav
        p.key(player.VK_UP)
        assert pump(app, lambda: p.nav.get("button") == 1, 3), p.nav
        p.key(player.VK_RETURN)
        assert pump(app, lambda: p.nav.get("domain") == "title" and p.nav.get("title") == 1, 5), p.nav
        assert pump(app, lambda: len(p.chapters) == 4, 3) and p.bar.seekbar.marks[0] == pytest.approx(15.18, abs=0.05)
        # the title menu key goes back to the menu, Resume back into title 1
        p.key(player.VK_T)
        assert pump(app, lambda: "menu" in str(p.nav.get("domain")) and p.nav.get("resume"), 5), p.nav
        m = p.menu()
        names = [a.text() for a in m.actions()]
        assert "Title menu\tT" in names and "Disc menu\tD" in names and "Resume" in names
        resume_action = next(a for a in m.actions() if a.text() == "Resume")
        assert resume_action.isEnabled()
        resume_action.trigger()
        assert pump(app, lambda: p.nav.get("domain") == "title" and p.nav.get("title") == 1, 5), p.nav
        # Titles: each title with its length, playing it straight away
        menu = p.menu()  # kept while its submenus are used
        titles = next(a.menu() for a in menu.actions() if a.text() == "Titles")
        assert [a.text() for a in titles.actions()] == ["Title 1   1:00   4 chapters", "Title 2   0:20   2 chapters",
                                                         "Title 3   0:30   2 chapters"]
        titles.actions()[2].trigger()
        assert pump(app, lambda: p.nav.get("title") == 3, 5), p.nav
        # the sound tracks by the disc's names (title 3: AC-3, LPCM and MPEG audio)
        menu = p.menu()
        sound = next(a.menu() for a in menu.actions() if a.text() == "Sound")
        assert [a.text() for a in sound.actions()] == ["English (AC-3, 2 channels)", "French (LPCM, 2 channels)",
                                                        "German (MPEG-1 audio, 2 channels)"]
        # D: the disc menu; a click on "Title 1, LPCM sound" (stored pixels 200-520 x 342-390) presses it
        p.key(player.VK_D)
        assert pump(app, lambda: p.nav.get("domain") == "vmgm menu" and p.in_dvd_menu(), 5), p.nav  # its buttons too
        monkeypatch.setattr(p, "client_rect", lambda: (0, 0, 720, 480))
        monkeypatch.setattr(p, "shown_shape", lambda fw, fh: (fw, fh))
        assert p.menu_point(100, 366, press=True) == 0, "the control: no button there"
        assert p.menu_point(360, 366, press=True) == 4
        assert pump(app, lambda: p.nav.get("domain") == "title" and p.nav.get("title") == 1, 5), p.nav
        assert pump(app, lambda: (p.nav.get("gprm") or [0])[1] == 1, 3), "the button's command set g1 = 1"
    finally:
        close_player(app, p, session)


@needs_reelport
def test_arrows_seek_and_enter_does_nothing_outside_a_dvd_menu(app, settings):
    """The control for the menu keys: in a title (no buttons) the arrows seek as before."""
    from latheport import player
    p, session = open_player(app, kit("dvd-ntsc"), settings)
    try:
        assert pump(app, lambda: p.nav.get("domain") == "vmgm menu", 8)
        p.key(player.VK_RETURN)
        assert pump(app, lambda: p.nav.get("domain") == "title", 5)
        assert not p.in_dvd_menu()
        p.key(player.VK_RIGHT)
        assert p.pending is not None or pump(app, lambda: p.position >= 4.0, 3), "Right seeks 5 s on in a title"
    finally:
        close_player(app, p, session)


@needs_reelport
def test_a_blu_ray_lists_its_titles_and_plays_one(app, settings):
    from latheport import player
    p, session = open_player(app, kit("bd-h264"), settings)
    try:
        assert pump(app, lambda: p.disc.get("layout") == "bluray", 8)
        assert [d.number for d in p.playlist.items] == [0, 3, 1]  # by length, the 8 s one folded away
        assert p.playlist.items[0].label == "Playlist 0  ·  1:00  ·  4 chapters  ·  main feature"
        assert pump(app, lambda: [round(c.start) for c in p.chapters] == [0, 15, 30, 45], 3)
        assert p.bar.seekbar.marks == pytest.approx([15, 30, 45], abs=0.01)  # the time line's ticks
        # what the bar says fits it whole (a long "Playlist 0 (the main feature)" was cut to "Pl… main feature)"), and
        # the panel counts the disc's titles, not files
        assert pump(app, lambda: p.bar.name_text == "bd-h264  ·  Main feature", 3), p.bar.name_text
        panel = player.ListPanel()
        try:
            panel.show_list(p.playlist.items, 0)
            assert panel.count.text() == "3 titles"
        finally:
            panel.close()
        p.play_index(1)
        assert pump(app, lambda: p.disc.get("playing") == 3, 5), p.disc.get("playing")
        assert pump(app, lambda: p.bar.name_text == "bd-h264  ·  Playlist 3", 3), p.bar.name_text
        assert str(p.path).endswith("|playlist=3") and [round(c.start) for c in p.chapters] == [0, 20]
        assert not p.same_disc_next() or p.playlist.index == 1
        p.playlist.index = 0
        assert p.same_disc_next(), "the main feature's end doesn't run into the next playlist"
    finally:
        close_player(app, p, session)


@needs_reelport
def test_recent_and_resume_keep_the_disc_and_its_playlist(app, settings, monkeypatch):
    monkeypatch.setattr(resume, "MIN_LENGTH", 30.0)  # the kit's main feature is 60 s
    p, session = open_player(app, kit("bd-h264"), settings)
    try:
        assert pump(app, lambda: p.disc.get("layout") == "bluray", 8)
        p.seek_to(20.0)
        assert pump(app, lambda: p.exact_position() >= 19.5, 5)
    finally:
        close_player(app, p, session)
    kept = str(KIT / "bd-h264" / "BDMV") + "|playlist=0"
    assert str(recent.items(settings)[0]) == kept
    at = resume.find(settings.value(resume.KEY, ""), kept)
    assert 19.5 <= at <= 21.0, settings.value(resume.KEY, "")
    assert resume.find(settings.value(resume.KEY, ""), kept.replace("=0", "=3")) == 0.0  # the control: another playlist


@needs_reelport
@pytest.mark.parametrize("name", ["dvd-protected", "dvd-protected.iso", "bd-protected", "bd-protected.iso",
                                  "bd-protected/BDMV", "bd-protected/BDMV/index.bdmv"])
def test_a_protected_disc_gets_the_sentence_and_nothing_else(app, settings, name):
    p, session = open_player(app, kit(name), settings)
    try:
        assert pump(app, lambda: bool(p.error), 8)
        assert p.error == SENTENCE  # no "Convert" note, no button
        assert not p.panel.action.isVisible() and not p.bar.convert.isEnabled() and not p.bar.edit.isEnabled()
    finally:
        close_player(app, p, session)
    # the control: its clean twin plays
    twin = kit(name.replace("protected", "firstplay" if name.startswith("dvd") else "h264").split("/")[0])
    p, session = open_player(app, twin, settings)
    try:
        assert pump(app, lambda: bool(p.disc.get("layout")), 8) and not p.error
    finally:
        close_player(app, p, session)


@needs_reelport
def test_an_image_of_something_else_is_left_to_the_main_window(tmp_path):
    """An .iso that is no DVD or Blu-ray (an installer's image) still goes to the main window (quickplay says None),
    while an unreadable disc image is the player's to explain."""
    src = tmp_path / "Installer.iso"
    data_iso(src, {"SETUP.TXT": b"Run setup.exe\r\n" * 50})
    started = quickplay.start(str(src), extra_flags=quickplay.HIDDEN | quickplay.START_MUTED,
                              key=r"Software\Latheport-test\no-such-key")
    assert started is None
    assert not discs.holds_video(src)
    assert discs.holds_video(kit("dvd-ntsc.iso")) and discs.holds_video(kit("bd-h264.iso"))  # the controls


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    """The main window on a settings file of the test's own (as test_gui's)."""
    from latheport import gui
    s = QSettings(str(tmp_path / "main.ini"), QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: s)
    win = gui.Window()
    yield win
    win.close()


def test_the_main_window_declines_a_disc(window, tmp_path):
    """Converting a disc isn't offered: the main window says so in one sentence (another file is still taken)."""
    dvd = fake_dvd(tmp_path / "Film")
    window.set_files([dvd])
    assert window.status.text() == discs.NOT_CONVERTED and window.files != [dvd]
    clip = tmp_path / "a.txt"
    clip.write_text("hello")
    window.set_files([clip])
    assert window.files == [clip]  # the control


def test_the_keys_table_lists_the_disc_keys():
    from latheport import player
    keys = dict(player.KEYS)
    assert "Ctrl+D" in keys and "T" in keys and "D" in keys and "Arrows, Enter" in keys
    readme = (ROOT / "docs" / "player.md").read_text(encoding="utf-8")
    for k in ("Ctrl+D", "| T |", "| D |"):
        assert k in readme, k
    used = [k for k, _ in player.KEYS]
    assert len(used) == len(set(used))
    assert json.dumps(keys)
