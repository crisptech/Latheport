"""3D models, all read and written by meshport (pure Python, built in): STL, OBJ, PLY, OFF, glTF, 3MF,
COLLADA, FBX, 3DS, USD and Alembic, and .blend files read. Every format goes straight to every other.

meshport's scenes are in metres with Y up; it turns STL and 3MF (millimetres, Z up) and every other
format's own units and axes itself, so nothing is turned here. One thing is Latheport's own: OBJ, PLY
and OFF name no unit, and their numbers stay the numbers of the STL or 3MF (or CAD part, in millimetres)
they are made from or made into, as 3D-printing programs read them (see units())."""

from pathlib import Path

import numpy as np

from ..errors import ConversionError
from ..registry import converter, take

MESH = {"stl", "obj", "ply", "off", "glb", "gltf", "3mf", "dae"}
MESHPORT = {"fbx", "3ds", "usdz", "abc"}
READS = MESH | MESHPORT | {"usd", "blend"}  # .blend is read only
# these may be folders (OBJ's .mtl and textures, USD's textures folder, COLLADA's and 3DS's textures beside
# them), so they can only be the last step; the rest are one file each
FOLDERS = {"obj", "usd", "dae", "3ds"}
WRITES = (MESH | MESHPORT) - FOLDERS
HOLD_RIGS = {"glb", "gltf", "fbx", "usd", "usdz", "abc"}  # the others get every mesh bent where it stands
POINTS = {"ply", "off"}  # the formats that hold a cloud of points
MILLIMETRES = {"stl", "3mf", "step", "iges", "brep"}
UNITLESS = {"obj", "ply", "off"}


def units(scene, src_fmt: str, dst_fmt: str):
    """The scene, its numbers kept between a format without a unit and a millimetre one: a 20 mm STL makes
    an OBJ, PLY or OFF of 20 (not meshport's 0.02 metres), and an OBJ, PLY or OFF of 20 makes a 20 mm STL.
    Everything else keeps its size in real units (a 20 mm part is 0.02 m in GLB)."""
    if src_fmt in MILLIMETRES and dst_fmt in UNITLESS:
        k = 1000.0
    elif src_fmt in UNITLESS and dst_fmt in MILLIMETRES:
        k = 0.001
    else:
        return scene
    scale = np.diag([k, k, k, 1.0])
    for root in scene.roots:  # (these formats have no animation that a root's new matrix would undo)
        root.matrix = scale @ root.matrix
    return scene


def load(src: Path, src_fmt: str, dst_fmt: str):
    """The scene in src (what the check read already, when it did), bent where its skeletons and blend
    shapes hold it when dst_fmt has no place for them."""
    import meshport
    flat = dst_fmt not in HOLD_RIGS
    try:
        scene = (flat and take(src, src_fmt, "bent scene")) or take(src, src_fmt, "scene") or meshport.load(src, src_fmt)
    except meshport.MeshportError as e:
        raise ConversionError(str(e)) from None
    return scene.deformed() if flat else scene


def save(scene, dst: Path, dst_fmt: str) -> Path:
    """Write scene as dst_fmt; a format that writes files beside its own (textures, .mtl) gives a folder."""
    import meshport
    meshes = [n.mesh for n, _ in scene.walk() if n.mesh is not None]
    if not meshes:
        raise ConversionError("No 3D geometry found in this file")
    if dst_fmt not in POINTS and not any(len(m.face_sizes) for m in meshes):
        raise ConversionError("This file is a cloud of points: only PLY and OFF can hold it")
    if dst_fmt not in HOLD_RIGS:
        scene = scene.deformed()
    try:
        if dst_fmt in FOLDERS:
            return _side_files_aware(lambda p: meshport.save(scene, p, dst_fmt), dst)
        meshport.save(scene, dst, dst_fmt)
    except meshport.MeshportError as e:
        raise ConversionError(str(e)) from None
    return dst


def _side_files_aware(export, dst: Path) -> Path:
    """Run export(path) in a scratch folder. OBJ writes .mtl/texture side files: if any appear,
    the result is a folder holding them all, otherwise just the file."""
    work = dst.parent / "_export"
    work.mkdir()
    export(work / dst.name)
    files = list(work.iterdir())
    if not files:
        raise ConversionError("The exporter produced no file")
    if len(files) == 1:
        files[0].rename(dst)
        return dst
    folder = dst.parent / f"{dst.stem} ({dst.suffix.lstrip('.')})"
    work.rename(folder)
    return folder


@converter(inputs=READS, outputs=WRITES)
@converter(inputs=READS, outputs=FOLDERS, terminal=True)  # may be folders: the last step only
def model_convert(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> Path:
    return save(units(load(src, src_fmt, dst_fmt), src_fmt, dst_fmt), dst, dst_fmt)
