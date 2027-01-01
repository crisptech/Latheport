"""The M18 test-tree generator (benchmarks/space): its tree has every kind it says it has, it refuses unsafe folders,
remove() leaves a junction's target alone, a correct scanner passes the checker, and three wrong ones fail it.
Trees live in pytest's temp folders and are removed at the end of each test or session."""
import copy
import hashlib
import os
import stat
import sys
import tempfile
from pathlib import Path

import pytest

if sys.platform != "win32":
    pytest.skip("the space tree is NTFS and Windows only", allow_module_level=True)

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "benchmarks" / "space"))
import checktree
import maketree

SMALL = 500


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("space") / "tree"
    manifest = maketree.build(root, files=SMALL, seed=1)
    yield root, manifest
    maketree.remove(root, outside=True)


@pytest.fixture(scope="session")
def manifest(built):
    return built[1]


@pytest.fixture(scope="session")
def reference(built):
    return checktree.reference_scan(built[0])


def made(manifest, kind):
    if manifest["kinds"][kind]["status"] != "made":
        pytest.skip(f"{kind}: {manifest['kinds'][kind]['status']}")


def layout(manifest):
    return {rel: (e["kind"], e["logical"]) for rel, e in manifest["files"].items()}, sorted(manifest["folders"])


def test_the_generator_is_deterministic(tmp_path, manifest):
    root = tmp_path / "again"
    try:
        again = maketree.build(root, files=SMALL, seed=1)
        assert layout(again) == layout(manifest)
        digests = []
        for m, base in ((manifest, Path(manifest["root"])), (again, root)):
            h = hashlib.md5()
            for rel, e in m["files"].items():
                if e["kind"] not in ("sparse", "junction", "symlink"):
                    h.update(rel.encode("utf-8") + (base / rel).read_bytes())
            digests.append(h.hexdigest())
        assert digests[0] == digests[1]
    finally:
        maketree.remove(root, outside=True)


def test_another_seed_makes_another_tree(tmp_path, manifest):
    root = tmp_path / "other"
    try:
        other = maketree.build(root, files=SMALL, seed=2)
        assert layout(other) != layout(manifest)
        assert len([e for e in other["files"].values() if e["kind"] not in ("junction", "symlink")]) == SMALL
    finally:
        maketree.remove(root, outside=True)


def test_the_file_count_is_exact_and_the_manifest_sits_beside_the_tree(built, manifest):
    root, _ = built
    plain_names = [e for e in manifest["files"].values() if e["kind"] not in ("junction", "symlink")]
    assert len(plain_names) == SMALL
    assert Path(manifest["manifest_path"]) == root.parent / "tree.manifest.json"
    assert Path(manifest["manifest_path"]).is_file()
    assert not list(root.rglob("*.manifest.json"))


@pytest.mark.parametrize("kind", maketree.ALL_KINDS)
def test_every_kind_was_made_or_recorded_as_skipped_with_a_reason(manifest, kind):
    entry = manifest["kinds"][kind]
    if entry["status"] == "made":
        assert entry["count"] > 0
    else:
        assert entry["status"].startswith("skipped: ") and len(entry["status"]) > 12
        assert entry["count"] == 0


def test_this_volume_made_the_ntfs_kinds(manifest):
    # not a skip: on NTFS the kinds that need no rights must really exist, else the proof tree proves nothing
    if manifest["filesystem"] != "NTFS":
        pytest.skip(f"{manifest['filesystem']} volume: the NTFS kinds are recorded as skipped")
    for kind in ("plain", "empty_file", "empty_dir", "unicode", "long_path", "readonly", "hidden", "hardlink",
                 "compressed", "compressed_dir", "sparse", "junction"):
        assert manifest["kinds"][kind]["status"] == "made", kind


def test_sizes_known_by_construction_match_what_windows_reports(manifest):
    assert manifest["mismatches"] == []


def test_depth_reaches_twelve_and_sizes_are_spread(manifest):
    assert max(rel.count("/") + 1 for rel in manifest["folders"] if rel) >= 12
    sizes = sorted(e["logical"] for e in manifest["files"].values() if e["kind"] == "plain")
    assert sizes[len(sizes) // 2] < 8000 and sizes[-1] > 40000


def test_empty_files_and_folders_are_empty(built, manifest):
    root, _ = built
    made(manifest, "empty_file")
    assert all(e["logical"] == 0 for e in manifest["files"].values() if e["kind"] == "empty_file")
    made(manifest, "empty_dir")
    empties = [rel for rel, f in manifest["folders"].items() if f.get("kind") == "empty_dir"]
    assert len(empties) == manifest["kinds"]["empty_dir"]["count"]
    for rel in empties:
        assert os.listdir(root / rel) == []


def test_unicode_names_and_a_path_over_260_characters_exist(built, manifest):
    root, _ = built
    made(manifest, "unicode")
    assert any(not rel.isascii() for rel, e in manifest["files"].items() if e["kind"] == "unicode")
    made(manifest, "long_path")
    longest = max(manifest["files"], key=len)
    assert len(str(root)) + 1 + len(longest) > 260
    assert os.path.isfile(maketree.lp(str(root) + "\\" + longest.replace("/", "\\")))


def attrs_of(root, rel):
    return os.lstat(maketree.lp(str(root) + "\\" + rel.replace("/", "\\"))).st_file_attributes


@pytest.mark.parametrize("kind,bit", [("readonly", stat.FILE_ATTRIBUTE_READONLY), ("hidden", stat.FILE_ATTRIBUTE_HIDDEN),
                                      ("compressed", stat.FILE_ATTRIBUTE_COMPRESSED),
                                      ("sparse", stat.FILE_ATTRIBUTE_SPARSE_FILE)])
def test_files_of_a_kind_carry_its_attribute(built, manifest, kind, bit):
    made(manifest, kind)
    rels = [rel for rel, e in manifest["files"].items() if e["kind"] == kind]
    assert rels and all(attrs_of(built[0], rel) & bit for rel in rels)


def test_compressed_files_really_shrank_and_sparse_files_are_mostly_holes(manifest):
    made(manifest, "compressed")
    for e in (e for e in manifest["files"].values() if e["kind"] == "compressed"):
        assert e["on_disk"] < maketree.round_up(e["logical"], manifest["cluster"]) / 2
    made(manifest, "sparse")
    for e in (e for e in manifest["files"].values() if e["kind"] == "sparse"):
        assert e["logical"] >= 16 << 20 and e["on_disk"] <= 1 << 20


def test_hard_links_share_a_file_id_and_some_cross_folders(manifest):
    made(manifest, "hardlink")
    groups = {}
    for rel, e in manifest["files"].items():
        if e["kind"] == "hardlink":
            groups.setdefault(e["id"], []).append(rel)
    assert groups and all(len(names) >= 2 for names in groups.values())
    assert any(len({n.rpartition("/")[0] for n in names}) > 1 for names in groups.values())
    for names in groups.values():
        counted = [n for n in names if manifest["files"][n]["counted"]]
        assert counted == [min(names)]


def test_links_are_listed_with_no_size_and_the_outside_target_exists(built, manifest):
    root, _ = built
    made(manifest, "junction")
    junctions = [rel for rel, e in manifest["files"].items() if e["kind"] == "junction"]
    assert sorted(junctions) == ["links/jin", "links/jout"]
    for rel in junctions:
        e = manifest["files"][rel]
        assert (e["logical"], e["on_disk"]) == (0, 0)
        assert attrs_of(root, rel) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    outside = Path(manifest["outside"]["path"])
    assert outside.is_dir() and outside.parent == root.parent
    assert sorted(p.name for p in outside.glob("outer-*.txt")) == sorted(manifest["outside"]["files"])
    assert not str(outside).startswith(str(root) + os.sep)


# safety

def test_a_folder_that_exists_without_the_marker_is_refused(tmp_path):
    folder = tmp_path / "mine"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep")
    with pytest.raises(maketree.UnsafeRoot):
        maketree.build(folder, files=SMALL)
    assert (folder / "keep.txt").read_text() == "keep" and os.listdir(folder) == ["keep.txt"]


def test_the_home_folder_a_drive_root_and_the_temp_folder_are_refused(tmp_path):
    drive = os.path.splitdrive(os.getcwd())[0] + "\\"
    for bad in (Path.home(), Path(drive), Path(tempfile.gettempdir()), Path.home().parent):
        with pytest.raises(maketree.UnsafeRoot):
            maketree.build(bad, files=SMALL)
        with pytest.raises(maketree.UnsafeRoot):
            maketree.remove(bad)
    with pytest.raises(maketree.UnsafeRoot):
        maketree.check_root(tmp_path / "x", allow_under=[drive])
    with pytest.raises(maketree.UnsafeRoot):
        maketree.check_root(tmp_path / "x", allow_under=[Path.home()])


def test_a_folder_outside_temp_is_refused_unless_allowed(tmp_path):
    spot = REPO / "zz-space-tree-never-built"
    with pytest.raises(maketree.UnsafeRoot):
        maketree.build(spot, files=SMALL)
    with pytest.raises(maketree.UnsafeRoot):
        maketree.build(Path(tempfile.gettempdir()) / ".." / ".." / "zz-never", files=SMALL)
    assert not spot.exists()
    assert maketree.check_root(spot, allow_under=[REPO]).lower() == str(spot).lower()      # allowed, and still not made
    assert not spot.exists()


def test_a_bad_size_or_kind_is_refused_before_anything_is_made(tmp_path):
    for kwargs in ({"files": 10}, {"files": maketree.MAX_FILES + 1}, {"files": SMALL, "kinds": ["nonsense"]}):
        with pytest.raises(ValueError):
            maketree.build(tmp_path / "t", **kwargs)
    assert not (tmp_path / "t").exists()


def test_remove_refuses_a_folder_without_the_marker(tmp_path):
    folder = tmp_path / "mine"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep")
    with pytest.raises(maketree.UnsafeRoot):
        maketree.remove(folder)
    assert (folder / "keep.txt").read_text() == "keep"
    assert maketree.remove(tmp_path / "missing") is False


def test_remove_deletes_a_tree_but_not_what_a_junction_points_at(tmp_path):
    root = tmp_path / "tree"
    m = maketree.build(root, files=60, seed=5)
    if m["kinds"]["junction"]["status"] != "made":
        pytest.skip(m["kinds"]["junction"]["status"])
    outside = Path(m["outside"]["path"])
    before = {p.name: p.read_bytes() for p in outside.iterdir()}
    assert len(before) == 4                                         # three files and the marker
    assert maketree.remove(root) is True
    assert not root.exists() and not (tmp_path / "tree.manifest.json").exists()
    assert {p.name: p.read_bytes() for p in outside.iterdir()} == before      # the junction's target survived
    assert maketree.remove(outside) is True                         # it has its own marker
    assert list(tmp_path.iterdir()) == []


def test_building_again_on_a_tree_of_ours_starts_clean(tmp_path):
    root = tmp_path / "tree"
    try:
        maketree.build(root, files=60, seed=1)
        second = maketree.build(root, files=60, seed=2)
        assert second["seed"] == 2 and second["mismatches"] == []
    finally:
        maketree.remove(root, outside=True)


# the checker

def test_the_reference_scanner_passes_the_checker(reference, manifest):
    assert checktree.check(reference, manifest) == []
    assert reference["folders"][""] == (manifest["totals"]["logical"], manifest["totals"]["on_disk"])


def test_control_the_naive_scanner_fails_on_hard_links_and_the_junction(built, manifest):
    made(manifest, "hardlink")
    made(manifest, "junction")
    diffs = checktree.check(checktree.naive_scan(built[0]), manifest)
    assert any("links/jin/" in d and "not in the tree" in d for d in diffs)         # the junction was followed
    assert any("links/jout/" in d and "not in the tree" in d for d in diffs)
    dup = [rel for rel, e in manifest["files"].items() if e["kind"] == "hardlink" and not e["counted"]]
    assert dup and all(any(f"file {rel}: " in d for d in diffs) for rel in dup)        # counted again in full
    assert any(d.startswith("folder (root)") for d in diffs)


def test_control_a_manifest_with_one_size_one_cluster_off_is_caught(reference, manifest):
    bad = copy.deepcopy(manifest)
    rel = sorted(r for r, e in bad["files"].items() if e["kind"] == "plain" and e["counted"])[7]
    bad["files"][rel]["on_disk"] += bad["cluster"]
    diffs = checktree.check(reference, bad)
    assert len(diffs) == 1 and diffs[0].startswith(f"file {rel}: ")
    assert checktree.check(reference, manifest) == []                   # the untouched manifest still passes


def test_control_logical_size_reported_as_size_on_disk_fails_on_compressed_and_sparse_files(reference, manifest):
    made(manifest, "compressed")
    made(manifest, "sparse")
    wrong = {"files": {rel: (lg, lg) for rel, (lg, _) in reference["files"].items()},
             "folders": {rel: (lg, lg) for rel, (lg, _) in reference["folders"].items()}}
    diffs = checktree.check(wrong, manifest)
    for kind in ("compressed", "sparse"):
        rels = [r for r, e in manifest["files"].items() if e["kind"] == kind]
        assert all(any(f"file {r}: " in d for d in diffs) for r in rels), kind


def test_a_scan_missing_a_file_or_adding_one_is_caught(reference, manifest):
    gone = dict(reference["files"])
    victim = sorted(gone)[3]
    del gone[victim]
    assert checktree.check({"files": gone, "folders": reference["folders"]}, manifest) == [
        f"file missing from scan: {victim}"]
    extra = dict(reference["files"], ghost=(1, 4096))
    assert "file in scan but not in the tree: ghost" in checktree.check(
        {"files": extra, "folders": reference["folders"]}, manifest)
