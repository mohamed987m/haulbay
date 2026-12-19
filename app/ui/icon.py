"""The app's window and tray icon: the H bay mark of `brand/mark.svg`,
painted here so no SVG plugin is needed (`tools/build_icons.py` writes the
add-on's PNG icons from it)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

from . import theme


def make_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 96, 128, 256):
        pix = QPixmap(size, size)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(size / 64, size / 64)      # the mark is drawn on a 64 unit grid
        p.setBrush(QColor(theme.ICON_TILE))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(2, 2, 60, 60, 14, 14)
        p.setBrush(Qt.NoBrush)
        # the load first, so the walls sit on top of its ends
        p.setPen(QPen(QColor(theme.ICON_LOAD), 8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF([QPointF(20, 27), QPointF(32, 39), QPointF(44, 27)]))
        p.setPen(QPen(QColor(theme.ICON_MARK), 8, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(20, 15), QPointF(20, 49))
        p.drawLine(QPointF(44, 15), QPointF(44, 49))
        p.end()
        icon.addPixmap(pix)
    return icon
