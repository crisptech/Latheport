"""Builds a test tree for the drive-space view (M18) and its ground truth, on NTFS, with no administrator rights.

    python maketree.py build ROOT [--files 2000] [--seed 1] [--kinds a,b,...] [--allow-under FOLDER]
    python maketree.py check ROOT        scans the tree with the reference scanner and compares it to the manifest
    python maketree.py remove ROOT       deletes the tree (only if it holds the marker file)

build(root, files, seed, kinds) makes the tree and a manifest beside it (ROOT.manifest.json, not inside).
Safety: the tree must be under the system temp folder or a folder given with --allow-under, and ROOT must not
exist, or be empty, or hold the marker file. A drive root, the home folder and the temp folder itself are refused.
remove() deletes only a folder holding the marker, never follows a link, and leaves a junction's target alone.

How the manifest counts (the rules M18 must follow):
  - a file with several hard links is counted once, at the first of its paths in sorted order;
  - links (junctions, symbolic links) are listed with 0 bytes and never followed;
  - size on disk is GetCompressedFileSizeW rounded up to the cluster size (GetDiskFreeSpaceW);
  - a folder's total is the counted files under it.
Sizes known by construction (plain files, sparse ranges) are checked against what Windows reports; a miss goes into
manifest["mismatches"], it is never hidden.
"""
import argparse
import ctypes
import json
import msvcrt
import os
import random
import stat
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

MARKER = ".latheport-testtree"
RESIDENT_MAX = 1024  # NTFS keeps a file under this in its 1 KB file record when the name and attributes leave room
MARKER_TEXT = "latheport test tree: remove() deletes only a folder holding this file\n"
MANIFEST_KEY = "latheport_testtree"
KINDS = ("empty_file", "empty_dir", "unicode", "long_path", "readonly", "hidden", "hardlink", "compressed",
         "compressed_dir", "sparse", "junction", "symlink")
ALL_KINDS = ("plain",) + KINDS
MIN_FILES = 50
MAX_FILES = 1_000_000      # the M18 proof sizes: 100,000 and 1,000,000 files (about 13 GB at a million)
DEPTH = 12
CHUNK = 65536              # sparse data goes in aligned 64 KiB pieces, so allocation is known by construction

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
k32.GetCompressedFileSizeW.restype = wintypes.DWORD
k32.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
k32.GetVolumePathNameW.restype = wintypes.BOOL
k32.GetDiskFreeSpaceW.argtypes = [wintypes.LPCWSTR] + [ctypes.POINTER(wintypes.DWORD)] * 4
k32.GetDiskFreeSpaceW.restype = wintypes.BOOL
k32.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                      ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                      ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
k32.GetVolumeInformationW.restype = wintypes.BOOL
k32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
k32.SetFileAttributesW.restype = wintypes.BOOL
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
k32.DeviceIoControl.restype = wintypes.BOOL
k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_int64, ctypes.POINTER(ctypes.c_int64), wintypes.DWORD]
k32.SetFilePointerEx.restype = wintypes.BOOL
k32.SetEndOfFile.argtypes = [wintypes.HANDLE]
k32.SetEndOfFile.restype = wintypes.BOOL

FSCTL_SET_SPARSE = 0x900C4
FSCTL_SET_ZERO_DATA = 0x980C8
FS_COMPRESSION = 0x10
FS_SPARSE = 0x40
FS_REPARSE = 0x80

WORDS = ("alpha", "report", "budget", "photo", "draft", "notes", "archive", "project", "invoice", "backup", "music",
         "movie", "setup", "config", "data", "session", "export", "import", "sample", "final", "review", "plan")
EXTS = ("txt", "dat", "bin", "log", "jpg", "cfg", "csv")
UNICODE_NAMES = ("日本語", "Ünïcödé", "ключ", "été",
                 "ملف", "中文", "ñandú", "\U0001f600smile")
TEXT_WORDS = ("the", "of", "and", "file", "folder", "size", "disk", "space", "scan", "total", "count", "link",
              "tree", "name", "path", "byte", "read", "write", "open", "close", "list", "sort", "find", "make")


class UnsafeRoot(ValueError):
    """The folder is not one this generator may build in or delete."""


def lp(path):
    """The extended-length form (\\\\?\\...), which lets paths pass 260 characters."""
    path = str(path)
    if path.startswith("\\\\?\\"):
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def round_up(n, unit):
    return -(-n // unit) * unit


def _norm(path):
    return os.path.normcase(os.path.realpath(path))


def _inside(child, parent):
    c, p = _norm(child), _norm(parent)
    try:
        return c != p and os.path.commonpath([c, p]) == p
    except ValueError:
        return False


def _is_drive_root(real):
    return os.path.splitdrive(real)[1].strip("\\/") == ""


def is_link(attrs):
    return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def check_root(root, allow_under=()):
    """Returns the real path of root if the generator may use it, else raises UnsafeRoot."""
    if not str(root).strip():
        raise UnsafeRoot("empty path")
    real = os.path.realpath(os.path.abspath(root))
    if _is_drive_root(real):
        raise UnsafeRoot(f"{real} is a drive root")
    home = os.path.realpath(os.path.expanduser("~"))
    if _norm(real) == _norm(home) or _inside(home, real):
        raise UnsafeRoot(f"{real} is the home folder or holds it")
    bases = [tempfile.gettempdir()]
    for extra in allow_under:
        extra_real = os.path.realpath(os.path.abspath(extra))
        if _is_drive_root(extra_real) or _norm(extra_real) == _norm(home):
            raise UnsafeRoot(f"--allow-under {extra_real} is a drive root or the home folder")
        bases.append(extra_real)
    if not any(_inside(real, base) for base in bases):
        raise UnsafeRoot(f"{real} is not under the temp folder or an --allow-under folder")
    if os.path.lexists(real):
        st = os.lstat(real)
        if is_link(st.st_file_attributes) or not stat.S_ISDIR(st.st_mode):
            raise UnsafeRoot(f"{real} is not a plain folder")
        names = os.listdir(real)
        if names and MARKER not in names:
            raise UnsafeRoot(f"{real} exists, is not empty and holds no {MARKER}")
    return real


def has_marker(real):
    marker = os.path.join(real, MARKER)
    try:
        if is_link(os.lstat(marker).st_file_attributes):
            return False
        with open(marker, encoding="utf-8") as f:
            return f.read().startswith("latheport test tree")
    except OSError:
        return False


def _purge(path):
    """Deletes what is in path (a folder, extended-length form) without ever following a link."""
    with os.scandir(path) as it:
        entries = [e.path for e in it]
    for p in entries:
        attrs = os.lstat(p).st_file_attributes
        if is_link(attrs):
            if attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
                os.rmdir(p)             # removes the junction or directory link itself, not its target
            else:
                os.unlink(p)
        elif attrs & stat.FILE_ATTRIBUTE_DIRECTORY:
            _purge(p)
            os.rmdir(p)
        else:
            if attrs & stat.FILE_ATTRIBUTE_READONLY:
                os.chmod(p, stat.S_IWRITE)
            os.unlink(p)


def _manifest_is_ours(path):
    try:
        with open(path, encoding="utf-8") as f:
            return MANIFEST_KEY in json.load(f)
    except (OSError, ValueError):
        return False


def remove(root, allow_under=(), outside=False):
    """Deletes a tree built by build(), only if its folder holds the marker. Returns True if it deleted.
    A junction in the tree is removed as a link; the folder it points to is untouched. With outside=True the
    small folder build() made beside the tree is deleted too (it has its own marker)."""
    real = check_root(root, allow_under)
    if not os.path.lexists(real):
        return False
    if not has_marker(real):
        raise UnsafeRoot(f"{real} holds no {MARKER}: not deleting it")
    _purge(lp(real))
    os.rmdir(lp(real))
    manifest = real + ".manifest.json"
    if os.path.isfile(manifest) and _manifest_is_ours(manifest):
        os.unlink(manifest)
    if outside:
        out = real + "-outside"
        if os.path.isdir(out) and has_marker(out):
            _purge(lp(out))
            os.rmdir(lp(out))
    return True


def volume_facts(path):
    """(cluster size, volume flags, file system name) of the volume holding path."""
    buf = ctypes.create_unicode_buffer(1024)
    if not k32.GetVolumePathNameW(str(path), buf, 1024):
        raise ctypes.WinError(ctypes.get_last_error())
    vol = buf.value
    spc, bps, free, total = (wintypes.DWORD() for _ in range(4))
    if not k32.GetDiskFreeSpaceW(vol, ctypes.byref(spc), ctypes.byref(bps), ctypes.byref(free), ctypes.byref(total)):
        raise ctypes.WinError(ctypes.get_last_error())
    serial, longest, flags = wintypes.DWORD(), wintypes.DWORD(), wintypes.DWORD()
    fsname = ctypes.create_unicode_buffer(64)
    if not k32.GetVolumeInformationW(vol, None, 0, ctypes.byref(serial), ctypes.byref(longest), ctypes.byref(flags),
                                     fsname, 64):
        raise ctypes.WinError(ctypes.get_last_error())
    return spc.value * bps.value, flags.value, fsname.value


def allocated(fs_path):
    """GetCompressedFileSizeW: bytes held on disk (the size for a plain file, less if compressed or sparse)."""
    high = wintypes.DWORD(0)
    ctypes.set_last_error(0)
    low = k32.GetCompressedFileSizeW(fs_path, ctypes.byref(high))
    if low == 0xFFFFFFFF and ctypes.get_last_error() != 0:
        raise ctypes.WinError(ctypes.get_last_error())
    return (high.value << 32) | low


k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                            wintypes.DWORD, wintypes.HANDLE]
k32.CreateFileW.restype = wintypes.HANDLE
k32.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
k32.GetFileInformationByHandleEx.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]


class _StandardInfo(ctypes.Structure):
    _fields_ = [("AllocationSize", ctypes.c_longlong), ("EndOfFile", ctypes.c_longlong),
                ("NumberOfLinks", wintypes.DWORD), ("DeletePending", ctypes.c_ubyte), ("Directory", ctypes.c_ubyte)]


def allocation(fs_path):
    """FileStandardInfo's AllocationSize, from the file's own record (opened for attributes only)."""
    h = k32.CreateFileW(fs_path, 0x80, 7, None, 3, 0x02000000 | 0x00200000, None)
    if h in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = _StandardInfo()
        if not k32.GetFileInformationByHandleEx(h, 1, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.AllocationSize
    finally:
        k32.CloseHandle(h)


def size_on_disk(fs_path, cluster):
    """What the file takes on the drive: GetCompressedFileSizeW rounded up to the cluster, except a small file kept
    inside its NTFS file record (resident: its allocation is its size rounded to 8 bytes, under a cluster), which
    takes no cluster and counts 0, as File Explorer's "Size on disk" and WizTree show it."""
    alloc = allocation(fs_path)
    if alloc % cluster and alloc < cluster:
        return 0
    return round_up(allocated(fs_path), cluster)


def file_id(st):
    return f"{st.st_dev:x}:{st.st_ino:x}"


def _text(rng, size):
    out, n = [], 0
    while n < size:
        w = rng.choice(TEXT_WORDS)
        out.append(w)
        n += len(w) + 1
    return " ".join(out).encode("ascii")[:size]


def _plain_size(rng):
    r = rng.random()
    if r < 0.90:
        return rng.randint(1, 8000)
    if r < 0.99:
        return rng.randint(8000, 48000)
    if r < 0.9995:
        return rng.randint(48000, 256000)
    return rng.randint(256000, 1000000)


def _run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False,
                          creationflags=0x08000000)


def _compact(paths, flag="/c"):
    """compact /c on a list of paths (no administrator rights needed), in batches to keep the command short."""
    for i in range(0, len(paths), 30):
        _run(["compact", flag, "/i", "/q"] + paths[i:i + 30])


def _ioctl(handle, code, data=None):
    got = wintypes.DWORD()
    if data is None:
        ok = k32.DeviceIoControl(handle, code, None, 0, None, 0, ctypes.byref(got), None)
    else:
        ok = k32.DeviceIoControl(handle, code, ctypes.byref(data), ctypes.sizeof(data), None, 0, ctypes.byref(got), None)
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


class _ZeroData(ctypes.Structure):
    _fields_ = [("offset", ctypes.c_int64), ("beyond", ctypes.c_int64)]


def write_sparse(path, size, chunks, rng):
    """A sparse file of logical size `size` holding data only at the (offset, length) chunks. Returns the data bytes."""
    with open(path, "wb", buffering=0) as f:
        handle = msvcrt.get_osfhandle(f.fileno())
        _ioctl(handle, FSCTL_SET_SPARSE)
        for off, length in chunks:
            f.seek(off)
            f.write(rng.randbytes(length))
        if not (k32.SetFilePointerEx(handle, size, None, 0) and k32.SetEndOfFile(handle)):
            raise ctypes.WinError(ctypes.get_last_error())
        pos = 0
        for off, length in chunks + [(size, 0)]:
            if off > pos:
                _ioctl(handle, FSCTL_SET_ZERO_DATA, _ZeroData(pos, off))
            pos = off + length
        os.fsync(f.fileno())                # allocation is only final once the data is written out
    return sum(length for _, length in chunks)


def _probe(real, flags, fsname):
    """What this volume can do: {"compressed": reason or None, "sparse": reason or None}. Tries each for real."""
    out = {"compressed": None, "sparse": None}
    if not flags & FS_COMPRESSION:
        out["compressed"] = f"skipped: {fsname} volume has no file compression"
    if not flags & FS_SPARSE:
        out["sparse"] = f"skipped: {fsname} volume has no sparse files"
    probe = os.path.join(real, ".probe")
    try:
        if out["compressed"] is None:
            with open(probe, "wb") as f:
                f.write(_text(random.Random(0), 200000))
            _compact([probe])
            if not os.lstat(probe).st_file_attributes & stat.FILE_ATTRIBUTE_COMPRESSED:
                out["compressed"] = "skipped: compact /c did not compress a probe file"
        if out["sparse"] is None:
            try:
                write_sparse(probe, 1 << 20, [(0, CHUNK)], random.Random(0))
            except OSError as e:
                out["sparse"] = f"skipped: sparse files failed ({e})"
    finally:
        if os.path.lexists(probe):
            os.chmod(probe, stat.S_IWRITE)
            os.unlink(probe)
    return out


def _share(n, per_mille, minimum, cap=None):
    v = max(minimum, n * per_mille // 1000)
    return min(v, cap) if cap else v


def build(root, files=2000, seed=1, kinds=None, allow_under=()):
    """Builds the tree at root with `files` regular files and returns the manifest (also written beside the tree).
    kinds: None for every kind, else an iterable of names from KINDS (plain files are always made)."""
    started = time.perf_counter()
    if not MIN_FILES <= files <= MAX_FILES:
        raise ValueError(f"files must be {MIN_FILES} to {MAX_FILES}")
    wanted = set(KINDS if kinds is None else kinds)
    if wanted - set(KINDS):
        raise ValueError(f"unknown kinds: {sorted(wanted - set(KINDS))}")
    real = check_root(root, allow_under)
    outside_dir = real + "-outside"
    manifest_path = real + ".manifest.json"
    if os.path.lexists(outside_dir):
        check_root(outside_dir, allow_under)        # the same rules: empty, or ours
        if os.listdir(outside_dir) and not has_marker(outside_dir):
            raise UnsafeRoot(f"{outside_dir} exists and is not ours")
    if os.path.lexists(manifest_path) and not _manifest_is_ours(manifest_path):
        raise UnsafeRoot(f"{manifest_path} exists and is not a manifest of this generator")
    if os.path.lexists(real) and os.listdir(real):
        remove(real, allow_under, outside=True)     # an earlier tree of ours: start clean
    elif os.path.isdir(outside_dir) and has_marker(outside_dir):
        _purge(lp(outside_dir))
        os.rmdir(lp(outside_dir))
    os.makedirs(real, exist_ok=True)
    Path(real, MARKER).write_bytes(MARKER_TEXT.encode("ascii"))

    cluster, flags, fsname = volume_facts(real)
    ntfs = fsname.upper() == "NTFS"
    probe = _probe(real, flags, fsname)
    skipped = {}                                    # kind -> reason
    if "compressed" in wanted or "compressed_dir" in wanted:
        for k in ("compressed", "compressed_dir"):
            if probe["compressed"] and k in wanted:
                skipped[k] = probe["compressed"]
    if "sparse" in wanted and probe["sparse"]:
        skipped["sparse"] = probe["sparse"]
    if not flags & FS_REPARSE and "junction" in wanted:
        skipped["junction"] = f"skipped: {fsname} volume has no reparse points"
    if not ntfs and "hardlink" in wanted:
        skipped["hardlink"] = f"skipped: {fsname} volume is not NTFS"

    rng = random.Random(seed)

    def fs(rel):
        return lp(real + "\\" + rel.replace("/", "\\")) if rel else lp(real)

    dirs = [""]
    all_dirs = {""}
    specials = {}                                   # rel -> kind, for files
    expected = {}                                   # rel -> expected on-disk bytes by construction
    sparse_info = {}
    mismatch_notes = []
    seq = [0]

    def mkdir(rel):
        os.makedirs(fs(rel), exist_ok=True)
        all_dirs.add(rel)

    def depth(rel):
        return rel.count("/") + 1 if rel else 0

    def name(ext=None, stem=None):
        seq[0] += 1
        return f"{stem or rng.choice(WORDS)}-{seq[0]:05d}.{ext or rng.choice(EXTS)}"

    def pick_dir(max_depth=DEPTH):
        return rng.choice([d for d in dirs if depth(d) <= max_depth])

    # folders: a spine to depth 12, then random ones, some with Unicode names
    spine = ""
    for i in range(1, DEPTH + 1):
        spine = f"{spine}/s{i}" if spine else f"s{i}"
        mkdir(spine)
        dirs.append(spine)
    for i in range(max(8, files // 12)):
        parent = rng.choice([d for d in dirs if depth(d) < DEPTH])
        word = UNICODE_NAMES[i % len(UNICODE_NAMES)] if i % 9 == 8 and "unicode" in wanted else rng.choice(WORDS)
        rel = f"{parent}/{word}{i}" if parent else f"{word}{i}"
        mkdir(rel)
        dirs.append(rel)

    n = files
    counts = {
        "empty_file": _share(n, 20, 3) if "empty_file" in wanted else 0,
        "unicode": _share(n, 30, 4) if "unicode" in wanted else 0,
        "long_path": _share(n, 10, 3, 30) if "long_path" in wanted else 0,
        "readonly": _share(n, 20, 3) if "readonly" in wanted else 0,
        "hidden": _share(n, 20, 3) if "hidden" in wanted else 0,
        "hardlink": _share(n, 20, 4) if "hardlink" in wanted and "hardlink" not in skipped else 0,
        "compressed": _share(n, 20, 3) if "compressed" in wanted and "compressed" not in skipped else 0,
        "compressed_dir": _share(n, 10, 3) if "compressed_dir" in wanted and "compressed_dir" not in skipped else 0,
        "sparse": _share(n, 6, 3, 40) if "sparse" in wanted and "sparse" not in skipped else 0,
    }
    link_dir_files = 2                              # the small files in the folder the inside junction points at
    plain = n - sum(counts.values()) - link_dir_files
    if plain < 1:
        raise ValueError("too few files for the requested kinds")

    def write(rel, data, kind):
        with open(fs(rel), "wb") as f:
            f.write(data)
            if kind == "compressed":
                f.flush()
                os.fsync(f.fileno())        # a compressed file's size on disk is only final once written out
        specials[rel] = kind

    def put(dir_rel, nm):
        return f"{dir_rel}/{nm}" if dir_rel else nm

    for _ in range(plain):
        rel = put(pick_dir(), name())
        size = _plain_size(rng)
        write(rel, rng.randbytes(size), "plain")
        expected[rel] = round_up(size, cluster)
    for _ in range(counts["empty_file"]):
        rel = put(pick_dir(), name("txt", "empty"))
        write(rel, b"", "empty_file")
        expected[rel] = 0
    for i in range(counts["unicode"]):
        word = UNICODE_NAMES[i % len(UNICODE_NAMES)]
        rel = put(pick_dir(), name("txt", word))
        size = rng.randint(1, 6000)
        write(rel, rng.randbytes(size), "unicode")
        expected[rel] = round_up(size, cluster)
    for _ in range(counts["readonly"]):
        rel = put(pick_dir(), name(None, "readonly"))
        size = rng.randint(1, 8000)
        write(rel, rng.randbytes(size), "readonly")
        os.chmod(fs(rel), stat.S_IREAD)
        expected[rel] = round_up(size, cluster)
    for _ in range(counts["hidden"]):
        rel = put(pick_dir(), name(None, "hidden"))
        size = rng.randint(1, 8000)
        write(rel, rng.randbytes(size), "hidden")
        if not k32.SetFileAttributesW(fs(rel), 0x2):
            raise ctypes.WinError(ctypes.get_last_error())
        expected[rel] = round_up(size, cluster)

    # long paths: two chains of 36-character folders, more than 260 characters from the tree's root
    if counts["long_path"]:
        chains = []
        for c in range(2):
            rel = "deep-long"
            for k in range(8):
                rel += f"/{'L' * 33}{c}{k:02d}"
            os.makedirs(fs(rel), exist_ok=True)
            for part in range(len(rel.split("/"))):
                all_dirs.add("/".join(rel.split("/")[:part + 1]))
            chains.append(rel)
        for i in range(counts["long_path"]):
            rel = put(chains[i % 2], name("txt", "long-" + "x" * 30))
            size = rng.randint(1, 5000)
            write(rel, rng.randbytes(size), "long_path")
            expected[rel] = round_up(size, cluster)

    # hard links: groups of 2 to 4 names, some in other folders
    left = counts["hardlink"]
    while left:
        k = rng.randint(2, 4)
        if k >= left or left - k < 2:
            k = left
        left -= k
        first = put(pick_dir(), name(None, "linked"))
        size = rng.randint(1, 60000)
        write(first, rng.randbytes(size), "hardlink")
        expected[first] = round_up(size, cluster)
        for _ in range(k - 1):
            rel = put(pick_dir(), name(None, "linked"))
            os.link(fs(first), fs(rel))
            specials[rel] = "hardlink"
            expected[rel] = round_up(size, cluster)

    # compressed: a compressed folder (new files inside inherit it) and single files compacted afterwards
    if counts["compressed_dir"]:
        mkdir("compressed-folder")
        _compact([real + "\\compressed-folder"])
        for _ in range(counts["compressed_dir"]):
            rel = put("compressed-folder", name("txt", "text"))
            write(rel, _text(rng, rng.randint(40000, 200000)), "compressed")
    solo = []
    for _ in range(counts["compressed"]):
        rel = put(pick_dir(3), name("txt", "text"))
        write(rel, _text(rng, rng.randint(40000, 200000)), "compressed")
        solo.append(rel)
    if solo:
        _compact([real + "\\" + r.replace("/", "\\") for r in solo])

    # sparse: big logical size, 64 KiB pieces of data at known offsets
    for _ in range(counts["sparse"]):
        rel = put(pick_dir(), name("dat", "sparse"))
        size = rng.choice((16, 32, 64, 128)) << 20
        chunks = [(0, CHUNK * rng.randint(1, 2)),
                  (CHUNK * rng.randint(40, 200), CHUNK),
                  (size - CHUNK, CHUNK)]
        data = write_sparse(fs(rel), size, chunks, rng)
        specials[rel] = "sparse"
        expected[rel] = round_up(data, cluster)
        sparse_info[rel] = {"data_bytes": data, "chunks": chunks}

    # links, and the small folder outside the tree that one junction points at
    link_entries = {}
    outside_files = {}
    if wanted & {"junction", "symlink"}:
        mkdir("links")
        mkdir("links/target-in")
        for i in range(link_dir_files):
            rel = f"links/target-in/inner-{i}.txt"
            size = rng.randint(100, 3000)
            write(rel, rng.randbytes(size), "plain")
            expected[rel] = round_up(size, cluster)
    else:
        for i in range(link_dir_files):                 # keep the file count exact
            rel = put(pick_dir(), name())
            size = rng.randint(100, 3000)
            write(rel, rng.randbytes(size), "plain")
            expected[rel] = round_up(size, cluster)
    if "junction" in wanted and "junction" not in skipped:
        os.makedirs(lp(outside_dir), exist_ok=True)
        Path(outside_dir, MARKER).write_bytes(MARKER_TEXT.encode("ascii"))
        for i in range(3):
            data = rng.randbytes(rng.randint(100, 3000))
            Path(outside_dir, f"outer-{i}.txt").write_bytes(data)
            outside_files[f"outer-{i}.txt"] = len(data)
        for rel, target, where in (("links/jin", real + "\\links\\target-in", "inside"),
                                   ("links/jout", outside_dir, "outside")):
            r = _run(["cmd", "/c", "mklink", "/J", real + "\\" + rel.replace("/", "\\"), target])
            if r.returncode != 0 or not os.path.lexists(real + "\\" + rel.replace("/", "\\")):
                skipped["junction"] = f"skipped: mklink /J failed ({(r.stdout + r.stderr).strip()[:80]})"
                break
            link_entries[rel] = {"kind": "junction", "target": where}
    if "symlink" in wanted:
        try:
            os.symlink(real + "\\links\\target-in", real + "\\links\\sym", target_is_directory=True)
            link_entries["links/sym"] = {"kind": "symlink", "target": "inside"}
        except OSError:
            skipped["symlink"] = "skipped: not allowed (a symbolic link needs Developer Mode or administrator rights)"
            if os.path.lexists(real + "\\links\\sym"):
                os.rmdir(real + "\\links\\sym")

    # empty folders last, so nothing was ever put in them
    n_empty_dirs = _share(n, 15, 3) if "empty_dir" in wanted else 0
    empty_dirs = []
    for i in range(n_empty_dirs):
        rel = put(pick_dir(DEPTH - 1), f"empty{i}")
        mkdir(rel)
        empty_dirs.append(rel)

    # the manifest, from what Windows reports now
    entries = {}
    for rel, kind in specials.items():
        st = os.lstat(fs(rel))
        entries[rel] = {"kind": kind, "logical": st.st_size, "on_disk": size_on_disk(fs(rel), cluster),
                        "id": file_id(st), "nlink": st.st_nlink, "attrs": st.st_file_attributes}
    for rel, info in link_entries.items():
        st = os.lstat(fs(rel))
        entries[rel] = {"kind": info["kind"], "logical": 0, "on_disk": 0, "id": file_id(st), "nlink": 1,
                        "attrs": st.st_file_attributes, "target": info["target"]}
    seen = set()
    for rel in sorted(entries):
        e = entries[rel]
        e["counted"] = e["id"] not in seen
        seen.add(e["id"])
        if rel in expected and e["on_disk"] == 0 and expected[rel] == round_up(e["logical"], cluster) \
                and 0 < e["logical"] < RESIDENT_MAX:
            expected[rel] = 0  # small enough to stay in its file record: which ones do is NTFS's choice
        if rel in expected:
            e["expected_on_disk"] = expected[rel]
            if e["on_disk"] != expected[rel]:
                mismatch_notes.append({"path": rel, "what": "size on disk", "expected": expected[rel],
                                       "windows": e["on_disk"]})
        if e["kind"] == "compressed":
            if not e["attrs"] & stat.FILE_ATTRIBUTE_COMPRESSED:
                mismatch_notes.append({"path": rel, "what": "not compressed", "expected": "compressed",
                                       "windows": hex(e["attrs"])})
            elif e["on_disk"] >= round_up(e["logical"], cluster):
                mismatch_notes.append({"path": rel, "what": "compression saved nothing",
                                       "expected": f"< {round_up(e['logical'], cluster)}", "windows": e["on_disk"]})
        if e["kind"] == "sparse" and not e["attrs"] & stat.FILE_ATTRIBUTE_SPARSE_FILE:
            mismatch_notes.append({"path": rel, "what": "not sparse", "expected": "sparse", "windows": hex(e["attrs"])})
        if e["kind"] == "sparse":
            e["data_bytes"] = sparse_info[rel]["data_bytes"]
        if e["kind"] == "hidden" and not e["attrs"] & stat.FILE_ATTRIBUTE_HIDDEN:
            mismatch_notes.append({"path": rel, "what": "not hidden", "expected": "hidden", "windows": hex(e["attrs"])})
        if e["kind"] == "readonly" and not e["attrs"] & stat.FILE_ATTRIBUTE_READONLY:
            mismatch_notes.append({"path": rel, "what": "not read-only", "expected": "read-only",
                                   "windows": hex(e["attrs"])})
        if e["kind"] == "hardlink" and e["nlink"] < 2:
            mismatch_notes.append({"path": rel, "what": "hard link count", "expected": ">= 2", "windows": e["nlink"]})
    if os.path.isdir(real + "\\compressed-folder"):
        cd = os.lstat(real + "\\compressed-folder").st_file_attributes
        if not cd & stat.FILE_ATTRIBUTE_COMPRESSED:
            mismatch_notes.append({"path": "compressed-folder", "what": "folder not compressed",
                                   "expected": "compressed", "windows": hex(cd)})

    folders = {d: {"logical": 0, "on_disk": 0, "files": 0} for d in sorted(all_dirs)}
    for rel, e in entries.items():
        if not e["counted"] or e["kind"] in ("junction", "symlink"):
            continue
        parts = rel.split("/")[:-1]
        for upto in range(len(parts) + 1):
            f = folders["/".join(parts[:upto])]
            f["logical"] += e["logical"]
            f["on_disk"] += e["on_disk"]
            f["files"] += 1
    for d in empty_dirs:
        folders[d]["kind"] = "empty_dir"
    if counts["compressed_dir"]:
        folders["compressed-folder"]["kind"] = "compressed_dir"

    made = {k: 0 for k in ALL_KINDS}
    for e in entries.values():
        made[e["kind"]] += 1
    made["empty_dir"] = len(empty_dirs)
    made["compressed_dir"] = 1 if counts["compressed_dir"] else 0
    kind_report = {}
    for k in ALL_KINDS:
        if k in skipped:
            kind_report[k] = {"count": 0, "status": skipped[k]}
        elif k != "plain" and k not in wanted:
            kind_report[k] = {"count": 0, "status": "not requested"}
        elif made[k]:
            kind_report[k] = {"count": made[k], "status": "made"}
        else:
            kind_report[k] = {"count": 0, "status": "skipped: none made"}

    root_totals = folders[""]
    manifest = {
        MANIFEST_KEY: 1, "root": real, "seed": seed, "files_requested": files, "cluster": cluster,
        "filesystem": fsname, "kinds": kind_report,
        "files": {rel: entries[rel] for rel in sorted(entries)},
        "folders": folders,
        "outside": {"path": outside_dir, "files": outside_files} if outside_files and "junction" not in skipped
        else None,
        "mismatches": mismatch_notes,
        "totals": {"entries": len(entries), "counted_files": root_totals["files"],
                   "logical": root_totals["logical"], "on_disk": root_totals["on_disk"],
                   "longest_path": max(len(real) + 1 + len(r) for r in entries)},
        "build_seconds": round(time.perf_counter() - started, 2),
    }
    Path(manifest_path).write_bytes((json.dumps(manifest, indent=1) + "\n").encode("ascii"))
    manifest["manifest_path"] = manifest_path
    return manifest


def load_manifest(root):
    return json.loads(Path(os.path.realpath(os.path.abspath(root)) + ".manifest.json").read_text(encoding="ascii"))


def summary(m):
    t = m["totals"]
    facts = (f"{m['filesystem']}, cluster {m['cluster']}, built in {m['build_seconds']} s, {t['entries']} entries, "
             f"{t['logical']:,} B logical, {t['on_disk']:,} B on disk, longest path {t['longest_path']}")
    lines = [f"root {m['root']}", facts]
    for k, v in m["kinds"].items():
        lines.append(f"  {k:15s} {v['count']:6d}  {v['status']}")
    lines.append(f"  by-construction mismatches: {len(m['mismatches'])}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("root")
    b.add_argument("--files", type=int, default=2000)
    b.add_argument("--seed", type=int, default=1)
    b.add_argument("--kinds", help="comma-separated: " + ",".join(KINDS))
    b.add_argument("--allow-under", action="append", default=[])
    c = sub.add_parser("check")
    c.add_argument("root")
    r = sub.add_parser("remove")
    r.add_argument("root")
    r.add_argument("--allow-under", action="append", default=[])
    args = ap.parse_args(argv)
    try:
        if args.cmd == "build":
            kinds = args.kinds.split(",") if args.kinds else None
            print(summary(build(args.root, args.files, args.seed, kinds, args.allow_under)))
        elif args.cmd == "remove":
            print("removed" if remove(args.root, args.allow_under, outside=True) else "nothing to remove")
        else:
            import checktree
            diffs = checktree.check(checktree.reference_scan(args.root), load_manifest(args.root))
            print(f"{len(diffs)} differences")
            for d in diffs[:20]:
                print(" ", d.encode("ascii", "backslashreplace").decode("ascii"))
            return 1 if diffs else 0
    except UnsafeRoot as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
