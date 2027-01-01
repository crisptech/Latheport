"""Small 3D models for the tests, made and measured with meshport (a scene is in metres with Y up)."""

from pathlib import Path

import numpy as np


def box(size=(2.0, 2.0, 2.0), name: str = "box"):
    """A box centred on the origin: 8 points, 12 triangles."""
    from meshport import Mesh
    half = np.asarray(size, float) / 2
    points = np.array([(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], float) * half
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = [(q[0], q[1], q[2]) for q in quads] + [(q[0], q[2], q[3]) for q in quads]
    return Mesh(name, points, np.full(len(tris), 3), np.array(tris).ravel())


def icosphere(subdivisions: int = 1, radius: float = 1.0, name: str = "ball"):
    """A ball of 20 * 4**subdivisions triangles, closed, facing out."""
    from meshport import Mesh
    t = (1 + 5 ** 0.5) / 2
    points = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
              (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    faces = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2),
             (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5), (2, 4, 11),
             (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    points = [np.array(p, float) / np.linalg.norm(p) for p in points]
    for _ in range(subdivisions):
        middle: dict = {}

        def mid(a, b, middle=middle):
            key = (min(a, b), max(a, b))
            if key not in middle:
                p = points[a] + points[b]
                points.append(p / np.linalg.norm(p))
                middle[key] = len(points) - 1
            return middle[key]
        faces = [f for a, b, c in faces for f in ((a, mid(a, b), mid(c, a)), (b, mid(b, c), mid(a, b)),
                                                  (c, mid(c, a), mid(b, c)), (mid(a, b), mid(b, c), mid(c, a)))]
    return Mesh(name, np.array(points) * radius, np.full(len(faces), 3), np.array(faces).ravel())


def node(mesh, at=(0.0, 0.0, 0.0), name: str | None = None, colour=None):
    from meshport import Material, Node
    n = Node(name or mesh.name, np.eye(4), mesh)
    n.matrix[:3, 3] = at
    if colour is not None:
        n.materials = [Material(f"{n.name} colour", tuple(colour))]
    return n


def two_parts(subdivisions: int = 2):
    """A 2 m box and a ball of radius 1 four metres along X: 12 + 20 * 4**subdivisions triangles."""
    from meshport import Scene
    return Scene([node(box()), node(icosphere(subdivisions), (4, 0, 0))])


def read(path: Path, fmt: str | None = None):
    """The scene in a result, which may be a folder (OBJ with its .mtl, USD with textures)."""
    import meshport
    path = Path(path)
    if path.is_dir():
        path = next(p for p in path.iterdir() if p.suffix in (".obj", ".usd", ".dae", ".3ds"))
    return meshport.load(path, fmt)


def stats(path: Path) -> tuple[int, int]:
    """(parts, triangles) of a result."""
    scene = read(path)
    meshes = [n.mesh for n, _ in scene.deformed().walk() if n.mesh is not None]
    return len(meshes), sum(int((m.face_sizes - 2).sum()) for m in meshes)


def bounds(path: Path, fmt: str | None = None) -> np.ndarray:
    """(2, 3) world-space bounds in metres, Y up, skins and blend shapes applied."""
    return read(path, fmt).deformed().bounds()


def volume(path: Path) -> float:
    """Signed volume in cubic metres, mirrored placements turned to face out."""
    total = 0.0
    for node_, world in read(path).deformed().walk():
        mesh = node_.mesh
        if mesh is None or not len(mesh.face_sizes):
            continue
        p = mesh.positions @ world[:3, :3].T + world[:3, 3]
        t = mesh.corners[mesh.triangles()]
        v = float(np.einsum("ij,ij->i", p[t[:, 0]], np.cross(p[t[:, 1]], p[t[:, 2]])).sum()) / 6
        total += -v if np.linalg.det(world[:3, :3]) < 0 else v
    return total


def open_edges(path: Path) -> int:
    """Edges of exactly one triangle in a result (0: closed), corners at one place counted once."""
    total = 0
    for mesh in {id(n.mesh): n.mesh for n, _ in read(path).walk() if n.mesh is not None}.values():
        if not len(mesh.face_sizes):
            continue
        _, weld = np.unique(mesh.positions, axis=0, return_inverse=True)
        tri = weld.ravel()[mesh.corners[mesh.triangles()]]
        edges = np.sort(np.stack([tri.ravel(), tri[:, [1, 2, 0]].ravel()], 1), 1)
        _, counts = np.unique(edges[edges[:, 0] != edges[:, 1]], axis=0, return_counts=True)
        total += int((counts == 1).sum())
    return total
