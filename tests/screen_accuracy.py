"""Pick a colour on the real screen (run by tests/test_picker9.py with --screen, or by hand).

Every monitor is covered first by a full-screen window of this script's own with a known pattern (so nothing of
the user's is ever under the overlay or read); then:
  1. each whole monitor is read back with the picker's Grabber: every pixel must be the pattern's (control: the
     pattern one pixel to the side must not match);
  2. the same pixels read under each DPI awareness a thread can have (unaware, system, per monitor);
  3. the overlay is put up (as Latheport does), the pointer moved to known pixels and a click sent: the live loupe
     and the pick must give the exact colour and place, on the desktop and on the monitor (control: the colour one
     pixel off differs); the overlay at 0% darkening must take the clicks (control: the pattern window counts
     clicks once the overlay is down); Esc pressed cancels;
  4. with the overlay darkening the screen by 50%, a grab is still the pattern (Windows leaves the overlay out;
     control: with that turned off, the grab shows the darkened screen).
Prints STATS {...} and RESULT pass or RESULT fail. Exit code 0 on pass.
"""

from __future__ import annotations

import ctypes
import json
import os
import random
import sys
import time
from ctypes import wintypes
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.pop("QT_QPA_PLATFORM", None)

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from latheport.picker import grab, hotkey, screens
from latheport.picker.overlay import Overlay

user32 = ctypes.windll.user32
PATCHES = [(194, 65, 12), (16, 3, 0), (255, 0, 1), (0, 0, 0), (255, 255, 255), (128, 128, 128), (0, 255, 0),
           (0, 0, 255), (12, 34, 56), (250, 251, 252)]


def pattern(m: screens.Monitor) -> np.ndarray:
    """The monitor's known picture (real pixels): every pixel's colour comes from where it is, so any pixel one to
    the side has another red; ten patches of exact colours sit on it at known places."""
    yy, xx = np.mgrid[0:m.height, 0:m.width]
    img = np.empty((m.height, m.width, 3), np.uint8)
    img[..., 0] = (xx * 7 + yy * 3 + m.number * 40) % 256
    img[..., 1] = (xx * 5 + yy * 11 + 50) % 256
    img[..., 2] = (xx ^ yy) % 256
    for i, rgb in enumerate(PATCHES):
        x0, y0 = patch_at(m, i)
        img[y0:y0 + 40, x0:x0 + 40] = rgb
    return img


def patch_at(m: screens.Monitor, i: int) -> tuple[int, int]:
    return 100 + (i % 5) * (m.width - 300) // 4, 100 + (i // 5) * (m.height - 300)


class Pattern(QWidget):
    def __init__(self, m: screens.Monitor, picture: np.ndarray):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.NoDropShadowWindowHint)
        self.m = m
        self.data = np.ascontiguousarray(picture)
        self.clicks = 0
        self.setCursor(Qt.ArrowCursor)

    def place(self) -> None:
        screen = screens.qt_screen(self.m)
        if screen is not None:
            self.setScreen(screen)
            self.setGeometry(screen.geometry())
        screens.place_window(int(self.winId()), self.m)

    def paintEvent(self, e) -> None:
        img = QImage(self.data.data, self.m.width, self.m.height, 3 * self.m.width, QImage.Format_RGB888)
        img.setDevicePixelRatio(self.devicePixelRatioF())  # one image pixel to one real pixel
        p = QPainter(self)
        p.drawImage(0, 0, img)
        p.end()

    def mousePressEvent(self, e) -> None:
        self.clicks += 1


def above(hwnds: set[int]) -> list[tuple[int, int, int, int]]:
    """Rectangles of other programs' visible windows above ours (in Windows' order, top first, as FindWindowEx
    walks it: EnumWindows skips the shell's own, such as the "Activate Windows" note). Those pixels aren't ours, so
    they're left out of the comparison and never picked."""
    user32.FindWindowExW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    out, h = [], None
    for _ in range(20000):
        h = user32.FindWindowExW(None, h, None, None)
        if not h or int(h) in hwnds:
            break
        cloaked = ctypes.c_int()
        ctypes.windll.dwmapi.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), 4)
        if not user32.IsWindowVisible(h) or cloaked.value:
            continue
        r = wintypes.RECT()
        with screens.per_monitor_aware():
            user32.GetWindowRect(h, ctypes.byref(r))
        if r.right > r.left and r.bottom > r.top:
            out.append((r.left, r.top, r.right, r.bottom))
    return out


def pump(app, seconds: float) -> None:
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        app.processEvents()
        time.sleep(0.002)


def wait_for(app, cond, timeout: float = 3.0) -> bool:
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.002)
    return bool(cond())


def flush() -> None:
    ctypes.windll.dwmapi.DwmFlush()
    ctypes.windll.dwmapi.DwmFlush()


def click(x: int, y: int) -> None:
    screens.move_cursor(x, y)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # left down, where the pointer is
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # left up


def main() -> int:
    app = QApplication(sys.argv[:1])
    mons = screens.monitors()
    stats: dict = {"monitors": [{"number": m.number, "left": m.left, "top": m.top, "width": m.width,
                                 "height": m.height, "percent": m.percent} for m in mons]}
    ok = True
    pictures = {m.number: pattern(m) for m in mons}
    covers = [Pattern(m, pictures[m.number]) for m in mons]
    for c in covers:
        c.place()
        c.show()
        c.place()
    pump(app, 0.6)

    def on_top() -> None:
        """Our pattern above everything again and ours the foreground: when the overlay goes, Windows hands the
        foreground back to the window that had it, and a topmost window of another program taking it would come
        up over the pattern."""
        for c in covers:
            c.place()
        covers[0].activateWindow()
        user32.SetForegroundWindow(int(covers[0].winId()))
        pump(app, 0.05)
    on_top()
    flush()
    before = screens.cursor()
    g = grab.Grabber()
    foreign = above({int(c.winId()) for c in covers})
    stats["other_windows_above"] = foreign
    ours = {}
    for m in mons:  # True where the pixel is our pattern's for sure
        mask = np.ones((m.height, m.width), bool)
        for left, top, right, bottom in foreign:
            x0, y0 = max(left, m.left) - m.left, max(top, m.top) - m.top
            x1, y1 = min(right, m.right) - m.left, min(bottom, m.bottom) - m.top
            if x1 > x0 and y1 > y0:
                mask[y0:y1, x0:x1] = False
        ours[m.number] = mask
    try:
        # 1. every pixel of every monitor
        for m in mons:
            got = g.grab(m.left, m.top, m.width, m.height)
            want = pictures[m.number]
            mask = ours[m.number]
            same = int((np.all(got == want, axis=2) & mask).sum())
            shifted = int((np.all(got[:, 1:] == want[:, :-1], axis=2) & mask[:, 1:]).sum())  # the control: one to the side
            stats[f"monitor{m.number}_exact"] = same
            stats[f"monitor{m.number}_ours"] = int(mask.sum())
            stats[f"monitor{m.number}_pixels"] = m.width * m.height
            stats[f"monitor{m.number}_one_off_matches"] = shifted
            ok &= same == int(mask.sum()) and shifted < m.width * m.height // 100
            for i, rgb in enumerate(PATCHES):
                x0, y0 = patch_at(m, i)
                ok &= g.pixel(m.left + x0 + 20, m.top + y0 + 20) == rgb
        # 2. the same pixels under each awareness a thread can have
        aware = {}
        skip_awareness = os.environ.get("M9_SKIP_AWARENESS") == "1"
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        for name, ctx in () if skip_awareness else (("unaware", -1), ("system", -2), ("per_monitor", -3),
                                                    ("per_monitor_v2", -4)):
            old = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(ctx))
            try:
                pts = [(m.left + m.width // 3, m.top + m.height // 3) for m in mons]
                user32.GetDC.restype = ctypes.c_void_p
                user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                hdc = user32.GetDC(None)
                gdi = ctypes.windll.gdi32
                gdi.GetPixel.restype = ctypes.c_uint32
                gdi.GetPixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
                raw = []
                for x, y in pts:
                    c = gdi.GetPixel(hdc, x, y)  # without the Grabber's own switch to per monitor
                    raw.append((c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF))
                user32.ReleaseDC(None, hdc)
            finally:
                user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
            want = [tuple(int(v) for v in pictures[m.number][m.height // 3, m.width // 3]) for m in mons]
            aware[name] = raw == want
        stats["awareness_same_pixel"] = aware
        stats["any_monitor_scaled"] = any(m.dpi != 96 for m in mons)
        ok &= all(aware.values()) or stats["any_monitor_scaled"]  # only scaled monitors can tell them apart

        # 3. the overlay: live loupe, picks, clicks, Esc
        keys = hotkey.Hotkeys()
        ov = Overlay(hotkeys=keys, zoom=8, dim=0.0)
        picks = []
        cancels = []
        ov.picked.connect(picks.append)
        ov.cancelled.connect(lambda: cancels.append(1))
        rng = random.Random(20261124)
        live_ok = pick_ok = 0
        misses = []
        trials = 0
        show_ms = []
        for m in mons:
            for _ in range(100):
                x, y = m.left + rng.randrange(m.width), m.top + rng.randrange(m.height)
                while not ours[m.number][y - m.top, x - m.left]:
                    x, y = m.left + rng.randrange(m.width), m.top + rng.randrange(m.height)
                on_top()
                screens.move_cursor(x, y)
                t0 = time.perf_counter()
                ov.start()
                show_ms.append((time.perf_counter() - t0) * 1000)
                pump(app, 0.03)
                want_rgb = tuple(int(v) for v in pictures[m.number][y - m.top, x - m.left])
                screens.move_cursor(x, y)
                ov.moved()
                cur = ov.current
                if cur and cur[0] == want_rgb and cur[1] and (cur[1].x, cur[1].y, cur[1].monitor, cur[1].mx, cur[1].my) == (
                        x, y, m.number, x - m.left, y - m.top):
                    live_ok += 1
                n = len(picks)
                click(x, y)
                wait_for(app, lambda n=n: len(picks) > n)
                trials += 1
                if len(picks) > n:
                    p = picks[-1]
                    right = (p.rgb, p.x, p.y, p.monitor, p.mx, p.my) == (want_rgb, x, y, m.number, x - m.left, y - m.top)
                    off = tuple(int(v) for v in pictures[m.number][y - m.top, (x - m.left + 1) % m.width])
                    pick_ok += right and p.rgb != off  # the control: the pixel to the right has another colour
                    if not right:
                        misses.append((x, y, p.rgb, want_rgb, g.pixel(x, y), [c.excluded for c in ov.covers],
                                       [c.physical_rect() for c in ov.covers], bool(cur and cur[0] == want_rgb)))
                else:
                    ov.cancel()
                    misses.append((x, y, "no pick"))
        patch_ok = 0
        for m in mons:  # the known colours, through the overlay and a click on each
            for i, rgb in enumerate(PATCHES):
                x0, y0 = patch_at(m, i)
                x, y = m.left + x0 + 7 + i, m.top + y0 + 30 - i
                on_top()
                screens.move_cursor(x, y)
                ov.start()
                pump(app, 0.03)
                n = len(picks)
                click(x, y)
                wait_for(app, lambda n=n: len(picks) > n)
                if len(picks) > n and (picks[-1].rgb, picks[-1].x, picks[-1].y) == (rgb, x, y):
                    patch_ok += 1
                elif ov.active:
                    ov.cancel()
        stats["patches"] = len(PATCHES) * len(mons)
        stats["patches_exact"] = patch_ok
        ok &= patch_ok == len(PATCHES) * len(mons)
        stats.update(trials=trials, live_exact=live_ok, picks_exact=pick_ok, misses=misses[:10],
                     overlay_up_ms_median=float(np.median(show_ms)))
        ok &= live_ok == trials and pick_ok == trials
        clicks_while_up = sum(c.clicks for c in covers)
        stats["clicks_reaching_the_pattern_while_up"] = clicks_while_up
        m0 = mons[0]
        on_top()
        click(m0.left + 300, m0.top + 300)  # the control: with the overlay down, the pattern window gets it
        wait_for(app, lambda: sum(c.clicks for c in covers) > clicks_while_up)
        stats["clicks_reaching_the_pattern_after"] = sum(c.clicks for c in covers) - clicks_while_up
        ok &= clicks_while_up == 0 and stats["clicks_reaching_the_pattern_after"] == 1
        # Esc, pressed while the overlay is up (held as a shortcut: it goes nowhere else)
        ov.start()
        pump(app, 0.05)
        user32.keybd_event(0x1B, 0, 0, 0)
        user32.keybd_event(0x1B, 0, 2, 0)
        stats["esc_cancels"] = wait_for(app, lambda: bool(cancels)) and not ov.active
        ok &= stats["esc_cancels"]

        # 4. darkened by 50%, left out of the grab; the control: not left out
        ov.dim = 0.5
        on_top()
        screens.move_cursor(m0.left + 5, m0.top + 5)
        ov.start()
        pump(app, 0.2)
        flush()
        region = (m0.left + 400, m0.top + 400, 200, 100)
        want = pictures[m0.number][400:500, 400:600]
        stats["dimmed_overlay_left_out"] = bool(np.array_equal(g.grab(*region), want))
        ov.still.stop()
        cover = ov.cover_at(m0.left + 5, m0.top + 5)
        grab.exclude_from_capture(int(cover.winId()), False)
        pump(app, 0.15)
        flush()
        seen = g.grab(*region)
        stats["dimmed_overlay_when_not_left_out_mean_drop"] = float(want.mean() - seen.mean())
        grab.exclude_from_capture(int(cover.winId()), True)
        ov.cancel()
        ok &= stats["dimmed_overlay_left_out"] and stats["dimmed_overlay_when_not_left_out_mean_drop"] > 20
        ov.close()
        keys.close()
        stats["shortcuts_left"] = len(keys)
    finally:
        g.close()
        for c in covers:
            c.close()
        screens.move_cursor(*before)
        pump(app, 0.1)
    print("STATS " + json.dumps(stats))
    print("RESULT " + ("pass" if ok else "fail"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
