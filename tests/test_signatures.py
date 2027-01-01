"""The signature table (latheport/signatures.py): one small hand-made sample per table entry, each failing when
its entry is taken out of the table; short, empty, random and damaged files give None without raising."""

import bz2
import gzip
import io
import lzma
import random
import struct
import uuid
import zipfile
import zlib

import pytest

from latheport import signatures
from latheport.formats import FORMATS
from latheport.signatures import sniff

P = struct.pack
Z = b"\x00"


def pad(data, n=64):
    return data + Z * max(0, n - len(data))


def tiff(make=None, dng=False, big=False, order="<"):
    """A TIFF whose first directory has a width tag, optionally Make (271) and DNGVersion (50706)."""
    e = order
    entries = [(256, 3, 1, P(e + "HH", 1, 0))]
    extra = b""
    if make:
        entries.append((271, 2, len(make), None))
    if dng:
        entries.append((50706, 1, 4, b"\x01\x04\x00\x00"))
    ifd_end = 8 + 2 + 12 * len(entries) + 4
    out = (b"MM\x00*" if e == ">" else b"II*\x00") + P(e + "I", 8) + P(e + "H", len(entries))
    for tag, typ, cnt, val in entries:
        if val is None:
            val, extra = P(e + "I", ifd_end), make
        out += P(e + "HHI", tag, typ, cnt) + val
    return pad(out + P(e + "I", 0) + extra, 100)


def bmff(brand, compat=()):
    body = b"ftyp" + brand + Z * 4 + b"".join(compat)
    return P(">I", len(body) + 4) + body + Z * 20


def riff(form):
    return b"RIFF" + P("<I", 100) + form + Z * 100


def ogg(codec):
    return b"OggS\x00\x02" + Z * 20 + b"\x01\x1e" + codec + Z * 40


def zipped(entries, first_stored=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            kind = zipfile.ZIP_STORED if first_stored and name == "mimetype" else zipfile.ZIP_DEFLATED
            z.writestr(zipfile.ZipInfo(name), data, compress_type=kind)
    return buf.getvalue()


def ole(streams=(), clsid=None, word_flags=None):
    """A minimal compound file: header, one FAT sector, one directory sector (root plus up to 3 entries), and a
    4096-byte WordDocument stream when word_flags is given."""
    hdr = bytearray(512)
    hdr[0:8] = bytes.fromhex("D0CF11E0A1B11AE1")
    struct.pack_into("<HHHHH", hdr, 24, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<IIIIIIIII", hdr, 40, 0, 1, 1, 0, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE, 0)
    hdr[76:80] = P("<I", 0)
    hdr[80:512] = b"\xff" * 432
    fat = bytearray(b"\xff" * 512)
    fat[0:8] = P("<II", 0xFFFFFFFD, 0xFFFFFFFE)
    data = b""
    if word_flags is not None:
        for k in range(2, 10):
            struct.pack_into("<I", fat, 4 * k, k + 1 if k < 9 else 0xFFFFFFFE)
        data = bytearray(4096)
        struct.pack_into("<H", data, 10, word_flags)
    names = ["Root Entry", *streams]
    directory = bytearray(512)
    for i, name in enumerate(names):
        e = bytearray(128)
        raw = name.encode("utf-16-le")
        e[:len(raw)] = raw
        struct.pack_into("<H", e, 64, len(raw) + 2)
        e[66] = 5 if i == 0 else 2
        e[67] = 1
        e[68:80] = b"\xff" * 12
        if i == 0 and clsid:
            e[80:96] = uuid.UUID(clsid).bytes_le
        word = name == "WordDocument" and word_flags is not None
        struct.pack_into("<I", e, 116, 2 if word else 0xFFFFFFFE)
        struct.pack_into("<Q", e, 120, 4096 if word else 0)
        directory[i * 128:(i + 1) * 128] = e
    return bytes(hdr) + bytes(fat) + bytes(directory) + bytes(data)


def xar(name):
    toc = zlib.compress(f"<xar><toc><file><name>{name}</name></file></toc></xar>".encode())
    return b"xar!" + P(">HHQQI", 28, 1, len(toc), 200, 1) + toc


def tarblock():
    return b"a.txt".ljust(257, b"\x00") + b"ustar\x00" + Z * 300


def dbf(version):
    return bytes([version, 99, 1, 1]) + P("<IHH", 5, 65, 10) + Z * 20 + b"NAME".ljust(32, b"\x00") + b"\r" + Z * 20


def palm(version=None):
    data = bytearray(300)
    data[60:68] = b"BOOKMOBI"
    if version is not None:
        struct.pack_into(">I", data, 78, 100)
        data[116:120] = b"MOBI"
        struct.pack_into(">I", data, 152, version)
    return bytes(data)


def pcx():
    return pad(b"\x0a\x05\x01\x08" + P("<HHHH", 0, 0, 9, 9), 128)


def ico(kind):
    return b"\x00\x00" + P("<HH", kind, 1) + b"\x10\x10\x00\x00" + P("<HHII", 1, 32, 100, 22) + Z * 100


def asf(guid=b""):
    return bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C") + Z * 30 + guid + Z * 30


def far(offset, mark, size=None):
    """A file of zeros with mark at offset (negative: from the end, with the file size given)."""
    if offset < 0:
        return Z * ((size or 1000) + offset) + mark + Z * (-offset - len(mark))
    return Z * offset + mark + Z * 100


def zipx():
    """A zip whose first entry uses compression method 95 (xz), which marks a WinZip-extended archive."""
    data = bytearray(zipped([("a.txt", "hi")]))
    struct.pack_into("<H", data, 8, 95)
    return bytes(data)


def ct(*kinds):
    return "<Types>" + "".join(f'<Override ContentType="application/{k}"/>' for k in kinds) + "</Types>"


def ooxml(kind):
    return zipped([("[Content_Types].xml", ct(kind)), ("x/y.xml", "<a/>")])


def mime(kind):
    return zipped([("mimetype", kind), ("content.xml", "<a/>")], first_stored=True)


def xml(root, decl=True, extra=""):
    return (('<?xml version="1.0"?>\n' if decl else "") + extra + f"<{root}>\n</{root}>\n").encode()


CASES = [
    # images
    ("png", pad(b"\x89PNG\r\n\x1a\n")), ("jpg", pad(b"\xff\xd8\xff\xe0")), ("gif", pad(b"GIF87a")),
    ("gif", pad(b"GIF89a")), ("bmp", pad(b"BM" + P("<IHHII", 1000, 0, 0, 54, 40))),
    ("tiff", tiff()), ("tiff", tiff(order=">")),
    ("tiff", pad(b"II+\x00\x08\x00\x00\x00" + P("<Q", 16))), ("tiff", pad(b"MM\x00+\x00\x08\x00\x00" + P(">Q", 16))),
    ("dng", tiff(dng=True)), ("nef", tiff(make=b"NIKON CORPORATION\x00")), ("arw", tiff(make=b"SONY\x00")),
    ("orf", tiff(make=b"OLYMPUS IMAGING CORP.\x00")), ("orf", tiff(make=b"OM DIGITAL SOLUTIONS\x00")),
    ("cr2", pad(b"II*\x00" + P("<I", 16) + b"CR\x02\x00", 100)),
    ("rw2", pad(b"IIU\x00")), ("orf", pad(b"IIRO")), ("orf", pad(b"IIRS")), ("orf", pad(b"MMOR")),
    ("raf", pad(b"FUJIFILMCCD-RAW 0201")), ("ico", ico(1)), ("cur", ico(2)), ("psd", pad(b"8BPS\x00\x01")),
    ("jp2", pad(b"\x00\x00\x00\x0cjP  \r\n\x87\n")), ("jp2", pad(b"\xff\x4f\xff\x51")), ("jxl", pad(b"\xff\x0a")),
    ("jxl", pad(b"\x00\x00\x00\x0cJXL \r\n\x87\n")), ("pcx", pcx()), ("dds", pad(b"DDS " + P("<I", 124))),
    ("ppm", pad(b"P6\n2 2\n255\n")), ("qoi", pad(b"qoif")), ("icns", pad(b"icns")), ("sgi", pad(b"\x01\xda\x01\x01")),
    ("emf", pad(b"\x01\x00\x00\x00" + Z * 36 + b" EMF")), ("wmf", pad(b"\xd7\xcd\xc6\x9a")),
    ("wmf", pad(b"\x01\x00\x09\x00\x00\x03")), ("wmf", pad(b"\x02\x00\x09\x00\x00\x03")),
    ("exr", pad(b"\x76\x2f\x31\x01")), ("hdr", pad(b"#?RADIANCE\n")), ("hdr", pad(b"#?RGBE\n")),
    ("xcf", pad(b"gimp xcf v003\x00")), ("eps", pad(b"\xc5\xd0\xd3\xc6")),
    ("eps", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 1 1\n"),
    ("wav", riff(b"WAVE")), ("avi", riff(b"AVI ")), ("webp", riff(b"WEBP")), ("cdr", riff(b"CDR5")),
    ("tga", far(-18, b"TRUEVISION-XFILE.\x00")),
    # video, audio
    ("mp4", bmff(b"isom")), ("heic", bmff(b"heic")), ("heic", bmff(b"heix")), ("heic", bmff(b"hevc")),
    ("heic", bmff(b"heim")), ("heic", bmff(b"heis")), ("heic", bmff(b"hevm")), ("heic", bmff(b"hevs")),
    ("heic", bmff(b"mif1")), ("heic", bmff(b"msf1")), ("avif", bmff(b"avif")), ("avif", bmff(b"avis")),
    ("avif", bmff(b"mif1", (b"miaf", b"avif"))), ("cr3", bmff(b"crx ")), ("jp2", bmff(b"jp2 ")),
    ("mov", bmff(b"qt  ")), ("m4a", bmff(b"M4A ")), ("m4b", bmff(b"M4B ")), ("f4v", bmff(b"F4V ")),
    ("3g2", bmff(b"3g2a")), ("3g2", bmff(b"3g2b")), ("3g2", bmff(b"3g2c")), ("m4v", bmff(b"M4V ")),
    ("m4v", bmff(b"M4VH")), ("m4v", bmff(b"M4VP")), ("3gp", bmff(b"3gp4")), ("3gp", bmff(b"3ge6")),
    ("3gp", bmff(b"3gg6")),
    ("mkv", pad(b"\x1a\x45\xdf\xa3\x9f\x42\x82\x88matroska")), ("webm", pad(b"\x1a\x45\xdf\xa3\x9f\x42\x82\x84webm")),
    ("asf", asf()), ("wmv", asf(bytes.fromhex("C0EF19BC4D5BCF11A8FD00805F5C442B"))),
    ("wma", asf(bytes.fromhex("409E69F84D5BCF11A8FD00805F5C442B"))), ("flv", pad(b"FLV\x01\x05")),
    ("mpg", pad(b"\x00\x00\x01\xba")), ("mpg", pad(b"\x00\x00\x01\xb3")),
    ("ts", bytes(0x47 if i in (0, 188, 376) else 0 for i in range(400))),
    ("ts", bytes(0x47 if i in (4, 196, 388) else 0 for i in range(400))),
    ("rm", pad(b".RMF")), ("mxf", pad(bytes.fromhex("060E2B34020501010D010201"))), ("mp3", pad(b"ID3\x04\x00")),
    ("mp3", pad(b"\xff\xfb\x90\x00")), ("mp2", pad(b"\xff\xfd\x90\x00")), ("aac", pad(b"\xff\xf1\x50\x80")),
    ("flac", pad(b"fLaC")), ("ogg", ogg(b"\x7fFLAC")), ("opus", ogg(b"OpusHead")), ("ogv", ogg(b"\x80theora")),
    ("ogv", ogg(b"\x01video")), ("aiff", pad(b"FORM" + P(">I", 50) + b"AIFF")),
    ("aiff", pad(b"FORM" + P(">I", 50) + b"AIFC")), ("ac3", pad(b"\x0b\x77\x00\x00\x00\x40")),
    ("amr", pad(b"#!AMR\n")), ("amr", pad(b"#!AMR-WB\n")), ("wv", pad(b"wvpk")), ("caf", pad(b"caff")),
    ("au", pad(b".snd" + P(">I", 24))), ("ape", pad(b"MAC ")), ("dsf", pad(b"DSD ")),
    ("dff", pad(b"FRM8" + P(">Q", 100) + b"DSD ")),
    # documents, ebooks
    ("pdf", pad(b"%PDF-1.7\n")), ("rtf", pad(b"{\\rtf1\\ansi")), ("wpd", pad(b"\xffWPC")), ("djvu", pad(b"AT&TFORM")),
    ("ps", b"%!PS-Adobe-3.0\n%%Pages: 1\n"), ("lit", pad(b"ITOLITLS")), ("lrf", pad(b"L\x00R\x00F\x00\x00\x00")),
    ("rb", pad(Z * 6 + b"NUVO")), ("tcr", pad(b"!!8-Bit!!")), ("snb", pad(b"SNBP000B")), ("chm", pad(b"ITSF")),
    ("mobi", palm(6)), ("azw3", palm(8)), ("mobi", palm()), ("pdb", pad(Z * 60 + b"TEXtREAd")),
    ("pdb", pad(Z * 60 + b"zTXTGPlm")), ("pdb", pad(Z * 60 + b"PNRdPPrs")),
    # data, 3D, CAD
    ("sqlite", pad(b"SQLite format 3\x00")), ("plist", pad(b"bplist00")), ("dcm", Z * 128 + b"DICM" + Z * 20),
    ("stl", Z * 80 + P("<I", 1) + Z * 50), ("ply", pad(b"ply\nformat ascii 1.0\n")),
    ("ply", pad(b"ply\r\nformat ascii 1.0\r\n")), ("glb", pad(b"glTF" + P("<I", 2))),
    ("fbx", pad(b"Kaydara FBX Binary  \x00")), ("blend", pad(b"BLENDER-v300")), ("usd", pad(b"PXR-USDC")),
    ("abc", pad(b"Ogawa\xff")), ("3ds", pad(b"MM" + P("<I", 20) + b"\x02\x00\x0a\x00\x00\x00\x03\x00")),
    ("step", pad(b"ISO-10303-21;\n")), ("dxf", pad(b"AutoCAD Binary DXF\r\n\x1a\x00")),
    # fonts
    ("ttf", pad(b"\x00\x01\x00\x00" + P(">HHHH", 10, 128, 3, 32))), ("ttf", pad(b"true" + P(">HHHH", 10, 128, 3, 32))),
    ("otf", pad(b"OTTO" + P(">HHHH", 10, 128, 3, 32))), ("woff", pad(b"wOFF\x00\x01\x00\x00")),
    ("woff2", pad(b"wOF2")), ("ttc", pad(b"ttcf\x00\x01\x00\x00")),
    # archives, disk images
    ("7z", pad(b"7z\xbc\xaf\x27\x1c")), ("rar", pad(b"Rar!\x1a\x07\x00")), ("rar", pad(b"Rar!\x1a\x07\x01\x00")),
    ("gz", gzip.compress(b"hello")), ("tar.gz", gzip.compress(tarblock())), ("bz2", bz2.compress(b"hello")),
    ("tar.bz2", bz2.compress(tarblock())), ("xz", lzma.compress(b"hello")), ("tar.xz", lzma.compress(tarblock())),
    ("zst", pad(b"\x28\xb5\x2f\xfd")), ("lz4", pad(b"\x04\x22\x4d\x18")), ("z", pad(b"\x1f\x9d\x90")),
    ("lzma", pad(b"\x5d\x00\x00\x80\x00" + b"\xff" * 8)), ("tar", tarblock()), ("cab", pad(b"MSCF")),
    ("arj", pad(b"\x60\xea")), ("lzh", pad(b"\x1c\x00-lh5-")), ("wim", pad(b"MSWIM\x00\x00\x00")),
    ("cpio", pad(b"070701")), ("cpio", pad(b"070702")), ("cpio", pad(b"070707")), ("cpio", pad(b"\xc7\x71")),
    ("rpm", pad(b"\xed\xab\xee\xdb")), ("ar", pad(b"!<arch>\nfoo.o/          ")),
    ("deb", pad(b"!<arch>\ndebian-binary   ")), ("xar", xar("Content")), ("pkg", xar("Payload")),
    ("pkg", xar("Distribution")), ("pkg", xar("PackageInfo")), ("crx", pad(b"Cr24")), ("squashfs", pad(b"hsqs")),
    ("squashfs", pad(b"sqsh")), ("vmdk", pad(b"KDMV")), ("vmdk", pad(b"# Disk DescriptorFile\n")),
    ("vdi", pad(b"<<< Oracle VM VirtualBox Disk Image >>>\n")), ("vdi", pad(Z * 64 + b"\x7f\x10\xda\xbe")),
    ("qcow2", pad(b"QFI\xfb")), ("vhd", pad(b"conectix")), ("vhdx", pad(b"vhdxfile")),
    ("apfs", pad(Z * 32 + b"NXSB")),
    ("hfs", far(1024, b"H+")), ("hfs", far(1024, b"HX")), ("udf", far(0x8001, b"BEA01")),
    ("iso", far(0x8001, b"CD001")), ("dmg", far(-512, b"koly")), ("vhd", far(-512, b"conectix")),
    ("dbf", dbf(3)),
    # zip kinds
    ("zip", zipped([("a.txt", "hi")])), ("zipx", zipx()),
("zip", b"PK\x05\x06" + Z * 18), ("zip", pad(b"PK\x07\x08")),
    ("epub", mime("application/epub+zip")), ("odt", mime("application/vnd.oasis.opendocument.text")),
    ("ods", mime("application/vnd.oasis.opendocument.spreadsheet")),
    ("odp", mime("application/vnd.oasis.opendocument.presentation")),
    ("odg", mime("application/vnd.oasis.opendocument.graphics")), ("hwpx", mime("application/hwp+zip")),
    ("docm", ooxml("vnd.ms-word.document.macroEnabled.main+xml")),
    ("dotx", ooxml("vnd.openxmlformats-officedocument.wordprocessingml.template.main+xml")),
    ("docx", ooxml("vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml")),
    ("xlsb", ooxml("vnd.ms-excel.sheet.binary.macroEnabled.main")),
    ("xlsm", ooxml("vnd.ms-excel.sheet.macroEnabled.main+xml")),
    ("xltx", ooxml("vnd.openxmlformats-officedocument.spreadsheetml.template.main+xml")),
    ("xlsx", ooxml("vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")),
    ("pptm", ooxml("vnd.ms-powerpoint.presentation.macroEnabled.main+xml")),
    ("ppsx", ooxml("vnd.openxmlformats-officedocument.presentationml.slideshow.main+xml")),
    ("potx", ooxml("vnd.openxmlformats-officedocument.presentationml.template.main+xml")),
    ("pptx", ooxml("vnd.openxmlformats-officedocument.presentationml.presentation.main+xml")),
    ("vsdx", ooxml("vnd.ms-visio.drawing.main+xml")), ("3mf", ooxml("vnd.ms-package.3dmanufacturing-3dmodel+xml")),
    ("xps", ooxml("vnd.ms-package.xps-fixeddocumentsequence+xml")),
    ("oxps", zipped([("[Content_Types].xml", ct("vnd.ms-package.xps-fixeddocumentsequence+xml")),
                     ("_rels/.rels", '<Relationships Type="http://schemas.openxps.org/oxps/v1.0/x"/>')])),
    ("usdz", zipped([("a.usdc", "x")])), ("usdz", zipped([("a.usda", "x")])), ("usdz", zipped([("a.usd", "x")])),
    ("war", zipped([("WEB-INF/web.xml", "x")])), ("ear", zipped([("META-INF/application.xml", "x")])),
    ("aab", zipped([("BundleConfig.pb", "x")])), ("apk", zipped([("AndroidManifest.xml", "x")])),
    ("vsix", zipped([("extension.vsixmanifest", "x")])), ("nupkg", zipped([("a.nuspec", "x")])),
    ("appx", zipped([("AppxManifest.xml", "x")])), ("appx", zipped([("AppxBundleManifest.xml", "x")])),
    ("whl", zipped([("a-1.dist-info/WHEEL", "x")])), ("ipa", zipped([("Payload/A.app/x", "x")])),
    ("xpi", zipped([("install.rdf", "x")])), ("xpi", zipped([("META-INF/mozilla.rsa", "x")])),
    ("kmz", zipped([("doc.kml", "x")])), ("fbz", zipped([("book.fb2", "x")])), ("pmlz", zipped([("book.pml", "x")])),
    ("txtz", zipped([("index.txt", "x")])), ("cdr", zipped([("content/riffData.cdr", "x")])),
    ("key", zipped([("index.apxl", "x")])), ("key", zipped([("Index/Slide-1.iwa", "x")])),
    ("numbers", zipped([("Index/Tables/DataList-1.iwa", "x")])),
    ("numbers", zipped([("Index/CalculationEngine.iwa", "x")])), ("pages", zipped([("Index/Document.iwa", "x")])),
    ("jar", zipped([("META-INF/MANIFEST.MF", "x")])),
    ("jar", zipped([("big.bin", random.Random(2).randbytes(70000)), ("META-INF/MANIFEST.MF", "x")])),
    # ole kinds
    ("doc", ole(["WordDocument"])), ("dot", ole(["WordDocument"], word_flags=1)),
    ("doc", ole(["WordDocument"], word_flags=0)), ("xls", ole(["Workbook"])), ("xls", ole(["Book"])),
    ("ppt", ole(["PowerPoint Document"])), ("vsd", ole(["VisioDocument"])), ("pub", ole(["Quill"])),
    ("msg", ole(["__properties_version1.0"])), ("hwp", ole(["DocInfo"])),
    ("msi", ole(clsid="000C1084-0000-0000-C000-000000000046")),
    ("msp", ole(clsid="000C1086-0000-0000-C000-000000000046")),
    ("doc", ole(clsid="00020906-0000-0000-C000-000000000046")),
    ("xls", ole(clsid="00020820-0000-0000-C000-000000000046")),
    ("ppt", ole(clsid="64818D10-4F9B-11CF-86EA-00AA00B929E8")),
    # xml and text kinds
    ("svg", xml("svg")), ("svg", xml("svg", decl=False)), ("gpx", xml("gpx")), ("kml", xml("kml")),
    ("ttml", xml("tt")), ("smi", xml("SAMI")), ("fb2", xml("FictionBook")), ("dae", xml("COLLADA")),
    ("plist", xml("plist", extra='<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "x">\n')),
    ("html", xml("html")), ("xml", xml("config")),
    ("dbk", xml("book", extra='<!DOCTYPE book PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("article", extra='<!DOCTYPE article PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("chapter", extra='<!DOCTYPE chapter PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("set", extra='<!DOCTYPE set PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("part", extra='<!DOCTYPE part PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("reference", extra='<!DOCTYPE reference PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("refentry", extra='<!DOCTYPE refentry PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("dbk", xml("section", extra='<!DOCTYPE section PUBLIC "-//OASIS//DTD DocBook XML V4.5//EN" "x">\n')),
    ("vcf", b"BEGIN:VCARD\nVERSION:3.0\nEND:VCARD\n"), ("ics", b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"),
    ("vtt", b"WEBVTT\n\n00:00.000 --> 00:01.000\nhi\n"), ("smi", b"<SAMI>\n<BODY>\n"),
    ("yaml", b"%YAML 1.2\n---\na: 1\n"), ("usd", b"#usda 1.0\n(\n)\n"), ("xpm", b"/* XPM */\nstatic char *a[] = {\n"),
    ("tex", b"\\documentclass{article}\n\\begin{document}\n"), ("tex", b"\\documentstyle[12pt]{article}\n"),
    ("org", b"#+TITLE: notes\n* one\n"), ("html", b"<!DOCTYPE html>\n<title>x</title>\n"), ("html", b"<html><p>hi"),
    ("html", b"<head><title>x</title>"), ("html", b"<body>hi</body>"), ("html", b"<script type='text/javascript'>\n"),
    ("ass", b"[Script Info]\nScriptType: v4.00+\n"), ("ssa", b"[Script Info]\nScriptType: v4.00\n[V4 Styles]\n"),
    ("srt", b"1\r\n00:00:01,000 --> 00:00:02,000\r\nhi\r\n"), ("sbv", b"0:00:01.000,0:00:02.000\nhi\n"),
    ("sub", b"{1}{25}text|more\n"), ("stl", b"solid cube\n facet normal 0 0 1\n"),
    ("obj", b"# cube\nv 0 0 0\nv 1 0 0\nv 1 1 0\nf 1 2 3\n"), ("off", b"OFF\n3 1 0\n0 0 0\n"),
    ("dxf", b"  0\nSECTION\n  2\nHEADER\n"), ("iges", b"x" * 72 + b"S      1\n"),
    ("brep", b"DBRep_DrawableShape\n\nCASCADE Topology V1\n"), ("xbm", b"#define a_width 8\n#define a_height 8\n"),
    ("geojson", b'{"type": "FeatureCollection", "features": []}'),
    ("gltf", b'{"asset": {"generator": "x", "version": "2.0"}, "scenes": []}'),
    ("ipynb", b'{"cells": [{"cell_type": "code", "source": []}], "nbformat": 4}'),
    ("mht", (b'From: <Saved by Blink>\nSnapshot-Content-Location: http://x\nSubject: t\nMIME-Version: 1.0\n'
             b'Content-Type: multipart/related; boundary="b"\n\n--b\nContent-Type: text/html\n'
             b'Content-Location: http://x\n\n<html>')),
    ("eml", b"Received: from x\nFrom: a@b.c\nSubject: hi\n\nbody\n"),
]
for _v in sorted(signatures._DBF_VERSIONS - {3}):
    CASES.append(("dbf", dbf(_v)))
# Visual FoxPro: the 263-byte backlink follows the terminator, so the header's last byte is not 0x0D
CASES.append(("dbf", bytes([0x30, 126, 12, 7]) + P("<IHH", 5, 32 + 32 + 1 + 263, 10) + Z * 20
              + b"NAME".ljust(32, b"\x00") + b"\r" + Z * 263 + Z * 20))


def written(tmp_path, data, name="sample"):
    path = tmp_path / name
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("n", range(len(CASES)), ids=[f"{i}-{fmt}" for i, (fmt, _) in enumerate(CASES)])
def test_a_sample_is_told_apart_by_its_signature(tmp_path, n):
    fmt, data = CASES[n]
    assert sniff(written(tmp_path, data)) == fmt


def test_every_format_is_covered_or_left_out():
    covered = {fmt for fmt, _ in CASES}
    assert covered <= set(FORMATS)
    assert set(FORMATS) - covered == set(signatures.LEFT_OUT)


def test_a_wrong_extension_makes_no_difference(tmp_path):
    assert sniff(written(tmp_path, ooxml("vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"),
                         "photo.png")) == "docx"


def test_empty_short_and_random_files_give_none(tmp_path):
    rng = random.Random(7)
    for data in (b"", b"\x00", b"PK", b"\xff\xd8", b"%PD", b"\x00" * 3, rng.randbytes(5000), rng.randbytes(37),
                 b"hello world, this is plain prose\n" * 50, b"a,b,c\n1,2,3\n"):
        assert sniff(written(tmp_path, data)) is None, data[:12]


def test_a_missing_file_and_a_folder_give_none(tmp_path):
    assert sniff(tmp_path / "nothing") is None
    assert sniff(tmp_path) is None


@pytest.mark.parametrize("cut", [1, 5, 11, 30, 100, 300])
def test_damaged_files_never_raise(tmp_path, cut):
    for fmt, data in CASES:
        sniff(written(tmp_path, data[:cut]))
        sniff(written(tmp_path, data[:len(data) // 2] + random.Random(cut).randbytes(30)))


def test_a_large_file_is_not_read_whole(tmp_path, monkeypatch):
    path = written(tmp_path, b"\x89PNG\r\n\x1a\n" + Z * 3_000_000)
    reads = []
    real = io.open

    def spy(file, mode="r", *args, **kw):
        f = real(file, mode, *args, **kw)
        if str(file) == str(path):
            read = f.read
            f.read = lambda n=-1: (reads.append(n), read(n))[1]
        return f
    monkeypatch.setattr("builtins.open", spy)
    assert sniff(path) == "png"
    assert reads and max(reads) <= 65536 and all(n >= 0 for n in reads)


# detect() for files with no extension: the table, then plain text (json, csv, tsv, txt), and never puremagic
@pytest.mark.parametrize(("data", "want"), [
    (b'{"a": [1, 2, {"b": null}]}', "json"),
    (b'\xef\xbb\xbf[1, 2, 3]\n', "json"),
    (b"id,name,amount\n1,Ann,3.5\n2,\"Bo, Jr\",4\n", "csv"),
    (b"ID;Name;Amount\r\n1;caf\xc3\xa9;-1.2\r\n2;b;3\r\n", "csv"),
    (b"a\tb\tc\n1\t2\t3\n", "tsv"),
    (b"# Title\n\nSome *words* here.\n", "txt"),
    (b"1 failed, 68 passed in 43s\n2 failed, 30 passed in 8s\n", "txt"),  # one comma a line is not a table
    (b'{"cut": [1, 2', "txt"),  # looks like JSON, does not parse
    (b"caf\xe9 cr\xe8me in Windows-1252\n", "txt"),
    ("utf-16 text\n".encode("utf-16"), "txt"),
    (b"\x00\x01\x02binary\x00" * 40, "bin"),
    (b"\x01\x02\x03\x04\x05\x06\x07" * 40, "bin"),
])
def test_files_without_an_extension_fall_back_to_text_kinds(tmp_path, data, want):
    from latheport.detect import detect
    assert detect(written(tmp_path, data, "noext")) == want


def test_a_cut_utf8_character_at_the_end_of_the_head_is_still_text(tmp_path):
    """U+1040 is E1 81 80: cut after two bytes, the head ends in 0x81, which Windows-1252 can't decode either, so
    only forgiving the cut character keeps it text."""
    from latheport.detect import TEXT_HEAD, detect
    data = b"x" * (TEXT_HEAD - 2) + "\u1040".encode() + b" more\n"
    assert data[TEXT_HEAD - 2:TEXT_HEAD] == b"\xe1\x81"
    assert detect(written(tmp_path, data, "noext")) == "txt"


def test_nul_bytes_past_the_first_4_kb_still_make_it_binary(tmp_path):
    from latheport.detect import detect
    assert detect(written(tmp_path, b"plain words " * 500 + b"\x00" * 64, "noext")) == "bin"


def test_detect_does_not_use_puremagic(tmp_path, monkeypatch):
    """A stand-in puremagic in sys.modules records any use (an import hook would miss it once PySide6 has replaced
    __import__ with its own)."""
    import sys
    import types

    from latheport.detect import detect
    used = []
    fake = types.ModuleType("puremagic")
    fake.__getattr__ = lambda name: used.append(name) or (lambda *a, **kw: [])
    monkeypatch.setitem(sys.modules, "puremagic", fake)
    for data in (b"\x01\x02\x03\x04" * 50, b"plain words\n", *(data for fmt, data in CASES[:40])):
        assert detect(written(tmp_path, data, "noext")) in set(FORMATS) | {"bin"}
    assert used == []
