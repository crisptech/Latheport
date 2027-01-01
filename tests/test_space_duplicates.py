"""Space duplicates: groups of files identical byte for byte, found by size, edge hash, full hash, byte compare."""

import os

import pytest

from latheport.space import duplicates as dup
from latheport.space.duplicates import find_duplicates

KB = 1024


def make(folder, name, data):
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(data)
    return str(p)


def append(path, data):
    with open(path, "ab") as f:
        f.write(data)


def entries(*paths, ids=False):
    out = []
    for p in paths:
        st = os.stat(p)
        out.append((p, st.st_size, (st.st_dev, st.st_ino) if ids else None))
    return out


def blob(n, seed=1):
    return bytes((i * seed + i // 251) % 256 for i in range(n))


def test_identical_files_in_different_folders_form_one_group(tmp_path):
    data = blob(5000)
    a = make(tmp_path / "x", "a.bin", data)
    b = make(tmp_path / "y", "b.bin", data)
    c = make(tmp_path / "z", "c.bin", data[:-1] + b"!")
    r = find_duplicates(entries(a, b, c))
    assert len(r.groups) == 1
    assert r.groups[0].paths == sorted([a, b])
    assert r.groups[0].size == 5000
    assert r.skipped == []


def test_same_size_different_content_is_not_a_group(tmp_path):
    a = make(tmp_path, "a", blob(3000, 1))
    b = make(tmp_path, "b", blob(3000, 3))
    assert find_duplicates(entries(a, b)).groups == []


def test_same_edges_different_middle_byte_is_not_a_duplicate(tmp_path):
    data = bytearray(blob(300 * KB))
    other = bytearray(data)
    other[150 * KB] ^= 0xFF
    a = make(tmp_path, "a", bytes(data))
    b = make(tmp_path, "b", bytes(other))
    c = make(tmp_path, "c", bytes(data))
    r = find_duplicates(entries(a, b, c))
    assert [g.paths for g in r.groups] == [sorted([a, c])]


def test_files_of_128k_or_less_are_compared_whole(tmp_path):
    data = bytearray(blob(100 * KB))
    other = bytearray(data)
    other[50 * KB] ^= 1
    a = make(tmp_path, "a", bytes(data))
    b = make(tmp_path, "b", bytes(other))
    assert find_duplicates(entries(a, b)).groups == []


def test_hard_links_are_one_file_not_a_group(tmp_path):
    data = blob(4000)
    a = make(tmp_path, "a", data)
    link = str(tmp_path / "link")
    try:
        os.link(a, link)
    except OSError:
        pytest.skip("hard links not available here")
    assert find_duplicates(entries(a, link, ids=True)).groups == []
    third = make(tmp_path / "sub", "third", data)
    r = find_duplicates(entries(a, link, third, ids=True))
    assert len(r.groups) == 1
    assert len(r.groups[0].paths) == 2
    assert third in r.groups[0].paths
    assert r.groups[0].freed == 4000
    # the first path in sorted order stands for the linked file
    assert min(a, link) in r.groups[0].paths


def test_without_a_file_id_two_names_are_two_files(tmp_path):
    data = blob(4000)
    a = make(tmp_path, "a", data)
    b = make(tmp_path, "b", data)
    assert len(find_duplicates(entries(a, b)).groups) == 1


def test_zero_length_files_are_ignored(tmp_path):
    a = make(tmp_path, "a", b"")
    b = make(tmp_path, "b", b"")
    assert find_duplicates(entries(a, b)).groups == []
    assert find_duplicates(entries(a, b), min_size=0).groups == []


def test_min_size_is_honoured(tmp_path):
    small = [make(tmp_path, f"s{i}", b"x" * 100) for i in range(2)]
    big = [make(tmp_path, f"b{i}", b"y" * 1000) for i in range(2)]
    r = find_duplicates(entries(*small, *big), min_size=500)
    assert [g.size for g in r.groups] == [1000]
    r = find_duplicates(entries(*small, *big), min_size=1)
    assert sorted(g.size for g in r.groups) == [100, 1000]


def test_freed_and_order(tmp_path):
    ps = [make(tmp_path, f"a{i}", b"a" * 1000) for i in range(4)]  # freed 3000
    ps += [make(tmp_path, f"b{i}", b"b" * 5000) for i in range(2)]  # freed 5000
    ps += [make(tmp_path, f"c{i}", b"c" * 200) for i in range(2)]  # freed 200
    r = find_duplicates(entries(*ps))
    assert [g.freed for g in r.groups] == [5000, 3000, 200]
    assert [len(g.paths) for g in r.groups] == [2, 4, 2]
    assert all(g.paths == sorted(g.paths) for g in r.groups)


def test_only_candidates_are_read(tmp_path):
    data = blob(400 * KB)
    ps = [make(tmp_path, "a", data), make(tmp_path, "b", data)]
    ps += [make(tmp_path, f"u{i}", blob(300 * KB + i)) for i in range(5)]  # sizes nobody shares
    r = find_duplicates(entries(*ps))
    assert len(r.groups) == 1
    assert r.bytes_read == 2 * 128 * KB + 2 * 400 * KB  # the edges, then each copy read once, side by side


def _after(monkeypatch, name, target, action):
    """Run action() once the stage method `name` has finished with `target`."""
    real = getattr(dup._Run, name)

    def wrapped(self, path, size):
        out = real(self, path, size)
        if path == target:
            action()
        return out

    monkeypatch.setattr(dup._Run, name, wrapped)


def test_file_deleted_between_stages_is_skipped(tmp_path, monkeypatch):
    data = blob(300 * KB)
    a, b, c = (make(tmp_path, n, data) for n in "abc")
    _after(monkeypatch, "partial", c, lambda: os.remove(c))
    r = find_duplicates(entries(a, b, c))
    assert [g.paths for g in r.groups] == [[a, b]]
    assert r.skipped == [(c, "gone")]


def test_file_that_changes_size_between_stages_is_skipped(tmp_path, monkeypatch):
    data = blob(300 * KB)
    a, b, c = (make(tmp_path, n, data) for n in "abc")
    _after(monkeypatch, "partial", b, lambda: append(b, b"more"))
    r = find_duplicates(entries(a, b, c))
    assert [g.paths for g in r.groups] == [[a, c]]
    assert [p for p, _ in r.skipped] == [b]


def test_file_rewritten_at_the_same_size_is_skipped(tmp_path, monkeypatch):
    data = blob(300 * KB)
    a, b, c = (make(tmp_path, n, data) for n in "abc")

    def rewrite():
        st = os.stat(c)
        with open(c, "wb") as f:
            f.write(blob(300 * KB, 7))
        os.utime(c, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    _after(monkeypatch, "partial", c, rewrite)  # after the last edge hash, before the side-by-side read
    r = find_duplicates(entries(a, b, c))
    assert [g.paths for g in r.groups] == [[a, b]]
    assert [p for p, _ in r.skipped] == [c]


def test_file_gone_before_the_compare_is_skipped(tmp_path, monkeypatch):
    data = blob(300 * KB)
    a, b, c = (make(tmp_path, n, data) for n in "abc")
    _after(monkeypatch, "partial", c, lambda: os.remove(a))  # gone before the side-by-side read opens it
    r = find_duplicates(entries(a, b, c))
    assert [g.paths for g in r.groups] == [[b, c]]
    assert r.skipped == [(a, "gone")]


def test_unreadable_file_is_skipped_not_raised(tmp_path, monkeypatch):
    data = blob(5000)
    a, b, c = (make(tmp_path, n, data) for n in "abc")
    real = open

    def locked(path, mode="r", *args, **kw):
        if path == c:
            raise PermissionError(13, "Permission denied")
        return real(path, mode, *args, **kw)

    monkeypatch.setattr(dup, "open", locked, raising=False)
    r = find_duplicates(entries(a, b, c))
    assert [g.paths for g in r.groups] == [[a, b]]
    assert r.skipped == [(c, "cannot read: Permission denied")]


def test_missing_path_is_skipped(tmp_path):
    data = blob(5000)
    a = make(tmp_path, "a", data)
    b = make(tmp_path, "b", data)
    r = find_duplicates(entries(a, b) + [(str(tmp_path / "nope"), 5000, None)])
    assert len(r.groups) == 1
    assert r.skipped == [(str(tmp_path / "nope"), "gone")]


def test_a_link_is_not_followed(tmp_path):
    data = blob(5000)
    a = make(tmp_path, "a", data)
    b = make(tmp_path, "b", data)
    link = tmp_path / "ln"
    try:
        os.symlink(a, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available here")
    r = find_duplicates(entries(a, b) + [(str(link), 5000, None)])
    assert [g.paths for g in r.groups] == [sorted([a, b])]
    assert r.skipped == [(str(link), "not a plain file")]


def test_a_forced_hash_collision_is_split_by_the_byte_compare(tmp_path, monkeypatch):
    monkeypatch.setattr(dup._Run, "full", lambda self, path, size: b"same")
    one = bytearray(blob(300 * KB))
    two = bytearray(one)
    two[100 * KB] ^= 0xFF  # differs only in the middle, so the edge hash matches too
    a = make(tmp_path, "a", bytes(one))
    b = make(tmp_path, "b", bytes(two))
    c = make(tmp_path, "c", bytes(one))
    d = make(tmp_path, "d", bytes(two))
    e = make(tmp_path, "e", bytes(one)[:-1] + b"Z")
    r = find_duplicates(entries(a, b, c, d, e))
    assert sorted(g.paths for g in r.groups) == sorted([[a, c], [b, d]])


def test_cancel_before_start_returns_nothing(tmp_path):
    data = blob(5000)
    ps = [make(tmp_path, n, data) for n in "ab"]
    r = find_duplicates(entries(*ps), cancel=lambda: True)
    assert r.cancelled and r.groups == []


def test_cancel_never_returns_a_partial_group(tmp_path):
    ps = []
    for k in range(3):
        data = blob(200 * KB + k, k + 1)
        ps += [make(tmp_path / f"d{k}", f"f{i}", data) for i in range(3)]
    ents = entries(*ps)
    full = find_duplicates(ents)
    assert len(full.groups) == 3 and not full.cancelled
    seen_cancelled = 0
    for n in range(80):
        calls = iter(range(n))
        r = find_duplicates(ents, cancel=lambda calls=calls: next(calls, None) is None)
        seen_cancelled += r.cancelled
        for g in r.groups:
            assert g in full.groups  # whole, never a part of a group
    assert seen_cancelled > 0


def test_progress_is_throttled_and_ends_at_the_total(tmp_path):
    data = blob(600 * KB)
    ps = [make(tmp_path, n, data) for n in "abc"]
    seen = []
    r = find_duplicates(entries(*ps), progress=lambda d, t: seen.append((d, t)))
    assert seen and len(seen) < 100
    assert all(d <= t for d, t in seen)
    assert [d for d, _ in seen] == sorted(d for d, _ in seen)
    assert seen[-1][0] == r.bytes_read


def test_a_group_too_big_to_open_together_is_hashed_then_compared(tmp_path):
    """More copies than MAX_OPEN: full hashes first, then the byte compare; still one exact group, the near copy
    (last byte changed) left out."""
    data = blob(200 * KB)
    ps = [make(tmp_path, f"c{i:02d}", data) for i in range(dup.MAX_OPEN + 3)]
    near = bytearray(data)
    near[-1] ^= 1
    odd = make(tmp_path, "near", bytes(near))
    r = find_duplicates(entries(*ps, odd))
    assert [g.paths for g in r.groups] == [sorted(ps)]
    assert r.skipped == []
