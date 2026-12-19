#!/usr/bin/env python3
"""Write the extension's PNG icons from the app's own painted mark.

Run from the project root after the mark changes:
    QT_QPA_PLATFORM=offscreen python3 tools/build_icons.py
    QT_QPA_PLATFORM=offscreen python3 tools/build_icons.py --linux   # the Linux menu icons
    QT_QPA_PLATFORM=offscreen python3 tools/build_icons.py --windows # the Windows .ico
"""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

qt = QApplication.instance() or QApplication([])
from app.ui.icon import make_icon

icon = make_icon()


def write_ico(path: Path, sizes=(16, 24, 32, 48, 64, 128, 256)) -> None:
    """One .ico with every size as a PNG entry. Qt's own ICO
    writer keeps a single image, so the small container is written here."""
    pngs = []
    for size in sizes:
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        image = icon.pixmap(size, size).toImage()
        if image.width() != size:
            sys.exit(f"the {size} px icon came out {image.width()} px wide")
        if not image.save(buf, "PNG"):
            sys.exit(f"could not draw the {size} px icon")
        pngs.append(bytes(buf.data()))
    head = struct.pack("<HHH", 0, 1, len(sizes))
    offset = len(head) + 16 * len(sizes)
    entries = b""
    for size, png in zip(sizes, pngs):
        # width and height 0 mean 256; 32 bits per pixel; data offset
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    path.write_bytes(head + entries + b"".join(pngs))
    print(path.relative_to(ROOT))


if "--windows" in sys.argv[1:]:
    write_ico(ROOT / "packaging" / "windows" / "haulbay.ico")
    sys.exit(0)
# --linux: only the hicolor sizes of the Linux menu entry
if "--linux" in sys.argv[1:]:
    targets = [(size, ROOT / "packaging" / "linux" / "icons" / "hicolor"
                / f"{size}x{size}" / "apps" / "haulbay.png")
               for size in (16, 22, 24, 32, 48, 64, 128, 256)]
else:      # the sizes extension/manifest.json names
    targets = [(size, ROOT / "extension" / "icons" / f"icon{size}.png")
               for size in (16, 32, 48, 96)]
for size, path in targets:
    path.parent.mkdir(parents=True, exist_ok=True)
    # explicit checks, not assert: python -O would skip those silently
    if not icon.pixmap(size, size).save(str(path)):
        sys.exit(f"could not write {path}")
    if QImage(str(path)).width() != size:
        sys.exit(f"{path} is not {size} px wide")
    print(path.relative_to(ROOT))
