"""The Space window's data (latheport/space/model.py) on a generated tree scanned by diskport: every folder's
subtree slice holds exactly its rows and adds up to its total, children come biggest first, kinds agree with
kind_of, the map's tiles stay inside their folder and never overlap their siblings, and the squarified layout
gives each size its share of the area."""
import os
import sys
import time
from pathlib import Path

import numpy as np
import pytest

if sys.platform != "win32":
    pytest.skip("diskport is Windows only", allow_module_level=True)
diskport = pytest.importorskip("diskport")

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "benchmarks" / "space"))
import maketree

from latheport.space import model
from latheport.space.kinds import KINDS, kind_of


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    root = tmp_path_factory.mktemp("spacemodel") / "tree"
    maketree.build(root, files=600, seed=3)
    with diskport.Scan(root) as scan:
        snap = scan.wait()
        yield model.Tree(snap, str(root))
    maketree.remove(root, outside=True)


def walk(tree, row):
    """The subtree the slow way: following parents."""
    out, todo = [], [row]
    while todo:
        r = todo.pop()
        out.append(r)
        todo += [int(k) for k in range(tree.rows) if tree.parent[k] == r and k != 0]
    return sorted(out)


def test_every_subtree_slice_is_exactly_its_rows(tree):
    folders = [r for r in range(tree.rows) if tree.folder[r]][:40]
    assert len(folders) > 5
    for r in folders:
        assert sorted(tree.subtree(r).tolist()) == walk(tree, r)
        assert tree.subtree(r)[0] == r


def test_subtree_files_add_up_to_the_folder_total(tree):
    for r in range(tree.rows):
        if tree.folder[r]:
            sub = tree.subtree(r)
            assert tree.size[sub[~tree.folder[sub]]].sum() == tree.size[r]


def test_children_come_biggest_first_and_belong_to_their_parent(tree):
    for r in range(tree.rows):
        kids = tree.children(r)
        assert all(tree.parent[k] == r for k in kids)
        assert list(tree.size[kids]) == sorted(tree.size[kids], reverse=True)
    assert sum(len(tree.children(r)) for r in range(tree.rows)) == tree.rows - 1


def test_paths_and_rows_go_both_ways(tree):
    for r in list(range(tree.rows))[1:60]:
        p = tree.path(r)
        assert os.path.lexists(p)
        assert tree.row_of(p) == r
        assert tree.chain(r)[0] == 0 and tree.chain(r)[-1] == r


def test_kinds_agree_with_kind_of_and_add_up(tree):
    for r in range(tree.rows):
        if not tree.folder[r]:
            assert KINDS[tree.kind[r]] == kind_of(tree.name(r))
    got = tree.kinds_in(0)
    assert sum(b for _k, b, _n in got) == tree.size[0]
    assert sum(n for _k, _b, n in got) == int((~tree.folder).sum())


def test_biggest_files_and_old_and_large(tree):
    big = tree.biggest_files(0, limit=10)
    files = np.flatnonzero(~tree.folder)
    assert [int(tree.size[r]) for r in big] == sorted(tree.size[files], reverse=True)[:10]
    later = time.time() + 50 * model.YEAR_S  # everything is old by then
    old = tree.old_and_large(0, min_size=1, now=later, limit=10_000)
    assert sorted(old) == sorted(int(r) for r in files if tree.size[r] >= 1 and tree.mtime[r] > 0)
    assert tree.old_and_large(0, min_size=1) == []  # the tree was written just now


def test_map_tiles_stay_inside_their_folder_and_apart(tree):
    tiles = model.layout(tree, 0, 900, 600, min_side=1)
    assert len(tiles) > 50
    at = {t.row: t for t in tiles}
    eps = 1e-6
    for t in tiles:
        assert t.w > 0 and t.h > 0
        box = at.get(int(tree.parent[t.row]))
        x0, y0, x1, y1 = (0, 0, 900, 600) if box is None else (box.x, box.y, box.x + box.w, box.y + box.h)
        assert x0 - eps <= t.x and t.x + t.w <= x1 + eps and y0 - eps <= t.y and t.y + t.h <= y1 + eps
    by_parent = {}
    for t in tiles:
        by_parent.setdefault(int(tree.parent[t.row]), []).append(t)
    for sib in by_parent.values():
        for i, a in enumerate(sib):
            for b in sib[i + 1:]:
                overlap_w = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
                overlap_h = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
                assert overlap_w <= eps or overlap_h <= eps


def test_squarify_gives_each_size_its_share():
    sizes = [500, 300, 120, 50, 20, 7, 2, 1]
    rects = model.squarify(sizes, 10, 20, 400, 250)
    total = 400 * 250
    for s, (_x, _y, w, h) in zip(sizes, rects):
        assert abs(w * h - s / sum(sizes) * total) < 1e-6 * total
    assert abs(sum(w * h for *_xy, w, h in rects) - total) < 1e-6 * total
    worst = max(max(w / h, h / w) for *_xy, w, h in rects if w * h > total * 0.05)
    assert worst < 3  # the big ones near square


def test_size_text():
    assert model.size_text(0) == "0 bytes"
    assert model.size_text(1536) == "1.5 KB"
    assert model.size_text(250 << 30) == "250 GB"


def test_kinds_by_ending_cache_tells_two_endings_apart(tmp_path):
    """kind_of reads the last two endings (.d.ts is code, .ts is video): the per-ending cache must not mix them up,
    whichever comes first."""
    names = ["clip.ts", "types.d.ts", "other.d.ts", "film.ts", "a.b.ts", ".ts", "README", "x.tar.gz"]
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    with diskport.Scan(tmp_path) as scan:
        t = model.Tree(scan.wait(), str(tmp_path))
        got = {t.name(r): KINDS[t.kind[r]] for r in range(1, t.rows)}
    assert got == {n: kind_of(n) for n in names}
    assert got["clip.ts"] != got["types.d.ts"]
