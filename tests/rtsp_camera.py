"""An RTSP camera for the player's tests, on 127.0.0.1 only: H.264 pictures FFmpeg made (an access unit delimiter
before each, SPS and PPS before each keyframe) sent as RTP (single NAL units and FU-A), and a G.711 mu-law tone, over
the RTSP connection (interleaved), on the clock and looped, with RTCP sender reports for both tracks. It can ask
for a password (Digest offered with Basic, or Basic only), stop sending for a while (`quiet_after`, the connection
kept) and turn the next connections away (`refuse_next`). `heads` keeps every request's text and `schemes` the
Authorization scheme of each."""
from __future__ import annotations

import base64
import hashlib
import math
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path

HOST = "127.0.0.1"
USER, PASSWORD, REALM = "cam", "Lp-13g-camera-Pw", "test camera"
FPS = 30


def ulaw(x: int) -> int:
    sign = 0x80 if x < 0 else 0
    x = min(abs(x), 32635) + 0x84
    exp = max(0, x.bit_length() - 8)
    return ~(sign | (exp << 4) | ((x >> (exp + 3)) & 0x0F)) & 0xFF


TONE = bytes(ulaw(int(8000 * math.sin(2 * math.pi * 440 * i / 8000))) for i in range(8000))


def access_units(h264: Path) -> list[list[bytes]]:
    """The NAL units of each access unit of an Annex B file whose units each start with a delimiter."""
    data = h264.read_bytes()
    nals = [n.rstrip(b"\x00") for n in re.split(b"\x00\x00\x01", data) if n.rstrip(b"\x00")]
    aus: list[list[bytes]] = []
    for n in nals:
        if n[0] & 0x1F == 9 or not aus:
            aus.append([])
        if n[0] & 0x1F != 9:
            aus[-1].append(n)
    return [a for a in aus if a]


class Camera(threading.Thread):
    def __init__(self, h264: Path, auth: str | None = None) -> None:
        super().__init__(daemon=True)
        self.aus = access_units(h264)
        self.auth = auth
        self.sock = socket.create_server((HOST, 0))
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.url = f"rtsp://{HOST}:{self.port}/cam"
        self.stop = False
        self.heads: list[str] = []
        self.schemes: list[str] = []
        self.sessions = 0
        self.quiet_after: float | None = None
        self.refuse_next = 0
        self.start()

    def run(self) -> None:
        while not self.stop:
            try:
                c, _ = self.sock.accept()
            except OSError:
                continue
            if self.refuse_next > 0:
                self.refuse_next -= 1
                c.close()
                continue
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def close(self) -> None:
        self.stop = True
        self.sock.close()

    def ok(self, method: str, h: dict[str, str], nonce: str) -> bool:
        a = h.get("authorization", "")
        if self.auth is None:
            return True
        if self.auth == "basic":
            return a == "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', a[7:])) if a.startswith("Digest ") else {}
        def md5(s: str) -> str:
            return hashlib.md5(s.encode()).hexdigest()
        want = md5(f"{md5(f'{USER}:{REALM}:{PASSWORD}')}:{nonce}:{md5(method + ':' + p.get('uri', ''))}")
        return p.get("username") == USER and p.get("nonce") == nonce and p.get("response") == want

    def serve(self, c: socket.socket) -> None:
        nonce = os.urandom(8).hex()
        buf = b""
        chans: list[int] = []
        done = threading.Event()
        c.settimeout(0.1)
        try:
            while not self.stop:
                try:
                    d = c.recv(4096)
                except TimeoutError:
                    continue
                if not d:
                    break
                buf += d
                while True:
                    if buf[:1] == b"$":
                        if len(buf) < 4 or len(buf) < 4 + struct.unpack(">H", buf[2:4])[0]:
                            break
                        buf = buf[4 + struct.unpack(">H", buf[2:4])[0]:]
                        continue
                    end = buf.find(b"\r\n\r\n")
                    if end < 0:
                        break
                    head, buf = buf[:end].decode("latin-1"), buf[end + 4:]
                    self.heads.append(head)
                    lines = head.split("\r\n")
                    method = lines[0].split(" ")[0]
                    h = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
                    self.schemes.append(h.get("authorization", "").split(" ")[0])
                    cseq = h.get("cseq", "0")

                    def reply(status: str, extra: str = "", body: str = "", cseq: str = cseq) -> None:
                        length = f"Content-Length: {len(body)}\r\n" if body else ""
                        c.sendall(f"RTSP/1.0 {status}\r\nCSeq: {cseq}\r\n{extra}{length}\r\n{body}".encode())

                    if method == "OPTIONS":
                        reply("200 OK", "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n")
                    elif method == "TEARDOWN":
                        reply("200 OK")
                        return
                    elif not self.ok(method, h, nonce):
                        offers = f'WWW-Authenticate: Basic realm="{REALM}"\r\n'
                        if self.auth == "digest":
                            offers = f'WWW-Authenticate: Digest realm="{REALM}", nonce="{nonce}"\r\n' + offers
                        reply("401 Unauthorized", offers)
                    elif method == "DESCRIBE":
                        sdp = ("v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=cam\r\nt=0 0\r\n"
                               "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=fmtp:96 packetization-mode=1\r\n"
                               "a=control:track0\r\nm=audio 0 RTP/AVP 0\r\na=control:track1\r\n")
                        reply("200 OK", f"Content-Type: application/sdp\r\nContent-Base: {self.url}/\r\n", sdp)
                    elif method == "SETUP":
                        ch = int(re.search(r"interleaved=(\d+)", h.get("transport", "")).group(1))
                        chans.append(ch)
                        reply("200 OK", f"Transport: RTP/AVP/TCP;unicast;interleaved={ch}-{ch + 1}\r\nSession: 9;timeout=60\r\n")
                    elif method == "PLAY":
                        reply("200 OK", "Session: 9\r\nRange: npt=now-\r\n")
                        self.sessions += 1
                        threading.Thread(target=self.send, args=(c, list(chans), done, self.sessions), daemon=True).start()
                    else:
                        reply("200 OK", "Session: 9\r\n")
        except OSError:
            pass
        finally:
            done.set()
            c.close()

    def send(self, c: socket.socket, chans: list[int], done: threading.Event, session: int) -> None:
        lock = threading.Lock()

        def out(k: int, data: bytes, rtcp: bool = False) -> None:
            with lock:
                c.sendall(struct.pack(">cBH", b"$", chans[k] + int(rtcp), len(data)) + data)

        t0 = time.monotonic()
        vseq, aseq, vbase, abase = 100, 9000, 777, 4242
        i = k = 0
        next_sr = 0.0
        try:
            while not done.is_set() and not self.stop:
                tv, ta = i / FPS, k * 0.02
                t = min(tv, ta)
                if self.quiet_after is not None and session == 1 and t >= self.quiet_after:
                    time.sleep(0.05)
                    continue
                time.sleep(max(0.0, t0 + t - time.monotonic()))
                if t >= next_sr:
                    ntp = 3_900_000_000 + next_sr
                    for trk, ts in ((0, vbase + int(next_sr * 90000)), (1, abase + int(next_sr * 8000))):
                        out(trk, struct.pack(">BBHIIII", 0x80, 200, 6, 0xC0 + trk, int(ntp), int((ntp % 1) * 2**32),
                                             ts & 0xFFFFFFFF) + bytes(8), True)
                    next_sr += 1.0
                if tv <= ta:
                    nals = self.aus[i % len(self.aus)]
                    ts = (vbase + i * 90000 // FPS) & 0xFFFFFFFF
                    pk = []
                    for n in nals:
                        if len(n) <= 1200:
                            pk.append(n)
                        else:
                            body = [n[j:j + 1198] for j in range(1, len(n), 1198)]
                            for q, part in enumerate(body):
                                fu = (n[0] & 0x1F) | (0x80 if q == 0 else 0) | (0x40 if q == len(body) - 1 else 0)
                                pk.append(bytes([(n[0] & 0xE0) | 28, fu]) + part)
                    for q, p in enumerate(pk):
                        m = 0x80 if q == len(pk) - 1 else 0
                        out(0, struct.pack(">BBHII", 0x80, m | 96, vseq & 0xFFFF, ts, 0xC0) + p)
                        vseq += 1
                    i += 1
                else:
                    off = (k * 160) % 8000
                    ts = (abase + k * 160) & 0xFFFFFFFF
                    out(1, struct.pack(">BBHII", 0x80, 0, aseq & 0xFFFF, ts, 0xC1) + TONE[off:off + 160])
                    aseq += 1
                    k += 1
        except OSError:
            pass
