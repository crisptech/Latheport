import json
import shutil
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from latheport.assurance import Report
from latheport.detect import detect
from latheport.errors import ConversionError
from latheport.pipeline import convert

from . import meshkit

CAD_FILES = Path(__file__).parent / "data" / "cad"  # written by hand (see truth.json for what each holds)
TRUTH = json.loads((CAD_FILES / "truth.json").read_text(encoding="utf-8"))


@pytest.fixture
def glb(tmp_path):
    """Two parts, one textured, so formats that keep parts/materials can be checked."""
    import io

    import meshport
    scene = meshkit.two_parts(2)
    box = scene.roots[0]
    box.mesh.uvs = [np.random.default_rng(1).random((len(box.mesh.corners), 2))]
    picture = io.BytesIO()
    Image.new("RGB", (32, 32), "orange").save(picture, "PNG")
    box.materials = [meshport.Material("crate", base_color_texture=meshport.Image("crate.png", picture.getvalue()))]
    path = tmp_path / "model.glb"
    meshport.save(scene, path)
    return path


@pytest.fixture
def cad(tmp_path):
    """The hand-written CAD files, copied where conversions may write beside them."""
    out = tmp_path / "cad"
    shutil.copytree(CAD_FILES, out)
    return out


# ---- meshes (meshport)

@pytest.mark.parametrize("fmt,parts", [("stl", 1), ("ply", 1), ("off", 1), ("dae", 2),
                                       ("gltf", 2), ("3mf", 2), ("obj", 2)])
def test_mesh_formats(glb, fmt, parts):
    out = convert(glb, fmt)
    assert meshkit.stats(out) == (parts, 332)


def _tallest_axis(path, fmt=None):
    lo, hi = meshkit.bounds(path, fmt)
    return int(np.argmax(hi - lo))


def _stl_extent(path):
    """The extent of a binary STL's corners as written (millimetres, Z up), read without meshport."""
    data = Path(path).read_bytes()
    rows = np.frombuffer(data, np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]), offset=84)
    v = rows["v"].reshape(-1, 3)
    return v.max(0) - v.min(0)


def test_printing_formats_are_z_up(tmp_path):
    import meshport
    tower = tmp_path / "tower.glb"
    meshport.save(meshport.Scene([meshkit.node(meshkit.box((1, 5, 2), "t"))]), tower)  # tall in Y, deeper in Z
    stl = convert(tower, "stl", out_dir=tmp_path / "stl")
    # stands upright in a slicer, in millimetres: front (+Z) became -Y, not mirrored
    np.testing.assert_allclose(_stl_extent(stl), [1000, 2000, 5000], atol=1e-3)
    assert _tallest_axis(convert(stl, "3mf", out_dir=tmp_path / "3mf")) == 1  # Z-up to Z-up: read back Y up
    assert _tallest_axis(convert(stl, "glb", out_dir=tmp_path / "back")) == 1  # and back to Y-up
    fbx = convert(tower, "fbx", out_dir=tmp_path / "fbx")
    np.testing.assert_allclose(_stl_extent(convert(fbx, "stl", out_dir=tmp_path / "fbx_stl")), [1000, 2000, 5000], atol=1e-2)


def test_stl_and_3mf_are_millimetres_and_unitless_formats_keep_their_numbers(tmp_path):
    """A 20 mm cube: 0.02 m in GLB, glTF and COLLADA (their unit is the metre), and 20 in OBJ, PLY and OFF,
    which name no unit (as 3D-printing programs read them), and 20 mm again when they come back to STL."""
    import meshport
    cube = tmp_path / "cube.glb"
    meshport.save(meshport.Scene([meshkit.node(meshkit.box((0.02, 0.02, 0.02), "cube"))]), cube)
    stl = convert(cube, "stl", out_dir=tmp_path / "stl")
    np.testing.assert_allclose(_stl_extent(stl), [20, 20, 20], atol=1e-4)
    for fmt in ("glb", "gltf", "dae"):
        lo, hi = meshkit.bounds(convert(stl, fmt, out_dir=tmp_path / fmt))
        np.testing.assert_allclose(hi - lo, 0.02, atol=1e-7, err_msg=fmt)
    for fmt in ("obj", "ply", "off"):
        made = convert(stl, fmt, out_dir=tmp_path / fmt)
        lo, hi = meshkit.bounds(made)  # meshport reads these numbers as metres
        np.testing.assert_allclose(hi - lo, 20, atol=1e-4, err_msg=fmt)
        back = convert(made if made.is_file() else next(made.glob("*.obj")), "stl", out_dir=tmp_path / f"{fmt}-stl")
        np.testing.assert_allclose(_stl_extent(back), [20, 20, 20], atol=1e-4, err_msg=fmt)
    # between a format without a unit and one with, the numbers are taken as metres (meshport's reading)
    lo, hi = meshkit.bounds(convert(convert(stl, "ply", out_dir=tmp_path / "p2"), "glb", out_dir=tmp_path / "p2g"))
    np.testing.assert_allclose(hi - lo, 20, atol=1e-4)


def test_obj_with_texture_is_a_folder(glb):
    out = convert(glb, "obj")
    assert out.is_dir() and {p.suffix for p in out.iterdir()} >= {".obj", ".mtl", ".png"}


def test_gltf_is_self_contained(glb, tmp_path):
    out = convert(glb, "gltf", out_dir=tmp_path / "g")
    assert [p.name for p in (tmp_path / "g").iterdir()] == ["model.gltf"]
    assert "data:application/octet-stream;base64" in out.read_text()


def test_empty_model_is_an_error(tmp_path):
    empty = tmp_path / "empty.obj"
    empty.write_text("# nothing\n")
    with pytest.raises(ConversionError):
        convert(empty, "stl")


def test_point_cloud_goes_only_where_points_fit(tmp_path):
    cloud = tmp_path / "cloud.ply"
    rows = "\n".join(f"{x} {y} {z}" for x, y, z in np.random.default_rng(2).random((50, 3)))
    cloud.write_text(f"ply\nformat ascii 1.0\nelement vertex 50\nproperty float x\nproperty float y\n"
                     f"property float z\nend_header\n{rows}\n", encoding="ascii")
    assert meshkit.read(convert(cloud, "off", out_dir=tmp_path / "off")).roots  # OFF holds points
    with pytest.raises(ConversionError, match="cloud of points: only PLY and OFF"):
        convert(cloud, "stl", out_dir=tmp_path / "stl")


def test_dae_and_3mf_through_the_app_keep_parts_names_and_colours(tmp_path):
    import meshport
    scene = meshport.Scene([meshkit.node(meshkit.box(name="crate"), colour=(0.8, 0.1, 0.1, 1)),
                            meshkit.node(meshkit.icosphere(1, name="ball"), (4, 0, 0), colour=(0.1, 0.2, 0.8, 1))])
    src = tmp_path / "two.glb"
    meshport.save(scene, src)
    for fmt in ("dae", "3mf"):
        report = Report()
        out = convert(src, fmt, out_dir=tmp_path / fmt, report=report)
        back = meshkit.read(out)
        nodes = [n for n, _ in back.walk() if n.mesh is not None]
        assert sorted(n.name for n in nodes) == ["ball", "crate"], fmt
        colours = {n.name: n.materials[0].base_color[:3] for n in nodes}  # (3MF keeps 8-bit sRGB)
        np.testing.assert_allclose(colours["crate"], (0.8, 0.1, 0.1), atol=0.005, err_msg=fmt)
        np.testing.assert_allclose(colours["ball"], (0.1, 0.2, 0.8), atol=0.005, err_msg=fmt)
        assert report.warnings == [] and "meshport" in report.steps[0]["tool"], fmt
        again = convert(out, "glb", out_dir=tmp_path / f"{fmt}-glb")  # and read back by the app
        assert meshkit.stats(again) == (2, 92), fmt
    # the control: STL has no place for either
    assert meshkit.stats(convert(src, "stl", out_dir=tmp_path / "stl")) == (1, 92)


def test_mirrored_parts_face_out_when_merged(tmp_path):
    import meshport
    left = meshkit.node(meshkit.icosphere(1), (-3, 0, 0))
    right = meshkit.node(meshkit.icosphere(1), (3, 0, 0))
    right.matrix[0, 0] = -1  # a mirror image
    src = tmp_path / "pair.glb"
    meshport.save(meshport.Scene([left, right]), src)
    assert np.linalg.det(meshkit.read(src).roots[1].matrix[:3, :3]) < 0  # the control: one is mirrored in the file
    both = meshkit.volume(src)  # (each placed part turned out: two balls)
    assert both > 7
    for fmt in ("stl", "ply", "off", "3mf"):  # merged into one mesh (3MF keeps both): no ball turned inside out
        assert meshkit.volume(convert(src, fmt, out_dir=tmp_path / fmt)) == pytest.approx(both, rel=1e-5), fmt


# ---- CAD (meshport / ezdxf)

@pytest.mark.parametrize("name", ["fixture.step", "block.iges", "block.brep"])
def test_cad_to_watertight_stl(cad, tmp_path, name):
    report = Report()
    out = convert(cad / name, "stl", out_dir=tmp_path, report=report)
    assert meshkit.open_edges(out) == 0
    assert meshkit.volume(out) * 1e9 == pytest.approx(TRUTH[name]["volume_mm3"], rel=1e-3)  # millimetres
    assert report.steps[0]["tool"].startswith("meshport") and len(report.steps) == 1
    assert not any("watertight" in n for n in report.notes)


@pytest.mark.parametrize("fmt", ["glb", "3mf", "gltf", "dae"])
def test_step_assembly_keeps_parts_names_colours_and_places(cad, tmp_path, fmt):
    """A base plate with two pins on it, each product named and coloured: straight to formats that hold
    parts, the three uses come out as three named parts in their places, in their colours."""
    out = convert(cad / "fixture.step", fmt, out_dir=tmp_path)
    scene = meshkit.read(out)
    nodes = [(n, w) for n, w in scene.walk() if n.mesh is not None]
    assert sorted(n.name for n, _ in nodes) == ["base", "pin", "pin"]
    for n, _ in nodes:  # (3MF keeps 8-bit sRGB)
        want = (0.8, 0.1, 0.1) if n.name == "base" else (0.1, 0.2, 0.8)
        np.testing.assert_allclose(n.materials[0].base_color[:3], want, atol=0.005, err_msg=n.name)
    pins = sorted(float(np.mean(_x_span(n, w))) for n, w in nodes if n.name == "pin")  # 10 and 30 mm along X
    np.testing.assert_allclose(pins, [0.010, 0.030], atol=1e-6)
    assert meshkit.volume(out) * 1e9 == pytest.approx(TRUTH["fixture.step"]["volume_mm3"], rel=1e-3)


def _x_span(node, world):
    x = node.mesh.positions @ world[0, :3] + world[0, 3]
    return x.min(), x.max()


def test_cad_to_stl_says_what_it_leaves_out(cad, tmp_path):
    report = Report()
    convert(cad / "fixture.step", "stl", out_dir=tmp_path, report=report)
    assert any("merged into one, without their names" in n for n in report.notes)
    assert any("colors and textures are left out" in n for n in report.notes)
    report = Report()  # the control: GLB keeps both
    convert(cad / "fixture.step", "glb", out_dir=tmp_path / "glb", report=report)
    assert not any("merged" in n or "colors" in n for n in report.notes)


def test_iges_through_the_app_keeps_its_name_and_colour(cad, tmp_path):
    report = Report()
    out = convert(cad / "block.iges", "glb", out_dir=tmp_path, report=report)
    (node,) = [n for n, _ in meshkit.read(out).walk() if n.mesh is not None]
    assert node.name == "BLOCK" and tuple(round(c, 3) for c in node.materials[0].base_color[:3]) == (1.0, 0.0, 0.0)
    assert report.route == "IGES → GLB" and report.warnings == []
    assert meshkit.open_edges(out) == 0
    igs = tmp_path / "block.igs"  # a file named .igs is read as what it is
    shutil.copyfile(cad / "block.iges", igs)
    assert meshkit.stats(convert(igs, "stl", out_dir=tmp_path / "igs")) == (1, 12)


def test_an_open_cad_result_is_reported(cad, tmp_path):
    """A model with a hole (a box without its lid) converts, and the notes say so; a closed one doesn't."""
    report = Report()
    out = convert(cad / "open.iges", "stl", out_dir=tmp_path, report=report)
    assert meshkit.open_edges(out) == 4
    assert "Not watertight: 4 edges are left open, where the file's faces don't meet" in report.notes
    report = Report()  # the control
    convert(cad / "block.iges", "stl", out_dir=tmp_path / "closed", report=report)
    assert not any("watertight" in n for n in report.notes)


def test_cad_detail_sets_how_fine_the_mesh_is(cad, tmp_path):
    counts = [meshkit.stats(convert(cad / "fixture.step", "stl", out_dir=tmp_path / d, options={"detail": d}))[1]
              for d in ("coarse", "normal", "fine")]
    assert counts[0] < counts[1] < counts[2]


def test_broken_cad_file_is_refused_in_plain_words(cad, tmp_path):
    whole = (cad / "fixture.step").read_bytes()
    cut = tmp_path / "cut.step"
    cut.write_bytes(whole[:len(whole) // 2])  # stops in the middle of its data
    with pytest.raises(ConversionError) as e:
        convert(cut, "stl", out_dir=tmp_path / "cut")
    assert "Traceback" not in str(e.value) and str(e.value)


def test_cad_preview_loads_the_part_directly(cad, monkeypatch):
    """The 3D view reads STEP, IGES and BREP itself (no conversion first) and gives sizes in millimetres."""
    from latheport import pipeline, viewer

    def no_conversion(*a, **k):
        raise AssertionError("the preview converted the file first")
    monkeypatch.setattr(pipeline, "convert", no_conversion)
    model = viewer.flatten(viewer.load_scene(cad / "fixture.step", "step"), "step")
    assert model.parts == 3 and model.units == "mm"
    assert model.stats().endswith("40 × 15 × 30 mm")  # 40 x 30 x 5 plate, pins up to 15 mm (Y up)
    for name, fmt in (("block.iges", "iges"), ("block.brep", "brep")):
        assert viewer.flatten(viewer.load_scene(cad / name, fmt), fmt).stats().endswith("40 × 5 × 30 mm")


def test_preview_and_conversion_of_one_part_run_together(cad, tmp_path):
    """The window's preview and a conversion of the same part on two threads at once: both finish, with
    the same mesh each would make alone."""
    from latheport import viewer
    alone_view = viewer.flatten(viewer.load_scene(cad / "fixture.step", "step"), "step")
    alone = (tmp_path / "alone.stl")
    shutil.copyfile(convert(cad / "fixture.step", "stl", out_dir=tmp_path / "a"), alone)
    got, errors = {}, []

    def view():
        try:
            for _ in range(3):
                got["view"] = viewer.flatten(viewer.load_scene(cad / "fixture.step", "step"), "step")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def conv():
        try:
            for i in range(3):
                got["stl"] = convert(cad / "fixture.step", "stl", out_dir=tmp_path / f"b{i}")
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=view), threading.Thread(target=conv)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not errors and not any(t.is_alive() for t in threads)
    assert got["stl"].read_bytes() == alone.read_bytes()
    assert np.array_equal(got["view"].vertices, alone_view.vertices)
    # the control: another mesh of the part (coarser) is told apart by the same comparison
    coarse = convert(cad / "fixture.step", "stl", out_dir=tmp_path / "c", options={"detail": "coarse"})
    assert coarse.read_bytes() != alone.read_bytes()


def test_dxf_renders(tmp_path):
    import ezdxf
    doc = ezdxf.new()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True)
    msp.add_circle((50, 30), 20, dxfattribs={"color": 1})
    dxf = tmp_path / "plan.dxf"
    doc.saveas(dxf)
    assert "<svg" in convert(dxf, "svg").read_text()
    assert convert(dxf, "pdf").read_bytes().startswith(b"%PDF")
    with Image.open(convert(dxf, "png")).convert("RGB") as img:
        colors = {c for _, c in img.getcolors(1 << 20)}
        assert (255, 255, 255) in colors and any(r > 200 and g < 80 for r, g, b in colors)  # white bg, red circle


# ---- DICOM (pydicom)

def _sample(name, tmp_path):
    from pydicom.data import get_testdata_file
    src = get_testdata_file(name)
    if not src:
        pytest.skip(f"{name} not bundled with pydicom")
    dst = tmp_path / name
    shutil.copy(src, dst)
    return dst


@pytest.mark.parametrize("name", ["CT_small.dcm", "MR_small.dcm", "US1_J2KR.dcm", "SC_rgb_rle.dcm",
                                  "MR_small_jpeg_ls_lossless.dcm"])
def test_dicom_to_png(tmp_path, name):
    with Image.open(convert(_sample(name, tmp_path), "png")) as img:
        lo, hi = img.convert("L").getextrema()
        assert hi - lo > 100  # actually windowed into a visible range


def test_dicom_multiframe(tmp_path):
    src = _sample("emri_small.dcm", tmp_path)
    folder = convert(src, "png")
    assert folder.is_dir() and len(list(folder.iterdir())) == 10
    with Image.open(convert(src, "gif")) as gif:
        assert gif.n_frames == 10


def test_dicom_detect_without_extension_and_metadata(tmp_path):
    src = _sample("CT_small.dcm", tmp_path)
    bare = tmp_path / "IM0001"
    shutil.copy(src, bare)
    assert detect(bare) == "dcm"
    meta = json.loads(convert(src, "json").read_text(encoding="utf-8"))
    assert meta["Modality"] == "CT" and "PixelData" not in meta


def test_dicom_unsupported_compression_is_clear(tmp_path):
    with pytest.raises(ConversionError, match="can't decode"):
        convert(_sample("JPEG-LL.dcm", tmp_path), "png")


# ---- FBX (meshport, built in)

def test_fbx_roundtrip_keeps_parts_and_texture(glb, tmp_path):
    fbx = convert(glb, "fbx")
    assert fbx.read_bytes().startswith(b"Kaydara FBX Binary")
    back = convert(fbx, "glb", out_dir=tmp_path / "back")
    assert meshkit.stats(back) == (2, 332)
    assert any(m.base_color_texture is not None and m.base_color_texture.data
               for n, _ in meshkit.read(back).walk() for m in n.materials)


@pytest.mark.parametrize("fmt", ["3mf", "stl", "obj"])
def test_fbx_converts_straight_to_mesh_formats(glb, tmp_path, fmt):
    fbx = convert(glb, "fbx", out_dir=tmp_path / "fbx")
    assert meshkit.stats(convert(fbx, fmt, out_dir=tmp_path / fmt))[1] == 332


def test_stl_to_fbx(glb, tmp_path):
    stl = convert(glb, "stl", out_dir=tmp_path / "stl")
    fbx = convert(stl, "fbx", out_dir=tmp_path / "fbx")
    assert meshkit.stats(convert(fbx, "glb", out_dir=tmp_path / "glb"))[1] == 332


def test_fbx_without_geometry_is_a_clear_error(tmp_path):
    import meshport
    from meshport.fbxtree import write_binary
    records = meshport.fbx._Writer(meshport.Scene()).records()  # header, settings, no objects
    (tmp_path / "anim.fbx").write_bytes(write_binary(records))
    with pytest.raises(ConversionError, match="No 3D geometry"):
        convert(tmp_path / "anim.fbx", "glb")


# ---- USD, Alembic and .blend: built in (meshport), no Blender

@pytest.mark.parametrize("fmt", ["usdz", "abc"])
def test_usd_and_alembic_round_trips(glb, tmp_path, fmt):
    out = convert(glb, fmt)
    back = convert(out, "glb", out_dir=tmp_path / fmt)
    assert meshkit.stats(back) == (2, 332)  # both parts, every triangle


def test_usd_textures_travel_alongside_or_inside(glb):
    import zipfile
    usd = convert(glb, "usd")
    assert usd.is_dir() and (usd / "model.usd").exists() and any((usd / "textures").iterdir())
    with zipfile.ZipFile(convert(glb, "usdz")) as z:  # a .usdz holds its textures
        names = z.namelist()
    assert names[0].endswith(".usdc") and any(n.startswith("textures/") for n in names)


def test_blend_files_convert(tmp_path):
    blend = tmp_path / "scene.blend"
    shutil.copyfile(Path(__file__).parent / "data" / "sample.blend", blend)
    assert meshkit.stats(convert(blend, "3mf"))[0] >= 4  # parts kept
    assert convert(blend, "usdz").stat().st_size > 1000


def test_no_3d_or_cad_format_needs_an_engine():
    from latheport import registry
    for src in ("blend", "usd", "usdz", "abc", "fbx", "3ds", "stl", "obj", "ply", "off", "glb", "gltf", "3mf", "dae",
                "step", "iges", "brep"):
        for dst, route in registry.targets(src).items():
            if registry.category(dst) in ("3D model", "CAD"):
                assert not any(e.engine for e in route.edges), (src, dst)
                assert len(route.edges) == 1, (src, dst)  # straight there: meshport reads and writes them all


@pytest.mark.parametrize("fmt", ["ply", "stl", "3mf", "obj", "off", "dae"])
def test_rigged_models_convert_bent_where_their_skeleton_holds_them(tmp_path, fmt):
    """A skinned mesh's own node plays no part in where it shows (glTF ignores it): converting to
    a format without skeletons must give the mesh where its bone puts it (3 up, here), not where
    its node is (5 along x), with its blend shape at its weight (a lift of 1)."""
    import meshport
    from meshport import Morph, Node, Scene, Skin
    mesh = meshkit.box((1, 1, 1))
    mesh.targets, mesh.target_weights = [Morph("Lift", np.tile([0, 1.0, 0], (len(mesh.positions), 1)))], np.array([1.0])
    bone = Node("bone", np.eye(4))
    bone.matrix[:3, 3] = (0, 3, 0)
    body = Node("body", np.eye(4), mesh)
    body.matrix[:3, 3] = (5, 0, 0)
    body.skin = Skin([bone], np.eye(4)[None], np.zeros((len(mesh.positions), 1), int), np.ones((len(mesh.positions), 1)))
    src = tmp_path / "rigged.glb"
    meshport.save(Scene([bone, body]), src)
    lo, hi = meshkit.bounds(convert(src, fmt, out_dir=tmp_path / fmt))  # (read back in metres, Y up)
    assert np.allclose(lo, (-0.5, 3.5, -0.5), atol=1e-4) and np.allclose(hi, (0.5, 4.5, 0.5), atol=1e-4)
