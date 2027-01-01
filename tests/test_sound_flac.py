"""The sound editor's FLAC export (latheport/sound/flac.py): every file is checked from its bytes (STREAMINFO, MD5,
frame numbers, both CRCs, seek table) and decoded by reelport, and must equal the integers the timeline gives."""

from __future__ import annotations

import hashlib
import struct
import time
from pathlib import Path

import numpy as np
import pytest

from latheport.sound import eq, model
from latheport.sound import flac as fl
from latheport.sound import rack as fx
from tests.test_sound_model import noise, wav

reelport = pytest.importorskip("reelport")

SIGNALS = ("silence", "square", "noise", "sweep", "impulse", "shifted", "dc")
BOOST = fx.EQ((eq.Band("lowshelf", 120.0, 6.0), eq.Band("peaking", 3000.0, -4.0, q=1.0)))
SQUASH = fx.Compress(threshold_db=-30.0, ratio=6.0, attack_ms=5.0, release_ms=250.0, makeup_db=6.0)
LIMIT = fx.Limit(ceiling_db=-1.0, lookahead_ms=2.0, release_ms=80.0)


# ---- helpers ----

def signal(kind: str, frames: int, channels: int, bits: int, seed: int = 1) -> np.ndarray:
    top, low = (1 << (bits - 1)) - 1, -(1 << (bits - 1))
    rng = np.random.default_rng(seed)
    t = np.arange(frames)
    out = np.zeros((frames, channels), dtype=np.int64)
    for c in range(channels):
        if kind == "square":  # both extremes, a different phase per channel
            out[:, c] = np.where(((t + 7 * c) // 50) % 2 == 0, top, low)
        elif kind == "noise":  # full scale: every code is possible
            out[:, c] = rng.integers(low, top + 1, frames)
        elif kind == "sweep":
            phase = 2 * np.pi * (20 * t / 48000 + 0.5 * (9000 - 20) * t ** 2 / (48000 * max(frames, 1)))
            out[:, c] = np.round(np.sin(phase + 0.2 * c) * (0.8 - 0.05 * c) * top + rng.normal(0, 2, frames))
        elif kind == "impulse" and frames:
            out[frames // 2, c] = top if c % 2 == 0 else low
        elif kind == "shifted":  # low bits all zero: wasted bits
            out[:, c] = (np.round(np.sin(t / 30.0 + c) * top * 0.5).astype(np.int64) >> 8) << 8
        elif kind == "dc":
            out[:, c] = 1234 * (c + 1)
    return np.clip(out, low, top)


def timeline(tmp_path: Path, x: np.ndarray, bits: int = 16, rate: int = 48000) -> model.Timeline:
    """A timeline over `x` (integers at `bits`). 24-bit values go in a 32-bit WAV shifted up 8, which float32 holds
    exactly, so the timeline's frames are exactly x / 2^23."""
    d = tmp_path / "src"
    d.mkdir(exist_ok=True)
    path = d / f"in{len(list(d.iterdir()))}.wav"
    if bits == 16:
        wav(path, x.astype(np.int16), rate)
    else:
        wav(path, (x.astype(np.int64) << 8).astype(np.int32), rate, bits=32)
    return model.Timeline(model.open_source(path, tmp_path / "scratch"))


def expected(frames: np.ndarray, bits: int) -> np.ndarray:
    """The integers model.encode makes of float32 frames (a copy is encoded: encode may change its input)."""
    q = model.encode(frames.copy(), bits)
    if bits == 16:
        return q.astype(np.int64)
    b = q.astype(np.int64)
    return (((b[:, 0] | b[:, 1] << 8 | b[:, 2] << 16) ^ 0x800000) - 0x800000).reshape(len(frames), -1)


def heard(tl: model.Timeline) -> np.ndarray:
    """The timeline's frames read the way save_flac reads them (an envelope is made in float32 per read, so the last
    bit of an edited sound depends on where the reads split)."""
    n = len(tl)
    parts = [tl.frames(i, min(i + fl.READ, n)) for i in range(0, n, fl.READ)]
    return np.concatenate(parts) if parts else np.zeros((0, tl.channels), np.float32)


def decode(path: Path, bits: int) -> tuple[np.ndarray, int]:
    """(samples as integers, rate) read back by reelport. The DLL may be rebuilt while this runs: retry a while."""
    deadline = time.time() + 120
    while True:
        try:
            r = reelport.SoundReader(path)
            break
        except FileNotFoundError:
            if time.time() > deadline:
                raise
            time.sleep(3)
    parts, buf = [], np.empty((1 << 16, r.channels), np.float32)
    try:
        while got := r.read_into(buf, len(buf)):
            parts.append(buf[:got].copy())
    finally:
        r.close()
    x = np.concatenate(parts) if parts else np.zeros((0, r.channels), np.float32)
    return np.rint(x.astype(np.float64) * 2 ** (bits - 1)).astype(np.int64), r.rate


def md5_of(x: np.ndarray, bits: int) -> bytes:
    """MD5 of the interleaved little-endian samples, made here a sample at a time and not through the writer."""
    h = hashlib.md5()
    for v in x.ravel():
        h.update(int(v).to_bytes(bits // 8, "little", signed=True))
    return h.digest()


def crc_bitwise(data: bytes, poly: int, width: int) -> int:
    top, mask, c = 1 << (width - 1), (1 << width) - 1, 0
    for b in data:
        c ^= b << (width - 8)
        for _ in range(8):
            c = ((c << 1) ^ poly) & mask if c & top else (c << 1) & mask
    return c


def parse_metadata(data: bytes):
    """([(type, last, body)], offset of the first frame)."""
    assert data[:4] == b"fLaC"
    pos, blocks = 4, []
    while True:
        head = data[pos]
        length = int.from_bytes(data[pos + 1:pos + 4], "big")
        blocks.append((head & 0x7F, bool(head & 0x80), data[pos + 4:pos + 4 + length]))
        pos += 4 + length
        if head & 0x80:
            return blocks, pos


def streaminfo(body: bytes) -> dict:
    assert len(body) == 34
    v = int.from_bytes(body[:18], "big")
    fields = {}
    for name, width in (("total", 36), ("bps", 5), ("channels", 3), ("rate", 20), ("max_frame", 24),
                        ("min_frame", 24), ("max_block", 16), ("min_block", 16)):
        fields[name] = v & ((1 << width) - 1)
        v >>= width
    fields["bps"] += 1
    fields["channels"] += 1
    fields["md5"] = body[18:]
    return fields


def read_number(data: bytes, at: int) -> tuple[int, int]:
    """(value, length) of the UTF-8 style number at `at`."""
    lead = data[at]
    if lead < 0x80:
        return lead, 1
    n = next(k for k in range(2, 8) if not lead & (0x80 >> k))
    v = lead & (0x7F >> n)
    for b in data[at + 1:at + n]:
        v = v << 6 | (b & 0x3F)
    return v, n


def check_frames(data: bytes, starts: list[int]) -> list:
    """Every frame's sync, number, header CRC-8 and footer CRC-16, from the bytes; the list of failures."""
    bad = []
    ends = starts[1:] + [len(data)]
    for i, (a, b) in enumerate(zip(starts, ends, strict=True)):
        frame = data[a:b]
        if frame[:2] != b"\xff\xf8":
            bad.append((i, "sync"))
            continue
        number, lead = read_number(frame, 4)
        hlen = 4 + lead + {6: 1, 7: 2}.get(frame[2] >> 4, 0) + {12: 1, 13: 2, 14: 2}.get(frame[2] & 15, 0)
        if number != i:
            bad.append((i, "number"))
        if crc_bitwise(frame[:hlen], 0x07, 8) != frame[hlen]:
            bad.append((i, "crc8"))
        if crc_bitwise(frame[:-2], 0x8005, 16) != int.from_bytes(frame[-2:], "big"):
            bad.append((i, "crc16"))
    return bad


def starts_of(data: bytes, stats: dict) -> list[int]:
    """Where each frame starts, from the metadata's length and the frame sizes."""
    first = parse_metadata(data)[1]
    return [first + int(s) for s in np.cumsum([0, *stats["frame_sizes"]])][:-1]


def save_and_check(tmp_path: Path, tl: model.Timeline, bits: int, want: np.ndarray | None = None, name: str = "t",
                   **kw):
    """Saves `tl`, then checks the file every way: returns (stats, bytes, STREAMINFO fields). `want` is the integers
    it must hold (default: what model.encode makes of the frames `heard` reads)."""
    path = tmp_path / f"{name}.flac"
    stats = fl.save_flac(tl, path, bits, **kw)
    data = path.read_bytes()
    if want is None:
        want = expected(heard(tl), bits)
    assert len(data) == stats["bytes"]
    blocks, first = parse_metadata(data)
    assert blocks[0][0] == 0 and sum(1 for b in blocks if b[1]) == 1 and blocks[-1][1]
    info = streaminfo(blocks[0][2])
    assert (info["rate"], info["bps"], info["channels"], info["total"]) == (tl.rate, bits, tl.channels, len(want))
    sizes = list(stats["frame_sizes"])
    assert (info["min_frame"], info["max_frame"]) == ((min(sizes), max(sizes)) if sizes else (0, 0))
    assert first + sum(sizes) == len(data)
    assert check_frames(data, starts_of(data, stats)) == []
    assert info["md5"] == md5_of(want, bits) and stats["md5"] == info["md5"].hex()
    got, rate = decode(path, bits)
    assert rate == tl.rate and np.array_equal(got, want)
    return stats, data, info


# ---- round trips ----

@pytest.mark.parametrize("bits", [16, 24])
@pytest.mark.parametrize("channels", [1, 2, 6])
@pytest.mark.parametrize("kind", SIGNALS)
def test_round_trip_is_exact(tmp_path, kind, channels, bits):
    x = signal(kind, 6000, channels, bits)  # one full frame and a short last one
    stats, _data, _info = save_and_check(tmp_path, timeline(tmp_path, x, bits), bits, want=x)
    assert stats["frames"] == 2


@pytest.mark.parametrize("bits", [16, 24])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("frames", [1, 2, 4, 17, 191, 4095, 4096, 4097, 8192, 8193])
def test_short_and_edge_lengths(tmp_path, frames, channels, bits):
    for kind in ("noise", "sweep"):
        x = signal(kind, frames, channels, bits, seed=frames)
        stats, _data, _info = save_and_check(tmp_path, timeline(tmp_path, x, bits), bits, want=x)
        assert stats["frames"] == -(-frames // 4096)


def test_a_16_bit_source_saved_at_16_bits_comes_back_exactly(tmp_path):
    x = noise(50_000)
    tl = model.Timeline(model.open_source(wav(tmp_path / "a.wav", x), tmp_path))
    _stats, data, info = save_and_check(tmp_path, tl, 16, want=x.astype(np.int64))
    assert info["md5"] == hashlib.md5(x.astype("<i2").tobytes()).digest()
    assert tl.clips[0].plain and len(data) < x.nbytes  # untouched source, and smaller than the raw samples


def test_empty_timeline_makes_a_valid_file_with_no_sound(tmp_path):
    tl = timeline(tmp_path, np.zeros((0, 2), np.int64))
    assert len(tl) == 0
    path = tmp_path / "e.flac"
    stats = fl.save_flac(tl, path, 16)
    blocks, first = parse_metadata(path.read_bytes())
    info = streaminfo(blocks[0][2])
    assert (stats["frames"], info["total"], first == len(path.read_bytes())) == (0, 0, True)
    assert [b[0] for b in blocks] == [0, 4]  # no seek table without sound
    assert info["md5"] == hashlib.md5(b"").digest()
    assert info["rate"] == 48000 and info["channels"] == 2


@pytest.mark.parametrize("level", range(9))
def test_every_level_round_trips(tmp_path, level):
    x = signal("sweep", 9000, 2, 24)
    x[:, 1] = x[:, 0] // 2 + 5
    save_and_check(tmp_path, timeline(tmp_path, x, 24), 24, want=x, level=level)


def test_levels_buy_size(tmp_path):
    x = signal("sweep", 20000, 2, 16)
    sizes = {lv: fl.save_flac(timeline(tmp_path, x), tmp_path / f"l{lv}.flac", 16, level=lv)["bytes"] for lv in (0, 8)}
    assert sizes[8] < sizes[0] < x.nbytes


def test_every_kind_of_subframe_and_stereo_mode_is_used_and_decodes(tmp_path):
    kinds, modes = set(), set()
    rng = np.random.default_rng(9)
    n = 8192
    t = np.arange(n)
    left = np.round(np.sin(t / 20.0) * 8000 + rng.normal(0, 5, n)).astype(np.int64)
    cases = {
        "silence": np.zeros((n, 2), dtype=np.int64),
        "noise": signal("noise", n, 2, 16),
        "midside": np.stack([left, left + rng.integers(-3, 4, n)], 1),  # near-identical channels
        "leftside": np.stack([left, rng.integers(-30000, 30000, n)], 1),
        "ramp": np.stack([t % 5000, (t * 2) % 7000], 1).astype(np.int64),  # polynomial: fixed predictors
    }
    for name, x in cases.items():
        stats, _data, _info = save_and_check(tmp_path, timeline(tmp_path, x), 16, want=x, name=name, level=8)
        kinds |= set(stats["kinds"])
        modes |= set(stats["modes"])
    assert {"constant", "verbatim", "fixed", "lpc"} <= kinds, kinds
    assert "MS" in modes and "LR" in modes and modes & {"LS", "SR"}, modes
    mono = save_and_check(tmp_path, timeline(tmp_path, left[:, None]), 16, want=left[:, None], name="mono")[0]
    assert set(mono["modes"]) == {"independent"}


def test_mid_side_needs_the_side_channels_extra_bit(tmp_path):
    rng = np.random.default_rng(4)
    n = 6000
    base = np.round(np.sin(np.arange(n) / 25.0) * 30000 + rng.normal(0, 10, n)).astype(np.int64)
    x = np.stack([base, -base + rng.integers(-3, 4, n)], 1)  # mid is tiny, side is about 60000: needs 17 bits
    stats, _data, _info = save_and_check(tmp_path, timeline(tmp_path, x), 16, want=x, level=8)
    assert sum(v for k, v in stats["modes"].items() if k != "LR") > 0, stats["modes"]


@pytest.mark.parametrize("rate", [8000, 11025, 22050, 32000, 44100, 96000, 192000, 12345])
def test_odd_rates(tmp_path, rate):
    x = signal("sweep", 300, 2, 16)
    save_and_check(tmp_path, timeline(tmp_path, x, rate=rate), 16, want=x)


# ---- streaming ----

def test_the_pieces_the_file_is_made_in_do_not_change_it(tmp_path, monkeypatch):
    x = signal("sweep", 4096 * 9 + 700, 2, 16)
    x[::3, 1] = x[::3, 0] // 3
    tl = timeline(tmp_path, x)
    files = {}
    for blocks, read in ((16, 1 << 16), (1, 1 << 16), (2, 5000), (5, 4096), (3, 100_000), (1, 1)):
        monkeypatch.setattr(fl, "PIECE_BLOCKS", blocks)
        monkeypatch.setattr(fl, "READ", read)
        stats = fl.save_flac(tl, tmp_path / f"p{blocks}-{read}.flac", 16)
        files[blocks, read] = (tmp_path / f"p{blocks}-{read}.flac").read_bytes()
        assert stats["frames"] == 10
    assert len({bytes_ for bytes_ in files.values()}) == 1  # the very same bytes
    got, _rate = decode(tmp_path / "p1-65536.flac", 16)
    assert np.array_equal(got, x)
    assert check_frames(files[1, 65536], starts_of(files[1, 65536], stats)) == []


def test_frame_numbers_run_on_across_pieces(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 2)
    x = signal("noise", 4096 * 7 + 5, 1, 16)
    stats, _data, _info = save_and_check(tmp_path, timeline(tmp_path, x), 16, want=x)  # check_frames reads each number
    assert stats["frames"] == 8


def test_edits_round_trip_against_the_timelines_own_frames(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 3)
    monkeypatch.setattr(fl, "READ", 7001)  # reads that fall inside the frames of 4096
    x = signal("sweep", 40_000, 2, 16)
    tl = timeline(tmp_path, x)
    tl.delete(5000, 9000)
    tl.fade_in(0, 3000)
    tl.amplify(10_000, 20_000, 0.37)  # gain gives fractions: the rounding matters
    tl.insert(2000, tl.slice(12_000, 15_000))
    tl.fade_out(len(tl) - 6000, len(tl))
    assert len(tl.clips) > 3
    for bits in (16, 24):
        sound = heard(tl)  # at 16 bits the edits call for dither
        want = expected(model.Dither(2)(sound) if bits == 16 else sound, bits)
        save_and_check(tmp_path, tl, bits, want=want, name=f"e{bits}")
    x16 = expected(heard(tl), 16)
    assert not np.array_equal(x16[:3000], x[:3000])  # the edits did change the sound


def test_an_active_rack_is_what_gets_written(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 2)  # several pieces, and the limiter's delay falls inside the first
    monkeypatch.setattr(fl, "READ", 6000)
    n = 30_000
    loud = (noise(n, 2) * np.where((np.arange(n) // 6000) % 2, 4, 1)[:, None]).clip(-32768, 32767).astype(np.int16)
    tl = model.Timeline(model.open_source(wav(tmp_path / "r.wav", loud), tmp_path))
    plain = expected(heard(tl), 16)
    for name, rack in (("eq", (BOOST,)), ("squash", (SQUASH,)), ("limit", (LIMIT,)), ("all", (BOOST, SQUASH, LIMIT))):
        sound = np.concatenate(list(fx.stream(tl, 0, n, rack, fl.READ)))
        want = expected(model.Dither(2)(sound), 16)
        assert not np.array_equal(want, plain), name  # the rack changes this sound
        save_and_check(tmp_path, tl, 16, want=want, name=name, rack=rack)
    off = (fx.EQ(on=False), fx.Limit(on=False))
    save_and_check(tmp_path, tl, 16, want=plain, name="off", rack=off)  # nothing on: the plain sound


def test_progress_runs_from_the_start_to_one(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 1)
    tl = timeline(tmp_path, signal("noise", 4096 * 6, 2, 16))
    seen = []
    fl.save_flac(tl, tmp_path / "p.flac", 16, progress=seen.append)
    assert seen[-1] == 1.0 and seen[:6] == pytest.approx([k / 6 for k in range(1, 7)])  # one step per piece written


# ---- failure ----

def test_a_failure_part_way_leaves_nothing_and_keeps_an_old_file(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 1)
    tl = timeline(tmp_path, signal("noise", 4096 * 8, 2, 16))
    target = tmp_path / "o" / "x.flac"
    target.parent.mkdir()
    real, calls = fl._code_piece, []

    def broken(*a, **kw):
        calls.append(1)
        if len(calls) == 4:
            raise RuntimeError("coder broke")
        return real(*a, **kw)

    monkeypatch.setattr(fl, "_code_piece", broken)
    with pytest.raises(RuntimeError, match="coder broke"):
        fl.save_flac(tl, target, 16)
    assert list(target.parent.iterdir()) == []
    target.write_bytes(b"old")
    calls.clear()
    with pytest.raises(RuntimeError, match="coder broke"):
        fl.save_flac(tl, target, 16)
    assert [p.name for p in target.parent.iterdir()] == ["x.flac"] and target.read_bytes() == b"old"


def test_a_cancel_from_the_progress_callback_leaves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 1)
    tl = timeline(tmp_path, signal("noise", 4096 * 8, 2, 16))
    out = tmp_path / "o"
    out.mkdir()

    def stop(done: float) -> None:
        if done > 0.3:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        fl.save_flac(tl, out / "c.flac", 16, progress=stop)
    assert list(out.iterdir()) == []


def test_bad_input_is_refused_before_anything_is_written(tmp_path):
    tl = timeline(tmp_path, np.zeros((10, 2), np.int64))
    tl9 = timeline(tmp_path, np.zeros((10, 9), np.int64))
    p = tmp_path / "x.flac"
    with pytest.raises(ValueError):
        fl.save_flac(tl, p, 20)
    with pytest.raises(ValueError):
        fl.save_flac(tl, p, 32)
    with pytest.raises(ValueError):
        fl.save_flac(tl, p, 16, level=9)
    with pytest.raises(ValueError):
        fl.save_flac(tl9, p, 16)
    assert not p.exists() and not list(tmp_path.glob("*.part"))


# ---- metadata ----

def test_comments_and_block_order(tmp_path):
    x = signal("sweep", 5000, 2, 16)
    tags = {"TITLE": "Voix d'\u00e9t\u00e9", "ARTIST": "Crisp Tech"}
    _stats, data, _info = save_and_check(tmp_path, timeline(tmp_path, x), 16, want=x, tags=tags)
    blocks, _first = parse_metadata(data)
    assert [b[0] for b in blocks] == [0, 3, 4] and [b[1] for b in blocks] == [False, False, True]
    body = blocks[2][2]
    vlen = struct.unpack("<I", body[:4])[0]
    assert body[4:4 + vlen] == b"Latheport"
    count = struct.unpack("<I", body[4 + vlen:8 + vlen])[0]
    pos, comments = 8 + vlen, []
    for _ in range(count):
        ln = struct.unpack("<I", body[pos:pos + 4])[0]
        comments.append(body[pos + 4:pos + 4 + ln].decode("utf-8"))
        pos += 4 + ln
    assert pos == len(body) and comments == ["TITLE=Voix d'\u00e9t\u00e9", "ARTIST=Crisp Tech"]


def test_seek_table_has_a_point_every_ten_seconds_at_frame_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 4)
    rate = 8000
    x = signal("sweep", 25 * rate + 123, 1, 16)
    _stats, data, _info = save_and_check(tmp_path, timeline(tmp_path, x, rate=rate), 16, want=x)
    blocks, first = parse_metadata(data)
    table = next(b[2] for b in blocks if b[0] == 3)
    assert len(table) % 18 == 0
    points = [struct.unpack(">QQH", table[i:i + 18]) for i in range(0, len(table), 18)]
    assert [p[0] for p in points] == [0, 77824, 159744]  # the frames holding samples 0, 80000 and 160000
    for sample, offset, count in points:
        frame = data[first + offset:]
        assert frame[:2] == b"\xff\xf8" and read_number(frame, 4)[0] == sample // 4096
        assert count == 4096
    assert points[0][1] == 0
    short = timeline(tmp_path, x[:10 * rate + 5], rate=rate)  # the last point is in the short last frame
    fl.save_flac(short, tmp_path / "s.flac", 16)
    sblocks, _sfirst = parse_metadata((tmp_path / "s.flac").read_bytes())
    stable = next(b[2] for b in sblocks if b[0] == 3)
    last = struct.unpack(">QQH", stable[-18:])
    assert last[0] == 80000 // 4096 * 4096 and last[2] == (10 * rate + 5) - last[0]


# ---- known values and controls: these checks must be able to fail ----

def test_crc_and_utf8_numbers_against_known_values():
    assert fl.crc8(b"123456789") == 0xF4  # CRC-8, poly 0x07: the standard check value
    assert fl.crc16_many([b"123456789"])[0] == 0xFEE8  # CRC-16/UMTS (0x8005, init 0): the standard check value
    assert fl.crc16_many([b"\0\0\0" + b"123456789", b"x"])[0] == 0xFEE8  # leading zeros change nothing
    for data in (b"123456789", bytes(range(256)) * 3):
        assert fl.crc16_many([data])[0] == crc_bitwise(data, 0x8005, 16) and fl.crc8(data) == crc_bitwise(data, 7, 8)
    assert fl._utf8_number(0) == b"\0" and fl._utf8_number(0x7F) == b"\x7f"
    assert fl._utf8_number(0x80) == b"\xc2\x80" and fl._utf8_number(0x800) == b"\xe0\xa0\x80"
    assert fl._utf8_number((1 << 31) - 1) == b"\xfd\xbf\xbf\xbf\xbf\xbf"
    assert fl._utf8_number(1 << 31) == b"\xfe\x82\x80\x80\x80\x80\x80"
    for v in (0, 127, 128, 4095, 70000, 1 << 24, 1 << 30):
        assert read_number(fl._utf8_number(v), 0) == (v, len(fl._utf8_number(v)))


def test_the_checks_notice_a_damaged_file(tmp_path):
    x = signal("sweep", 3 * 4096 + 10, 2, 16)
    tl = timeline(tmp_path, x)
    stats, data, info = save_and_check(tmp_path, tl, 16, want=x)
    starts = starts_of(data, stats)
    assert check_frames(data, starts) == []
    bad = bytearray(data)
    bad[starts[2] - 1] ^= 1  # the last CRC-16 byte of the second frame
    assert check_frames(bytes(bad), starts) == [(1, "crc16")]
    bad = bytearray(data)
    bad[starts[0] + 5] ^= 0x10  # the header's CRC-8 (one byte number, 4096 needs no extra bytes)
    assert (0, "crc8") in check_frames(bytes(bad), starts)
    bad = bytearray(data)
    bad[starts[1] + 4] = 5  # a wrong frame number (with the CRC-8 now wrong too)
    assert (1, "number") in check_frames(bytes(bad), starts)
    # a changed sample is seen by the decode comparison, and a changed MD5 by the stored-MD5 comparison
    path = tmp_path / "t.flac"
    got, _ = decode(path, 16)
    assert np.array_equal(got, x)
    changed = x.copy()
    changed[4321, 1] ^= 1
    assert not np.array_equal(got, changed) and md5_of(x, 16) != md5_of(changed, 16)
    assert info["md5"] == md5_of(x, 16) != md5_of(changed, 16)
    wrong = bytearray(data)
    wrong[4 + 4 + 18] ^= 0xFF
    assert streaminfo(parse_metadata(bytes(wrong))[0][0][2])["md5"] != md5_of(x, 16)


# ---- the compiled coder and the numpy coder make the same bytes ----

native = pytest.mark.skipif(fl.library() is None, reason="reelport.dll has no flac_frames")


def parity_signal(kind: str, frames: int, channels: int, bits: int, seed: int = 1) -> np.ndarray:
    """`signal`'s kinds and one that changes character three times (a sound, noise, silence)."""
    if kind != "mixed":
        return signal(kind, frames, channels, bits, seed)
    third = frames // 3
    return np.concatenate([signal("sweep", third, channels, bits, seed), signal("noise", third, channels, bits, seed),
                           signal("silence", frames - 2 * third, channels, bits)])


def both(first: int, x: np.ndarray, bits: int, rate: int, level: int):
    """(numpy coder's answer, the compiled coder's) for the same samples."""
    pcm = x.astype(np.int32)
    return fl._code_python(first, pcm, bits, rate, level), fl._code_piece(first, pcm, bits, rate, level)


def test_the_library_is_found_when_it_can_code_frames():
    try:
        reelport.lib()
    except Exception:  # noqa: BLE001 - no library here: nothing to find
        pytest.skip("no reelport library")
    if not hasattr(reelport, "flac_frames"):
        pytest.skip("this reelport library cannot code FLAC frames")
    assert fl.library() is reelport


@native
@pytest.mark.parametrize("bits", [16, 24])
@pytest.mark.parametrize("channels", [1, 2, 6])
@pytest.mark.parametrize("kind", (*SIGNALS, "mixed"))
def test_the_compiled_and_numpy_coders_make_the_same_bytes(kind, channels, bits):
    x = parity_signal(kind, 6000, channels, bits, seed=channels + bits)  # one full frame and a short one
    for level in (0, 3, 5, 6, 8):
        want, got = both(5, x, bits, 48000, level)
        assert got == want, f"{kind} {channels} channels {bits} bits level {level}"
        assert len(got[0]) == 2 and got[1] and got[2]


@native
def test_random_sounds_of_random_shapes_make_the_same_bytes():
    rng = np.random.default_rng(2024)
    kinds = (*SIGNALS, "mixed")
    for case in range(70):
        channels, bits = int(rng.integers(1, 9)), (16, 24)[case % 2]
        frames, level = int(rng.integers(1, 9000)), int(rng.integers(0, 9))
        x = parity_signal(kinds[int(rng.integers(len(kinds)))], frames, channels, bits, seed=case)
        if case % 3 == 0:  # a second signal in the first channel, so the stereo pair differs
            x[:, 0] = parity_signal("noise", frames, 1, bits, seed=case + 9)[:, 0] >> int(rng.integers(0, 12))
        rate = (44100, 48000, 12345, 96000)[case % 4]
        want, got = both(int(rng.integers(0, 300)), x, bits, rate, level)
        assert got == want, f"case {case}: {channels} channels {bits} bits {frames} frames level {level}"


@native
def test_a_file_saved_by_either_coder_is_the_same_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 3)
    monkeypatch.setattr(fl, "READ", 7001)
    x = signal("sweep", 40_000, 2, 16)
    tl = timeline(tmp_path, x)
    tl.delete(5000, 9000)
    tl.fade_in(0, 3000)
    tl.amplify(10_000, 20_000, 0.37)
    tl.insert(2000, tl.slice(12_000, 15_000))
    for bits, level, rack in ((16, 5, ()), (24, 8, ()), (16, 0, (BOOST, SQUASH, LIMIT)), (24, 6, (LIMIT,))):
        a, b = tmp_path / f"n{bits}-{level}.flac", tmp_path / f"p{bits}-{level}.flac"
        s_native = fl.save_flac(tl, a, bits, level=level, rack=rack, tags={"TITLE": "t"})
        with monkeypatch.context() as m:
            m.setattr(fl, "library", lambda: None)
            s_numpy = fl.save_flac(tl, b, bits, level=level, rack=rack, tags={"TITLE": "t"})
        assert a.read_bytes() == b.read_bytes(), (bits, level, len(rack))
        assert s_native["modes"] == s_numpy["modes"] and s_native["kinds"] == s_numpy["kinds"]
        assert list(s_native["frame_sizes"]) == list(s_numpy["frame_sizes"]) and s_native["md5"] == s_numpy["md5"]


@native
def test_the_compiled_coder_is_used_when_the_library_has_it(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 2)
    calls, python_calls = [], []
    real = reelport.flac_frames
    monkeypatch.setattr(reelport, "flac_frames", lambda *a, **kw: calls.append(a[2:]) or real(*a, **kw))
    monkeypatch.setattr(fl, "_code_python", lambda *a: python_calls.append(a))
    x = signal("sweep", 4096 * 5, 2, 16)
    save_and_check(tmp_path, timeline(tmp_path, x), 16, want=x)
    assert len(calls) == 3 and not python_calls  # pieces of 2, 2 and 1 frames
    assert sorted(c[1] for c in calls) == [0, 2, 4]  # first frame numbers: each piece knows where it starts


def test_the_numpy_coder_is_used_when_the_library_lacks_the_function(tmp_path, monkeypatch):
    monkeypatch.setattr(fl, "PIECE_BLOCKS", 2)
    x = signal("sweep", 4096 * 5 + 9, 2, 24)
    tl = timeline(tmp_path, x, 24)
    fl.save_flac(tl, tmp_path / "ref.flac", 24)  # as the library allows
    real, python_calls = fl._code_python, []
    monkeypatch.setattr(fl, "_code_python", lambda *a: python_calls.append(a[0]) or real(*a))

    def no_dll():
        raise reelport.ReelportError(reelport.Code.UNSUPPORTED, "no library")

    for name, patch in (("older", lambda m: m.delattr(reelport, "flac_frames", raising=False)),  # a library without it
                        ("missing", lambda m: m.setattr(reelport, "lib", no_dll))):  # no library at all
        python_calls.clear()
        with monkeypatch.context() as m:
            patch(m)
            assert fl.library() is None
            fl.save_flac(tl, tmp_path / f"{name}.flac", 24)
        assert sorted(python_calls) == [0, 2, 4], name  # every piece went to the numpy coder
        got, _rate = decode(tmp_path / f"{name}.flac", 24)
        assert np.array_equal(got, x)
        assert (tmp_path / f"{name}.flac").read_bytes() == (tmp_path / "ref.flac").read_bytes()  # the same file either way


# ---- the arithmetic both coders share is defined, not left to numpy ----

def test_the_autocorrelation_is_summed_in_eight_lanes_in_order():
    rng = np.random.default_rng(3)
    for n in (32, 33, 100, 4096, 1001):
        x = rng.normal(size=n) * (10.0 ** rng.integers(-8, 9, n))  # sums whose order matters
        got = fl._autocorr(x, 12)
        xs = x.tolist()
        for k in range(13):
            lane = [0.0] * 8
            for i in range(n - k):
                lane[i % 8] += xs[i] * xs[i + k]
            four = [lane[j] + lane[j + 4] for j in range(4)]
            two = [four[0] + four[2], four[1] + four[3]]
            assert got[k] == two[0] + two[1], (n, k)  # exactly, not nearly
        assert abs(got[3] - float(np.dot(x[:-3], x[3:]))) <= 1e-9 * np.abs(x).max() ** 2 * n  # and it is the autocorrelation


def test_window_logarithm_levinson_and_quantiser_do_what_they_say():
    for n in (32, 33, 100, 4096, 4097):
        w, edge = fl._window(n), n // 4
        ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(edge) / edge)
        assert np.allclose(w[:edge], ramp, atol=1e-9) and np.array_equal(w[n - edge:], w[:edge][::-1]) and (w[edge:n - edge] == 1).all()
    assert fl._window(3).tolist() == [1.0, 1.0, 1.0] and fl._window(4).tolist() == [0.0, 1.0, 1.0, 0.0]
    for v in 10.0 ** np.linspace(-9, 12, 400):
        assert abs(fl._log2(float(v)) - np.log2(v)) < 1e-13 * max(1.0, abs(np.log2(v)))
    assert [fl._log2(v) for v in (1.0, 2.0, 0.5, 1024.0)] == [0.0, 1.0, -1.0, 10.0]
    # exact values, the same ones reelport's flac_enc.rs tests: the two coders must agree to the last bit
    assert [fl._log2(v) for v in (3.0, 0.1, 1e6, 1.3)] == [1.584962500721156, -3.321928094887362, 19.931568569324174, 0.3785116232537299]
    rho = 0.9
    coefs, errs = fl._levinson([rho ** k for k in range(8)], 7)
    assert len(coefs) == 8 and coefs[1][0] == pytest.approx(rho) and errs[1] == pytest.approx(1 - rho * rho)
    assert coefs[2] == pytest.approx([rho, 0.0], abs=1e-12)
    q, shift = fl._quantise([1.6, -0.55, 0.3], 12)
    assert (q.tolist(), shift) == ([1638, -563, 307], 10)  # the rounding error is carried on
    assert fl._quantise([0.0, 0.0], 12) is None and fl._quantise([float("nan")], 12) is None
    assert fl._quantise([float("inf")], 12) is None and fl._quantise([1e300], 12) is None
    assert [fl._precision(n) for n in (32, 192, 193, 4096, 4608, 4609)] == [7, 7, 8, 12, 12, 13]


# ---- pinned outputs: the same numbers are in reelport's flac_enc.rs tests ----

def xorshift_sound(frames: int, channels: int, bits: int, seed: int) -> np.ndarray:
    """flac_enc.rs's `smooth`: an AR(2) process of integers from an xorshift generator."""
    mask, state = (1 << 64) - 1, [seed]

    def span(half: int) -> int:
        v = state[0]
        v ^= (v << 13) & mask
        v ^= v >> 7
        v ^= (v << 17) & mask
        state[0] = v
        return v % (2 * half) - half

    lo, hi, amp = -(1 << (bits - 1)), (1 << (bits - 1)) - 1, 1 << max(bits - 6, 0)
    out = np.zeros((frames, channels), np.int64)
    for c in range(channels):
        a = b = 0
        for i in range(frames):
            x = int((a * 1900 - b * 960) / 1024) + span(amp // 16 + 1)
            a, b = min(max(x, lo), hi), a
            out[i, c] = a
    return out


def fnv(data: bytes) -> int:
    h = 0xCBF29CE484222325
    for byte in data:
        h = ((h ^ byte) * 0x100000001B3) & ((1 << 64) - 1)
    return h


def test_two_sounds_code_to_pinned_bytes():
    pinned = [
        (xorshift_sound(4096 * 3 + 700, 2, 16, 21), 16, 48000, 0, 5, (24552, 18078873430495490219, [4, 0, 0, 0, 0, 0, 0, 0, 8])),
        (xorshift_sound(4096 * 2 + 5, 1, 24, 22), 24, 44100, 3, 8, (15922, 2444820904501511776, [0, 0, 0, 0, 3, 0, 0, 1, 2])),
    ]
    for x, bits, rate, first, level, (size, hashed, stats) in pinned:
        for coder in (fl._code_python, fl._code_piece):
            frames, modes, kinds = coder(first, x.astype(np.int32), bits, rate, level)
            data = b"".join(frames)
            counts = [modes.get(k, 0) for k in ("LR", "LS", "SR", "MS", "independent")]
            counts += [kinds.get(k, 0) for k in ("constant", "verbatim", "fixed", "lpc")]
            assert (len(data), fnv(data), counts) == (size, hashed, stats), coder.__name__


def test_the_integers_are_what_the_wav_export_makes():
    rng = np.random.default_rng(8)
    ties = (np.arange(-40, 40) + 0.5) / 2 ** 15  # halfway between 16-bit steps: rounds to even
    ties24 = (np.arange(-40, 40) + 0.5) / 2 ** 23
    x = np.concatenate([rng.normal(0, 0.5, 5000), rng.uniform(-3, 3, 500), ties, ties24, [1.0, -1.0, 0.0, 2.0, -2.0]])
    x = np.stack([x, x[::-1]], 1).astype(np.float32)
    for bits in (16, 24):
        q, raw = fl._ints(x.copy(), bits)
        assert q.dtype == np.int32 and q.shape == x.shape
        assert np.array_equal(q, expected(x, bits))
        assert raw.dtype == np.uint8 and raw.tobytes() == np.ascontiguousarray(model.encode(x.copy(), bits)).tobytes()
