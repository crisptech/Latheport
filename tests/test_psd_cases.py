"""The PSD test set for the photo editor (benchmarks/photo/psd_cases.py): every file opens in Pillow with the right
size and layer count, a small reader checks each layer record from the bytes, the composite helper matches the
W3C spec's worked numbers, and three faults (wrong blend key, layer count off by one, multiply swapped for screen)
are each caught by the checks. Files are written once per session into a temp folder."""
import struct
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "photo"))
import psd_cases as pc

SCALAR = {  # per-channel W3C formulas written out again, one value at a time (cb backdrop, cs source)
    "norm": lambda cb, cs: cs,
    "mul ": lambda cb, cs: cb * cs,
    "scrn": lambda cb, cs: cb + cs - cb * cs,
    "dark": min,
    "lite": max,
    "diff": lambda cb, cs: abs(cb - cs),
    "smud": lambda cb, cs: cb + cs - 2 * cb * cs,
    "hLit": lambda cb, cs: cb * 2 * cs if cs <= 0.5 else (cb + (2 * cs - 1) - cb * (2 * cs - 1)),
    "over": lambda cb, cs: cs * 2 * cb if cb <= 0.5 else (cs + (2 * cb - 1) - cs * (2 * cb - 1)),
    "div ": lambda cb, cs: 0.0 if cb == 0 else 1.0 if cs == 1 else min(1.0, cb / (1 - cs)),
    "idiv": lambda cb, cs: 1.0 if cb == 1 else 0.0 if cs == 0 else 1 - min(1.0, (1 - cb) / cs),
    "lbrn": lambda cb, cs: min(1.0, max(0.0, cb + cs - 1)),
    "lddg": lambda cb, cs: min(1.0, cb + cs),
    "lLit": lambda cb, cs: min(1.0, max(0.0, cb + 2 * cs - 1)),
    "fdiv": lambda cb, cs: min(1.0, cb / cs),
}


# ---------------------------------------------------------------- a small reader, from the spec's layouts

def _u(data, pos, fmt):
    return struct.unpack_from(">" + fmt, data, pos)


def _descriptor(data, pos):
    """Descriptor structure: unicode name, class id, item count, items. Returns (top-level item keys, end)."""
    def string(p):
        (n,) = _u(data, p, "I")
        return p + 4 + 2 * n

    def ident(p):
        (n,) = _u(data, p, "I")
        n = n or 4
        return data[p + 4:p + 4 + n].decode("latin-1"), p + 4 + n

    def value(typ, p):
        if typ == b"Objc":
            return descriptor(p)[1]
        if typ == b"VlLs":
            (n,) = _u(data, p, "I")
            p += 4
            for _ in range(n):
                p = value(data[p:p + 4], p + 4)
            return p
        if typ in (b"doub",):
            return p + 8
        if typ == b"UntF":
            return p + 12
        if typ == b"TEXT":
            return string(p)
        if typ == b"enum":
            return ident(ident(p)[1])[1]
        if typ == b"long":
            return p + 4
        if typ == b"bool":
            return p + 1
        raise ValueError(f"descriptor type {typ!r}")

    def descriptor(p):
        p = string(p)
        p = ident(p)[1]
        (count,) = _u(data, p, "I")
        p += 4
        keys = []
        for _ in range(count):
            key, p = ident(p)
            keys.append(key)
            p = value(data[p:p + 4], p + 4)
        return keys, p

    return descriptor(pos)[0]


def read_psd(data):
    """Header, layer records (rect, blend key, opacity, name, tagged blocks, effects) and the merged image."""
    out = {"problems": []}
    if data[:4] != b"8BPS":
        raise ValueError("not a PSD")
    channels, height, width, depth, mode = _u(data, 12, "HIIHH")
    out.update(channels=channels, height=height, width=width, depth=depth, mode=mode)
    pos = 26
    pos += 4 + _u(data, pos, "I")[0]  # color mode data
    pos += 4 + _u(data, pos, "I")[0]  # image resources
    (section,) = _u(data, pos, "I")
    section_end = pos + 4 + section
    pos += 4 + 4  # section length, layer info length
    out["count_offset"] = pos
    (count,) = _u(data, pos, "h")
    out["count"] = count
    pos += 2
    layers = []
    for _ in range(abs(count)):
        top, left, bottom, right, nchan = _u(data, pos, "iiiiH")
        pos += 18 + 6 * nchan
        sig, key = data[pos:pos + 4], data[pos + 4:pos + 8]
        opacity = data[pos + 8]
        (extra_len,) = _u(data, pos + 12, "I")
        pos += 16
        end = pos + extra_len
        mask_len = _u(data, pos, "I")[0]
        pos += 4 + mask_len
        pos += 4 + _u(data, pos, "I")[0]  # blending ranges
        name_len = data[pos]
        name = data[pos + 1:pos + 1 + name_len].decode("latin-1")
        pos += (1 + name_len + 3) // 4 * 4
        blocks = {}
        while pos + 12 <= end:
            if data[pos:pos + 4] != b"8BIM":
                raise ValueError("bad tagged block")
            (length,) = _u(data, pos + 8, "I")
            blocks[data[pos + 4:pos + 8]] = data[pos + 12:pos + 12 + length]
            pos += 12 + length
        layers.append({"rect": (top, left, bottom, right), "sig": sig, "key": key, "opacity": opacity,
                       "name": name, "blocks": blocks, "effects": _effects(blocks)})
        pos = end
    out["layers"] = layers
    pos = section_end
    if _u(data, pos, "H")[0] != 0:
        raise ValueError("merged image not raw")
    planes = np.frombuffer(data, np.uint8, width * height * 3, pos + 2)
    out["merged"] = planes.reshape(3, height, width).transpose(1, 2, 0)
    return out


def _effects(blocks):
    if b"lrFX" in blocks:
        data = blocks[b"lrFX"]
        count = _u(data, 0, "HH")[1]
        pos, keys = 4, []
        for _ in range(count):
            keys.append(data[pos + 4:pos + 8])
            pos += 12 + _u(data, pos + 8, "I")[0]
        return {"lrFX": keys}
    if b"lfx2" in blocks:
        data = blocks[b"lfx2"]
        return {"lfx2": _descriptor(data, 8), "versions": _u(data, 0, "II")}
    return {}


def expected_layers(case):
    """(blend keys, opacities, fill value per layer) the file for this case must carry."""
    if case.kind == "style":
        return [b"norm", b"norm"], [255, 255]
    if case.key == "pass":
        return [b"norm", b"norm", b"norm", b"norm", b"norm", b"pass"], [255, 255, 255, 128, 255, 255]
    return [b"norm"] + [case.key.encode()] * 3, [255, 255, 128, 255]


def verify(data, case, path):
    """Problems found in one file: through Pillow, then from the bytes. Empty means every check passed."""
    problems = []
    keys, opacities = expected_layers(case)
    try:
        with Image.open(path) as image:
            if image.size != (pc.W, pc.H):
                problems.append(f"Pillow size {image.size}")
            if len(image.layers) != len(keys):
                problems.append(f"Pillow layers {len(image.layers)} != {len(keys)}")
    except (OSError, SyntaxError, ValueError, struct.error) as exc:
        problems.append(f"Pillow: {exc}")
    try:
        psd = read_psd(data)
    except (ValueError, struct.error, IndexError) as exc:
        return problems + [f"reader: {exc}"]
    if psd["count"] != len(keys):
        problems.append(f"layer count {psd['count']} != {len(keys)}")
        return problems
    if [layer["key"] for layer in psd["layers"]] != keys:
        problems.append("blend keys differ")
    if [layer["opacity"] for layer in psd["layers"]] != opacities:
        problems.append("opacities differ")
    if any(layer["sig"] != b"8BIM" for layer in psd["layers"]):
        problems.append("blend signature")
    if case.kind == "blend" and case.key != "pass" and psd["layers"][3]["blocks"].get(b"iOpa", b"\0")[:1] != b"\x80":
        problems.append("fill 50 % (iOpa) missing")
    if case.kind == "style":
        effects = psd["layers"][1]["effects"]
        if case.key in ("dsdw", "isdw", "oglw", "iglw", "bevl", "sofi"):
            if effects.get("lrFX") != [b"cmnS", case.key.encode()]:
                problems.append(f"effects {effects}")
        elif case.key not in effects.get("lfx2", []) or "masterFXSwitch" not in effects["lfx2"]:
            problems.append(f"effects {effects}")
    if case.key == "pass" and psd["layers"][5]["blocks"].get(b"lsct", b"")[:4] != struct.pack(">I", 1):
        problems.append("group divider missing")
    return problems


def oracle_problems(data, case):
    """Rows 0-41 of the merged image against the scalar formulas (blend files with a public formula only)."""
    psd = read_psd(data)
    bottom, top = pc._bottom_pixels() / 255, pc._top_pixels() / 255
    bad = 0
    for (r0, r1), alpha in zip(pc.BANDS[:2], (1.0, 0.5)):
        for y in range(r0, r1, 3):
            for x in range(0, pc.W, 5):
                for c in range(3):
                    cb, cs = bottom[y, x, c], top[y, x, c]
                    if case.key in ("div ", "idiv", "diff"):  # as Photoshop shows them: the layer's colour goes towards 0, 1 or 0
                        shown = SCALAR[case.key](cb, alpha * cs + (1 - alpha) * (case.key == "idiv"))
                    else:
                        shown = (1 - alpha) * cb + alpha * SCALAR[case.key](cb, cs)
                    want = round(shown * 255)
                    bad += abs(int(psd["merged"][y, x, c]) - want) > 1
    return bad


@pytest.fixture(scope="session")
def folder(tmp_path_factory):
    path = tmp_path_factory.mktemp("psd_cases")
    pc.write_all(path)
    return path


BY_FILE = {case.file: case for case in pc.CASES}


# ---------------------------------------------------------------- the set

def test_the_set_has_every_blend_key_and_ten_styles():
    assert [c.key for c in pc.CASES if c.kind == "blend"] == pc.KEYS
    assert len(pc.KEYS) == 28 and "pass" in pc.KEYS
    assert len([c for c in pc.CASES if c.kind == "style"]) == 10
    assert len({c.file for c in pc.CASES}) == len(pc.CASES) == 38


def test_the_case_counts():
    formula = [c for c in pc.CASES if c.status == "formula"]
    needs = [c for c in pc.CASES if c.status != "formula"]
    assert (len(formula), len(needs)) == (19, 19)
    assert all(c.kind == "blend" for c in formula)
    assert {c.key for c in pc.CASES if c.kind == "style"} <= {c.key for c in needs}
    assert {c.key for c in formula if "W3C" in c.source} == {
        "norm", "mul ", "scrn", "over", "dark", "lite", "div ", "idiv", "hLit", "diff", "smud", "hue ", "sat ",
        "colr", "lum "}


def test_the_markdown_table_is_the_modules_table():
    assert (Path(pc.__file__).with_name("psd_cases.md").read_text("utf-8") == pc.render_markdown())


@pytest.mark.parametrize("case", pc.CASES, ids=lambda c: c.file)
def test_every_file_opens_and_reads_back(folder, case):
    path = folder / case.file
    assert verify(path.read_bytes(), case, path) == []


@pytest.mark.parametrize("case", [c for c in pc.CASES if c.key in SCALAR], ids=lambda c: c.key.strip())
def test_merged_image_matches_the_scalar_formula(folder, case):
    assert oracle_problems((folder / case.file).read_bytes(), case) == 0


@pytest.mark.parametrize("case", [c for c in pc.CASES if c.status != "formula"],
                         ids=lambda c: c.file)
def test_cases_needing_photoshop_are_flat_grey(folder, case):
    merged = read_psd((folder / case.file).read_bytes())["merged"]
    assert (merged == pc.GREY).all()


def test_fill_rows_are_grey_where_no_document_defines_fill(folder):
    for case in pc.CASES:
        if case.kind == "blend" and case.status == "formula":
            merged = read_psd((folder / case.file).read_bytes())["merged"]
            assert (merged[42:] == pc.GREY).all(), case.file


def test_non_separable_modes_keep_the_luminosity_they_define(folder):
    # W3C 10.2: color keeps Lum(backdrop), luminosity takes Lum(source); at full opacity (rows 0-20)
    bottom, top = pc._bottom_pixels() / 255, pc._top_pixels() / 255
    lum = lambda a: 0.3 * a[..., 0] + 0.59 * a[..., 1] + 0.11 * a[..., 2]
    for file, want in (("blend_colr.psd", lum(bottom)), ("blend_lum.psd", lum(top))):
        merged = read_psd((folder / file).read_bytes())["merged"][:21] / 255
        assert np.abs(lum(merged) - want[:21]).max() < 0.01, file


# ---------------------------------------------------------------- the composite helper against the W3C worked numbers

def _example(cs, a_s, cb, ab):
    co, ao, full = pc.composite("norm", [cb], [ab], [cs], [a_s])
    return co[0], float(ao[0]), full[0]


def test_w3c_worked_examples():
    # Compositing and Blending Level 1, section 5.1.1 examples
    co, ao, _ = _example((1, 0, 0), 1, (0, 0, 0), 0)
    assert np.allclose(co, (1, 0, 0)) and ao == 1
    co, ao, _ = _example((0, 0, 1), 1, (1, 0, 0), 1)
    assert np.allclose(co, (0, 0, 1)) and ao == 1
    co, ao, _ = _example((0, 0, 1), 0.5, (1, 0, 0), 1)
    assert np.allclose(co, (0.5, 0, 0.5)) and ao == 1
    co, ao, full = _example((0, 0, 1), 0.5, (1, 0, 0), 0.5)
    assert np.allclose(co, (0.25, 0, 0.5)) and ao == 0.75
    assert np.allclose(full, (0.33, 0, 0.66), atol=0.01)  # the spec rounds to two places


def test_blend_functions_agree_with_the_scalar_formulas_everywhere():
    grid = np.linspace(0.02, 0.98, 7)
    cb = np.stack(np.meshgrid(grid, grid, grid, indexing="ij"), -1).reshape(-1, 3)
    cs = cb[::-1].copy()
    for key, fn in SCALAR.items():
        got = pc.BLEND_FUNCS[key](cb, cs)
        want = np.array([[fn(float(b), float(s)) for b, s in zip(rb, rs)] for rb, rs in zip(cb, cs)])
        assert np.allclose(got, want, atol=1e-9), key


# ---------------------------------------------------------------- controls: each fault must be caught

def test_control_a_wrong_blend_key_is_caught(folder):
    case = BY_FILE["blend_mul.psd"]
    path = folder / case.file
    good = path.read_bytes()
    bad = good.replace(b"8BIMmul ", b"8BIMscrn", 1)
    assert bad != good
    assert verify(good, case, path) == []
    problems = verify(bad, case, path)
    assert "blend keys differ" in problems


def test_control_b_layer_count_off_by_one_is_caught(folder):
    case = BY_FILE["blend_mul.psd"]
    path = folder / case.file
    good = path.read_bytes()
    offset = read_psd(good)["count_offset"]
    bad = good[:offset] + struct.pack(">h", 3) + good[offset + 2:]
    problems = verify(bad, case, path)
    assert any(p.startswith("layer count 3") for p in problems)
    # and through Pillow, which reads the bytes itself
    bad_path = folder / "count_off.psd"
    bad_path.write_bytes(bad)
    assert any(p.startswith(("Pillow layers 3", "Pillow:")) for p in verify(bad, case, bad_path))


def test_control_c_multiply_swapped_for_screen_is_caught(folder, tmp_path):
    case = BY_FILE["blend_mul.psd"]
    assert oracle_problems((folder / case.file).read_bytes(), case) == 0
    swapped = dict(pc.BLEND_FUNCS)
    swapped["mul "] = pc.BLEND_FUNCS["scrn"]
    bad = pc.blend_psd("mul ", swapped)
    assert oracle_problems(bad, case) > 100
    # the swap is also visible in the helper itself
    assert not np.allclose(pc.composite("mul ", [0.5] * 3, [1.0], [0.5] * 3, [1.0], swapped)[2], 0.25)
    assert np.allclose(pc.composite("mul ", [0.5] * 3, [1.0], [0.5] * 3, [1.0])[2], 0.25)
