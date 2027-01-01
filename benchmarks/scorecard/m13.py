"""M13: network streams against VLC 3.0.24. Stage 13a/13b: web files. Every file of the HTTP set (work/m13/make13.py,
%TEMP%/m13/http) is served by work/m13/netserve.py on 127.0.0.1 (a free port, inside this process) and opened by
each player as http://127.0.0.1:PORT/NAME:

  first      launch to a picture in the video area (measure.first_frame_once), one untimed launch each, then --runs
             launches taking turns
  steady     CPU (cycles, % of one core) and private memory of the player's process tree over --seconds from 3 s in,
             shown and dropped (as m12.py; sound files too, from "playing")
  seek       m12.py's seek part (exact seeks asked while playing, read off the screen, named against FFmpeg's own
             decode of the local file; its idle and wrong-reference controls)
  stalls     the server throttled to 2x and to 1.2x the file's bit rate (per connection): the picture rectangle is
             captured every ~12 ms and each capture named against FFmpeg's decode (m12.SeekReference); a stall is a
             time of STALL_S or more with no new frame named after the first one; their count and total time over
             --stall-seconds from launch
  drop       the server closes the connection when its body reaches 30 % of the file (once), throttled to 2x the
             bit rate so the drop comes while playing: whether pictures move on past 30 % of the file (resumed),
             and the longest freeze after the drop (recovery; 0 when no freeze of STALL_S or more)

Controls: the CPU and memory readers (busy and idle, a 200 MB allocation); m12's seek controls; a throttle at half the
bit rate must show stalls (h264-start.mp4, each player); reelport with recovery turned off (REELPORT_TEST_NET=
noreconnect) must stop at a drop. Sound files get steady only (VLC's "playing" and reelport's position mean
different moments, so no start time is compared). The server's log gives the requests, connections and bytes of
each run (kept in the JSON).

    python benchmarks/scorecard/m13.py --players vlc,vlc-sw,latheport --baseline
        --out benchmarks/scorecard/results/m13-baseline.json       (13a: VLC's numbers; Latheport can't open an
                                                                     address yet: its message per file)
    python benchmarks/scorecard/m13.py --players vlc,vlc-sw,reelport,latheport
        --out benchmarks/scorecard/results/m13-13b.json            (13b)

Players: vlc (VLC's defaults), vlc-sw (--avcodec-hw=none), reelport (a runner process: reelport.Player on the
address, muted, as m12.py's), latheport (Latheport's player: quickplay.start and player.Player with its settings in
an INI file under %TEMP%/m13, muted).

Stage 13c (--part hls): the HLS set (make13.py --part hls, %TEMP%/m13/hls) from the same server:

  first, steady  as above, on ts/master.m3u8 (3 variants, ABR), fmp4/master.m3u8 and aes/index.m3u8 (AES-128)
  seek           m12's seek part on ts/v720/index.m3u8 (named against FFmpeg's decode of that playlist on disk)
  throttle       ts/master.m3u8 with the server held to HLS_THROTTLE bit/s (between 360p and 720p) from launch for
                 --stall-seconds: stalls read off the screen (as above); the switches and the variant playing from
                 reelport's stats (VLC says neither: "not tested")
  live           /live/live/vod/index.m3u8 (netserve's sliding window): each capture named against FFmpeg's decode of
                 live/vod on disk; the latency is the server's live edge at that moment (netserve.live_edge) less the
                 frame's media time; its median over --live-seconds, and stalls
Controls (HLS): the CPU and memory readers; held at 200 kbit/s (below the lowest variant) from the first picture,
stalls must show (vlc, reelport); a live run whose server pauses 8 s must show a freeze after the pause (reelport; its latency before and
after is kept: reelport catches up after a stall).

    python benchmarks/scorecard/m13.py --part hls --players vlc,vlc-sw,reelport,latheport
        --out benchmarks/scorecard/results/m13-13c.json            (13c; about 20 minutes)

Stage 13d (--part dash): the DASH set (make13.py --part dash, %TEMP%/m13/dash) from the same server, measured as the
HLS one:

  first, steady  num/index.mpd ($Number$ fMP4: 720p, 1080p, 360p, ABR; two sound sets; WebVTT), base/index.mpd
                 (SegmentBase: one file a representation, its sidx and segments read by byte ranges) and
                 webm/index.mpd (VP9 and Opus in WebM segments)
  seek           m12's seek part on num/ with only its 720p representation (seek-720.mpd, written for the run and
                 taken away after), named against FFmpeg's decode of that representation's segments joined
  throttle       num/index.mpd held to DASH_THROTTLE bit/s (between 360p and 720p) from launch
  live           /dash-live/live/vod/index.mpd (netserve's dynamic MPD on its clock, with a UTCTiming): the latency is
                 the server's live edge at each capture (netserve.dash_live_edge) less the frame's media time; each
                 player's run starts the stream anew
Controls (DASH): as HLS's, held at 200 kbit/s (below the lowest representation), and a live run whose server pauses
8 s. Pictures are named against FFmpeg's decode of the 720p representation's segments joined (refs/ under the set,
made once); a stream VLC can't play counts as a win for us only with its error recorded.

    python benchmarks/scorecard/m13.py --part dash --players vlc,vlc-sw,reelport,latheport

Stage 13e (--part radio): the radio set (make13.py --part radio, %TEMP%/m13/radio) from the same server in radio mode
(stations on the clock, ICY titles), each player muted (VLC plays with --gain=0):

  first      first sound by what the player reports: the time from launch until its own clock (VLC's rc get_time,
             reelport's and Latheport's stats position) first reads 1 s or more, less 1 s; --runs launches taking
             turns, one untimed first. Control: a station that sends nothing for 30 s reads as no sound
  steady     CPU and private memory over --seconds from 3 s in (measure.steady)
  titles     the MP3 station with its title changing every 5 s, sent on the clock (no burst), for --title-seconds:
             each title the player shows (VLC's and Latheport's window titles, read through Windows; reelport's
             stats) against when the server sent its block (titles sent in the last 2 s not counted); missed and
             wrong ones (the station's name shown for want of a title is a miss). Control: a station that never
             sends titles shows none
  drop       the station closes the connection after --drop-at s: the sound lost (reelport's and Latheport's
             silence from their stats, since a live clock runs on through silence; VLC's clock's longest stop less
             the 1 s step of its get_time)
  underruns  --steady-seconds of play: reelport's and Latheport's underruns, VLC's "buffers lost"

    python benchmarks/scorecard/m13.py --part radio --players vlc,reelport,latheport
        --out benchmarks/scorecard/results/m13-13e.json         (about 12 minutes)
        --out benchmarks/scorecard/results/m13-13d.json            (13d; about 20 minutes)

Stage 13f (--part iptv): IPTV lists (make13.py --part iptv, %TEMP%/m13/iptv) from the same server, each player muted.
The lists are served as audio/x-mpegurl (VLC 3.0.24 doesn't open an M3U of channels served as HLS's
application/vnd.apple.mpegurl; that is recorded once a player):

  open       launch to the first channel's first picture on the 50-, 5,000- and 50,000-channel lists
             (measure.first_frame_once), one untimed launch, then --runs taking turns
  steady     CPU and private memory over --seconds from 3 s in, the 5,000- and 50,000-channel lists playing their first
             channel (live MPEG-TS, 1280x720 H.264 and AAC)
  switch     a two-channel list (live MPEG-TS over HTTP, live HLS, live DASH): Next (VLC's rc "next", Latheport's
             next_file) and back, --switches times; from the command to the new channel's first picture by what the
             player reports (VLC's rc stats "frames displayed" starting again, Latheport's stats "shown" on the new
             address), less (frames - 1) / 30 s for the frames already shown when it was read. Radio (two MP3 and AAC
             stations): from Next to the player's clock reading 1 s on the new station, less 1 s (as 13e's first sound)

    python benchmarks/scorecard/m13.py --part iptv --players vlc,latheport
        --out benchmarks/scorecard/results/m13-13f.json         (about 8 minutes)

Stage 13g (--part rtsp): a camera (make13.py --part rtsp: FFmpeg's own RTSP publish of 1280x720 H.264 at 25 fps with
AAC, a 12-bit frame number drawn at the top of each picture) replayed by work/m13/rtspserve.py on 127.0.0.1 inside
this process. VLC runs with --rtsp-tcp (RTP over the RTSP connection): without it VLC asks for UDP and opens its UDP
sockets on every interface, which this machine's rules don't allow, so VLC's UDP lines are "not tested". reelport and
Latheport are also measured over UDP (the server refuses TCP with 461, so they go to UDP on their own):

  first      launch to the first picture (measure.first_frame_once), the camera starting its stream at the player's
             PLAY with a keyframe (rtspserve fresh=1, as cameras do for each viewer); one untimed launch, --runs
             taking turns
  watch      --rtsp-seconds of the camera joined wherever it is: the frame number read off the screen every few ms;
             latency = when a frame is first on the screen less when the camera's clock sent it (the server's epoch
             + frame / 25 + loops of 64 s): median and worst; CPU and private memory from 3 s after the first picture;
             freezes (no new frame for 1 s or more)
  loss       the same with 1 % of RTP packets lost and 1 % sent out of order: freezes over 1 s, the longest gap, the
             share of the camera's frames shown
  recovery   the server closes the RTSP connection 10 s after PLAY: whether pictures come again, and the time from
             the drop to the first new frame on the screen

Controls: the CPU and memory readers; latency with the server sending every packet 200 ms late (delay=200) must read
about 200 ms more (reelport); a camera that stops answering for 3 s (stop=8, stopfor=3) must show a freeze of 2.5 s or
more (reelport).

    python benchmarks/scorecard/m13.py --part rtsp --players vlc,reelport,latheport
        --out benchmarks/scorecard/results/m13-13g.json         (about 16 minutes)
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path


def runner(url: str) -> int:
    """reelport on an address (--runner URL): as m12.py's runner, plus "OPEN error TEXT" when the address can't be
    opened and "STATE error TEXT" (the error event's text) when playback stops on an error."""
    import reelport as rp

    from latheport.quickplay import find_ffmpeg
    ff = find_ffmpeg()
    if ff:
        rp.set_ffmpeg(ff)
    try:
        p = rp.Player(url, rect=(100, 100, 1280, 720), muted=True, flags=int(os.environ.get("M12_RUNNER_FLAGS", "0")))
    except rp.ReelportError as e:
        print(f"OPEN error {e}", flush=True)
        return 0
    print("HWND", p.window, flush=True)

    def on_event(ev) -> None:
        if ev.kind == rp.EventKind.ERROR:
            print(f"ERROR {ev.text}", flush=True)
        elif ev.kind == rp.EventKind.STATE and ev.state == rp.State.ERROR:
            print("STATE error", flush=True)
    p.on_event(on_event)
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "stats":
            print("STATS " + json.dumps(p.stats()), flush=True)
        elif cmd.startswith("seek "):
            p.seek(float(cmd.split()[1]))
        elif cmd == "quit":
            break
    p.close()
    return 0


def latheport_runner(url: str) -> int:
    """Latheport's player on an address (--latheport URL), as gui_entry.py starts it for one file (quickplay.start,
    then player.Player), muted, never handed to another player, its settings in an INI file under %TEMP%/m13 (the
    user's own settings are never written). "OPEN error TEXT" when quickplay can't open it; then as the runner."""
    from latheport import quickplay
    st = quickplay.start(url, quickplay.START_MUTED, handover=False)
    if st is None or not st.handle:
        print("OPEN error " + (st.error if st is not None else "Latheport doesn't open this as a video or music "
                               "file"), flush=True)
        return 0
    import reelport as rp
    from PySide6.QtCore import QSettings

    from latheport import player as lp
    app = lp.start_app()
    session = rp.Player.adopt(st.handle)
    ini = Path(os.environ["TEMP"]) / "m13" / "latheport-settings.ini"
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    pl = lp.Player(session, st.path, settings=settings, error=st.error, items=st.items, resumed=st.resumed)
    pl.closed.connect(app.quit)
    print("HWND", session.window, flush=True)
    from PySide6.QtCore import QObject, Signal, Slot

    class Remote(QObject):
        """Next and previous, asked on the command thread, done on Qt's (13f's channel switch)."""
        go = Signal(str)

        @Slot(str)
        def do(self, what: str) -> None:
            pl.next_file() if what == "next" else pl.prev_file()
    remote = Remote()
    remote.go.connect(remote.do)

    def commands() -> None:
        for line in sys.stdin:
            cmd = line.strip()
            if cmd == "stats":
                st = session.stats()
                st["path"] = str(pl.path) if pl.path is not None else ""
                print("STATS " + json.dumps(st), flush=True)
            elif cmd.startswith("seek "):
                session.seek(float(cmd.split()[1]))
            elif cmd in ("next", "prev"):
                remote.go.emit(cmd)
            elif cmd == "quit":
                break
        session.close()
        os._exit(0)
    threading.Thread(target=commands, daemon=True).start()

    def watch() -> None:
        while not session.closed:
            # an error the player shows (an address that is a list is no error: its entries play)
            if session.state == rp.State.ERROR and pl.error:
                print("STATE error", flush=True)
                return
            time.sleep(0.05)
    threading.Thread(target=watch, daemon=True).start()
    return app.exec()


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] in ("--runner", "--latheport"):
    raise SystemExit((runner if sys.argv[1] == "--runner" else latheport_runner)(sys.argv[2]))

import argparse
import ctypes
import datetime
import subprocess

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import m6
import m12
import measure
import players

ROOT = players.ROOT
sys.path.insert(0, str(ROOT / "work" / "m13"))
import netserve  # work/m13: the test server

HTTP = Path(os.environ["TEMP"]) / "m13" / "http"
ROOT_M13 = Path(os.environ["TEMP"]) / "m13"
IPTV = ROOT_M13 / "iptv"
IPTV_OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m13-13f.json"
M3U_TYPE = "audio/x-mpegurl"
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m13-13b.json"
STALL_S = 0.25            # no new frame for this long (after the first) is a stall
STALL_FACTORS = (2.0, 1.2)
CONTROL_FACTOR = 0.5      # the stall control: half the bit rate must stall
DROP_AT = 0.3             # the drop: when a body reaches this share of the file
DROP_FACTOR = 2.0         # ... with the server at twice the bit rate
RESUME_PAST_S = 4.0       # resumed: a frame this far past the drop's media time named
SERVER: netserve.Server | None = None
MANIFEST: dict = {}


def url_of(path: Path) -> str:
    """The address of a file under the server's root (its path from there: the HLS set has folders); a radio
    station's by its stand-in path (radio_path)."""
    if Path(path).as_posix() in RADIO_URLS:
        return RADIO_URLS[Path(path).as_posix()]
    try:
        return SERVER.url(Path(path).resolve().relative_to(SERVER.root).as_posix())
    except ValueError:
        return SERVER.url(Path(path).name)


def park_pointer() -> None:
    """The mouse pointer to the screen's top left corner, off every player's window, before each launch: a pointer
    resting over Latheport's picture keeps its control bar up over the frames being named (none of them named)."""
    ctypes.windll.user32.SetCursorPos(0, 0)


# ---- the players on addresses ---------------------------------------------------------------------------------------
class HttpVLC(players.VLC):
    """VLC 3.0.24 on the file's address (otherwise players.VLC: its defaults, the rc interface, muted)."""
    extra_args: tuple[str, ...] = ()

    def __init__(self, path: Path, extra: list[str] | None = None):
        park_pointer()
        players.Player.__init__(self, path)
        self.url = url_of(self.path)
        self.port = players.free_port()
        cmd = [str(players.VLC_EXE), *players.vlc_args(self.port), *self.extra_args, *(extra or []), self.url]
        self.proc, self.job = players.start(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, cwd=str(players.WORK))
        self.sock = None
        self.main = self.fitted = None
        self._lock = threading.Lock()


class HttpVLCSoftware(HttpVLC):
    name = "vlc-sw"
    extra_args = ("--avcodec-hw=none",)


class HttpReelport(m12.ReelportFallback):
    """reelport.Player on the file's address in a runner process of its own (this file's --runner)."""
    name = "reelport"
    version = "13b"
    mode = "--runner"
    net = ""        # REELPORT_TEST_NET for the runner ("noreconnect": the recovery control)
    dll = ""        # REELPORT_DLL for the runner (another build: the "-base" players, the build before as a control)

    def __init__(self, path: Path):
        park_pointer()
        players.Player.__init__(self, path)
        self.url = url_of(self.path)
        exe, env = players.python()
        env["M12_RUNNER_FLAGS"] = "0"
        if self.net:
            env["REELPORT_TEST_NET"] = self.net
        if self.dll:
            env["REELPORT_DLL"] = self.dll
        import reelport
        env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], str(Path(reelport.__file__).parents[1]), str(ROOT)])
        self.proc, self.job = players.start([exe, os.path.abspath(__file__), self.mode, self.url],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            env=env, text=True, bufsize=1, creationflags=players.DETACHED_PROCESS,
                                            cwd=str(players.WORK))
        self.lines: list[str] = []
        self.hwnd = 0
        self._cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        """For a first picture (not `fit`): the process's window as soon as it is on the screen, as VLC's is found, not
        when the runner names it (Latheport's says so once its controls are made, well after a live channel's first
        picture is up)."""
        if fit:
            return super().video_rect(timeout, fit)
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            for hwnd in players.windows_of(set(self.pids())):
                x, y, w, h = players.client_rect(hwnd)
                if w >= 64 and h >= 64:
                    return x, y, w, h
            time.sleep(0.002)
        return None

    def error_text(self) -> str | None:
        with self._cond:
            for x in self.lines:
                if x.startswith(("OPEN error", "ERROR ")):
                    return x
            if "STATE error" in self.lines:
                return "STATE error"
        return None

    def check(self) -> None:
        why = self.error_text()
        if why and (why.startswith("OPEN") or "STATE error" in self.lines):
            raise players.PlayerError(f"{self.name} on {self.path.name}: {why}")
        if not self.alive():
            raise players.PlayerError(f"{self.name}'s runner quit (exit code {self.proc.returncode}) on {self.path.name}")

    def send(self, cmd: str) -> None:
        """One command to the runner (13f: next, prev)."""
        self.proc.stdin.write(cmd + "\n")
        self.proc.stdin.flush()

    def wait_playing(self, timeout: float = 10.0) -> float:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            st = self.raw_stats()
            if st and (st.get("shown", 0) > 0 or st.get("position", 0) > 0.05):
                return time.perf_counter()
            time.sleep(0.01)
        raise players.PlayerError(f"{self.name} never played {self.path.name} in {timeout:.0f} s")


class HttpReelportNoReconnect(HttpReelport):
    name = "reelport-noreconnect"
    net = "noreconnect"


class HttpLatheport(HttpReelport):
    """Latheport's player on the file's address (this file's --latheport)."""
    name = "latheport"
    version = "Latheport (its player, from source)"
    mode = "--latheport"


BASE_DLL = os.environ.get("M13_BASE_DLL", str(Path(os.environ["TEMP"]) / "m13" / "13g-loss" / "base" / "reelport.dll"))


class HttpReelportBase(HttpReelport):
    """reelport with the build before (M13_BASE_DLL, by default the 13g build kept under %TEMP%/m13/13g-loss/base):
    the control of the loss runs."""
    name = "reelport-base"
    dll = BASE_DLL


class HttpLatheportBase(HttpLatheport):
    name = "latheport-base"
    dll = BASE_DLL


ADAPTERS = {"vlc": HttpVLC, "vlc-sw": HttpVLCSoftware, "reelport": HttpReelport,
            "reelport-noreconnect": HttpReelportNoReconnect, "latheport": HttpLatheport,
            "reelport-base": HttpReelportBase, "latheport-base": HttpLatheportBase}
players.ADAPTERS.update(ADAPTERS)

_refs: dict[str, m12.SeekReference] = {}
_make_ref = m12.SeekReference


def reference(path: Path) -> m12.SeekReference:
    """FFmpeg's decode of the local file (m12.SeekReference), made once per file. An HLS address is named against its
    playlist on disk (HLS_REFERENCE: a master's 720p variant; the live stream's VOD); a DASH one against its 720p
    representation's segments joined (DASH_REFERENCE, made by dash_refs)."""
    try:
        rel = Path(path).resolve().relative_to(HLS).as_posix()
        path = HLS / HLS_REFERENCE.get(rel, rel)
    except ValueError:
        pass
    try:
        rel = Path(path).resolve().relative_to(DASH).as_posix()
        path = DASH / DASH_REFERENCE.get(rel, rel)
    except ValueError:
        pass
    key = str(path)
    if key not in _refs:
        _refs[key] = above_bar(_make_ref(path))
    return _refs[key]


ABOVE_BAR = 0.75   # the share of the picture compared, from its top: Latheport's control bar (84 px and a margin at
                   # the bottom, shown for 3 s after opening and under the pointer) never reaches it


def above_bar(ref: m12.SeekReference) -> m12.SeekReference:
    """The reference with its compared pixels kept to the picture's top ABOVE_BAR, for every player alike (the frames'
    own time and number are at their top left)."""
    import numpy as np
    h = ref.roi.shape[0] if ref.roi.ndim == 2 else m12.SEEK_THUMB[1]
    rows = np.arange(h)[:, None] < int(h * ABOVE_BAR)
    rows = np.broadcast_to(rows, (h, m12.SEEK_THUMB[0]))
    rows = rows if ref.roi.ndim == 2 else rows.reshape(-1)
    ref.vecs = np.ascontiguousarray(ref.vecs[:, rows[ref.roi]])
    ref.roi = ref.roi & rows
    ref.roi_kind += f", in the picture's top {ABOVE_BAR:.0%} (above Latheport's control bar)"
    return ref


m12.SeekReference = reference   # m12.seek_part makes its reference through this name


# ---- the server's side of a run -------------------------------------------------------------------------------------
def server_summary(name: str, t0: float) -> dict:
    es = [e for e in SERVER.entries(name, wait=0.5) if e.t0 >= t0]
    return {"requests": len(es), "connections": len({e.conn for e in es}),
            "ranges": sum(1 for e in es if e.status == 206), "bytes_sent": sum(e.sent for e in es),
            "dropped": sum(1 for e in es if e.dropped),
            "agents": sorted({e.agent for e in es})}


def set_server(**kw) -> None:
    SERVER.config = netserve.Config(**kw)


# ---- opening (the baseline's check) ---------------------------------------------------------------------------------
def open_once(name: str, path: Path, timeout: float = 12.0) -> dict:
    """Whether the player opens the address and shows a picture (or plays, for sound): ok, or the error it gave."""
    cls = ADAPTERS[name]
    t0 = time.perf_counter()
    p = cls(path)
    try:
        video = MANIFEST[path.name]["kind"] == "video"
        if video:
            rect = p.video_rect(timeout, fit=False)
            if rect is None:
                p.check()
                return {"ok": False, "kind": "timeout", "error": f"no video area in {timeout:.0f} s"}
            t = measure.wait_picture(rect, t0, timeout, p.check)
            if t is None:
                p.check()
                return {"ok": False, "kind": "timeout", "error": f"no picture in {timeout:.0f} s"}
            return {"ok": True, "ms": round(t * 1000, 1)}
        t = p.wait_playing(timeout)
        return {"ok": True, "ms": round((t - t0) * 1000, 1)}
    except players.PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e), "after_ms": round((time.perf_counter() - t0) * 1000)}
    finally:
        p.close()
        measure.pause_between()


# ---- stalls and drops, read off the screen --------------------------------------------------------------------------
def watch_run(name: str, path: Path, seconds: float, pause_at: float | None = None, pause_s: float = 0.0,
              rate_after_first: int | None = None, **server) -> dict:
    """One launch with the server set as given: the frames named on the screen from launch for `seconds`; the
    player's own stats at the end when it gives them (reelport, Latheport); the server paused for `pause_s` at
    `pause_at` seconds from launch; with `rate_after_first` (bytes a second), the server held to it from the first
    picture on."""
    ref = reference(path)
    set_server(**server)
    t0 = time.perf_counter()
    p = ADAPTERS[name](path)
    w = None
    samples: list[tuple[float, float | None]] = []
    out: dict = {}
    try:
        area = p.video_rect(20.0)
        if area is None:
            raise players.PlayerError(f"no video area on {path.name} in 20 s")
        if getattr(p, "hwnd", 0):
            m12._fit_window(p.hwnd)
            area = p.video_rect(2.0)
        tp = measure.wait_picture(area, t0, 30.0, p.check)
        if tp is None:
            p.check()
            raise players.PlayerError(f"no picture on {path.name} in 30 s")
        out["first_ms"] = round(tp * 1000, 1)
        if rate_after_first:
            SERVER.config.rate = rate_after_first
        rect, how = m12._picture_rect(p.video_rect(2.0), ref)
        out["picture_from"] = how["used"]
        w = m12._Watch(rect, ref)
        n = 0
        while time.perf_counter() < t0 + seconds:
            if pause_at is not None and time.perf_counter() >= t0 + pause_at:
                SERVER.config.pause_until = time.perf_counter() + pause_s
                pause_at = None
            t, i, _, _ = w.look()
            samples.append((t, float(ref.times[i]) if i is not None else None))
            n += 1
            if n % 64 == 0:
                p.check()
        if hasattr(p, "raw_stats"):
            out["stats"] = p.raw_stats()
        out["ok"] = True
    except players.PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        if w:
            w.close()
        p.close()
        out["server"] = server_summary(path.name, t0)
        drops = [e for e in SERVER.entries(path.name, wait=0.5) if e.t0 >= t0 and e.dropped]
        out["drop_at"] = round(drops[0].t1 - t0, 3) if drops else None
        measure.pause_between()
    out["samples"] = samples
    out["t0"] = t0
    return out


def freezes(samples: list[tuple[float, float | None]], end: float) -> list[tuple[float, float]]:
    """(start, length) of each time of STALL_S or more with no new frame named, after the first frame named; the
    last one runs to `end` (the run's end) when the picture never moved again."""
    out, last_t, last_f = [], None, None
    for t, f in samples:
        if f is None:
            continue
        if last_f is None:
            last_t, last_f = t, f
            continue
        if f != last_f:
            if t - last_t >= STALL_S:
                out.append((last_t, t - last_t))
            last_t, last_f = t, f
    if last_t is not None and end - last_t >= STALL_S:
        out.append((last_t, end - last_t))
    return out


def stall_run(name: str, path: Path, factor: float, seconds: float) -> dict:
    rate = int(MANIFEST[path.name]["bitrate_bps"] / 8 * factor)
    r = watch_run(name, path, seconds, rate=rate, drops=0)
    if not r.get("ok"):
        return {k: v for k, v in r.items() if k not in ("samples", "t0")}
    end = r["samples"][-1][0] if r["samples"] else r["t0"]
    fr = freezes(r["samples"], end)
    named = [f for _, f in r["samples"] if f is not None]
    return {"ok": True, "factor": factor, "rate_bps": rate * 8, "first_ms": r["first_ms"], "stalls": len(fr),
            "stall_s": round(sum(x for _, x in fr), 3), "longest_s": round(max((x for _, x in fr), default=0.0), 3),
            "at_s": [round(s - r["t0"], 2) for s, _ in fr][:20], "captures": len(r["samples"]),
            "unrecognised": sum(1 for _, f in r["samples"] if f is None),
            "media_reached_s": round(max(named), 2) if named else None, "server": r["server"]}


def drop_run(name: str, path: Path, seconds: float) -> dict:
    size = MANIFEST[path.name]["size"]
    dur = MANIFEST[path.name]["duration"]
    rate = int(MANIFEST[path.name]["bitrate_bps"] / 8 * DROP_FACTOR)
    r = watch_run(name, path, seconds, rate=rate, drop_offset=int(size * DROP_AT), drops=1)
    if not r.get("ok"):
        return {k: v for k, v in r.items() if k not in ("samples", "t0")}
    end = r["samples"][-1][0] if r["samples"] else r["t0"]
    out = {"ok": True, "first_ms": r["first_ms"], "drop_at_s": r["drop_at"], "server": r["server"]}
    if r["drop_at"] is None:
        return dict(out, resumed=None, note="the server never reached the drop in the run (not tested)")
    drop_t = r["t0"] + r["drop_at"]
    media_drop = dur * DROP_AT
    named = [f for _, f in r["samples"] if f is not None]
    resumed = any(f >= media_drop + RESUME_PAST_S for f in named)
    after = [(s, x) for s, x in freezes(r["samples"], end) if s + x > drop_t]
    longest = max(after, key=lambda z: z[1]) if after else None
    stopped = bool(after) and abs(after[-1][0] + after[-1][1] - end) < 0.05 and not resumed
    return dict(out, resumed=resumed, stopped=stopped, media_reached_s=round(max(named), 2) if named else None,
                recovery_s=None if stopped else round(longest[1], 3) if longest else 0.0,
                freezes_after_drop=[(round(s - r["t0"], 2), round(x, 3)) for s, x in after][:10],
                requests_after_drop=r["server"]["requests"])


# ---- HLS (13c) ------------------------------------------------------------------------------------------------------
HLS = Path(os.environ["TEMP"]) / "m13" / "hls"
HLS_OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m13-13c.json"
HLS_STREAMS = {"ts/master.m3u8": "HLS on demand, MPEG-TS segments: 720p, 1080p, 360p and sound only (bandwidth "
                                 "picks), two sound languages, subtitles",
               "fmp4/master.m3u8": "HLS on demand, fMP4 (CMAF) segments: the same",
               "aes/index.m3u8": "HLS on demand, AES-128 encrypted MPEG-TS segments (720p)"}
HLS_SEEK = "ts/v720/index.m3u8"
HLS_LIVE = "live/vod/index.m3u8"
HLS_REFERENCE = {"ts/master.m3u8": "ts/v720/index.m3u8", "fmp4/master.m3u8": "fmp4/v720/index.m3u8",
                 "aes/index.m3u8": "clear/index.m3u8", f"live/{HLS_LIVE}": HLS_LIVE}
HLS_THROTTLE = 2_000_000          # bits a second: above 360p's 1.05 Mbit/s, below what 720p needs
HLS_LOW = 200_000                 # the stall control: below the lowest variant

# ---- DASH (13d): the same runs on the DASH set ------------------------------------------------------------------------
DASH = Path(os.environ["TEMP"]) / "m13" / "dash"
DASH_OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m13-13d.json"
DASH_STREAMS = {"num/index.mpd": "DASH on demand, $Number$ fMP4 segments: 720p, 1080p, 360p (bandwidth picks), two "
                                 "sound languages in sets of their own, WebVTT",
                "base/index.mpd": "DASH on demand, SegmentBase (one file a representation, read by byte ranges from "
                                  "its sidx): 720p, 360p, sound",
                "webm/index.mpd": "DASH on demand, WebM segments: VP9 360p and Opus"}
DASH_SEEK = "num/seek-720.mpd"
DASH_LIVE = "live/vod/index.mpd"
DASH_REFERENCE = {"num/index.mpd": "refs/num-720.mp4", DASH_SEEK: "refs/num-720.mp4",
                  "base/index.mpd": "base/index-stream0.mp4", "webm/index.mpd": "refs/webm-360.webm",
                  f"dash-live/{DASH_LIVE}": "refs/live-720.mp4"}
DASH_THROTTLE = 1_500_000         # bits a second: above 360p and its sound (0.73 Mbit/s), below 720p's (2.53)
DASH_LOW = 200_000                # the stall control: below the lowest representation
DASH_PERIOD = 60.0                # live/vod is clear's 60 s four times over


def dash_refs() -> None:
    """The references: a representation's init section and segments joined (FFmpeg reads them as one file)."""
    import re
    (DASH / "refs").mkdir(exist_ok=True)
    for folder, init, out in (("num", "init-stream0.m4s", "num-720.mp4"), ("webm", "init-stream0.webm", "webm-360.webm"),
                              ("live/vod", "init-stream0.m4s", "live-720.mp4")):
        dest = DASH / "refs" / out
        if dest.exists():
            continue
        d = DASH / folder
        parts = sorted((int(m.group(1)), f) for f in d.iterdir() if (m := re.fullmatch(r"chunk-stream0-(\d+)\.\w+", f.name)))
        with open(dest, "wb") as f:
            f.write((d / init).read_bytes())
            f.writelines(x.read_bytes() for _, x in parts)


def dash_seek_mpd() -> Path:
    """num/'s MPD with its 720p representation only (and its sound; no text sets), written for the seek part."""
    import re
    text = (DASH / "num" / "index.mpd").read_text(encoding="utf-8")
    keep = re.sub(r'<Representation id="(?!0")[^"]*"[^>]*mimeType="video[^>]*>.*?</Representation>\s*', "", text,
                  flags=re.DOTALL)
    keep = re.sub(r'<AdaptationSet [^>]*contentType="text".*?</AdaptationSet>\s*', "", keep, flags=re.DOTALL)
    out = DASH / DASH_SEEK
    out.write_text(keep, encoding="utf-8")
    return out


# What a stream part measures: the HLS set (13c) or the DASH one (13d); stream_main sets it.
STREAM: dict = {}


def stream_set(kind: str) -> dict:
    if kind == "dash":
        return {"kind": "dash", "root": DASH, "out": DASH_OUT, "streams": DASH_STREAMS, "seek": DASH_SEEK,
                "throttle_path": DASH / "num" / "index.mpd", "throttle_bps": DASH_THROTTLE, "low_bps": DASH_LOW,
                "live_path": DASH / "dash-live" / DASH_LIVE, "live_name": f"dash-live/{DASH_LIVE}",
                "references": DASH_REFERENCE, "stats": "dash", "title": "M13 13d: DASH on 127.0.0.1 against VLC 3.0.24"}
    return {"kind": "hls", "root": HLS, "out": HLS_OUT, "streams": HLS_STREAMS, "seek": HLS_SEEK,
            "throttle_path": HLS / "ts" / "master.m3u8", "throttle_bps": HLS_THROTTLE, "low_bps": HLS_LOW,
            "live_path": HLS / "live" / HLS_LIVE, "live_name": f"live/{HLS_LIVE}", "references": HLS_REFERENCE,
            "stats": "hls", "title": "M13 13c: HLS on 127.0.0.1 against VLC 3.0.24"}


def live_edge(t: float) -> float:
    """The server's live edge (media seconds) at perf_counter time `t`."""
    if STREAM["kind"] == "dash":
        return SERVER.dash_live_edge(DASH_LIVE, at=t)[0]
    return SERVER.live_edge("live", HLS_LIVE, at=t)[0]


def unnamed(r: dict) -> dict | None:
    """A run none of whose captures was named against the reference: not tested (its stalls would read 0)."""
    n = len(r["samples"])
    if n and all(f is None for _, f in r["samples"]):
        return {"ok": False, "kind": "not tested", "first_ms": r.get("first_ms"),
                "error": f"none of {n} captures named against the reference (the picture isn't the reference's)"}
    return None


def hls_throttle_run(name: str, seconds: float, rate_bps: int, after_first: bool = False) -> dict:
    """The set's ABR stream (ts/master.m3u8, num/index.mpd) with the server held to `rate_bps` from launch (or from
    the first picture)."""
    path = STREAM["throttle_path"]
    if after_first:
        r = watch_run(name, path, seconds, rate_after_first=rate_bps // 8, drops=0)
    else:
        r = watch_run(name, path, seconds, rate=rate_bps // 8, drops=0)
    if not r.get("ok"):
        return {k: v for k, v in r.items() if k not in ("samples", "t0")}
    if (no := unnamed(r)) is not None:
        return no
    end = r["samples"][-1][0] if r["samples"] else r["t0"]
    fr = freezes(r["samples"], end)
    h = (r.get("stats") or {}).get(STREAM["stats"]) or {}
    return {"ok": True, "rate_bps": rate_bps, "first_ms": r["first_ms"], "stalls": len(fr),
            "stall_s": round(sum(x for _, x in fr), 3), "longest_s": round(max((x for _, x in fr), default=0.0), 3),
            "captures": len(r["samples"]), "unrecognised": sum(1 for _, f in r["samples"] if f is None),
            "switches": h.get("switches"), "variant_label": h.get("variant_label"), "stalls_counted": h.get("stalls"),
            "server": r["server"]}


def hls_live_run(name: str, seconds: float, pause_at: float | None = None, pause_s: float = 0.0) -> dict:
    """The live stream: the latency (the server's edge at each capture less the media time named) and stalls."""
    path = STREAM["live_path"]
    # live/vod is clear/'s 60 s four times over: a picture named is one of four alike, so latencies are taken modulo
    # clear's length (a latency of a minute or more would be read short)
    if STREAM["kind"] == "dash":
        period = DASH_PERIOD
        with SERVER._lock:
            SERVER._live.pop(f"dash/{DASH_LIVE}", None)   # the stream starts anew for each run (it ends after 240 s)
    else:
        period = sum(d for d, _ in SERVER._vod("clear/index.m3u8")[1])
    r = watch_run(name, path, seconds, pause_at=pause_at, pause_s=pause_s)
    if not r.get("ok"):
        return {k: v for k, v in r.items() if k not in ("samples", "t0")}
    if (no := unnamed(r)) is not None:
        return no
    end = r["samples"][-1][0] if r["samples"] else r["t0"]
    lat = [(t, (live_edge(t) - f) % period) for t, f in r["samples"] if f is not None]
    fr = freezes(r["samples"], end)
    med = lambda xs: round(sorted(xs)[len(xs) // 2], 3) if xs else None
    out = {"ok": True, "first_ms": r["first_ms"], "latency_s": med([x for _, x in lat]),
           "latency_range_s": [round(min(x for _, x in lat), 3), round(max(x for _, x in lat), 3)] if lat else None,
           "stalls": len(fr), "stall_s": round(sum(x for _, x in fr), 3), "captures": len(r["samples"]),
           "unrecognised": sum(1 for _, f in r["samples"] if f is None), "server": r["server"]}
    h = (r.get("stats") or {}).get(STREAM["stats"]) or {}
    if h:
        out["own_latency_s"] = h.get("live_latency")
    if pause_at is not None:
        cut = r["t0"] + pause_at
        out["latency_before_s"] = med([x for t, x in lat if t < cut])
        out["latency_after_s"] = med([x for t, x in lat if t > cut + pause_s + 3.0])
        out["freezes_after_pause"] = [(round(s - r["t0"], 2), round(x, 3)) for s, x in fr if s + x > cut][:5]
    return out


def hls_controls(psutil, names: list[str], seconds: float) -> list[dict]:
    out = reader_controls(psutil)
    kind, low = STREAM["kind"], STREAM["low_bps"]
    for n in [x for x in ("vlc", "reelport") if x in names]:
        r = hls_throttle_run(n, seconds, low, after_first=True)
        ok = None if not r.get("ok") else r["stalls"] >= 1
        out.append(dict(measure.control(f"{kind}_held_below_lowest_variant_stalls_{n}", ok,
                                        f"{r.get('stalls')} stalls ({r.get('stall_s')} s) at {low} bit/s, want 1 "
                                        "or more" if r.get("ok") else r.get("error")), run=r))
    if "reelport" in names:
        r = hls_live_run("reelport", 30.0, pause_at=10.0, pause_s=8.0)
        ok = None if not r.get("ok") else bool(r["freezes_after_pause"])
        out.append(dict(measure.control(f"{kind}_live_server_pause_shows", ok,
                                        f"freezes {r.get('freezes_after_pause')} (latency {r.get('latency_before_s')} "
                                        f"-> {r.get('latency_after_s')} s), want a freeze after the pause"
                                        if r.get("ok") else r.get("error")), run=r))
    return out


HLS_LOWER_BETTER = ("first_ms", "cpu", "private_mb", "dropped", "seek_ms", "throttle_stall_s", "live_latency_s",
                    "live_stall_s")


def hls_table(res: dict, names: list[str]) -> list[dict]:
    rows = []
    for rel, e in res["streams"].items():
        row = {"stream": rel}
        for n in names:
            ff = e.get("first", {}).get(n, {})
            st = e.get("steady", {}).get(n, {})
            fr = st.get("frames") if isinstance(st.get("frames"), dict) else {}
            row[n] = {"first_ms": ff.get("median_ms"), "cpu": st.get("cpu_pct_of_one_core"),
                      "private_mb": st.get("private_mb"), "dropped": fr.get("dropped_or_late")}
        rows.append(row)
    row = {"stream": "the rest"}
    for n in names:
        sk = (res.get("seek", {}).get("players", {}).get(n, {}) or {}).get("summary", {})
        th = res.get("throttle", {}).get(n, {})
        lv = res.get("live", {}).get(n, {})
        row[n] = {"seek_ms": sk.get("seek_median_ms"), "throttle_stalls": th.get("stalls"),
                  "throttle_stall_s": th.get("stall_s"), "switches": th.get("switches"),
                  "live_latency_s": lv.get("latency_s"), "live_stalls": lv.get("stalls"),
                  "live_stall_s": lv.get("stall_s")}
    rows.append(row)
    for r in rows:
        for us in ("reelport", "latheport"):
            for them in ("vlc", "vlc-sw"):
                if us in names and them in names:
                    r[f"{us}_vs_{them}"] = {k: verdict(r[them].get(k), r[us].get(k), k) for k in HLS_LOWER_BETTER
                                            if k in r[us]}
    return rows


def hls_main(args, kind: str = "hls") -> None:
    """The stream part (HLS, 13c, or DASH, 13d): every run on the set's streams, the table against VLC."""
    global SERVER
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    STREAM.clear()
    STREAM.update(stream_set(kind))
    names = args.players.split(",")
    out_path = STREAM["out"] if args.out == OUT else args.out
    made: list[Path] = []
    if kind == "dash":
        dash_refs()
        made.append(dash_seek_mpd())
    streams, seek_rel = STREAM["streams"], STREAM["seek"]
    SERVER = netserve.Server(STREAM["root"])
    SERVER.start()
    results = {"scorecard": STREAM["title"],
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "settings": {"players": names, "runs": args.runs, "seek_runs": args.seek_runs, "seconds": args.seconds,
                            "stall_seconds": args.stall_seconds, "live_seconds": args.live_seconds, "stall_s": STALL_S,
                            "throttle_bps": STREAM["throttle_bps"], "control_bps": STREAM["low_bps"],
                            "streams": streams, "seek": seek_rel, "live": STREAM["live_name"],
                            "references": STREAM["references"],
                            "server": "work/m13/netserve.py on 127.0.0.1, this process; rate per connection",
                            "order": "players take turns, the order flipping each run and stream"},
               "streams": {}}
    wall0 = time.perf_counter()
    try:
        if "controls" not in args.skip:
            print("controls", flush=True)
            results["controls"] = hls_controls(psutil, names, args.stall_seconds)
            measure.save(results, out_path)
        for i, rel in enumerate(streams):
            path = STREAM["root"] / rel
            print(f"[{i + 1}/{len(streams)}] {rel}", flush=True)
            order = names if i % 2 == 0 else names[::-1]
            entry: dict = {"what": streams[rel]}
            if "first" not in args.skip:
                entry["first"] = measure.launches(order, path, args.runs, measure.first_frame_once)
            if "steady" not in args.skip:
                set_server()
                entry["steady"] = {}
                for n in order:
                    t0 = time.perf_counter()
                    entry["steady"][n] = measure.steady(ADAPTERS[n], path, args.seconds, psutil, 30.0)
                    entry["steady"][n]["server"] = server_summary(None, t0)
            results["streams"][rel] = entry
            measure.save(results, out_path)
        if "seek" not in args.skip:
            set_server()
            print("seek", seek_rel, flush=True)
            results["seek"] = m12.seek_part(tuple(names), STREAM["root"] / seek_rel, args.seek_runs, 0)
            measure.save(results, out_path)
        if "stalls" not in args.skip:
            print("throttle", flush=True)
            results["throttle"] = {n: hls_throttle_run(n, args.stall_seconds, STREAM["throttle_bps"]) for n in names}
            for n, r in results["throttle"].items():
                print(f"   {n}: {r}", flush=True)
            measure.save(results, out_path)
        if "live" not in args.skip:
            print("live", flush=True)
            set_server()
            results["live"] = {n: hls_live_run(n, args.live_seconds) for n in names[::-1]}
            for n, r in results["live"].items():
                print(f"   {n}: {r}", flush=True)
        results["wall_seconds"] = round(time.perf_counter() - wall0)
        results["table"] = hls_table(results, names)
        summary: dict = {}
        for row in results["table"]:
            print(row["stream"])
            for n in names:
                print(f"   {n:10} " + " ".join(f"{k}={v}" for k, v in row[n].items()))
            for k, v in row.items():
                if k.endswith(("_vs_vlc", "_vs_vlc-sw")):
                    print(f"   {k}: " + " ".join(f"{a}={b}" for a, b in v.items() if b))
                    s = summary.setdefault(k, {"win": 0, "tie": 0, "loss": 0, "not tested": 0})
                    for x in v.values():
                        s[x or "not tested"] += 1
        results["verdicts"] = summary
        measure.save(results, out_path)
        print("verdicts", json.dumps(summary), flush=True)
        print("saved", out_path)
    finally:
        set_server()
        SERVER.stop()
        for f in made:
            f.unlink(missing_ok=True)


# ---- radio (13e) ----------------------------------------------------------------------------------------------------
RADIO = Path(os.environ["TEMP"]) / "m13" / "radio"
RADIO_OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m13-13e.json"


RADIO_URLS: dict[str, str] = {}


def radio_path(rel: str) -> Path:
    """A stand-in path for the station address radio/<rel> (its query too): url_of gives the address."""
    key = RADIO / "radio" / f"q{len(RADIO_URLS)}-{rel.split('?')[0]}"
    RADIO_URLS[key.as_posix()] = SERVER.url(f"radio/{rel}")
    return key


def player_clock(p) -> float | None:
    """The player's own clock (seconds played): VLC's rc get_time, reelport's and Latheport's stats position."""
    if isinstance(p, players.VLC):
        txt = p.command("get_time").strip().splitlines()
        try:
            return float(txt[-1]) if txt else None
        except ValueError:
            return None
    st = p.raw_stats()
    return float(st["position"]) if st and "position" in st else None


def player_title(p) -> str | None:
    """The title the player shows now, each read through Windows where it shows one: VLC's main window title (its
    default --input-title-format "$Z" is the stream's "now playing"; its rc interface has no command that gives it:
    rc info lists the stream's codec only), " - VLC media player" taken off; Latheport's window title, its
    " - <station> - Latheport" taken off; reelport's stats (radio.title)."""
    if isinstance(p, players.VLC):
        pid = p.proc.pid if p.proc else 0
        for hwnd in players.windows_of({pid}):
            t = players._title(hwnd)
            if t.endswith(" - VLC media player"):
                return t.removesuffix(" - VLC media player")
        return None
    if isinstance(p, HttpLatheport):
        buf = ctypes.create_unicode_buffer(512)
        ctypes.windll.user32.GetWindowTextW(int(p.hwnd or 0), buf, 512)
        t = buf.value
        for tail in (" - Latheport",):
            t = t.removesuffix(tail)
        return t.rsplit(" - ", 1)[0] if " - " in t else None
    st = p.raw_stats() or {}
    return (st.get("radio") or {}).get("title")


def radio_first(name: str, station: str, timeout: float = 15.0) -> dict:
    """One launch: first sound by what the player reports, the time its own clock first reads 1 s or more, less
    that second, from launch (VLC's get_time counts whole seconds; the same rule for every player)."""
    t0 = time.perf_counter()
    p = ADAPTERS[name](radio_path(station))
    try:
        while time.perf_counter() < t0 + timeout:
            p.check()
            c = player_clock(p)
            if c is not None and c >= 1.0:
                return {"ok": True, "ms": round((time.perf_counter() - t0 - 1.0) * 1000, 1)}
            time.sleep(0.01)
        return {"ok": False, "kind": "timeout", "error": f"its clock never reached 1 s in {timeout:.0f} s"}
    except players.PlayerError as e:
        return {"ok": False, "kind": "player_error", "error": str(e)}
    finally:
        p.close()
        measure.pause_between()


def radio_titles(name: str, seconds: float, query: str) -> dict:
    """One launch of the MP3 station whose title changes every 5 s, sent on the clock (no burst): each title the
    player shows and when, against when the server sent its block (its log); missed and wrong counted."""
    t0 = time.perf_counter()
    p = ADAPTERS[name](radio_path(f"mp3?{query}"))
    shown: list[tuple[float, str]] = []
    out: dict = {}
    end = t0 + seconds
    try:
        while time.perf_counter() < end:
            p.check()
            t = player_title(p)
            if t and (not shown or shown[-1][1] != t):
                shown.append((time.perf_counter(), t))
            time.sleep(0.05)
        out["ok"] = True
    except players.PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        p.close()
    sent = []
    for e in SERVER.entries(None, wait=0.5):
        if e.t0 >= t0 and getattr(e, "radio", None):
            sent += [(x["t"], x["title"]) for x in e.radio["titles"]]
    sent_all = list(sent)
    sent.sort()
    # a title sent in the run's last 2 s may not be heard yet (players that show a title when its sound plays):
    # not counted
    sent = [(ts, x) for ts, x in sent if ts < end - 2.0]
    late = []
    for ts, title in sent:
        hit = next((t for t, x in shown if x == title and t >= ts - 0.05), None)
        if hit is not None:
            late.append(round(hit - ts, 3))
    real = {x for _, x in sent} | {x for _, x in sent_all}
    out.update(sent=len(sent), shown=[x for _, x in shown], matched=len(late), missed=len(sent) - len(late),
               titles_shown=[x for _, x in shown if x != netserve.STATION_NAME],
               # a player that shows the station's name for want of a title (VLC, for a title it can't read) has
               # missed that title; it shows nothing wrong
               wrong=sum(1 for _, x in shown if x not in real and x != netserve.STATION_NAME), latency_s=late,
               latency_median_s=sorted(late)[len(late) // 2] if late else None)
    measure.pause_between()
    return out


def radio_watch(name: str, station: str, seconds: float, query: str = "") -> dict:
    """One launch for `seconds`: the player's clock every 50 ms (the longest time it stood still after it first
    moved: a stop or a gap), and at the end what it reports of the stream (underruns: reelport's and Latheport's
    stats; VLC's rc "buffers lost")."""
    t0 = time.perf_counter()
    p = ADAPTERS[name](radio_path(station + (f"?{query}" if query else "")))
    samples: list[tuple[float, float]] = []
    out: dict = {}
    try:
        while time.perf_counter() < t0 + seconds:
            if not p.alive():
                break
            c = player_clock(p)
            if c is not None:
                samples.append((round(time.perf_counter() - t0, 3), c))
            time.sleep(0.05)
        if isinstance(p, players.VLC):
            raw = p.command("stats", until="end of statistical info")
            lost = [line for line in raw.splitlines() if "buffers lost" in line]
            out["underruns"] = int(lost[0].split(":")[1].split()[0]) if lost else None
        else:
            st = p.raw_stats() or {}
            out["underruns"] = st.get("underruns")
            out["starved_seconds"] = st.get("starved_seconds")
            r = st.get("radio") or {}
            out["reconnects"], out["gap_last_ms"] = r.get("reconnects"), r.get("gap_last_ms")
        out["ok"] = True
    except players.PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        p.close()
        measure.pause_between()
    # the clock: the longest time it stood still after it first moved, and where it ended
    still, last_change, last = 0.0, None, None
    for t, c in samples:
        if last is None or c > last + 1e-6:
            if last_change is not None and last is not None and last > 0:
                still = max(still, t - last_change)
            last_change, last = t, c
    if samples and last_change is not None:
        still = max(still, samples[-1][0] - last_change)
    out.update(clock_end=samples[-1][1] if samples else None, longest_still_s=round(still, 2), samples=len(samples))
    return out


def radio_main(args) -> None:
    """13e: the radio set from the server against VLC: first sound, CPU and memory, title changes, a drop, 60 s of
    steady play; with their controls."""
    global SERVER
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    names = args.players.split(",")
    stations = args.stations.split(",")
    out_path = RADIO_OUT if args.out == OUT else args.out
    SERVER = netserve.Server(RADIO)
    SERVER.start()
    results = {"scorecard": "M13 13e: internet radio over HTTP on 127.0.0.1 against VLC 3.0.24",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "settings": {"players": names, "stations": stations, "runs": args.runs, "seconds": args.seconds,
                            "title_seconds": args.title_seconds, "drop_at_s": args.drop_at, "steady_seconds":
                            args.steady_seconds, "first_sound": "the player's own clock first at 1 s or more, less 1 s",
                            "server": "work/m13/netserve.py radio mode on 127.0.0.1, this process",
                            "order": "players take turns, the order flipping each run and station"},
               "stations": {}}
    wall0 = time.perf_counter()
    try:
        if "controls" not in args.skip:
            print("controls", flush=True)
            c = reader_controls(psutil)
            # a player held silent (the station sends nothing for 30 s) must read as no first sound
            for n in names:
                r = radio_first_query(n, "mp3?pause=0,30&burst=0", 10.0)
                c.append(measure.control(f"held_silent_reads_no_sound_{n}", not r["ok"], r.get("error") or r))
            # a station that never sends titles must show none
            for n in names:
                r = radio_titles(n, 8.0, "meta=none&burst=0")
                c.append(measure.control(f"no_titles_shown_when_none_sent_{n}", r["titles_shown"] == [] and r["sent"] == 0,
                                         f"titles shown {r['titles_shown']} (all shown {r['shown']}), sent {r['sent']}"))
            results["controls"] = c
            measure.save(results, out_path)
        for i, st in enumerate(stations):
            order = names if i % 2 == 0 else names[::-1]
            print(f"[{i + 1}/{len(stations)}] {st}", flush=True)
            entry: dict = {}
            if "first" not in args.skip:
                entry["first"] = radio_launches(order, st, args.runs)
                print("   first", {n: entry["first"][n].get("median_ms") for n in order}, flush=True)
            if "steady" not in args.skip:
                entry["steady"] = {}
                for n in order:
                    entry["steady"][n] = measure.steady(ADAPTERS[n], radio_path(st), args.seconds, psutil, None)
                print("   steady", {n: (v.get("cpu_pct_of_one_core"), v.get("private_mb")) for n, v in entry["steady"].items()}, flush=True)
            results["stations"][st] = entry
            measure.save(results, out_path)
        if "titles" not in args.skip:
            print("titles", flush=True)
            results["titles"] = {n: radio_titles(n, args.title_seconds, "every=5&burst=0") for n in names}
            for n, r in results["titles"].items():
                print(f"   {n}: matched {r['matched']}/{r['sent']}, wrong {r['wrong']}, median {r['latency_median_s']} s", flush=True)
            measure.save(results, out_path)
        if "drop" not in args.skip:
            print("drop", flush=True)
            results["drop"] = {n: radio_watch(n, "mp3", args.drop_at + 12.0, f"drop={args.drop_at}") for n in names}
            for n, r in results["drop"].items():
                print(f"   {n}: {r}", flush=True)
            measure.save(results, out_path)
        if "underruns" not in args.skip:
            print("underruns", flush=True)
            results["underruns"] = {n: radio_watch(n, "mp3", args.steady_seconds) for n in names}
            for n, r in results["underruns"].items():
                print(f"   {n}: {r}", flush=True)
        results["wall_seconds"] = round(time.perf_counter() - wall0)
        results["table"] = radio_table(results, names)
        summary: dict = {}
        for row in results["table"]:
            print(row["what"])
            for n in names:
                print(f"   {n:10} {row.get(n)}")
            for k, v in row.items():
                if k.endswith("_vs_vlc"):
                    print(f"   {k}: {v}")
                    s = summary.setdefault(k, {"win": 0, "tie": 0, "loss": 0, "not tested": 0})
                    s[v or "not tested"] += 1
        results["verdicts"] = summary
        measure.save(results, out_path)
        print("verdicts", json.dumps(summary), flush=True)
        print("saved", out_path)
    finally:
        set_server()
        SERVER.stop()


def radio_first_query(name: str, query: str, timeout: float) -> dict:
    return radio_first(name, query, timeout)


def radio_launches(names: list[str], station: str, runs: int) -> dict:
    """runs launches per player taking turns (one untimed first), as measure.launches."""
    out = {n: {"samples": [], "warmup": radio_first(n, station)} for n in names}
    for i in range(runs):
        for n in (names if i % 2 == 0 else names[::-1]):
            out[n]["samples"].append(radio_first(n, station))
    for n in names:
        ms = [s["ms"] for s in out[n]["samples"] if s["ok"]]
        out[n].update(measure.summary(ms), failed=sum(not s["ok"] for s in out[n]["samples"]))
    return out


def radio_table(res: dict, names: list[str]) -> list[dict]:
    """One row a measure: each player's figure and ours against VLC's (lower is better for all of them)."""
    rows = []

    def row(what: str, vals: dict, tol: float, absolute: float = 0.0) -> None:
        r = {"what": what, **{n: vals.get(n) for n in names}}
        for n in names:
            if n != "vlc" and "vlc" in names:
                a, b = vals.get(n), vals.get("vlc")
                close = None if a is None or b is None else abs(a - b) <= max(tol * max(abs(b), 1e-9), absolute)
                r[f"{n}_vs_vlc"] = None if close is None else ("tie" if close else "win" if a < b else "loss")
        rows.append(r)
    for st, e in res.get("stations", {}).items():
        if "first" in e:
            row(f"{st}: first sound, ms (median)", {n: e["first"][n].get("median_ms") for n in names}, 0.1)
        if "steady" in e:
            row(f"{st}: CPU, % of one core", {n: e["steady"][n].get("cpu_pct_of_one_core") for n in names}, 0.1)
            row(f"{st}: memory, private MB", {n: e["steady"][n].get("private_mb") for n in names}, 0.1)
    if "titles" in res:
        row("title change to shown, s (median)", {n: res["titles"][n]["latency_median_s"] for n in names}, 0.1)
        row("titles missed or wrong", {n: res["titles"][n]["missed"] + res["titles"][n]["wrong"] for n in names}, 0.0)
    if "drop" in res:
        # sound lost on the drop: reelport's and Latheport's silence (their stats; a live clock runs on through it);
        # VLC's clock's longest stop less the 1 s step of its rc get_time (no finer measure of VLC's sound)
        lost = {n: (max(0.0, round(res["drop"][n]["longest_still_s"] - 1.0, 2)) if n.startswith("vlc")
                    else res["drop"][n].get("starved_seconds")) for n in names}
        row("drop: sound lost, s", lost, 0.0, absolute=0.3)
    if "underruns" in res:
        row("60 s steady: underruns", {n: res["underruns"][n].get("underruns") for n in names}, 0.0)
    return rows



# ---- 13f: IPTV lists ---------------------------------------------------------------------------------------------------
def iptv_path(rel: str) -> Path:
    """A stand-in path for the server's address `rel` (its query too): url_of gives the address."""
    key = IPTV / "stand-in" / f"q{len(RADIO_URLS)}-{Path(rel.split('?')[0]).name}"
    RADIO_URLS[key.as_posix()] = SERVER.url(rel)
    return key


def write_list(name: str, entries: list[tuple[str, str, str]]) -> str:
    """A list under iptv/lists (title, group, address with {BASE}); its path from the server's root."""
    lines = ["#EXTM3U"]
    for title, group, url in entries:
        lines += [f'#EXTINF:-1 group-title="{group}",{title}', url]
    (IPTV / "lists" / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"iptv/lists/{name}"


SWITCH_LISTS = {
    "ts": [("TS One", "TS", "{BASE}/iptv/tslive/ch1.ts?n=1"), ("TS Two", "TS", "{BASE}/iptv/tslive/ch2.ts?n=2")],
    "hls": [("HLS One", "HLS", "{BASE}/live/hls/live/vod/index.m3u8?n=1"), ("HLS Two", "HLS", "{BASE}/live/hls/ts/v720/index.m3u8?n=2")],
    "dash": [("DASH One", "DASH", "{BASE}/dash-live/dash/live/vod/index.mpd?n=1"), ("DASH Two", "DASH", "{BASE}/dash-live/dash/num/index.mpd?n=2")],
    "radio": [("MP3", "Radio", "{BASE}/radio/mp3?burst=1"), ("AAC", "Radio", "{BASE}/radio/aac?burst=1")],
}  # the two channels of a kind share no segment (a cache kept from the first channel would flatter the second)


def shown_now(p) -> tuple[str, int | None, float | None]:
    """(what plays, pictures shown of it, its clock): VLC's rc status (its input), stats and get_time; Latheport's
    runner stats (path, shown, position)."""
    if isinstance(p, players.VLC):
        reply = p.command("status", until="status: returned")  # VLC 3: "...( new input: URL )... status: returned 0"
        inputs = re.findall(r"new input: (.*?) \)", reply)
        st = p.stats() or {}
        return (inputs[-1] if inputs else ""), st.get("displayed"), player_clock(p)
    st = p.raw_stats() or {}
    return str(st.get("path") or ""), st.get("shown"), st.get("position")


def iptv_switch(name: str, kind: str, switches: int) -> dict:
    """One launch on the two-channel list: the first channel up, then Next and back `switches` times, each timed
    from the command to the new channel's first picture (radio: to its clock at 1 s, less 1 s)."""
    rel = write_list(f"switch-{kind}.m3u8", SWITCH_LISTS[kind])
    p = ADAPTERS[name](iptv_path(f"{rel}?ct={M3U_TYPE}"))
    radio = kind == "radio"
    out: dict = {"samples_ms": [], "failed": 0}
    try:
        end = time.perf_counter() + 20
        while time.perf_counter() < end:
            p.check()
            _, shown, clock = shown_now(p)
            if (clock or 0) >= 2.0 if radio else (shown or 0) > 30:
                break
            time.sleep(0.05)
        else:
            return {"ok": False, "error": "the first channel never played in 20 s"}
        time.sleep(1.0)
        for k in range(switches):
            what = "next" if k % 2 == 0 else "prev"
            want = SWITCH_LISTS[kind][1 if what == "next" else 0][2].split("/", 3)[-1].replace("{BASE}", "")
            before = shown_now(p)
            t0 = time.perf_counter()
            if isinstance(p, players.VLC):
                p.command(what)
            else:
                p.send(what)
            got, last = None, t0  # last: when the poll before began (it saw no picture of the new channel yet)
            while time.perf_counter() < t0 + 15:
                began = time.perf_counter()
                path, shown, clock = shown_now(p)
                now = time.perf_counter()
                new = want in path  # VLC: its rc status names the input; Latheport: the runner's path
                if radio:
                    # the clock starts again at 0 on the new station (Latheport's: on the new address)
                    started = clock is not None and before[2] is not None and clock < before[2] - 0.5 and new
                    if started and clock is not None and clock >= 1.0:
                        got = now - t0 - 1.0
                        break
                else:
                    started = shown is not None and before[1] is not None and shown < before[1] and new
                    if started and shown and shown > 0:
                        # the first picture came between the poll before and this one: the counter places it
                        # (pictures at 30 a second), kept within those bounds (VLC's counter lags, then catches up)
                        got = min(now, max(last, now - (shown - 1) / 30.0)) - t0
                        break
                last = began
                time.sleep(0.01)
            if got is None:
                out["failed"] += 1
            elif got < 0:
                # radio: a clock that can't be right (1 s played sooner than 1 s after the command): not a sample
                out.setdefault("invalid", []).append(round(got * 1000, 1))
            else:
                out["samples_ms"].append(round(got * 1000, 1))
            time.sleep(2.0)
        out["ok"] = bool(out["samples_ms"])
        out.update(measure.summary(out["samples_ms"]))
    except players.PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        p.close()
        measure.pause_between()
    return out


def iptv_main(args) -> None:
    """13f: the IPTV lists against VLC: first picture on opening lists of 50 to 50,000 channels, CPU and memory with
    the big lists loaded, channel switch time (live MPEG-TS, HLS, DASH, radio)."""
    global SERVER
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    names = args.players.split(",")
    out_path = IPTV_OUT if args.out == OUT else args.out
    SERVER = netserve.Server(ROOT_M13)
    SERVER.start()
    results = {"scorecard": "M13 13f: IPTV lists over HTTP on 127.0.0.1 against VLC 3.0.24",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "settings": {"players": names, "runs": args.runs, "seconds": args.seconds, "switches": args.switches,
                            "list_type": M3U_TYPE, "server": "work/m13/netserve.py on 127.0.0.1, this process",
                            "order": "players take turns, the order flipping each list"},
               "open": {}, "steady": {}, "switch": {}}
    wall0 = time.perf_counter()
    try:
        if "controls" not in args.skip:
            print("controls", flush=True)
            c = reader_controls(psutil)
            # served as HLS's type, VLC doesn't open the list: recorded (each player)
            for n in names:
                r = measure.first_frame_once(ADAPTERS[n], iptv_path("iptv/lists/big50.m3u8"))
                c.append(measure.control(f"list_as_hls_type_opens_{n}", None if n.startswith("vlc") else r["ok"], r))
            results["controls"] = c
            measure.save(results, out_path)
        lists = ["big50", "big5000", "big50000"]
        for i, name in enumerate(lists):
            order = names if i % 2 == 0 else names[::-1]
            path = iptv_path(f"iptv/lists/{name}.m3u8?ct={M3U_TYPE}")
            if "open" not in args.skip:
                results["open"][name] = measure.launches(order, path, args.runs, measure.first_frame_once)
                print(f"open {name}", {n: results["open"][name][n].get("median_ms") for n in order}, flush=True)
            if "steady" not in args.skip and name != "big50":
                results["steady"][name] = {n: measure.steady(ADAPTERS[n], path, args.seconds, psutil, 30.0) for n in order}
                print(f"steady {name}", {n: (v.get("cpu_pct_of_one_core"), v.get("private_mb"))
                                         for n, v in results["steady"][name].items()}, flush=True)
            measure.save(results, out_path)
        if "switch" not in args.skip:
            for i, kind in enumerate(SWITCH_LISTS):
                order = names if i % 2 == 0 else names[::-1]
                results["switch"][kind] = {n: iptv_switch(n, kind, args.switches) for n in order}
                print(f"switch {kind}", {n: (r.get("median_ms"), r.get("failed"), r.get("error"))
                                         for n, r in results["switch"][kind].items()}, flush=True)
                measure.save(results, out_path)
        results["wall_seconds"] = round(time.perf_counter() - wall0)
        rows = []

        def row(what: str, vals: dict) -> None:
            r = {"what": what, **vals}
            for n in names:
                if n != "vlc" and "vlc" in names:
                    a, b = vals.get(n), vals.get("vlc")
                    r[f"{n}_vs_vlc"] = None if a is None or b is None else (
                        "tie" if abs(a - b) <= 0.1 * abs(b) else "win" if a < b else "loss")
            rows.append(r)
        for name, e in results["open"].items():
            row(f"{name}: first picture, ms (median)", {n: e[n].get("median_ms") for n in names})
        for name, e in results["steady"].items():
            row(f"{name}: CPU, % of one core", {n: e[n].get("cpu_pct_of_one_core") for n in names})
            row(f"{name}: memory, private MB", {n: e[n].get("private_mb") for n in names})
        for kind, e in results["switch"].items():
            row(f"switch {kind}: ms (median)", {n: e[n].get("median_ms") for n in names})
        results["table"] = rows
        summary: dict = {}
        for r in rows:
            print(r)
            for k, v in r.items():
                if k.endswith("_vs_vlc"):
                    s = summary.setdefault(k, {"win": 0, "tie": 0, "loss": 0, "not tested": 0})
                    s[v or "not tested"] += 1
        results["verdicts"] = summary
        measure.save(results, out_path)
        print("verdicts", json.dumps(summary), flush=True)
        print("saved", out_path)
    finally:
        set_server()
        SERVER.stop()

# ---- RTSP (13g) -------------------------------------------------------------------------------------------------------
RTSP_DIR = ROOT_M13 / "rtsp"
RTSP_OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m13-13g.json"
RTSP_FPS, RTSP_LOOP = 25, 64.0
RTSP_FREEZE_S = 1.0
RTSP_SRV = None


class RtspVLC(HttpVLC):
    """VLC 3.0.24 on the camera's address with RTP over the RTSP connection (--rtsp-tcp)."""
    extra_args = ("--rtsp-tcp",)


def rtsp_path(name: str, **opts) -> Path:
    """A stand-in path for the camera address rtsp://127.0.0.1:PORT/[opts/]name (url_of gives the address)."""
    key = RTSP_DIR / "rtsp" / f"r{len(RADIO_URLS)}-{name}"
    RADIO_URLS[key.as_posix()] = RTSP_SRV.url(name, **opts)
    return key


def rtsp_bar(area: tuple[int, int, int, int]):
    """A grab of the bar code strip at the top of the 16:9 picture fitted into the video area, and its size."""
    x, y, w, h = area
    s = min(w / 1280, h / 720)
    pw, ph = round(1280 * s), round(720 * s)
    px, py = x + (w - pw) // 2, y + (h - ph) // 2
    return measure.Grab(px, py, pw, int(ph * 80 / 720) + 2), pw, ph


def rtsp_watch(name: str, path: Path, seconds: float, psutil=None, clock: str = "cam") -> dict:
    """One launch on the camera: the frame numbers read off the screen for `seconds` from the first picture; each new
    frame's latency against the camera's clock; with psutil, CPU and memory from 3 s after the first picture."""
    import numpy as np
    from make13 import read_bar
    t0 = time.perf_counter()
    p = ADAPTERS[name](path)
    out: dict = {"ok": False}
    seen: list[tuple[float, int]] = []
    log: list[tuple[float, int | None]] = []
    grab = None
    try:
        area = p.video_rect(20.0)
        if area is None:
            raise players.PlayerError("no video area in 20 s")
        if getattr(p, "hwnd", 0):
            m12._fit_window(p.hwnd)
            area = p.video_rect(2.0)
        tp = measure.wait_picture(area, t0, 30.0, p.check)
        if tp is None:
            p.check()
            raise players.PlayerError("no picture in 30 s")
        out["first_ms"] = round(tp * 1000, 1)
        grab, pw, ph = rtsp_bar(p.video_rect(2.0))
        epoch = RTSP_SRV.epoch(clock)
        win = None
        start = time.perf_counter()
        last = None
        reads = unread = 0
        k = 0
        while time.perf_counter() < start + seconds:
            if psutil is not None and win is None and time.perf_counter() >= start + 3.0:
                win = measure.Window(p.pids, psutil)
            raw = grab.raw()
            t = time.perf_counter()
            a = np.frombuffer(raw, np.uint8).reshape(grab.h, grab.w, 4)
            g = 0.114 * a[:, :, 0] + 0.587 * a[:, :, 1] + 0.299 * a[:, :, 2]
            n = read_bar(g, pw, ph)            # the strip holds the bar code's rows (to 80 of 720)
            reads += 1
            log.append((t, n))
            if n is None:
                unread += 1
            elif n != last:
                seen.append((t, n))
                last = n
            k += 1
            if k % 100 == 0:
                p.check()
                if win is not None:
                    win.poll()
            time.sleep(0.003)
        if win is not None:
            out["steady"] = win.result()
        lat = []
        for t, n in seen:
            loops = round((t - epoch - n / RTSP_FPS) / RTSP_LOOP)
            lat.append(t - (epoch + loops * RTSP_LOOP + n / RTSP_FPS))
        gaps = [(seen[i][0], seen[i + 1][0] - seen[i][0]) for i in range(len(seen) - 1)]
        if seen:
            gaps.append((seen[-1][0], start + seconds - seen[-1][0]))
        fr = [(s, x) for s, x in gaps if x >= RTSP_FREEZE_S]
        span = (seen[-1][0] - seen[0][0]) if len(seen) > 1 else 0.0
        out.update(ok=True, reads=reads, unread=unread, frames=len(seen),
                   shown_share=round(len(seen) / max(1.0, span * RTSP_FPS + 1), 3) if span else None,
                   latency_median_ms=round(float(np.median(lat)) * 1000, 1) if lat else None,
                   latency_p95_ms=round(float(np.percentile(lat, 95)) * 1000, 1) if lat else None,
                   latency_worst_ms=round(max(lat) * 1000, 1) if lat else None,
                   latency_best_ms=round(min(lat) * 1000, 1) if lat else None,
                   freezes=len(fr), freeze_s=round(sum(x for _, x in fr), 3),
                   longest_gap_s=round(max((x for _, x in gaps), default=0.0), 3),
                   freezes_at_s=[(round(s - t0, 2), round(x, 2)) for s, x in fr][:20])
        if lat:
            out.update(healing(log, epoch, float(np.median(lat))))
        if hasattr(p, "raw_stats"):
            st = p.raw_stats() or {}
            out["stats"] = (st.get("hls") or {}).get("rtsp") or {k: st.get(k) for k in ("shown", "dropped", "position")}
    except players.PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        if grab is not None:
            grab.close()
        p.close()
        measure.pause_between()
    out["seen"] = [(round(t - t0, 4), n) for t, n in seen]
    out["t0"] = t0
    return out


RTSP_RIGHT = 8            # a read is the right frame within this many pictures of the one due (latency's spread)


def healing(log: list[tuple[float, int | None]], epoch: float, latency: float) -> dict:
    """The pictures a damaged picture takes to heal: every read of the bar code against the frame due at its time (the
    camera's clock, the run's median latency); an episode runs from a read that is not the right frame (unreadable,
    or more than RTSP_RIGHT pictures off: damaged, held or late) to the next read that is. Its length in pictures (at
    25 a second); one still open when the run ends is counted to the end and named."""
    loop = round(RTSP_LOOP * RTSP_FPS)
    eps: list[tuple[float, float]] = []
    start = None
    began = False                      # episodes count from the first right read (not the opening)
    for t, n in log:
        right = False
        if n is not None:
            due = (t - epoch - latency) * RTSP_FPS
            d = (n - due) % loop
            right = min(d, loop - d) <= RTSP_RIGHT
        if right:
            if start is not None:
                eps.append((start, t - start))
                start = None
            began = True
        elif began and start is None:
            start = t
    open_end = None
    if start is not None and log:
        open_end = round((log[-1][0] - start) * RTSP_FPS, 1)
        eps.append((start, log[-1][0] - start))
    pics = sorted(x * RTSP_FPS for _, x in eps)
    return {"heal_episodes": len(pics),
            "heal_median_pictures": round(pics[len(pics) // 2], 1) if pics else 0.0,
            "heal_worst_pictures": round(pics[-1], 1) if pics else 0.0,
            "heal_pictures": [round(x, 1) for x in pics],
            "heal_open_at_end_pictures": open_end,
            "wrong_share": round(sum(x for _, x in eps) / max(1e-9, log[-1][0] - log[0][0]), 4) if len(log) > 1 else None}


def loss_summary(runs: list[dict]) -> dict:
    """Several loss runs of one player: each run's freezes, longest gap and shown share, and the healing of all."""
    ok = [r for r in runs if r.get("ok")]
    if not ok:
        return {"ok": False, "runs": runs, "error": "; ".join(str(r.get("error")) for r in runs)}
    import statistics
    heal = sorted(x for r in ok for x in r.get("heal_pictures", []))
    return {"ok": True, "runs_ok": len(ok), "runs_failed": len(runs) - len(ok),
            "freezes_per_run": [r["freezes"] for r in ok],
            "freezes": round(statistics.mean(r["freezes"] for r in ok), 2),
            "freezes_total": sum(r["freezes"] for r in ok),
            "longest_gap_per_run_s": [r["longest_gap_s"] for r in ok],
            "longest_gap_s": max(r["longest_gap_s"] for r in ok),
            "longest_gap_median_s": statistics.median(r["longest_gap_s"] for r in ok),
            "shown_share_per_run": [r.get("shown_share") for r in ok],
            "shown_share": statistics.median(r.get("shown_share") or 0.0 for r in ok),
            "heal_episodes": len(heal),
            "heal_median_pictures": heal[len(heal) // 2] if heal else 0.0,
            "heal_worst_pictures": heal[-1] if heal else 0.0,
            "wrong_share_per_run": [r.get("wrong_share") for r in ok],
            "runs": runs}


def rtsp_recovery(name: str, path: Path, seconds: float, dropid: str) -> dict:
    """The recovery run: the drop's time from the server's log; the gap on the screen that holds it."""
    r = rtsp_watch(name, path, seconds)
    drops = [e for e in RTSP_SRV.log if e.get("kind") == "session end" and e.get("why") == "dropped by the server"
             and e["t"] >= r["t0"]]
    out = {k: v for k, v in r.items() if k not in ("seen", "t0")}
    if not r.get("ok"):
        return out
    if not drops:
        return dict(out, recovered=None, note="the server never dropped the connection in the run (not tested)")
    td = drops[0]["t"]
    seen = [(r["t0"] + t, n) for t, n in r["seen"]]
    before = [t for t, _ in seen if t <= td]
    after = [t for t, _ in seen if t > td + 0.05]
    out["drop_at_s"] = round(td - r["t0"], 2)
    if not after:
        return dict(out, recovered=False, recovery_s=None)
    return dict(out, recovered=True, recovery_s=round(after[0] - (before[-1] if before else td), 3),
                drop_to_picture_s=round(after[0] - td, 3))


def rtsp_main(args) -> None:
    """13g: the camera over RTSP against VLC (--rtsp-tcp): first picture, latency, CPU, memory, freezes under loss,
    recovery from a dropped connection; reelport and Latheport over UDP too."""
    global RTSP_SRV
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    import rtspserve
    names = args.players.split(",")
    ours = [n for n in names if not n.startswith("vlc")]
    out_path = RTSP_OUT if args.out == OUT else args.out
    ADAPTERS["vlc"] = players.ADAPTERS["vlc"] = RtspVLC
    RTSP_SRV = rtspserve.RtspServer(RTSP_DIR)
    RTSP_SRV.start()
    results = {"scorecard": "M13 13g: an RTSP camera on 127.0.0.1 against VLC 3.0.24",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "settings": {"players": names, "runs": args.runs, "seconds": args.rtsp_seconds,
                            "recovery_seconds": args.recovery_seconds, "freeze_s": RTSP_FREEZE_S,
                            "vlc_args": list(RtspVLC.extra_args),
                            "server": "work/m13/rtspserve.py on 127.0.0.1, this process (FFmpeg's publish replayed)",
                            "stream": "cam: 1280x720 H.264 25 fps (keyframe every 2 s, no B-frames) and AAC",
                            "order": "players take turns, the order flipping each run"},
               "first": {}, "watch": {}, "loss": {}, "recovery": {}}
    vlc_udp = "VLC over UDP opens its sockets on every interface (not allowed here): not tested"
    wall0 = time.perf_counter()

    def sets(i: int) -> list[tuple[str, list[str], dict]]:
        order = names if i % 2 == 0 else names[::-1]
        return [("tcp", order, {}), ("udp", [n for n in order if n in ours], {"tcp": "refuse"})]
    try:
        if "controls" not in args.skip:
            print("controls", flush=True)
            c = reader_controls(psutil)
            if "reelport" in ours:
                base = rtsp_watch("reelport", rtsp_path("cam"), 20.0)
                late = rtsp_watch("reelport", rtsp_path("cam", delay=200), 20.0)
                b, d = base.get("latency_median_ms"), late.get("latency_median_ms")
                c.append(dict(measure.control("delay_200_ms_reads_200_ms_more", None if b is None or d is None
                                              else 150 <= d - b <= 250, f"{b} -> {d} ms, want +150..250"),
                              run={"base": {k: v for k, v in base.items() if k not in ("seen", "t0")},
                                   "delay": {k: v for k, v in late.items() if k not in ("seen", "t0")}}))
                st = rtsp_watch("reelport", rtsp_path("cam", stop=8, stopfor=3, stopid=f"m13ctl{time.time_ns()}"), 20.0)
                c.append(dict(measure.control("camera_silent_3_s_shows_a_freeze", None if not st.get("ok") else
                                              st["longest_gap_s"] >= 2.5,
                                              f"longest gap {st.get('longest_gap_s')} s, want 2.5 or more"),
                              run={k: v for k, v in st.items() if k not in ("seen", "t0")}))
            results["controls"] = c
            for x in c:
                print("  ", x["name"], x["status"], x["detail"], flush=True)
            measure.save(results, out_path)
        for i, (tr, order, opts) in enumerate(sets(0)):
            if "first" not in args.skip:
                path = rtsp_path("cam", fresh=1, **opts)
                results["first"][tr] = measure.launches(order, path, args.runs, measure.first_frame_once)
                print(f"first {tr}", {n: results["first"][tr][n].get("median_ms") for n in order}, flush=True)
                measure.save(results, out_path)
        for i, (tr, order, opts) in enumerate(sets(1)):
            if "watch" not in args.skip:
                results["watch"][tr] = {}
                for n in order:
                    r = rtsp_watch(n, rtsp_path("cam", **opts), args.rtsp_seconds, psutil)
                    results["watch"][tr][n] = {k: v for k, v in r.items() if k not in ("seen", "t0")}
                    print(f"watch {tr} {n}", {k: r.get(k) for k in ("first_ms", "latency_median_ms", "latency_worst_ms",
                                                                    "freezes", "error")},
                          (r.get("steady") or {}).get("cpu_pct_of_one_core"), (r.get("steady") or {}).get("private_mb"),
                          flush=True)
                    measure.save(results, out_path)
        if "loss" not in args.skip:
            # args.loss_runs rounds, VLC in the first args.loss_vlc_runs of them; the transports and the players take
            # turns, the order flipping each round
            raw: dict = {"tcp": {}, "udp": {}}
            results["settings"]["loss"] = {"runs": args.loss_runs, "vlc_runs": args.loss_vlc_runs,
                                           "seconds": args.loss_seconds or args.rtsp_seconds, "loss": 0.01,
                                           "reorder": 0.01, "right_within_pictures": RTSP_RIGHT}
            for i in range(args.loss_runs):
                for tr, order, opts in (sets(i) if i % 2 == 0 else sets(i)[::-1]):
                    for n in order:
                        if n.startswith("vlc") and i >= args.loss_vlc_runs:
                            continue
                        r = rtsp_watch(n, rtsp_path("cam", loss=0.01, reorder=0.01, **opts),
                                       args.loss_seconds or args.rtsp_seconds)
                        raw[tr].setdefault(n, []).append({k: v for k, v in r.items() if k not in ("seen", "t0")})
                        print(f"loss {i + 1} {tr} {n}", {k: r.get(k) for k in ("freezes", "longest_gap_s", "shown_share",
                                                                             "heal_median_pictures",
                                                                             "heal_worst_pictures", "error")},
                              flush=True)
                        results["loss"] = {t: {m: loss_summary(v) for m, v in d.items()} for t, d in raw.items()}
                        measure.save(results, out_path)
        for i, (tr, order, opts) in enumerate(sets(1)):
            if "recovery" not in args.skip:
                results["recovery"][tr] = {}
                for n in order:
                    did = f"m13{n}{tr}{time.time_ns()}"
                    r = rtsp_recovery(n, rtsp_path("cam", drop=10, dropid=did, **opts), args.recovery_seconds, did)
                    results["recovery"][tr][n] = r
                    print(f"recovery {tr} {n}", {k: r.get(k) for k in ("recovered", "recovery_s", "error", "note")},
                          flush=True)
                    measure.save(results, out_path)
        results["wall_seconds"] = round(time.perf_counter() - wall0)
        rows = []

        def row(what: str, vals: dict, slack: float = 0.0, higher: bool = False) -> None:
            r = {"what": what, **vals}
            for n in ours:
                if "vlc" in names:
                    a, b = vals.get(n), vals.get("vlc")
                    r[f"{n}_vs_vlc"] = None if a is None or b is None or isinstance(a, str) or isinstance(b, str) else (
                        "tie" if abs(a - b) <= max(0.1 * abs(b), slack) else "win" if (a > b if higher else a < b)
                        else "loss")
            rows.append(r)

        def val(part: str, tr: str, n: str, key: str, sub: str | None = None):
            if tr == "udp" and n.startswith("vlc"):
                return "not tested"
            e = results[part].get(tr, {}).get(n)
            if e is None:
                return None
            if part == "first":
                return e.get("median_ms")
            return (e.get(sub) or {}).get(key) if sub else e.get(key)
        for tr in ("tcp", "udp"):
            row(f"{tr}: first picture, ms (median)", {n: val("first", tr, n, "") for n in names})
            row(f"{tr}: latency on screen, ms (median)", {n: val("watch", tr, n, "latency_median_ms") for n in names}, 20)
            row(f"{tr}: latency on screen, ms (worst)", {n: val("watch", tr, n, "latency_worst_ms") for n in names}, 20)
            row(f"{tr}: CPU, % of one core", {n: val("watch", tr, n, "cpu_pct_of_one_core", "steady") for n in names})
            row(f"{tr}: memory, private MB", {n: val("watch", tr, n, "private_mb", "steady") for n in names})
            row(f"{tr}: freezes over 1 s, 1 % loss and reordering", {n: val("loss", tr, n, "freezes") for n in names}, 0.5)
            row(f"{tr}: longest gap, s, 1 % loss and reordering", {n: val("loss", tr, n, "longest_gap_s") for n in names}, 0.1)
            row(f"{tr}: shown share, 1 % loss and reordering (median of the runs)",
                {n: val("loss", tr, n, "shown_share") for n in names}, 0.02, higher=True)
            row(f"{tr}: pictures to heal, 1 % loss and reordering (median)",
                {n: val("loss", tr, n, "heal_median_pictures") for n in names}, 2)
            row(f"{tr}: pictures to heal, 1 % loss and reordering (worst)",
                {n: val("loss", tr, n, "heal_worst_pictures") for n in names}, 5)
            rec = {}
            for n in names:
                v = val("recovery", tr, n, "recovery_s")
                e = results["recovery"].get(tr, {}).get(n) or {}
                rec[n] = v if v is not None or not e.get("ok") else (float(args.recovery_seconds) if e.get("recovered") is False else None)
            row(f"{tr}: recovery after a dropped connection, s (the run's length when never)", rec, 0.1)
        results["table"] = rows
        summary: dict = {}
        for r in rows:
            print(r)
            for k, v in r.items():
                if k.endswith("_vs_vlc"):
                    s = summary.setdefault(k, {"win": 0, "tie": 0, "loss": 0, "not tested": 0})
                    s[v or "not tested"] += 1
        results["verdicts"] = summary
        results["not_tested"] = vlc_udp
        measure.save(results, out_path)
        print("verdicts", json.dumps(summary), flush=True)
        print("saved", out_path)
    finally:
        RTSP_SRV.stop()


# ---- controls -------------------------------------------------------------------------------------------------------
def reader_controls(psutil) -> list[dict]:
    out = []
    idle = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil)
    out.append(measure.control("cycles_idle_process_near_0", idle["cpu_pct_of_one_core"] < 2.0,
                               f"{idle['cpu_pct_of_one_core']}% of a core, want < 2"))
    busy = measure.cpu_of(measure.helper("while True: pass"), psutil)
    out.append(measure.control("cycles_busy_loop_near_100", 90.0 <= busy["cpu_pct_of_one_core"] <= 110.0,
                               f"{busy['cpu_pct_of_one_core']}% of a core, want 90..110"))
    base = measure.cpu_of(measure.helper("import time; time.sleep(30)"), psutil, 0.5)["private_mb"]
    alloc = measure.cpu_of(measure.helper("import time; b = bytearray(200 * 2 ** 20); b[::4096] = b'x' * "
                                          "len(b[::4096]); time.sleep(30)"), psutil, 1.0)["private_mb"]
    out.append(measure.control("uss_reads_200_mb_allocation", 190 <= alloc - base <= 215,
                               f"{alloc - base:.1f} MB above an idle process, want 190..215"))
    return out


def stall_controls(names: list[str], seconds: float) -> list[dict]:
    path = HTTP / "h264-start.mp4"
    out = []
    for n in names:
        r = stall_run(n, path, CONTROL_FACTOR, seconds)
        ok = None if not r.get("ok") else r["stalls"] >= 1
        out.append(dict(measure.control(f"throttle_below_bitrate_stalls_{n}", ok,
                                        f"{r.get('stalls')} stalls ({r.get('stall_s')} s) at {CONTROL_FACTOR}x the "
                                        f"bit rate, want 1 or more" if r.get("ok") else r.get("error")), run=r))
    return out


def drop_control(seconds: float) -> dict:
    """With resuming turned off, the drop at 30 % must stop playback: frozen to the end of the run, or ended by the
    player's error that the connection was lost after its first picture and the server's drop (a run that never got
    to play, or never reached the drop, is "not tested")."""
    r = drop_run("reelport-noreconnect", HTTP / "h264-start.mp4", seconds)
    lost = "connection was lost" in str(r.get("error") or "") and r.get("first_ms") is not None and r.get("drop_at") is not None
    if not r.get("ok"):
        ok = True if lost else None
    else:
        ok = None if r.get("resumed") is None else (r["stopped"] and not r["resumed"])
    detail = (f"stopped with the player's error: {r.get('error')}" if lost else r.get("error")) if not r.get("ok") \
        else f"resumed {r.get('resumed')}, stopped {r.get('stopped')}, want stopped"
    return dict(measure.control("drop_without_recovery_stops", ok, detail), run=r)


# ---- the table --------------------------------------------------------------------------------------------------------
LOWER_BETTER = ("first_ms", "cpu", "private_mb", "dropped", "seek_ms", "stalls_2x_s", "stalls_1.2x_s", "recovery_s")


def verdict(a, b, key: str) -> str | None:
    """b (reelport or Latheport) against a (VLC): win, tie or loss; ties within 10 % (and 1 for counts, 0.1 s for
    stall seconds)."""
    if a is None or b is None:
        return None
    slack = {"dropped": 1, "stalls_2x_s": 0.1, "stalls_1.2x_s": 0.1, "recovery_s": 0.1, "throttle_stall_s": 0.1,
             "live_stall_s": 0.1, "live_latency_s": 0.25}.get(key, 0.0)
    if abs(b - a) <= max(0.1 * abs(a), slack):
        return "tie"
    return "win" if b < a else "loss"


def table(files: dict, names: list[str]) -> list[dict]:
    rows = []
    for fname, e in files.items():
        row = {"file": fname}
        for n in names:
            ff = e.get("first", {}).get(n, {})
            st = e.get("steady", {}).get(n, {})
            sk = (e.get("seek", {}).get("players", {}).get(n, {}) or {}).get("summary", {})
            fr = st.get("frames") if isinstance(st.get("frames"), dict) else {}
            s2 = e.get("stalls", {}).get(n, {}).get("2.0", {})
            s12 = e.get("stalls", {}).get(n, {}).get("1.2", {})
            dr = e.get("drop", {}).get(n, {})
            row[n] = {"first_ms": ff.get("median_ms"), "cpu": st.get("cpu_pct_of_one_core"),
                      "private_mb": st.get("private_mb"), "dropped": fr.get("dropped_or_late"),
                      "seek_ms": sk.get("seek_median_ms"),
                      "stalls_2x": s2.get("stalls"), "stalls_2x_s": s2.get("stall_s"),
                      "stalls_1.2x": s12.get("stalls"), "stalls_1.2x_s": s12.get("stall_s"),
                      "resumed": dr.get("resumed"), "recovery_s": dr.get("recovery_s"),
                      "open_error": (e.get("open", {}).get(n) or {}).get("error")}
        for us in ("reelport", "latheport"):
            if us in names:
                for them in ("vlc", "vlc-sw"):
                    if them in names:
                        row[f"{us}_vs_{them}"] = {k: verdict(row[them][k], row[us][k], k) for k in LOWER_BETTER}
        rows.append(row)
    return rows


def print_table(rows: list[dict], names: list[str]) -> None:
    keys = ("first_ms", "cpu", "private_mb", "dropped", "seek_ms", "stalls_2x", "stalls_2x_s", "stalls_1.2x",
            "stalls_1.2x_s", "resumed", "recovery_s")
    for r in rows:
        print(r["file"])
        for n in names:
            print(f"   {n:10} " + " ".join(f"{k}={r[n][k]}" for k in keys)
                  + (f" OPEN: {r[n]['open_error']}" if r[n]["open_error"] else ""))
        for k, v in r.items():
            if k.endswith(("_vs_vlc", "_vs_vlc-sw")):
                print(f"   {k}: " + " ".join(f"{a}={b}" for a, b in v.items() if b))


# ---- main -------------------------------------------------------------------------------------------------------------
def main() -> None:
    global SERVER
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--players", default="vlc,vlc-sw,reelport,latheport")
    ap.add_argument("--baseline", action="store_true", help="13a: players other than VLC are only tried once a file")
    ap.add_argument("--runs", type=int, default=3, help="timed first-picture launches per player")
    ap.add_argument("--seek-runs", type=int, default=2)
    ap.add_argument("--seconds", type=int, default=10)
    ap.add_argument("--stall-seconds", type=float, default=22.0)
    ap.add_argument("--drop-seconds", type=float, default=32.0)
    ap.add_argument("--only", default="")
    ap.add_argument("--skip", default="", help="controls, first, steady, seek, stalls, drop")
    ap.add_argument("--stall-players", default="vlc,reelport", help="players measured for stalls and drops")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--part", default="http", help="http (13a/13b: web files), hls (13c), dash (13d), radio (13e), iptv (13f) or rtsp (13g)")
    ap.add_argument("--live-seconds", type=float, default=25.0)
    ap.add_argument("--stations", default="mp3,aac,opus", help="13e: the radio stations measured")
    ap.add_argument("--title-seconds", type=float, default=22.0, help="13e: the title run's length")
    ap.add_argument("--drop-at", type=float, default=8.0, help="13e: the station drops the connection after this")
    ap.add_argument("--steady-seconds", type=float, default=60.0, help="13e: the underrun run's length")
    ap.add_argument("--switches", type=int, default=6, help="13f: channel switches a list")
    ap.add_argument("--rtsp-seconds", type=float, default=60.0, help="13g: the watch and loss runs' length")
    ap.add_argument("--recovery-seconds", type=float, default=30.0, help="13g: the recovery run's length")
    ap.add_argument("--loss-runs", type=int, default=1, help="13g: loss runs a player and transport")
    ap.add_argument("--loss-vlc-runs", type=int, default=1, help="13g: of those, the ones VLC takes part in")
    ap.add_argument("--loss-seconds", type=float, default=0.0, help="13g: a loss run's length (0: --rtsp-seconds)")
    args = ap.parse_args()
    if args.part == "iptv":
        iptv_main(args)
        return
    if args.part == "rtsp":
        rtsp_main(args)
        return
    if args.part == "radio":
        radio_main(args)
        return
    if args.part in ("hls", "dash"):
        hls_main(args, args.part)
        return
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    MANIFEST.update(json.loads((HTTP / "manifest.json").read_text(encoding="utf-8"))["files"])
    for e in MANIFEST.values():
        e["kind"] = "video" if any(s["codec_type"] == "video" for s in e["streams"]) else "sound"
    names = args.players.split(",")
    vlcs = [n for n in names if n.startswith("vlc")]
    ours = [n for n in names if not n.startswith("vlc")]
    measured = names if not args.baseline else vlcs
    stall_names = [n for n in args.stall_players.split(",") if n in measured]
    SERVER = netserve.Server(HTTP)
    SERVER.start()
    results = {"scorecard": "M13 13a/13b: web files over HTTP on 127.0.0.1 against VLC 3.0.24",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "settings": {"players": names, "measured": measured, "baseline": args.baseline, "runs": args.runs,
                            "seek_runs": args.seek_runs, "seconds": args.seconds, "stall_seconds": args.stall_seconds,
                            "drop_seconds": args.drop_seconds, "stall_s": STALL_S, "stall_factors": STALL_FACTORS,
                            "control_factor": CONTROL_FACTOR, "drop_at": DROP_AT, "drop_factor": DROP_FACTOR,
                            "resume_past_s": RESUME_PAST_S, "stall_players": stall_names,
                            "server": "work/m13/netserve.py on 127.0.0.1, this process; rate per connection",
                            "order": "players take turns, the order flipping each run and file"},
               "files": {}}
    try:
        if "controls" not in args.skip:
            print("controls", flush=True)
            results["controls"] = reader_controls(psutil)
            results["controls"] += stall_controls(stall_names, args.stall_seconds)
            if "reelport" in measured:
                results["controls"].append(drop_control(args.drop_seconds))
            else:
                results["controls"].append(measure.control("drop_without_recovery_stops", None,
                                                           "reelport not measured (it can't open an address yet)"))
            for c in results["controls"]:
                print("  ", c["name"], c["status"], c["detail"], flush=True)
            measure.save(results, args.out)
        files = [n for n in MANIFEST if not args.only or any(o in n for o in args.only.split(","))]
        wall0 = time.perf_counter()
        for i, fname in enumerate(files):
            path = HTTP / fname
            video = MANIFEST[fname]["kind"] == "video"
            print(f"[{i + 1}/{len(files)}] {fname}", flush=True)
            entry: dict = {"what": MANIFEST[fname]["what"], "bitrate_bps": MANIFEST[fname]["bitrate_bps"],
                           "size": MANIFEST[fname]["size"]}
            if args.baseline and ours:
                entry["open"] = {n: open_once(n, path) for n in ours}
                print("   open", {n: (r["ok"], r.get("error")) for n, r in entry["open"].items()}, flush=True)
            order = measured if i % 2 == 0 else measured[::-1]
            if video and "first" not in args.skip:
                entry["first"] = measure.launches(order, path, args.runs, measure.first_frame_once)
            if "steady" not in args.skip:
                fps = None
                v = next((s for s in MANIFEST[fname]["streams"] if s["codec_type"] == "video"), None)
                if v and v.get("r_frame_rate"):
                    a, b = v["r_frame_rate"].split("/")
                    fps = float(a) / float(b)
                set_server()
                entry["steady"] = {}
                for n in order:
                    t0 = time.perf_counter()
                    entry["steady"][n] = measure.steady(ADAPTERS[n], path, args.seconds, psutil, fps)
                    entry["steady"][n]["server"] = server_summary(fname, t0)
            if video and "seek" not in args.skip:
                set_server()
                entry["seek"] = m12.seek_part(tuple(measured), path, args.seek_runs, i)
            if video and "stalls" not in args.skip and stall_names:
                entry["stalls"] = {n: {} for n in stall_names}
                for f in STALL_FACTORS:
                    for n in (stall_names if i % 2 == 0 else stall_names[::-1]):
                        entry["stalls"][n][str(f)] = stall_run(n, path, f, args.stall_seconds)
            if video and "drop" not in args.skip and stall_names:
                entry["drop"] = {n: drop_run(n, path, args.drop_seconds)
                                 for n in (stall_names if i % 2 == 0 else stall_names[::-1])}
            set_server()
            results["files"][fname] = entry
            row = table({fname: entry}, measured + ([n for n in ours if n not in measured]))[0]
            print_table([row], measured + [n for n in ours if n not in measured])
            measure.save(results, args.out)
        results["wall_seconds"] = round(time.perf_counter() - wall0)
        results["table"] = table(results["files"], names)
        summary = {}
        for row in results["table"]:
            for k, v in row.items():
                if k.endswith(("_vs_vlc", "_vs_vlc-sw")):
                    s = summary.setdefault(k, {"win": 0, "tie": 0, "loss": 0, "not tested": 0})
                    for x in v.values():
                        s[x or "not tested"] += 1
        results["verdicts"] = summary
        measure.save(results, args.out)
        print("verdicts", json.dumps(summary), flush=True)
        print("saved", args.out)
    finally:
        SERVER.stop()


if __name__ == "__main__":
    main()
