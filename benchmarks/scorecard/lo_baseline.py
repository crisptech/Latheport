"""LibreOffice as Latheport ran it before 2.0 took it out, kept here only as the baseline some scorecards measure
against (m16_slides.py, m16_odpwrite.py). The app no longer runs it.

Same command as the old converter: headless, a private profile under LOCALAPPDATA\\Latheport\\libreoffice-profile
(the scorecards point LOCALAPPDATA at their work dir), the old filters for txt, csv, doc, xls and ppt, 600 s at most.
"""

import os
import shutil
import subprocess
from pathlib import Path

FILTERS = {
    "txt": "txt:Text (encoded):UTF8",
    "csv": "csv:Text - txt - csv (StarCalc):44,34,76,1",
    "doc": "doc:MS Word 97",
    "xls": "xls:MS Excel 97",
    "ppt": "ppt:MS PowerPoint 97",
}


def soffice() -> str:
    """soffice.com (the console launcher, which waits for the conversion), else soffice.exe; LibreOffice missing
    stops the scorecard, since there is nothing to compare against."""
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        if base:
            com = Path(base) / "LibreOffice" / "program" / "soffice.com"
            if com.exists():
                return str(com)
    exe = shutil.which("soffice")
    if exe:
        com = Path(exe).with_suffix(".com")
        return str(com) if com.exists() else exe
    raise SystemExit("LibreOffice isn't installed here: this scorecard measures against it")


def profile() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Latheport" / "libreoffice-profile"
    base.mkdir(parents=True, exist_ok=True)
    return base


def soffice_convert(src: Path, dst: Path, dst_fmt: str, infilter: str | None = None) -> None:
    outdir = dst.parent / "_lo"
    outdir.mkdir(exist_ok=True)
    cmd = [soffice(), "--headless", "--norestore", "--nolockcheck", "--nodefault",
           f"-env:UserInstallation={profile().as_uri()}"]
    if infilter:
        cmd.append(f"--infilter={infilter}")
    cmd += ["--convert-to", FILTERS.get(dst_fmt, dst_fmt), "--outdir", str(outdir), str(src)]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                          check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    produced = [p for p in outdir.iterdir() if p.suffix.lower() == f".{dst_fmt}"]
    if not produced:
        raise RuntimeError(f"LibreOffice couldn't convert this file. {proc.stdout.strip()[-300:]}")
    shutil.move(str(produced[0]), str(dst))
