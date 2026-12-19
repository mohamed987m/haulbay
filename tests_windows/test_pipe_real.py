"""On real Windows: the named pipe, the mutex, the user's
SID and privileges. Harmless anywhere: random names, nothing outlives the test."""

import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

if sys.platform != "win32":
    raise unittest.SkipTest("Windows only")

from app.platform.windows import channel, lock, spawn, winapi  # noqa: E402


class RealPipeTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.gettempdir()) / f"haulbay-test-{uuid.uuid4().hex}.sock"
        self.listener = channel.listen(self.path)
        self.listener.settimeout(1.0)
        self.addCleanup(self.listener.close)

    def accept(self):
        box = {}

        def run():
            while "conn" not in box:
                try:
                    box["conn"], _ = self.listener.accept()
                except TimeoutError:
                    continue
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t, box

    def pair(self):
        t, box = self.accept()
        client = channel.connect(self.path)
        t.join(5)
        self.addCleanup(client.close)
        self.addCleanup(box["conn"].close)
        return box["conn"], client

    def test_1_a_waiting_read_does_not_block_a_write_on_another_thread(self):
        """The T8a claim: checked before anything else."""
        server, client = self.pair()
        got = {}
        reader = threading.Thread(target=lambda: got.setdefault("data", client.recv(100)),
                                  daemon=True)
        reader.start()
        time.sleep(0.3)                      # the client now waits in recv
        started = time.monotonic()
        client.sendall(b"ping\n")            # a write on the same handle, another thread
        self.assertLess(time.monotonic() - started, 2.0, "the write waited for the read")
        self.assertEqual(server.recv(100), b"ping\n")
        server.sendall(b"pong\n")
        reader.join(5)
        self.assertEqual(got.get("data"), b"pong\n")

    def test_round_trip_and_end_of_stream(self):
        """More than the pipe's buffer: the writer waits for the reader, so
        they run on two threads, as in the app (stage A: one thread hung)."""
        server, client = self.pair()
        writer = threading.Thread(target=client.sendall, args=(b"x" * 200000,), daemon=True)
        writer.start()
        received = b""
        server.settimeout(10)
        while len(received) < 200000:
            received += server.recv(65536)
        writer.join(10)
        self.assertFalse(writer.is_alive())
        self.assertEqual(len(received), 200000)
        client.close()
        self.assertEqual(server.recv(100), b"")

    def test_recv_timeout_is_a_socket_timeout_and_keeps_the_connection(self):
        server, client = self.pair()
        client.settimeout(0.3)
        with self.assertRaises(TimeoutError):
            client.recv(10)
        server.sendall(b"late\n")
        client.settimeout(5)
        self.assertEqual(client.recv(10), b"late\n")

    def test_close_wakes_a_reader_on_another_thread(self):
        server, client = self.pair()
        got = {}
        reader = threading.Thread(target=lambda: got.setdefault("data", server.recv(10)),
                                  daemon=True)
        reader.start()
        time.sleep(0.3)
        server.close()
        reader.join(5)
        self.assertFalse(reader.is_alive(), "the reader still waits after close()")

    def test_a_second_server_of_the_same_name_is_refused(self):
        with self.assertRaises(PermissionError):
            channel.listen(self.path)

    def test_two_clients_at_once_and_exists(self):
        self.assertTrue(channel.exists(self.path))
        self.pair()
        self.pair()
        self.assertFalse(channel.exists(str(self.path) + "-none"))

    def test_the_pipe_is_owned_by_this_user(self):
        server, client = self.pair()
        self.assertEqual(winapi.owner_sid(client.fileno()), winapi.user_sid())

    def test_nothing_listening_raises_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            channel.connect(str(self.path) + "-none")



def unverified_known_folder(folder_id: str) -> str | None:
    """SHGetKnownFolderPath with KF_FLAG_DONT_VERIFY: the path even when the
    folder does not exist (this test only; the app keeps flags 0)."""
    import ctypes
    guid = winapi.GUID.from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    out = ctypes.c_wchar_p()
    failed = winapi.api().SHGetKnownFolderPath(ctypes.byref(guid), 0x4000, None,
                                               ctypes.byref(out)) != 0
    try:
        return None if failed else out.value
    finally:
        winapi.api().CoTaskMemFree(out)

class RealAccountFactsTest(unittest.TestCase):
    def test_user_sid_is_the_one_windows_reports(self):
        done = subprocess.run([spawn.system_tool("whoami.exe"), "/user", "/fo", "csv", "/nh"],
                              capture_output=True, text=True, **spawn.popen_kwargs())
        sid = done.stdout.strip().split(",")[-1].strip('"')
        self.assertTrue(sid.startswith("S-1-5-"))
        self.assertEqual(winapi.user_sid(), sid)

    def test_privileges_are_read_from_the_token(self):
        self.assertTrue(winapi.has_privilege("SeChangeNotifyPrivilege"), "every account has it")
        self.assertFalse(winapi.has_privilege("SeTcbPrivilege"), "no normal account has it")

    def test_known_folders_answer(self):
        # Windows builds these from %USERPROFILE%, which the runner points at
        # an empty throw-away folder. With flags 0 Windows checks the folder
        # exists, so known_folder answers None there and the run counts as
        # sandboxed (nothing touches the account). KF_FLAG_DONT_VERIFY, read
        # here only, shows the call itself answers.
        from app.platform.windows import paths
        for name in ("RoamingAppData", "LocalAppData"):
            with self.subTest(name=name):
                self.assertTrue(unverified_known_folder(winapi.FOLDERID[name]), name)
                if winapi.known_folder(winapi.FOLDERID[name]) is None:
                    self.assertTrue(paths.is_sandboxed(), "a missing folder must mean sandboxed")


class RealMutexTest(unittest.TestCase):
    def test_second_take_is_refused_then_free_after_release(self):
        name = rf"Local\haulbay-test-{uuid.uuid4().hex}"
        self.assertTrue(lock.take_instance_lock(name))
        handle, already = winapi.create_mutex(name)
        winapi.close_handle(handle)
        self.assertTrue(already)
        lock.release_instance_lock()
        handle, already = winapi.create_mutex(name)
        winapi.close_handle(handle)
        self.assertFalse(already)


if __name__ == "__main__":
    unittest.main()
