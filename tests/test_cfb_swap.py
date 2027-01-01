"""Compound files (.msg, .msi, and the class check in detect) are read by packport.cfb, and olefile is gone.

The version 4 files (4096-byte sectors) are built here from [MS-CFB], so the readers are judged on files the
reader's own author did not write. When olefile is still installed it is a second opinion, never a need."""

import ast
import hashlib
import struct
import sys
import uuid
from pathlib import Path

import pytest

from latheport.converters import archives, email
from latheport.detect import detect
from latheport.errors import ConversionError
from latheport.safety import Budget

ENDCHAIN, FATSECT, FREE = 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF
MSI = uuid.UUID("000C1084-0000-0000-C000-000000000046").bytes_le
MSP = uuid.UUID("000C1086-0000-0000-C000-000000000046").bytes_le
FILETIME = (1_792_000_000 * 10_000_000) + 116_444_736_000_000_000  # 2026-10-15


def cfb_bytes(streams: dict[str, bytes], version: int = 3, clsid: bytes = b"\0" * 16) -> bytes:
    """A compound file, version 3 (512-byte sectors) or 4 (4096): streams under 4096 bytes in the mini stream,
    storages from the 'a/b' parts of a name, the FAT in as many sectors as it takes."""
    ss = 512 if version == 3 else 4096
    per = ss // 4
    nodes = [{"name": "Root Entry", "type": 5, "kids": [], "data": b""}]
    index = {"": 0}
    for full in sorted(streams):
        parts = full.split("/")
        for i in range(1, len(parts)):
            key = "/".join(parts[:i])
            if key not in index:
                index[key] = len(nodes)
                nodes.append({"name": parts[i - 1], "type": 1, "kids": [], "data": b""})
                nodes[index["/".join(parts[:i - 1])]]["kids"].append(index[key])
        index[full] = len(nodes)
        nodes.append({"name": parts[-1], "type": 2, "kids": [], "data": streams[full]})
        nodes[index["/".join(parts[:-1])]]["kids"].append(index[full])
    mini, minifat = b"", []
    for n in nodes:
        if n["type"] == 2 and len(n["data"]) < 4096:
            count = max(1, -(-len(n["data"]) // 64))
            n["start"] = len(mini) // 64
            minifat += [len(minifat) + i + 1 for i in range(count - 1)] + [ENDCHAIN]
            mini += n["data"].ljust(count * 64, b"\0")
    sectors: list[bytes] = []
    fat: list[int] = []

    def add(data: bytes, pad: bytes = b"\0") -> int:
        start, count = len(sectors), max(1, -(-len(data) // ss))
        for i in range(count):
            sectors.append(data[i * ss:(i + 1) * ss].ljust(ss, pad))
        fat.extend([start + i + 1 for i in range(count - 1)] + [ENDCHAIN])
        return start

    for n in nodes:
        if n["type"] == 2 and len(n["data"]) >= 4096:
            n["start"] = add(n["data"])
    nodes[0]["start"], nodes[0]["data"] = (add(mini), mini) if mini else (ENDCHAIN, b"")
    minifat_start = add(struct.pack(f"<{len(minifat)}I", *minifat), b"\xff") if minifat else ENDCHAIN
    minifat_count = len(sectors) - minifat_start if minifat else 0
    for n in nodes:  # a storage's children: the first is its child, the rest a right-sibling chain
        kids = sorted(n["kids"], key=lambda k: (len(nodes[k]["name"]), nodes[k]["name"].upper()))
        n["child"] = kids[0] if kids else FREE
        for a, b in zip(kids, kids[1:] + [FREE], strict=False):
            nodes[a]["right"] = b
    entry = struct.Struct("<64sHBBIII16sIQQIQ")
    entries = b""
    for i, n in enumerate(nodes):
        name = n["name"].encode("utf-16-le") + b"\0\0"
        entries += entry.pack(name, len(name), n["type"], 1, FREE, n.get("right", FREE), n["child"],
                              clsid if i == 0 else b"\0" * 16, 0, 0, 0,
                              n.get("start", 0) if n["type"] != 1 else 0, len(n["data"]))
    while len(entries) % ss:
        entries += entry.pack(b"", 0, 0, 0, FREE, FREE, FREE, b"\0" * 16, 0, 0, 0, 0, 0)
    dir_start = add(entries)
    dir_sectors = len(sectors) - dir_start
    nfat = 1
    while len(sectors) + nfat > nfat * per:
        nfat += 1
    fat_start = len(sectors)
    fat += [FATSECT] * nfat
    fat += [FREE] * (nfat * per - len(fat))
    for i in range(nfat):
        sectors.append(struct.pack(f"<{per}I", *fat[i * per:(i + 1) * per]))
    difat = [fat_start + i for i in range(nfat)] + [FREE] * (109 - nfat)
    header = struct.pack("<8s16sHHHHH6sIIIIIIIII", bytes.fromhex("d0cf11e0a1b11ae1"), b"\0" * 16, 0x3E, version,
                         0xFFFE, 9 if version == 3 else 12, 6, b"\0" * 6, dir_sectors if version == 4 else 0, nfat,
                         dir_start, 0, 4096, minifat_start, minifat_count, ENDCHAIN, 0) + struct.pack("<109I", *difat)
    return header.ljust(ss, b"\0") + b"".join(sectors)


def utf16(s: str) -> bytes:
    return s.encode("utf-16-le")


ATTACH = "__attach_version1.0_#0000000"
BIG = bytes(range(256)) * 80  # 20,480 bytes, a stream in the regular FAT
MSG = {
    "__substg1.0_0037001F": utf16("Attachments é中"), "__substg1.0_0C1A001F": utf16("Ada"),
    "__substg1.0_0C1F001E": b"ada@example.com\0", "__substg1.0_0E04001F": utf16("Linus"),
    "__substg1.0_0E03001F": utf16("Grace"), "__substg1.0_1000001F": utf16("Body text\r\nline 2"),
    "__substg1.0_10130102": b"<html><body><p>Hi</p><img src='cid:p1'></body></html>",
    "__properties_version1.0": b"\0" * 32 + struct.pack("<IIQ", 0x00390040, 6, FILETIME),
    ATTACH + "0/__substg1.0_37010102": BIG, ATTACH + "0/__substg1.0_3707001F": utf16("big.bin"),
    ATTACH + "0/__substg1.0_370E001F": utf16("application/x-bin"),
    ATTACH + "1/__substg1.0_37010102": b"tiny", ATTACH + "1/__substg1.0_3704001E": b"tiny.txt\0",
    ATTACH + "1/__substg1.0_3712001F": utf16("p1"),
    ATTACH + "2/__substg1.0_3701000D": b"",  # an attached item, not a file
}
PACKAGE = {"䡀SummaryInformation": b"x" * 300, "䡀_StringData": b"hello" * 2000, "notes.txt": b"abc" * 3000,
           "dir/inner.bin": BIG}


def put(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def mail_fields(mail) -> dict:
    return {"headers": mail.headers, "text": mail.text, "html": mail.html,
            "attachments": [(a.name, hashlib.sha256(a.data).hexdigest(), a.mime, a.cid) for a in mail.attachments]}


def extracted(src: Path, dest: Path) -> dict[str, bytes]:
    dest.mkdir()
    archives._extract_msi(src, dest, Budget(dest, src.name), archives._Report())
    return {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file()}


# ---- the readers on files built from the spec

@pytest.mark.parametrize("version", [3, 4])
def test_a_message_reads_the_same_in_either_version(tmp_path, version):
    mail = mail_fields(email._read_msg(put(tmp_path, "m.msg", cfb_bytes(MSG, version))))
    assert mail["headers"]["Subject"] == "Attachments é中"
    assert mail["headers"]["From"] == "Ada <ada@example.com>"
    assert mail["headers"]["To"] == "Linus" and mail["headers"]["Cc"] == "Grace"
    assert "Oct 2026" in mail["headers"]["Date"]
    assert mail["text"] == "Body text\r\nline 2" and "<p>Hi</p>" in mail["html"]
    assert mail["attachments"] == [
        ("big.bin", hashlib.sha256(BIG).hexdigest(), "application/x-bin", ""),
        ("tiny.txt", hashlib.sha256(b"tiny").hexdigest(), "application/octet-stream", "p1")]


def test_both_versions_make_the_same_pages(tmp_path):
    out = {}
    for version in (3, 4):
        src = put(tmp_path, f"m{version}.msg", cfb_bytes(MSG, version))
        for fmt in ("html", "txt"):
            dst = tmp_path / f"m{version}.{fmt}"
            email.mail_convert(src, dst, "msg", fmt)
            out[version, fmt] = dst.read_bytes()
    assert out[3, "html"] == out[4, "html"] and out[3, "txt"] == out[4, "txt"]
    assert b"Attachments" in out[3, "html"]


@pytest.mark.parametrize("version", [3, 4])
def test_a_package_comes_out_stream_for_stream(tmp_path, version):
    got = extracted(put(tmp_path, "p.msi", cfb_bytes(PACKAGE, version, MSI)), tmp_path / "out")
    assert got == {"!SummaryInformation": b"x" * 300, "!_StringData": b"hello" * 2000, "notes.txt": b"abc" * 3000,
                   "dir/inner.bin": BIG}


@pytest.mark.parametrize(("version", "clsid", "kind"), [(3, MSI, "msi"), (4, MSI, "msi"), (3, MSP, "msp"),
                                                         (4, MSP, "msp")], ids=["v3-msi", "v4-msi", "v3-msp", "v4-msp"])
def test_detect_tells_a_package_from_its_class(tmp_path, version, clsid, kind):
    assert detect(put(tmp_path, "noext", cfb_bytes(PACKAGE, version, clsid))) == kind


@pytest.mark.parametrize(("version", "clsid", "kind"), [(3, MSI, "msi"), (4, MSI, "msi"), (3, MSP, "msp"),
                                                         (4, MSP, "msp"), (3, b"\0" * 16, None), (4, b"\0" * 16, None)],
                         ids=["v3-msi", "v4-msi", "v3-msp", "v4-msp", "v3-none", "v4-none"])
def test_the_class_check_itself_reads_the_root_class(tmp_path, version, clsid, kind):
    """detect() has other ways to name a package, so the check in _deeper is asked directly."""
    from latheport.detect import _deeper
    src = put(tmp_path, "p", cfb_bytes(PACKAGE, version, clsid))
    assert _deeper(src, src.read_bytes()[:512]) == kind


def test_detect_does_not_take_other_compound_files_for_packages(tmp_path):
    assert detect(put(tmp_path, "m.msg", cfb_bytes(MSG, 3))) == "msg"
    assert detect(put(tmp_path, "noext2", cfb_bytes({"x": b"1"}, 4))) == "bin"


def test_a_version_4_file_with_two_fat_sectors_reads_whole(tmp_path):
    """5 MB of one stream needs more than the 1,024 entries one 4096-byte FAT sector holds."""
    streams = {"a/b/c": bytes(range(251)) * 20000, "small": b"s" * 100, "mid": b"m" * 5000}
    got = extracted(put(tmp_path, "big.msi", cfb_bytes(streams, 4, MSI)), tmp_path / "out")
    assert got == streams


def test_a_real_installer_package_unpacks(tmp_path):
    """Made by Windows Installer (a version 4 file) with a CAB inside; skipped where it can't be made."""
    from .samples import Samples
    msi = Samples(tmp_path / "samples")("msi")
    if msi is None:
        pytest.skip("Windows Installer is not available")
    got = extracted(msi, tmp_path / "out")
    assert sorted(got) == ["!File", "!_Columns", "!_StringData", "!_StringPool", "!_Tables", "[5]SummaryInformation",
                           "sample/notes.txt"]
    assert detect(put(tmp_path, "noext", msi.read_bytes())) == "msi"


def test_the_writer_here_agrees_with_olefile(tmp_path):
    """Every stream, size and byte of the version 3 and 4 files built above, as olefile reads them."""
    olefile = pytest.importorskip("olefile")
    from packport import cfb
    for version in (3, 4):
        for name, streams in (("m", MSG), ("p", PACKAGE)):
            src = put(tmp_path, f"{name}{version}", cfb_bytes(streams, version, MSI))
            with olefile.OleFileIO(str(src)) as ole, cfb.CompoundFile(str(src)) as ours:
                assert ole.listdir(streams=True, storages=False) == ours.streams()
                for path in ours.streams():
                    assert ole.openstream(path).read() == ours.read(path) == streams["/".join(path)]
                    assert ole.get_size(path) == ours.size(path)


# ---- damaged files fail as damaged

def test_a_cut_short_message_is_refused_in_words(tmp_path):
    whole = cfb_bytes(MSG, 3)
    for cut in (len(whole) // 2, 700):
        with pytest.raises(ConversionError, match="Couldn't read this Outlook message"):
            email._read_msg(put(tmp_path, "cut.msg", whole[:cut]))


def test_something_else_is_not_a_message(tmp_path):
    for data in (b"", bytes(range(256)) * 8):
        with pytest.raises(ConversionError, match="Not an Outlook message"):
            email._read_msg(put(tmp_path, "x.msg", data))
    with pytest.raises(ConversionError, match="holds no message"):
        email._read_msg(put(tmp_path, "empty.msg", cfb_bytes({"nothing": b"x"}, 3)))


def test_a_cut_short_package_is_refused_in_words(tmp_path):
    whole = cfb_bytes(PACKAGE, 4, MSI)
    for cut in (len(whole) - 5000, 5000):
        with pytest.raises(ConversionError, match="damaged"):
            extracted(put(tmp_path, f"cut{cut}.msi", whole[:cut]), tmp_path / f"out{cut}")
    with pytest.raises(ConversionError, match="Couldn't open"):
        extracted(put(tmp_path, "junk.msi", bytes(range(256)) * 8), tmp_path / "outj")


# ---- olefile is not used

def test_nothing_in_latheport_imports_olefile():
    """Read from the source, so a path no test runs counts too."""
    found = []
    for path in sorted(Path(email.__file__).parents[1].rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import) and any(a.name.split(".")[0] == "olefile" for a in node.names):
                found.append(path.name)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "olefile":
                found.append(path.name)
    assert found == []


def test_the_readers_work_with_olefile_unimportable(tmp_path, monkeypatch):
    """None in sys.modules makes any `import olefile` raise (a spy on __import__ would miss it once PySide6 has
    replaced __import__ with its own)."""
    monkeypatch.setitem(sys.modules, "olefile", None)
    msg = put(tmp_path, "m.msg", cfb_bytes(MSG, 4))
    assert email._read_msg(msg).headers["Subject"] == "Attachments é中"
    assert detect(put(tmp_path, "noext", cfb_bytes(PACKAGE, 3, MSI))) == "msi"
    assert extracted(put(tmp_path, "p.msi", cfb_bytes(PACKAGE, 3, MSI)), tmp_path / "out")["notes.txt"] == b"abc" * 3000


# ---- the checks above can fail

def test_a_reader_that_finds_no_streams_fails_those_checks(tmp_path, monkeypatch):
    from packport import cfb
    monkeypatch.setattr(cfb.CompoundFile, "streams", lambda self: [])
    assert email._read_msg(put(tmp_path, "m.msg", cfb_bytes(MSG, 3))).attachments == []  # a good one finds two
    with pytest.raises(AssertionError):
        assert extracted(put(tmp_path, "p.msi", cfb_bytes(PACKAGE, 3, MSI)), tmp_path / "out") == {
            "!SummaryInformation": b"x" * 300, "!_StringData": b"hello" * 2000, "notes.txt": b"abc" * 3000,
            "dir/inner.bin": BIG}
