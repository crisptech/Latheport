"""Reading and writing the Markdown window's files: the text with how it was stored (encoding, byte order mark, line
endings) so a save puts it back the same way; saving atomically (a temporary file in the same folder, then put in
the file's place, so a save that fails halfway leaves the old file whole); crash drafts in Latheport's data folder
(%LOCALAPPDATA%\\Latheport\\drafts, one per file, removed when the file is saved or the change thrown away); and
pictures pasted into a file, saved next to it under a name that is never one already there."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from . import paths
from .textfile import _utf16_without_bom

ENCODING_NAMES = {"utf-8": "UTF-8", "utf-8-sig": "UTF-8 with BOM", "utf-16-le": "UTF-16 LE", "utf-16-be": "UTF-16 BE",
                  "cp1252": "Windows-1252"}
_BOMS = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}
NEWLINE_NAMES = {"\r\n": "CRLF", "\n": "LF", "\r": "CR"}
# What the Markdown window opens (a double-click, Open with, the command line, the notification area's menu): kept
# here, with no Qt, so the one-instance hand-off and defaults.py can tell a Markdown file before loading a window.
MARKDOWN_EXTS = (".md", ".markdown", ".mdown", ".mkd", ".mkdn", ".mdwn")


# The Markdown window's settings (Settings shows them too): the layout a file opens in ("view", "side" or "write"; the
# window also keeps the one last switched to), line numbers, the outline, soft wrap ("true" or "false").
LAYOUT_KEY, NUMBERS_KEY, OUTLINE_KEY, WRAP_KEY = ("markdown/layout", "markdown/line_numbers", "markdown/outline",
                                                  "markdown/wrap")
DEFAULTS = {LAYOUT_KEY: "side", NUMBERS_KEY: "false", OUTLINE_KEY: "false", WRAP_KEY: "true"}


def is_markdown(path) -> bool:
    return os.path.splitext(str(path))[1].lower() in MARKDOWN_EXTS


@dataclass
class Loaded:
    """A file's text (line ends as "\\n") and how it was stored."""
    text: str
    encoding: str = "utf-8"  # a key of ENCODING_NAMES; utf-16 ones keep their byte order mark
    newline: str = "\n"
    bom: bool = False  # UTF-16 with its mark (UTF-8's is the encoding "utf-8-sig")
    digest: str = ""  # SHA-1 of the bytes read or last written: a change by another program shows as another
    mtime_ns: int = 0
    size: int = 0

    def describe(self) -> str:
        return f"{ENCODING_NAMES.get(self.encoding, self.encoding)} \u00b7 {NEWLINE_NAMES.get(self.newline, 'LF')}"


def decode(data: bytes) -> Loaded:
    """As textfile.decode (UTF-8 with or without its mark, UTF-16 with a mark or plainly so, else Windows-1252),
    remembering which, and the line ending most used."""
    bom = False
    if data.startswith(b"\xff\xfe"):
        encoding, bom, text = "utf-16-le", True, data[2:].decode("utf-16-le", "replace")
    elif data.startswith(b"\xfe\xff"):
        encoding, bom, text = "utf-16-be", True, data[2:].decode("utf-16-be", "replace")
    elif wide := _utf16_without_bom(data):
        encoding, text = wide, data.decode(wide, "replace")
    elif data.startswith(b"\xef\xbb\xbf"):
        encoding, text = "utf-8-sig", data[3:].decode("utf-8", "replace")
    else:
        try:
            encoding, text = "utf-8", data.decode("utf-8")
        except UnicodeDecodeError:
            encoding, text = "cp1252", data.decode("cp1252", "replace")
    crlf = text.count("\r\n")
    cr = text.count("\r") - crlf
    lf = text.count("\n") - crlf
    newline = "\r\n" if crlf >= max(lf, cr) and crlf else "\r" if cr > lf else "\n"
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return Loaded(text, encoding, newline, bom, hashlib.sha1(data).hexdigest())


def load(path: Path) -> Loaded:
    path = Path(path)
    data = path.read_bytes()
    got = decode(data)
    st = path.stat()
    got.mtime_ns, got.size = st.st_mtime_ns, st.st_size
    return got


def encode(text: str, how: Loaded) -> tuple[bytes, str]:
    """The bytes a save writes and the encoding used: the file's own, or UTF-8 when the text holds characters the
    file's encoding has no room for (Windows-1252 has no emoji)."""
    body = text.replace("\n", how.newline) if how.newline != "\n" else text
    try:
        data = body.encode(how.encoding if how.encoding != "utf-8-sig" else "utf-8")
        encoding = how.encoding
    except UnicodeEncodeError:
        return body.encode("utf-8"), "utf-8"
    if how.encoding == "utf-8-sig":
        data = b"\xef\xbb\xbf" + data
    elif how.bom and how.encoding in _BOMS:
        data = _BOMS[how.encoding] + data
    return data, encoding


class SaveError(OSError):
    """A save that didn't happen, in words (the file is as it was)."""


def save(path: Path, text: str, how: Loaded) -> Loaded:
    """Writes text to path atomically and returns how it is stored now. The bytes go to a temporary file in the
    same folder (flushed to the disk), which then takes the file's place in one step (on Windows by ReplaceFileW,
    which keeps the file's attributes, permissions and creation time); if anything fails the temporary file is
    removed and the old file is untouched."""
    path = Path(path)
    data, encoding = encode(text, how)
    tmp = path.with_name(f".{path.name}.latheport-{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "xb") as f:
            _write_all(f, data)
            f.flush()
            os.fsync(f.fileno())
        _put_in_place(tmp, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise SaveError(_why(exc, path)) from exc
    st = path.stat()
    return Loaded(text, encoding, how.newline, how.bom if encoding == how.encoding else False,
                  hashlib.sha1(data).hexdigest(), st.st_mtime_ns, st.st_size)


def _write_all(f, data: bytes) -> None:
    f.write(data)


def _put_in_place(tmp: Path, path: Path) -> None:
    if sys.platform == "win32" and path.exists():
        import ctypes
        from ctypes import wintypes
        replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
        replace.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p,
                            ctypes.c_void_p]
        replace.restype = wintypes.BOOL
        if replace(str(path), str(tmp), None, 0x2, None, None):  # REPLACEFILE_IGNORE_MERGE_ERRORS
            return
        err = ctypes.get_last_error()
        if err not in (1175, 1176, 1177):  # couldn't remove or move one of them: os.replace finishes or says why
            raise ctypes.WinError(err)
    os.replace(tmp, path)


def _why(exc: OSError, path: Path) -> str:
    if isinstance(exc, PermissionError) or getattr(exc, "winerror", 0) in (5, 32, 33):
        return f"{path.name} can't be written: it is read-only or open in another program."
    if getattr(exc, "errno", 0) == 28 or getattr(exc, "winerror", 0) in (39, 112):
        return f"{path.name} can't be written: the disk is full."
    return f"{path.name} can't be written: {exc.strerror or exc}."


def changed_on_disk(path: Path, how: Loaded) -> str:
    """"" when the file is as last read or written; "changed" when another program changed it (by its bytes, not
    only its time); "gone" when it was deleted or renamed."""
    try:
        st = Path(path).stat()
    except OSError:
        return "gone"
    if st.st_mtime_ns == how.mtime_ns and st.st_size == how.size:
        return ""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return "gone"
    if hashlib.sha1(data).hexdigest() == how.digest:
        how.mtime_ns, how.size = st.st_mtime_ns, st.st_size  # touched, not changed
        return ""
    return "changed"


# ---- crash drafts

def drafts_dir() -> Path:
    return Path(paths.data_dir()) / "drafts"


def draft_path(path: Path) -> Path:
    key = os.path.normcase(os.path.abspath(str(path)))
    return drafts_dir() / (hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()[:24] + ".json")


def write_draft(path: Path, text: str, digest: str, earlier: dict | None = None) -> Path:
    """Keeps the unsaved text of `path` (whose bytes on disk had SHA-1 `digest` when editing began), atomically.
    `earlier`: a draft that was offered and not answered yet, kept inside this one."""
    draft = {"path": str(path), "time": time.time(), "digest": digest, "text": text}
    return put_draft(path, {**draft, "earlier": earlier} if earlier else draft)


def put_draft(path: Path, draft: dict) -> Path:
    target = draft_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(draft, ensure_ascii=False)
    tmp = target.with_name(f"{target.stem}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(body)
        os.replace(tmp, target)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()
    return target


def read_draft(path: Path) -> dict | None:
    """The draft kept for `path`, or None (none, or one that can't be read, which is removed)."""
    target = draft_path(path)
    try:
        got = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(got, dict) or not isinstance(got.get("text"), str):
            raise TypeError
        if os.path.normcase(os.path.abspath(str(got.get("path", "")))) != os.path.normcase(os.path.abspath(str(path))):
            return None
        return got
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError):
        with contextlib.suppress(OSError):
            target.unlink()
        return None


def draft_texts(draft: dict) -> list[str]:
    """The texts a draft holds, the oldest first."""
    out: list[str] = []
    while isinstance(draft, dict) and isinstance(draft.get("text"), str) and len(out) < 20:
        out.append(draft["text"])
        draft = draft.get("earlier")
    return out[::-1]


def remove_draft(path: Path) -> None:
    with contextlib.suppress(OSError):
        draft_path(path).unlink()


# ---- pictures saved next to the file

_UNSAFE = re.compile(r"[^\w.\-]+")


def picture_name(folder: Path, hint: str, ext: str) -> Path:
    """A path in folder for a new picture that is not a file already there: the picture's own name (made safe for a
    link: anything but letters, digits, dots and dashes becomes a dash), or
    picture-1, picture-2... when it has none; a name that is taken gets -2, -3..."""
    stem = _UNSAFE.sub("-", Path(hint).stem if hint else "").strip(" .-")[:60]
    ext = "." + (ext.lower().lstrip(".") or "png")
    if not stem:
        n = 1
        while (folder / f"picture-{n}{ext}").exists():
            n += 1
        return folder / f"picture-{n}{ext}"
    candidate = folder / f"{stem}{ext}"
    n = 2
    while candidate.exists():
        candidate = folder / f"{stem}-{n}{ext}"
        n += 1
    return candidate


def save_picture(folder: Path, data: bytes, hint: str, ext: str) -> Path:
    """Writes a picture's bytes next to the Markdown file under a new name (never over a file: opened with "x", and
    another name tried if one appears in the meantime)."""
    for _ in range(50):
        target = picture_name(Path(folder), hint, ext)
        try:
            with open(target, "xb") as f:
                f.write(data)
            return target
        except FileExistsError:
            continue
    raise OSError("no free name for the picture")


def relative_link(md_folder: Path, picture: Path) -> str:
    """How the Markdown file links to the picture: relative with forward slashes, spaces written as %20."""
    try:
        rel = os.path.relpath(picture, md_folder)
    except ValueError:  # another drive
        return Path(picture).as_uri()
    return rel.replace(os.sep, "/").replace(" ", "%20")
