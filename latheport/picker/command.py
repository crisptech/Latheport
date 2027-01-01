"""`latheport colour`: a colour in the nine formats with its nearest name, the names that match a search, or a pick
from the screen (the overlay, then the pick printed with its place) for scripts."""

from __future__ import annotations

import argparse
import json
import sys

from pixport import colour

from .. import textsize


def describe(rgb) -> list[str]:
    from pixport.colour import names
    near = names.nearest(rgb)
    head = colour.to_hex(rgb) + (f"  {near.name}" if near.delta_e < 0.005 else
                                 f"  near {near.name} ({near.hex}, CIEDE2000 {near.delta_e:.1f})")
    return [head, *(f"{label:<14}{colour.format(rgb, key)}" for key, label in colour.FORMATS.items())]


def pick_now(zoom: int | None = None):
    """The overlay, from a terminal: the pick, or None when cancelled."""
    from PySide6.QtWidgets import QApplication

    from ..theme import apply_theme
    from .hotkey import Hotkeys
    from .overlay import ZOOM_DEFAULT, Overlay
    textsize.follow()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    apply_theme(app)
    keys = Hotkeys()
    ov = Overlay(zoom=zoom or ZOOM_DEFAULT, hotkeys=keys)
    got = []
    ov.picked.connect(lambda p: (got.append(p), app.quit()))
    ov.cancelled.connect(app.quit)
    ov.start()
    try:
        app.exec()
    finally:
        ov.close()
        keys.close()
    return got[0] if got else None


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="latheport colour", description="A colour in nine formats (RGB, HEX, HSV, HSL, "
                                "CMYK, CSS rgb() and hsl(), Android ARGB, GLSL vec3) with its nearest name; the "
                                "named colours that match a search; or a pick from the screen with its place, in "
                                "real pixels on the whole desktop and on its monitor.")
    p.add_argument("colour", nargs="?", help="a colour in any of the formats, e.g. #C2410C, \"194, 65, 12\", "
                   "\"hsl(17, 88%%, 40%%)\"")
    p.add_argument("--pick", action="store_true", help="pick a pixel from the screen first (Esc cancels)")
    p.add_argument("--find", metavar="TEXT", help="named colours with TEXT in their name, or of a code")
    p.add_argument("--json", action="store_true", help="print JSON")
    a = p.parse_args(argv)
    if a.find is not None:
        from pixport.colour import names
        hits, n = names.search(a.find, limit=50)
        if a.json:
            print(json.dumps({"count": n, "names": [{"name": h.name, "hex": h.hex, "source": h.source} for h in hits]}))
        else:
            for h in hits:
                print(f"{h.hex}  {h.name}  ({names.SOURCES.get(h.source, h.source)})")
            print(f"{n} named colours" + (" (the first 50 shown)" if n > 50 else ""))
        return 0
    if a.pick:
        pick = pick_now()
        if pick is None:
            print("Cancelled", file=sys.stderr)
            return 1
        from .history import History
        pick = History().add(pick)
        if a.json:
            print(json.dumps({"hex": pick.hex, "rgb": list(pick.rgb), "desktop": [pick.x, pick.y],
                              "monitor": pick.monitor, "on_monitor": [pick.mx, pick.my], "scaling": pick.percent,
                              "name": pick.name, "formats": colour.formats(pick.rgb)}))
        else:
            print("\n".join(describe(pick.rgb)))
            print(pick.where_text())
        return 0
    if not a.colour:
        p.error("give a colour, --pick or --find")
    try:
        rgb = colour.parse(a.colour)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if a.json:
        from pixport.colour import names
        near = names.nearest(rgb)
        print(json.dumps({"hex": colour.to_hex(rgb), "rgb": list(rgb), "formats": colour.formats(rgb),
                          "nearest": {"name": near.name, "hex": near.hex, "delta_e": round(near.delta_e, 3)},
                          "harmonies": {t: [colour.to_hex(c) for _l, c in items] for t, items in colour.harmonies(rgb)}}))
    else:
        print("\n".join(describe(rgb)))
    return 0
