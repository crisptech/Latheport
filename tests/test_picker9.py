"""Pick a colour (latheport/picker/, M9): where a pixel is on monitors left of and above the main one at mixed
scaling, the shortcut, the history and ChromaClick's picks copied in, the overlay's logic, the window, Settings, the
notification area's item and the player's eyedropper. Each check has a control that a broken version fails.

The ten ChromaClick bugs are tests here first (test_chromaclick_bug_...). Reading real screen pixels is checked by
the script tests/screen_accuracy.py, run by test_real_screen_picks_are_exact only with --screen (it puts
full-screen test windows up and moves the pointer). Nothing here touches the user's colour history or ChromaClick's
file (conftest points both at the test's own folder)."""

import ctypes
import hashlib
import os
import sqlite3
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtCore = pytest.importorskip("PySide6.QtCore")
from pixport import colour
from PySide6.QtGui import QImage

from latheport import picker, tray
from latheport.picker import hotkey, overlay, screens
from latheport.picker.history import SCREEN, VIDEO, History, Pick
from tests.test_tray8 import (  # noqa: F401 - fixtures and helpers shared
    FakeApp,
    run_key,
    shown,
    window,
)

M = screens.Monitor
# Made-up layout, worked by hand: the main monitor (1) at 100%; monitor 2, 2560 x 1440 at 150%, to its LEFT with
# their tops level; monitor 3, 1280 x 1024 at 125%, ABOVE the main one, from x 320. Real pixels throughout.
LAYOUT = [M(1, 0, 0, 1920, 1080, 96, True, r"\\.\DISPLAY1"), M(2, -2560, 0, 2560, 1440, 144, False, r"\\.\DISPLAY2"),
          M(3, 320, -1024, 1280, 1024, 120, False, r"\\.\DISPLAY3")]
# (desktop x, y) -> (monitor, x on it, y on it), or None where no monitor is
PLACES = {
    (0, 0): (1, 0, 0), (1919, 1079): (1, 1919, 1079), (1920, 0): None, (0, 1080): None,
    (-1, 0): (2, 2559, 0), (-2560, 1439): (2, 0, 1439), (-2561, 0): None, (-1280, 720): (2, 1280, 720),
    (-5, 1300): (2, 2555, 1300), (5, 1300): None, (-1, 1440): None,
    (320, -1024): (3, 0, 0), (1599, -1): (3, 1279, 1023), (319, -1): None, (1600, -1): None, (960, -512): (3, 640, 512),
}


def table_misses(locate) -> list:
    out = []
    for (x, y), want in PLACES.items():
        got = locate(LAYOUT, x, y)
        got = None if got is None else (got.monitor, got.mx, got.my)
        if got != want:
            out.append(((x, y), got, want))
    return out


@pytest.fixture(scope="module")
def app():
    from latheport.qtdraw import app as qt_app
    from latheport.theme import apply_theme
    a = qt_app()
    apply_theme(a)
    return a


# ---------------------------------------------------------------- coordinates

def test_places_on_a_layout_left_of_and_above_the_main_monitor_at_mixed_scaling():
    assert table_misses(screens.locate) == []
    p = screens.locate(LAYOUT, -1, 0)
    assert (p.x, p.y, p.percent) == (-1, 0, 150)  # the desktop's own numbers are kept beside the monitor's
    assert screens.bounds(LAYOUT) == (-2560, -1024, 4480, 2464)
    assert screens.to_desktop(LAYOUT, 2, 0, 0) == (-2560, 0)
    assert screens.to_desktop(LAYOUT, 3, 1279, 1023) == (1599, -1)
    assert screens.to_desktop(LAYOUT, 3, 1280, 0) is None and screens.to_desktop(LAYOUT, 9, 0, 0) is None
    for (x, y), want in PLACES.items():  # and back again
        if want:
            assert screens.to_desktop(LAYOUT, *want) == (x, y)


def test_control_an_edge_counted_in_or_a_pixel_off_fails_the_table():
    def inclusive(mons, x, y):  # right and bottom edges counted in
        for m in mons:
            if m.left <= x <= m.right and m.top <= y <= m.bottom:
                return screens.Place(x, y, m.number, x - m.left, y - m.top)
        return None

    def one_off(mons, x, y):
        p = screens.locate(mons, x, y)
        return None if p is None else screens.Place(p.x, p.y, p.monitor, p.mx + 1, p.my)
    assert table_misses(inclusive) and table_misses(one_off)


def test_chromaclick_bug_2_scaled_coordinates_land_on_the_wrong_pixel():
    """ChromaClick wasn't aware of each monitor's DPI, so at 150% Windows gave it scaled numbers: the pointer on
    monitor 2's real pixel (1500, 750) read as (1000, 500). Latheport works in real pixels only."""
    m = LAYOUT[1]
    real = (m.left + 1500, m.top + 750)
    scaled = (m.left + round(1500 / m.scale), m.top + round(750 / m.scale))  # what an unaware program sees
    assert screens.locate(LAYOUT, *real).mx == 1500
    assert screens.locate(LAYOUT, *scaled).mx == 1000  # the control: 500 pixels off
    # a window's logical point on a scaled monitor maps to the real pixel and back
    assert screens.at_logical(m, 1000, 500) == real
    assert screens.logical(m, *real) == (1000.0, 500.0)


def test_display_numbers_come_from_the_device_name():
    assert screens.display_number(r"\\.\DISPLAY12", 1) == 12
    assert screens.display_number("", 4) == 4 and screens.display_number(r"\\.\WHATEVER", 3) == 3


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' monitors")
def test_the_real_layout_as_windows_reports_it():
    """Each monitor Latheport lists is checked against two other Windows calls: MonitorFromPoint on its corners (a
    different path to the same answer) and the virtual screen's size. The control: a point past the desktop is on
    no monitor for both."""
    mons = screens.monitors()
    assert mons and mons[0].primary and (mons[0].left, mons[0].top) == (0, 0)
    user32 = ctypes.windll.user32
    user32.MonitorFromPoint.restype = ctypes.c_void_p
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    with screens.per_monitor_aware():
        for m in mons:
            for x, y in ((m.left, m.top), (m.right - 1, m.bottom - 1)):
                h = user32.MonitorFromPoint(wintypes.POINT(x, y), 0)  # MONITOR_DEFAULTTONULL
                info = MONITORINFOEXW()
                info.cbSize = ctypes.sizeof(info)
                assert h and user32.GetMonitorInfoW(h, ctypes.byref(info))
                assert info.szDevice == m.device
                p = screens.locate(mons, x, y)
                assert p.monitor == m.number and (p.mx, p.my) in ((0, 0), (m.width - 1, m.height - 1))
        vx, vy, vw, vh = (user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))
        assert screens.bounds(mons) == (vx, vy, vw, vh)
        off = (vx + vw + 5, vy)
        assert not user32.MonitorFromPoint(wintypes.POINT(*off), 0) and screens.locate(mons, *off) is None


# ---------------------------------------------------------------- the shortcut

@pytest.mark.parametrize("text, mods, key, shown", [
    ("Win+Alt+C", hotkey.MOD_WIN | hotkey.MOD_ALT, 0x43, "Win+Alt+C"),
    ("alt + win + c", hotkey.MOD_WIN | hotkey.MOD_ALT, 0x43, "Win+Alt+C"),
    ("Ctrl+Shift+F12", hotkey.MOD_CONTROL | hotkey.MOD_SHIFT, 0x7B, "Ctrl+Shift+F12"),
    ("F9", 0, 0x78, "F9"), ("Pause", 0, 0x13, "Pause"), ("Ctrl+Alt+PgDn", hotkey.MOD_CONTROL | hotkey.MOD_ALT, 0x22,
                                                         "Ctrl+Alt+PageDown"),
])
def test_shortcuts_are_read_and_written_back(text, mods, key, shown):
    assert hotkey.parse(text) == (mods, key)
    assert hotkey.text(mods, key) == shown and hotkey.normal(text) == shown


@pytest.mark.parametrize("text", ["", "C", "Shift+C", "Ctrl+Alt", "Ctrl+Hyper+C", "F12", "Ctrl+C+D"])
def test_shortcuts_that_would_take_a_key_from_every_program_are_refused(text):
    with pytest.raises(hotkey.ShortcutError):
        hotkey.parse(text)


def pressed_f24(came, seconds):
    """Presses F24 and hands out this thread's messages until came(message) says so."""
    user32 = ctypes.windll.user32
    user32.keybd_event(0x87, 0, 0, 0)
    user32.keybd_event(0x87, 0, 2, 0)
    msg = wintypes.MSG()
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
            if came(msg.message):
                return True
        if came(0):
            return True
        time.sleep(0.005)
    return False


def windows_gives_shortcuts():
    """Whether a shortcut arrives at all just now, without Latheport: another program can be holding all of them back."""
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 0x77, 0x4000, 0x87):
        return False
    try:
        return pressed_f24(lambda m: m == 0x0312, 1)
    finally:
        user32.UnregisterHotKey(None, 0x77)


@pytest.mark.skipif(sys.platform != "win32", reason="RegisterHotKey")
def test_chromaclick_bug_9_the_shortcut_is_windows_own_and_given_back(app):
    """ChromaClick took F6 to F12 with a keyboard hook that ran Python on every key pressed anywhere. Latheport asks
    Windows for one shortcut (RegisterHotKey): F24 pressed (injected) runs the callback; while held, nobody else can
    take it (the control), and after release it's free again."""
    if not windows_gives_shortcuts():
        pytest.skip("Windows gives no program its shortcuts just now (a bare RegisterHotKey got none)")
    h = hotkey.Hotkeys()
    hits = []
    try:
        hid, why = h.register("F24", lambda: hits.append(1))
        assert hid is not None and why is None
        assert hotkey.taken("F24") is True
        pressed_f24(lambda _m: bool(hits), 3)
        assert hits == [1]
        h.unregister(hid)
        assert len(h) == 0 and hotkey.taken("F24") is False
    finally:
        h.close()


HOTKEYS_DROPPED = """
import ctypes, gc, sys
from ctypes import wintypes
from latheport.picker import hotkey
u = ctypes.windll.user32
u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.SendMessageW.restype = ctypes.c_ssize_t
seen, reused = set(), 0
for i in range(300):
    h = hotkey.Hotkeys()
    reused += id(h) in seen
    seen.add(id(h))
    hid, _ = h.register_keys(0, 0x87, lambda: None)
    u.SendMessageW(h.hwnd, 0x0312, hid or 0, 0)  # WM_HOTKEY through its window procedure
    h.unregister(hid)
    del h  # never closed
    if i % 10 == 9:
        gc.collect()
print("alive", reused)
"""


def test_the_picker_loads_no_numpy_until_a_name_is_looked_up():
    """NumPy's start-up commits about 32 MB of private memory per CPU thread (490 MB on a 16-thread PC, through
    OpenBLAS): Latheport in the notification area went from 52 MB to 541 MB when the picker brought it in with the
    window. Now the window's modules and a whole loupe frame leave it out; the control: the named colours load it."""
    import subprocess
    code = ("import sys; import latheport.gui, latheport.settings, latheport.tray; "
            "from latheport.picker import overlay, grab; a = 'numpy' in sys.modules; "
            "from pixport.colour import names; print(a, 'numpy' in sys.modules)")
    r = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], capture_output=True,
                       text=True, check=False, timeout=120)
    assert r.stdout.split() == ["False", "True"], r.stderr[-2000:]


_PRIVATE_AFTER_A_NAME = """
import ctypes, os, sys
from ctypes import wintypes as w
if sys.argv[1] == "app":
    from latheport.cli import main
    try:
        main(["--version"])
    except SystemExit:
        pass
from pixport.colour import names
names.nearest((18, 52, 86))
class PMC(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("faults", w.DWORD)] + [(n, ctypes.c_size_t) for n in "abcdefghi"]
c = PMC(); c.cb = ctypes.sizeof(c)
k = ctypes.windll.kernel32; k.GetCurrentProcess.restype = w.HANDLE
f = ctypes.windll.psapi.GetProcessMemoryInfo; f.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
assert f(k.GetCurrentProcess(), ctypes.byref(c), c.cb)
print(os.environ.get("OPENBLAS_NUM_THREADS", "unset"), c.i // 2**20)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="GetProcessMemoryInfo")
def test_latheports_own_process_loads_numpy_with_one_blas_thread():
    """Latheport's process (here through the command line's main) starts with OPENBLAS_NUM_THREADS=1, so a colour
    name looked up later commits about 66 MB instead of about 550 MB on a 16-thread PC. Controls: a program that
    imports latheport as a library keeps OpenBLAS's own threads, and so takes more memory on a PC of 4 or more
    threads (up to NumPy 2.5: from 2.6 on the threads' memory is no longer taken beforehand); and a value the user
    set is kept."""
    root = Path(__file__).resolve().parents[1]

    def run(kind, preset=None):
        env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
        if preset:
            env["OPENBLAS_NUM_THREADS"] = preset
        r = subprocess.run([sys.executable, "-c", _PRIVATE_AFTER_A_NAME, kind], cwd=root, env=env,
                           capture_output=True, text=True, check=False, timeout=120)
        assert r.returncode == 0, r.stderr[-2000:]
        threads, mb = r.stdout.split()[-2:]
        return threads, int(mb)

    app_threads, app_mb = run("app")
    lib_threads, lib_mb = run("library")
    assert app_threads == "1" and lib_threads == "unset"
    assert app_mb < 200, app_mb
    import numpy
    if (os.cpu_count() or 1) >= 4 and tuple(map(int, numpy.__version__.split(".")[:2])) < (2, 6):
        assert lib_mb > app_mb + 50, (lib_mb, app_mb)
    assert run("app", preset="3")[0] == "3"


def test_a_loupe_frame_needs_no_numpy(ov):
    """The overlay's loupe works from a QImage of the grab (no array): the colour in the middle is the pixel's."""
    ov.start()
    ov.update_at(-1, 0)
    pixels, rgb, _place, _ = next(c.view for c in ov.covers if c.view is not None)
    n = pixels.width()
    assert n % 2 == 1 and rgb == FakeScreen.colour_at(-1, 0) and rgb != FakeScreen.colour_at(0, 0)
    c = pixels.pixel(n // 2, n // 2)
    assert ((c >> 16) & 255, (c >> 8) & 255, c & 255) == rgb
    ov.cancel()


@pytest.mark.skipif(sys.platform != "win32", reason="RegisterHotKey")
def test_a_hotkeys_dropped_without_close_never_crashes_the_process():
    """A Hotkeys made a window procedure of its own, freed with it, and named its window class by id(): one dropped
    without close() and a new one with the same id made a window whose procedure was freed memory (a crash: 3 of 3
    runs of work/m9/repro_hotkey_reuse.py before the fix, 0 of 3 after). 300 made and dropped in a child process,
    which must live; the control: ids were reused, the case that crashed."""
    import subprocess
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-X", "faulthandler", "-c", HOTKEYS_DROPPED], cwd=root, capture_output=True, check=False,
                       text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    reused = int(r.stdout.split()[-1])
    assert r.stdout.startswith("alive") and reused > 0


# ---------------------------------------------------------------- history and ChromaClick's picks

def test_picks_are_kept_searched_and_deleted(tmp_path):
    h = History(tmp_path / "c.sqlite")
    a = h.add(Pick((194, 65, 12), SCREEN, -1, 0, 2, 2559, 0, 150))
    b = h.add(Pick((0, 128, 128), VIDEO, 640, 360, place="film.mkv at 0:12"))
    assert [p.id for p in h.all()] == [b.id, a.id] and h.count() == 2
    assert a.name == "Mahogany" and h.all()[1].where_text() == "Desktop -1, 0 · Monitor 2: 2559, 0 (150%)"
    assert h.all()[0].where_text() == "Pixel 640, 360 in film.mkv at 0:12"
    assert [p.hex for p in h.all("teal")] == ["#008080"] and [p.hex for p in h.all("194, 65")] == ["#C2410C"]
    assert [p.hex for p in h.all("c2410c")] == ["#C2410C"] and h.all("nothing like it") == []
    h.delete(a.id)
    assert [p.hex for p in h.all()] == ["#008080"]
    h.clear()
    assert h.count() == 0


def chromaclick_file(path: Path) -> Path:
    """A picks.sqlite made exactly as ChromaClick 3.0.0 makes it (its CREATE TABLE), with an awkward row or two."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS picks (id INTEGER PRIMARY KEY AUTOINCREMENT, r INTEGER NOT NULL, "
                "g INTEGER NOT NULL, b INTEGER NOT NULL, x INTEGER, y INTEGER, monitor INTEGER, ts TEXT)")
    con.executemany("INSERT INTO picks (r, g, b, x, y, monitor, ts) VALUES (?, ?, ?, ?, ?, ?, ?)", [
        (255, 0, 0, 100, 200, 1, "2026-07-10T10:00:00+00:00"),
        (0, 0, 255, 5000, 5, -1, "2026-07-10T10:01:00+00:00"),   # outside every monitor: ChromaClick said -1
        (300, 0, 0, 1, 1, 1, "2026-07-10T10:02:00+00:00"),      # damaged: left behind
        (10, 20, 30, None, None, None, None)])
    con.commit()
    con.close()
    return path


def test_chromaclicks_picks_are_copied_in_once_and_its_file_left_as_it_was(tmp_path):
    src = chromaclick_file(tmp_path / "Documents" / "ChromaClick" / "picks.sqlite")
    before = (hashlib.sha256(src.read_bytes()).hexdigest(), src.stat().st_mtime_ns)
    h = History(tmp_path / "c.sqlite")
    assert not h.imported_chromaclick()
    assert h.import_chromaclick(src) == 3
    assert h.import_chromaclick(src) == 0  # once only
    assert h.imported_chromaclick()
    got = sorted(h.all(), key=lambda p: p.when)
    assert [(p.rgb, p.x, p.y, p.monitor) for p in got] == [((10, 20, 30), None, None, None), ((255, 0, 0), 100, 200, 1),
                                                           ((0, 0, 255), 5000, 5, None)]
    assert got[1].where_text() == "Desktop 100, 200 · Monitor 1 (as ChromaClick saved it)" and got[1].name == "red"
    assert (hashlib.sha256(src.read_bytes()).hexdigest(), src.stat().st_mtime_ns) == before
    # the control: the way it's opened can't write at all
    ro = sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True)
    with pytest.raises(sqlite3.OperationalError):
        ro.execute("DELETE FROM picks")
    ro.close()


# ---------------------------------------------------------------- the overlay, offscreen

class FakeScreen:
    """A desktop whose pixel (x, y) has a colour made from x and y, so a pick one pixel off has another colour."""

    def __init__(self):
        self.calls = []
        self.during = []  # was the overlay still up when the pixel was read?
        self.overlay = None

    @staticmethod
    def colour_at(x, y):
        return ((x + 3000) % 256, (y + 3000) % 256, (x * 7 + y * 13) % 256)

    def grab(self, x, y, w, h):
        self.calls.append((x, y, w, h))
        out = np.zeros((h, w, 3), np.uint8)
        for j in range(h):
            for i in range(w):
                out[j, i] = self.colour_at(x + i, y + j)
        return out

    def grab_image(self, x, y, w, h):
        from PySide6.QtGui import QImage
        a = np.ascontiguousarray(self.grab(x, y, w, h))
        return QImage(a.data, w, h, 3 * w, QImage.Format_RGB888).copy()

    def pixel(self, x, y):
        self.during.append(self.overlay.active if self.overlay else None)
        return self.colour_at(x, y)

    def close(self):
        pass


class FakeKeys:
    def __init__(self):
        self.held = {}
        self.n = 0

    def register_keys(self, mods, key, cb):
        self.n += 1
        self.held[self.n] = (mods, key, cb)
        return self.n, None

    def unregister(self, hid):
        self.held.pop(hid, None)


@pytest.fixture
def ov(app, monkeypatch):
    pointer = [0, 0]
    monkeypatch.setattr(screens, "cursor", lambda: tuple(pointer))
    monkeypatch.setattr(screens, "move_cursor", lambda x, y: pointer.__setitem__(slice(None), [x, y]))
    keys = FakeKeys()
    o = overlay.Overlay(hotkeys=keys, monitors=LAYOUT)
    fake = FakeScreen()
    fake.overlay = o
    o.grabber = fake
    o.pointer, o.fake, o.keys = pointer, fake, keys
    got = []
    o.picked.connect(got.append)
    o.cancelled.connect(lambda: got.append("cancelled"))
    o.got = got
    yield o
    o.close()


def test_chromaclick_bug_1_every_monitor_gets_a_cover(ov):
    """ChromaClick's crosshair window covered the main monitor only (its size, at 0, 0): nothing could be picked on
    the others. Latheport puts one over each monitor, left of and above the main one too."""
    ov.start()
    assert [c.monitor.number for c in ov.covers] == [1, 2, 3] and all(c.isVisible() for c in ov.covers)
    chroma = [m for m in LAYOUT if (m.left, m.top) == (0, 0)]  # the control: what ChromaClick covered
    assert len(chroma) == 1


def test_a_pick_on_a_monitor_left_of_the_main_one(ov):
    ov.pointer[:] = [-1, 0]
    ov.start()
    ov.moved()
    assert ov.current[0] == FakeScreen.colour_at(-1, 0)
    ov.pick()
    p = ov.got[0]
    assert (p.rgb, p.x, p.y, p.monitor, p.mx, p.my, p.percent) == (FakeScreen.colour_at(-1, 0), -1, 0, 2, 2559, 0, 150)
    assert p.rgb != FakeScreen.colour_at(0, 0) and p.rgb != FakeScreen.colour_at(-2, 0)  # the control: a pixel off
    assert not ov.active and not any(c.isVisible() for c in ov.covers)


def test_the_arrow_keys_move_one_real_pixel(ov):
    ov.pointer[:] = [959, -512]
    ov.start()
    ov.nudge(1, 0)
    ov.nudge(0, 10)
    ov.pick()
    p = ov.got[0]
    assert (p.x, p.y, p.monitor, p.mx, p.my, p.percent) == (960, -502, 3, 640, 522, 125)


def test_chromaclick_bug_4_and_5_between_monitors_nothing_is_picked(ov):
    """ChromaClick gave a point on no monitor the number -1 and the colour black (0, 0, 0), saved as a real pick.
    Latheport picks nothing there and stays up."""
    ov.pointer[:] = [319, -1]
    ov.start()
    ov.pick()
    assert ov.got == [] and ov.active
    ov.pointer[:] = [320, -1]  # the control: one pixel right is monitor 3
    ov.pick()
    assert ov.got[0].monitor == 3


def test_chromaclick_bug_6_the_pixel_is_read_at_the_click(ov):
    """ChromaClick closed its overlay and read the pixel 100 ms later: on a playing video, another frame. Latheport
    reads it at the click, with the overlay still up (Windows leaves it out of the grab)."""
    ov.pointer[:] = [10, 10]
    ov.start()
    for c in ov.covers:
        c.excluded = True
    ov.pick()
    assert ov.fake.during == [True]
    # the control: a Windows without capture exclusion hides the overlay first
    ov.start()
    for c in ov.covers:
        c.excluded = False
    ov.fake.during.clear()
    ov.pick()
    assert ov.fake.during == [True] and all(not c.isVisible() for c in ov.covers)


def test_chromaclick_bug_8_no_darkening_still_takes_the_clicks():
    """ChromaClick's 0% opacity made its overlay let clicks through to the window below (a layered window's pixel
    with no alpha isn't hit). The cover never paints alpha 0: 1 in 255 at "no darkening". On the real screen,
    tests/screen_accuracy.py clicks through a 0% overlay and checks the click reached the overlay, not the window
    under it."""
    assert overlay.fill_alpha(0.0) == 1 and overlay.fill_alpha(-1) == 1
    assert overlay.fill_alpha(0.5) == 128 and overlay.fill_alpha(2) == 255  # the control: the setting reaches it
    assert round(0.0 * 255) == 0  # ChromaClick's way: alpha straight from the opacity


def test_chromaclick_bug_10_esc_cancels_even_without_the_keyboard(ov):
    """ChromaClick's Esc only worked if its overlay had the keyboard, which it often didn't. Latheport holds Esc as a
    shortcut while the overlay is up, and gives it back after."""
    ov.start()
    (mods, key, cb), = ov.keys.held.values()
    assert (mods, key) == (0, 0x1B)
    cb()
    assert ov.got == ["cancelled"] and not ov.active and ov.keys.held == {}


def test_the_zoom_is_kept_once_not_on_every_turn_of_the_wheel(app, tmp_path, monkeypatch, ov):
    """ChromaClick wrote its settings file on every wheel step."""
    s = QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat)
    pk = picker.Picker(s, History(tmp_path / "c.sqlite"))
    pk.overlay = ov
    ov.picked.connect(pk.take)
    ov.cancelled.connect(pk._cancelled)
    writes = []
    real = s.setValue
    monkeypatch.setattr(s, "setValue", lambda k, v: (writes.append(k), real(k, v)))
    ov.start()
    for _ in range(5):
        ov.zoom_by(1)
    assert writes == [] and ov.zoom == 32
    ov.cancel()
    assert writes == [picker.ZOOM_KEY] and s.value(picker.ZOOM_KEY) == "32"
    pk.release()


def test_the_loupe_holds_an_odd_number_of_pixels_and_stays_on_the_monitor():
    for zoom in overlay.ZOOMS[1:]:
        for scale in (1.0, 1.25, 1.5, 2.0):
            assert overlay.cells(zoom, scale) % 2 == 1 and overlay.cells(zoom, scale) >= 3
    assert overlay.cells(8, 1.0) == 21 and overlay.cells(8, 1.5) == 31  # 168 / 8, 252 / 8
    r = overlay.loupe_rect(100, 100, 200, 260, 1920, 1080, 22)
    assert (r.x(), r.y()) == (122, 122)
    r = overlay.loupe_rect(1900, 1070, 200, 260, 1920, 1080, 22)  # bottom right: flipped up and left
    assert (r.x(), r.y()) == (1678, 788)
    r = overlay.loupe_rect(5, 1070, 200, 1200, 1920, 1080, 22)  # taller than the monitor: kept on it
    assert r.y() >= 0 and r.x() == 27


def test_loupe_frames_are_timed(ov, app):
    ov.pointer[:] = [100, 100]
    ov.start()
    ov.covers[0].repaint()
    n = len(ov.frame_ms)
    ov.pointer[:] = [101, 100]
    ov.moved()
    deadline = time.monotonic() + 3
    while len(ov.frame_ms) == n and time.monotonic() < deadline:
        app.processEvents()
    assert len(ov.frame_ms) == n + 1 and 0 <= ov.frame_ms[-1] < 1000
    ov.refresh()  # the control: a refresh while the pointer rests isn't a frame of a move
    for _ in range(20):
        app.processEvents()
    assert len(ov.frame_ms) == n + 1


def test_a_refresh_before_the_paint_keeps_the_moves_time(ov, app):
    """The refresh of every 100 ms threw away the start of a move not painted yet, so on a busy PC its frame wasn't timed."""
    ov.start()
    ov.still.stop()
    ov.covers[0].repaint()
    n = len(ov.frame_ms)
    ov.pointer[:] = [101, 100]
    ov.moved()
    ov.refresh()
    deadline = time.monotonic() + 3
    while len(ov.frame_ms) == n and time.monotonic() < deadline:
        app.processEvents()
    assert len(ov.frame_ms) == n + 1
    ov.pointer[:] = [90000, 90000]  # on no monitor: no paint comes, and a later refresh isn't timed as this move
    ov.moved()
    assert ov._moved_at is None


# ---------------------------------------------------------------- the picker: copying, the eyedropper hook

@pytest.fixture
def pk(app, tmp_path):
    s = QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat)
    p = picker.Picker(s, History(tmp_path / "c.sqlite"))
    yield p
    if p.window is not None:
        p.window.close()
    p.release()


@pytest.mark.parametrize("what, want", [("hex", "#C2410C"), ("css_hsl", "hsl(17, 88%, 40%)"), ("xy", "-1, 0"),
                                        ("monitor_xy", "2559, 0"), ("glsl", "vec3(0.761, 0.255, 0.047)")])
def test_a_pick_copies_what_settings_say(pk, app, what, want):
    app.clipboard().setText("before")
    pk.settings.setValue(picker.COPY_KEY, what)
    pk.take(Pick((194, 65, 12), SCREEN, -1, 0, 2, 2559, 0, 150), show=False)
    assert app.clipboard().text() == want


def test_copy_nothing_leaves_the_clipboard(pk, app):
    app.clipboard().setText("before")
    pk.settings.setValue(picker.COPY_KEY, "none")
    pk.take(Pick((1, 2, 3)), show=False)
    assert app.clipboard().text() == "before" and pk.history.count() == 1


def test_the_eyedropper_hook_reads_a_picture():
    img = QImage(4, 3, QImage.Format_RGB32)
    img.fill(0)
    img.setPixelColor(2, 1, QtCore.Qt.GlobalColor.red)
    p = picker.from_picture(img, 2, 1, "photo.png")
    assert (p.rgb, p.x, p.y, p.source, p.place) == ((255, 0, 0), 2, 1, "editor", "photo.png")
    assert picker.from_picture(img, 1, 1).rgb == (0, 0, 0)  # the control: the pixel beside it
    arr = np.zeros((3, 4, 4), np.uint8)
    arr[1, 2] = (10, 20, 30, 255)
    assert picker.from_picture(arr, 2, 1).rgb == (10, 20, 30)
    for x, y in ((4, 0), (0, 3), (-1, 0)):
        with pytest.raises(ValueError):
            picker.from_picture(img, x, y)


# ---------------------------------------------------------------- the window

def test_the_window_shows_the_nine_formats_and_each_copies_its_own(pk, app):
    w = pk.show_window(pk.take(Pick((16, 3, 0), SCREEN, 5, 6, 1, 5, 6, 100), show=False))
    want = colour.formats((16, 3, 0))
    assert {k: lab.text() for k, lab in w.values.items()} == want
    for key, text in want.items():
        w.copy_buttons[key].click()
        assert app.clipboard().text() == text
    assert w.values["hsv"].text() == "(11.3°, 100.0%, 6.3%)"  # the control lives in pixport: half up, not to even


def test_chromaclick_bug_3_each_coordinate_is_labelled_for_what_it_is(pk, app):
    """ChromaClick showed the monitor's coordinates live but saved the desktop's, and a pick shown again from its
    history put the desktop's numbers under a monitor label. Here both are kept and each is labelled."""
    saved = pk.take(Pick((194, 65, 12), SCREEN, -1, 0, 2, 2559, 0, 150), show=False)
    w = pk.show_window()
    w.fill_history()
    w._history_clicked(w.history_list.item(0))
    texts = [lab.text() for _k, lab, _b in w.place_rows]
    assert texts == ["On the desktop: -1, 0", "On monitor 2: 2559, 0 (at 150%)"]
    w.copy_place("xy")
    assert app.clipboard().text() == "-1, 0"
    w.copy_place("monitor_xy")
    assert app.clipboard().text() == "2559, 0"
    assert saved.where_text() != f"Monitor 2: {saved.x}, {saved.y}"  # the control: ChromaClick's mix-up


def test_the_lists_apply_a_colour(pk, app):
    w = pk.show_window(pk.take(Pick((255, 0, 0)), show=False))
    w.show_tab(1)
    first = w.harmony_body.findChildren(type(w.pick_btn))[0]
    first.click()
    assert w.pick.rgb == (0, 255, 255) and w.pick.source == "harmony"
    w.show_tab(2)
    w.index_search.setText("teal")
    w.fill_index()
    assert w.index_list.count() > 10
    w._index_clicked(w.index_list.item(0))
    assert w.pick.source == "index"
    w.typed.setText("rgb(1, 2, 3)")
    w.type_colour()
    assert w.pick.rgb == (1, 2, 3) and pk.history.all()[0].source == "typed"
    w.typed.setText("Zürich Blue")
    w.type_colour()
    assert w.pick.hex == "#248BCC"


def test_chromaclicks_picks_are_offered_only_when_its_file_is_there(pk, app, tmp_path, monkeypatch):
    w = pk.show_window()
    assert not w.import_btn.isVisibleTo(w)
    src = chromaclick_file(tmp_path / "cc" / "picks.sqlite")
    monkeypatch.setenv("LATHEPORT_CHROMACLICK", str(src))
    w.refresh_shortcut()
    assert w.import_btn.isVisibleTo(w)
    w.import_btn.click()
    assert pk.history.count() == 3 and not w.import_btn.isVisibleTo(w) and "3" in w.status.text()


# ---------------------------------------------------------------- Settings, the notification area, the main menu

def test_pick_a_colour_is_in_the_notification_areas_menu():
    app_ = FakeApp()
    assert "Pick a colour" in shown(app_)
    from puretech_tray import Menu
    from puretech_tray.menu import resolve
    entry = next(e for e in resolve(Menu(*tray.items(app_, None))) if e.text == "Pick a colour")
    entry.item.action()
    assert app_.done == ["pick_colour"]


def test_the_trays_item_starts_the_overlay(app, monkeypatch):
    from latheport.tray import TrayIcon
    started = []

    class Win:
        colour_picker = type("P", (), {"pick": lambda self: started.append(1)})()
    win = Win()
    t = TrayIcon(win)
    t.pick_colour()
    deadline = time.monotonic() + 3
    while not started and time.monotonic() < deadline:
        app.processEvents()
    assert started == [1]


def test_settings_has_the_picker_and_changes_it(window, monkeypatch):  # noqa: F811 - the shared fixture
    win, settings = window, window.settings
    calls = []
    monkeypatch.setattr(win.colour_picker, "apply_shortcut", lambda: calls.append((win.colour_picker.shortcut, win.colour_picker.shortcut_on)))
    d = win.show_settings()
    assert d.shortcut.currentText() == "Win+Alt+C" and d.shortcut_on.isChecked()
    d.shortcut.setCurrentText("ctrl+alt+c")
    d._shortcut(text=d.shortcut.currentText())
    assert calls[-1] == ("Ctrl+Alt+C", True) and d.shortcut.currentText() == "Ctrl+Alt+C"
    d._shortcut(text="C")  # refused: still the last good one
    assert calls[-1] == ("Ctrl+Alt+C", True) and "Still Ctrl+Alt+C" in d.shortcut_note.text()
    d.shortcut_on.setChecked(False)
    assert calls[-1] == ("Ctrl+Alt+C", False) and "Off" in d.shortcut_note.text()
    d.copy_choice.setCurrentIndex(d.copy_choice.findData("xy"))
    d.zoom.setCurrentIndex(d.zoom.findData(16))
    d.dim.setValue(30)
    assert (settings.value(picker.COPY_KEY), settings.value(picker.ZOOM_KEY), settings.value(picker.DIM_KEY)) == (
        "xy", "16", "30")
    d.close()


def test_a_window_made_in_the_tests_takes_no_shortcut(app, tmp_path, monkeypatch):
    """Only run() takes the shortcut: a Window on its own (as in every test) holds nothing Windows-wide."""
    from latheport import gui
    settings = QtCore.QSettings(str(tmp_path / "settings.ini"), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, "QSettings", lambda *a: settings)
    win = gui.Window()
    assert win.colour_picker.hotkeys is None and win.colour_picker.shortcut_id is None
    win.quitting = True
    win.close()


# ---------------------------------------------------------------- the player's eyedropper

def test_where_the_frame_shows_in_the_window():
    from latheport.player import frame_pixel, picture_rect
    assert picture_rect(1920, 1080, 1280, 720) == (0, 0, 1920, 1080)
    r = picture_rect(1920, 1080, 1440, 1080)  # 4:3 in 16:9: bars left and right, 240 each
    assert r == (240, 0, 1440, 1080)
    assert frame_pixel(240, 0, r, 1440, 1080) == (0, 0) and frame_pixel(1679, 1079, r, 1440, 1080) == (1439, 1079)
    assert frame_pixel(239, 10, r, 1440, 1080) is None and frame_pixel(1680, 10, r, 1440, 1080) is None
    r = picture_rect(1000, 1000, 1920, 800)  # 2.4:1 in a square: h = 1000 * 800 / 1920 = 416.7 -> 417, y = 291
    assert r == (0, 291, 1000, 417)
    assert frame_pixel(500, 291, r, 1920, 800) == (960, 0) and frame_pixel(500, 290, r, 1920, 800) is None
    # a frame shown at twice its size: each frame pixel is 2 x 2 of the window's
    r = picture_rect(640, 480, 320, 240)
    assert frame_pixel(3, 5, r, 320, 240) == (1, 2) and frame_pixel(2, 4, r, 320, 240) == (1, 2)
    assert frame_pixel(1, 3, r, 320, 240) == (0, 1)  # the control: the window pixel before it is the frame's previous


def test_the_eyedropper_keeps_the_frames_pixel(app, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from latheport import player
    img = QImage(320, 240, QImage.Format_RGB32)
    img.fill(0)
    img.setPixelColor(100, 50, QtCore.Qt.GlobalColor.green)
    notices = []
    s = QtCore.QSettings(str(tmp_path / "s.ini"), QtCore.QSettings.IniFormat)
    fake = SimpleNamespace(drop_frame=img, drop_shape=(320, 240), path=Path("film.mkv"), settings=s, dropper=None,
                           last_pick=None, client_rect=lambda: (500, 500, 640, 480), exact_position=lambda: 12.5,
                           notice=notices.append)
    fake.dropper_pixel = lambda cx, cy: player.Player.dropper_pixel(fake, cx, cy)
    fake.stop_dropper = lambda: player.Player.stop_dropper(fake)
    app.clipboard().setText("before")
    pick = player.Player.dropper_pick(fake, 201, 101)  # window pixel (201, 101) is frame pixel (100, 50) at 2x
    assert (pick.rgb, pick.x, pick.y, pick.source) == ((0, 255, 0), 100, 50, "video")
    assert pick.place == "film.mkv at 0:12" and app.clipboard().text() == "#00FF00"
    assert History().all()[0].hex == "#00FF00"  # in the shared history (conftest's file)
    assert fake.drop_frame is None and "Picked #00FF00 at 100, 50" in notices[-1]
    fake.drop_frame = img
    assert player.Player.dropper_pixel(fake, 199, 101) == (99, 50, (0, 0, 0))  # the control: one pixel left, black
    assert player.Player.dropper_pixel(fake, 200, 100) == (100, 50, (0, 255, 0))


def test_the_player_lists_the_eyedropper_key():
    from latheport import player
    assert ("I", "Pick a colour from the picture (pauses; Esc puts the eyedropper away)") in player.KEYS


# ---------------------------------------------------------------- real pixels on the real screen (opt-in)

def test_real_screen_picks_are_exact(request):
    """Known colours drawn in full-screen windows of the test's own on every monitor, read back through the picker's
    own code (and through the overlay, with the pointer moved and a click sent): exact sRGB values and coordinates,
    with a one-pixel-off control. Puts windows over the whole screen for a few seconds, so only with --screen."""
    if not request.config.getoption("--screen"):
        pytest.skip("puts full-screen test windows up and moves the pointer: run with --screen")
    script = Path(__file__).with_name("screen_accuracy.py")
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    proc = subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True, timeout=180, check=False)
    print(proc.stdout[-4000:], proc.stderr[-2000:])
    assert proc.returncode == 0
    assert "RESULT pass" in proc.stdout
