"""Sending a report the user chose to send.

One POST of the exact preview text to the report receiver. The app holds no
key or password; the receiver only accepts a report. Every failure is one
plain sentence with the next step (SC-006); the caller offers "Save to a
file" for all of them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

from app import __version__

# The project's receiver (server/report_worker/). Never
# rename it: every shipped copy sends here. A fork sets it to "" to send nowhere.
REPORT_URL = "https://report.haulbay-reports.workers.dev/report"
TIMEOUT = 20.0
DAILY_LIMIT = 6     # per internet connection, enforced by the receiver

NO_CONNECTION = ("No connection to the report server. Check your internet "
                 "connection, or save the report to a file and send it later.")
TOO_LARGE = ("The report is too large to send. Save it to a file and attach "
             "it to an e-mail or an issue instead.")
SENDER_LIMIT = (f"You have sent {DAILY_LIMIT} reports today, the most allowed. "
                "Try again tomorrow, or save this one to a file.")
DAY_LIMIT = ("The report box is full for today. Try again tomorrow, or save "
             "it to a file.")
SERVER_ERROR = "The report server did not answer. Save the report to a file instead."
NOT_SET_UP = "Sending is not set up in this copy of Haulbay. Save the report to a file."

MAX_REPLY_BYTES = 4096    # the receiver answers with a short JSON object

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


@dataclass(frozen=True)
class Result:
    ok: bool
    id: str = ""
    message: str = ""


def _json(response) -> dict:
    """The reply's JSON object, read only up to MAX_REPLY_BYTES."""
    try:
        data = json.loads(response.raw.read(MAX_REPLY_BYTES, decode_content=True))
    except (ValueError, RecursionError, OSError, requests.exceptions.RequestException):
        return {}
    return data if isinstance(data, dict) else {}


def no_auth(request):
    """Given as auth, so requests never adds a login from a .netrc file."""
    return request


def allowed(url: str) -> bool:
    """HTTPS only; plain http only to this computer (the tests)."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and host in _LOCAL_HOSTS)


def send(text: str, url: str | None = None, timeout: float = TIMEOUT) -> Result:
    """POST `text` as UTF-8; returns the receiver's report ID or a message.
    A fresh request each time: no cookie jar, redirects never followed."""
    url = REPORT_URL if url is None else url
    if not allowed(url):
        return Result(False, message=NOT_SET_UP)
    try:
        response = requests.post(
            url, data=text.encode("utf-8", errors="replace"), timeout=timeout,
            allow_redirects=False, stream=True, auth=no_auth,
            headers={"Content-Type": "text/plain; charset=utf-8",
                     "User-Agent": f"Haulbay/{__version__}"})
    except requests.exceptions.ConnectTimeout:
        return Result(False, message=NO_CONNECTION)
    except requests.exceptions.Timeout:
        return Result(False, message=SERVER_ERROR)
    except requests.exceptions.ConnectionError:
        return Result(False, message=NO_CONNECTION)
    except requests.exceptions.RequestException:
        return Result(False, message=SERVER_ERROR)
    with response:
        if response.status_code == 413:
            return Result(False, message=TOO_LARGE)
        if response.status_code == 429:
            sender = _json(response).get("limit") == "sender"
            return Result(False, message=SENDER_LIMIT if sender else DAY_LIMIT)
        if response.status_code not in (200, 201):
            return Result(False, message=SERVER_ERROR)
        report_id = _json(response).get("id")
        if not isinstance(report_id, str) or not _ID_RE.fullmatch(report_id):
            return Result(False, message=SERVER_ERROR)
        return Result(True, id=report_id)
