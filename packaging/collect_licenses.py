"""Put every bundled component's licence text next to the
frozen programs, in <frozen-folder>/licenses/. Run with the Python that
froze the build (its installed packages are the bundled ones):

    <venv>/bin/python packaging/collect_licenses.py <frozen-folder>

Copies each installed distribution's own licence files, Python's licence,
and the full GPL-3.0 / LGPL-3.0 texts kept in packaging/licenses/. Fails when
a bundled distribution or Python itself has no licence text, so a build
never ships without one.
"""

from __future__ import annotations

import re
import shutil
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
LICENCE_FILE = re.compile(r"(^|/)(LICEN[CS]E|COPYING|NOTICE)[^/]*$", re.IGNORECASE)
# build tools that never reach the frozen folder (PyInstaller itself does:
# its bootloader starts both programs, so its licence ships)
NOT_BUNDLED = {"pip", "setuptools", "pyinstaller-hooks-contrib", "altgraph",
               "packaging", "wheel", "pefile", "pywin32-ctypes", "macholib"}


def normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def not_bundled(name: str) -> bool:
    return normal(name) in NOT_BUNDLED


def python_licence() -> Path | None:
    candidates = [Path(sysconfig.get_paths()["stdlib"]) / "LICENSE.txt",
                  Path(sys.base_prefix) / "LICENSE.txt"]   # python.org's Windows Python
    candidates += sorted(Path("/usr/share/licenses").glob(f"python{sys.version_info[0]}*/LICENSE"))
    return next((p for p in candidates if p.is_file()), None)


def _declared(dist, folder: Path) -> bool:
    """A wheel without a licence file (PySide6-Essentials, shiboken6): write
    the licence its metadata declares, pointing at the full text kept here."""
    fields = [f"{key}: {value}" for key in ("License-Expression", "License", "Classifier")
              for value in (dist.metadata.get_all(key) or [])
              if key != "Classifier" or value.startswith("License ::")]
    if not fields:
        return False
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "LICENSE-declared.txt").write_text(
        "This package ships no licence file; its metadata declares:\n\n"
        + "\n".join(fields)
        + "\n\nThe full texts are in GPL-3.0.txt and LGPL-3.0.txt in this folder's parent.\n",
        encoding="utf-8")
    return True


def main(target: Path) -> int:
    out = target / "licenses"
    out.mkdir(parents=True, exist_ok=True)
    missing, seen = [], set()
    for dist in metadata.distributions():
        name = dist.metadata["Name"]
        if not_bundled(name) or normal(name) in seen:
            continue        # a venv may list a package twice (lib and lib64)
        seen.add(normal(name))
        folder = out / f"{name}-{dist.version}"
        files = [f for f in (dist.files or []) if LICENCE_FILE.search(str(f))]
        if not files:
            if not _declared(dist, folder):
                missing.append(name)
            continue
        for f in files:
            dest = folder / str(f).split(".dist-info/", 1)[-1]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist.locate_file(f), dest)
    py = python_licence()
    if py is None:
        missing.append("Python")
    else:
        shutil.copyfile(py, out / f"Python-{sys.version_info[0]}.{sys.version_info[1]}-LICENSE.txt")
    for text in sorted((HERE / "licenses").glob("*.txt")):
        shutil.copyfile(text, out / text.name)
    shutil.copyfile(HERE / "THIRD_PARTY_LICENSES.txt", target / "THIRD_PARTY_LICENSES.txt")
    if missing:
        print("no licence text found for: " + ", ".join(sorted(missing)), file=sys.stderr)
        return 1
    print(f"licences: {sum(1 for _ in out.rglob('*') if _.is_file())} files in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
