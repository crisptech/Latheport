"""The sound editor's model: sources, peaks, the edit list, views and saving."""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pytest

from latheport.sound import model
from latheport.sound.model import COARSE, FINE, Timeline, open_source, save_wav


def wav(path: Path, x: np.ndarray, rate: int = 48000, bits: int = 16, extensible: bool = False, info: bool = True) -> Path:
    """x: (n, ch) int16 / int32 values at `bits`, or float32 for bits == -32."""
    ch = x.shape[1]
    width = abs(bits) // 8
    if bits == 24:
        data = x.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3].tobytes()
    else:
        data = x.astype({16: "<i2", 32: "<i4", -32: "<f4"}[bits]).tobytes()
    tag = 3 if bits < 0 else 1
    if extensible:
        guid = struct.pack("<H", tag) + bytes.fromhex("000000001000800000aa00389b71")
        fmt = struct.pack("<HHIIHHHHI", 0xFFFE, ch, rate, rate * ch * width, ch * width, abs(bits), 22, abs(bits), 3) + guid
    else:
        fmt = struct.pack("<HHIIHH", tag, ch, rate, rate * ch * width, ch * width, abs(bits))
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + (b"LIST" + struct.pack("<I", 4) + b"INFO" if info else b"")
    body += b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return path


def noise(n: int, ch: int = 2, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return (rng.standard_normal((n, ch)) * 6000).clip(-32768, 32767).astype(np.int16)


@pytest.mark.parametrize("positive", [False, True])  # all above 0: a short last block padded with 0 would show
def test_peaks_are_the_min_and_max_of_every_block_at_both_levels(positive: bool) -> None:
    x = noise(3 * COARSE + 1000)
    if positive:
        x = np.abs(x) // 2 + 100
    fine = model.peaks(x, 1 / 32768)
    coarse = model.coarsen(fine)
    assert fine.shape == (-(-len(x) // FINE), 2, 2) and coarse.shape == (4, 2, 2)
    for size, level in ((FINE, fine), (COARSE, coarse)):
        for k in (0, 1, len(level) - 2, len(level) - 1):
            block = x[k * size:(k + 1) * size] / 32768
            assert np.array_equal(level[k, :, 0], block.min(axis=0).astype(np.float32))
            assert np.array_equal(level[k, :, 1], block.max(axis=0).astype(np.float32))


@pytest.mark.parametrize(("bits", "extensible"), [(16, False), (32, False), (-32, False), (16, True)])
def test_a_pcm_wav_is_read_in_place_and_saves_back_bit_for_bit(tmp_path: Path, bits: int, extensible: bool) -> None:
    x = noise(10_001)
    if bits == 32:
        x = x.astype(np.int32) * 65536 + 7
    elif bits == -32:
        x = (x / 32768).astype(np.float32)
    src = wav(tmp_path / "in.wav", x, bits=bits, extensible=extensible)
    s = open_source(src, tmp_path / "scratch")
    assert isinstance(s.frames, np.memmap) and s.frames.filename and Path(s.frames.filename) == src
    assert (len(s), s.channels, s.rate) == (10_001, 2, 48000)
    plain = tmp_path / "plain.wav"
    wav(plain, x, bits=bits, info=False)
    out = tmp_path / "out.wav"
    save_wav(Timeline(s), out, bits=bits)
    assert out.read_bytes() == plain.read_bytes()  # the same sound in a plain header


def test_a_24_bit_wav_is_decoded_on_several_threads_and_saves_back_bit_for_bit(tmp_path: Path) -> None:
    pytest.importorskip("reelport")
    x = noise(5 * COARSE + 333).astype(np.int32) * 256 + 5
    src = wav(tmp_path / "in24.wav", x, bits=24)
    seen: list[float] = []
    s = open_source(src, tmp_path / "scratch", threads=3, progress=seen.append)
    assert s.frames.dtype == np.float32 and len(s) == len(x)
    assert seen and seen[-1] == pytest.approx(1.0)
    assert np.array_equal(model.peaks(x, 1 / 8388608), s.fine)
    out = tmp_path / "out.wav"
    save_wav(Timeline(s), out, bits=24)
    assert out.read_bytes() == wav(tmp_path / "plain.wav", x, bits=24, info=False).read_bytes()


def timeline(tmp_path: Path, n: int = 400_000) -> tuple[Timeline, np.ndarray]:
    x = noise(n)
    return Timeline(open_source(wav(tmp_path / "t.wav", x), tmp_path)), x / 32768


def test_delete_insert_undo_and_redo_edit_the_list_and_never_the_file(tmp_path: Path) -> None:
    tl, x = timeline(tmp_path)
    before = (tmp_path / "t.wav").read_bytes()
    tl.delete(1000, 5000)
    expect = np.concatenate([x[:1000], x[5000:]])
    assert len(tl) == len(expect) and np.array_equal(tl.frames(0, len(tl)), expect.astype(np.float32))
    piece = tl.slice(10, 20)
    tl.insert(0, piece)
    expect = np.concatenate([expect[10:20], expect])
    assert np.array_equal(tl.frames(0, len(tl)), expect.astype(np.float32))
    tl.undo()
    tl.undo()
    assert len(tl.clips) == 1 and len(tl) == len(x) and not tl.can_undo() and tl.can_redo()
    tl.redo()
    assert len(tl) == len(x) - 4000
    tl.delete(0, 10)  # a new edit forgets what could be redone
    assert not tl.can_redo()
    assert (tmp_path / "t.wav").read_bytes() == before


def test_a_saved_edit_is_the_edited_sound(tmp_path: Path) -> None:
    tl, x = timeline(tmp_path)
    tl.delete(100, 200_000)
    out = tmp_path / "cut.wav"
    save_wav(tl, out)
    s = open_source(out, tmp_path)
    assert np.array_equal(np.asarray(s.frames), (np.concatenate([x[:100], x[200_000:]]) * 32768).astype(np.int16))


@pytest.mark.parametrize("per", [0.5, 3.0, 100.0, 1000.0, 70_000.0])
def test_a_view_covers_exactly_the_frames_under_each_column(tmp_path: Path, per: float) -> None:
    tl, _ = timeline(tmp_path, 3 * COARSE * 4)
    tl.delete(5000, 7777)
    tl.delete(300_000, 300_001)
    tl.insert(123_456, tl.slice(40_000, 90_000))
    columns = 50
    a = 1234.5 if per < FINE else 0.0
    b = min(len(tl), a + per * columns)
    v = tl.view(a, b, columns)
    y = tl.frames(0, len(tl))
    step = (b - a) / columns
    size = 1 if step < FINE else FINE if step < COARSE else COARSE
    for k in range(columns):
        lo = int(np.floor(a + k * step))
        hi = max(int(np.floor(a + (k + 1) * step)), lo + 1)
        exact = y[lo:hi]
        assert np.all(v[k, :, 0] <= exact.min(axis=0)) and np.all(v[k, :, 1] >= exact.max(axis=0)), k
        if size == 1:
            assert np.array_equal(v[k, :, 0], exact.min(axis=0)) and np.array_equal(v[k, :, 1], exact.max(axis=0)), k
        else:  # never wider than the peak blocks the column touches, one block either side
            wide = y[max(0, lo - size):hi + size]
            assert np.all(v[k, :, 0] >= wide.min(axis=0)) and np.all(v[k, :, 1] <= wide.max(axis=0)), k


def test_a_view_past_the_end_is_silent_and_an_empty_file_opens(tmp_path: Path) -> None:
    tl, _ = timeline(tmp_path, 1000)
    v = tl.view(0, 2000, 20)
    assert np.all(v[10:] == 0) and np.any(v[:10] != 0)
    e = Timeline(open_source(wav(tmp_path / "empty.wav", np.zeros((0, 2), np.int16)), tmp_path))
    assert len(e) == 0 and e.view(0, 100, 10).shape == (10, 2, 2)
    save_wav(e, tmp_path / "e.wav")
    assert (tmp_path / "e.wav").stat().st_size == 44


def test_pasting_another_rate_is_refused(tmp_path: Path) -> None:
    tl, _ = timeline(tmp_path, 1000)
    other = Timeline(open_source(wav(tmp_path / "o.wav", noise(100), rate=44100), tmp_path))
    with pytest.raises(ValueError):
        tl.insert(0, other.slice(0, 50))


def test_a_file_opened_again_and_again_gets_samples_of_its_own(tmp_path):
    """Their names once came from a reader's address, which Python uses again: a file still mapped was written over."""
    import gc
    x = noise(5000)
    save_wav(Timeline(open_source(wav(tmp_path / "a.wav", x), tmp_path)), tmp_path / "b.wav", bits=24)  # decoded
    kept = []
    for _ in range(60):
        kept.append(open_source(tmp_path / "b.wav", tmp_path / "s"))
        gc.collect()
    assert len({k.frames.filename for k in kept}) == 60
    assert all(np.array_equal(k.frames, kept[0].frames) for k in kept)
