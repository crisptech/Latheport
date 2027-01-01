class ConversionError(Exception):
    pass


class NoRouteError(ConversionError):
    pass


class DroppedError(ConversionError):
    """A format Latheport 2.0 does not read or write (formats.DROPPED_IN / DROPPED_OUT): no engine to install."""


_NAMES = {"Word", "Excel", "Visio", "Hangul", "Office", "Pages", "Numbers", "Keynote", "Apple", "Microsoft",
          "Publisher", "OpenDocument", "Unicode"}


def unreadable(fmt: str, why: object) -> ConversionError:
    """A file our reader refuses (damaged, encrypted, a kind it doesn't read), said plainly:
    "Couldn't read this Word file: the document is damaged (BadZipFile)"."""
    from .formats import label
    name = label(fmt)
    name = "text file" if fmt == "txt" else name if name.endswith(("file", "table")) else f"{name} file"
    text = str(why).strip().rstrip(".")
    first = text.split(" ", 1)[0]
    # "The document..." reads on after the colon; a name ("HWP 3.0", "WordPerfect 5.x", "Word 97") stays as it is
    if first[:1].isupper() and first[1:].islower() and first not in _NAMES:
        text = text[:1].lower() + text[1:]
    return ConversionError(f"Couldn't read this {name}: {text}" if text else f"Couldn't read this {name}")


class EngineMissingError(ConversionError):
    def __init__(self, engine_keys: list[str]):
        from .engines import ENGINES
        self.engines = engine_keys
        names = ", ".join(ENGINES[k].name for k in engine_keys)
        super().__init__(f"Needs {names} (not installed)")
