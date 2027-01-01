"""Latheport: convert, compress, edit or extract any file.

    from latheport import convert, plan, Report
    report = Report()
    out = convert("photo.heic", "jpg", report=report, options={"quality": 80})
    print(report.notes, report.warnings)
"""

__version__ = "2.0.0"

__all__ = ["Report", "__version__", "convert", "extract", "plan"]


def _as_app() -> None:
    """What Latheport's own process sets before anything loads NumPy (the window, the player, the command line; not
    a program that imports latheport as a library). One OpenBLAS thread: NumPy's OpenBLAS commits about 32 MB of
    private memory per CPU thread when it loads (548.7 MB against 66.3 MB after a colour name is looked up on a
    16-thread PC), and Latheport's conversions measured no slower with one (taking turns, same PC). A value the
    user set is kept. And full speed when another window is in front (speed.py)."""
    import os

    from .speed import full_speed
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    full_speed()


def __getattr__(name: str):
    # loaded on first use, so starting the window or handing it files doesn't load the converters
    if name == "Report":
        from .assurance import Report
        return Report
    if name in ("convert", "extract", "plan"):
        from . import pipeline
        return getattr(pipeline, name)
    raise AttributeError(f"module 'latheport' has no attribute {name!r}")
