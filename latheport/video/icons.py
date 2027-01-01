"""The video editor's line icons, drawn as the photo editor's are."""

from __future__ import annotations

from PySide6.QtGui import QIcon

from ..photo import icons

LINES = {
    "start": '<path d="M5 4v12"/><path class="f" d="M15.500 4.500v11L7 10z"/>',
    "end": '<path d="M15 4v12"/><path class="f" d="M4.500 4.500v11L13 10z"/>',
    "back": '<path d="M12.500 4.500L7 10l5.500 5.500"/>',
    "on": '<path d="M7.500 4.500L13 10l-5.500 5.500"/>',
    "play": '<path class="f" d="M6 3.500v13l10.500-6.500z"/>',
    "stop": '<path class="f" d="M5.500 4h3.200v12H5.500zM11.300 4h3.200v12h-3.200z"/>',
    "tool select": '<path d="M5 2.500v13l3.500-3.200 2.200 5 2-.9-2.200-4.900h4.700z"/>',
    "tool blade": '<path d="M10 2v16" stroke-dasharray="2 2"/><path d="M2.500 6H8v8H2.500M17.500 6H12v8h5.500"/>',
    "tool ripple": '<path d="M11 4H7v12h4M17.500 10h-7M13 7.500L10.500 10l2.500 2.500"/><path d="M3 4v12" stroke-dasharray="2 2"/>',
    "tool roll": '<path d="M10 3v14M7.500 10H2M4.500 7.500L2 10l2.500 2.500M12.500 10H18M15.500 7.500L18 10l-2.500 2.500"/>',
    "tool slip": '<path d="M4 3H2.500v14H4M16 3h1.500v14H16M5 10h10M7.500 7.500L5 10l2.500 2.500M12.500 7.500L15 10l-2.500 2.500"/>',
    "tool slide": '<path d="M6.500 5h7v10h-7zM4.500 10H1.500M3 8.500L1.500 10 3 11.500M15.500 10h3M17 8.500l1.500 1.500-1.500 1.500"/>',
    "snap": '<path d="M5 3v7a5 5 0 0 0 10 0V3h-3.200v7a1.800 1.800 0 0 1-3.600 0V3zM5 6.500h3.200M11.800 6.500H15"/>',
}
icons.LINES.update({f"video {k}": v for k, v in LINES.items()})


def icon(name: str, colour: str, size: int = 18, dim: str | None = None) -> QIcon:
    return icons.icon(f"video {name}", colour, size, dim)
