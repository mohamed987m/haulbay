"""Category folders for downloads: one pure
function from the file extension, then the MIME type's top level, then
Other."""

from __future__ import annotations

CATEGORIES = ("Video", "Audio", "Compressed", "Programs", "Documents", "Other")

_BY_EXT = {
    "Video": "mp4 m4v mkv webm mov avi wmv flv mpg mpeg ts m2ts 3gp ogv",
    "Audio": "mp3 m4a aac flac wav ogg oga opus wma aiff alac mka",
    "Compressed": "zip rar 7z tar gz tgz bz2 tbz xz txz zst lz lzma iso cab",
    "Programs": "exe msi deb rpm appimage apk dmg pkg flatpak snap run bin sh",
    "Documents": "pdf doc docx odt rtf txt md xls xlsx ods csv ppt pptx odp epub",
}
_EXT = {ext: cat for cat, exts in _BY_EXT.items() for ext in exts.split()}
_MIME_TOP = {"video": "Video", "audio": "Audio", "text": "Documents"}


def category(name: str, mime: str = "") -> str:
    """The folder a file goes to, from its name's extension, else its MIME."""
    lower = (name or "").lower()
    if lower.endswith((".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst")):
        return "Compressed"
    stem, dot, ext = lower.rpartition(".")
    if dot and stem and ext in _EXT:
        return _EXT[ext]
    top = (mime or "").split("/", 1)[0].strip().lower()
    return _MIME_TOP.get(top, "Other")
