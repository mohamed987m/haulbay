"""Segment transport: one HTTP GET streamed to `<out>.part`, then renamed.

Contract:
- the body is streamed in the chunks it arrives in; no segment is ever held
  in memory whole (AES-128 is decrypted chunk by chunk);
- a segment larger than `MAX_SEGMENT_BYTES` (by Content-Length or while
  streaming) is refused with `SegmentTooLarge`;
- the cancel token is checked before the request and between chunks, so a
  cancel during a slow segment returns within a chunk's time (Cancelled);
- a refusal (EXPIRED_STATUS) or a web page instead of media raises
  `ExpiredError`; a retryable status raises `requests.RequestException`;
- the response is always closed and a half-written `.part` removed.
"""

from __future__ import annotations

import os

from .aes import StreamDecryptor
from .fetch import EXPIRED_STATUS, ExpiredError, refused_part
from .playlist import HlsError

# a real HLS segment is a few seconds of video: a few MB, rarely 50 MB. A
# server that announces or streams more than this is broken or hostile.
MAX_SEGMENT_BYTES = 512 * 1024 * 1024
# a quality stored as ONE file (DASH on-demand) is the whole video, not a part:
# still capped, so an endless answer cannot fill the disk
WHOLE_FILE_MAX_BYTES = 64 * 1024 ** 3
RETRY_STATUS = {429, 500, 502, 503, 504}
TIMEOUT = (10, 60)
CHUNK = 64 * 1024


def _chunks(r, size: int = CHUNK):
    """The body in the pieces it arrives in (urllib3 read1: at most one read
    from the socket), so the cancel check runs while a slow server trickles.
    `iter_content` would wait for a whole chunk - or, without a size, for
    the whole body of a response with a Content-Length."""
    raw = getattr(r, "raw", None)
    read1 = getattr(raw, "read1", None)
    if read1 is None:
        yield from r.iter_content(chunk_size=size)
        return
    from urllib3.exceptions import ProtocolError, ReadTimeoutError
    import requests

    while True:
        try:
            chunk = read1(size, decode_content=True)
        # as requests' own iter_content does, so the part is retried
        except ProtocolError as e:      # the body was cut off
            raise requests.exceptions.ChunkedEncodingError(e) from e
        except ReadTimeoutError as e:   # the server stopped sending
            raise requests.exceptions.ConnectionError(e) from e
        if not chunk:
            return
        yield chunk


class SegmentTooLarge(HlsError):
    """A segment is bigger than MAX_SEGMENT_BYTES."""


def _too_large(size: int) -> SegmentTooLarge:
    return SegmentTooLarge(
        f"The server sent a stream part of {size // (1024 * 1024)} MB or more, "
        "which is not a video segment. The download was stopped.")


def download_segment(url: str, headers: dict, out_path: str, *, byte_range=None,
                     key: bytes | None = None, iv: bytes | None = None,
                     cancel=None, max_bytes: int = MAX_SEGMENT_BYTES,
                     timeout=TIMEOUT, on_chunk=None) -> int:
    """Download one segment to `out_path`; returns the bytes written.
    `on_chunk(n)`: each received chunk as it arrives (for the speed)."""
    import requests

    if cancel is not None:
        cancel.check()
    headers = dict(headers)
    if byte_range:
        offset, length = byte_range
        headers["Range"] = f"bytes={offset}-{offset + length - 1}"
    r = requests.get(url, headers=headers, timeout=timeout, stream=True)
    part = out_path + ".part"
    try:
        if r.status_code in EXPIRED_STATUS:
            raise refused_part(r.status_code)
        if r.status_code in RETRY_STATUS:
            raise requests.RequestException(f"retryable status {r.status_code}",
                                            response=r)     # the status for diag F4
        r.raise_for_status()
        try:
            announced = int(r.headers.get("Content-Length") or 0)
        except ValueError:
            announced = 0
        if byte_range and r.status_code != 206 and not (
                byte_range[0] == 0 and announced == byte_range[1]):
            # the whole file instead of the part (as files/transport refuses)
            raise HlsError("The site cannot send this video in parts (it ignored the "
                           "byte range), so the download was stopped.")
        if announced > max_bytes:
            raise _too_large(announced)
        ctype = (r.headers.get("Content-Type") or "").lower()
        decryptor = StreamDecryptor(key, iv) if key is not None else None
        written = received = 0
        first = True
        with open(part, "wb") as f:
            for chunk in _chunks(r):
                if cancel is not None:
                    cancel.check()
                if not chunk:
                    continue
                if first:
                    first = False
                    if "text/html" in ctype and chunk.lstrip().startswith(b"<"):
                        raise ExpiredError(
                            "The server returned a web page instead of video data - the "
                            "link has probably expired. Reload the page and try again.")
                received += len(chunk)
                if received > max_bytes:
                    raise _too_large(received)
                if on_chunk is not None:
                    on_chunk(len(chunk))
                data = decryptor.update(chunk) if decryptor else chunk
                f.write(data)
                written += len(data)
            if decryptor:
                data = decryptor.finish()
                f.write(data)
                written += len(data)
        if cancel is not None:
            cancel.check()
        os.replace(part, out_path)
        return written
    except BaseException:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise
    finally:
        r.close()
