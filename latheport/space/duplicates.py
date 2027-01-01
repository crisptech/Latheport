"""Duplicate files for Space: identical byte for byte, grouped, with what removing the spares frees.

Each stage cuts the candidates before the next one reads more: size, a hash of the first and last 64 KiB,
a hash of the whole file, then a byte-for-byte compare so a hash collision never joins two different files.
Nothing is deleted or opened for writing here."""

from __future__ import annotations

import hashlib
import os
import stat
import time
from collections import defaultdict
from dataclasses import dataclass, field

CHUNK = 1 << 20
EDGE = 64 * 1024
MAX_OPEN = 32  # files read side by side in one group; a bigger group is cut down by full hashes first


@dataclass
class Group:
    size: int
    paths: list[str]

    @property
    def freed(self) -> int:
        return self.size * (len(self.paths) - 1)


@dataclass
class Result:
    groups: list[Group] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    cancelled: bool = False
    bytes_read: int = 0


class _Stop(Exception):
    pass


class _Gone(Exception):
    """A file that can't be used any more; str() is the reason shown in Result.skipped."""

    def __init__(self, reason: str, path: str = ""):
        super().__init__(reason)
        self.path = path


def _why(e: OSError) -> str:
    return f"cannot read: {e.strerror or e}"


class _Run:
    def __init__(self, cancel, progress):
        self.cancel = cancel
        self.progress = progress
        self.done = 0
        self.total = 0
        self.told = 0.0
        self.skipped: list[tuple[str, str]] = []
        self.sig: dict[str, tuple[int, int]] = {}
        self.found: list[Group] = []

    def check(self) -> None:
        if self.cancel is not None and self.cancel():
            raise _Stop

    def stage(self, planned: int) -> None:
        self.total = self.done + planned
        self.tell(True)

    def tell(self, force: bool = False) -> None:
        if self.progress is None:
            return
        now = time.monotonic()
        if force or now - self.told >= 0.05:
            self.told = now
            self.progress(self.done, max(self.total, self.done))

    def drop(self, path: str, reason: str) -> None:
        self.skipped.append((path, reason))

    def open(self, path: str, size: int):
        """Open read-only after checking it is still the plain file, of the size and time seen before."""
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            raise _Gone("gone", path) from None
        except OSError as e:
            raise _Gone(_why(e), path) from None
        if not stat.S_ISREG(st.st_mode):
            raise _Gone("not a plain file", path)
        if st.st_size != size:
            raise _Gone("changed size", path)
        sig = (st.st_size, st.st_mtime_ns)
        if self.sig.setdefault(path, sig) != sig:
            raise _Gone("changed between stages", path)
        try:
            return open(path, "rb")
        except FileNotFoundError:
            raise _Gone("gone", path) from None
        except OSError as e:
            raise _Gone(_why(e), path) from None

    def partial(self, path: str, size: int) -> bytes:
        with self.open(path, size) as f:
            try:
                h = hashlib.blake2b()
                if size <= 2 * EDGE:
                    data = f.read(size)
                    self.done += len(data)
                    h.update(data)
                else:
                    data = f.read(EDGE)
                    h.update(data)
                    f.seek(size - EDGE)
                    tail = f.read(EDGE)
                    h.update(tail)
                    self.done += len(data) + len(tail)
                self.tell()
                return h.digest()
            except OSError as e:
                raise _Gone(_why(e), path) from None

    def full(self, path: str, size: int) -> bytes:
        with self.open(path, size) as f:
            h = hashlib.blake2b()
            got = 0
            try:
                while True:
                    self.check()
                    chunk = f.read(CHUNK)
                    if not chunk:
                        break
                    got += len(chunk)
                    self.done += len(chunk)
                    self.tell()
                    h.update(chunk)
            except OSError as e:
                raise _Gone(_why(e), path) from None
            if got != size:
                raise _Gone("changed size", path)
            return h.digest()

    def same(self, a: str, b: str, size: int) -> bool:
        """True when both files hold the same bytes. A file that fails raises _Gone carrying its path."""
        with self.open(a, size) as fa, self.open(b, size) as fb:
            while True:
                self.check()
                try:
                    ca = fa.read(CHUNK)
                except OSError as e:
                    raise _Gone(_why(e), a) from None
                try:
                    cb = fb.read(CHUNK)
                except OSError as e:
                    raise _Gone(_why(e), b) from None
                self.done += len(ca) + len(cb)
                self.tell()
                if ca != cb:
                    return False
                if not ca:
                    return True


def _split(run: _Run, buckets: dict, how) -> dict:
    """Split every bucket by how(path, size), keep the parts of two or more; failures go to run.skipped."""
    out: dict = {}
    for key, paths in buckets.items():
        size = key[0]
        parts: dict = defaultdict(list)
        for p in paths:
            run.check()
            try:
                parts[how(p, size)].append(p)
            except _Gone as e:
                run.drop(p, str(e))
        for digest, v in parts.items():
            if len(v) > 1:
                out[(size, key, digest)] = v
    return out


def _lockstep(run: _Run, size: int, paths: list[str]) -> list[Group]:
    """Read every file of a group side by side, a chunk at a time, splitting the group wherever the chunks differ:
    each file is read once and the result is byte for byte (no hash can join two different files)."""
    groups: list[Group] = []
    handles: dict = {}
    got = dict.fromkeys(paths, 0)
    try:
        for path in paths:
            try:
                handles[path] = run.open(path, size)
            except _Gone as e:
                run.drop(path, str(e))
        parts = [list(handles)] if len(handles) > 1 else []
        while parts:
            run.check()
            nxt = []
            for part in parts:
                split: dict = defaultdict(list)
                for path in part:
                    try:
                        chunk = handles[path].read(CHUNK)
                    except OSError as e:
                        run.drop(path, _why(e))
                        continue
                    got[path] += len(chunk)
                    run.done += len(chunk)
                    if not chunk and got[path] != size:
                        run.drop(path, "changed size")
                        continue
                    split[chunk].append(path)
                for chunk, same in split.items():
                    if len(same) < 2:
                        continue
                    if chunk:
                        nxt.append(same)
                    else:  # all at their end together, every chunk equal on the way
                        groups.append(Group(size, sorted(same)))
            run.tell()
            parts = nxt
    finally:
        for f in handles.values():
            f.close()
    return groups


def _verify(run: _Run, size: int, paths: list[str]) -> list[Group]:
    """Split one full-hash group into runs of files that really are the same bytes."""
    groups = []
    rest = list(paths)
    while len(rest) > 1:
        first, same, other = rest[0], [rest[0]], []
        for p in rest[1:]:
            try:
                (same if run.same(first, p, size) else other).append(p)
            except _Gone as e:
                run.drop(e.path, str(e))
                if e.path == first:
                    same = None
                    break
        if same is None:
            rest = rest[1:]
            continue
        if len(same) > 1:
            groups.append(Group(size, sorted(same)))
        rest = other
    return groups


def find_duplicates(entries, *, min_size: int = 1, cancel=None, progress=None) -> Result:
    """Group identical files. entries: (path, size, file_id), file_id being (volume serial, file index) or None.

    Hard links share a file_id and are ONE file: one path per file id is kept, the first in sorted order.
    Empty files and files under min_size are skipped. Files that vanish, change, or can't be read land in
    Result.skipped with a reason; nothing is raised. When cancel() returns True the run stops and the result
    keeps only groups already verified (cancelled is set). progress(done_bytes, total_bytes) is called about
    20 times a second at most. Groups come biggest freed first."""
    run = _Run(cancel, progress)
    result = Result()
    floor = max(1, int(min_size))
    by_id: dict[tuple, tuple[str, int]] = {}
    files: list[tuple[str, int]] = []
    for path, size, file_id in entries:
        if size < floor:
            continue
        if file_id is None:
            files.append((path, size))
            continue
        key = tuple(file_id)
        if key not in by_id or path < by_id[key][0]:
            by_id[key] = (path, size)
    files.extend(by_id.values())
    try:
        result.groups = _find(run, files)
    except _Stop:
        result.cancelled = True
        result.groups = run.found
    result.groups.sort(key=lambda g: (-g.freed, g.paths))
    result.skipped = run.skipped
    result.bytes_read = run.done
    run.tell(True)
    return result


def _find(run: _Run, files: list[tuple[str, int]]) -> list[Group]:
    by_size: dict = defaultdict(list)
    for path, size in files:
        by_size[(size, b"")].append(path)
    cands = {k: v for k, v in by_size.items() if len(v) > 1}
    run.stage(sum(min(k[0], 2 * EDGE) * len(v) for k, v in cands.items()))
    cands = _split(run, cands, run.partial)
    # groups small enough to open together are read once, side by side; bigger ones are cut by full hashes first
    # (a file of 128 KiB or less was read whole by the partial hash, which already is its full hash), then compared
    few = {k: v for k, v in cands.items() if len(v) <= MAX_OPEN}
    many = {k: v for k, v in cands.items() if len(v) > MAX_OPEN}
    big = {k: v for k, v in many.items() if k[0] > 2 * EDGE}
    small = {k: v for k, v in many.items() if k[0] <= 2 * EDGE}
    run.stage(sum(k[0] * len(v) for k, v in {**few, **big}.items()))
    for key, paths in few.items():
        run.found.extend(_lockstep(run, key[0], paths))
    many = {**small, **_split(run, big, run.full)}
    run.stage(sum(k[0] * len(v) * 2 for k, v in many.items()))
    for key, paths in many.items():
        run.found.extend(_verify(run, key[0], paths))
    return run.found
