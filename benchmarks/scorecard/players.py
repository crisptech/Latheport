"""Players the scorecard measures, behind one small interface.

    python benchmarks/scorecard/players.py check <file>      (start each player on a file, print what it sees)

Each adapter launches on a file and offers: video_rect() (the screen area the picture is drawn in),
seek(seconds), playing(), stats() (None when the player reports none), pids() (its processes,
children included) and close(). Every process an adapter starts runs in its own job object, so
close() and a crash of the measuring script stop exactly those processes and nothing else.

To add a player, subclass Player and add it to ADAPTERS (see the REELPORT placeholder at the end)."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "work"
VLC_EXE = WORK / "vlc" / "vlc-3.0.24" / "vlc.exe"
VLC_CONFIG = WORK / "vlc-config" / "vlcrc"
VIEW = (1280, 720)      # every player draws into a 1280x720 area at the same spot
SPOT = (100, 100)
DETACHED_PROCESS = 0x00000008

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, wintypes.UINT]
kernel32.CreateJobObjectW.restype = wintypes.HANDLE
kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.POINTER(wintypes.DWORD)]
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]


# ---- processes ---------------------------------------------------------------------------------------------------
class _ExtLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD), ("io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class Job:
    """A job object: every process started in it (and their children) ends when the job is closed."""
    def __init__(self):
        self.handle = kernel32.CreateJobObjectW(None, None)
        limits = _ExtLimits(LimitFlags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        kernel32.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))

    def add(self, proc: subprocess.Popen) -> None:
        if not kernel32.AssignProcessToJobObject(self.handle, int(proc._handle)):
            raise OSError(f"could not put pid {proc.pid} in a job ({ctypes.get_last_error()})")

    def pids(self) -> list[int]:
        buf = (ctypes.c_size_t * 257)()   # two DWORD counts share the first slot, then the pids
        if not self.handle or not kernel32.QueryInformationJobObject(self.handle, 3, buf, ctypes.sizeof(buf), None):
            return []
        listed = buf[0] >> 32
        return [buf[1 + i] for i in range(min(listed, 256))]

    def close(self) -> None:
        if self.handle:
            kernel32.TerminateJobObject(self.handle, 1)
            kernel32.CloseHandle(self.handle)
            self.handle = None


def python() -> tuple[str, dict]:
    """The interpreter itself (a venv's python.exe is a launcher that starts it as a child, which would add a
    process to every measurement) and an environment that still finds the venv's packages."""
    import site
    exe = getattr(sys, "_base_executable", sys.executable)
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([*site.getsitepackages(), str(Path(__file__).parent)]))
    return exe, env


def start(cmd: list[str], **kw) -> tuple[subprocess.Popen, Job]:
    job = Job()
    proc = subprocess.Popen(cmd, **kw)
    job.add(proc)
    return proc, job


# ---- windows -----------------------------------------------------------------------------------------------------
def _class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _title(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def windows_of(pids: set[int]) -> list[int]:
    """Visible top-level windows of these processes."""
    found = []

    def cb(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def children_of(hwnd) -> list[int]:
    found = []

    def cb(child, _):
        found.append(child)
        return True
    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return found


def client_rect(hwnd) -> tuple[int, int, int, int]:
    """(x, y, w, h) of a window's client area on the screen."""
    r = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, r.right, r.bottom


def window_rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def place(hwnd, x: int, y: int, w: int | None = None, h: int | None = None) -> None:
    """Moves a window (and sizes it when w, h are given) and keeps it on top."""
    flags = 0x0040 | (0x0001 if w is None else 0)        # SWP_SHOWWINDOW, SWP_NOSIZE
    user32.SetWindowPos(hwnd, wintypes.HWND(-1), x, y, w or 0, h or 0, flags)


# ---- the interface ----------------------------------------------------------------------------------------------
class PlayerError(RuntimeError):
    """The player could not play the file (an error dialog, it quit, or it never got going): a failed sample,
    never a slow one."""


class Player:
    """One running player on one file. The path is made absolute from the project root before launch, since
    players run with another working directory."""
    name = "?"
    version = "?"
    reports_stats = False
    sound_only: bool | str = True     # plays sound-only files, or why not

    def __init__(self, path: Path):
        path = Path(path)
        self.path = path if path.is_absolute() else (ROOT / path).resolve()
        self.proc: subprocess.Popen | None = None
        self.job: Job | None = None

    def video_rect(self, timeout: float = 10.0, fit: bool = True) -> tuple[int, int, int, int] | None:
        """Screen rectangle the picture is drawn in, once the player has one (None on timeout; PlayerError when the
        player failed). fit: size it to VIEW at SPOT first, where the player allows that."""
        raise NotImplementedError

    def seek(self, seconds: float) -> None:
        raise NotImplementedError

    def playing(self) -> bool | None:
        raise NotImplementedError

    def wait_playing(self, timeout: float = 10.0) -> float:
        """perf_counter time the player first reports playing; PlayerError on a failure or timeout."""
        raise NotImplementedError

    def stats(self) -> dict | None:
        """{'displayed': n, 'lost': n, ...} counted from the start, or None if the player reports none."""
        return None

    def pids(self) -> list[int]:
        return self.job.pids() if self.job else []

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close(self) -> None:
        if self.job:
            self.job.close()
            self.job = None
        if self.proc:
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                pass


# ---- VLC ---------------------------------------------------------------------------------------------------------
def vlc_version() -> str:
    out = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-Item '{VLC_EXE}').VersionInfo.ProductVersion"],
                         capture_output=True, text=True, check=False).stdout.strip()
    return ".".join(out.replace(",", ".").split(".")[:3]) or "3.0.24"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def vlc_args(port: int) -> list[str]:
    """VLC's own settings stay in work/: no settings file is read or written (--ignore-config), the Qt settings and
    caches go to the portable folder next to vlc.exe, and nothing asks a first-run question."""
    return ["--ignore-config", f"--config={VLC_CONFIG}", "--no-qt-privacy-ask", "--no-qt-updates-notif",
            "--no-one-instance", "--no-one-instance-when-started-from-file", "--no-qt-recentplay",
            "--qt-continue=0", "--no-media-library", "--no-metadata-network-access", "--no-auto-preparse",
            "--no-qt-video-autoresize", "--no-qt-system-tray", "--qt-notification=0", "--no-video-title-show",
            "--no-osd", "--no-snapshot-preview", "--no-loop", "--no-repeat", "--gain=0",
            "--extraintf=rc", f"--rc-host=127.0.0.1:{port}", "--rc-quiet"]


class VLC(Player):
    """VLC 3 as a user starts it (Qt interface, default decoding and output), driven over its rc interface on a
    localhost port. Plays silently (--gain=0, so the system volume is left alone)."""
    name = "vlc"
    version = "3.0.24"
    reports_stats = True

    def __init__(self, path: Path, extra: list[str] | None = None):
        super().__init__(path)
        self.port = free_port()
        cmd = [str(VLC_EXE), *vlc_args(self.port), *(extra or []), str(self.path)]
        self.proc, self.job = start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, cwd=str(WORK))
        self.sock: socket.socket | None = None
        self.main = self.fitted = None
        self._lock = threading.Lock()

    def _connect(self, timeout: float = 10.0) -> bool:
        end = time.perf_counter() + timeout
        while self.sock is None and time.perf_counter() < end and self.alive():
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
                self.sock.settimeout(2.0)
                self._drain(0.05)
            except OSError:
                time.sleep(0.005)
        return self.sock is not None

    def _drain(self, quiet: float) -> str:
        """Reads until the rc interface has been quiet for `quiet` seconds."""
        out = b""
        self.sock.settimeout(quiet)
        try:
            while True:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                out += chunk
        except OSError:
            pass
        self.sock.settimeout(2.0)
        return out.decode("utf-8", "replace")

    def command(self, text: str, until: str | None = None, timeout: float = 2.0) -> str:
        """Sends one rc command; returns its reply (read until `until` appears, or until quiet)."""
        with self._lock:
            if not self._connect():
                return ""
            self.sock.sendall(text.encode() + b"\n")
            if until is None:
                return self._drain(0.05)
            out, end = "", time.perf_counter() + timeout
            while until not in out and time.perf_counter() < end:
                out += self._drain(0.02)
            return out

    def error_dialog(self) -> str | None:
        """Title of VLC's error window if it shows one (it opens 'Errors' when it cannot open the file)."""
        for top in windows_of({self.proc.pid}):
            if _title(top) in ("Errors", "Error", "Erreurs"):
                return _title(top)
        return None

    def check(self) -> None:
        """Raises PlayerError when VLC is showing an error or has quit."""
        if not self.alive():
            raise PlayerError(f"VLC quit (exit code {self.proc.returncode}) on {self.path.name}")
        if self.error_dialog():
            raise PlayerError(f"VLC shows its error dialog on {self.path.name}")

    def wait_playing(self, timeout: float = 10.0) -> float:
        """perf_counter time VLC first reports playing; raises PlayerError on an error or timeout."""
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            if self.playing():
                return time.perf_counter()
            time.sleep(0.005)
        raise PlayerError(f"VLC never reached the playing state on {self.path.name} in {timeout:.0f} s")

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        """fit=False leaves the window at VLC's own size (a launch timing must not wait for a resize)."""
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            for top in windows_of({self.proc.pid}):
                for child in children_of(top):
                    if _class(child).startswith("VLC video output") and user32.IsWindowVisible(child):
                        _, _, w, h = client_rect(child)
                        if w >= 64 and h >= 64:
                            if fit:
                                self._fit(top, child)
                            elif self.main != top:
                                self.main = top
                                user32.SetWindowPos(top, wintypes.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
                            return client_rect(child)
            time.sleep(0.002)
        return None

    def _fit(self, top, child) -> None:
        """Sizes the main window so the video area is VIEW, with the video area's corner at SPOT."""
        if self.fitted == top:
            return
        self.fitted = self.main = top
        for _ in range(3):
            wx, wy, ww, wh = window_rect(top)
            cx, cy, cw, ch = client_rect(child)
            if (cw, ch) == VIEW and (cx, cy) == SPOT:
                return
            place(top, SPOT[0] - (cx - wx), SPOT[1] - (cy - wy), ww + VIEW[0] - cw, wh + VIEW[1] - ch)
            time.sleep(0.05)

    def seek(self, seconds: float) -> None:
        self.command(f"seek {round(seconds)}")

    def playing(self) -> bool | None:
        reply = self.command("is_playing")
        answers = [line.strip() for line in reply.splitlines() if line.strip() in ("0", "1")]
        return answers[-1] == "1" if answers else None

    def stats(self) -> dict | None:
        reply = self.command("stats", until="end of statistical info")
        out = {}
        for line in reply.splitlines():
            if ":" not in line:
                continue
            key, _, value = line.strip("| ").partition(":")
            value = value.strip().split(" ")[0]
            try:
                out[key.strip()] = float(value) if "." in value else int(value)
            except ValueError:
                continue
        if "frames displayed" not in out:
            return None
        return {"displayed": out.get("frames displayed"), "lost": out.get("frames lost"),
                "decoded": out.get("video decoded"), "audio_lost": out.get("buffers lost"), "raw": out}

    def close(self) -> None:
        if self.sock is not None and self.alive():
            try:
                self.sock.sendall(b"quit\n")
                self.proc.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        super().close()


# ---- puretech-player ---------------------------------------------------------------------------------------------
PTP_TITLE = "SCORECARD-PURETECH-PLAYER"


def ptp_version() -> str:
    try:
        import puretech_player
        return puretech_player.__version__
    except ImportError:
        return "?"


class PureTech(Player):
    """puretech-player in a minimal Tk window (the runner at the end of this file), FFmpeg decoder processes over
    pipes, driven over stdin. Plays silently (volume 0)."""
    name = "puretech-player"
    version = ptp_version()
    reports_stats = True
    sound_only = ("puretech-player 0.1.3 plays recordings with video: on sound-mp3.mp3 it opened a decoder but "
                  "never reported playing in 10 s (checked by hand), so sound-only files are not measured")

    def __init__(self, path: Path):
        super().__init__(path)
        (WORK / "logs").mkdir(parents=True, exist_ok=True)
        self.log = open(WORK / "logs" / "puretech-runner.log", "a", encoding="utf-8")  # noqa: SIM115 (closed in close)
        exe, env = python()
        self.proc, self.job = start([exe, os.path.abspath(__file__), "--runner", str(self.path)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, env=env,
                                    text=True, bufsize=1, creationflags=DETACHED_PROCESS, cwd=str(WORK))
        self.lines: list[tuple[float, str]] = []
        self._cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            with self._cond:
                self.lines.append((time.perf_counter(), line.strip()))
                self._cond.notify_all()

    def expect(self, prefix: str, timeout: float = 5.0) -> tuple[float, str] | None:
        """The first line starting with prefix (removed), with the time it arrived."""
        with self._cond:
            def find():
                return next((i for i, (_, s) in enumerate(self.lines) if s.startswith(prefix)), None)
            if not self._cond.wait_for(lambda: find() is not None or not self.alive(), timeout):
                return None
            i = find()
            return self.lines.pop(i) if i is not None else None

    def send(self, text: str) -> None:
        try:
            self.proc.stdin.write(text + "\n")
            self.proc.stdin.flush()
        except OSError:
            pass

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            for hwnd in windows_of(set(self.pids())):
                if _title(hwnd) == PTP_TITLE:
                    x, y, w, h = client_rect(hwnd)
                    if w >= 64 and h >= 64:
                        return x, y, w, h
            time.sleep(0.002)
        return None

    def check(self) -> None:
        if not self.alive():
            raise PlayerError(f"puretech-player quit (exit code {self.proc.returncode}) on {self.path.name}")
        with self._cond:
            if any(s == "STATE error" for _, s in self.lines):
                raise PlayerError(f"puretech-player reports an error on {self.path.name}")

    def wait_playing(self, timeout: float = 10.0) -> float:
        """perf_counter time the engine reported playing; raises PlayerError on an exit or timeout."""
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            line = self.expect("STATE ", max(0.0, end - time.perf_counter()))
            if line is None:
                break
            if line[1] == "STATE playing":
                return line[0]
            if line[1] == "STATE error":
                raise PlayerError(f"puretech-player reports an error on {self.path.name}")
        self.check()
        raise PlayerError(f"puretech-player never reached the playing state on {self.path.name}")

    def seek(self, seconds: float) -> None:
        self.send(f"seek {seconds:.3f}")

    def playing(self) -> bool | None:
        self.send("playing")
        line = self.expect("PLAYING ", 3)
        return line[1].split()[1] == "1" if line else None

    def stats(self) -> dict | None:
        self.send("stats")
        line = self.expect("STATS ", 5)
        if not line:
            return None
        raw = json.loads(line[1][6:])
        return {"displayed": raw.get("shown"), "lost": raw.get("dropped"), "raw": raw}

    def close(self) -> None:
        if self.alive():
            self.send("quit")
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                pass
        super().close()
        self.log.close()


def runner(path: str) -> None:
    """The puretech-player side: a Tk window of VIEW size at SPOT, playing `path`, commands on stdin."""
    import tkinter as tk
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    import puretech_player
    from puretech_player import Player as Engine
    from puretech_player import VideoView
    puretech_player.warm_up()            # what an app does at start-up
    root = tk.Tk()
    root.title(PTP_TITLE)
    root.geometry(f"+{SPOT[0]}+{SPOT[1]}")
    root.attributes("-topmost", True)
    view = VideoView(root, width=VIEW[0], height=VIEW[1], bg="black")
    view.pack()
    root.update()
    x, y = (int(v) for v in root.geometry().replace("-", "+-").split("+")[1:3])
    root.geometry(f"+{x + SPOT[0] - view.winfo_rootx()}+{y + SPOT[1] - view.winfo_rooty()}")   # video corner at SPOT
    root.update()
    engine = Engine(path, view=view, volume=0.0)

    def on_state(state, info):
        print("STATE", state, flush=True)
    engine.on_state = on_state
    engine.play()

    def commands():
        for line in sys.stdin:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "seek":
                engine.seek(engine.source.start + float(parts[1]))
            elif parts[0] == "playing":
                print("PLAYING", int(bool(engine.playing)), flush=True)
            elif parts[0] == "stats":
                stats = dict(engine.stats)
                if engine._audio:
                    stats["audio_underruns"] = getattr(engine._audio, "underruns", None)
                print("STATS " + json.dumps(stats), flush=True)
            elif parts[0] == "quit":
                break
        root.after(0, root.destroy)
    threading.Thread(target=commands, daemon=True).start()
    root.mainloop()
    engine.close()


# ---- reelport (M1 start-up spike) -----------------------------------------------------------------------------------
SPIKE = WORK / "spike"
RP_CLASS = "reelport-video"
kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(ctypes.c_uint64)] * 4
kernel32.GetSystemTimePreciseAsFileTime.argtypes = [ctypes.POINTER(ctypes.c_uint64)]


def filetime_now() -> int:
    t = ctypes.c_uint64()
    kernel32.GetSystemTimePreciseAsFileTime(ctypes.byref(t))
    return t.value


class Reelport(Player):
    """The M1 start-up spike: reelport.dll opens the window and shows the first frame (read from a raw file next
    to the video: no demuxing, no decoding yet) on its own threads. The host starts it first thing. Writes a
    start-up trace (ms since process creation) to self.trace_path. Does not play: seek, playing and stats are
    not offered."""
    name = "reelport"
    version = "0.0.1 (M1 spike)"
    sound_only = "the spike shows a first frame only"
    exe: Path = Path()

    def __init__(self, path: Path, flags: int = 0, raw: Path | None = None, extra: list[str] | None = None):
        super().__init__(path)
        logs = WORK / "logs" / "m1"
        logs.mkdir(parents=True, exist_ok=True)
        self.trace_path = logs / f"trace-{os.getpid()}-{time.perf_counter_ns()}.txt"
        env = dict(os.environ, REELPORT_TRACE=str(self.trace_path))
        cmd = [str(self.exe), "--flags", str(flags), *(["--raw", str(raw)] if raw else []), *(extra or []),
               str(self.path)]
        self.proc, self.job = start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, env=env, cwd=str(WORK))
        self.hwnd = None

    def created(self) -> int | None:
        """FILETIME the process was created (the trace's zero)."""
        c, e, k, u = (ctypes.c_uint64() for _ in range(4))
        if not self.proc or not kernel32.GetProcessTimes(int(self.proc._handle), *(ctypes.byref(v) for v in (c, e, k, u))):
            return None
        return c.value

    def trace(self) -> list[tuple[float, str]]:
        try:
            text = self.trace_path.read_text("utf-8")
        except OSError:
            return []
        out = []
        for line in text.splitlines():
            ms, _, name = line.partition(" ")
            if not line.startswith("#"):
                try:
                    out.append((float(ms), name))
                except ValueError:
                    continue
        return out

    def moment(self, name: str) -> float | None:
        return next((ms for ms, n in self.trace() if n == name), None)

    def wait_moment(self, name: str, timeout: float = 10.0) -> float | None:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            ms = self.moment(name)
            if ms is not None:
                return ms
            if not self.alive():
                return self.moment(name)
            time.sleep(0.01)
        return None

    def check(self) -> None:
        if not self.alive():
            raise PlayerError(f"{self.name} quit (exit code {self.proc.returncode}) on {self.path.name}")
        failed = [n for _, n in self.trace() if "failed" in n]
        if failed:
            raise PlayerError(f"{self.name}: {failed[0]} on {self.path.name}")

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            for hwnd in windows_of(set(self.pids())):
                if _class(hwnd) == RP_CLASS:
                    x, y, w, h = client_rect(hwnd)
                    if w >= 64 and h >= 64:
                        self.hwnd = hwnd
                        if fit and (w, h) != VIEW:
                            wx, wy, ww, wh = window_rect(hwnd)
                            place(hwnd, SPOT[0] - (x - wx), SPOT[1] - (y - wy), ww + VIEW[0] - w, wh + VIEW[1] - h)
                            time.sleep(0.05)
                        return client_rect(hwnd)
            time.sleep(0.002)
        return None

    def wait_playing(self, timeout: float = 10.0) -> float:
        raise PlayerError("the spike does not play")

    def seek(self, seconds: float) -> None:
        raise PlayerError("the spike does not seek")

    def playing(self) -> bool | None:
        return None


class ReelportPy(Reelport):
    """Host A: a one-folder windowed PyInstaller app with PySide6 bundled. Its first lines load reelport.dll
    with ctypes and call rp_quickstart; then it imports PySide6, makes the QApplication and lays a translucent
    Qt bar (the controls stand-in) over the bottom of the video window."""
    name = "reelport-a"
    exe = SPIKE / "hostA" / "hostA.exe"


class ReelportNative(Reelport):
    """Host B: a small native exe that calls rp_quickstart first thing (no Python): the floor for a native
    launcher."""
    name = "reelport-b"
    exe = SPIKE / "hostB" / "reelport-host.exe"


class ReelportPlayer(ReelportPy):
    """reelport M2 in host A (PyInstaller + PySide6, the DLL called on its first line): H.264 in MP4 decoded on
    the graphics card (D3D11VA), pictures sampled in place by the renderer, shown on vsync against the sound
    device's clock. Since M6 stage 4 it decodes and plays sound itself (WAV, FLAC, Vorbis; sound files play
    without the render thread, which m6sound.py measures through the loopback capture). Driven through the C
    interface over host A's --control port (seek, stats, position)."""
    name = "reelport"
    version = "0.0.1 (M2 zero-copy)"
    reports_stats = True
    sound_only = "reelport plays WAV, FLAC and Ogg sound files (m6sound.py); the corpus' MP3 is not decoded"
    default_flags = 0

    def __init__(self, path: Path, flags: int | None = None, extra: list[str] | None = None):
        self.port = free_port()
        self.sock: socket.socket | None = None
        self.reader = None
        self._lock = threading.Lock()
        super().__init__(path, flags=self.default_flags if flags is None else flags,
                         extra=["--control", str(self.port), *(extra or [])])

    def _connect(self, timeout: float = 10.0) -> bool:
        end = time.perf_counter() + timeout
        while self.sock is None and time.perf_counter() < end and self.alive():
            try:
                self.sock = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
                self.sock.settimeout(5.0)
                self.reader = self.sock.makefile("r", encoding="utf-8", newline="\n")
            except OSError:
                time.sleep(0.005)
        return self.sock is not None

    def command(self, text: str) -> str:
        """One line to host A, one line back ('' when the host is gone)."""
        with self._lock:
            if not self._connect():
                return ""
            try:
                self.sock.sendall(text.encode() + b"\n")
                return self.reader.readline().strip()
            except OSError:
                return ""

    def seek(self, seconds: float) -> None:
        self.command(f"seek {seconds:.3f}")

    def position(self) -> float | None:
        reply = self.command("position")
        return float(reply.split()[1]) if reply.startswith("POSITION ") else None

    def raw_stats(self) -> dict | None:
        reply = self.command("stats")
        return json.loads(reply[6:]) if reply.startswith("STATS ") else None

    def stats(self) -> dict | None:
        raw = self.raw_stats()
        if raw is None:
            return None
        return {"displayed": raw["shown"], "lost": raw["dropped"], "late": raw["late"], "raw": raw}

    def playing(self) -> bool | None:
        raw = self.raw_stats()
        return None if raw is None else not raw["paused"]

    def wait_playing(self, timeout: float = 10.0) -> float:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            if self.moment("first present returned") is not None:
                return time.perf_counter()
            time.sleep(0.005)
        raise PlayerError(f"reelport never showed a picture on {self.path.name} in {timeout:.0f} s")

    def close(self) -> None:
        if self.sock is not None and self.alive():
            try:
                self.command("quit")
                self.proc.wait(3)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if self.sock is not None:
            self.sock.close()
            self.sock = None
        super().close()


class ReelportIntel(ReelportPlayer):
    """reelport M2 as above, decoding and drawing on the Intel graphics adapter (rp_quickstart flag 1024)."""
    name = "reelport-intel"
    default_flags = 1024


class ReelportSoftware(ReelportPlayer):
    """reelport as above with its own software H.264 decoder (rp_quickstart flag 2048): decoding on the
    processor, each picture shown copied to a texture for the same renderer."""
    name = "reelport-sw"
    default_flags = 2048


class VLCSoftware(VLC):
    """VLC 3 as above with hardware decoding off (--avcodec-hw=none): FFmpeg's software decoder in VLC."""
    name = "vlc-sw"

    def __init__(self, path: Path, extra: list[str] | None = None):
        super().__init__(path, ["--avcodec-hw=none", *(extra or [])])


# ---- the list ------------------------------------------------------------------------------------------------------
# REELPORT: the in-house player's adapters. M1 (start-up spike): reelport-a and reelport-b show a first frame
# only (m1.py). M2 (zero-copy playback): reelport plays H.264 in MP4 in host A (m2.py).
# M3 (software H.264): reelport-sw is the same player with its own decoder on the processor (m3.py).
ADAPTERS: dict[str, type[Player]] = {"vlc": VLC, "vlc-sw": VLCSoftware, "puretech-player": PureTech,
                                     "reelport": ReelportPlayer, "reelport-intel": ReelportIntel,
                                     "reelport-sw": ReelportSoftware,
                                     "reelport-a": ReelportPy, "reelport-b": ReelportNative}


def check(path: Path) -> None:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    for name, cls in ADAPTERS.items():
        t0 = time.perf_counter()
        p = cls(path)
        try:
            rect = p.video_rect()
            print(f"{name} {cls.version}: video area {rect} after {time.perf_counter() - t0:.2f} s")
            time.sleep(2)
            print(f"  playing={p.playing()} pids={p.pids()}")
            for top in windows_of(set(p.pids())):
                print(f"  window {_class(top)!r} {_title(top)!r} {window_rect(top)}")
                for child in children_of(top):
                    print(f"    child {_class(child)!r} {client_rect(child)} visible={bool(user32.IsWindowVisible(child))}")
            try:
                p.seek(30)
            except PlayerError as e:
                print(f"  seek: {e}")
            time.sleep(1)
            print(f"  stats={p.stats()}")
        finally:
            p.close()


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--runner":
        runner(sys.argv[2])
    elif len(sys.argv) > 2 and sys.argv[1] == "check":
        check(Path(sys.argv[2]))
    else:
        print(__doc__)
