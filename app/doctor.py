"""Plain-language self-check for Haulbay (--doctor).

Every check prints OK or FAIL plus the next step to fix it. No exceptions,
no tracebacks - only messages a user can act on.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import NATIVE_HOST_MANIFEST_NAME
from .store import settings as cfg
from .media import tools
from .platform import spawn


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    warn: bool = False  # advisory only: reported as WARN, exits 0


def _check_pyside6() -> Check:
    try:
        import PySide6
        from PySide6.QtCore import qVersion

        return Check("Python + PySide6", True,
                     f"PySide6 {getattr(PySide6, '__version__', '?')} "
                     f"(Qt {qVersion()}) on {sys.version.split()[0]}")
    except Exception as e:  # ImportError or a broken install
        return Check("Python + PySide6", False,
                     f"PySide6 could not be imported ({e.__class__.__name__}). "
                     f"Fix: {sys.executable} -m pip install \"PySide6-Essentials>=6.8,<6.13\"")


def _on_windows() -> bool:
    """Platform-specific spot: the doctor's Windows
    lines; the Linux ones (~/.mozilla manifest, socket wrapper, snap/flatpak,
    apt) mean nothing there."""
    from .platform import SYSTEM
    return SYSTEM == "win32"


def _check_ffmpeg() -> Check:
    path = tools.find_tool("ffmpeg")
    if not path:
        if _on_windows():
            return Check("ffmpeg", False, "ffmpeg was not found. Fix: reinstall "
                         "Haulbay (it brings its own ffmpeg).")
        return Check("ffmpeg", False,
                     "ffmpeg was not found. Fix: install it (for example "
                     "'sudo apt install ffmpeg'), or set HAULBAY_FFMPEG "
                     "to its path, or 'pip install imageio-ffmpeg'.")
    try:
        r = subprocess.run([path, "-hide_banner", "-version"],
                           capture_output=True, text=True, timeout=30,
                           **spawn.popen_kwargs())
        first = (r.stdout or "").splitlines()[0] if r.stdout else ""
        if r.returncode != 0:
            raise RuntimeError(f"exit code {r.returncode}")
        return Check("ffmpeg", True, f"{first} ({path})")
    except Exception as e:
        fix = ("reinstall Haulbay" if _on_windows() else
               "reinstall ffmpeg, or point HAULBAY_FFMPEG at a working binary")
        return Check("ffmpeg", False,
                     f"ffmpeg could not run ({e.__class__.__name__}). "
                     f"Fix: {fix} (currently: {path}).")


def check_page_reader() -> Check:
    """Add link reads video pages with yt-dlp."""
    import importlib
    from .hls.page_reader import INSTALL
    try:
        version = importlib.import_module("yt_dlp.version").__version__
    except ImportError:
        return Check("page reader", True,
                     "yt-dlp is not installed for this Python, so Add link cannot read "
                     f"video pages. Fix (Ubuntu, Debian): {INSTALL}", warn=True)
    except Exception as e:      # noqa: BLE001 - a half-installed yt-dlp never stops the doctor
        return Check("page reader", True,
                     f"yt-dlp could not be loaded ({e.__class__.__name__}). Fix: {INSTALL}",
                     warn=True)
    return Check("page reader", True, f"yt-dlp {version}")


def manifest_candidates() -> list[Path]:
    """Every profile location that could hold the manifest (classic first)."""
    home = Path.home()
    paths = [home / ".mozilla" / "native-messaging-hosts" / f"{NATIVE_HOST_MANIFEST_NAME}.json"]
    if (home / ".var" / "app" / "org.mozilla.firefox").is_dir():
        paths.append(home / ".var" / "app" / "org.mozilla.firefox" / "config"
                     / "mozilla" / "native-messaging-hosts" / f"{NATIVE_HOST_MANIFEST_NAME}.json")
    snap = home / "snap" / "firefox" / "current" / ".mozilla" / "native-messaging-hosts"
    if snap.is_dir():
        paths.append(snap / f"{NATIVE_HOST_MANIFEST_NAME}.json")
    return paths


def _register_hint() -> str:
    """An installed app registers itself; from source install.sh does."""
    if spawn.frozen():
        return "run `haulbay --register` (or start Haulbay once)"
    return "run ./install.sh in the project folder (it registers the host for the current user)"


def _start_hint() -> str:
    return "haulbay" if spawn.frozen() else "python3 -m app.main"


def _check_manifest() -> Check:
    found: list[Path] = []
    for path in manifest_candidates():
        if path.is_file():
            found.append(path)
    if not found:
        classic = manifest_candidates()[0]
        return Check("Native messaging manifest", False,
                     f"{classic} is missing. The extension cannot reach the app. "
                     f"Fix: {_register_hint()}.")
    details = []
    usable = False  # at least one manifest must reach a real wrapper
    for path in found:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            wrapper = Path(data.get("path", ""))
            if not wrapper.is_file():
                details.append(f"{path} points at {wrapper}, which does not exist")
            else:
                usable = True
                details.append(f"{path} -> {wrapper}")
        except (OSError, ValueError) as e:
            details.append(f"{path} is unreadable ({e.__class__.__name__})")
    if not usable:
        details.append(f"Fix: {_register_hint()}")
    return Check("Native messaging manifest", usable, "; ".join(details))


def _check_wrapper() -> Check:
    wrapper = None
    for path in manifest_candidates():
        if path.is_file():
            try:
                wrapper = Path(json.loads(path.read_text(encoding="utf-8")).get("path", ""))
                break
            except (OSError, ValueError):
                continue
    if not wrapper or not wrapper.is_file():
        return Check("Extension channel", False,
                     "No native-messaging wrapper was found, so the socket path "
                     f"could not be tested. Fix: {_register_hint()}, then start the "
                     f"app once ({_start_hint()}).")
    # run the wrapper exactly like Firefox would: no stdin, XDG_RUNTIME_DIR set
    env = dict(os.environ)
    env["HAULBAY_NO_AUTOSTART"] = "1"  # a read-only self-check never starts the app
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        env["XDG_RUNTIME_DIR"] = runtime
    else:
        env.pop("XDG_RUNTIME_DIR", None)
    hello = json.dumps({
        "v": 2, "type": "hello", "id": "doctor",
        "extension_version": "doctor", "protocol": 2,
    }).encode("utf-8")
    framed = struct.pack("<I", len(hello)) + hello
    p = None
    try:
        p = subprocess.Popen([str(wrapper)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             env=env, **spawn.popen_kwargs())
        p.stdin.write(framed)
        p.stdin.flush()
        ready, _, _ = select.select([p.stdout], [], [], 120)
        if not ready:
            return Check("Extension channel", False,
                         f"{wrapper} did not answer within 120 s. Fix: check "
                         f"that the file is executable and that python can run it.")
        head = p.stdout.read(4)
        if len(head) < 4:
            err = p.stderr.read(500).decode("utf-8", "replace").strip()
            return Check("Extension channel", False,
                         f"{wrapper} printed nothing. Fix: re-run ./install.sh."
                         + (f" ({err})" if err else ""))
        (length,) = struct.unpack("<I", head)
        raw = p.stdout.read(length)
        payload = json.loads(raw.decode())
    except (OSError, ValueError, UnicodeDecodeError) as e:
        return Check("Extension channel", False,
                     f"{wrapper} could not be tested ({e.__class__.__name__}). "
                     f"Fix: 'chmod +x {wrapper}' and re-run ./install.sh.")
    finally:
        if p is not None:
            try:
                p.stdin.close()
            except OSError:
                pass
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill()
            for stream in (p.stdout, p.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
    if payload.get("ok") or payload.get("type") in ("welcome", "pong"):
        return Check("Extension channel", True,
                     "the app answered the wrapper over the Unix socket")
    if payload.get("error") == "app-not-running":
        return Check("Extension channel", True,
                     "the wrapper works; it says the app is not running right now "
                     "- that is expected when the app is closed. Fix: start the "
                     f"app ({_start_hint()}), it can stay in the tray.")
    return Check("Extension channel", False,
                 f"the wrapper replied {payload}. Fix: {_register_hint()}, then "
                 f"start the app once.")


def detect_firefox_types() -> list[str]:
    """["classic", "flatpak", "snap"] - which Firefox builds are present.

    Mirrors install.sh's detection: profile directories, plus the flatpak /
    snap commands when they can list Firefox.
    """
    home = Path.home()
    kinds = []
    # --doctor must not write to HOME. flatpak/snap can create cache files,
    # so run those probes with a throw-away HOME and XDG dirs.
    with tempfile.TemporaryDirectory(prefix="haulbay-doctor-") as tmp:
        env = dict(os.environ)
        env.update(HOME=tmp, XDG_CACHE_HOME=tmp, XDG_CONFIG_HOME=tmp,
                   XDG_STATE_HOME=tmp)
        flatpak = shutil.which("flatpak")
        if (home / ".var" / "app" / "org.mozilla.firefox").is_dir() or (
                flatpak
                and subprocess.run(["flatpak", "list", "--app"],
                                   capture_output=True, timeout=20,
                                   env=env, **spawn.popen_kwargs()).returncode == 0
                and b"org.mozilla.firefox" in subprocess.run(
                    ["flatpak", "list", "--app"], capture_output=True,
                    timeout=20, env=env, **spawn.popen_kwargs()).stdout):
            kinds.append("flatpak")
        if (home / "snap" / "firefox" / "current").is_dir() or (
                shutil.which("snap")
                and subprocess.run(["snap", "list", "firefox"],
                                   capture_output=True, timeout=20,
                                   env=env, **spawn.popen_kwargs()).returncode == 0):
            kinds.append("snap")
    return kinds


def check_firefox_type() -> Check:
    kinds = detect_firefox_types()
    if not kinds:
        return Check("Firefox build", True,
                     "classic deb/tarball Firefox profile (~/.mozilla); "
                     "this is the supported build.")
    parts = []
    if "snap" in kinds:
        # The human verified Snap Firefox works with the user-level
        # ~/.mozilla/native-messaging-hosts connection file (one machine,
        # Firefox 155 snap). Keep the information, not a warning.
        parts.append("Snap Firefox detected: verified working on one machine "
                     "(Firefox 155 snap) with the user-level "
                     "~/.mozilla/native-messaging-hosts connection file. "
                     "Other Snap builds may differ.")
    if "flatpak" in kinds:
        parts.append("Flatpak Firefox detected: native messaging there is "
                     "unverified and not supported")
    if "flatpak" in kinds:
        parts.append("Fix: install Mozilla's own Firefox from the .deb or the "
                     "tarball (mozilla.org/firefox); that build is supported.")
    if not ({"flatpak"} & set(kinds)):
        return Check("Firefox build", True, "; ".join(parts), warn=False)
    return Check("Firefox build", True, "; ".join(parts), warn=True)


def _check_output_dir(out_dir: str) -> Check:
    # --doctor is read-only: never create the folder or a probe file.
    if not out_dir:
        return Check("Output folder", False,
                     "No download folder is configured. Fix: Settings in the app.")
    path = Path(out_dir)
    if path.exists():
        if not path.is_dir():
            return Check("Output folder", False,
                         f"'{out_dir}' is not a folder. "
                         f"Fix: pick another folder in Settings.")
        if not os.access(path, os.W_OK | os.X_OK):
            return Check("Output folder", False,
                         f"'{out_dir}' is not writable. "
                         f"Fix: choose a folder you own, or fix its permissions.")
        free = shutil.disk_usage(path).free
        return Check("Output folder", True,
                     f"{out_dir} is writable ({free / 1e9:.1f} GB free)")
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.exists() or not os.access(parent, os.W_OK | os.X_OK):
        return Check("Output folder", False,
                     f"'{out_dir}' could not be created ({parent} is not "
                     f"writable). Fix: pick another folder in Settings.")
    free = shutil.disk_usage(parent).free
    return Check("Output folder", True,
                 f"{out_dir} will be created on the first download "
                 f"({free / 1e9:.1f} GB free)")


def check_chromium() -> Check:
    """Where the Chrome family finds the app (information
    only: Firefox users need none of it)."""
    from .platform import register
    if not register.CHROMIUM_ADDON_IDS:
        return Check("Chrome-family connection", True,
                     "no Chrome-family add-on id in this version (Firefox only)")
    ours = [str(p) for p in register.chromium_manifest_paths() if p.is_file()]
    return Check("Chrome-family connection", True,
                 "; ".join(ours) if ours else
                 f"none written yet (the app writes them at its start for each "
                 f"Chrome-family browser it finds). Fix: {_register_hint()}.")


def check_windows_firefox() -> Check:
    """Windows: the host Firefox would start, from the registry entry the
    installer wrote (HKLM; this user's own HKCU key wins), and it exists."""
    from .platform.windows import register as win_register
    host = win_register.registered_host()
    if not host:
        return Check("Firefox connection", False,
                     "Firefox has no Haulbay entry in the registry, so the add-on "
                     "cannot reach the app. Fix: reinstall Haulbay.")
    if not Path(host).is_file():
        return Check("Firefox connection", False,
                     f"the registry names {host}, which does not exist. "
                     "Fix: reinstall Haulbay.")
    return Check("Firefox connection", True, f"Firefox starts {host}")


def check_windows_channel() -> Check:
    """Windows: the app's named pipe answers (read-only: connect, close).
    A closed app is fine: the add-on starts it when it needs it."""
    from .platform import channel, paths
    try:
        channel.connect(paths.socket_path(), timeout=5).close()
    except FileNotFoundError:
        return Check("Extension channel", True,
                     "the app is not running right now - that is expected when it "
                     "is closed; the add-on starts it when it needs it.")
    except TimeoutError:
        return Check("Extension channel", True,
                     "the app is running and busy right now (every channel in use).")
    except PermissionError:
        return Check("Extension channel", False,
                     "Haulbay's channel belongs to another account, so the app "
                     "refused it. Fix: restart Windows, then start Haulbay.")
    except OSError as e:
        return Check("Extension channel", False,
                     f"the app did not answer ({e.__class__.__name__}). Fix: quit "
                     "Haulbay from the tray and start it again.")
    return Check("Extension channel", True, "the app answered on its channel")


def _windows_checks(settings) -> list[Check]:
    return [_check_pyside6(), _check_ffmpeg(), check_page_reader(),
            check_windows_firefox(), check_chromium(), check_windows_channel(),
            *_check_output_dirs(settings)]


def run_checks(settings: cfg.Settings | None = None) -> list[Check]:
    settings = settings or cfg.Settings.load()
    if _on_windows():
        return _windows_checks(settings)
    return [
        _check_pyside6(),
        _check_ffmpeg(),
        check_page_reader(),
        check_firefox_type(),
        _check_manifest(),
        check_chromium(),
        _check_wrapper(),
        *_check_output_dirs(settings),
    ]


def _check_output_dirs(settings) -> list[Check]:
    """One check per distinct folder the six categories are
    saved in (the user's choice, else Downloads/<category>), read-only."""
    from .core.categories import CATEGORIES
    by_folder: dict[str, list[str]] = {}
    for category in CATEGORIES:
        by_folder.setdefault(settings.folder_for(category), []).append(category)
    checks = []
    for folder, cats in by_folder.items():
        check = _check_output_dir(folder)
        if len(by_folder) > 1:
            check = Check(check.name, check.ok, f"{', '.join(cats)}: {check.detail}",
                          warn=getattr(check, "warn", False))
        checks.append(check)
    return checks


def format_report(checks: list[Check]) -> str:
    width = max(len(c.name) for c in checks) + 2
    lines = ["Haulbay self-check", ""]
    for c in checks:
        if c.warn:
            state = "WARN"
        else:
            state = "OK  " if c.ok else "FAIL"
        lines.append(f"{c.name.ljust(width)}{state}  {c.detail}")
    passed = sum(1 for c in checks if c.ok)   # WARN counts as passed
    lines.append("")
    lines.append(f"Result: {passed} of {len(checks)} checks passed"
                 + (f", {sum(1 for c in checks if c.warn)} warning(s)." if any(c.warn for c in checks) else "."))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    checks = run_checks()
    print(format_report(checks))
    return 0 if all(c.ok for c in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
