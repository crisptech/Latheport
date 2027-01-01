"""footprint.ENTRIES, the one list of what Latheport writes: every place in latheport/ that writes the registry or a
file is either named by an entry (its "writers") or allowed here as writing only conversion output or into a work
folder an entry covers. A new write that is on neither fails, so each feature has to add its entry. The scanner has a
control: a snippet with a write on neither list must be caught."""

from __future__ import annotations

import ast
from pathlib import Path

from latheport import footprint

PACKAGE = Path(footprint.__file__).resolve().parent

ALWAYS = {"SetValueEx", "SetValue", "CreateKey", "CreateKeyEx", "QSettings", "write_text", "write_bytes", "mkdir",
          "makedirs", "mkdtemp", "TemporaryDirectory", "NamedTemporaryFile", "mkstemp", "QLockFile",
          "create_shortcut", "copy2", "copyfile", "copytree", "symlink_to", "touch"}

OUTPUT = "writes only the output it is given (or the work folder pipeline made for it)"
# function -> why it isn't an entry: conversion output and the work folders pipeline.py hands the converters
ALLOWED = {
    **{f"converters/{name}": OUTPUT for name in (
        "archives:compress", "archives:extract_to", "archives:_place", "archives:_extract_tar",
        "archives:_extract_cpio", "cad:dxf_render", "iwork:iwork_preview",
        "comics:_page_bytes", "comics:folder_to_comic", "comics:pdf_to_comic", "contacts:from_table", "data:_load_sqlite", "data:dump",
        "data:_dump_sqlite", "ebooks:comic_to_book", "email:mail_convert",
        "email:mht_to_html", "fonts:font_convert", "fonts:split_collection", "images:write_psd", "images:write_cur",
        "images:write_xpm", "images:deepfry", "images:_own_png", "images:_smooth", "images:_webp_overflows", "images:_heic_for_every_reader",
        "images:save_image",
        "images:trace_to_svg", "maps:map_convert", "markup:markdown_to_html", "markup:html_to_markdown",
        "markup:docx_to_html", "media:picture_effects", "media:reversed_copy", "media:speech_subtitles",
        "medical:dicom_to_image", "medical:dicom_to_json", "models:save", "models:_side_files_aware",
        "notebooks:ipynb_to_md", "notebooks:ipynb_to_html", "pdf:illustrator_to_pdf", "pdf:_save_page",
        "pdf:pages_to_images", "pdf:rewrite_pdfs", "pdf:pdf_to_pdf", "pdf:to_text", "pictures:pixport_to_picture",
        "pictures:picture_to_pixport", "sevenz:write", "isowrite:write", "smart:picture_to_text", "smart:write_subtitles",
        "smart:speech_to_text", "subtitles:srt_vtt", "subtitles:subs_convert", "writing:_write",
        "writing:djvu_convert", "writing:_plain_text", "writing:_metafile_png",
        "wordpages:_text_docx")},
    "pdfium:images_to_pdf": OUTPUT, "pdfium:stored_picture": OUTPUT, "pdfium:page_svg": OUTPUT,
    "pdfium:set_details": OUTPUT,
}


def _mode(call: ast.Call, pos: int) -> str:
    for kw in call.keywords:
        if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
            return str(kw.value.value)
    if len(call.args) > pos and isinstance(call.args[pos], ast.Constant):
        return str(call.args[pos].value)
    return "r"


def write_kind(call: ast.Call) -> str | None:
    """What kind of write a call is (None: not a write). Registry: winreg's Create/Set and Qt's QSettings; files:
    pathlib and os writes, open() for writing, temp folders, copies and moves, an image saved, SQLite, Qt's lock,
    a shortcut."""
    f = call.func
    if isinstance(f, ast.Name):
        if f.id in ALWAYS:
            return f.id
        return "open" if f.id == "open" and any(c in _mode(call, 1) for c in "wax+") else None
    if not isinstance(f, ast.Attribute):
        return None
    owner = f.value.id if isinstance(f.value, ast.Name) else None
    a = f.attr
    if a in ALWAYS:
        return a
    if a == "connect" and owner == "sqlite3":
        return "sqlite3.connect"
    if a in ("replace", "rename") and (owner == "os" or (len(call.args) == 1 and not call.keywords
                                                          and not isinstance(call.args[0], ast.Constant))):
        return a
    if a in ("copy", "move") and owner == "shutil":
        return a
    if a == "open" and call.args and any(c in _mode(call, 0) for c in "wax+"):
        return "open"
    if a == "save" and call.args:
        return "save"
    if a == "ZipFile" and any(c in _mode(call, 1) for c in "wax"):
        return "ZipFile"
    return None


def scan(source: str, module: str) -> dict[str, list[tuple[str, int]]]:
    """module:function -> [(kind, line)] for each write in the source."""
    hits: dict[str, list[tuple[str, int]]] = {}
    stack: list[str] = []

    class Visit(ast.NodeVisitor):
        def generic_visit(self, node):
            pushed = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if pushed:
                stack.append(node.name)
            if isinstance(node, ast.Call) and (kind := write_kind(node)):
                hits.setdefault(f"{module}:{'.'.join(stack) or '<module>'}", []).append((kind, node.lineno))
            super().generic_visit(node)
            if pushed:
                stack.pop()
    Visit().visit(ast.parse(source))
    return hits


def all_writes() -> dict[str, list[tuple[str, int]]]:
    out = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        module = path.relative_to(PACKAGE).with_suffix("").as_posix()
        out.update(scan(path.read_text(encoding="utf-8"), module))
    return out


def listed() -> set[str]:
    return {w for e in footprint.ENTRIES for w in e.writers}


def unlisted(writes: dict) -> list[str]:
    named = listed() | set(ALLOWED)
    return sorted(f"{site} {kinds}" for site, kinds in writes.items() if site not in named)


def test_every_registry_and_file_write_is_on_the_list():
    writes = all_writes()
    assert len(writes) > 90  # the scanner sees the code (about 100 functions write)
    assert unlisted(writes) == []


def test_every_writer_the_list_names_still_writes():
    """An entry naming a function that is gone (or no longer writes) is stale: the list and the code drifted."""
    writes = all_writes()
    assert sorted(w for w in listed() | set(ALLOWED) if w not in writes) == []


def test_control_an_unlisted_write_is_caught():
    snippet = '''
import winreg, os, tempfile
def new_feature():
    winreg.SetValueEx(k, "x", 0, winreg.REG_SZ, "y")
def cache():
    with open(os.path.join(os.environ["LOCALAPPDATA"], "Latheport", "new.bin"), "wb") as f:
        f.write(b"")
def harmless():
    "a b".replace("a", "b")
    painter.save()
'''
    found = unlisted(scan(snippet, "newmodule"))
    assert found == ["newmodule:cache [('open', 6)]", "newmodule:new_feature [('SetValueEx', 4)]"]


def test_control_dropping_a_writer_from_the_list_fails(monkeypatch):
    entries = [e for e in footprint.ENTRIES if e.key != "start-with-windows"]
    monkeypatch.setattr(footprint, "ENTRIES", entries)
    assert unlisted(all_writes()) == ["startup:enable [('CreateKeyEx', 50), ('SetValueEx', 51)]"]


def test_the_list_is_whole_and_consistent():
    keys = [e.key for e in footprint.ENTRIES]
    assert len(keys) == len(set(keys))
    for e in footprint.ENTRIES:
        assert e.where and e.when and e.removal, e.key
        assert e.left == (e.find is None), e.key  # each removable entry can be found; what's left alone isn't looked for
        assert e.group in {*footprint.KEEPS, "app", "windows", "temp", "left"}, e.key
    # the Keep choices each have something to keep
    assert {e.keep for e in footprint.ENTRIES if e.keep} == set(footprint.KEEPS)


def test_left_alone_by_design():
    left = {e.key for e in footprint.ENTRIES if e.left}
    assert {"outputs", "screenshots", "recordings", "chromaclick", "winget"} <= left


def test_temp_names_are_only_tempfiles_own():
    match = footprint.TEMP_WORK.match
    assert all(match(n) for n in ("latheport-ab12_xyz", "latheport-view-q1w2e3r4", "latheport-sound-k3j9_x2p", "latheport-video-k3j9_x2p", "latheport-update-abcdefgh",
                                  "latheport-uninstall-zzzzzzzz", "latheport-frame-a_b_c_d_"))
    # the tests' model cache, a user's folder, another app's: never
    assert not any(match(n) for n in ("latheport-test-models", "latheport", "Latheport-icons", "latheport-abc",
                                      "latheport-ABCDEFGH", "latheport-view-abc", "latheport-backup-12345678"))


def test_sizes_in_words():
    assert footprint.text_size(0) == "0 bytes"
    assert footprint.text_size(999) == "999 bytes"
    assert footprint.text_size(12_300) == "12 KB"
    assert footprint.text_size(1_500_000) == "1.5 MB"
    assert footprint.text_size(312_000_000) == "312 MB"
