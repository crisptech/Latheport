"""M12 stage 12a: the baseline for the codecs reelport can't decode yet. For each file of the M12 corpus
(work/m12/make_corpus.py, %TEMP%/m12-corpus): which decoder VLC 3.0.24 picks with its defaults (graphics card or
software), then VLC with its defaults and VLC with hardware decoding off, taking turns:

  first frame  from starting the player with the file to a picture in its video area (measure.first_frame_once),
               --runs timed launches each after one untimed one, the order flipping each run
  steady       CPU (cycle counts, % of one core) and private memory of the process tree over --seconds from 3 s
               in, and VLC's own shown / dropped-or-late counts
and FFmpeg's decode speed (decode only, to the null muxer, 1 thread and 8 threads; frames per second).

    python benchmarks/scorecard/m12.py [--runs 3] [--seconds 10] [--only vob,xvid] [--skip controls]
        [--out benchmarks/scorecard/results/m12-baseline.json]

Controls (measure.run_controls' readers as m6avi uses them): the CPU and memory readers must see a busy process
apart from an idle one. A file VLC can't show is written down as "not played" with its message.

Stage 12b: --players vlc,reelport measures reelport with its FFmpeg fallback (the decoder for every one of these
files) against VLC with its defaults, the same way, taking turns: reelport runs in a Python process of its own (the
base interpreter, not the venv's launcher; reelport.dll from the repository's build, FFmpeg's path found as
Latheport's quickplay.py finds it) with a window of its own at the same spot and size, muted (the sound decoded and
written to the device at volume 0, as VLC's --gain=0). Its memory and CPU are the whole job: the runner and the
FFmpeg processes reelport starts (one for the video, one for the sound); the processes seen are written down.
Dropped: rp_stats' "dropped" (pictures never shown); "late" (shown, but after their time) is kept in raw.

    python benchmarks/scorecard/m12.py --players vlc,reelport --skip diagnosis,ffmpeg
        --out benchmarks/scorecard/results/m12-12b.json

Stage 12b-4, seek (skip it with --skip seek; first and steady skip the parts above): how long a seek takes, asked
while playing, until its picture is on the screen, read from outside by screen capture for both players. Per file
three targets near 50 %, 25 % and 75 % (whole seconds, moved off keyframes so the player decodes forward), one
untimed launch per player first (it runs the idle control), then --runs launches per player taking turns. VLC is
asked over its rc interface ("seek N", its default settings otherwise); reelport through the runner's stdin
(Player.seek, exact, as Latheport's timeline click). The picture rectangle is captured every ~12 ms and each capture
is named against FFmpeg's own decode (SeekReference: grayscale thumbnails, compared on the grey pixels that change,
the time code boxes and text). A landing is a named frame that is a jump from playing on, from 3 s before to 1 s
after the target; seek ms is to the last landing (an exact seek after its preview), target ms to the first frame at
or after the target. Controls: each landing against the frame 5 s away must not match; an idle window, with no seek
asked and playback running through a target 1.5 s ahead, must give no landing.

    python benchmarks/scorecard/m12.py --players vlc,reelport --skip controls,diagnosis,first,steady,ffmpeg
        --out benchmarks/scorecard/results/m12-12b4-seek.json

Stage 12c-1: reelport decodes MPEG-2 4:2:0 on the graphics card itself. "reelport-ffmpeg" is the same reelport.dll
with the card's MPEG-2 decoder hidden (flag 1 << 18), so those files take the 12b FFmpeg path: the before, run in
the same turns as the after.

    python benchmarks/scorecard/m12.py --players vlc,reelport,reelport-ffmpeg --only mpeg2-dvd-576i,mpeg2-dvd-480p,
        mpeg2-1080i,mpeg2-1080p.mkv --skip controls,diagnosis,ffmpeg --out benchmarks/scorecard/results/m12-12c1.json

Stage 12d: reelport decodes VP8 on the processor itself (on by default). "reelport-vp8-ffmpeg" is the same
reelport.dll with reelport's VP8 decoder turned off (REELPORT_TEST_VP8=ffmpeg), so VP8 takes the 12b FFmpeg path;
"reelport-vp8-before" is a build kept in %TEMP%/m12-12d/before (VP8 always on 4 threads), for the adaptive threads.

    python benchmarks/scorecard/m12.py --players vlc,reelport,reelport-vp8-ffmpeg --only vp8-1080p,vp8-alpha
        --skip controls,diagnosis,ffmpeg --out benchmarks/scorecard/results/m12-12d.json

Stage 12f: reelport's own VP9 decoder on the processor. "reelport-vp9-own" is reelport.dll with REELPORT_TEST_VP9=own
(its own decoder, the graphics card left out), "reelport-vp9-ffmpeg" the same with REELPORT_TEST_VP9=ffmpeg (VP9
through FFmpeg, the 12b path), "reelport-vp9-own-4" its own decoder on 4 threads always (REELPORT_TEST_VP9_THREADS=4)
instead of 4 only while behind, against VLC with software decoding (vlc-sw).

    python benchmarks/scorecard/m12.py --players vlc-sw,reelport-vp9-own,reelport-vp9-own-4,reelport-vp9-ffmpeg
        --only vp9-1080p,vp9-10bit-1080p,vp9-alpha --skip controls,diagnosis,ffmpeg
        --out benchmarks/scorecard/results/m12-12f.json

Stage 12f, AV1: reelport's own AV1 decoder on the processor, the same way. "reelport-av1-own" (REELPORT_TEST_AV1=own),
"reelport-av1-own-4" (and REELPORT_TEST_AV1_THREADS=4: 4 threads always), "reelport-av1-ffmpeg"
(REELPORT_TEST_AV1=ffmpeg: AV1 through FFmpeg), against VLC with software decoding (vlc-sw: dav1d).
"reelport-av1-own-sync" is the build that decoded AV1 on the player's own thread, against the decoder on a thread
of its own (the units on their way while the pictures waiting are shown).

    python benchmarks/scorecard/m12.py --players vlc-sw,reelport-av1-own,reelport-av1-own-4,reelport-av1-ffmpeg
        --only av1-1080p,av1-10bit-1080p,av1-720p --skip controls,diagnosis,ffmpeg
        --out benchmarks/scorecard/results/m12-12f-av1.json

Stage 12f, HEVC: reelport's own HEVC decoder on the processor, the same way. "reelport-hevc-own"
(REELPORT_TEST_HEVC=own: the graphics card left out), "reelport-hevc-own-4" (and REELPORT_TEST_HEVC_THREADS=4: 4
threads always), "reelport-hevc-ffmpeg" (REELPORT_TEST_HEVC=ffmpeg: HEVC through FFmpeg), against VLC with software
decoding (vlc-sw: FFmpeg's hevc decoder inside VLC).

    python benchmarks/scorecard/m12.py --players vlc-sw,reelport-hevc-own,reelport-hevc-own-4,reelport-hevc-ffmpeg
        --only hevc-1080p,hevc-10bit-1080p,hevc-720p --skip controls,diagnosis,ffmpeg
        --out benchmarks/scorecard/results/m12-12f-hevc.json
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
from pathlib import Path


def runner(path: str) -> int:
    """The reelport side (--runner FILE): opens FILE in reelport's window at the scorecard's spot and size, muted,
    then answers stdin: "stats" (STATS {rp_stats}), "seek SECONDS" (no answer), "quit". Prints HWND n once the
    window is there and
    "STATE error TEXT" when the file stops on an error. Imports only what Latheport's own first moment does."""
    import threading

    import reelport as rp

    from latheport.quickplay import find_ffmpeg
    ff = find_ffmpeg()
    if ff:
        rp.set_ffmpeg(ff)
    p = rp.Player(path, rect=(100, 100, 1280, 720), muted=True, flags=int(os.environ.get("M12_RUNNER_FLAGS", "0")))
    print("HWND", p.window, flush=True)

    def watch() -> None:
        while not p.closed:
            if p.state == rp.State.ERROR:
                print("STATE error", flush=True)
                return
            time.sleep(0.05)
    threading.Thread(target=watch, daemon=True).start()
    for line in sys.stdin:
        cmd = line.strip()
        if cmd == "stats":
            print("STATS " + json.dumps(p.stats()), flush=True)
        elif cmd.startswith("seek "):
            p.seek(float(cmd.split()[1]))       # exact, as a click on Latheport's timeline
        elif cmd == "quit":
            break
    p.close()
    return 0


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "--runner":
    raise SystemExit(runner(sys.argv[2]))

import argparse
import datetime
import subprocess
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))

import m6
import m6sound
import measure
import numpy as np
import players

ROOT = players.ROOT
CORPUS = Path(os.environ["TEMP"]) / "m12-corpus"
OUT = ROOT / "benchmarks" / "scorecard" / "results" / "m12-baseline.json"
NAMES = ("vlc", "vlc-sw")
SEEN: set[str] = set()  # the names of the processes in reelport's job while measured (steady)


class ReelportFallback(players.Player):
    """reelport with FFmpeg's path set (stage 12b): the runner above, driven over stdin and stdout."""
    name = "reelport"
    version = "0.0.1 (12b: FFmpeg fallback)"
    reports_stats = True
    sound_only = "not measured here"

    flags = 0
    dll = ""  # another reelport.dll (REELPORT_DLL), for a build before
    vp8 = ""  # REELPORT_TEST_VP8 for the runner ("own", "ffmpeg"); empty: as this script's environment says
    vp9 = ""  # REELPORT_TEST_VP9 for the runner ("own", "gpu", "ffmpeg"); empty: as this script's environment says
    vp9_threads = ""  # REELPORT_TEST_VP9_THREADS for the runner (its own decoder on that many threads always)
    av1 = ""  # REELPORT_TEST_AV1 for the runner ("own", "gpu", "ffmpeg"); empty: as this script's environment says
    av1_threads = ""  # REELPORT_TEST_AV1_THREADS for the runner (its own decoder on that many threads always)
    mpeg2 = ""  # REELPORT_TEST_MPEG2 for the runner ("own": the graphics card left out)
    hevc = ""  # REELPORT_TEST_HEVC for the runner ("own", "gpu", "ffmpeg"); empty: as this script's environment says
    hevc_threads = ""  # REELPORT_TEST_HEVC_THREADS for the runner (its own decoder on that many threads always)

    def __init__(self, path: Path):
        super().__init__(path)
        exe, env = players.python()
        env["M12_RUNNER_FLAGS"] = str(self.flags)
        if self.dll:
            env["REELPORT_DLL"] = self.dll
        if self.vp8:
            env["REELPORT_TEST_VP8"] = self.vp8
        if self.vp9:
            env["REELPORT_TEST_VP9"] = self.vp9
        if self.vp9_threads:
            env["REELPORT_TEST_VP9_THREADS"] = self.vp9_threads
        if self.av1:
            env["REELPORT_TEST_AV1"] = self.av1
        if self.av1_threads:
            env["REELPORT_TEST_AV1_THREADS"] = self.av1_threads
        if self.hevc:
            env["REELPORT_TEST_HEVC"] = self.hevc
        if self.mpeg2:
            env["REELPORT_TEST_MPEG2"] = self.mpeg2
        if self.hevc_threads:
            env["REELPORT_TEST_HEVC_THREADS"] = self.hevc_threads
        import reelport  # editable installs are found through .pth files, which PYTHONPATH doesn't read
        env["PYTHONPATH"] = os.pathsep.join([env["PYTHONPATH"], str(Path(reelport.__file__).parents[1]), str(ROOT)])
        self.proc, self.job = players.start([exe, os.path.abspath(__file__), "--runner", str(self.path)],
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                            env=env, text=True, bufsize=1, creationflags=players.DETACHED_PROCESS,
                                            cwd=str(players.WORK))
        self.lines: list[str] = []
        self.hwnd = 0
        self._cond = threading.Condition()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            with self._cond:
                line = line.strip()
                if line.startswith("HWND "):
                    self.hwnd = int(line.split()[1])
                else:
                    self.lines.append(line)
                self._cond.notify_all()

    def check(self) -> None:
        if not self.alive():
            raise players.PlayerError(f"reelport's runner quit (exit code {self.proc.returncode}) on {self.path.name}")
        with self._cond:
            if "STATE error" in self.lines:
                raise players.PlayerError(f"reelport stopped on {self.path.name} with an error")

    def video_rect(self, timeout: float = 10.0, fit: bool = True):
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            self.check()
            if self.hwnd:
                x, y, w, h = players.client_rect(self.hwnd)
                if w >= 64 and h >= 64:
                    return x, y, w, h
            time.sleep(0.002)
        return None

    def wait_playing(self, timeout: float = 10.0) -> float:
        end = time.perf_counter() + timeout
        while time.perf_counter() < end:
            st = self.raw_stats()
            if st and st.get("shown", 0) > 0:
                return time.perf_counter()
            time.sleep(0.01)
        raise players.PlayerError(f"reelport never showed a picture on {self.path.name} in {timeout:.0f} s")

    def raw_stats(self) -> dict | None:
        self.check()
        with self._cond:
            self.lines = [x for x in self.lines if not x.startswith("STATS ")]
        try:
            self.proc.stdin.write("stats\n")
            self.proc.stdin.flush()
        except OSError:
            return None
        with self._cond:
            if not self._cond.wait_for(lambda: any(x.startswith("STATS ") for x in self.lines), 5):
                return None
            line = next(x for x in self.lines if x.startswith("STATS "))
            self.lines.remove(line)
        return json.loads(line[6:])

    def stats(self) -> dict | None:
        raw = self.raw_stats()
        if raw is None:
            return None
        return {"displayed": raw.get("shown"), "lost": raw.get("dropped"), "late": raw.get("late"),
                "raw": {k: raw.get(k) for k in ("shown", "dropped", "late", "decoder", "sound", "position")}}

    def pids(self) -> list[int]:
        pids = super().pids()
        try:
            import psutil
            for pid in pids:
                try:
                    SEEN.add(psutil.Process(pid).name().lower())
                except psutil.Error:
                    pass
        except ImportError:
            pass
        return pids

    def close(self) -> None:
        if self.alive():
            try:
                self.proc.stdin.write("quit\n")
                self.proc.stdin.flush()
                self.proc.wait(5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        super().close()


class ReelportFfmpeg(ReelportFallback):
    """Stage 12c-1's before: the card's MPEG-2 decoder hidden (flag 1 << 18), so MPEG-2 takes the FFmpeg path."""
    name = "reelport-ffmpeg"
    version = "0.0.1 (12c-1 before: MPEG-2 through FFmpeg)"
    flags = 1 << 18


class ReelportBefore(ReelportFallback):
    """Stage 12c-1b's before: the reelport.dll built before MP2 went to Windows' decoder (MP2 sound through FFmpeg)."""
    name = "reelport-before"
    version = "0.0.1 (12c-1b before: MP2 through FFmpeg)"
    dll = str(Path(os.environ["TEMP"]) / "m12-12c1b" / "before" / "reelport.dll")


class ReelportVp8Ffmpeg(ReelportFallback):
    """Stage 12d's before: reelport's VP8 decoder turned off (REELPORT_TEST_VP8=ffmpeg), so VP8 takes the FFmpeg path."""
    name = "reelport-vp8-ffmpeg"
    version = "0.0.1 (12d before: VP8 through FFmpeg)"
    vp8 = "ffmpeg"


class ReelportVp8Before(ReelportFallback):
    """Stage 12d's other before: the reelport.dll built with VP8 always on 4 threads (%TEMP%/m12-12d/before), VP8 on."""
    name = "reelport-vp8-before"
    version = "0.0.1 (12d before: VP8 on 4 threads always)"
    dll = str(Path(os.environ["TEMP"]) / "m12-12d" / "before" / "reelport.dll")
    vp8 = "own"


class ReelportVp9Own(ReelportFallback):
    """Stage 12f: reelport's own VP9 decoder (REELPORT_TEST_VP9=own), tile columns on 4 threads while behind."""
    name = "reelport-vp9-own"
    version = "0.0.1 (12f: VP9 on reelport's own decoder)"
    vp9 = "own"


class ReelportVp9Own4(ReelportVp9Own):
    """Stage 12f: reelport's own VP9 decoder on 4 threads always (REELPORT_TEST_VP9_THREADS=4), against adaptive."""
    name = "reelport-vp9-own-4"
    version = "0.0.1 (12f: VP9 on reelport's own decoder, 4 threads always)"
    vp9_threads = "4"


class ReelportVp9Ffmpeg(ReelportFallback):
    """Stage 12f's before: VP9 through FFmpeg (REELPORT_TEST_VP9=ffmpeg), the 12b path."""
    name = "reelport-vp9-ffmpeg"
    version = "0.0.1 (12f before: VP9 through FFmpeg)"
    vp9 = "ffmpeg"


class ReelportAv1Own(ReelportFallback):
    """Stage 12f: reelport's own AV1 decoder (REELPORT_TEST_AV1=own), on 4 threads while behind."""
    name = "reelport-av1-own"
    version = "0.0.1 (12f: AV1 on reelport's own decoder)"
    av1 = "own"


class ReelportAv1Own4(ReelportAv1Own):
    """Stage 12f: reelport's own AV1 decoder on 4 threads always (REELPORT_TEST_AV1_THREADS=4), against adaptive."""
    name = "reelport-av1-own-4"
    version = "0.0.1 (12f: AV1 on reelport's own decoder, 4 threads always)"
    av1_threads = "4"


class ReelportAv1OwnSync(ReelportAv1Own):
    """Stage 12f's other before: the reelport.dll that decoded AV1 on the player's own thread
    (%TEMP%/m12-12f-av1/bin/reelport-final.dll), against the decoder on a thread of its own."""
    name = "reelport-av1-own-sync"
    version = "0.0.1 (12f before: AV1 decoded on the player's thread)"
    dll = str(Path(os.environ["TEMP"]) / "m12-12f-av1" / "bin" / "reelport-final.dll")


class ReelportAv1Ffmpeg(ReelportFallback):
    """Stage 12f's before: AV1 through FFmpeg (REELPORT_TEST_AV1=ffmpeg), the 12b path."""
    name = "reelport-av1-ffmpeg"
    version = "0.0.1 (12f before: AV1 through FFmpeg)"
    av1 = "ffmpeg"


class ReelportMpeg2Own(ReelportFallback):
    """reelport's own MPEG-2 decoder and deinterlacer (REELPORT_TEST_MPEG2=own), against VLC with software decoding."""
    name = "reelport-mpeg2-own"
    mpeg2 = "own"


class ReelportHevcOwn(ReelportFallback):
    """Stage 12f: reelport's own HEVC decoder (REELPORT_TEST_HEVC=own), on 4 threads while behind."""
    name = "reelport-hevc-own"
    version = "0.0.1 (12f: HEVC on reelport's own decoder)"
    hevc = "own"


class ReelportHevcOwn4(ReelportHevcOwn):
    """Stage 12f: reelport's own HEVC decoder on 4 threads always (REELPORT_TEST_HEVC_THREADS=4), against adaptive."""
    name = "reelport-hevc-own-4"
    version = "0.0.1 (12f: HEVC on reelport's own decoder, 4 threads always)"
    hevc_threads = "4"


class ReelportHevcFfmpeg(ReelportFallback):
    """HEVC through FFmpeg (REELPORT_TEST_HEVC=ffmpeg), the 12b path."""
    name = "reelport-hevc-ffmpeg"
    version = "0.0.1 (12f: HEVC through FFmpeg)"
    hevc = "ffmpeg"


players.ADAPTERS["reelport"] = ReelportFallback
players.ADAPTERS["reelport-ffmpeg"] = ReelportFfmpeg
players.ADAPTERS["reelport-before"] = ReelportBefore
players.ADAPTERS["reelport-vp8-ffmpeg"] = ReelportVp8Ffmpeg
players.ADAPTERS["reelport-vp8-before"] = ReelportVp8Before
players.ADAPTERS["reelport-vp9-own"] = ReelportVp9Own
players.ADAPTERS["reelport-vp9-own-4"] = ReelportVp9Own4
players.ADAPTERS["reelport-vp9-ffmpeg"] = ReelportVp9Ffmpeg
players.ADAPTERS["reelport-av1-own"] = ReelportAv1Own
players.ADAPTERS["reelport-av1-own-4"] = ReelportAv1Own4
players.ADAPTERS["reelport-av1-own-sync"] = ReelportAv1OwnSync
players.ADAPTERS["reelport-av1-ffmpeg"] = ReelportAv1Ffmpeg
players.ADAPTERS["reelport-mpeg2-own"] = ReelportMpeg2Own
players.ADAPTERS["reelport-hevc-own"] = ReelportHevcOwn
players.ADAPTERS["reelport-hevc-own-4"] = ReelportHevcOwn4
players.ADAPTERS["reelport-hevc-ffmpeg"] = ReelportHevcFfmpeg


def ffmpeg_speed(path: Path, threads: int) -> dict:
    sys.path.insert(0, str(ROOT))
    from latheport import engines
    cmd = [engines.find("ffmpeg"), "-hide_banner", "-nostats", "-threads", str(threads), "-i", str(path),
           "-map", "0:v:0", "-f", "null", "-"]
    t0 = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, text=True, check=False)
    secs = time.perf_counter() - t0
    frames = None
    for line in r.stderr.splitlines():
        if line.startswith("frame=") or " frame=" in line:
            try:
                frames = int(line.split("frame=")[1].split()[0])
            except (IndexError, ValueError):
                pass
    if r.returncode or not frames:
        return {"ok": False, "error": r.stderr.strip()[-200:]}
    return {"ok": True, "frames": frames, "seconds": round(secs, 3), "fps": round(frames / secs, 1)}


# ---- stage 12b-4: seek time, read off the screen ------------------------------------------------------------------
SEEK_THUMB = (128, 72)    # pictures are compared as grayscale thumbnails this size (the whole picture squeezed in)
SEEK_SPREAD = 30          # ... on the grey pixels whose level changes over the file by this much (standard deviation)
SEEK_MATCH = 8.0          # a capture is a reference frame when their mean difference is below this many grey levels
#                           (work/m12/seekcal12b4.py, 2,280 captures of 19 files in both players: the best frame
#                           0.3 to 3.1, every frame 1 s or more away 18.7 or more, the nearest other picture 18.0)
SEEK_EARLY, SEEK_LATE = 3.0, 1.0    # a landing from target - 3 s to target + 1 s is the seek's
SEEK_TIMEOUT = 6.0        # no landing in this long: a failed seek
SEEK_OBSERVE = 1.0        # after a landing, watch this long for a later one (an exact seek after its preview)
SEEK_WRONG = 5.0          # the wrong-reference control compares each landing with the frame this far from the target
SEEK_IDLE_LEAD = 1.5      # the idle control waits, with no seek asked, for a target this far ahead of the picture
NO_WINDOW = 0x08000000


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, check=False)
    if r.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} exit code {r.returncode}: {r.stderr.decode(errors='replace')[-300:]}")
    return r


class SeekReference:
    """FFmpeg's own decode of a file's video (the stream reelport takes, deinterlaced as reelport does) as grayscale
    thumbnails (luma brought to full range, 0..255 as on the screen) with their times from the file's start, the
    keyframes' times (ffprobe's packets), and the pixels compared (see below). Distances are mean absolute
    differences in grey levels over those pixels."""

    def __init__(self, path: Path):
        sys.path.insert(0, str(ROOT))
        from latheport import engines
        ff = engines.find("ffmpeg")
        fp = str(Path(ff).with_name("ffprobe.exe"))
        p = json.loads(_run([fp, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)]).stdout)
        s = next(x for x in p["streams"]
                 if x["codec_type"] == "video" and not x.get("disposition", {}).get("attached_pic"))
        start = float(p["format"].get("start_time", 0) or 0)
        self.duration = float(p["format"]["duration"])
        self.width, self.height = int(s["width"]), int(s["height"])
        sar = s.get("sample_aspect_ratio", "1:1")
        n, d = (int(x) for x in sar.split(":")) if ":" in sar else (1, 1)
        self.sar = (n, d) if n and d else (1, 1)
        self.interlaced = s.get("field_order") in ("tt", "bb", "tb", "bt")
        self.full_range = s.get("color_range") == "pc" or s.get("pix_fmt", "").startswith("yuvj")
        tw, th = SEEK_THUMB
        vf = ("bwdif=mode=send_frame:parity=auto:deint=interlaced," if self.interlaced else "") + \
            f"scale={tw}:{th}:flags=area,format=yuv444p,showinfo"
        t0 = time.perf_counter()
        r = _run([ff, "-hide_banner", "-nostdin", "-nostats", "-threads", "8", "-filter_threads", "1", "-copyts",
                  "-i", str(path), "-map", f"0:{s['index']}", "-an", "-sn", "-dn", "-vf", vf, "-fps_mode", "passthrough",
                  "-f", "rawvideo", "-"])
        self.decode_seconds = round(time.perf_counter() - t0, 2)
        info = [line for line in r.stderr.decode(errors="replace").splitlines()
                if line.startswith("[Parsed_showinfo") and " pts_time:" in line]
        times = [float(line.split(" pts_time:")[1].split()[0]) - start for line in info]
        flagged = sorted(t for t, line in zip(times, info) if " iskey:1" in line)
        pics = np.frombuffer(r.stdout, np.uint8).reshape(-1, 3, th, tw)
        if len(pics) != len(times) or not len(times):
            raise RuntimeError(f"{path.name}: {len(pics)} pictures, {len(times)} times")
        order = np.argsort(times, kind="stable")
        self.times = np.asarray(times)[order]
        pics = pics[order]
        # the screen's grey level: to RGB by BT.601 (clipped, as a player shows it), then PIL's "L" weights, which
        # are the capture's; on grey pixels the matrix makes no difference
        y = pics[:, 0].astype(np.float32)
        cb = pics[:, 1].astype(np.float32) - 128
        cr = pics[:, 2].astype(np.float32) - 128
        if not self.full_range:
            y, cb, cr = (y - 16) * (255 / 219), cb * (255 / 224), cr * (255 / 224)
        y = 0.299 * np.clip(y + 1.402 * cr, 0, 255) + 0.587 * np.clip(y - 0.344136 * cb - 0.714136 * cr, 0, 255) + \
            0.114 * np.clip(y + 1.772 * cb, 0, 255)
        del cb, cr
        # grey pixels (both chroma planes within 10 of 128 in 90 % of the frames) show the same on the screen whatever
        # matrix a player picks: the compared pixels are the grey ones that change (time code boxes and text)
        grey = ((np.abs(pics[:, 1].astype(np.int16) - 128) < 10) & (np.abs(pics[:, 2].astype(np.int16) - 128) < 10))
        del pics
        spread = y.std(axis=0) >= SEEK_SPREAD
        self.roi = (grey.mean(axis=0) >= 0.9) & spread
        self.roi_kind = "grey pixels that change"
        if self.roi.sum() < 64:        # a file with no grey (vp8-alpha.webm: its chroma made from its luma)
            self.roi, self.roi_kind = spread, "pixels that change (the file has no grey ones)"
        self.vecs = np.ascontiguousarray(y[:, self.roi])
        self.frame = float(np.median(np.diff(self.times)))
        pk = _run([fp, "-v", "error", "-select_streams", f"{s['index']}", "-show_entries", "packet=pts_time,flags",
                   "-of", "csv=p=0", str(path)]).stdout.decode().split()
        self.keys = sorted(float(x.split(",")[0]) - start for x in pk
                           if "," in x and "K" in x.split(",")[1] and x.split(",")[0] != "N/A")
        self.key_source = "packets"
        if not self.keys:              # AVI packets carry no times: the decoder's key flags on the reference's frames
            self.keys, self.key_source = flagged, "decoded frames' key flags (the packets carry no times)"

    def vec_of(self, img):
        """A PIL grayscale picture (the player's picture area) as the compared pixels."""
        from PIL import Image
        return np.asarray(img.resize(SEEK_THUMB, Image.BOX), np.float32)[self.roi]

    def identify(self, vec) -> tuple[int, float]:
        d = np.abs(self.vecs - vec).mean(axis=1)
        i = int(d.argmin())
        return i, float(d[i])

    def distance(self, vec, i: int) -> float:
        return float(np.abs(self.vecs[i] - vec).mean())

    def index_at(self, t: float) -> int:
        """The frame shown for time t: the first at or after half a frame before it."""
        return min(int(np.searchsorted(self.times, t - self.frame / 2 - 1e-6)), len(self.times) - 1)

    def key_before(self, t: float) -> float | None:
        before = [k for k in self.keys if k <= t + self.frame / 2]
        return before[-1] if before else None

    def targets(self) -> list[dict]:
        """Seek targets near 50 %, 25 % and 75 % of the file, in that order (each far from where the one before
        leaves the picture), whole seconds (VLC's rc seek takes seconds), moved by up to 2 s off a keyframe so the
        player has to decode forward from the keyframe before (impossible when every frame is one)."""
        out = []
        for share in (0.5, 0.25, 0.75):
            t0 = round(self.duration * share)
            t = next((c for c in (t0, t0 + 1, t0 - 1, t0 + 2) if abs((self.key_before(c) or -9) - c) > self.frame / 2), t0)
            k = self.key_before(t)
            out.append({"t": float(t), "on_keyframe": k is not None and abs(k - t) <= self.frame / 2,
                        "keyframe_before": None if k is None else round(k, 3),
                        "decode_forward_ms": None if k is None else round((t - k) * 1000)})
        return out


def _fit_window(hwnd) -> None:
    """reelport's window: client area VIEW at SPOT, on top (as players.VLC fits VLC's)."""
    for _ in range(4):
        x, y, w, h = players.client_rect(hwnd)
        wx, wy, ww, wh = players.window_rect(hwnd)
        players.place(hwnd, SPOT[0] - (x - wx), SPOT[1] - (y - wy), ww + VIEW[0] - w, wh + VIEW[1] - h)
        time.sleep(0.1)
        if players.client_rect(hwnd) == (*SPOT, *VIEW):
            return


SPOT, VIEW = players.SPOT, players.VIEW


def _picture_rect(area: tuple[int, int, int, int], ref: SeekReference) -> tuple[tuple[int, int, int, int], dict]:
    """The picture inside the video area: the lit box over 5 captures (shape12b2's rule), kept when it is within
    3 px of the display shape fitted into the area (ffprobe's size and SAR); otherwise the fitted shape."""
    from fractions import Fraction
    ax, ay, aw, ah = area
    dw, dh = ref.width * Fraction(*ref.sar), Fraction(ref.height)
    scale = min(Fraction(aw) / dw, Fraction(ah) / dh)
    w, h = round(float(dw * scale)), round(float(dh * scale))
    want = ((aw - w) // 2, (ah - h) // 2, w, h)
    g = measure.Grab(*area)
    lit = np.zeros((ah, aw), bool)
    try:
        for _ in range(5):
            lit |= np.frombuffer(g.raw(), np.uint8).reshape(ah, aw, 4)[:, :, :3].max(axis=2) > 16
            time.sleep(0.1)
    finally:
        g.close()
    xs, ys = np.nonzero(lit.sum(axis=0) > 32)[0], np.nonzero(lit.sum(axis=1) > 32)[0]
    seen = (int(xs.min()), int(ys.min()), int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)) \
        if len(xs) and len(ys) else None
    use = seen if seen and all(abs(a - b) <= 3 for a, b in zip(seen, want)) else want
    return (ax + use[0], ay + use[1], use[2], use[3]), {"seen": seen, "fitted": want, "used": "seen" if use is seen
                                                        else "fitted"}


class _Watch:
    """Captures the picture rectangle off the screen and names the reference frame it shows (or None)."""

    def __init__(self, rect: tuple[int, int, int, int], ref: SeekReference):
        self.rect, self.ref = rect, ref
        self.grab = measure.Grab(*rect)

    def look(self):
        from PIL import Image
        raw = self.grab.raw()
        t = time.perf_counter()        # the picture was on the screen by the end of the copy
        img = Image.frombuffer("RGB", self.rect[2:], raw, "raw", "BGRX", 0, 1).convert("L")
        vec = self.ref.vec_of(img)
        i, d = self.ref.identify(vec)
        return t, (i if d < SEEK_MATCH else None), d, vec

    def close(self) -> None:
        self.grab.close()


def _ask_seek(p, t: float) -> None:
    if isinstance(p, players.VLC):
        with p._lock:                  # the rc interface (players.VLC), without waiting for a reply
            p.sock.sendall(f"seek {t:g}\n".encode())
    else:
        p.proc.stdin.write(f"seek {t:g}\n")
        p.proc.stdin.flush()


def _detect(p, w: _Watch, target: float | None) -> dict:
    """One seek to `target` asked while playing (None: the idle control, nothing asked, waiting for a target
    SEEK_IDLE_LEAD ahead of the picture, which playback reaches by itself). A landing is a capture whose frame is
    not where playing on would be (a jump: earlier than the last named frame, or later than it by more than the
    time since plus 0.3 s) and lies from target - SEEK_EARLY to target + SEEK_LATE. First: the first landing (a
    preview); landed: the last within SEEK_OBSERVE of the one before; target: the first frame at or after the
    target (the seek's, or played to from an early landing)."""
    ref = w.ref
    last = None
    for _ in range(40):
        t, i, d, _ = w.look()
        if i is not None:
            last = (t, float(ref.times[i]))
            break
    if last is None:
        return {"ok": None, "kind": "not tested", "error": f"the picture before the seek is not recognised (d {d:.3f})"}
    idle = target is None
    if idle:
        target = round(last[1] + SEEK_IDLE_LEAD, 3)
    lo, hi = target - SEEK_EARLY, target + SEEK_LATE
    want = ref.index_at(target)               # the frame for the target: landings are counted in frames from it
    out: dict = {"target": target, "before_s": round(last[1], 3)}
    if not idle and lo - 0.5 <= last[1] <= hi + 0.5:
        return dict(out, ok=None, kind="not tested", error="the picture before the seek is already near the target")
    t0 = time.perf_counter()
    if not idle:
        _ask_seek(p, target)

    def ms(t: float) -> float:
        return round((t - t0) * 1000, 1)
    landings, outside, stamps = [], [], [t0]
    unrecognised, target_t = 0, None
    end = t0 + (2 * SEEK_IDLE_LEAD if idle else SEEK_TIMEOUT)
    while time.perf_counter() < end:
        t, i, d, vec = w.look()
        stamps.append(t)
        if i is None:
            unrecognised += 1
            continue
        f = float(ref.times[i])
        jump = not (-0.15 <= f - last[1] <= (t - last[0]) + 0.3)
        if jump and lo <= f <= hi:
            landings.append({"ms": ms(t), "at_ms": round((f - target) * 1000, 1), "frames": i - want, "d": round(d, 3),
                             "vec": vec})
            end = t + SEEK_OBSERVE
        elif jump and len(outside) < 20:
            outside.append({"ms": ms(t), "at_s": round(f, 3), "d": round(d, 3)})
        if landings and target_t is None and f >= target - ref.frame / 2:
            target_t = t
        if landings and target_t is None:
            end = max(end, min(t0 + SEEK_TIMEOUT + SEEK_EARLY, t + 0.1))
        last = (t, f)
        if len(stamps) % 64 == 0:
            p.check()
    gaps = np.diff(stamps[1:]) * 1000 if len(stamps) > 2 else np.array([0.0])
    out.update(captures=len(stamps) - 1, interval_ms=round(float(np.median(gaps)), 1),
               interval_p90_ms=round(float(np.percentile(gaps, 90)), 1), unrecognised=unrecognised,
               jumps_outside=outside)
    if idle:
        return dict(out, ok=not landings, landings=len(landings), played_to_s=round(last[1], 3))
    if not landings:
        return dict(out, ok=False, kind="timeout", error=f"no landing in {SEEK_TIMEOUT:.0f} s", last_s=round(last[1], 3))
    first, landed = landings[0], landings[-1]
    wrong_at = target + SEEK_WRONG if target + SEEK_WRONG < ref.times[-1] else target - SEEK_WRONG
    wrong_d = ref.distance(landed["vec"], ref.index_at(wrong_at))
    return dict(out, ok=True, first_ms=first["ms"], first_at_ms=first["at_ms"], seek_ms=landed["ms"],
                landed_at_ms=landed["at_ms"], landed_frames=landed["frames"], landings=len(landings), d=landed["d"],
                target_ms=ms(target_t) if target_t else None, wrong_at_s=round(wrong_at, 3),
                wrong_d=round(wrong_d, 3), wrong_rejected=wrong_d >= SEEK_MATCH,
                all_landings=[{k: v for k, v in x.items() if k != "vec"} for x in landings])


def seek_session(name: str, path: Path, ref: SeekReference, targets: list[dict], idle: bool) -> dict:
    """One launch: the picture found, then (idle) the idle control, then a seek to each target while playing."""
    p = players.ADAPTERS[name](path)
    out: dict = {"samples": []}
    w = None
    try:
        area = p.video_rect(15.0)
        if area is None:
            raise players.PlayerError(f"no video area on {path.name} in 15 s")
        if getattr(p, "hwnd", 0):
            _fit_window(p.hwnd)
            area = p.video_rect(2.0)
        if measure.wait_picture(area, time.perf_counter(), 15.0, p.check) is None:
            p.check()
            raise players.PlayerError(f"no picture on {path.name} in 15 s")
        if isinstance(p, players.VLC):
            p.wait_playing(10.0)              # and the rc interface connected
        time.sleep(0.5)
        area = p.video_rect(2.0)
        rect, how = _picture_rect(area, ref)
        out.update(video_area=list(area), picture=list(rect), picture_from=how)
        w = _Watch(rect, ref)
        if idle:
            out["idle"] = _detect(p, w, None)
        for tg in targets:
            p.check()
            out["samples"].append(_detect(p, w, tg["t"]))
            time.sleep(0.3)
        p.check()
        out["ok"] = True
    except players.PlayerError as e:
        out.update(ok=False, error=str(e))
    finally:
        if w:
            w.close()
        p.close()
        measure.pause_between()
    return out


def _pct(values: list[float], q: float) -> float | None:
    return round(measure.pct(values, q), 1) if values else None


def seek_part(names_p: tuple[str, ...], path: Path, runs: int, k: int) -> dict:
    """Seek time on one file: one untimed launch per player first (it runs the idle control), then `runs` timed
    launches per player taking turns (the order flips each run and from file to file)."""
    import statistics
    ref = SeekReference(path)
    targets = ref.targets()
    out = {"targets": targets, "reference": {"frames": len(ref.times), "frame_ms": round(ref.frame * 1000, 2),
                                             "keyframes": len(ref.keys), "keyframes_from": ref.key_source,
                                             "compared_pixels": int(ref.roi.sum()), "compared": ref.roi_kind,
                                             "interlaced": ref.interlaced,
                                             "decode_seconds": ref.decode_seconds}}
    res = {n: {"warmup": None, "sessions": []} for n in names_p}
    for n in (names_p if k % 2 == 0 else names_p[::-1]):
        res[n]["warmup"] = seek_session(n, path, ref, targets, idle=True)
    for r in range(runs):
        for n in (names_p if (r + k) % 2 == 0 else names_p[::-1]):
            res[n]["sessions"].append(seek_session(n, path, ref, targets, idle=False))
    for n in names_p:
        timed = [s for ses in res[n]["sessions"] for s in ses["samples"]]
        ok = [s for s in timed if s.get("ok")]
        every = timed + list(res[n]["warmup"]["samples"])
        idle = (res[n]["warmup"] or {}).get("idle") or {}

        def col(key, rows=ok):
            return [s[key] for s in rows if s.get(key) is not None]
        res[n]["summary"] = {
            "seek_median_ms": round(statistics.median(col("seek_ms")), 1) if ok else None,
            "seek_p90_ms": _pct(col("seek_ms"), 0.9),
            "first_median_ms": round(statistics.median(col("first_ms")), 1) if ok else None,
            "target_median_ms": round(statistics.median(col("target_ms")), 1) if col("target_ms") else None,
            "target_reached": len(col("target_ms")),
            "landed_at_median_ms": round(statistics.median(col("landed_at_ms")), 1) if ok else None,
            "landed_at_range_ms": [min(col("landed_at_ms")), max(col("landed_at_ms"))] if ok else None,
            "first_at_median_ms": round(statistics.median(col("first_at_ms")), 1) if ok else None,
            "landed_frames_range": [min(col("landed_frames")), max(col("landed_frames"))] if ok else None,
            "landed_on_target_frame": sum(1 for s in ok if s["landed_frames"] == 0),
            "previews": sum(1 for s in ok if s["landings"] > 1),
            "interval_median_ms": round(statistics.median(col("interval_ms", timed)), 1) if col("interval_ms", timed) else None,
            "timed": len(timed), "passed": len(ok), "failed": sum(1 for s in timed if s.get("ok") is False),
            "not_tested": sum(1 for s in timed if s.get("ok") is None),
            "sessions_failed": sum(1 for ses in res[n]["sessions"] if not ses.get("ok")),
            "control_wrong_rejected": [sum(1 for s in every if s.get("wrong_rejected")),
                                       sum(1 for s in every if s.get("ok"))],
            "control_idle": {True: "pass", False: "FAIL", None: "not tested"}[idle.get("ok")],
        }
    out["players"] = res
    for key, verdict in (("seek_median_ms", "reelport_vs_vlc"), ("target_median_ms", "reelport_vs_vlc_target")):
        a = res.get("vlc", {}).get("summary", {}).get(key)
        b = res.get("reelport", {}).get("summary", {}).get(key)
        if a and b:
            out[verdict] = "tie" if abs(b - a) <= 0.1 * a else ("win" if b < a else "loss")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--seconds", type=int, default=10)
    ap.add_argument("--only", default="")
    ap.add_argument("--skip", default="", help="controls, diagnosis, first, steady, seek, ffmpeg")
    ap.add_argument("--players", default=",".join(NAMES), help="vlc,vlc-sw (12a) or vlc,reelport (12b)")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    import psutil
    m6.cap_memory(m6.MEMORY_CAP_GB)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    manifest = json.loads((CORPUS / "manifest.json").read_text(encoding="utf-8"))
    names_p = tuple(args.players.split(","))
    results = {"scorecard": "M12 stage 12a: VLC on the codecs reelport can't decode yet" if "reelport" not in names_p
               else "M12 stage 12b: reelport through its FFmpeg fallback against VLC",
               "date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "machine": measure.machine(), "vlc": players.vlc_version(),
               "settings": {"runs": args.runs, "seconds": args.seconds, "order": "players take turns, the order "
                            "flipping each run, one untimed launch each first", "ffmpeg_threads": [1, 8],
                            "players": list(names_p)},
               "files": {}}
    if "seek" not in args.skip:
        results["seek_settings"] = {
            "thumb": list(SEEK_THUMB), "grey_spread": SEEK_SPREAD, "match_below_grey_levels": SEEK_MATCH,
            "window_s": [-SEEK_EARLY, SEEK_LATE], "timeout_s": SEEK_TIMEOUT, "observe_s": SEEK_OBSERVE,
            "wrong_reference_s": SEEK_WRONG, "idle_lead_s": SEEK_IDLE_LEAD,
            "vlc_seek": "rc interface over localhost: 'seek N' (whole seconds), VLC's defaults otherwise",
            "reelport_seek": "runner stdin 'seek N' -> Player.seek(N) (exact, as Latheport's timeline click)",
            "verdict": "reelport against VLC on the median seek ms; tie within 10 % of VLC's"}
    if "controls" not in args.skip:
        print("controls", flush=True)
        results["controls"] = m6sound.controls(psutil)[:3]
    names = [n for n in manifest if manifest[n].get("made")
             and (not args.only or any(o in n for o in args.only.split(",")))]
    wall0 = time.perf_counter()
    for i, name in enumerate(names):
        path = CORPUS / name
        print(f"[{i + 1}/{len(names)}] {name}", flush=True)
        entry = {"what": manifest[name]["what"]}
        if "diagnosis" not in args.skip:
            entry["diagnosis"] = measure.decoding_diagnosis(path)
        if "first" not in args.skip:
            entry["first_frame"] = measure.launches(list(names_p), path, args.runs, measure.first_frame_once)
        fps = None
        v = next((s for s in manifest[name]["streams"] if s["codec_type"] == "video"), None)
        if v and v.get("r_frame_rate"):
            a, b = v["r_frame_rate"].split("/")
            fps = float(a) / float(b)
        if "steady" not in args.skip:
            entry["steady"] = {}
            for k, n in enumerate(names_p if i % 2 == 0 else names_p[::-1]):
                entry["steady"][n] = measure.steady(players.ADAPTERS[n], path, args.seconds, psutil, fps)
                if n.startswith("reelport"):
                    entry["steady"][n]["processes"] = sorted(SEEN)
                    SEEN.clear()
        if "seek" not in args.skip:
            entry["seek"] = seek_part(names_p, path, args.runs, i)
        if "ffmpeg" not in args.skip:
            entry["ffmpeg"] = {"threads1": ffmpeg_speed(path, 1), "threads8": ffmpeg_speed(path, 8)}
        results["files"][name] = entry
        ff = entry.get("first_frame", {})
        st = entry.get("steady", {})
        if ff or st:
            print("   first", {n: ff.get(n, {}).get("median_ms") for n in names_p},
                  "| cpu", {n: st.get(n, {}).get("cpu_pct_of_one_core", st.get(n, {}).get("error")) for n in names_p},
                  "| private MB", {n: st.get(n, {}).get("private_mb") for n in names_p},
                  "| dropped", {n: (st.get(n, {}).get("frames") or {}).get("dropped_or_late")
                                if isinstance(st.get(n, {}).get("frames"), dict) else None for n in names_p},
                  "| processes", st.get("reelport", {}).get("processes"), flush=True)
        if "seek" in entry:
            sk = entry["seek"]
            print("   seek ms (median / p90, landed vs target ms, passed of timed, idle, wrong rejected):",
                  {n: (s["summary"]["seek_median_ms"], s["summary"]["seek_p90_ms"], s["summary"]["landed_at_median_ms"],
                       f"{s['summary']['passed']}/{s['summary']['timed']}", s["summary"]["control_idle"],
                       "{}/{}".format(*s["summary"]["control_wrong_rejected"])) for n, s in sk["players"].items()},
                  sk.get("reelport_vs_vlc", ""), flush=True)
        measure.save(results, args.out)
    results["wall_seconds"] = round(time.perf_counter() - wall0)
    if "seek" not in args.skip:
        results["seek_table"] = seek_table(results["files"], names_p)
    measure.save(results, args.out)
    print("saved", args.out)


def seek_table(files: dict, names_p: tuple[str, ...]) -> list[dict]:
    """One row per file (the seek part's summaries), printed as a table."""
    rows = []
    for name, entry in files.items():
        sk = entry.get("seek")
        if not sk:
            continue
        row = {"file": name, "targets": [t["t"] for t in sk["targets"]],
               "decode_forward_ms": [t["decode_forward_ms"] for t in sk["targets"]], "verdict": sk.get("reelport_vs_vlc"),
               "verdict_target": sk.get("reelport_vs_vlc_target")}
        for n in names_p:
            s = sk["players"][n]["summary"]
            row[n] = {k: s[k] for k in ("seek_median_ms", "seek_p90_ms", "first_median_ms", "target_median_ms",
                                        "target_reached", "landed_at_median_ms", "landed_at_range_ms",
                                        "landed_frames_range", "landed_on_target_frame", "previews", "passed", "timed",
                                        "failed", "not_tested", "control_idle", "control_wrong_rejected",
                                        "interval_median_ms")}
        rows.append(row)
    print(f"{'file':26} " + " | ".join(f"{n} median p90 target landed-ms frames" for n in names_p) + " | verdict")
    for r in rows:
        print(f"{r['file']:26} " + " | ".join(
            f"{r[n]['seek_median_ms']} {r[n]['seek_p90_ms']} {r[n]['target_median_ms']} "
            f"{r[n]['landed_at_median_ms']} {r[n]['landed_frames_range']}" for n in names_p)
            + f" | {r['verdict']} (target {r['verdict_target']})")
    return rows


if __name__ == "__main__":
    main()
