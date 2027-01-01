"""CAD: STEP/IGES/BREP solids made into triangle meshes by meshport (pure Python: assemblies keep their
parts, names, placements and colours) and written to any 3D format; DXF drawings -> SVG via ezdxf (and
on to PDF and PNG with Qt), and SVG/PDF vector drawings -> DXF (PDFium reads their shapes)."""

from pathlib import Path

import numpy as np

from ..errors import ConversionError
from ..losses import loss
from ..registry import converter, note, option
from .models import FOLDERS, WRITES, save, units

CAD = {"step", "iges", "brep"}


def read_cad(src: Path, src_fmt: str, detail: str = "normal"):
    """The part or assembly as a meshport scene (metres, Y up), its exact surfaces made into triangles as
    finely as detail asks (coarse, normal or fine). meshport reads the file by its content and the format
    given, and refuses what it can't read in plain words; a result with holes is said in the notes."""
    import meshport
    try:
        scene = meshport.load(src, src_fmt, detail=detail)
    except meshport.MeshportError as e:
        raise ConversionError(str(e)) from None
    if not any(n.mesh is not None and len(n.mesh.face_sizes) for n, _ in scene.walk()):
        raise ConversionError("No surfaces found in this CAD file")
    holes = open_edges(scene)
    if holes:
        note(f"Not watertight: {holes:,} edge{'s are' if holes > 1 else ' is'} left open, where the file's faces "
             "don't meet")
    return scene


def open_edges(scene) -> int:
    """Edges of exactly one triangle, summed over the scene's meshes (each counted once however often it is
    used): 0 for closed solids. Corners at the same place count as one, whatever their normals or colours."""
    total = 0
    for mesh in {id(n.mesh): n.mesh for n, _ in scene.walk() if n.mesh is not None}.values():
        if not len(mesh.face_sizes):
            continue
        _, weld = np.unique(mesh.positions, axis=0, return_inverse=True)
        tri = weld.ravel()[mesh.corners[mesh.triangles()]]
        a = tri.ravel()
        b = tri[:, [1, 2, 0]].ravel()
        edges = np.minimum(a, b) * np.int64(len(mesh.positions) + 1) + np.maximum(a, b)
        _, counts = np.unique(edges[a != b], return_counts=True)
        total += int((counts == 1).sum())
    return total


# Every 3D format straight from the part: what each can't hold (parts, names, colours) is said by the
# features in losses.py. OBJ, USD, COLLADA and 3DS may be folders (with textures), so they come last.
@converter(inputs=CAD, outputs=WRITES, options=("detail",))
@converter(inputs=CAD, outputs=FOLDERS, options=("detail",), terminal=True)
def cad_to_mesh(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> Path:
    scene = read_cad(src, src_fmt, option("detail", "normal"))
    return save(units(scene, src_fmt, dst_fmt), dst, dst_fmt)


@converter(inputs={"dxf"}, outputs={"svg", "png"})
@converter(inputs={"dxf"}, outputs={"pdf"}, terminal=True)  # a drawing PDF has no text worth extracting
def dxf_render(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    from ezdxf import recover
    from ezdxf.addons.drawing import Frontend, RenderContext, config, layout
    try:
        doc, _auditor = recover.readfile(str(src))
    except Exception as exc:
        raise ConversionError(f"Couldn't read this DXF: {exc}") from exc
    cfg = config.Configuration(background_policy=config.BackgroundPolicy.WHITE,
                               color_policy=config.ColorPolicy.COLOR)
    # auto-size to the drawing, but cap at A2 so huge-unit drawings still make sane pages/images
    page = layout.Page(0, 0, layout.Units.mm, margins=layout.Margins.all(10), max_width=594, max_height=594)
    from ezdxf.addons.drawing.svg import SVGBackend
    backend = SVGBackend()
    Frontend(RenderContext(doc), backend, config=cfg).draw_layout(doc.modelspace())
    svg = backend.get_string(page)
    if dst_fmt == "svg":
        dst.write_text(svg, encoding="utf-8")
        return
    from .. import qtdraw
    if dst_fmt == "pdf":  # vector, at the drawing's own size in millimetres
        qtdraw.svg_to_pdf(svg.encode("utf-8"), dst, src.name)
    else:
        qtdraw.svg_to_image(svg.encode("utf-8"), name=src.name, dpi=200, background="white").convert("RGB").save(dst, "PNG")


# ---- SVG / PDF vectors -> DXF (laser cutters, CNC, CAD): every stroked or filled path becomes a
# polyline in millimetres, curves flattened finely; text becomes TEXT entities. Each page sits
# below the previous one on its own layer.

PT_TO_MM = 25.4 / 72


@converter(inputs={"svg", "pdf"}, outputs={"dxf"}, terminal=True,
           notes=lambda s, d, o: [loss("Shapes become outlines (fills and pictures are left out) and curves "
                                       "become short straight lines", weight=0)])
def vectors_to_dxf(src: Path, dst: Path, src_fmt: str, dst_fmt: str) -> None:
    import ezdxf
    from ezdxf import colors

    from .. import pdfium
    doc = ezdxf.new(units=4)  # millimetres
    msp = doc.modelspace()
    count, offset = 0, 0.0
    if src_fmt == "svg":  # drawn into a PDF first (Qt), then read like one
        from .. import qtdraw
        tmp = dst.parent / "_drawing.pdf"
        qtdraw.svg_to_pdf(qtdraw.svg_bytes(src), tmp, src.name)
        src = tmp
    with pdfium.opened(src) as pdf:
        for page_no in range(1, len(pdf) + 1):
            page = pdf[page_no - 1]
            layer = f"Page {page_no}" if len(pdf) > 1 else "0"
            if layer != "0":
                doc.layers.add(layer)
            height = page.get_height()

            def xy(p, off=offset):  # PDF and DXF both have y going up; pages stack downwards
                return (p[0] * PT_TO_MM, p[1] * PT_TO_MM - off)

            for shape in pdfium.shapes(page):
                if shape["kind"] == "path":
                    color = shape["stroke"] or shape["fill"]
                    attribs = {"layer": layer}
                    if color:
                        attribs["true_color"] = colors.rgb2int(color[:3])
                    for pts, closed in shape["runs"]:
                        msp.add_lwpolyline([xy(q) for q in pts], close=closed, dxfattribs=attribs)
                        count += 1
                elif shape["kind"] == "text" and shape["text"].strip():
                    msp.add_text(shape["text"], height=shape["size"] * PT_TO_MM * 0.7,
                                 dxfattribs={"layer": layer, "insert": xy(shape["origin"])})
                    count += 1
            offset += height * PT_TO_MM + 20
    if not count:
        raise ConversionError("No vector shapes or text found (a scanned page or photo has none to trace)")
    doc.saveas(dst)
