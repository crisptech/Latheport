"""What the Space window shows, worked out from a diskport snapshot without Qt: each folder's rows biggest first,
every row's whole subtree as one slice (so a folder's kinds, biggest files and old files are array work, not a
walk), the kind of every file, and the map's tiles (squarified, folders holding their own tiles).

Sizes are size on disk (what freeing the file gives back); hard links count once (diskport gives the extra names
0)."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import numpy as np

from .kinds import KINDS, OTHER, kind_of

DIRECTORY = 0x10
LINK = 0x0100_0000
EXTRA_NAME = 0x0200_0000
FILETIME_UNIX = 116_444_736_000_000_000  # FILETIME of 1970-01-01, in 100 ns steps
YEAR_S = 365 * 24 * 3600


def unix_time(filetime: int) -> float:
    return (int(filetime) - FILETIME_UNIX) / 1e7


class Tree:
    """A finished (or partial) scan as arrays. Row 0 is the scanned folder; a parent row always comes before its
    children (diskport's rule), so everything here is level by level, never one row at a time in Python, except
    the kinds (one kind_of call per distinct ending)."""

    def __init__(self, snap, root: str):
        self.snap = snap
        self.root = os.path.abspath(root)
        n = self.rows = snap.rows
        self.parent = np.frombuffer(snap.parent, dtype=np.uint32).astype(np.int64)
        self.size = np.frombuffer(snap.total_on_disk, dtype=np.uint64).astype(np.int64)
        self.logical = np.frombuffer(snap.logical, dtype=np.uint64).astype(np.int64)
        self.files = np.frombuffer(snap.total_files, dtype=np.uint64).astype(np.int64)
        self.attrs = np.frombuffer(snap.attrs, dtype=np.uint32)
        self.mtime = np.frombuffer(snap.mtime, dtype=np.uint64)
        self.folder = (self.attrs & DIRECTORY).astype(bool) & ~(self.attrs & LINK).astype(bool)
        if n == 0:
            raise ValueError("an empty snapshot")
        # children grouped by parent, biggest first inside each group
        kids = np.arange(1, n)
        order = np.lexsort((-self.size[kids], self.parent[kids]))
        self._kids = kids[order]
        counts = np.bincount(self.parent[kids], minlength=n)
        self._start = np.concatenate(([0], np.cumsum(counts)[:-1]))
        self._count = counts
        # depth, level by level (a parent is always earlier, so depth[parent] settles first)
        depth = np.zeros(n, dtype=np.int64)
        while True:
            new = depth.copy()
            new[1:] = depth[self.parent[1:]] + 1
            if np.array_equal(new, depth):
                break
            depth = new
        self.depth = depth
        # rows in each subtree (itself included), deepest level first
        span = np.ones(n, dtype=np.int64)
        levels = [np.flatnonzero(depth == d) for d in range(int(depth.max()) + 1)]
        for rows in reversed(levels[1:]):
            np.add.at(span, self.parent[rows], span[rows])
        self.span = span
        # preorder position: a child starts after its parent and the earlier siblings' subtrees
        pos = np.zeros(n, dtype=np.int64)
        grouped = self._kids
        before = np.cumsum(span[grouped]) - span[grouped]  # running total over all groups
        group_first = before[self._start[self.parent[grouped]]]
        within = before - group_first
        place = np.empty(n, dtype=np.int64)
        place[grouped] = within
        for rows in levels[1:]:
            pos[rows] = pos[self.parent[rows]] + 1 + place[rows]
        self.pos = pos
        self.pre = np.empty(n, dtype=np.int64)
        self.pre[pos] = np.arange(n)
        self._kind = None

    # ------------------------------------------------------------------ rows

    def children(self, row: int) -> np.ndarray:
        s = self._start[row]
        return self._kids[s:s + self._count[row]]

    def subtree(self, row: int) -> np.ndarray:
        """Every row under `row`, itself first."""
        p = self.pos[row]
        return self.pre[p:p + self.span[row]]

    def name(self, row: int) -> str:
        return self.root if row == 0 else self.snap.name(int(row))

    def path(self, row: int) -> str:
        rel = self.snap.rel_path(int(row))
        return os.path.join(self.root, *rel.split("/")) if rel else self.root

    def chain(self, row: int) -> list[int]:
        """From the scanned folder down to `row`."""
        out = [int(row)]
        while out[-1]:
            out.append(int(self.parent[out[-1]]))
        return out[::-1]

    def row_of(self, path: str) -> int | None:
        rel = os.path.relpath(os.path.abspath(path), self.root)
        if rel.startswith(".."):
            return None
        row = 0
        for part in ([] if rel == "." else rel.split(os.sep)):
            want = part.lower()
            row = next((int(k) for k in self.children(row) if self.name(int(k)).lower() == want), None)
            if row is None:
                return None
        return row

    def modified(self, row: int) -> float:
        return unix_time(self.mtime[row])

    # ------------------------------------------------------------------ kinds

    @property
    def kind(self) -> np.ndarray:
        """Index into KINDS for every row (folders get OTHER; they are never coloured by it)."""
        if self._kind is None:
            index = {k: i for i, k in enumerate(KINDS)}
            other = index[OTHER]
            seen: dict[str, int] = {}
            out = np.full(self.rows, other, dtype=np.uint8)
            snap = self.snap
            for r in np.flatnonzero(~self.folder):
                name = snap.name(int(r)).lower()
                last = name.rfind(".")  # kind_of reads only the last two endings, and only after a first letter
                second = name.rfind(".", 1, last) if last > 0 else -1
                key = name if last <= 0 else ("." + name[second:] if second > 0 else "\0" + name[last:])
                got = seen.get(key)
                if got is None:
                    got = seen[key] = index[kind_of(name)]
                out[r] = got
            self._kind = out
        return self._kind

    def kinds_in(self, row: int) -> list[tuple[str, int, int]]:
        """(kind, bytes, files) under `row`, biggest first, kinds with nothing left out."""
        sub = self.subtree(row)
        sub = sub[~self.folder[sub]]
        k = self.kind[sub]
        size = np.bincount(k, weights=self.size[sub], minlength=len(KINDS))
        count = np.bincount(k, minlength=len(KINDS))
        out = [(KINDS[i], int(size[i]), int(count[i])) for i in range(len(KINDS)) if count[i]]
        return sorted(out, key=lambda t: -t[1])

    def biggest_files(self, row: int, limit: int = 200, kind: str | None = None) -> list[int]:
        sub = self.subtree(row)
        sub = sub[~self.folder[sub]]
        if kind is not None:
            sub = sub[self.kind[sub] == KINDS.index(kind)]
        if len(sub) > limit:
            sub = sub[np.argpartition(-self.size[sub], limit - 1)[:limit]]
        return [int(r) for r in sub[np.argsort(-self.size[sub], kind="stable")]]

    def old_and_large(self, row: int, *, years: float = 1.0, min_size: int = 10 << 20, limit: int = 200,
                      now: float | None = None) -> list[int]:
        """Files not changed for `years` and at least min_size, biggest first."""
        now = time.time() if now is None else now
        cutoff = int((now - years * YEAR_S) * 1e7) + FILETIME_UNIX
        sub = self.subtree(row)
        keep = ~self.folder[sub] & (self.size[sub] >= min_size) & (self.mtime[sub] < cutoff) & (self.mtime[sub] > 0)
        sub = sub[keep]
        return [int(r) for r in sub[np.argsort(-self.size[sub], kind="stable")][:limit]]

    def duplicate_entries(self, row: int, min_size: int = 1 << 20):
        """(path, size, file id) for find_duplicates: files under `row` of at least min_size, extra hard-link names
        left out (diskport counts a linked file once)."""
        sub = self.subtree(row)
        sub = sub[~self.folder[sub] & ~(self.attrs[sub] & (EXTRA_NAME | LINK)).astype(bool)
                  & (self.logical[sub] >= min_size)]
        ids = np.frombuffer(self.snap.id, dtype=np.uint64)
        return [(self.path(int(r)), int(self.logical[r]), (0, int(ids[r]))) for r in sub]


# ---------------------------------------------------------------------- the map


@dataclass
class Tile:
    row: int
    x: float
    y: float
    w: float
    h: float
    depth: int


def squarify(sizes: list[float], x: float, y: float, w: float, h: float) -> list[tuple[float, float, float, float]]:
    """Rectangles for sizes (biggest first, all > 0) filling x, y, w, h, kept as near square as the greedy
    squarified layout (Bruls, Huizing and van Wijk, 2000) gets them. One rectangle per size, in order."""
    total = float(sum(sizes))
    out: list[tuple[float, float, float, float]] = []
    if total <= 0 or w <= 0 or h <= 0:
        return [(x, y, 0.0, 0.0)] * len(sizes)
    scale = w * h / total
    areas = [s * scale for s in sizes]
    i = 0
    n = len(areas)
    while i < n:
        short = min(w, h)
        s = lo = hi = areas[i]  # the row's sum, smallest and biggest, kept as it grows
        now = max(hi * short * short / (s * s), s * s / (short * short * lo))  # its worst aspect ratio
        j = i + 1
        while j < n:
            a = areas[j]
            s2, lo2, hi2 = s + a, min(lo, a), max(hi, a)
            nxt = max(hi2 * short * short / (s2 * s2), s2 * s2 / (short * short * lo2))
            if nxt > now:
                break
            s, lo, hi, now = s2, lo2, hi2, nxt
            j += 1
        row = areas[i:j]
        if w >= h:  # a column on the left
            cw = s / h if h else 0.0
            cy = y
            for a in row:
                ch = a / cw if cw else 0.0
                out.append((x, cy, cw, ch))
                cy += ch
            x, w = x + cw, w - cw
        else:  # a row along the top
            rh = s / w if w else 0.0
            cx = x
            for a in row:
                cw2 = a / rh if rh else 0.0
                out.append((cx, y, cw2, rh))
                cx += cw2
            y, h = y + rh, h - rh
        i = j
    return out


def layout(tree: Tree, row: int, w: float, h: float, *, min_side: float = 3.0, pad: float = 2.0,
           header: float = 14.0, max_tiles: int = 60_000) -> list[Tile]:
    """The map of `row` in a w x h area: every file and folder big enough to see, folders holding their own tiles
    (a band at the top for the name when there is room). Rows smaller than min_side pixels are left to their
    folder's colour. Breadth first, so the biggest things are always placed before max_tiles is reached."""
    tiles: list[Tile] = []
    queue = [(int(row), 0.0, 0.0, float(w), float(h), 0)]
    while queue and len(tiles) < max_tiles:
        nxt = []
        for r, x, y, tw, th, d in queue:
            kids = tree.children(r)
            kids = kids[tree.size[kids] > 0]
            if not len(kids):
                continue
            sizes = tree.size[kids].astype(float).tolist()
            for k, (kx, ky, kw, kh) in zip(kids.tolist(), squarify(sizes, x, y, tw, th)):
                if kw < min_side or kh < min_side:
                    continue
                tiles.append(Tile(k, kx, ky, kw, kh, d))
                if tree.folder[k]:
                    top = header if kh > header * 3 and kw > 40 else 0.0
                    ix, iy, iw, ih = kx + pad, ky + pad + top, kw - 2 * pad, kh - 2 * pad - top
                    if iw >= min_side and ih >= min_side:
                        nxt.append((k, ix, iy, iw, ih, d + 1))
                if len(tiles) >= max_tiles:
                    break
        queue = nxt
    return tiles


def size_text(n: int) -> str:
    n = float(n)
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            if unit == "bytes":
                return f"{int(n):,} bytes"
            return f"{n:.1f} {unit}" if n < 100 else f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.0f} TB"
