"""The named-pipe channel (app/platform/windows/
channel.py) on Linux, with the Win32 functions replaced by a scripted fake.
What only Windows can show (the descriptor really refusing another account,
overlapped reads not blocking writes) runs in tests_windows/test_pipe_real.py."""

import ctypes
import socket
import unittest
from unittest import mock

from app.platform.windows import channel as pipe, winapi as w

SID = "S-1-5-21-7-8-9-1001"
PATH = "/state/haulbay/haulbay.sock"         # the seam's socket path


class FakeApi:
    """Records calls; answers from small scripts. Handles are ints."""

    def __init__(self):
        self.calls = []
        self.err = 0
        self.next_handle = 100
        self.pipe_errors = []        # CreateNamedPipeW: error per call (0 = ok)
        self.connect_result = (False, w.ERROR_IO_PENDING)
        self.waits = []              # WaitForSingleObject answers (True = done)
        self.overlapped = []         # GetOverlappedResult: (count, error)
        self.file_errors = []        # CreateFileW: error per call (0 = ok)
        self.reads = []              # ReadFile: (data or None for pending, error)
        self.writes = []             # WriteFile: (ok, error)
        self.waitpipe = []           # WaitNamedPipeW: (ok, error)
        self.on_wait = None          # WaitForSingleObject: a test's own function

    def _handle(self):
        self.next_handle += 1
        return self.next_handle

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def record(*args):
            self.calls.append((name, args))
            return getattr(self, "_" + name, lambda *a: 1)(*args)
        return record

    def _CreateEventW(self, *a):
        return self._handle()

    def _CreateNamedPipeW(self, *a):
        self.err = self.pipe_errors.pop(0) if self.pipe_errors else 0
        return w.INVALID_HANDLE_VALUE if self.err else self._handle()

    def _ConnectNamedPipe(self, *a):
        ok, self.err = self.connect_result
        return ok

    def _WaitForSingleObject(self, *a):
        if self.on_wait is not None:       # a test's own answer (and side effect)
            return self.on_wait(*a)
        done = self.waits.pop(0) if self.waits else True
        return w.WAIT_OBJECT_0 if done else w.WAIT_TIMEOUT

    def _GetOverlappedResult(self, handle, ov, count_ptr, wait):
        count, self.err = self.overlapped.pop(0) if self.overlapped else (0, 0)
        count_ptr.contents.value = count
        return not self.err

    def _CreateFileW(self, *a):
        self.err = self.file_errors.pop(0) if self.file_errors else 0
        return w.INVALID_HANDLE_VALUE if self.err else self._handle()

    def _ReadFile(self, handle, buf, size, _n, ov):
        data, self.err = self.reads.pop(0)
        if data is not None:
            ctypes.memmove(buf, data, len(data))
            self.overlapped.insert(0, (len(data), 0))
            return True
        return False

    def _WriteFile(self, handle, data, size, _n, ov):
        ok, self.err = self.writes.pop(0) if self.writes else (True, 0)
        if ok:
            self.overlapped.insert(0, (size, 0))
        return ok

    def _WaitNamedPipeW(self, *a):
        ok, self.err = self.waitpipe.pop(0) if self.waitpipe else (True, 0)
        return ok

    def names(self):
        return [c[0] for c in self.calls]


class PipeTestBase(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.owner = SID
        patches = [mock.patch.object(w, "api", return_value=self.api),
                   mock.patch.object(w, "last_error", side_effect=lambda: self.api.err),
                   mock.patch.object(w, "user_sid", return_value=SID),
                   mock.patch.object(w, "owner_sid", side_effect=lambda h: self.owner),
                   mock.patch.object(w, "security_attributes",
                                     side_effect=lambda s: self.sddl.append(s) or
                                     w.SECURITY_ATTRIBUTES())]
        self.sddl = []
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def address(self, path=PATH):
        return pipe.pipe_name(path)

    def creates(self):
        return [c[1] for c in self.api.calls if c[0] == "CreateNamedPipeW"]


class DescribeTest(PipeTestBase):
    def test_the_doctor_shows_the_pipe_without_the_account(self):
        # the doctor's footer showed a Linux socket file on Windows;
        # its output is pasted into reports, so the account id is left out
        shown = pipe.describe(PATH)
        self.assertEqual(shown, self.address().replace(SID, "<your account>"))
        self.assertTrue(shown.startswith(r"\\.\pipe\haulbay-<your account>-"), shown)
        self.assertNotIn(SID, shown)

    def test_the_doctor_never_dies_on_the_pipe_name(self):
        # review: user_sid() raises OSError when Windows refuses the token;
        # the doctor is the tool for a broken setup and must still finish
        with mock.patch.object(w, "user_sid", side_effect=OSError("no token")):
            self.assertEqual(pipe.describe(PATH), "a named pipe (its name could not be read)")


class ListenTest(PipeTestBase):
    def test_first_instance_is_owner_only_first_and_local(self):
        pipe.listen(PATH)
        self.assertEqual(self.sddl, [f"O:{SID}D:P(A;;GA;;;{SID})"])
        (args,) = self.creates()
        self.assertEqual(args[0], self.address())
        self.assertRegex(args[0], r"^\\\\\.\\pipe\\haulbay-S-1-5-21-7-8-9-1001-[0-9a-f]{16}$")
        self.assertTrue(args[1] & w.FILE_FLAG_FIRST_PIPE_INSTANCE)
        self.assertTrue(args[1] & w.FILE_FLAG_OVERLAPPED)
        self.assertEqual(args[1] & 0x3, w.PIPE_ACCESS_DUPLEX)
        self.assertTrue(args[2] & w.PIPE_REJECT_REMOTE_CLIENTS)

    def test_a_name_someone_else_made_first_is_refused_in_plain_words(self):
        self.api.pipe_errors = [w.ERROR_ACCESS_DENIED]
        with self.assertRaises(PermissionError) as cm:
            pipe.listen(PATH)
        self.assertIn("another program", str(cm.exception))

    def test_accept_honours_settimeout_and_times_out_like_a_socket(self):
        listener = pipe.listen(PATH)
        listener.settimeout(1.0)
        self.api.waits = [False]
        with self.assertRaises(socket.timeout):
            listener.accept()
        self.api.waits = [True]
        conn, addr = listener.accept()
        self.assertIsInstance(conn, pipe.PipeConnection)
        self.assertIsNone(addr)
        waits = [c[1][1] for c in self.api.calls if c[0] == "WaitForSingleObject"]
        self.assertEqual(waits, [1000, 1000])
        self.assertEqual(self.api.names().count("ConnectNamedPipe"), 1,
                         "the wait for a client is started once per instance")
        later = self.creates()[1:]
        self.assertEqual(len(later), 1, "a new instance waits for the next client")
        self.assertFalse(later[0][1] & w.FILE_FLAG_FIRST_PIPE_INSTANCE)

    def test_a_client_that_came_before_the_wait_is_accepted_at_once(self):
        listener = pipe.listen(PATH)
        self.api.connect_result = (False, w.ERROR_PIPE_CONNECTED)
        conn, _ = listener.accept()
        self.assertIsInstance(conn, pipe.PipeConnection)
        self.assertNotIn("WaitForSingleObject", self.api.names())

    def test_a_failed_next_instance_never_hands_the_same_client_out_twice(self):
        """Review fix: the connected handle is closed, not left as the
        pending instance, when the next instance cannot be made."""
        listener = pipe.listen(PATH)
        connected = self.api.next_handle
        self.api.connect_result = (False, w.ERROR_PIPE_CONNECTED)
        self.api.pipe_errors = [w.ERROR_ACCESS_DENIED - 3]    # the next instance fails once
        with self.assertRaises(OSError):
            listener.accept()
        self.assertIn(("CloseHandle", (connected,)), self.api.calls)
        conn, _ = listener.accept()                          # a fresh instance, a fresh client
        self.assertNotEqual(conn.fileno(), connected)

    def test_a_closed_listener_raises_oserror_so_the_server_loop_ends(self):
        listener = pipe.listen(PATH)
        listener.close()
        self.assertIn("CancelIoEx", self.api.names())
        with self.assertRaises(OSError):
            listener.accept()


class ConnectTest(PipeTestBase):
    def test_the_pipe_name_is_per_user_and_per_data_folder(self):
        self.assertNotEqual(self.address("/state/haulbay/haulbay.sock"),
                            self.address("/sandbox/state/haulbay/haulbay.sock"))
        self.assertEqual(self.address(), self.address(PATH))

    def test_nothing_listening_raises_file_not_found_at_once(self):
        self.api.file_errors = [w.ERROR_FILE_NOT_FOUND]
        with self.assertRaises(FileNotFoundError):
            pipe.connect(PATH)
        self.assertNotIn("WaitNamedPipeW", self.api.names())

    def test_a_busy_pipe_is_waited_for_then_used_with_the_timeout_kept(self):
        self.api.file_errors = [w.ERROR_PIPE_BUSY, 0]
        conn = pipe.connect(PATH, 3)
        self.assertIsInstance(conn, pipe.PipeConnection)
        self.assertIn("WaitNamedPipeW", self.api.names())
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.waits = [False]
        self.api.overlapped = [(0, w.ERROR_OPERATION_ABORTED)]
        with self.assertRaises(socket.timeout):
            conn.recv(10)
        wait = [c[1] for c in self.api.calls if c[0] == "WaitForSingleObject"][-1]
        self.assertEqual(wait[1], 3000)

    def test_a_pipe_that_stays_busy_is_a_timeout(self):
        self.api.file_errors = [w.ERROR_PIPE_BUSY] * 1000
        with mock.patch.object(pipe, "CONNECT_BUSY_SECONDS", 0):
            with self.assertRaises(TimeoutError):
                pipe.connect(PATH)

    def test_client_is_overlapped_and_cannot_be_impersonated(self):
        pipe.connect(PATH)
        (args,) = [c[1] for c in self.api.calls if c[0] == "CreateFileW"]
        self.assertEqual(args[0], self.address())
        self.assertTrue(args[5] & w.FILE_FLAG_OVERLAPPED)
        self.assertTrue(args[5] & w.SECURITY_SQOS_PRESENT)
        self.assertEqual(args[5] & 0x00030000, w.SECURITY_IDENTIFICATION)

    def test_a_pipe_owned_by_another_account_is_refused_before_sending(self):
        self.owner = "S-1-5-21-1-1-1-500"
        with self.assertRaises(PermissionError):
            pipe.connect(PATH)
        self.assertIn("CloseHandle", self.api.names())
        self.assertNotIn("WriteFile", self.api.names())

    def test_exists_never_takes_an_instance(self):
        self.api.waitpipe = [(True, 0), (False, w.ERROR_SEM_TIMEOUT),
                             (False, w.ERROR_FILE_NOT_FOUND)]
        self.assertEqual([pipe.exists(PATH) for _ in range(3)], [True, True, False])
        self.assertNotIn("CreateFileW", self.api.names())


class ConnectionTest(PipeTestBase):
    def setUp(self):
        super().setUp()
        self.conn = pipe.PipeConnection(7)

    def test_recv_returns_the_bytes_read(self):
        self.api.reads = [(b"hello\n", 0)]
        self.assertEqual(self.conn.recv(100), b"hello\n")

    def test_recv_after_the_other_end_closed_is_empty(self):
        self.api.reads = [(None, w.ERROR_BROKEN_PIPE)]
        self.assertEqual(self.conn.recv(100), b"")
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.overlapped = [(0, w.ERROR_BROKEN_PIPE)]
        self.assertEqual(self.conn.recv(100), b"")

    def test_recv_timeout_cancels_and_raises_socket_timeout(self):
        self.conn.settimeout(3)
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.waits = [False]
        self.api.overlapped = [(0, w.ERROR_OPERATION_ABORTED)]
        with self.assertRaises(socket.timeout):
            self.conn.recv(100)
        self.assertIn("CancelIoEx", self.api.names())
        wait = [c[1] for c in self.api.calls if c[0] == "WaitForSingleObject"][0]
        self.assertEqual(wait[1], 3000)

    def test_data_that_lands_during_the_cancel_is_kept(self):
        self.conn.settimeout(1)
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.waits = [False]
        self.api.overlapped = [(4, 0)]
        self.assertEqual(len(self.conn.recv(100)), 4)

    def test_sendall_writes_big_data_in_pieces(self):
        data = b"x" * (pipe.BUFFER * 2 + 5)
        self.conn.sendall(data)
        sizes = [c[1][2] for c in self.api.calls if c[0] == "WriteFile"]
        self.assertEqual(sizes, [pipe.BUFFER, pipe.BUFFER, 5])

    def test_sendall_to_a_closed_other_end_is_a_broken_pipe(self):
        self.api.writes = [(False, w.ERROR_NO_DATA)]
        with self.assertRaises(BrokenPipeError):
            self.conn.sendall(b"x")

    def test_the_hub_can_drop_a_silent_pipe_client(self):
        """ipc/hub.py ends a lost or silent client with shutdown() then
        close(), as for a socket (review fix: a pipe had no shutdown)."""
        from app.ipc.hub import Hub
        now = [0.0]
        hub = Hub(clock=lambda: now[0], hello_deadline=5)
        hub.add(self.conn)
        now[0] = 100.0
        hub.expire()
        self.assertEqual(hub.count(), 0)
        self.assertIn(("CancelIoEx", (7, None)), self.api.calls)
        self.assertEqual(self.api.names().count("CloseHandle"), 1)
        self.assertEqual(self.conn.recv(10), b"")
        with self.assertRaises(BrokenPipeError):
            self.conn.sendall(b"x")

    def test_close_during_a_read_releases_the_handle_only_after_the_read(self):
        """Review fix: another thread's close() while a read waits must not
        free the handle under it (Windows could hand the number out again)."""
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.overlapped = [(0, w.ERROR_OPERATION_ABORTED)]
        def close_meanwhile(*a):
            self.conn.close()                 # "another thread"
            return w.WAIT_OBJECT_0
        self.api.on_wait = close_meanwhile
        self.assertEqual(self.conn.recv(10), b"")
        calls = self.api.calls
        pipe_closes = [i for i, c in enumerate(calls) if c == ("CloseHandle", (7,))]
        self.assertEqual(len(pipe_closes), 1, "the pipe handle is closed exactly once")
        finished = [i for i, c in enumerate(calls) if c[0] == "GetOverlappedResult"][-1]
        self.assertGreater(pipe_closes[0], finished,
                           "the pipe handle was closed before the read finished")
        self.assertEqual(self.conn.recv(10), b"")

    def test_a_failed_wait_is_an_error_not_a_finished_read(self):
        """Review fix: WAIT_FAILED meant "done" and then a wait forever."""
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.on_wait = lambda *a: w.WAIT_FAILED
        with self.assertRaises(OSError):
            self.conn.recv(10)
        self.assertNotIn("GetOverlappedResult", self.api.names())

    def test_an_endless_wait_is_cut_into_slices_so_ctrl_c_gets_through(self):
        """Stage A on Windows: a wait with no timeout sat in one endless
        WaitForSingleObject, so Ctrl+C (and the app's quit) never got in."""
        self.api.reads = [(None, w.ERROR_IO_PENDING)]
        self.api.waits = [False, False, True]
        self.api.overlapped = [(3, 0)]
        self.assertEqual(len(self.conn.recv(10)), 3)
        waits = [c[1][1] for c in self.api.calls if c[0] == "WaitForSingleObject"]
        self.assertEqual(waits, [pipe.WAIT_SLICE_MS] * 3)

    def test_sendall_honours_the_timeout(self):
        """Review fix: a peer that stops reading cannot hang a writer."""
        self.conn.settimeout(2)
        self.api.writes = [(False, w.ERROR_IO_PENDING)]
        self.api.waits = [False]
        self.api.overlapped = [(0, w.ERROR_OPERATION_ABORTED)]
        with self.assertRaises(socket.timeout):
            self.conn.sendall(b"x")
        self.assertIn("CancelIoEx", self.api.names())

    def test_a_write_that_moves_nothing_is_a_broken_pipe_not_a_loop(self):
        self.api.writes = [(False, w.ERROR_IO_PENDING)]
        self.api.overlapped = [(0, 0)]
        with self.assertRaises(BrokenPipeError):
            self.conn.sendall(b"x")

    def test_close_wakes_a_waiting_reader_and_is_idempotent(self):
        self.conn.close()
        self.conn.close()
        self.assertEqual(self.api.names().count("CloseHandle"), 1)
        self.assertEqual(self.api.calls[0], ("CancelIoEx", (7, None)))
        self.assertEqual(self.conn.recv(10), b"")


if __name__ == "__main__":
    unittest.main()
