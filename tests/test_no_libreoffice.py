"""2.0 took LibreOffice out (M16 16n): no module in latheport/ names its program (soffice), its engine key or its
converter module, or starts it, except the uninstaller's offer to remove a LibreOffice an older Latheport installed
(footprint.py, and uninstall_window.py which shows it). The scanner has a control: a snippet that starts soffice is
caught."""

import re
from pathlib import Path

import latheport

PACKAGE = Path(latheport.__file__).resolve().parent
ALLOWED = {"footprint.py", "uninstall_window.py"}  # decision C: the offer to remove a LibreOffice Latheport installed
# its program, its engine key as a string, the converter module that ran it, its private profile
SIGNS = re.compile(r"soffice|[\"']libreoffice[\"']|converters\.documents|from \.documents|libreoffice-profile", re.IGNORECASE)


def hits(source: str) -> list[str]:
    return [line.strip() for line in source.splitlines() if SIGNS.search(line)]


def test_no_module_but_the_uninstallers_names_or_starts_libreoffice():
    found = {}
    scanned = 0
    for path in sorted(PACKAGE.rglob("*.py")):
        scanned += 1
        if path.name in ALLOWED:
            continue
        lines = hits(path.read_text(encoding="utf-8"))
        if lines:
            found[path.relative_to(PACKAGE).as_posix()] = lines
    assert scanned > 100  # the scanner sees the package
    assert found == {}


def test_the_converter_module_is_gone():
    assert not (PACKAGE / "converters" / "documents.py").exists()


def test_the_uninstaller_still_names_it():
    """The one place it stays: without it, a LibreOffice an older Latheport installed would never be offered."""
    assert hits((PACKAGE / "footprint.py").read_text(encoding="utf-8"))


def test_control_a_module_that_starts_soffice_is_caught():
    snippet = '''
def convert(src, dst):
    exe = engines.require("libreoffice")
    engines.run([exe, "--headless", "--convert-to", "pdf", str(src)])
'''
    assert hits(snippet)
    assert hits('subprocess.run(["soffice.exe", "--headless"])')
    assert not hits("# measured against LibreOffice in 16c (its PDFs were the reference)")


def test_the_refusal_sentence_reads_on_after_the_colon_and_keeps_names():
    """errors.unreadable: what replaced the hand-off to LibreOffice when our reader refuses a file."""
    from latheport.errors import ConversionError, unreadable
    cases = {
        ("docx", "The document is damaged (BadZipFile)"): "Couldn't read this Word file: the document is damaged (BadZipFile)",
        ("wpd", "Not a WordPerfect document (WordPerfect 4.2 and earlier have no header)"):
            "Couldn't read this WordPerfect file: not a WordPerfect document (WordPerfect 4.2 and earlier have no header)",
        ("hwp", "HWP 3.0 and earlier Hangul documents are not read"):
            "Couldn't read this Hangul (HWP) file: HWP 3.0 and earlier Hangul documents are not read",
        ("doc", "Word 97-2003 documents only."): "Couldn't read this Word 97-2003 file: Word 97-2003 documents only",
        ("txt", "Not valid text"): "Couldn't read this text file: not valid text",
        ("emf", "Not an enhanced metafile"): "Couldn't read this Windows metafile: not an enhanced metafile",
        ("dbf", "Bad header"): "Couldn't read this dBASE table: bad header",
        ("xlsx", ""): "Couldn't read this Excel file",
    }
    for (fmt, why), want in cases.items():
        err = unreadable(fmt, why)
        assert isinstance(err, ConversionError) and str(err) == want
        assert "—" not in str(err) and "LibreOffice" not in str(err)
