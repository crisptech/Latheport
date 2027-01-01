"""Kinds: the one colour a file gets on Space's map.

kind_of(name) is one dict lookup on the lower-cased extension. The table is built once from what Latheport already
knows (formats.FORMATS and formats.ALIASES, by category), then adds only what formats.py has no reason to list
(programs, system files, a few more media types). head, the first bytes, is looked at only when the name has no
extension or an unknown one, through signatures.py.

Decisions:
  - 3D models and CAD are "other": they are neither pictures nor documents on a map of what fills a drive.
  - Fonts are "system": they live in system folders and nobody opens them.
  - Disk images (.iso .vhdx .vmdk .img, .wim, .dmg ...) are "archives": like a zip, they are one file packing many.
  - Installers and packages that run or install something (.msi .msp .pkg .appx .msix .apk .ipa .deb .rpm .jar
    .vsix .whl ...) are "programs", though formats.py files them under Archive.
  - Text, source code, data files (json, xml, csv, sql) and subtitles are "documents".
  - Databases (.sqlite .db .mdb) and unfinished downloads (.part .crdownload .tmp) are "other".
  - .ts is video (MPEG transport stream, as formats.py says) but .d.ts is TypeScript, so it is a document.
"""

from __future__ import annotations

from .. import formats, signatures

VIDEO, PICTURES, SOUND, DOCUMENTS, ARCHIVES, PROGRAMS, SYSTEM, OTHER = (
    "video", "pictures", "sound", "documents", "archives", "programs", "system", "other")
KINDS = (VIDEO, PICTURES, SOUND, DOCUMENTS, ARCHIVES, PROGRAMS, SYSTEM, OTHER)

_BY_CATEGORY = {
    "Image": PICTURES, "Medical": PICTURES, "Video": VIDEO, "Audio": SOUND, "Subtitle": DOCUMENTS,
    "Document": DOCUMENTS, "Spreadsheet": DOCUMENTS, "Presentation": DOCUMENTS, "Drawing": DOCUMENTS,
    "Ebook": DOCUMENTS, "Comic": ARCHIVES, "Email": DOCUMENTS, "Map": DOCUMENTS, "Data": DOCUMENTS,
    "Markup": DOCUMENTS, "Font": SYSTEM, "Archive": ARCHIVES, "3D model": OTHER, "CAD": OTHER,
    "Folder": OTHER, "Other": OTHER,
}

# formats.py files these under Archive (or Ebook), but they install or run something
_PROGRAM_FORMATS = (
    "msi", "msp", "pkg", "appx", "msix", "apk", "aab", "ipa", "deb", "rpm", "jar", "war", "ear", "xpi", "vsix",
    "nupkg", "whl", "crx",
)

_EXTRA = {
    PROGRAMS: "exe com bat cmd ps1 vbs vbe wsf scr app appimage msu pyc pyd",
    SYSTEM: ("dll sys drv ocx cpl mui cat inf manifest etl evtx dmp pf mum lnk ani theme msstyles efi "
             "reg pol nls vxd"),
    VIDEO: "wtv ogm mpe m2t vro bik ivf y4m mjpeg dvr-ms mod tod trp rec",
    SOUND: "mid midi weba mpc tta ra spx aifc dts eac3 mogg opus oga ogg mpga wave voc 8svx s3m xm it",
    PICTURES: "pef srw rwl 3fr kdc mrw x3f raw psb kra ora afphoto sketch pnm pgm pbm jfif jpeg jpe webp heif",
    DOCUMENTS: ("odf odt sql rtf tex bib log md mdx srt py js mjs cjs jsx tsx css scss less c h cpp hpp cc cs go rs "
                "java kt swift php rb pl lua sh bash zsh vue svelte yml toml lock gradle cmake makefile diff patch "
                "one onetoc2 gdoc gsheet gslides ppsm potm xlsb xlam docb csv sgml"),
    ARCHIVES: "ace sit sitx lzo zpaq arc pak sz tgz tbz2 txz tzst bz gzip bzip2 7zip",
    OTHER: ("sqlite sqlite3 db db3 mdb accdb ldf mdf ndf bak part crdownload download tmp temp swp dat bin "
            "pyo class o lib a ilk exp idb"),
}

# a last extension that, with the one before it, makes something else (".d.ts" is TypeScript, not video)
_DOUBLE = {"d.ts": DOCUMENTS}
for _multi in formats.MULTI_EXT:
    _DOUBLE[_multi] = ARCHIVES
_DOUBLE_LAST = frozenset(key.rpartition(".")[2] for key in _DOUBLE)

# an unfinished download keeps the name of what it will be: it is not that yet
_PARTIAL = frozenset({"part", "crdownload", "download", "tmp", "temp", "!ut", "partial", "opdownload"})


def _build() -> dict[str, str]:
    table: dict[str, str] = {}
    for ext, (category, _label) in formats.FORMATS.items():
        if "." not in ext:
            table[ext] = _BY_CATEGORY.get(category, OTHER)
    for ext in _PROGRAM_FORMATS:
        table[ext] = PROGRAMS
    for alias, target in formats.ALIASES.items():
        if "." in alias or target not in formats.FORMATS or alias in table:
            continue
        got = table.get(target)
        if got:
            table[alias] = got
    for kind, names in _EXTRA.items():
        for ext in names.split():
            table.setdefault(ext, kind)
    for ext in _PARTIAL:
        table[ext] = OTHER
    for ext in ("sqlite", "sqlite3", "db3"):  # formats.py files databases under Data
        table[ext] = OTHER
    table["ts"] = VIDEO  # MPEG-TS (formats.py); .d.ts is handled by _DOUBLE
    return table


_TABLE = _build()
_KIND_OF_FORMAT = {
    fmt: _TABLE.get(fmt) or _BY_CATEGORY.get(cat, OTHER) for fmt, (cat, _label) in formats.FORMATS.items()
}
_KIND_OF_FORMAT.update({fmt: PROGRAMS for fmt in _PROGRAM_FORMATS if fmt in formats.FORMATS})


def _from_head(head: bytes) -> str | None:
    try:
        fmt = signatures._scan("", head, len(head)) or signatures._text(head)
    except Exception:  # noqa: BLE001 - a damaged head is simply unknown
        return None
    return _KIND_OF_FORMAT.get(fmt) if fmt else None


def kind_of(name: str, head: bytes | None = None) -> str:
    """One of KINDS for a file name (just the name, not a path). head, the file's first bytes, is used
    only when the name gives nothing."""
    lowered = name.lower()
    dot = lowered.rfind(".")
    if dot > 0:
        ext = lowered[dot + 1:]
        if ext in _DOUBLE_LAST:
            second = lowered.rfind(".", 0, dot)
            if second >= 0:
                got = _DOUBLE.get(lowered[second + 1:])
                if got:
                    return got
        got = _TABLE.get(ext)
        if got:
            return got
    if head:
        got = _from_head(head)
        if got:
            return got
    return OTHER
