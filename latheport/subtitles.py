"""Subtitles for the player: the subtitle files beside a video, how the menu names them and the video's own
tracks, which one shows when a video opens, and the text encodings a file can be read in."""

from __future__ import annotations

import re
from pathlib import Path

# The subtitle files reelport shows (as files beside a video; .txt and .lrc are left out: too many are not
# subtitles, and lyrics belong to songs).
EXTS = {"srt", "ass", "ssa", "vtt", "smi", "sami", "ttml", "dfxp", "sbv", "sub", "mpl", "sup", "idx"}
# Folders beside a video that hold its subtitles.
FOLDERS = {"subs", "subtitles", "sub", "subtitle"}
# The legacy text encodings reelport tells apart, for files it guesses wrong (valid UTF-8 is always read as such).
CODE_PAGES = [
    (1252, "Western European (Windows-1252)"),
    (1250, "Central European (Windows-1250)"),
    (1251, "Cyrillic (Windows-1251)"),
    (20866, "Cyrillic (KOI8-R)"),
    (1253, "Greek (Windows-1253)"),
    (1254, "Turkish (Windows-1254)"),
    (1257, "Baltic (Windows-1257)"),
    (1255, "Hebrew (Windows-1255)"),
    (1256, "Arabic (Windows-1256)"),
    (1258, "Vietnamese (Windows-1258)"),
    (874, "Thai (Windows-874)"),
    (932, "Japanese (Shift-JIS)"),
    (936, "Chinese, simplified (GBK)"),
    (950, "Chinese, traditional (Big5)"),
    (949, "Korean (Windows-949)"),
]
CODECS = {"subrip": "SRT", "ass": "ASS", "webvtt": "WebVTT", "mov_text": "text", "hdmv_pgs_subtitle": "Blu-ray",
          "dvd_subtitle": "DVD", "dvb_subtitle": "DVB", "xsub": "XSUB", "dvb_teletext": "teletext",
          "eia_608": "captions", "hdmv_text_subtitle": "Blu-ray text", "ttml": "TTML", "text": "text"}

AUTO_KEY = "player/subs_auto"       # load subtitles on their own when a video opens (default on)
CODE_PAGE_KEY = "player/subs_code_page"  # 0: guess the encoding of subtitle files
DELAY_STEP_MS = 50                  # G and H
# Words in subtitle file names that look like language codes but aren't (sdh is also Southern Kurdish's code).
NOT_LANGUAGES = {"sdh", "cc", "hi", "forced", "full", "default", "signs", "songs", "sub", "subs", "dub"}


def beside(video: Path) -> list[Path]:
    """The subtitle files that go with `video`: named after it (video.srt, video.en.srt, video.en.forced.ass), in
    its folder or a Subs or Subtitles folder beside it (or one named after the video inside that). The one named
    exactly after it comes first, then by name. A VobSub pair is listed by its .idx alone."""
    stem = video.stem.lower()
    places = [video.parent]
    try:
        for d in video.parent.iterdir():
            if d.is_dir() and d.name.lower() in FOLDERS:
                places.append(d)
                places += [e for e in d.iterdir() if e.is_dir() and e.name.lower() == stem]
    except OSError:
        pass
    found: list[Path] = []
    for place in places:
        try:
            files = [f for f in place.iterdir() if f.is_file()]
        except OSError:
            continue
        names = {f.name.lower() for f in files}
        named_after = place.name.lower() == stem and place != video.parent
        for f in files:
            ext = f.suffix.lower().lstrip(".")
            if ext not in EXTS:
                continue
            base = f.name[: -len(f.suffix)].lower()
            if not (named_after or base == stem or base.startswith(stem + ".")):
                continue
            if ext == "sub" and base + ".idx" in names:
                continue  # the .idx stands for the pair
            found.append(f)
    # text before pictures (sharper, and drawn in the player's own look), then by name
    return sorted(found, key=lambda f: (f.name[: -len(f.suffix)].lower() != stem,
                                        f.suffix.lower() in (".idx", ".sup"), str(f).lower()))


def tags(video: Path, f: Path) -> list[str]:
    """What a file's name says after the video's (video.en.forced.srt: ["en", "forced"])."""
    base = f.name[: -len(f.suffix)]
    rest = base[len(video.stem):] if base.lower().startswith(video.stem.lower()) else ""
    return [t for t in re.split(r"[._\s-]+", rest) if t]


def language_name(code: str) -> str:
    """"en", "eng" or "pt-BR" as the language's English name; "" when it isn't a language code."""
    from PySide6.QtCore import QLocale
    code = code.strip()
    if code.lower() in NOT_LANGUAGES or not 2 <= len(code.split("-")[0]) <= 3 or not code.replace("-", "").isalpha():
        return ""
    lang = QLocale.codeToLanguage(code.split("-")[0].lower())
    if lang in (QLocale.Language.AnyLanguage, QLocale.Language.C):
        return ""
    return QLocale.languageToString(lang)


def file_label(video: Path, f: Path) -> str:
    """A subtitle file as the menu shows it: its name, with its folder when it isn't beside the video."""
    try:
        return str(f.relative_to(video.parent))
    except ValueError:
        return f.name


def track_label(t) -> str:
    """A subtitle track of the file: its language (or number), its name, forced, and the kind."""
    lang = language_name(t.language) or (t.language if t.language and t.language != "und" else "")
    parts = [lang or f"Track {t.id}"]
    if t.name and t.name.lower() != lang.lower():
        parts.append(t.name)
    text = ", ".join(parts)
    if t.forced:
        text += " (forced)"
    kind = CODECS.get(t.codec, t.codec)
    # a track named after its kind ("Blu-ray") isn't followed by it again
    return text if kind.lower() in text.lower() else f"{text}  ·  {kind}"


def auto(video: Path, files: list[Path], tracks: list, language: str = "") -> tuple[str, object] | None:
    """What shows when a video opens: a subtitle file beside it (the one in `language` first, else the one named
    exactly after it), else the track the file marks as default, else one marked forced, else none."""
    if files:
        def rank(f: Path) -> tuple[int, int]:
            t = [x.lower() for x in tags(video, f)]
            in_lang = bool(language) and any(language_name(x) == language_name(language) for x in t)
            return (0 if in_lang else 1, 1 if "forced" in t else 0)
        return ("file", min(files, key=rank))
    shown = [t for t in tracks if t.playable]
    for flag in ("default", "forced"):
        pick = next((t for t in shown if getattr(t, flag)), None)
        if pick is not None:
            return ("track", pick.id)
    return None


def is_subtitle_file(path: str | Path) -> bool:
    """A subtitle file by its name; a .txt (MicroDVD and MPL2 use it) only when reelport reads it as subtitles."""
    ext = Path(path).suffix.lower().lstrip(".")
    if ext in EXTS:
        return True
    if ext != "txt":
        return False
    try:
        import reelport
        return bool(reelport.read_subtitles(Path(path)).cues)
    except Exception:  # noqa: BLE001 - not subtitles, unreadable, or no reelport: not taken as subtitles
        return False


def delay_text(ms: float) -> str:
    """A delay as the notice and the menu say it: "+0.35 s (later)", "-0.1 s (sooner)", "none"."""
    if abs(ms) < 0.5:
        return "none"
    s = f"{abs(ms) / 1000:.3f}".rstrip("0").rstrip(".")
    return f"{'+' if ms > 0 else '-'}{s} s ({'later' if ms > 0 else 'sooner'})"
