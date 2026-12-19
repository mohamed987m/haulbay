"""Download update from a localhost release
stand-in: the signed list first, then the file from the address built from
the constant, the version and the expected name; size, redirect, cancel and
free-space rules; a file that fails is deleted; the ready file is checked
again later. Keys are throw-away keys made in the test."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.support import updates
from tests.platform_skips import assert_mode, linux_only

NAME = "haulbay_9.0.0-1_amd64.deb"
DATA = b"the new package " * 1000


def _key():
    key = Ed25519PrivateKey.generate()
    return key, key.public_key().public_bytes(serialization.Encoding.Raw,
                                              serialization.PublicFormat.Raw).hex()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append(self.path)
        files = self.server.files
        if self.path in self.server.redirects:
            self.send_response(302)
            self.send_header("Location", self.server.redirects[self.path])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = files.get(self.path)
        if data is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


class DownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost",
                                               "no_proxy": "127.0.0.1,localhost"})
        cls.env.start()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                     "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(name, None)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.env.stop()

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-upd-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.folder = self.work / "cache" / "updates"
        self.key, self.public = _key()
        self.server.seen = []
        self.server.redirects = {}
        self.publish(DATA)

    def publish(self, data, signed_data=None, version="9.0.0", sig=True, key=None):
        prefix = f"/o/r/releases/download/v{version}/"
        sums = (f"haulbay-release {version}\n"
                f"{hashlib.sha256(signed_data or data).hexdigest()}  {NAME}\n").encode()
        self.server.files = {prefix + NAME: data, prefix + "SHA256SUMS": sums}
        if sig:
            self.server.files[prefix + "SHA256SUMS.sig"] = (key or self.key).sign(sums)

    def download(self, size=len(DATA), digest=None, cancel=None, progress=None, keys=None):
        return updates.download_update(
            "o/r", "9.0.0", NAME, size, digest, self.folder, running="0.8.1",
            cancel=cancel or threading.Event(), progress=progress, base=self.base,
            keys=(self.public,) if keys is None else keys)

    # 42
    def test_the_file_comes_from_the_built_address_and_is_kept_private(self):
        seen = []
        result = self.download(progress=lambda done, total: seen.append((done, total)))
        self.assertTrue(result.ok, result.message)
        self.assertEqual(result.message, "Haulbay 9.0.0 is downloaded and checked.")
        path = self.folder / NAME
        self.assertEqual(result.path, path)
        self.assertEqual(path.read_bytes(), DATA)
        assert_mode(self, path, 0o600)
        assert_mode(self, self.folder, 0o700)
        self.assertEqual(self.server.seen, ["/o/r/releases/download/v9.0.0/SHA256SUMS",
                                            "/o/r/releases/download/v9.0.0/SHA256SUMS.sig",
                                            f"/o/r/releases/download/v9.0.0/{NAME}"])
        self.assertEqual(seen[-1], (len(DATA), len(DATA)))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         sorted([NAME, "SHA256SUMS", "SHA256SUMS.sig"]))

    def test_anything_already_in_the_folder_is_deleted_first(self):
        self.folder.mkdir(parents=True)
        (self.folder / "old.deb").write_bytes(b"old")
        self.assertTrue(self.download().ok)
        self.assertFalse((self.folder / "old.deb").exists())

    def test_the_name_must_be_a_plain_file_name(self):
        for bad in ("../x.deb", "a/b.deb", "", "SHA256SUMS"):
            result = updates.download_update("o/r", "9.0.0", bad, 10, None, self.folder,
                                             running="0.8.1", cancel=threading.Event(),
                                             base=self.base, keys=(self.public,))
            self.assertFalse(result.ok, bad)
        self.assertEqual(self.server.seen, [])

    # 43
    def test_too_long_too_short_or_too_big_is_stopped_and_deleted(self):
        self.publish(DATA + b"extra", signed_data=DATA)
        result = self.download()
        self.assertFalse(result.ok)
        self.assertEqual(result.message, updates.DOWNLOAD_FAILED)
        self.assertFalse(any(self.folder.iterdir()))
        self.publish(DATA[:-5], signed_data=DATA)
        self.assertFalse(self.download().ok)
        self.assertFalse(any(self.folder.iterdir()))
        self.server.seen = []
        self.assertFalse(self.download(size=updates.MAX_FILE_BYTES + 1).ok)
        self.assertNotIn(f"/o/r/releases/download/v9.0.0/{NAME}", self.server.seen)

    # 44
    def test_redirects_only_to_https_or_this_computer(self):
        where = f"/o/r/releases/download/v9.0.0/{NAME}"
        self.server.redirects = {where: "/store/file"}
        self.server.files["/store/file"] = DATA
        self.assertTrue(self.download().ok)
        self.server.redirects = {where: "http://example.invalid/file"}
        with mock.patch.object(updates.requests, "get", wraps=updates.requests.get) as get:
            self.assertFalse(self.download().ok)
        self.assertFalse(any("example.invalid" in str(c.args[0]) for c in get.call_args_list))
        self.assertFalse(any(self.folder.iterdir()))

    # 45
    def test_cancel_stops_and_deletes_the_partial(self):
        cancel = threading.Event()
        result = self.download(cancel=cancel, progress=lambda done, total: cancel.set())
        self.assertFalse(result.ok)
        self.assertEqual(result.message, updates.CANCELLED)
        self.assertFalse(any(self.folder.iterdir()))

    # 46
    def test_not_enough_free_space_downloads_nothing(self):
        usage = shutil.disk_usage(self.work)._replace(free=1000)
        with mock.patch.object(updates.shutil, "disk_usage", return_value=usage):
            result = self.download()
        self.assertEqual(result.message, "Not enough free space for the update (1 MB needed).")
        self.assertNotIn(f"/o/r/releases/download/v9.0.0/{NAME}", self.server.seen)

    # 6.7: no signature, an unknown key, a tampered file, a disagreeing digest
    def test_a_release_without_a_valid_signature_downloads_nothing(self):
        self.publish(DATA, sig=False)
        result = self.download()
        self.assertEqual(result.message, updates.CANNOT_CHECK)
        self.assertNotIn(f"/o/r/releases/download/v9.0.0/{NAME}", self.server.seen)
        other, _ = _key()
        self.publish(DATA, key=other)
        self.assertEqual(self.download().message, updates.CANNOT_CHECK)
        self.publish(DATA)
        self.assertEqual(self.download(keys=()).message, updates.CANNOT_CHECK,
                         "no built-in key: nothing is ever downloaded")
        self.assertFalse(any(self.folder.iterdir()))

    def test_a_file_not_matching_its_signed_hash_is_deleted(self):
        tampered = DATA[:-1] + b"!"
        self.publish(tampered, signed_data=DATA)
        result = self.download()
        self.assertEqual(result.message, updates.NOT_GENUINE)
        self.assertFalse(any(self.folder.iterdir()))
        self.publish(DATA)
        self.assertEqual(self.download(digest="sha256:" + "0" * 64).message, updates.NOT_GENUINE)

    # 6.4: the ready file is checked again (next start, right before install)
    def test_the_ready_file_is_checked_again_and_a_changed_one_deleted(self):
        self.assertTrue(self.download().ok)
        ready = updates.ready_update(self.folder, "0.8.1", keys=(self.public,))
        self.assertEqual(ready[:2], ("9.0.0", self.folder / NAME))
        self.assertRegex(ready[2], r"^[0-9a-f]{64}$")
        self.assertIsNone(updates.ready_update(self.folder, "9.0.0", keys=(self.public,)),
                          "already running that version: not ready")
        self.assertTrue(self.download().ok)
        (self.folder / NAME).write_bytes(DATA[:-1] + b"!")
        self.assertIsNone(updates.ready_update(self.folder, "0.8.1", keys=(self.public,)))
        self.assertFalse(any(self.folder.iterdir()), "a file that fails is deleted")
        self.assertIsNone(updates.ready_update(self.work / "none", "0.8.1", keys=(self.public,)))

    def test_cancel_in_the_middle_of_a_large_file(self):
        big = b"x" * (4 * 1024 * 1024)
        self.publish(big)
        cancel = threading.Event()
        seen = []

        def progress(done, total):
            seen.append(done)
            if len(seen) == 2:
                cancel.set()

        result = self.download(size=len(big), cancel=cancel, progress=progress)
        self.assertEqual(result.message, updates.CANCELLED)
        self.assertLess(seen[-1], len(big), "stopped before the end")
        self.assertFalse(any(self.folder.iterdir()))

    def test_a_redirect_loop_stops_after_five_hops(self):
        where = f"/o/r/releases/download/v9.0.0/{NAME}"
        self.server.redirects = {where: "/hop0"}
        self.server.redirects.update({f"/hop{i}": f"/hop{i + 1}" for i in range(10)})
        self.assertEqual(self.download().message, updates.DOWNLOAD_FAILED)
        self.assertIn("/hop4", self.server.seen)
        self.assertNotIn("/hop5", self.server.seen)

    def test_a_bad_version_or_size_downloads_nothing(self):
        for version, size in (("9.0", 10), ("v9.0.0", 10), ("9.0.0", 0), ("9.0.0", True),
                              ("9.0.0", "10"), ("9.0.0", -1)):
            result = updates.download_update("o/r", version, NAME, size, None, self.folder,
                                             running="0.8.1", cancel=threading.Event(),
                                             base=self.base, keys=(self.public,))
            self.assertEqual(result.message, updates.DOWNLOAD_FAILED, (version, size))
        self.assertEqual(self.server.seen, [])

    @linux_only("a symbolic link needs a right a standard Windows user lacks")
    def test_a_linked_updates_folder_is_never_followed(self):
        target = self.work / "elsewhere"
        target.mkdir()
        (target / "keep.txt").write_bytes(b"keep")
        self.folder.parent.mkdir(parents=True)
        self.folder.symlink_to(target)
        self.assertEqual(self.download().message, updates.DOWNLOAD_FAILED)
        updates.clear(self.folder)
        self.assertIsNone(updates.ready_update(self.folder, "0.8.1", keys=(self.public,)))
        self.assertTrue((target / "keep.txt").exists())

    @linux_only("a symbolic link needs a right a standard Windows user lacks")
    def test_the_ready_check_refuses_anything_odd(self):
        keys = (self.public,)
        cases = {
            "an extra file": lambda: (self.folder / "extra.deb").write_bytes(b"x"),
            "a subfolder": lambda: (self.folder / "sub").mkdir(),
            "no signature": lambda: (self.folder / "SHA256SUMS.sig").unlink(),
            "no list": lambda: (self.folder / "SHA256SUMS").unlink(),
            "a link": lambda: ((self.folder / NAME).rename(self.work / "real.deb"),
                               (self.folder / NAME).symlink_to(self.work / "real.deb")),
        }
        for what, spoil in cases.items():
            self.assertTrue(self.download().ok)
            spoil()
            self.assertIsNone(updates.ready_update(self.folder, "0.8.1", keys=keys), what)
            self.assertFalse(any(self.folder.iterdir()), what)
        self.assertTrue(self.download().ok)
        self.assertIsNone(updates.ready_update(self.folder, "0.8.1", keys=keys,
                                               name="haulbay-9.0.0-1.x86_64.rpm"),
                          "another kind of install's file")
        self.assertTrue(self.download().ok)
        other, other_public = _key()
        self.assertIsNone(updates.ready_update(self.folder, "0.8.1", keys=(other_public,)))
        self.assertTrue(self.download().ok)
        self.assertEqual(updates.ready_update(self.folder, "0.8.1", keys=keys, name=NAME)[0],
                         "9.0.0")

    def test_clear_empties_the_folder(self):
        self.assertTrue(self.download().ok)
        updates.clear(self.folder)
        self.assertFalse(any(self.folder.iterdir()))
        updates.clear(self.work / "missing")      # no error


if __name__ == "__main__":
    unittest.main()
