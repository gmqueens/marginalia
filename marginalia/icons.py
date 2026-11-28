"""Toolbar icons, drawn as small inline SVGs in the current text colour.

Drawing them ourselves keeps the toolbar consistent whatever icon theme the
desktop uses, and lets the icons follow light and dark colour schemes.
"""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
    'stroke="{c}" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
)

_ICONS = {
    "open": '<path d="M3 7v11a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1V9a1 1 0 0 0-1-1h-8l-2-2H4a1 1 0 0 0-1 1z"/>',
    "save": '<path d="M5 3h11l4 4v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z"/>'
    '<path d="M8 3v5h7V3M7 21v-7h10v7"/>',
    "print": '<path d="M7 8V3h10v5M7 17H5a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/>'
    '<path d="M7 14h10v7H7z"/>',
    "undo": '<path d="M9 14L4 9l5-5"/><path d="M4 9h10a6 6 0 0 1 0 12h-3"/>',
    "redo": '<path d="M15 14l5-5-5-5"/><path d="M20 9H10a6 6 0 0 0 0 12h3"/>',
    "zoomin": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.8-4.8M10.5 8v5M8 10.5h5"/>',
    "zoomout": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.8-4.8M8 10.5h5"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><path d="M20 20l-4.8-4.8"/>',
    "fitwidth": '<path d="M3 4v16M21 4v16M7 12h10M10 9l-3 3 3 3M14 9l3 3-3 3"/>',
    "fitpage": '<rect x="6" y="3" width="12" height="18" rx="1"/>'
    '<path d="M12 7v10M9.5 9.5L12 7l2.5 2.5M9.5 14.5L12 17l2.5-2.5"/>',
    "up": '<path d="M6 15l6-6 6 6"/>',
    "down": '<path d="M6 9l6 6 6-6"/>',
    "select": '<path d="M5 3l14 7-6 2-2 6z"/>',
    "highlight": '<path d="M4 19.5h16" stroke="#f2c200" stroke-width="4"/><path d="M7 15l5-12 5 12M9 11h6"/>',
    "underline": '<path d="M7 4v7a5 5 0 0 0 10 0V4M5 20h14"/>',
    "strikeout": '<path d="M17 7.5C17 5.5 15 4 12 4S7 5.5 7 7.5 9 11 12 12s5 2 5 4.5-2 3.500-5 3.500-5-1.500-5-3.500M4 12h16"/>',
    "note": '<path d="M4 4h16v12H10l-5 4v-4H4z"/><path d="M8 8h8M8 12h5"/>',
    "text": '<path d="M5 6V4h14v2M12 4v16M9 20h6"/>',
    "ink": '<path d="M4 20l1-4L16 5l3 3L8 19z"/><path d="M14 7l3 3"/>',
    "rect": '<rect x="4" y="6" width="16" height="12" rx="1"/>',
    "ellipse": '<ellipse cx="12" cy="12" rx="8" ry="6"/>',
    "line": '<path d="M5 19L19 5"/>',
    "arrow": '<path d="M5 19L19 5M11 5h8v8"/>',
    "sign": '<path d="M3 16c3-8 5-10 6-9s-2 8 0 8 3-5 5-5 1 4 3 4 2-1 4-2M3 20.500h18"/>',
    "sidebar": '<rect x="3" y="4" width="18" height="16" rx="1.5"/><path d="M9 4v16"/>',
    "image": '<rect x="3" y="5" width="18" height="14" rx="1.5"/><circle cx="8.5" cy="10" r="1.6"/>'
    '<path d="M4 17l5-5 4 4 2.500-2.500L20 17"/>',
    "redact": '<rect x="4" y="3" width="16" height="18" rx="1.5"/><path d="M7.500 7.500h9M7.500 17h6"/>'
    '<rect x="7" y="10.500" width="10" height="3.500" fill="{c}"/>',
    "trash": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
}

_cache: dict = {}


def _render(name: str, color: QColor, size: int, dpr: float) -> QPixmap:
    svg = _SVG.format(c=color.name(), body=_ICONS[name].replace("{c}", color.name()))
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    pixmap = QPixmap(int(size * dpr), int(size * dpr))
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, 0, size * dpr, size * dpr))
    painter.end()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


def icon(name: str) -> QIcon:
    palette = QApplication.palette()
    color = palette.color(QPalette.ColorRole.WindowText)
    key = (name, color.name())
    if key not in _cache:
        disabled = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText)
        ic = QIcon()
        for dpr in (1.0, 2.0):
            ic.addPixmap(_render(name, color, 24, dpr), QIcon.Mode.Normal)
            ic.addPixmap(_render(name, disabled, 24, dpr), QIcon.Mode.Disabled)
        _cache[key] = ic
    return _cache[key]


def swatch(color: QColor, size: int = 16) -> QIcon:
    """A rounded colour chip, for the colour button and palette menu."""
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(0, 0, 0, 90))
    painter.setBrush(color)
    painter.drawRoundedRect(QRectF(1, 1, size * 2 - 2, size * 2 - 2), 6, 6)
    painter.end()
    pixmap.setDevicePixelRatio(2.0)
    return QIcon(pixmap)
