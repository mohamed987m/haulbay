"""Checking for a newer Haulbay.

One plain GET of the release list: no cookie, no login, nothing about the
user. Every address is built from RELEASES_REPO, never from the reply. Every
answer is one plain sentence (SC-006); nothing here touches Qt.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
import urllib3

from app import __version__
from app.media import tools
from app.platform import paths, private, reveal, spawn
from app.support.upload import allowed, no_auth

log = logging.getLogger("haulbay")

# "OWNER/REPO" of the public repository; written in by the one commit right
# before the repository goes public. Empty:
# this copy does not check (forks too), like an empty REPORT_URL.
RELEASES_REPO = "mohamed987m/haulbay"

# The project's two Ed25519 PUBLIC keys (main, backup), 64 hex characters each,
# made with tools/sign_release.py --new-key. Empty:
# no release can be confirmed, so nothing is ever downloaded or installed.
RELEASE_KEYS: tuple[str, ...] = (
    "68a946bd58c0e42fcf888021692170d0769e0d351e4d7c986539b623e549bb1b",  # main
    "4232dc370d582a71f6f3c183896901b551927cfbf249eae6cc679ad17d9a85b2",  # backup
)

SUMS_NAME, SIG_NAME = "SHA256SUMS", "SHA256SUMS.sig"
MAX_SUMS_BYTES = 64 * 1024
# a release file name: also checked by tools/sign_release.py before signing
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,200}")
_SUM_LINE = re.compile(r"([0-9a-f]{64})  (" + FILE_NAME.pattern + ")")

API_BASE = "https://api.github.com"
PAGE_BASE = "https://github.com"
TIMEOUT = (5, 10)            # connect, read (plan 3.2)
DEADLINE = 15.0              # the whole check, a trickling server included
MAX_REPLY_BYTES = 1024 * 1024
MAX_REDIRECTS = 2
MAX_NOTES = 20_000

NEWER, NEWEST, NO_CONNECTION, TOO_MANY, NO_RELEASE, BAD_ANSWER, UNREADABLE, NOT_SET_UP = (
    "newer", "newest", "no connection", "too many", "no release", "bad answer",
    "unreadable", "not set up")

MESSAGES = {
    NO_CONNECTION: ("Could not check for updates: no connection. Check your internet "
                    "connection and try again later."),
    TOO_MANY: ("Could not check for updates: too many checks from your internet "
               "connection. Try again in an hour, or open the download page."),
    NO_RELEASE: "No published release was found yet. Try again later.",
    BAD_ANSWER: ("Could not check for updates: the release server did not answer "
                 "properly. Try again later, or open the download page."),
    UNREADABLE: "Could not read the newest version. Open the download page to see it.",
    NOT_SET_UP: "Checking for updates is not set up in this copy of Haulbay.",
}
# the answers that offer "Open download page" (plan 3.3)
OFFER_PAGE = (NEWER, TOO_MANY, BAD_ANSWER, UNREADABLE)

_VERSION = re.compile(r"v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")


@dataclass(frozen=True)
class Check:
    outcome: str
    message: str
    version: str = ""
    notes: str = ""
    assets: dict = field(default_factory=dict)    # name -> (size, digest or None)


def parse_version(tag) -> tuple | None:
    """`v<MAJOR.MINOR.PATCH>`, ASCII digits, no leading zeros; else None."""
    if not isinstance(tag, str):
        return None
    m = _VERSION.fullmatch(tag)
    return tuple(int(n) for n in m.groups()) if m else None


def clean_notes(text) -> str:
    """Release notes for plain display: no control, direction-override or
    zero-width characters (new line and tab stay), at most MAX_NOTES."""
    if not isinstance(text, str):
        return ""
    text = text.replace("\r\n", "\n")
    # control (Cc; new line and tab kept), surrogates (Cs) and every invisible
    # format character (Cf: zero-width, direction overrides, BOM, tags)
    text = "".join(c for c in text
                   if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs", "Cf"))
    if len(text) > MAX_NOTES:
        text = text[:MAX_NOTES] + "\n… (the rest is on the download page)"
    return text


def page_url(repo: str | None = None) -> str:
    repo = RELEASES_REPO if repo is None else repo
    return f"{PAGE_BASE}/{repo}/releases/latest" if repo else ""


def file_url(repo: str, version: str, name: str) -> str:
    return f"{PAGE_BASE}/{repo}/releases/download/v{version}/{name}"


def _fail(outcome: str, why: str) -> Check:
    log.info("update check (%s): failed (%s)", why, outcome)
    return Check(outcome, MESSAGES[outcome])


def _get(url: str, timeout, deadline: float):
    """(status, body bytes or None when over the cap). Redirects only inside
    the first address's host, at most MAX_REDIRECTS; else BAD_ANSWER raised."""
    origin = urlsplit(url)[:2]
    connect, read = timeout
    for _ in range(MAX_REDIRECTS + 1):
        left = deadline - time.monotonic()
        if left <= 0:
            raise _Bad
        # identity: the 1 MB cap counts the bytes sent, no gzip bomb
        response = requests.get(url, timeout=(min(connect, left), min(read, left)),
                                allow_redirects=False, stream=True, auth=no_auth, headers={
                                    "Accept": "application/vnd.github+json",
                                    "Accept-Encoding": "identity",
                                    "X-GitHub-Api-Version": "2022-11-28",
                                    "User-Agent": f"Haulbay/{__version__}"})
        with response:
            if response.is_redirect:
                url = urljoin(url, response.headers.get("Location", ""))
                if urlsplit(url)[:2] != origin:
                    raise _Bad
                continue
            body = b""
            while len(body) <= MAX_REPLY_BYTES:
                if time.monotonic() > deadline:
                    raise _Bad
                # read1: what has arrived (each wait at most the read timeout),
                # so a trickle meets the deadline; shortcut: urllib3 < 2 has no
                # read1 and waits for the whole chunk (builds pin 2.8)
                reader = getattr(response.raw, "read1", response.raw.read)
                chunk = reader(64 * 1024, decode_content=True)
                if not chunk:
                    return response.status_code, body
                body += chunk
            return response.status_code, None
    raise _Bad


class _Bad(Exception):
    """The server did not answer properly."""


def _releases(data) -> list:
    """[(version tuple, release)] of published app releases; _Bad on a reply
    that is not a list of release objects."""
    if not isinstance(data, list):
        raise _Bad
    found = []
    for item in data:
        if not (isinstance(item, dict) and isinstance(item.get("tag_name"), str)
                and isinstance(item.get("draft"), bool)
                and isinstance(item.get("prerelease"), bool)):
            raise _Bad
        version = parse_version(item["tag_name"])
        if version and not item["draft"] and not item["prerelease"]:
            found.append((version, item))
    return found


def _assets(release: dict) -> dict:
    items = release.get("assets", [])
    if not isinstance(items, list):
        raise _Bad
    assets = {}
    for a in items:
        if not (isinstance(a, dict) and isinstance(a.get("name"), str)
                and type(a.get("size")) is int and isinstance(a.get("digest"), (str, type(None)))):
            raise _Bad
        assets[a["name"]] = (a["size"], a.get("digest"))
    return assets


def check(current: str = __version__, repo: str | None = None, base: str = API_BASE,
          timeout=TIMEOUT, why: str = "button", deadline: float = DEADLINE) -> Check:
    """Ask for the release list and compare with `current`. Never raises;
    no automatic retry, ever (plan 3.2)."""
    repo = RELEASES_REPO if repo is None else repo
    url = f"{base}/repos/{repo}/releases?per_page=10"
    if not repo or not allowed(url):
        log.info("update check (%s): not set up", why)
        return Check(NOT_SET_UP, MESSAGES[NOT_SET_UP])
    try:
        status, body = _get(url, timeout, time.monotonic() + deadline)
    except (requests.exceptions.ConnectTimeout, requests.exceptions.ConnectionError):
        return _fail(NO_CONNECTION, why)
    # a reply cut, stalled or garbled after its headers reaches raw.read as
    # urllib3's own errors, which requests does not wrap
    except (_Bad, requests.exceptions.RequestException, urllib3.exceptions.HTTPError,
            OSError, ValueError):
        return _fail(BAD_ANSWER, why)
    except Exception:     # noqa: BLE001 - never raises; only the outcome is logged
        return _fail(BAD_ANSWER, why)
    if status in (403, 429):
        return _fail(TOO_MANY, why)
    if status == 404:
        return _fail(NO_RELEASE, why)
    if status != 200 or body is None:
        return _fail(BAD_ANSWER, why)
    try:
        data = json.loads(body)
        found = _releases(data)
        if not data:
            return _fail(NO_RELEASE, why)
        if not found:
            return _fail(UNREADABLE, why)
        best, release = max(found, key=lambda pair: pair[0])
        assets = _assets(release)
    except (_Bad, ValueError, RecursionError):
        return _fail(BAD_ANSWER, why)
    version = ".".join(map(str, best))
    have = parse_version("v" + current)
    if have is None or best <= have:     # an unreadable running version: nothing offered
        log.info("update check (%s): newest (have %s)", why, current)
        return Check(NEWEST, f"You have the newest version ({current}).")
    log.info("update check (%s): newer %s (have %s)", why, version, current)
    return Check(NEWER, f"Haulbay {version} is available (you have {current}).",
                 version, clean_notes(release.get("body")), assets)


def verify_sums(sums: bytes, sig: bytes, offered: str, running: str,
                keys: tuple | None = None) -> dict | None:
    """{file name: sha256 hex} when `sums` is signed by one of the built-in
    keys, names exactly the offered version, and that version is newer than
    the running one (no replay, no downgrade). None for anything else: this
    fails closed."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    keys = RELEASE_KEYS if keys is None else keys
    if not (isinstance(sums, bytes) and isinstance(sig, bytes) and len(sig) == 64
            and 0 < len(sums) <= MAX_SUMS_BYTES):
        return None
    for key in keys:
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(sig, sums)
            break
        except (InvalidSignature, ValueError, TypeError):
            continue
    else:
        return None
    try:
        lines = sums.decode("ascii").split("\n")
    except UnicodeDecodeError:
        return None
    if lines[-1] == "":
        lines.pop()
    want, have = parse_version("v" + offered), parse_version("v" + running)
    if (not lines or lines[0] != f"haulbay-release {offered}" or want is None
            or have is None or want <= have):
        return None
    signed = {}
    for line in lines[1:]:
        m = _SUM_LINE.fullmatch(line)
        if not m or m.group(2) in signed:
            return None
        signed[m.group(2)] = m.group(1)
    return signed


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_ok(path, name: str, signed: dict, digest: str | None = None) -> bool:
    """The file matches its signed line (and GitHub's digest, when given);
    a file that does not is deleted at once, never kept."""
    try:
        actual = sha256_of(path)
    except OSError:
        actual = ""
    ok = bool(actual) and signed.get(name) == actual and (digest is None or digest == f"sha256:{actual}")
    if not ok:
        try:
            Path(path).unlink(missing_ok=True)
        except OSError:
            log.info("update: a file that failed its check could not be deleted")
    return ok


# ---- Download update (plan 6.3) and the ready file (6.4)

MAX_FILE_BYTES = 500 * 1024 * 1024
MAX_FILE_REDIRECTS = 5
FILE_TIMEOUT = (10, 30)
# shortcut: one hour for at most 500 MB (about 140 KB/s); a slower line uses
# the download page
DOWNLOAD_DEADLINE = 3600
SPACE_MARGIN = 16 * 1024 * 1024

DOWNLOAD_FAILED = ("The update could not be downloaded. Try again later, or open the "
                   "download page.")
CANNOT_CHECK = ("This release cannot be checked, so Haulbay will not install it. "
                "Install it from the download page.")
NOT_GENUINE = ("The downloaded update could not be confirmed as genuine, so it was "
               "deleted and not installed. Open the download page to install by hand.")
CANCELLED = "The download was cancelled."


@dataclass(frozen=True)
class Download:
    ok: bool
    message: str
    path: Path | None = None


class _Cancelled(Exception):
    """The user pressed Cancel."""


class _Unchecked(Exception):
    """No valid signature for this release."""


class _Missing(_Bad):
    """The release has no such file (404)."""


def clear(folder) -> None:
    """Empty the updates folder (a failed or cancelled download, after an install)."""
    folder = Path(folder)
    if folder.is_symlink() or not folder.is_dir():
        return                      # never follows a link out of the cache
    try:
        for item in folder.iterdir():
            if item.is_dir() and not item.is_symlink():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
    except OSError:
        log.info("update: the updates folder could not be emptied")


def _fetch(url: str, out, limit: int, cancel, progress=None,
           deadline: float | None = None) -> int:
    """Stream `url` into the open file `out`, at most `limit` bytes; at most
    MAX_FILE_REDIRECTS hops, each https (or this computer: the tests). Returns
    the byte count; raises _Bad past `limit`, the deadline or on a refused hop."""
    deadline = deadline or time.monotonic() + DOWNLOAD_DEADLINE
    for _ in range(MAX_FILE_REDIRECTS + 1):
        if not allowed(url):
            raise _Bad
        with requests.get(url, timeout=FILE_TIMEOUT, allow_redirects=False, stream=True,
                          auth=no_auth, headers={"Accept-Encoding": "identity",
                                                 "User-Agent": f"Haulbay/{__version__}"}) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers.get("Location", ""))
                continue
            if r.status_code == 404:
                raise _Missing
            if r.status_code != 200:
                raise _Bad
            done = 0
            # read1: what has arrived, so Cancel and the deadline are seen
            # within one read timeout even on a trickle
            reader = getattr(r.raw, "read1", r.raw.read)
            while chunk := reader(256 * 1024):
                if cancel.is_set():
                    raise _Cancelled
                if time.monotonic() > deadline:
                    raise _Bad
                done += len(chunk)
                if done > limit:
                    raise _Bad
                out.write(chunk)
                if progress is not None:
                    progress(done, limit)
            if cancel.is_set():         # pressed during the last piece
                raise _Cancelled
            return done
    raise _Bad


def _private_file(path: Path):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def _small(url: str, path: Path, cancel) -> bytes:
    """SHA256SUMS or its signature; a release without them cannot be checked."""
    try:
        with _private_file(path) as f:
            _fetch(url, f, MAX_SUMS_BYTES, cancel)
    except _Missing:
        raise _Unchecked from None
    return path.read_bytes()


def download_update(repo: str, version: str, name: str, size: int, digest, folder,
                    running: str = __version__, cancel=None, progress=None,
                    base: str = PAGE_BASE, keys: tuple | None = None) -> Download:
    """Step 1 (plan 6.3): the signed list first, then the file, into `folder`
    (0700, files 0600, under the expected name only). Nothing is installed.
    Every failure empties the folder and is one plain sentence."""
    cancel = cancel or threading.Event()
    if (not FILE_NAME.fullmatch(name or "") or name in (SUMS_NAME, SIG_NAME)
            or parse_version("v" + version) is None
            or type(size) is not int or not 0 < size <= MAX_FILE_BYTES):
        return Download(False, DOWNLOAD_FAILED)
    folder = Path(folder)
    if folder.is_symlink():
        return Download(False, DOWNLOAD_FAILED)

    def address(file: str) -> str:
        return f"{base}/{repo}/releases/download/v{version}/{file}"

    try:
        paths.ensure_private_dir(folder)
        private.chmod(folder, 0o700)
        clear(folder)
        sums = _small(address(SUMS_NAME), folder / SUMS_NAME, cancel)
        sig = _small(address(SIG_NAME), folder / SIG_NAME, cancel)
        signed = verify_sums(sums, sig, version, running, keys)
        if signed is None or name not in signed:
            raise _Unchecked
        if shutil.disk_usage(folder).free < size + SPACE_MARGIN:
            clear(folder)
            needed = -(-size // (1024 * 1024))
            log.info("update: not enough free space")
            return Download(False, f"Not enough free space for the update ({needed} MB needed).")
        path = folder / name
        with _private_file(path) as f:
            got = _fetch(address(name), f, size, cancel, progress)
        if got != size:
            raise _Bad
        log.info("update: download done (size ok)")
    except _Cancelled:
        clear(folder)
        log.info("update: download cancelled")
        return Download(False, CANCELLED)
    except _Unchecked:
        clear(folder)
        log.info("update: signature FAILED")
        return Download(False, CANNOT_CHECK)
    except Exception:      # noqa: BLE001 - a refused hop, a disk or network error: one sentence
        clear(folder)
        log.info("update: download failed")
        return Download(False, DOWNLOAD_FAILED)
    if not file_ok(path, name, signed, digest):
        clear(folder)
        log.info("update: file hash FAILED")
        return Download(False, NOT_GENUINE)
    log.info("update: ready %s", version)
    return Download(True, f"Haulbay {version} is downloaded and checked.", path)


def ready_update(folder, running: str = __version__, keys: tuple | None = None,
                 name: str | None = None):
    """(version, path, signed sha256) of a downloaded update that still checks out (the kept
    signature, a newer version, one plain file, named `name` when given, its
    hash), else None; a folder that fails is emptied (plan 6.4 at the next
    start, 6.6 right before install). Never raises."""
    folder = Path(folder)
    try:
        if folder.is_symlink() or not folder.is_dir():
            return None
        sums, sig = (_bounded(folder / n) for n in (SUMS_NAME, SIG_NAME))
        files = [p for p in folder.iterdir() if p.name not in (SUMS_NAME, SIG_NAME)]
        version = sums.split(b"\n", 1)[0].decode("ascii").removeprefix("haulbay-release ")
        signed = verify_sums(sums, sig, version, running, keys)
        file = files[0] if len(files) == 1 else None
        if (signed is None or file is None or file.is_symlink() or not file.is_file()
                or (name is not None and file.name != name)
                or not file_ok(file, file.name, signed)):
            raise _Bad
    except Exception:      # noqa: BLE001 - any doubt: not ready, and nothing is kept
        clear(folder)
        return None
    return version, file, signed[file.name]


def _bounded(path: Path) -> bytes:
    with open(path, "rb") as f:
        data = f.read(MAX_SUMS_BYTES + 1)
    if len(data) > MAX_SUMS_BYTES:
        raise _Bad
    return data


# ---- the versions Settings > About shows (plan 4)

_TOOL_VERSION = re.compile(r"ffmpeg version ([A-Za-z0-9.+~_-]{1,40})")


def ffmpeg_text(path: str | None, bundled: str | None) -> str:
    """"ffmpeg 9.0.2 (bundled)" / "(your system's)" / "ffmpeg not found"."""
    if not path:
        return "ffmpeg not found"
    try:
        out = subprocess.run([path, "-version"], capture_output=True, timeout=10,
                             stdin=subprocess.DEVNULL, env=reveal.child_env(),
                             **spawn.popen_kwargs()).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return "ffmpeg not found"
    m = _TOOL_VERSION.match(out.splitlines()[0] if out else "")
    where = ("bundled" if bundled and os.path.realpath(bundled) == os.path.realpath(path)
             else "your system's")
    return f"ffmpeg {m.group(1) if m else '(version unknown)'} ({where})"


def ytdlp_text() -> str:
    """Runs on a worker thread, so it reads yt_dlp/version.py alone: importing the
    whole package there let a garbage collection free Qt objects off the window's
    thread (a crash)."""
    try:
        loaded = sys.modules.get("yt_dlp.version")
        if loaded is not None:        # already imported by the page reader
            return f"yt-dlp {loaded.__version__}"
        parent = importlib.util.find_spec("yt_dlp")      # finds it, runs none of it
        if parent is None:
            return "yt-dlp not installed"
        for finder in sys.meta_path:    # the same finders an import uses (frozen too)
            find = getattr(finder, "find_spec", None)
            spec = find("yt_dlp.version", parent.submodule_search_locations) if find else None
            if spec is not None and spec.loader is not None:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)    # a few constants, nothing imported
                return f"yt-dlp {module.__version__}"
    except Exception:      # noqa: BLE001 - absent or half-installed: the same answer
        pass
    return "yt-dlp not installed"


def tool_versions() -> tuple[str, str]:
    """Run off the window's thread: starts ffmpeg once."""
    return ffmpeg_text(tools.find_tool("ffmpeg"), tools.bundled_tool("ffmpeg")), ytdlp_text()
