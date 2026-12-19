# PyInstaller spec.
# One folder, two programs: `haulbay` (the app; windowed on Windows) and
# `haulbay-host` (the Firefox native-messaging host; console, no Qt).
# Build from the repository root:
#   pyinstaller --noconfirm --distpath <out> --workpath <tmp> packaging/haulbay.spec
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent          # noqa: F821 (SPECPATH is set by PyInstaller)
WINDOWS = sys.platform == "win32"
# the mark on both programs (tools/build_icons.py --windows)
ICON = str(ROOT / "packaging" / "windows" / "haulbay.ico") if WINDOWS else None

# the platform seams load app/platform/windows/<module>.py by name on Windows
seams = collect_submodules("app.platform",
                           filter=lambda name: WINDOWS or ".windows" not in name)
# Qt beyond QtCore/QtGui/QtWidgets is never imported: keep it out
qt_unused = ["PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtSql",
             "PySide6.QtTest", "PySide6.QtDBus", "PySide6.QtOpenGL",
             "PySide6.QtOpenGLWidgets", "PySide6.QtPrintSupport", "PySide6.QtSvg",
             "PySide6.QtXml", "PySide6.QtConcurrent"]
not_needed = ["tkinter", "unittest", "pydoc", "test", "readline"]

# --- system libraries ---
# Libraries every Linux desktop has, in versions matched to its graphics
# drivers: taken from the system (the packages depend on them), never copied
# from the old build base. An old libstdc++ or libxcb next to a newer Mesa
# breaks it; the PySide6 wheel uses the system's too.
SYSTEM_LIBS = re.compile(
    r"^lib(stdc\+\+|gcc_s|mvec|X11|X11-xcb|Xau|Xext|Xrender|xcb[\w-]*|xkbcommon[\w-]*"
    r"|fontconfig|freetype|harfbuzz|graphite2|png16|brotli\w*|glib-2\.0|gio-2\.0"
    r"|gobject-2\.0|gmodule-2\.0|gthread-2\.0|dbus-1|systemd|EGL|GL|GLX|GLdispatch"
    r"|OpenGL|drm|gbm|wayland-\w+|selinux|mount|blkid|pcre2?(-\w+)?|cap|gcrypt"
    r"|gpg-error|lz4|zstd|readline|tinfo)\.so")


def from_build_base(entry) -> bool:
    """Keep this binary in the frozen folder (Linux: not a desktop library)."""
    return not SYSTEM_LIBS.match(Path(entry[0]).name)
# --- system libraries ---

app_a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launch_app.py")],
    pathex=[str(ROOT)],
    hiddenimports=collect_submodules("app") + seams + collect_submodules("yt_dlp"),   # the page reader
    datas=collect_data_files("imageio_ffmpeg", subdir="binaries"),    # T5 fallback ffmpeg
    excludes=qt_unused + not_needed,
)
host_a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launch_host.py")],
    pathex=[str(ROOT)],
    hiddenimports=seams,
    excludes=["PySide6", "shiboken6", "requests", "cryptography", "imageio_ffmpeg"]
             + not_needed,
)

if not WINDOWS:
    app_a.binaries = [b for b in app_a.binaries if from_build_base(b)]
    host_a.binaries = [b for b in host_a.binaries if from_build_base(b)]

app_exe = EXE(  # noqa: F821
    PYZ(app_a.pure), app_a.scripts, [], exclude_binaries=True,  # noqa: F821
    name="haulbay", console=not WINDOWS, upx=False, icon=ICON,
)
host_exe = EXE(  # noqa: F821
    PYZ(host_a.pure), host_a.scripts, [], exclude_binaries=True,  # noqa: F821
    name="haulbay-host", console=True, upx=False, icon=ICON,
)
COLLECT(  # noqa: F821
    app_exe, app_a.binaries, app_a.datas,
    host_exe, host_a.binaries, host_a.datas,
    name="haulbay", upx=False,
)
