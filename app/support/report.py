"""The report a user chooses to send.

`scrub_report` is stricter than the log's ScrubFilter: no site, link, host,
path, file name, user or computer name, address or secret survives, because
file names come from page titles. What a developer needs stays: job ids,
error class names, dotted module names and the `app/...py", line N` part of
a traceback.

Standard library and app.privacy / app.store only; no Qt.
"""

from __future__ import annotations

import ast
import getpass
import re
import socket
from datetime import datetime, timedelta
from pathlib import Path

from app.privacy.scrub import is_secret_header, mask_ips
from app.store.settings import THEME_CHOICES, THEME_SYSTEM

FIRST_LINE = "Haulbay report v1"
KINDS = ("problem", "help")
MAX_BYTES = 512 * 1024
MAX_LOG_LINES = 2000
LOG_DAYS = 7                      # counted back from the newest dated line
MAX_NOTE_CHARS = 4000

# the only settings a report may name: numbers and switches, never a folder
SAFE_SETTINGS = (
    "theme", "concurrency", "max_running", "retries", "limit_all_kib",
    "limit_each_kib", "exact_cut", "keep_success", "auto_clean_partials",
    "partials_keep_hours", "remember_cookies", "diagnostic_logging",
    "close_to_tray", "autostart_login", "autostart_on_demand",
    "allow_no_audio",
)

MAX_SECTION_CHARS = 64 * 1024     # self-check and size records each
MAX_LINE_CHARS = 4000             # one log line; keeps every regex linear

# tools whose path may show its file name (doctor output, ffmpeg lines)
_TOOLS = ("ffmpeg", "ffprobe", "firefox", "yt-dlp", "python3", "python",
          "haulbay-host", "native_host.py", "haulbay")

# first parts of dotted names that are code, not sites (logger names,
# exception classes, attribute chains)
_MODULE_ROOTS = frozenset((
    "app", "tests", "tools", "requests", "urllib3", "urllib", "http", "json",
    "PySide6", "shiboken6", "Qt", "QtCore", "QtGui", "QtWidgets", "concurrent",
    "asyncio", "socket", "ssl", "email", "logging", "collections", "os", "sys",
    "subprocess", "encodings", "importlib", "threading", "sqlite3", "pathlib",
    "xml", "ctypes", "multiprocessing", "queue", "certifi", "charset_normalizer",
    "idna", "builtins", "typing", "io", "shutil", "tempfile", "signal",
    "selectors", "self", "cls", "job", "e", "winreg", "yt_dlp", "py",
))
# endings of code and app files, never of a site
_FILE_EXTS = frozenset((
    "py", "pyc", "pyd", "pyw", "js", "mjs", "json", "txt", "log", "html", "css",
    "toml", "cfg", "ini", "yml", "yaml", "bat", "ps1", "dll", "exe", "msi",
    "deb", "desktop", "db", "qm", "xpi", "zip", "gz", "xz",
))
# endings that make a dotted name a site even when it starts like code
_SITE_ENDINGS = frozenset((
    "com", "net", "org", "info", "biz", "io", "co", "tv", "me", "cc", "app",
    "dev", "xyz", "site", "online", "top", "live", "video", "cloud", "stream",
    "club", "pro", "tube", "edu", "gov", "local", "lan", "localhost",
))
_MEDIA_EXTS = ("mp4|mkv|webm|m4a|m4v|mp3|aac|mov|avi|ts|part|m3u8|mpd|srt|vtt|"
               "flac|ogg|opus|wav|wmv|flv|3gp|jpg|jpeg|png|gif|webp|pdf")

_TB_FILE_RE = re.compile(r'(File ")([^"\n]+)(")')
# library folders (a frozen Windows build keeps them under _internal);
# "Lib" only with a capital, as Windows writes it
_LIB_RE = re.compile(r"/(?:site-packages|dist-packages|[Pp]ython\d+(?:\.\d+)?"
                     r"|Lib|_internal)(?=/)")
_ANY_URL_RE = re.compile(r"(?<![A-Za-z0-9+.-])[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>]+")
_WITH_URL_RE = re.compile(r"(with url: )\S+")
_POOL_HOST_RE = re.compile(r"host='[^']*'")
_EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# a secret's name, quoted or not, then ':' or '=': the rest of the line goes
_SECRET_RE = re.compile(r"(?<![\w.-])(['\"]?)([A-Za-z][A-Za-z0-9_-]*)\1\s*[:=]\s*")
_BEARER_RE = re.compile(r"\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{8,}")
_PATH_START_RE = re.compile(
    r"(?<![\w./\\:~*-])(?:~[\w-]*[/\\]|\.\.?[/\\]|//(?=\w)|/(?=[A-Za-z_.~])"
    r"|[A-Za-z]:[\\/]|\\\\)")
# an unquoted path ends only where Haulbay's own messages go on after one
_PATH_STOP_RE = re.compile(r" (?:is|will|points|->) ")
_CLOSERS = {"'": "'", '"': '"', "(": ")", "[": "]"}
_TOOL_IN_PATH_RE = re.compile(
    r"[\\/](" + "|".join(re.escape(t) for t in _TOOLS) + r")((?:\.exe)?)(?=\s|$)",
    re.IGNORECASE)
# a media or partial file name, back to the nearest separator
_MEDIA_RE = re.compile(r"[^\n'\"/\\:()\[\]]*?\.(?:" + _MEDIA_EXTS + r")\b", re.IGNORECASE)
_HOSTLIKE_RE = re.compile(r"(?<![\w@.-])[\w-]+(?:\.[\w-]+)+(?![\w-]|\.\w)")
_SECRET_EXACT = frozenset(("cookie", "set-cookie", "password", "passwd", "pass",
                           "pwd", "session", "sessionid", "sid", "sig",
                           "signature", "secret"))


# app/hls/audio.py's choice line: track names and group ids are site text
_AUDIO_MARK = "audio renditions "
_AUDIO_LINE_RE = re.compile(r"(.*?audio renditions )(.*) \| variant audio group .* "
                            r"\| chose (.*) by rule (\S+)$")
_RENDITION_RE = re.compile(r"\((.*?), ([A-Za-z0-9-]+), (default=(?:YES|NO), autoselect=(?:YES|NO))\)")


def _audio_codes(line: str) -> str:
    """The choice line with only language codes."""
    if _AUDIO_MARK not in line:
        return line
    m = _AUDIO_LINE_RE.match(line)
    found = list(_RENDITION_RE.finditer(m.group(2))) if m else []
    if not found or " ".join(r.group(0) for r in found) != m.group(2):
        return line[:line.index(_AUDIO_MARK) + len(_AUDIO_MARK)] + "(left out)"
    try:
        chosen = ast.literal_eval(m.group(3))
    except (ValueError, SyntaxError):
        chosen = None
    code = next((r.group(2) for r in found
                 if isinstance(chosen, str) and r.group(1).endswith(", " + chosen)), "?")
    tracks = " ".join(f"({r.group(2)}, {r.group(3)})" for r in found)
    return (f"{m.group(1)}{tracks} | variant audio group (hidden) "
            f"| chose {code} by rule {m.group(4)}")


def _secret_name(name: str) -> bool:
    low = name.lower()
    if low.endswith(("error", "exception", "warning")):
        return False    # KeyError: 'theme' names a class, not a header
    return is_secret_header(name) or low in _SECRET_EXACT


def _traceback_path(m: "re.Match") -> str:
    path = m.group(2).replace("\\", "/")
    if path.startswith("<"):
        return m.group(0)               # File "<frozen runpy>"
    lib = list(_LIB_RE.finditer(path))
    at = path.rfind("/app/")
    if lib:
        kept = path[lib[-1].end() + 1:]
    elif at >= 0:
        kept = path[at + 1:]
    else:
        kept = "(a path)"
    return m.group(1) + kept + m.group(3)


def _path_text(path: str) -> str:
    tool = _TOOL_IN_PATH_RE.search(path)
    if tool:
        return tool.group(1) + tool.group(2) + path[tool.end():]
    return "(a path)"


def _hide_paths(line: str) -> str:
    out, i = [], 0
    while True:
        m = _PATH_START_RE.search(line, i)
        if not m:
            out.append(line[i:])
            return "".join(out)
        start = m.start()
        closer = _CLOSERS.get(line[start - 1]) if start else None
        if closer:
            end = line.find(closer, start)
        else:
            stop = _PATH_STOP_RE.search(line, start)
            end = stop.start() if stop else len(line.rstrip())
        if end < start:
            end = len(line)
        out += [line[i:start], _path_text(line[start:end])]
        i = max(end, start + 1)


def _media(m: "re.Match") -> str:
    text = m.group(0)
    return text[:len(text) - len(text.lstrip())] + "(a file)"


def _host(m: "re.Match") -> str:
    token = m.group(0)
    labels = token.split(".")
    last = labels[-1].lower()
    if not last.isalpha() or len(last) < 2 or last in _FILE_EXTS:
        return token
    if labels[0] in _MODULE_ROOTS and last not in _SITE_ENDINGS and len(last) > 2:
        return token
    return "(a site)"


def _hide_secret(line: str) -> str:
    line = _BEARER_RE.sub(r"\1 (hidden)", line)
    for m in _SECRET_RE.finditer(line):
        if _secret_name(m.group(2)):
            return line[:m.end()] + "(hidden)"
    return line


_FFMPEG_VERSION_RE = re.compile(r"(\bffmpeg (?:version )?)(\S+)")


def _ffmpeg_version(m: "re.Match") -> str:
    """A build name ending in its builder's web domain (seen on
    Windows) keeps the version and loses the domain."""
    kept = []
    for part in m.group(2).split("-"):
        if _HOSTLIKE_RE.fullmatch(part) and _host(_HOSTLIKE_RE.fullmatch(part)) != part:
            break
        kept.append(part)
    return m.group(1) + "-".join(kept) if kept else m.group(0)


def _hide_hosts(text: str) -> str:
    out, after_file = [], False
    for line in text.split("\n"):
        # the source line under a traceback frame is code (attribute chains)
        out.append(line if after_file else _HOSTLIKE_RE.sub(_host, line))
        after_file = line.lstrip().startswith('File "')
    return "\n".join(out)


def _local_names() -> tuple[str, str, str]:
    try:
        home = str(Path.home())
    except Exception:
        home = ""
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    try:
        computer = socket.gethostname().split(".")[0]
    except Exception:
        computer = ""
    return home, user, computer


def scrub_report(text: str, *, home: str | None = None, user: str | None = None,
                 computer: str | None = None) -> str:
    """Text safe to send: see the module docstring. The defaults read this
    computer's home folder, account name and computer name."""
    if not text:
        return text
    d_home, d_user, d_computer = _local_names()
    home = d_home if home is None else home
    user = d_user if user is None else user
    computer = d_computer if computer is None else computer

    text = "\n".join(line if len(line) <= MAX_LINE_CHARS
                     else line[:MAX_LINE_CHARS] + " (cut)" for line in text.split("\n"))
    text = "\n".join(_audio_codes(line) for line in text.split("\n"))
    home = home.rstrip("/\\")
    if len(home) > 1:
        text = re.sub(re.escape(home) + r"(?![\w-])", "~", text)
    text = _TB_FILE_RE.sub(_traceback_path, text)
    text = _ANY_URL_RE.sub("(a site address)", text)
    text = _WITH_URL_RE.sub(r"\1(a site address)", text)
    text = _POOL_HOST_RE.sub("host=(hidden)", text)
    text = _EMAIL_RE.sub("(an e-mail address)", text)
    text = "\n".join(_hide_secret(line) for line in text.split("\n"))
    text = "\n".join(line if line.lstrip().startswith('File "') else _hide_paths(line)
                     for line in text.split("\n"))
    text = _MEDIA_RE.sub(_media, text)
    text = _FFMPEG_VERSION_RE.sub(_ffmpeg_version, text)
    text = _hide_hosts(text)
    text = mask_ips(text)
    # shortcut: names under 3 letters are left alone (they would eat words);
    # a longer name equal to a code word (e.g. "app") still gets replaced
    for name, word in ((user, "(user)"), (computer, "(computer)")):
        if name and len(name) >= 3:
            text = re.sub(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", word,
                          text, flags=re.IGNORECASE)
    return text


_LOG_TIME_RE = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")


def _log_time(line: str):
    m = _LOG_TIME_RE.match(line)
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S") if m else None
    except ValueError:
        return None


def _last_days(lines: list[str]) -> list[str]:
    """The lines of the last LOG_DAYS days. The log is written in time
    order, so everything from the first dated line inside the window on is
    kept; undated lines (tracebacks) before it belong to older lines."""
    times = [_log_time(line) for line in lines]
    dated = [t for t in times if t]
    if not dated:
        return lines
    start = max(dated) - timedelta(days=LOG_DAYS)
    first = next(i for i, t in enumerate(times) if t and t >= start)
    return lines[first:]


def _setting(settings, name: str) -> str:
    value = getattr(settings, name, None)
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, int):
        return str(value)
    if name == "theme":
        return value if value in THEME_CHOICES else THEME_SYSTEM
    return "(other)"


def build_report(kind: str, note: str, log_text: str, checks: str, versions: dict,
                 settings, size_records: str = "", *, home: str | None = None,
                 user: str | None = None, computer: str | None = None) -> str:
    """The whole report as shown in the preview and sent byte for byte.

    `checks` is the self-check text (doctor.format_report), `versions` a
    dict with app, platform, frozen, os, python, pyside6, ffmpeg, and
    `size_records` the numbers-only summary (empty: section left out)."""
    if kind not in KINDS:
        raise ValueError(f"unknown report kind: {kind!r}")

    def clean(text: str) -> str:
        return scrub_report(text or "", home=home, user=user, computer=computer).strip()

    v = versions or {}
    head = [
        FIRST_LINE,
        f"Kind: {kind}",
        clean(f"App: {v.get('app', '?')} ({v.get('platform', '?')}, "
              f"{'frozen' if v.get('frozen') else 'source'})"),
        clean(f"System: {v.get('os', '?')}, Python {v.get('python', '?')}, "
              f"PySide6 {v.get('pyside6', '?')}, ffmpeg {v.get('ffmpeg') or 'none'}"),
        "Settings: " + ", ".join(f"{n}={_setting(settings, n)}" for n in SAFE_SETTINGS),
    ]
    if kind == "problem":
        head += ["", "--- What happened ---", clean((note or "")[:MAX_NOTE_CHARS])]
    elif (note or "").strip():      # helping: the feedback box is optional
        head += ["", "--- Feedback ---", clean(note[:MAX_NOTE_CHARS])]
    head += ["", "--- Self-check ---", clean((checks or "")[:MAX_SECTION_CHARS]),
             "", "--- Log ---"]
    tail = []
    if (size_records or "").strip():
        tail = ["", "--- Size records ---", clean(size_records[:MAX_SECTION_CHARS])]

    all_lines = (log_text or "").splitlines()
    recent = _last_days(all_lines)
    lines = clean("\n".join(recent[-MAX_LOG_LINES:])).splitlines()
    budget = (MAX_BYTES - len("\n".join(head + tail).encode("utf-8")) - 200)
    kept, used = [], 0
    for line in reversed(lines):
        used += len(line.encode("utf-8")) + 1
        if used > budget:
            break
        kept.append(line)
    kept.reverse()
    left_out = len(all_lines) - len(kept)
    body = ([f"({left_out} older log lines left out)"] if left_out > 0 else []) + kept
    return "\n".join(head + body + tail) + "\n"
