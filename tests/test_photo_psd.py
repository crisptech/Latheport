"""latheport.photo.psd: the 38 generated files (benchmarks/photo/psd_cases.py) read with the right names, blend keys,
opacities, fills, groups and pixels; round trips at every depth, compression, PSD and PSB; files built by hand from the
spec's layouts (not by the writer) for the quirks; a 200 MB file opened with under 1 % of it read; Pillow reading what is
written; and hostile files (every truncation point, 2000 random byte flips, forged sizes and counts).

Seeds are fixed. The hostile cases run with tracemalloc on, so a case that asks for a big allocation fails the test."""
import functools
import os
import random
import struct
import sys
import tempfile
import time
import tracemalloc
import zlib
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from latheport.photo import psd
from latheport.photo.psd import (
    Block,
    Channel,
    Document,
    Group,
    Layer,
    LayerMasks,
    Mask,
    Merged,
    Rect,
    Resource,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "photo"))
import psd_cases as pc

# ---------------------------------------------------------------- builders

def plane(rng, w, h, depth):
    """A plane with runs, gradients and a little noise, so every PackBits path (repeat, literal, long runs) is used."""
    if depth == 1:
        return (rng.integers(0, 4, (h, w)) > 0).astype(np.uint8)
    a = np.add.outer(np.arange(h) * 3, np.arange(w) // 5 * 7) + rng.integers(0, 2, (h, w)) * (np.arange(w) % 11 == 0)
    if depth == 8:
        return a.astype(np.uint8)
    if depth == 16:
        return (a * 251 + 3).astype(np.uint16)
    out = (a / 255.0).astype(np.float32)
    if out.size > 3:
        out.flat[0], out.flat[1], out.flat[2] = np.nan, np.inf, -0.0
    return out


def chan(rng, cid, w, h, depth, comp, psb):
    return Channel(cid, w, h, depth, comp, None, None, psb).with_pixels(plane(rng, w, h, depth), comp)


def layer(rng, name, rect, depth, comp, psb, ids=(0, 1, 2, -1), **kw):
    r = Rect(*rect)
    return Layer(name, r, tuple(chan(rng, i, r.width, r.height, depth, comp, psb) for i in ids), **kw)


def make_doc(depth, comp, version, w=37, h=23, seed=7):
    """A document with everything the model has: masks, groups three deep, unknown blocks, an empty layer, a layer
    off the canvas, a layer with a reversed rectangle, a Unicode name, resources, the merged image."""
    rng = np.random.default_rng(seed)
    psb = version == 2
    c = (depth, comp, psb)
    divider = Layer("</Layer group>", Rect(0, 0, 0, 0), tuple(chan(rng, i, 0, 0, *c) for i in (0, 1, 2, -1)),
                    group=Group(3))

    def folder(name, kind=1):
        return Layer(name, Rect(0, 0, 0, 0), tuple(chan(rng, i, 0, 0, *c) for i in (0, 1, 2, -1)),
                     blend=b"pass", group=Group(kind, b"pass"))

    mask = LayerMasks(Mask(Rect(2, 2, 8, 9), 255, 16, density=200, feather=2.5),
                      Mask(Rect(1, 1, 5, 6), 0, 8))
    masked = layer(rng, "masked", (-5, -6, 10, 12), *c, ids=(0, 1, 2, -1, -2, -3), masks=mask, opacity=77,
                   fill_opacity=33, clipping=True, visible=False, transparency_protected=True, extra_flags=8,
                   blend=b"mul ", blending_ranges=b"\xff\x00" * 4 * 5)
    # the mask channels have the mask rectangles, not the layer's
    masked = replace(masked, channels=tuple(
        ch if ch.id > -2 else chan(rng, ch.id, *((mask.user if ch.id == -2 else mask.real).rect.width,
                                                  (mask.user if ch.id == -2 else mask.real).rect.height), depth, comp,
                                   psb) for ch in masked.channels))
    # bottom to top: three folders nested (Outer holds Middle holds Inner), each opened by a divider below its contents
    layers = (
        layer(rng, "bottom", (0, 0, h, w), *c),
        divider, divider, divider,
        masked,
        folder("Inner"),
        layer(rng, "deep", (3, 4, 9, 20), *c, blocks=(Block(b"levl", b"\1\2\3\4\5\6"),)),
        folder("Middle", 2),
        folder("Outer"),
        layer(rng, "empty", (0, 0, 0, 0), *c),
        layer(rng, "reversed", (10, 10, 4, 4), *c),
        layer(rng, "naïve 日本語 😀 " + "long " * 12, (1, 1, 6, 7), *c,
              blocks=(Block(b"abcd", b"unknown!"), Block(b"TySh", b"\0" * 10), Block(b"zzzz", b""))),
        layer(rng, "", (2, 2, 5, 5), *c, blend=b"scrn"),
    )
    merged = Merged(w, h, depth, 4, comp, None, None, psb).with_pixels(
        np.stack([plane(rng, w, h, depth) for _ in range(4)]), comp)
    res = (Resource(1005, "", psd.Resolution(72, 144.5).pack()), Resource(1039, "", b"icc profile bytes"),
           Resource(2000, "odd name", b"12345"), Resource(2001, "", b""))
    return Document(w, h, depth, psd.RGB, 4, version, res, b"", b"\0" * 12,
                    (Block(b"Anno", b"x" * 10), Block(b"Mtrn", b"\0\1"), Block(b"Mt16", b"\0\1\2\3")), merged, layers)


def hand_psd(version=1, depth=8, in_block=None, negative=False, rect=(0, 0, 2, 3), comp=0, data=None, psb_key=True):
    """A one-layer grayscale file laid out by hand from the spec's tables (not by the writer): layer 'Lé' (name
    in `luni`), an LMsk block, merged image. `in_block` is the key (Lr16, Lr32) the layer info goes in."""
    psb = version == 2
    bytes_per = depth // 8
    w = rect[3] - rect[1]
    h = rect[2] - rect[0]
    vals = (np.arange(w * h) + 1).reshape(h, w).astype(f">u{bytes_per}")
    pix = vals.tobytes() if data is None else data
    chan = struct.pack(">H", comp) + pix
    name = bytes([1]) + b"L" + b"\0\0"
    luni = b"8BIM" + b"luni" + struct.pack(">I", 8) + struct.pack(">I", 2) + "Lé".encode("utf-16-be")
    lmsk = b"8BIM" + b"LMsk" + struct.pack(">Q" if psb else ">I", 4) + b"\1\2\3\4"
    extra = struct.pack(">II", 0, 0) + name + luni + lmsk
    clen = struct.pack(">hQ" if psb else ">hI", 0, len(chan))
    rec = (struct.pack(">iiiiH", *rect, 1) + clen + b"8BIM" + b"norm" + bytes([200, 1, 0, 0])
           + struct.pack(">I", len(extra)) + extra)
    info = struct.pack(">h", -1 if negative else 1) + rec + chan
    info += b"\0" * (-len(info) % 4)
    lw = ">Q" if psb else ">I"
    if in_block:
        key = struct.pack(">Q" if psb else ">I", len(info))
        lm = struct.pack(lw, 0) + struct.pack(">I", 0) + b"8BIM" + in_block + key + info
    else:
        lm = struct.pack(lw, len(info)) + info + struct.pack(">I", 0)
    merged_vals = (np.arange(6) + 10).astype(f">u{bytes_per}").tobytes()
    return (b"8BPS" + struct.pack(">H", version) + b"\0" * 6 + struct.pack(">HIIHH", 1, 2, 3, depth, 1)
            + struct.pack(">I", 0) + struct.pack(">I", 0) + struct.pack(lw, len(lm)) + lm
            + struct.pack(">H", 0) + merged_vals)


def reread(doc, tmp_path, name="a.psd"):
    path = tmp_path / name
    psd.write(doc, path)
    return psd.read(path), path


# ---------------------------------------------------------------- the 38 generated files

@pytest.fixture(scope="session")
def cases_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("psd_cases")
    pc.write_all(d)
    return d


def test_there_are_38_cases():
    assert len(pc.CASES) == 38


@pytest.mark.parametrize("case", pc.CASES, ids=lambda c: c.file)
def test_a_generated_file_reads_with_its_layers(case, cases_dir):
    doc = psd.read(cases_dir / case.file)
    assert (doc.width, doc.height, doc.depth, doc.mode, doc.channels, doc.version) == (64, 64, 8, psd.RGB, 3, 1)
    names = [lay.name for lay in doc.layers]
    if case.kind == "style":
        assert names == ["bottom", "shape"]
        shape = doc.layers[1]
        assert shape.rect == Rect(16, 16, 48, 48) and shape.kind == "pixels"
        assert {b.key for b in shape.blocks} & {b"lrFX", b"lfx2"}
        assert doc.layers[0].blocks == ()
        expected = np.full((3, 64, 64), 128, np.uint8)
    else:
        key = case.key.encode()
        bottom, top = pc._bottom_pixels(), pc._top_pixels()
        group = case.key == "pass"
        if group:
            assert names == ["bottom", "</Layer group>", "band 100", "band op50", "band fill50", "Group 1"]
            assert [lay.kind for lay in doc.layers] == ["pixels", "group_end", "pixels", "pixels", "pixels",
                                                        "group_start"]
            assert doc.layers[1].group == Group(3) and doc.layers[5].group == Group(1, b"pass")
            assert doc.layers[5].blend == b"pass"
            nodes = psd.tree(doc.layers)
            assert [n.layer.name for n in nodes] == ["bottom", "Group 1"]
            assert [n.layer.name for n in nodes[1].children] == ["band 100", "band op50", "band fill50"]
            assert nodes[1].end.name == "</Layer group>"
            assert psd.flatten(nodes) == doc.layers
            bands = doc.layers[2:5]
        else:
            assert names == ["bottom", "band 100", "band op50", "band fill50"]
            bands = doc.layers[1:]
            assert [lay.blend for lay in bands] == [key] * 3
        assert doc.layers[0].blend == b"norm" and doc.layers[0].opacity == 255
        assert [b.opacity for b in bands] == [255, 128, 255]
        assert [b.fill_opacity for b in bands] == [255, 255, 128]
        assert doc.layers[0].fill_opacity == 255
        assert [b.rect for b in bands] == [Rect(r0, 0, r1, 64) for r0, r1 in pc.BANDS]
        assert all(b.visible and not b.clipping for b in doc.layers) and all(b.group is None for b in bands)
        assert [c.id for c in doc.layers[0].channels] == [-1, 0, 1, 2]
        for i, c in enumerate(doc.layers[0].channels[1:]):
            assert np.array_equal(c.pixels(), bottom[..., i])
        assert np.array_equal(doc.layers[0].channel(-1).pixels(), np.full((64, 64), 255, np.uint8))
        for b, (r0, r1) in zip(bands, pc.BANDS):
            for i in range(3):
                assert np.array_equal(b.channel(i).pixels(), top[r0:r1, :, i])
            assert b.block(b"iOpa") is None  # lifted into fill_opacity
        expected = pc._merged_blend(case.key, None).transpose(2, 0, 1)
    assert np.array_equal(doc.merged.pixels(), expected)
    with Image.open(cases_dir / case.file) as im:  # an independent reader agrees on the merged image
        assert im.size == (64, 64)
        assert np.array_equal(np.asarray(im.convert("RGB")), expected.transpose(1, 2, 0))


@pytest.mark.parametrize("case", pc.CASES, ids=lambda c: c.file)
def test_a_generated_file_round_trips(case, cases_dir, tmp_path):
    first = psd.read(cases_dir / case.file)
    second, path = reread(first, tmp_path)
    assert first == second
    psd.write(second, tmp_path / "b.psd")
    assert path.read_bytes() == (tmp_path / "b.psd").read_bytes()


# ---------------------------------------------------------------- round trips

@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("comp", [psd.RAW, psd.RLE, psd.ZIP, psd.ZIP_PREDICTED])
@pytest.mark.parametrize("depth", [8, 16, 32])
def test_a_full_document_round_trips(depth, comp, version, tmp_path, monkeypatch):
    doc = make_doc(depth, comp, version)
    back, path = reread(doc, tmp_path)
    assert back == doc
    assert back.version == version and back.layer_holder == {8: b"", 16: b"Lr16", 32: b"Lr32"}[depth]
    # every plane is the same, bit for bit (float planes included)
    for a, b in zip(doc.layers, back.layers):
        assert [c.id for c in a.channels] == [c.id for c in b.channels]
        for ca, cb in zip(a.channels, b.channels):
            assert ca.pixels().tobytes() == cb.pixels().tobytes()
            assert cb.compression == comp
    # writing what was read again copies the compressed bytes: nothing is decoded or encoded, the file is identical
    def refuse(*a, **k):
        raise AssertionError("pixels were decoded or encoded")
    monkeypatch.setattr(psd, "_decode_plane", refuse)
    monkeypatch.setattr(psd, "_encode_plane", refuse)
    monkeypatch.setattr(psd, "_packbits_rows", refuse)
    psd.write(back, tmp_path / "b.psd")
    assert path.read_bytes() == (tmp_path / "b.psd").read_bytes()


@pytest.mark.parametrize("comp", [psd.RAW, psd.RLE, psd.ZIP, psd.ZIP_PREDICTED])
@pytest.mark.parametrize("version", [1, 2])
def test_a_bitmap_round_trips(comp, version, tmp_path):
    rng = np.random.default_rng(3)
    w, h = 21, 9
    merged = Merged(w, h, 1, 1).with_pixels(plane(rng, w, h, 1)[None], comp)
    doc = Document(w, h, 1, psd.BITMAP, 1, version, merged=merged)
    back, _ = reread(doc, tmp_path)
    assert back == doc and back.merged.pixels().shape == (1, h, w)


@pytest.mark.parametrize("w", [1, 2, 7, 8, 9, 15, 16, 17, 127, 128, 129, 255, 257])
@pytest.mark.parametrize("depth", [1, 8, 16, 32])
def test_odd_widths_round_trip_in_every_compression(w, depth, tmp_path):
    rng = np.random.default_rng(w)
    for comp in (psd.RAW, psd.RLE, psd.ZIP, psd.ZIP_PREDICTED):
        c = Channel(0, w, 3, depth).with_pixels(plane(rng, w, 3, depth), comp)
        m = Merged(w, 3, depth, 1).with_pixels(np.stack([c.pixels()]), comp)
        lay = Layer("x", Rect(0, 0, 3, w), (c,)) if depth != 1 else None
        doc = Document(w, 3, depth, psd.GRAYSCALE if depth != 1 else psd.BITMAP, 1, merged=m,
                       layers=(lay,) if lay else ())
        back, _ = reread(doc, tmp_path)
        assert back == doc
        if lay:
            assert back.layers[0].channels[0].pixels().tobytes() == c.pixels().tobytes()


def test_a_psd_converts_to_a_psb_and_back_without_decoding_the_rows(tmp_path, monkeypatch):
    doc = make_doc(8, psd.RLE, 1)
    as_psd, _ = reread(doc, tmp_path)
    big = replace(as_psd, version=2)
    with monkeypatch.context() as m:
        m.setattr(psd, "_decode_plane", lambda *a: (_ for _ in ()).throw(AssertionError("decoded")))
        m.setattr(psd, "_rle_decode", lambda *a: (_ for _ in ()).throw(AssertionError("decoded")))
        path = tmp_path / "b.psb"
        psd.write(big, path)
    as_psb = psd.read(path)
    assert as_psb == big and path.stat().st_size > (tmp_path / "a.psd").stat().st_size
    again, _ = reread(replace(as_psb, version=1), tmp_path, "c.psd")
    assert again == as_psd
    assert again.layers[0].channels[0].pixels().tobytes() == doc.layers[0].channels[0].pixels().tobytes()


def test_a_float_plane_keeps_its_bits(tmp_path):
    arr = np.array([[np.nan, np.inf, -np.inf, -0.0, 0.0, 1e-45, 3.4e38]], np.float32)
    for comp in (psd.RAW, psd.RLE, psd.ZIP, psd.ZIP_PREDICTED):
        c = Channel(0, 7, 1, 32).with_pixels(arr, comp)
        m = Merged(7, 1, 32, 1).with_pixels(arr[None], comp)
        back, _ = reread(Document(7, 1, 32, psd.GRAYSCALE, 1, merged=m, layers=(Layer("f", Rect(0, 0, 1, 7), (c,)),)),
                         tmp_path)
        assert back.layers[0].channels[0].pixels().tobytes() == arr.tobytes()
        assert back.merged.plane(0).tobytes() == arr.tobytes()


def test_a_layer_with_two_psb_only_keys_keeps_long_lengths(tmp_path):
    lay = Layer("k", Rect(0, 0, 0, 0), blocks=(Block(b"LMsk", b"1234"), Block(b"PxSD", b"abcdef"),
                                              Block(b"lnk2", b"zz")))
    m = Merged(4, 4, 8, 1).with_pixels(np.zeros((1, 4, 4), np.uint8))
    for version in (1, 2):
        doc = Document(4, 4, 8, psd.GRAYSCALE, 1, version, merged=m, layers=(lay,),
                       blocks=(Block(b"Alph", b"ab"), Block(b"Mt32", b"cdef"), Block(b"keep", b"xy")))
        back, path = reread(doc, tmp_path)
        assert back == doc
        raw = path.read_bytes()
        assert (b"LMsk" + struct.pack(">Q", 4) in raw) == (version == 2)
        assert (b"keep" + struct.pack(">I", 2) in raw)  # a key not in the list stays 4 bytes in a PSB too


# ---------------------------------------------------------------- the model's helpers

def test_a_layers_kind_names_what_it_is():
    def kind(*keys, group=None):
        return Layer("x", group=group, blocks=tuple(Block(k, b"") for k in keys)).kind
    assert kind() == "pixels"
    assert kind(b"levl") == "adjustment:levl" and kind(b"hue ") == "adjustment:hue"
    assert kind(b"SoCo") == "adjustment:SoCo" and kind(b"SoCo", b"vmsk") == "shape"
    assert kind(b"TySh") == "text" and kind(b"tySh") == "text"
    assert kind(b"SoLd") == "smart_object" and kind(b"SoLE", b"TySh") == "smart_object"
    assert kind(b"vsms") == "shape" and kind(b"lrFX") == "pixels"
    assert kind(group=Group(1)) == "group_start" and kind(group=Group(2)) == "group_start"
    assert kind(group=Group(3)) == "group_end" and kind(group=Group(0)) == "pixels"


def test_the_flat_list_becomes_a_tree_and_back():
    def lay(name, kind=None):
        return Layer(name, group=None if kind is None else Group(kind))
    flat = (lay("a"), lay("end1", 3), lay("b"), lay("end2", 3), lay("c"), lay("g2", 1), lay("end3", 3), lay("g3", 2),
            lay("d"), lay("g1", 1), lay("e"))
    nodes = psd.tree(flat)
    assert [n.layer.name for n in nodes] == ["a", "g1", "e"]
    g1 = nodes[1]
    assert g1.is_group and g1.end.name == "end1" and [n.layer.name for n in g1.children] == ["b", "g2", "g3", "d"]
    g2, g3 = g1.children[1:3]
    assert g2.end.name == "end2" and [n.layer.name for n in g2.children] == ["c"]
    assert g3.end.name == "end3" and g3.children == () and g3.layer.group == Group(2)
    assert not nodes[0].is_group and nodes[0].children is None
    assert psd.flatten(nodes) == flat
    for bad in ((lay("end", 3),), (lay("g", 1),), (lay("a"), lay("g", 1), lay("end", 3))):
        with pytest.raises(psd.PsdError):
            psd.tree(bad)


def test_a_tree_of_thousands_of_levels_needs_no_recursion():
    n = 5000
    flat = tuple(Layer(f"end{i}", group=Group(3)) for i in range(n)) + (Layer("leaf"),) + tuple(
        Layer(f"g{i}", group=Group(1)) for i in reversed(range(n)))
    nodes = psd.tree(flat)
    assert psd.flatten(nodes) == flat
    node, depth = nodes[0], 1
    while node.children and node.children[0].is_group:
        node, depth = node.children[0], depth + 1
    assert len(nodes) == 1 and depth == n and node.children[0].layer.name == "leaf"


def test_resources_have_helpers_for_the_profile_and_the_resolution():
    doc = Document(4, 4, 8, psd.GRAYSCALE, 1)
    assert doc.icc_profile is None and doc.resolution is None
    doc = doc.with_icc_profile(b"profile").with_resolution(psd.Resolution(300, 150.25, 1, 2))
    assert doc.icc_profile == b"profile" and doc.resolution == psd.Resolution(300, 150.25, 1, 2)
    assert [r.id for r in doc.resources] == [1039, 1005]
    assert doc.with_icc_profile(b"other").resources[0].data == b"other" and len(doc.resources) == 2
    assert doc.with_icc_profile(None).icc_profile is None and len(doc.with_icc_profile(None).resources) == 1
    assert Resource(1005, "", psd.Resolution(72, 72).pack()).data == struct.pack(">IHHIHH", 72 << 16, 1, 1, 72 << 16, 1, 1)


def test_pixels_must_fit_the_plane():
    c = Channel(0, 3, 2, 8)
    with pytest.raises(ValueError):
        c.with_pixels(np.zeros((2, 4), np.uint8))
    with pytest.raises(ValueError):
        c.with_pixels(np.zeros((2, 3), np.uint16))
    with pytest.raises(ValueError):
        Merged(3, 2, 8, 2).with_pixels(np.zeros((1, 2, 3), np.uint8))
    arr = np.arange(6, dtype=np.uint8).reshape(2, 3)
    ch = c.with_pixels(arr)
    arr[0, 0] = 99  # the channel took a copy
    assert ch.pixels()[0, 0] == 0
    ch.pixels()[0, 0] = 5  # and hands out copies
    assert ch.pixels()[0, 0] == 0


# ---------------------------------------------------------------- PackBits and ZIP against references

def unpack_ref(row):
    """A plain reference decoder of PackBits, written from the spec's description (header -128 does nothing)."""
    out, i = bytearray(), 0
    while i < len(row):
        n = row[i]
        i += 1
        if n < 128:
            out += row[i:i + n + 1]
            i += n + 1
        elif n > 128:
            out += bytes([row[i]]) * (257 - n)
            i += 1
    return bytes(out)


def test_the_packbits_encoder_agrees_with_a_reference_decoder():
    rng = np.random.default_rng(11)
    rows = []
    for n in list(range(1, 40)) + [127, 128, 129, 130, 255, 256, 257, 258, 300, 1000]:
        rows.append(np.full(n, 7, np.uint8))                         # one long run (leftover chunks of 1 and 2)
        rows.append(rng.integers(0, 256, n).astype(np.uint8))        # nothing but literals
        rows.append(rng.integers(0, 2, n).astype(np.uint8))          # short runs of 1 to 3
        rows.append(np.repeat(rng.integers(0, 256, n // 3 + 1), 3)[:n].astype(np.uint8))   # runs of exactly 3
        rows.append(np.repeat(rng.integers(0, 256, n // 2 + 1), 2)[:n].astype(np.uint8))   # runs of exactly 2
    by_width = {}
    for r in rows:
        by_width.setdefault(len(r), []).append(r)
    total = 0
    for width, group in by_width.items():
        block = np.stack(group)
        counts, data = psd._packbits_rows(block)
        pos = 0
        for row, n in zip(group, counts):
            comp = data[pos:pos + int(n)]
            pos += int(n)
            assert unpack_ref(comp) == row.tobytes()
            assert len(comp) <= width + (width + 127) // 128  # never worse than literal chunks
            total += 1
        assert pos == len(data)
        assert np.array_equal(psd._rle_decode(counts.astype(">u2"), data, width, len(group)), block)
    assert total == len(rows)


def test_a_long_run_compresses_and_pillow_decodes_what_the_encoder_wrote():
    rows = np.zeros((300, 5000), np.uint8)
    counts, data = psd._packbits_rows(rows)
    assert counts.max() == 2 * 40 and len(data) == 300 * 80  # 39 chunks of 128 and one of 8
    back = np.frombuffer(Image.frombytes("L", (rows.size, 1), data, "packbits", "L").tobytes(), np.uint8)
    assert not back.any() and back.size == rows.size


def test_rle_header_minus_128_does_nothing_and_rows_are_decoded_by_the_spec():
    row = bytes([0x80, 2, 1, 2, 3, 0xFD, 9, 0x80])
    counts = np.array([len(row)], ">u2")
    assert psd._rle_decode(counts, row, 7, 1).tobytes() == bytes([1, 2, 3, 9, 9, 9, 9]) == unpack_ref(row)


def test_zip_with_prediction_is_the_delta_of_each_row():
    rows = np.array([[10, 12, 11, 255, 0], [1, 1, 1, 1, 1]], np.uint8)
    deltas = np.array([[10, 2, 255, 244, 1], [1, 0, 0, 0, 0]], np.uint8)
    payload = zlib.compress(deltas.tobytes())
    assert np.array_equal(psd._decode_plane(payload, psd.ZIP_PREDICTED, 5, 2, 8, False), rows)
    assert np.array_equal(psd._decode_plane(zlib.compress(rows.tobytes()), psd.ZIP, 5, 2, 8, False), rows)
    words = np.array([[1000, 1001, 999, 65535, 0]], np.uint16)
    d16 = np.array([[1000, 1, 65534, 64536, 1]], np.uint16)
    assert np.array_equal(psd._decode_plane(zlib.compress(d16.astype(">u2").tobytes()), psd.ZIP_PREDICTED, 5, 1, 16,
                                            False), words)


def test_the_32_bit_prediction_splits_the_bytes_of_a_row_into_four_planes_then_takes_deltas():
    vals = np.array([[1.0, 2.0, -3.5]], np.float32)
    raw = vals.astype(">f4").tobytes()
    planes = np.frombuffer(raw, np.uint8).reshape(3, 4).T.reshape(-1)  # all first bytes, then all second ...
    delta = planes.copy()
    delta[1:] = planes[1:] - planes[:-1]
    got = psd._decode_plane(zlib.compress(delta.tobytes()), psd.ZIP_PREDICTED, 3, 1, 32, False)
    assert got.tobytes() == vals.tobytes()
    enc = psd._encode_plane(vals, psd.ZIP_PREDICTED, 32, False)
    assert zlib.decompress(enc) == delta.tobytes()


# ---------------------------------------------------------------- files laid out by hand from the spec

@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("depth", [8, 16, 32])
def test_a_hand_made_file_reads(version, depth):
    data = hand_psd(version, depth, in_block=None if depth == 8 else (b"Lr16" if depth == 16 else b"Lr32"))
    doc = psd.read(data)
    assert (doc.version, doc.depth, doc.width, doc.height, doc.mode) == (version, depth, 3, 2, psd.GRAYSCALE)
    assert doc.layer_holder == ({8: b"", 16: b"Lr16", 32: b"Lr32"}[depth])
    (lay,) = doc.layers
    assert lay.name == "Lé" and lay.legacy_name == b"L" and lay.rect == Rect(0, 0, 2, 3)
    assert lay.opacity == 200 and lay.clipping and lay.visible and not lay.transparency_protected
    assert lay.blocks == (Block(b"LMsk", b"\1\2\3\4"),)
    got = lay.channels[0].pixels()
    assert got.dtype == {8: np.uint8, 16: np.uint16, 32: np.float32}[depth]
    if depth == 32:
        assert np.array_equal(got.view(np.uint32), np.arange(1, 7, dtype=np.uint32).reshape(2, 3))
    else:
        assert np.array_equal(got, np.arange(1, 7).reshape(2, 3))
    assert np.array_equal(doc.merged.pixels().reshape(-1).view(np.uint32 if depth == 32 else got.dtype),
                          np.arange(10, 16))


def test_a_negative_layer_count_means_the_merged_image_has_transparency():
    doc = psd.read(hand_psd(negative=True))
    assert doc.merged_transparency and len(doc.layers) == 1
    assert not psd.read(hand_psd()).merged_transparency


def test_flags_bit_1_set_means_hidden_and_bit_0_transparency_protected():
    raw = bytearray(hand_psd())
    at = raw.index(b"8BIMnorm") + 8
    assert raw[at:at + 4] == bytes([200, 1, 0, 0])
    for flags, vis, prot in ((0, True, False), (1, True, True), (2, False, False), (3, False, True)):
        raw[at + 2] = flags
        lay = psd.read(bytes(raw)).layers[0]
        assert (lay.visible, lay.transparency_protected) == (vis, prot)
    raw[at + 2] = 0b1011100  # bits 3, 4 and 6 come back unchanged
    assert psd.read(bytes(raw)).layers[0].extra_flags == 0b1011100


def test_a_hand_made_rle_channel_reads_from_its_row_counts():
    rows = [bytes([0xFD, 5]), bytes([2, 1, 2, 3])]  # row 0: 5 5 5 5; row 1: 1 2 3 (width 4 and 3 are mixed on purpose)
    body = struct.pack(">HH", 2, 4) + rows[0] + rows[1]
    data = hand_psd(rect=(0, 0, 2, 4), comp=1, data=body)
    lay = psd.read(data).layers[0]
    assert lay.channels[0].compression == psd.RLE
    with pytest.raises(psd.PsdError):  # row 1 holds 3 pixels where the rectangle says 4
        lay.channels[0].pixels()
    body = struct.pack(">HH", 2, 5) + rows[0] + bytes([3, 1, 2, 3, 4])
    lay = psd.read(hand_psd(rect=(0, 0, 2, 4), comp=1, data=body)).layers[0]
    assert np.array_equal(lay.channels[0].pixels(), [[5, 5, 5, 5], [1, 2, 3, 4]])


def test_a_hand_made_zip_channel_reads():
    pix = bytes(range(1, 7))
    lay = psd.read(hand_psd(comp=2, data=zlib.compress(pix))).layers[0]
    assert np.array_equal(lay.channels[0].pixels(), np.arange(1, 7).reshape(2, 3))
    deltas = bytes([1, 1, 1, 4, 1, 1])
    lay = psd.read(hand_psd(comp=3, data=zlib.compress(deltas))).layers[0]
    assert np.array_equal(lay.channels[0].pixels(), [[1, 2, 3], [4, 5, 6]])


def test_a_layer_info_with_a_block_keeps_both_ways_of_holding_layers(tmp_path):
    doc = psd.read(hand_psd(2, 16, in_block=b"Layr"))
    assert doc.layer_holder == b"Layr" and len(doc.layers) == 1
    back, _ = reread(doc, tmp_path)
    assert back.layer_holder == b"Layr" and back == doc
    # both a direct layer info and a holder block: the direct one is the layers, the block stays a raw block
    raw = bytearray(hand_psd())
    holder = b"8BIM" + b"Lr16" + struct.pack(">I", 4) + b"wxyz"
    at = 26 + 4 + 4  # header, colour mode length, resources length
    (lm_len,) = struct.unpack_from(">I", raw, at)
    raw[at + 4 + lm_len:at + 4 + lm_len] = holder
    struct.pack_into(">I", raw, at, lm_len + len(holder))
    assert psd.read(bytes(raw)).blocks == (Block(b"Lr16", b"wxyz"),)


# ---------------------------------------------------------------- what the format can't hold

def tiny(**kw):
    base = {"width": 4, "height": 4, "depth": 8, "mode": psd.GRAYSCALE, "channels": 1}
    base.update(kw)
    return Document(**base)


@pytest.mark.parametrize("change", [
    {"width": 30001}, {"height": 30001}, {"width": 0}, {"depth": 12}, {"mode": 5}, {"channels": 57}, {"channels": 0},
    {"version": 3}, {"width": 300001, "version": 2},
    {"layers": tuple(Layer("x") for _ in range(32768))},
    {"resources": (Resource(70000, "", b""),)},
    {"layers": (Layer("x", opacity=300),)}, {"layers": (Layer("x", blend=b"no"),)},
    {"layers": (Layer("x", Rect(0, 0, 2**31, 1)),)},
    {"layers": (Layer("x", Rect(0, 0, 1, 1), (Channel(0, 2, 2, 8),)),)},
    {"layers": (Layer("x", Rect(0, 0, 1, 1), (Channel(0, 1, 1, 16),)),)},
    {"layers": (Layer("x", Rect(0, 0, 1, 1), (Channel(0, 1, 1, 8), Channel(0, 1, 1, 8))),)},
    {"blocks": (Block(b"toolong", b""),)},
    {"merged": Merged(5, 4, 8, 1)},
    {"layer_holder": b"nope"},
], ids=lambda c: str(sorted(c)))
def test_what_the_format_cant_hold_is_refused_with_a_clear_error(change, tmp_path):
    path = tmp_path / "x.psd"
    path.write_bytes(b"old")
    with pytest.raises(ValueError) as e:
        psd.write(tiny(**change), path)
    assert str(e.value) and "\u2014" not in str(e.value)
    assert path.read_bytes() == b"old" and os.listdir(tmp_path) == ["x.psd"]


def test_a_psb_holds_what_a_psd_cannot(tmp_path):
    wide = Document(40000, 1, 8, psd.GRAYSCALE, 1, 2)
    with pytest.raises(ValueError):
        psd.write(replace(wide, version=1), tmp_path / "a.psd")
    psd.write(replace(wide, merged=None), tmp_path / "a.psb")
    assert psd.read(tmp_path / "a.psb").width == 40000


def test_a_plane_too_wide_for_psd_row_counts_is_written_as_zip(tmp_path):
    w = 20000  # 32-bit noise rows are 80000 bytes, more than the 2-byte row count holds
    arr = np.random.default_rng(5).random((2, w)).astype(np.float32)
    c = Channel(0, w, 2, 32).with_pixels(arr, psd.RLE)
    m = Merged(w, 2, 32, 1).with_pixels(arr[None], psd.RLE)
    doc = Document(w, 2, 32, psd.GRAYSCALE, 1, merged=m, layers=(Layer("n", Rect(0, 0, 2, w), (c,)),))
    back, _ = reread(doc, tmp_path)
    assert back == doc
    assert back.layers[0].channels[0].compression == psd.ZIP and back.merged.compression == psd.ZIP
    doc2 = replace(doc, version=2)
    back2, _ = reread(doc2, tmp_path, "b.psb")
    assert back2.layers[0].channels[0].compression == psd.RLE and back2 == doc2


def test_a_failed_write_leaves_the_old_file_and_no_stray_files(tmp_path, monkeypatch):
    path = tmp_path / "keep.psd"
    psd.write(make_doc(8, psd.RLE, 1), path)
    before = path.read_bytes()

    def boom(out, parts):
        out.write(b"half a file")
        raise OSError("disk full")
    monkeypatch.setattr(psd, "_copy", boom)
    with pytest.raises(OSError):
        psd.write(make_doc(8, psd.RAW, 1, seed=9), path)
    assert path.read_bytes() == before and os.listdir(tmp_path) == ["keep.psd"]


def test_a_file_is_written_beside_its_target_then_put_in_place(tmp_path, monkeypatch):
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append((Path(a).parent, Path(b))), real(a, b)))
    psd.write(make_doc(8, psd.RAW, 1), tmp_path / "x.psd")
    assert seen == [(tmp_path, tmp_path / "x.psd")]


def test_saving_over_the_file_a_document_was_read_from(tmp_path):
    path = tmp_path / "a.psd"
    psd.write(make_doc(8, psd.RLE, 1), path)
    doc = psd.read(path)
    lay = doc.layers[0]
    edited = replace(doc, layers=(replace(lay, channels=(lay.channels[0].with_pixels(
        np.full((23, 37), 9, np.uint8)),) + lay.channels[1:]),) + doc.layers[1:])
    other = lay.channels[1].pixels()
    fresh = psd.write(edited, path, reopen=True)
    assert (fresh.layers[0].channels[0].pixels() == 9).all()
    assert fresh.layers[0].channels[1].pixels().tobytes() == other.tobytes()
    with pytest.raises(psd.PsdError, match="changed"):  # the old document points into the file that was replaced
        doc.layers[0].channels[1].pixels()


# ---------------------------------------------------------------- Pillow reads what is written

def opaque(lay):
    """The layer with a fully opaque alpha channel (Pillow gives other colours under transparent pixels)."""
    return replace(lay, channels=lay.channels[:3] + (lay.channels[3].with_pixels(
        np.full((lay.rect.height, lay.rect.width), 255, np.uint8), lay.channels[3].compression),))


@pytest.mark.parametrize("comp", [psd.RAW, psd.RLE])
@pytest.mark.parametrize("w,h", [(9, 9), (13, 7), (64, 40)])
def test_pillow_reads_the_merged_image_and_simple_layers_of_what_is_written(comp, w, h, tmp_path):
    rng = np.random.default_rng(w)
    low = opaque(layer(rng, "low", (0, 0, h, w), 8, comp, False))
    high = opaque(layer(rng, "high one", (h // 3, w // 3, h, w), 8, comp, False))
    merged = Merged(w, h, 8, 4).with_pixels(np.stack([plane(rng, w, h, 8) for _ in range(4)]), comp)
    doc = Document(w, h, 8, psd.RGB, 4, merged=merged, layers=(low, high))
    path = tmp_path / "p.psd"
    psd.write(doc, path)
    with Image.open(path) as im:
        assert np.array_equal(np.asarray(im), merged.pixels().transpose(1, 2, 0))
    if comp != psd.RLE:
        return  # Pillow can't list the layers of some raw-layer files laid out like the generated ones (checked alone)
    with Image.open(path) as im:
        assert im.size == (w, h) and im.mode == "RGBA"
        assert [(n, box) for n, _, box, _ in im.layers] == [("low", (0, 0, w, h)), ("high one", (w // 3, h // 3, w, h))]
        # Pillow's frame 1 is the merged image and frame k the layer k - 1, so only the upper layer can be reached
        im.seek(2)
        im.load()
        box = (high.rect.left, high.rect.top, high.rect.right, high.rect.bottom)
        want = np.stack([high.channel(c).pixels() for c in (0, 1, 2, -1)], axis=-1)
        assert np.array_equal(np.asarray(im.crop(box)), want)


def test_pillow_agrees_on_a_file_with_a_group_and_blend_keys(cases_dir):
    with Image.open(cases_dir / "blend_pass_group.psd") as im:
        names = [n for n, *_ in im.layers]
    assert names == [lay.name for lay in psd.read(cases_dir / "blend_pass_group.psd").layers]


# ---------------------------------------------------------------- lazy opening

class CountingFile:
    def __init__(self, f, log):
        self.f, self.log = f, log

    def read(self, n=-1):
        out = self.f.read(n)
        self.log.append(len(out))
        return out

    def __getattr__(self, name):
        return getattr(self.f, name)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()


def test_a_200_mb_file_opens_by_reading_under_one_percent_of_it(tmp_path, monkeypatch):
    w, h = 6000, 8500
    z = np.zeros((h, w), np.uint8)
    chans = tuple(Channel(i, w, h, 8, psd.RAW, None, z) for i in (0, 1, 2, -1))
    doc = Document(w, h, 8, psd.RGB, 4, layers=(Layer("big", Rect(0, 0, h, w), chans),
                                                Layer("small", Rect(0, 0, 4, 4), tuple(
                                                    Channel(i, 4, 4, 8, psd.RAW, None, z[:4, :4]) for i in (0, 1, 2)))))
    path = tmp_path / "big.psd"
    psd.write(doc, path)
    del doc, chans, z
    size = path.stat().st_size
    assert size > 200_000_000
    log = []
    monkeypatch.setattr(psd, "_open", lambda p, m: CountingFile(open(p, m), log))  # noqa: SIM115
    t = time.perf_counter()
    opened = psd.read(path)
    took = time.perf_counter() - t
    assert sum(log) < size * 0.01, (sum(log), size)
    assert len(opened.layers) == 2 and opened.layers[0].channels[0].width == w
    assert took < 1.0, took
    print(f"\nopen: {took * 1000:.1f} ms, {sum(log)} bytes read in {len(log)} reads of a {size / 1e6:.0f} MB file")
    # pixels come only when asked for: one small channel costs about its own size
    log.clear()
    px = opened.layers[1].channels[0].pixels()
    assert px.shape == (4, 4) and sum(log) < 100
    log.clear()
    big = opened.layers[0].channels[3].pixels()
    assert big.shape == (h, w) and w * h <= sum(log) < w * h * 1.001
    # a file that changed under an open document is refused instead of read at the wrong offsets
    with open(path, "r+b") as f:
        f.write(b"8BPS")
    with pytest.raises(psd.PsdError, match="changed"):
        opened.layers[0].channels[0].pixels()


# ---------------------------------------------------------------- hostile files

def touch(doc):
    """Everything a caller might do with a document that was read."""
    for lay in doc.layers:
        _ = lay.kind
        for c in lay.channels:
            c.pixels()
    if doc.merged is not None:
        doc.merged.pixels()
        for i in range(doc.merged.channels):
            doc.merged.plane(i)
    _ = doc.icc_profile, doc.resolution
    psd.flatten(psd.tree(doc.layers))


@functools.cache
def fuzz_base():
    rng = np.random.default_rng(2)
    comps = [psd.RAW, psd.RLE, psd.ZIP, psd.ZIP_PREDICTED]
    c = (8, psd.RLE, False)
    mask = LayerMasks(Mask(Rect(0, 0, 3, 3), 255, 16, density=9, feather=1.0), Mask(Rect(0, 0, 2, 2), 0, 0))
    lay = layer(rng, "ünï", (-1, -2, 6, 7), 8, comps[1], False, ids=(0, 1, 2, -1))
    masked = replace(layer(rng, "m", (0, 0, 5, 6), *c, ids=(0, -2, -3)), masks=mask, channels=(
        chan(rng, 0, 6, 5, *c), chan(rng, -2, 3, 3, *c), chan(rng, -3, 2, 2, *c)))
    zip_layer = layer(rng, "z", (0, 0, 4, 5), 8, comps[3], False, blocks=(Block(b"levl", b"1234"),))
    group = (Layer("</Layer group>", group=Group(3)), layer(rng, "in", (0, 0, 2, 2), *c),
             Layer("grp", group=Group(1, b"pass")))
    merged = Merged(8, 6, 8, 3).with_pixels(np.stack([plane(rng, 8, 6, 8) for _ in range(3)]), psd.RLE)
    doc = Document(8, 6, 8, psd.RGB, 3, 1, (Resource(1005, "", psd.Resolution(72, 72).pack()), Resource(1039, "", b"icc")),
                   b"", b"\0" * 12, (Block(b"Anno", b"abcd"),), merged, (lay, masked, zip_layer, *group))
    with tempfile.TemporaryDirectory() as d:
        psd.write(doc, Path(d) / "f.psd")
        return (Path(d) / "f.psd").read_bytes()


def check_case(data, label, worst):
    """Reads and touches everything; True if the file read, False if PsdError (anything else fails the test)."""
    t = time.perf_counter()
    ok = True
    try:
        touch(psd.read(data))
    except psd.PsdError as e:
        ok = False
        assert str(e) and len(str(e)) < 120, (label, str(e))
    took = time.perf_counter() - t
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.reset_peak()
    assert took < 1.0, (label, took)
    assert peak < 32_000_000, (label, peak)
    worst[0] = max(worst[0], took)
    worst[1] = max(worst[1], peak)
    return ok


def test_the_fuzz_base_reads_whole():
    base = fuzz_base()
    doc = psd.read(base)
    touch(doc)
    assert len(doc.layers) == 6 and 1000 < len(base) < 6000, len(base)


def test_every_truncation_of_a_small_file_reads_or_raises_psderror():
    base = fuzz_base()
    worst = [0.0, 0]
    tracemalloc.start()
    try:
        for n in range(len(base)):
            check_case(base[:n], ("cut", n), worst)
    finally:
        tracemalloc.stop()
    print(f"\n{len(base)} truncations: slowest {worst[0] * 1000:.1f} ms, peak {worst[1] / 1e6:.2f} MB")


def test_2000_random_byte_flips_read_or_raise_psderror():
    base = fuzz_base()
    rng = random.Random(20261220)
    worst = [0.0, 0]
    survived = 0
    tracemalloc.start()
    try:
        for i in range(2000):
            data = bytearray(base)
            # half the flips land in the structure at the front (header, resources, layer records)
            at = rng.randrange(len(data)) if i % 2 else rng.randrange(min(len(data), 400))
            data[at] = rng.choice([0, 0xFF, 0x80, 0x7F, rng.randrange(256)]) if i % 3 else data[at] ^ (1 << rng.randrange(8))
            if i % 7 == 0:  # and some change four bytes at once, which can forge a whole length
                p = rng.randrange(len(data) - 4)
                data[p:p + 4] = rng.choice([b"\xff\xff\xff\xff", b"\x7f\xff\xff\xff", b"\x80\0\0\0", b"\0\0\0\0"])
            survived += check_case(bytes(data), ("flip", i), worst)
    finally:
        tracemalloc.stop()
    assert 100 < survived < 2000  # some flips are harmless, some are caught: both paths ran
    print(f"\n2000 flips, {survived} still read: slowest {worst[0] * 1000:.1f} ms, peak {worst[1] / 1e6:.2f} MB")


def test_flips_at_every_byte_of_the_front_of_the_file():
    base = fuzz_base()
    worst = [0.0, 0]
    tracemalloc.start()
    try:
        for at in range(300):
            for val in (0, 0xFF, 0x7F):
                data = bytearray(base)
                data[at] = val
                check_case(bytes(data), ("front", at, val), worst)
    finally:
        tracemalloc.stop()


def with_tracemalloc(fn):
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_forged_counts_and_sizes_are_refused_before_anything_is_allocated():
    base = bytearray(hand_psd())
    lm_at, li_at, count_at = 34, 38, 42  # the layer and mask size, the layer info size, the layer count
    assert struct.unpack_from(">h", base, count_at)[0] == 1

    def run():
        data = bytearray(base)
        struct.pack_into(">h", data, count_at, 32767)
        with pytest.raises(psd.PsdError):
            psd.read(bytes(data))
        data = bytearray(base)
        struct.pack_into(">I", data, lm_at, 0xFFFFFFFF)
        with pytest.raises(psd.PsdError):
            psd.read(bytes(data))
        data = bytearray(base)
        struct.pack_into(">I", data, li_at, 0xFFFFFFF0)
        with pytest.raises(psd.PsdError):
            psd.read(bytes(data))
        data = bytearray(base)
        struct.pack_into(">I", data, 26, 0xFFFFFFFF)  # the colour mode data size
        with pytest.raises(psd.PsdError):
            psd.read(bytes(data))
        data = bytearray(base)
        struct.pack_into(">H", data, 12, 0)  # no channels
        with pytest.raises(psd.PsdError):
            psd.read(bytes(data))
    assert with_tracemalloc(run) < 2_000_000


def test_forged_sizes_in_a_file_on_disk_are_refused_before_anything_is_allocated(tmp_path):
    """The same forgeries read from a real file: a read of 4 GB would be allocated by the file object before it fails."""
    base = hand_psd()
    forged = []
    for at, fmt, val in ((26, ">I", 0xFFFFFFFF), (30, ">I", 0xFFFFFFFF), (34, ">I", 0xFFFFFFFF), (38, ">I", 0xFFFFFFF0),
                         (42, ">h", 32767)):
        data = bytearray(base)
        struct.pack_into(fmt, data, at, val)
        forged.append(bytes(data))
    # a layer record whose extra data, then a block, claims 4 GB
    raw = bytearray(base)
    raw[raw.index(b"8BIMnorm") + 12:raw.index(b"8BIMnorm") + 16] = struct.pack(">I", 0xFFFFFFFF)
    forged.append(bytes(raw))
    raw = bytearray(base)
    raw[raw.index(b"8BIMluni") + 8:raw.index(b"8BIMluni") + 12] = struct.pack(">I", 0xFFFFFFFE)
    forged.append(bytes(raw))

    def run():
        for i, data in enumerate(forged):
            path = tmp_path / f"f{i}.psd"
            path.write_bytes(data)
            try:
                touch(psd.read(path))
            except psd.PsdError:
                pass
    assert with_tracemalloc(run) < 2_000_000


def test_a_forged_rectangle_cannot_ask_for_a_big_plane():
    def attempt(comp, data, w=2**31 - 1, h=2**31 - 1, depth=8):
        src = psd._Source(data=data)
        c = Channel(0, w, h, depth, comp, psd.Payload(src, 0, len(data)))
        with pytest.raises(psd.PsdError):
            c.pixels()

    def run():
        attempt(psd.RAW, b"\0" * 100)
        attempt(psd.RLE, b"\0" * 100)
        attempt(psd.RLE, b"\0\x02" * 5000, 100000, 5000)           # counts fit, the rows can't be that long
        attempt(psd.ZIP, zlib.compress(b"\0" * 1_000_000))            # 1 MB of zeros claimed as 4 GB
        attempt(psd.ZIP_PREDICTED, zlib.compress(b"\0" * 1_000_000), 40000, 100000, 16)
        attempt(psd.ZIP, b"not zlib at all")
        attempt(psd.ZIP, zlib.compress(b"\0" * 1000), 40, 40)         # fewer bytes than it says
        attempt(psd.RLE, struct.pack(">H", 1) + b"\0", 3, 1)          # row byte count 1 holds no row of 3
        attempt(psd.RLE, struct.pack(">H", 60000) + b"\0", 3, 1)      # count past the data
    assert with_tracemalloc(run) < 3_000_000


def test_a_zip_plane_never_expands_past_its_known_size():
    bomb = zlib.compress(b"\0" * 20_000_000)  # about 20 KB
    src = psd._Source(data=bomb)

    def run():
        c = Channel(0, 100, 100, 8, psd.ZIP, psd.Payload(src, 0, len(bomb)))
        assert c.pixels().shape == (100, 100)  # takes its 10000 bytes and stops
    assert with_tracemalloc(run) < 1_000_000


def test_a_huge_layer_rectangle_in_a_real_file_is_only_a_problem_when_pixels_are_asked_for():
    raw = bytearray(hand_psd())
    at = raw.index(b"8BIMnorm") - 16 - 2 - 6  # the rectangle starts 24 bytes before the blend signature
    assert struct.unpack_from(">iiii", raw, at) == (0, 0, 2, 3)
    struct.pack_into(">iiii", raw, at, -2**31, -2**31, 2**31 - 1, 2**31 - 1)

    def run():
        doc = psd.read(bytes(raw))
        assert doc.layers[0].rect.width == 2**32 - 1
        with pytest.raises(psd.PsdError):
            doc.layers[0].channels[0].pixels()
    assert with_tracemalloc(run) < 2_000_000


def test_layers_off_the_canvas_or_with_negative_size_are_legal(tmp_path):
    rng = np.random.default_rng(1)
    doc = Document(10, 10, 8, psd.GRAYSCALE, 1, layers=(
        layer(rng, "off", (-30, -40, -20, -5), 8, psd.RLE, False, ids=(0,)),
        layer(rng, "far", (500, 600, 505, 603), 8, psd.ZIP, False, ids=(0,)),
        layer(rng, "negative", (5, 5, 1, 1), 8, psd.RLE, False, ids=(0,)),
        layer(rng, "empty", (7, 7, 7, 7), 8, psd.RLE, False, ids=(0,)),
        layer(rng, "edge", (-2**31, -2**31, -2**31 + 2, -2**31 + 3), 8, psd.RLE, False, ids=(0,))))
    back, _ = reread(doc, tmp_path)
    assert back == doc and back.layers[2].channels[0].pixels().shape == (0, 0)
    assert back.layers[0].channels[0].pixels().shape == (10, 35)


def test_names_keep_what_they_say(tmp_path):
    names = ["", "a", "naïve", "日本語", "😀 emoji", "x" * 300, "trailing space ", "tab\there", "\ud800 lone", "é" * 31,
             "é" * 32]
    doc = Document(4, 4, 8, psd.GRAYSCALE, 1, layers=tuple(Layer(n) for n in names))
    back, path = reread(doc, tmp_path)
    assert [lay.name for lay in back.layers] == names
    # a name of plain Latin-1 under 32 bytes needs no Unicode block; others have one, the record's own name is cut
    assert path.read_bytes().count(b"luni") == sum(1 for n in names if len(n.encode("latin-1", "replace")) > 31
                                                  or n.encode("latin-1", "replace").decode("latin-1") != n)
    renamed = replace(back.layers[2], name="naïve renamed")
    again, _ = reread(replace(back, layers=(renamed,)), tmp_path, "r.psd")
    assert again.layers[0].name == "naïve renamed"


def test_blocks_stay_in_order_with_what_was_taken_out_of_them(tmp_path):
    blocks = (Block(b"aaaa", b"1"), Block(b"luni", b"\0\0\0\2\0a\0b"), Block(b"bbbb", b"22"), Block(b"iOpa", b"\x50"),
              Block(b"cccc", b""), Block(b"lsct", struct.pack(">I", 1) + b"8BIMpass" + struct.pack(">I", 1)),
              Block(b"dddd", b"4444"), Block(b"eeee", b"x" * 3))
    lay = Layer("x", blocks=blocks)
    doc = Document(4, 4, 8, psd.GRAYSCALE, 1, layers=(lay,))
    back, path = reread(doc, tmp_path)
    got = back.layers[0]
    assert got.name == "ab" and got.fill_opacity == 0x50 and got.group == Group(1, b"pass", 1)
    assert [b.key for b in got.blocks] == [b"aaaa", b"bbbb", b"cccc", b"dddd", b"eeee"]
    assert got.blocks[0].data == b"1\0" and got.blocks[3].data == b"4444"
    raw = path.read_bytes()
    keys = [raw.index(k) for k in (b"aaaa", b"luni", b"bbbb", b"iOpa", b"cccc", b"lsct", b"dddd")]
    assert keys == sorted(keys)  # where luni, iOpa and lsct stood is where they are written
    again, path2 = reread(back, tmp_path, "b.psd")
    assert again == back
    raw2 = path2.read_bytes()  # and a document that was read puts them back where they stood, not at the end
    keys = [raw2.index(k) for k in (b"aaaa", b"luni", b"bbbb", b"iOpa", b"cccc", b"lsct", b"dddd")]
    assert keys == sorted(keys)


def test_the_other_divider_key_is_kept(tmp_path):
    data = struct.pack(">I", 2) + b"8BIMmul " + struct.pack(">I", 0)
    lay = Layer("x", blocks=(Block(b"lsdk", data),))
    back, _ = reread(Document(4, 4, 8, psd.GRAYSCALE, 1, layers=(lay,)), tmp_path)
    assert back.layers[0].group == Group(2, b"mul ", 0, b"lsdk") and back.layers[0].blocks == ()
    _, path2 = reread(back, tmp_path, "b.psd")
    assert b"lsdk" + struct.pack(">I", 16) + data in path2.read_bytes() and b"lsct" not in path2.read_bytes()


@pytest.mark.parametrize("version", [1, 2])
def test_the_layer_info_is_padded_to_a_multiple_of_four(version, tmp_path):
    for w in (1, 2, 3, 5):
        c = Channel(0, w, 3, 8).with_pixels(np.zeros((3, w), np.uint8), psd.RAW)
        doc = Document(w, 3, 8, psd.GRAYSCALE, 1, version, layers=(Layer("odd", Rect(0, 0, 3, w), (c,)),))
        _, path = reread(doc, tmp_path)
        raw = path.read_bytes()
        at = 26 + 4 + 4  # header, colour mode size, resources size
        at += 8 if version == 2 else 4  # the layer and mask size
        (n,) = struct.unpack_from(">Q" if version == 2 else ">I", raw, at)
        assert n > 0 and n % 4 == 0, (w, n)


def test_the_real_mask_and_mask_parameters_round_trip(tmp_path):
    for masks in (LayerMasks(Mask(Rect(0, 0, 2, 2), 255, 0), None, b"\0\0"),
                  LayerMasks(Mask(Rect(0, 0, 2, 2), 0, 16, vector_density=7, vector_feather=0.5)),
                  LayerMasks(Mask(Rect(0, 0, 2, 2), 0, 16, 1, 2.0, 3, 4.0), Mask(Rect(1, 1, 3, 3), 255, 2), b"\1\2"),
                  LayerMasks(Mask(Rect(-5, -5, 0, 0)), Mask(Rect(0, 0, 0, 0)))):
        lay = Layer("m", Rect(0, 0, 0, 0), masks=masks)
        back, _ = reread(Document(4, 4, 8, psd.GRAYSCALE, 1, layers=(lay,)), tmp_path)
        assert back.layers[0].masks == masks
    # parameters set on a mask whose flags say none: the flag is raised so they are kept
    m = Mask(Rect(0, 0, 1, 1), 0, 0, density=5)
    back, _ = reread(Document(4, 4, 8, psd.GRAYSCALE, 1, layers=(Layer("m", masks=LayerMasks(m)),)), tmp_path)
    assert back.layers[0].masks.user == replace(m, flags=16)


def test_the_documents_own_data_round_trips(tmp_path):
    doc = Document(4, 4, 8, psd.INDEXED, 1, 1, (), bytes(range(256)) * 3, b"global\0\0",
                   (Block(b"Anno", b"zz"),), None, (), False, b"\0\0")
    back, _ = reread(doc, tmp_path)
    assert back == doc and back.color_mode_data == bytes(range(256)) * 3


def test_a_negative_layer_count_survives_a_round_trip(tmp_path):
    doc = psd.read(hand_psd(negative=True))
    back, _ = reread(doc, tmp_path)
    assert back.merged_transparency and back == doc
