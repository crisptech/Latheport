"""M8 scorecard: the notification-area icon of the built Latheport, the old Qt one (a build of 5bc579a) against the
new puretech-tray one (a build of this tree), taking turns run by run (old, new, then new, old, ...).

    python m8tray.py OLD_EXE NEW_EXE [--runs 5] [--idle 60] [--menus 5] [--out FILE]

Each run starts the exe with the same settings (written to HKCU\\Software\\Latheport\\Latheport before it starts: one
watched temp folder, "keep watching from the notification area" on, the update check off so no network call lands
in the idle window), and measures from outside the process. Those settings are the real ones, and a built app that
starts also points the right-click menu at itself: export HKCU\\Software\\Latheport and HKCU\\Software\\Classes before a
run and put them back after.

  launch -> icon        Popen to the moment Shell_NotifyIconGetRect finds the icon (hwnd + id of the tray window)
  close -> icon         WM_CLOSE to the main window -> icon there (the old one adds it only then; the new one has
                        it from the start, so it reads 0)
  idle CPU, memory      60 s with the window hidden and the icon there: CPU time used (GetProcessTimes, all the
                        process tree), private bytes and working set sampled each second (medians)
  menu open             the shell's own message for a right-click posted to the tray window -> a popup menu of the
                        process visible (EnumWindows / FindWindowEx), median of --menus opens; each is closed with Esc
  quit                  the menu's last item (Up, Enter): the process ends

A third variant, "new --tray", starts the new exe as Start with Windows does (no window) and measures launch -> icon,
idle and menu the same way.

Controls (each must fail as it should, else that row is "not tested"): GetRect on a wrong icon id fails; GetRect
after the process quit fails; the popup detector sees no popup before the message is posted; the CPU meter reads
more than 0.5 s for a busy-loop child of 1 s (and under 0.1 s for an idle one).

The Qt icon's callback message is not documented: it is found once by posting candidates (WM_USER and WM_APP
ranges) with WM_CONTEXTMENU and WM_RBUTTONUP until its menu opens, and reported."""
import argparse
import ctypes
import json
import statistics
import subprocess
import sys
import tempfile
import time
import winreg
from ctypes import wintypes
from pathlib import Path

ctypes.windll.shcore.SetProcessDpiAwareness(2)
u = ctypes.WinDLL("user32", use_last_error=True)
k = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi")
shell32 = ctypes.WinDLL("shell32")
u.FindWindowExW.restype = wintypes.HWND
u.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u.IsWindowVisible.argtypes = [wintypes.HWND]
u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
u.GetWindowLongW.restype = ctypes.c_long
k.OpenProcess.restype = wintypes.HANDLE
k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4

SETTINGS = r"Software\Latheport\Latheport"
WM_CLOSE, WM_KEYDOWN, WM_KEYUP, WM_CONTEXTMENU, WM_RBUTTONUP = 0x0010, 0x0100, 0x0101, 0x007B, 0x0205
WM_USER, WM_APP = 0x0400, 0x8000
VK_ESCAPE, VK_UP, VK_RETURN = 0x1B, 0x26, 0x0D
WS_POPUP = 0x80000000


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
                ("guidItem", ctypes.c_byte * 16)]


class PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t), ("PrivateUsage", ctypes.c_size_t)]


shell32.Shell_NotifyIconGetRect.argtypes = [ctypes.POINTER(NOTIFYICONIDENTIFIER), ctypes.POINTER(wintypes.RECT)]
shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long


def icon_there(hwnd, uid) -> bool:
    ident = NOTIFYICONIDENTIFIER(ctypes.sizeof(NOTIFYICONIDENTIFIER), hwnd, uid)
    r = wintypes.RECT()
    return shell32.Shell_NotifyIconGetRect(ctypes.byref(ident), ctypes.byref(r)) == 0


def windows_of(pids: set[int]):
    """Every top-level window (hidden ones too) of these processes: FindWindowEx walks them all."""
    h = None
    out = []
    while True:
        h = u.FindWindowExW(None, h, None, None)
        if not h:
            return out
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            out.append(h)


def cls(h) -> str:
    b = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, b, 256)
    return b.value


def title(h) -> str:
    b = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(h, b, 256)
    return b.value


def tree(pid: int) -> set[int]:
    """pid and its children (the built app is one process; this would also count a launcher's child)."""
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={pid}').ProcessId"],
                         capture_output=True, text=True, check=False).stdout.split()
    return {pid} | {int(x) for x in out if x.isdigit()}


def cpu_s(pids) -> float:
    total = 0.0
    for pid in pids:
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            continue
        c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
        if k.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
            total += ((kt.dwHighDateTime << 32 | kt.dwLowDateTime) + (ut.dwHighDateTime << 32 | ut.dwLowDateTime)) / 1e7
        k.CloseHandle(h)
    return total


def memory(pids) -> tuple[int, int]:
    priv = ws = 0
    for pid in pids:
        h = k.OpenProcess(0x1000 | 0x0010, False, pid)
        if not h:
            continue
        m = PMC()
        m.cb = ctypes.sizeof(PMC)
        if psapi.GetProcessMemoryInfo(h, ctypes.byref(m), m.cb):
            priv += m.PrivateUsage
            ws += m.WorkingSetSize
        k.CloseHandle(h)
    return priv, ws


def write_settings(folder: Path) -> None:
    """QSettings keeps "group/name" as subkey group, value name."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SETTINGS + r"\watch") as key:
        winreg.SetValueEx(key, "list", 0, winreg.REG_SZ, json.dumps([{"folder": str(folder), "target": "pdf"}]))
        winreg.SetValueEx(key, "tray", 0, winreg.REG_SZ, "true")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SETTINGS + r"\update") as key:
        winreg.SetValueEx(key, "check", 0, winreg.REG_SZ, "false")
    for sub, name in (("tray", "keep"),):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SETTINGS + "\\" + sub, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except OSError:
            pass


def wait(cond, timeout: float, step: float = 0.002):
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        got = cond()
        if got:
            return got
        time.sleep(step)
    return None


class Run:
    def __init__(self, exe: str, kind: str, args=()):
        self.exe, self.kind, self.args = exe, kind, list(args)
        self.r: dict = {"variant": kind + (" " + " ".join(args) if args else "")}

    def main_window(self):
        for h in windows_of({self.pid}):
            if u.IsWindowVisible(h) and title(h) == "Latheport" and cls(h).endswith("QWindowIcon"):
                return h
        return None

    def tray_icon(self):
        """(hwnd, id) of the process's notification icon, once the shell has it."""
        for h in windows_of({self.pid}):
            for uid in ((1,) if cls(h).startswith("PureTechTray") else range(4)):
                if icon_there(h, uid):
                    return h, uid
        return None

    def popups(self):
        return [h for h in windows_of({self.pid}) if u.IsWindowVisible(h) and h != self.window
                and (cls(h) == "#32768" or u.GetWindowLongW(h, -16) & WS_POPUP)]

    def start(self):
        self.t0 = time.perf_counter()
        self.proc = subprocess.Popen([self.exe, *self.args])
        self.pid = self.proc.pid
        self.window = None
        self.icon = None

    def callback(self):
        """(message, lParam) a right-click on the icon sends, for this process's tray window."""
        if self.kind == "new":
            return WM_APP + 1, WM_CONTEXTMENU | (self.icon[1] << 16)
        return QT_CALLBACK["msg"], QT_CALLBACK["lparam"]

    def open_menu(self):
        assert not self.popups(), "a popup was already there"
        msg, lp = self.callback()
        x, y = 1700, 1000
        t = time.perf_counter()
        u.PostMessageW(self.icon[0], msg, (y << 16) | x, lp)
        got = wait(self.popups, 3, 0.0005)
        return (time.perf_counter() - t) * 1000 if got else None, got

    def close_menu(self, popups):
        for h in popups:
            u.PostMessageW(h, WM_KEYDOWN, VK_ESCAPE, 0)
            u.PostMessageW(h, WM_KEYUP, VK_ESCAPE, 0)
        return wait(lambda: not self.popups(), 3, 0.005) is not None


QT_CALLBACK: dict = {}


def find_qt_callback(run: Run) -> dict:
    """Post candidates to the Qt tray window until one opens its menu (see the module's note)."""
    hwnd = run.icon[0]
    for base, n in ((WM_USER, 0x200), (WM_APP, 0x200)):
        for off in range(n):
            for lp in (WM_CONTEXTMENU | (run.icon[1] << 16), WM_RBUTTONUP):
                u.PostMessageW(hwnd, base + off, (1000 << 16) | 1700, lp)
                got = wait(run.popups, 0.03, 0.002)
                if got:
                    run.close_menu(got)
                    return {"msg": base + off, "lparam": lp, "found": f"0x{base + off:04X}, lParam 0x{lp:08X}"}
    return {}


def measure(run: Run, idle_s: float, menus: int, folder: Path) -> dict:
    r = run.r
    write_settings(folder)
    run.start()
    w = wait(run.main_window, 30) if run.args != ["--tray"] else None
    r["launch_to_window_ms"] = round((time.perf_counter() - run.t0) * 1000, 1) if w else None
    run.window = w
    if run.kind == "new":
        run.icon = wait(run.tray_icon, 30)
        r["launch_to_icon_ms"] = round((time.perf_counter() - run.t0) * 1000, 1) if run.icon else None
    if w:
        t = time.perf_counter()
        u.PostMessageW(w, WM_CLOSE, 0, 0)
        if run.kind == "old":
            run.icon = wait(run.tray_icon, 30)
            r["launch_to_icon_ms"] = round((time.perf_counter() - run.t0) * 1000, 1) if run.icon else None
            r["close_to_icon_ms"] = round((time.perf_counter() - t) * 1000, 1) if run.icon else None
        else:
            r["close_to_icon_ms"] = 0.0
        r["window_hidden"] = wait(lambda: not u.IsWindowVisible(w), 10) is not None
    if not run.icon:
        r["error"] = "no icon"
        return r
    r["control_wrong_id_fails"] = not icon_there(run.icon[0], run.icon[1] + 7)
    if run.kind == "old" and not QT_CALLBACK:
        QT_CALLBACK.update(find_qt_callback(run))
        r["qt_callback"] = QT_CALLBACK.get("found")
    time.sleep(3)  # settle after start (the converters load 150 ms after an empty window opens)
    pids = tree(run.pid)
    c0, t0 = cpu_s(pids), time.perf_counter()
    privs, wss = [], []
    end = t0 + idle_s
    while time.perf_counter() < end:
        p, s = memory(pids)
        privs.append(p)
        wss.append(s)
        time.sleep(1.0)
    used, span = cpu_s(pids) - c0, time.perf_counter() - t0
    r["idle_s"] = round(span, 1)
    r["idle_cpu_ms"] = round(used * 1000, 1)
    r["idle_cpu_pct_of_core"] = round(100 * used / span, 3)
    r["private_mb_median"] = round(statistics.median(privs) / 2**20, 2)
    r["working_set_mb_median"] = round(statistics.median(wss) / 2**20, 2)
    r["processes"] = len(pids)
    r["control_no_popup_before"] = not run.popups()
    times = []
    for _ in range(menus):
        ms, got = run.open_menu()
        if ms is None:
            break
        times.append(ms)
        time.sleep(0.25)
        if not run.close_menu(got):
            r["menu_close_failed"] = True
            break
        time.sleep(0.25)
    r["menu_open_ms"] = [round(x, 2) for x in times]
    r["menu_open_ms_median"] = round(statistics.median(times), 2) if times else None
    # quit through the menu: its last item
    ms, got = run.open_menu()
    if got:
        time.sleep(0.2)
        for vk in (VK_UP, VK_RETURN):
            u.PostMessageW(got[0], WM_KEYDOWN, vk, 0)
            u.PostMessageW(got[0], WM_KEYUP, vk, 0)
            time.sleep(0.15)
    try:
        r["exit_code"] = run.proc.wait(15)
        r["quit_by_menu"] = True
    except subprocess.TimeoutExpired:
        r["quit_by_menu"] = False
        run.proc.kill()  # this run's own process (its exact PID)
        run.proc.wait(10)
    r["control_icon_gone_after_quit"] = not icon_there(*run.icon)
    return r


def cpu_controls() -> dict:
    py = getattr(sys, "_base_executable", sys.executable)  # a venv's python.exe is a launcher: its child does the work
    busy = subprocess.Popen([py, "-c", "import time\nt=time.perf_counter()\nwhile time.perf_counter()-t<1: pass\ntime.sleep(1)"])
    calm = subprocess.Popen([py, "-c", "import time; time.sleep(2)"])
    time.sleep(0.2)
    b0, c0 = cpu_s({busy.pid}), cpu_s({calm.pid})
    time.sleep(1.6)
    b, c = cpu_s({busy.pid}) - b0, cpu_s({calm.pid}) - c0
    busy.wait()
    calm.wait()
    return {"busy_child_cpu_s": round(b, 3), "idle_child_cpu_s": round(c, 3), "pass": b > 0.5 and c < 0.1}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--idle", type=float, default=60)
    ap.add_argument("--menus", type=int, default=5)
    ap.add_argument("--out", default=str(Path(__file__).with_name("results") / "m8-tray.json"))
    a = ap.parse_args()
    a.old, a.new = str(Path(a.old).resolve()), str(Path(a.new).resolve())
    folder = Path(tempfile.mkdtemp(prefix="m8-watched-"))
    # no paths in the results (they'd hold the user's name): the builds are named by what they were built from
    results = {"setup": {"old": "the old build (Qt icon)", "new": "the new build (puretech-tray)", "runs": a.runs,
                         "idle_s": a.idle, "menus": a.menus, "watched": "a temp folder",
                         "date": time.strftime("%Y-%m-%d %H:%M")},
               "cpu_controls": cpu_controls(), "runs": []}
    print(json.dumps(results["cpu_controls"]), flush=True)
    for i in range(a.runs):
        order = [("old", a.old, ()), ("new", a.new, ()), ("new", a.new, ("--tray",))]
        if i % 2:
            order.reverse()
        for kind, exe, args in order:
            r = measure(Run(exe, kind, args), a.idle, a.menus, folder)
            r["round"] = i
            results["runs"].append(r)
            print(json.dumps(r), flush=True)
            Path(a.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
            time.sleep(2)
    summary = {}
    for v in sorted({r["variant"] for r in results["runs"]}):
        rows = [r for r in results["runs"] if r["variant"] == v]
        s = {}
        for key in ("launch_to_window_ms", "launch_to_icon_ms", "close_to_icon_ms", "idle_cpu_ms",
                    "idle_cpu_pct_of_core", "private_mb_median", "working_set_mb_median", "menu_open_ms_median"):
            vals = [r[key] for r in rows if r.get(key) is not None]
            s[key] = round(statistics.median(vals), 2) if vals else None
        s["n"] = len(rows)
        s["controls_pass"] = all(r.get("control_wrong_id_fails") and r.get("control_icon_gone_after_quit")
                                 and r.get("control_no_popup_before") for r in rows)
        s["quit_by_menu"] = sum(1 for r in rows if r.get("quit_by_menu"))
        summary[v] = s
    results["summary"] = summary
    Path(a.out).write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1), flush=True)
    for f in folder.iterdir():
        f.unlink()
    folder.rmdir()


if __name__ == "__main__":
    main()
