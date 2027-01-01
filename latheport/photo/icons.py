"""The photo editor's icons: lines on a 20 x 20 grid, drawn in the theme's colour at whatever size the screen needs."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

# SVG inside a group without fill, 1.5 wide lines with round ends; class "f" is filled
LINES = {
    "Move": '<path d="M10 2v16M2 10h16M10 2l-2.5 2.5M10 2l2.5 2.5M10 18l-2.5-2.5M10 18l2.5-2.5M2 10l2.5-2.5M2 10l2.5 2.5M18 10l-2.5-2.5M18 10l-2.5 2.5"/>',
    "Rectangle": '<path d="M3 4h14v12H3z" stroke-dasharray="3 2.2"/>',
    "Lasso": '<path d="M6.5 13C3.5 12 2.5 10 2.5 8c0-3 3.4-5 7.5-5s7.5 2 7.5 5-3.4 5-7.5 5c-1 0-1.700-.1-2.500-.3"/><circle cx="6.500" cy="14" r="1.700"/><path d="M6 15.700c0 1.300-.8 2-2 2.300"/>',
    "Wand": '<path d="M3 17L12 8M14 2v3.500M14 9.500V6M10.500 6H12M16 6h2M11.500 3.500l1 1M16.500 3.500l-1 1M16.500 8.500l-1-1"/>',
    "Quick selection": '<path d="M9 11l7.500-8M9 11c-1.500-1-3.500-.5-4 1.500-.3 1.200-.8 2-2 2.500 2 1 5 1 6.200-.8.700-1 .6-2.300-.2-3.200z"/><path d="M12 17h5.500v-5" stroke-dasharray="2 2"/>',
    "Crop": '<path d="M5.500 1.500v13h13M1.500 5.500h13v13"/>',
    "Eyedropper": '<path d="M11 5l4 4M12.500 6.500l2.300-2.800a1.600 1.600 0 0 1 2.400 2.400L14 8M12 6.500l-8 8L3 17l2.500-1 8-8"/>',
    "Heal": '<rect x="1.500" y="6.500" width="17" height="7" rx="3.500" transform="rotate(-45 10 10)"/><path d="M7.500 7.500l5 5M12.500 7.500l0 0M8.600 11.400l0 0M11.400 8.600l0 0"/>',
    "Brush": '<path d="M8.500 11.500L16.500 3M8.500 11.500c-1.700-1.200-4-.6-4.500 1.700-.3 1.400-.9 2.300-2 2.800 2.300 1.200 5.700 1.200 7-.9.800-1.200.6-2.700-.5-3.600z"/>',
    "Clone": '<path d="M3 17h14M4 14h12v-2.500H12c0-2.500 1.500-3.500 1.500-5.500a3.500 3.500 0 0 0-7 0c0 2 1.500 3 1.500 5.500H4z"/>',
    "Eraser": '<path d="M7.500 16.500l-4.500-4.500a1 1 0 0 1 0-1.500L10.500 3a1 1 0 0 1 1.500 0l5 5a1 1 0 0 1 0 1.500l-7 7zM6.500 7l6.500 6.500M7.500 16.500H17"/>',
    "Gradient": '<rect x="2.500" y="4" width="15" height="12" rx="1"/><path d="M5.500 4v12M8 4v12M11.500 4v12" stroke-width="1"/><path class="f" d="M3 4.500h2.500v11H3z"/>',
    "Fill": '<path d="M8.500 3.500l7 7-5.500 5.500a1.500 1.500 0 0 1-2 0l-4.500-4.500a1.500 1.500 0 0 1 0-2zM8.500 3.500L7 2M3.500 10.500h12"/><path class="f" d="M17 12.500s1.500 2 1.500 3.200a1.500 1.500 0 0 1-3 0c0-1.200 1.500-3.200 1.500-3.200z"/>',
    "Dodge and burn": '<circle cx="10" cy="10" r="4"/><path class="f" d="M10 6a4 4 0 0 1 0 8z"/><path d="M10 1.500v2M10 16.500v2M1.500 10h2M16.500 10h2M4 4l1.400 1.400M14.600 14.600L16 16M4 16l1.400-1.400M14.600 5.400L16 4"/>',
    "Liquify": '<path d="M2.500 5.500c2.500-2.500 5 2.500 7.500 0s5 2.500 7.500 0M2.500 10.500c2.500-2.500 4 4 7.500 1.500s5 1 7.500-1.500M2.500 15.500c2.500-2.500 5 2.500 7.500 0s5 2.500 7.500 0"/>',
    "Pen": '<path d="M3 17l1.500-6L10 5l5 5-6 5.500zM3 17l5-5M10 5l2-2.500 5.500 5.500L15 10"/><circle cx="9" cy="11" r="1"/>',
    "Text": '<path d="M4 6V3.500h12V6M10 3.500v13M7.500 16.500h5"/>',
    "Shape": '<rect x="2.500" y="2.500" width="9.500" height="9.500" rx="1"/><circle cx="12.500" cy="12.500" r="5"/>',
    "Transform": '<rect x="4" y="4" width="12" height="12"/><path class="f" d="M2.500 2.500h3v3h-3zM14.500 2.500h3v3h-3zM2.500 14.500h3v3h-3zM14.500 14.500h3v3h-3z"/>',
    "eye": '<path d="M1.500 10S4.500 4.500 10 4.500 18.500 10 18.500 10 15.500 15.500 10 15.500 1.500 10 1.500 10z"/><circle cx="10" cy="10" r="2.500"/>',
    "add": '<path d="M4 2.500h12v15H4zM10 7v6M7 10h6"/>',
    "group": '<path d="M2.500 16V4h5l2 2.500h8V16z"/>',
    "mask": '<rect x="2.500" y="3.500" width="15" height="13"/><circle class="f" cx="10" cy="10" r="3.500"/>',
    "adjust": '<circle cx="10" cy="10" r="7"/><path class="f" d="M10 3a7 7 0 0 1 0 14z"/>',
    "style": '<path d="M9 3.500C7 3 6 4 5.700 6L4 16.500M3.500 8.500h5M10.500 8.500l6 7.500M16.500 8.500l-6 7.500"/>',
    "bin": '<path d="M3 5h14M7.500 5V3h5v2M4.500 5l1 12.500h9l1-12.500M8.500 8v6.500M11.500 8v6.500"/>',
    "swap": '<path d="M5 4h8a3 3 0 0 1 3 3v8M5 4l3-2.500M5 4l3 2.500M16 15l-2.500-3M16 15l2.500-3"/>',
}


@lru_cache(512)
def picture(name: str, colour: str, size: int, dpr: float = 1.0) -> QPixmap:
    body = LINES[name].replace('class="f"', f'fill="{colour}"')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20"><g fill="none" stroke="{colour}" stroke-width="1.5" '
           f'stroke-linecap="round" stroke-linejoin="round">{body}</g></svg>')
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    QSvgRenderer(QByteArray(svg.encode())).render(p, QRectF(0, 0, pm.width(), pm.height()))
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


def icon(name: str, colour: str, size: int = 20, dim: str | None = None) -> QIcon:
    out = QIcon()
    for dpr in (1.0, 1.5, 2.0, 3.0):
        out.addPixmap(picture(name, colour, size, dpr))
        if dim:
            out.addPixmap(picture(name, dim, size, dpr), QIcon.Disabled)
    return out
