"""The local channel on Windows: a named pipe for this user only. Platform-specific (Windows); the seam is app/platform/channel.py.

`listen`, `connect` and `exists` take the seam's path (`paths.socket_path()`)
and use the pipe `\\\\.\\pipe\\haulbay-<SID>-<hash of the path>`: per user
(the pipe namespace is shared by every session) and per data folder (a
sandboxed run never meets the real app). Socket-like objects, so
`ipc/server.py` and the host keep their code: `listener.accept()` raises
`socket.timeout` when `settimeout` passes, `conn.recv` / `sendall` /
`settimeout` / `shutdown` / `close`.

Safety: the owning SID and the only access entry are the user's; the
first instance is created with FILE_FLAG_FIRST_PIPE_INSTANCE, so a name
someone else made first is refused at listen; remote clients are rejected;
the client refuses a pipe not owned by this user before it sends anything,
and lets the server identify it only (no impersonation). Both ends use
overlapped I/O: one connection is read and written from two threads, and a
plain handle would make a waiting read block the other thread's write.
"""

from __future__ import annotations

import ctypes
import hashlib
import logging
import os
import socket
import threading
import time

from . import winapi as w

log = logging.getLogger("haulbay")

BUFFER = 65536
CONNECT_BUSY_SECONDS = 2.0     # how long a busy pipe is waited for
WAIT_SLICE_MS = 250            # an endless wait, in pieces: Ctrl+C and Quit get in between


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", ctypes.c_uint32), ("OffsetHigh", ctypes.c_uint32),
                ("hEvent", ctypes.c_void_p)]


class _Op:
    """One overlapped operation with its own manual-reset event."""

    def __init__(self):
        self.ov = OVERLAPPED()
        self.ov.hEvent = w.api().CreateEventW(None, True, False, None)
        if not w.valid(self.ov.hEvent):
            raise w.error(w.last_error())

    def ref(self):
        return ctypes.byref(self.ov)

    def wait(self, ms: int) -> bool:
        """True when the operation finished within `ms` (INFINITE: waits in
        slices, so Python can run a Ctrl+C in between); OSError when the
        wait itself failed."""
        while True:
            done = w.api().WaitForSingleObject(
                self.ov.hEvent, WAIT_SLICE_MS if ms == w.INFINITE else ms)
            if done == w.WAIT_FAILED:
                raise w.error(w.last_error())
            if done != w.WAIT_TIMEOUT or ms != w.INFINITE:
                return done != w.WAIT_TIMEOUT

    def result(self, handle) -> tuple[int, int]:
        """(bytes moved, error or 0), waiting for the end."""
        count = ctypes.c_uint32()
        if w.api().GetOverlappedResult(handle, self.ref(), ctypes.pointer(count), True):
            return count.value, 0
        return count.value, w.last_error()

    def close(self):
        w.close_handle(self.ov.hEvent)
        self.ov.hEvent = None


def sddl(sid: str) -> str:
    """Owner and the only access entry: this user (protected: nothing inherited)."""
    return f"O:{sid}D:P(A;;GA;;;{sid})"


class PipeConnection:
    """One connected pipe end, used like a connected socket."""

    def __init__(self, handle):
        self._h = handle
        self._timeout: float | None = None
        self._closed = False
        self._lock = threading.Lock()
        self._busy = 0              # reads and writes running now
        self._released = False      # the handle was given back to Windows

    @property
    def handle(self):
        """The pipe handle (read only: platform/foreground asks it for the app's process)."""
        return self._h

    def _begin(self) -> bool:
        with self._lock:
            if self._closed:
                return False
            self._busy += 1
            return True

    def _end(self) -> None:
        # the last operation after close() gives the handle back: never under
        # a running read or write (Windows could reuse the number at once)
        with self._lock:
            self._busy -= 1
            release = self._closed and self._busy == 0 and not self._released
            self._released = self._released or release
        if release:
            w.close_handle(self._h)

    def _ms(self) -> int:
        return w.INFINITE if self._timeout is None else max(1, int(self._timeout * 1000))

    def settimeout(self, seconds: float | None) -> None:
        self._timeout = seconds

    def fileno(self):
        return self._h

    def recv(self, size: int) -> bytes:
        """Up to `size` bytes; b"" when the other end closed (or this one did)."""
        if not self._begin():
            return b""
        try:
            return self._recv(size)
        finally:
            self._end()

    def _recv(self, size: int) -> bytes:
        buf = ctypes.create_string_buffer(size)
        op = _Op()
        try:
            if not w.api().ReadFile(self._h, buf, size, None, op.ref()):
                err = w.last_error()
                if err in (w.ERROR_BROKEN_PIPE, w.ERROR_PIPE_NOT_CONNECTED):
                    return b""
                if err != w.ERROR_IO_PENDING:
                    raise w.error(err)
                if not op.wait(self._ms()):
                    w.api().CancelIoEx(self._h, op.ref())
                    got, _ = op.result(self._h)
                    if got:          # the data came in while it was cancelled: keep it
                        return buf.raw[:got]
                    raise socket.timeout("timed out")
            got, err = op.result(self._h)
            if err in (w.ERROR_BROKEN_PIPE, w.ERROR_OPERATION_ABORTED,
                       w.ERROR_PIPE_NOT_CONNECTED):
                return buf.raw[:got]
            if err:
                raise w.error(err)
            return buf.raw[:got]
        finally:
            op.close()

    def sendall(self, data: bytes) -> None:
        """All of `data`; socket.timeout when the other end stops reading for
        longer than the timeout; BrokenPipeError when it is gone."""
        view = memoryview(bytes(data))
        while view:
            if not self._begin():
                raise BrokenPipeError("pipe closed")
            try:
                sent = self._write(view[:BUFFER].tobytes())
            finally:
                self._end()
            view = view[sent:]

    def _write(self, chunk: bytes) -> int:
        op = _Op()
        try:
            if not w.api().WriteFile(self._h, chunk, len(chunk), None, op.ref()):
                err = w.last_error()
                if err != w.ERROR_IO_PENDING:
                    raise _write_error(err)
                if not op.wait(self._ms()):
                    w.api().CancelIoEx(self._h, op.ref())
                    sent, _ = op.result(self._h)
                    if sent:            # part went out before the cancel: go on
                        return sent
                    raise socket.timeout("timed out")
            sent, err = op.result(self._h)
            if err:
                raise _write_error(err)
            if not sent:
                raise BrokenPipeError("the pipe took nothing")
            return sent
        finally:
            op.close()

    def shutdown(self, how=None) -> None:
        """As socket.shutdown for ipc/hub.py: a pipe cannot be half-closed,
        so this ends it (close() after it does nothing more)."""
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            w.api().CancelIoEx(self._h, None)     # wakes a reader on another thread
            release = self._busy == 0
            self._released = release
        if release:
            w.close_handle(self._h)


def _write_error(err: int) -> OSError:
    if err in (w.ERROR_BROKEN_PIPE, w.ERROR_NO_DATA, w.ERROR_PIPE_NOT_CONNECTED,
               w.ERROR_OPERATION_ABORTED):
        return BrokenPipeError(err, "the other end closed the pipe")
    return w.error(err)


class PipeListener:
    """The app's end: always one instance waiting for the next client."""

    def __init__(self, address: str):
        self.address = address
        self._sa = w.security_attributes(sddl(w.user_sid()))
        self._lock = threading.Lock()
        self._closed = False
        self._connect: _Op | None = None
        self._wait_ms = w.INFINITE
        self._pending = self._new_instance(first=True)

    def settimeout(self, seconds: float | None) -> None:
        """accept() raises socket.timeout after this long (None: waits)."""
        self._wait_ms = w.INFINITE if seconds is None else max(1, int(seconds * 1000))

    def _new_instance(self, first: bool = False):
        mode = w.PIPE_ACCESS_DUPLEX | w.FILE_FLAG_OVERLAPPED
        if first:
            mode |= w.FILE_FLAG_FIRST_PIPE_INSTANCE
        handle = w.api().CreateNamedPipeW(
            self.address, mode,
            w.PIPE_TYPE_BYTE | w.PIPE_READMODE_BYTE | w.PIPE_WAIT | w.PIPE_REJECT_REMOTE_CLIENTS,
            w.PIPE_UNLIMITED_INSTANCES, BUFFER, BUFFER, 0, ctypes.byref(self._sa))
        if not w.valid(handle):
            err = w.last_error()
            if first and err == w.ERROR_ACCESS_DENIED:
                raise PermissionError(err, "another program already uses Haulbay's channel name")
            raise w.error(err)
        return handle

    def accept(self):
        """(connection, None) for the next client; socket.timeout when the
        timeout passes without one; OSError once closed."""
        with self._lock:
            if self._closed:
                raise OSError("listener closed")
            if self._pending is None:          # the last hand-over could not make one
                self._pending = self._new_instance()
            handle = self._pending
            if self._connect is None:          # start waiting on this instance once
                op = _Op()
                if w.api().ConnectNamedPipe(handle, op.ref()):
                    connected = True
                else:
                    err = w.last_error()
                    connected = err in (w.ERROR_PIPE_CONNECTED, w.ERROR_NO_DATA)
                    if not connected and err != w.ERROR_IO_PENDING:
                        op.close()
                        raise w.error(err)
                if connected:
                    op.close()
                    return self._hand_over(handle), None
                self._connect = op
            op = self._connect
        if not op.wait(self._wait_ms):
            raise socket.timeout("no client")
        with self._lock:
            if self._closed:
                raise OSError("listener closed")
            _, err = op.result(handle)
            op.close()
            self._connect = None
            if err and err not in (w.ERROR_PIPE_CONNECTED, w.ERROR_NO_DATA):
                raise w.error(err)
            return self._hand_over(handle), None

    def _hand_over(self, handle) -> PipeConnection:
        """The next instance first: when it cannot be made, the connected
        client is closed (never left pending, so never handed out twice)."""
        self._pending = None
        try:
            self._pending = self._new_instance()
        except OSError:
            w.close_handle(handle)
            raise
        return PipeConnection(handle)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._pending is not None:
                w.api().CancelIoEx(self._pending, None)
                w.close_handle(self._pending)


def pipe_name(path) -> str:
    """The pipe for the seam's socket path: this user, this data folder."""
    key = os.path.normcase(os.path.abspath(str(path))).encode("utf-8")
    return rf"\\.\pipe\haulbay-{w.user_sid()}-{hashlib.sha256(key).hexdigest()[:16]}"


def describe(path) -> str:
    """The doctor's footer (it once showed a Linux socket file): the
    pipe, with the account id left out (doctor output is pasted into reports)."""
    try:      # review: the doctor runs on a broken setup and must finish
        sid = w.user_sid()
        return pipe_name(path).replace(sid, "<your account>")
    except OSError:
        return "a named pipe (its name could not be read)"


def listen(path) -> PipeListener:
    """Listen for this user's clients; PermissionError when another program
    holds the name already."""
    return PipeListener(pipe_name(path))


def connect(path, timeout: float | None = None) -> PipeConnection:
    """A connection to this user's own app; `timeout` stays set on it.
    Raises OSError: FileNotFoundError when nothing listens, TimeoutError
    when every instance stays busy, PermissionError when the pipe belongs to
    another account (checked before anything is sent)."""
    address = pipe_name(path)
    deadline = time.monotonic() + CONNECT_BUSY_SECONDS
    while True:
        handle = w.api().CreateFileW(
            address, w.GENERIC_READ | w.GENERIC_WRITE, 0, None, w.OPEN_EXISTING,
            w.FILE_FLAG_OVERLAPPED | w.SECURITY_SQOS_PRESENT | w.SECURITY_IDENTIFICATION,
            None)
        if w.valid(handle):
            break
        err = w.last_error()
        left = deadline - time.monotonic()
        if err == w.ERROR_PIPE_BUSY and left > 0:
            w.api().WaitNamedPipeW(address, max(1, int(left * 1000)))
            continue
        if err == w.ERROR_PIPE_BUSY:
            raise TimeoutError("Haulbay's channel stayed busy")
        raise w.error(err)
    if w.owner_sid(handle) != w.user_sid():
        log.warning("refused the channel: it belongs to another account")
        w.close_handle(handle)
        raise PermissionError(w.ERROR_ACCESS_DENIED, "the channel belongs to another account")
    conn = PipeConnection(handle)
    conn.settimeout(timeout)
    return conn


def exists(path) -> bool:
    """True when the pipe exists (an instance free or all busy); never takes
    an instance."""
    address = pipe_name(path)
    if w.api().WaitNamedPipeW(address, 1):
        return True
    return w.last_error() == w.ERROR_SEM_TIMEOUT
