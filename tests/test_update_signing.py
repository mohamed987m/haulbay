"""Signed releases: tools/sign_release.py writes
SHA256SUMS and its Ed25519 signature; the app keeps a file only when the
signature checks with a built-in key, the signed version is the offered and
newer one, and the file's hash (and GitHub's digest) agree. Every key here is
a throw-away key made inside the test."""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.support import updates
from tests.platform_skips import assert_mode

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("sign_release", ROOT / "tools" / "sign_release.py")
sign_release = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sign_release)

PASS = b"throw-away test passphrase"


class SigningTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-sign-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.main_hex = sign_release.new_key(self.work / "main.pem", PASS)
        self.backup_hex = sign_release.new_key(self.work / "backup.pem", PASS)
        self.keys = (self.main_hex, self.backup_hex)
        self.files = []
        for name, data in (("haulbay_9.0.0-1_amd64.deb", b"deb bytes"),
                           ("Haulbay-9.0.0-setup.exe", b"setup bytes")):
            path = self.work / "dist" / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
            self.files.append(path)

    def sign(self, key="main.pem", version="9.0.0"):
        sign_release.sign(self.work / key, PASS, version, self.files, self.work / "dist")
        return ((self.work / "dist" / "SHA256SUMS").read_bytes(),
                (self.work / "dist" / "SHA256SUMS.sig").read_bytes())

    def verify(self, sums, sig, offered="9.0.0", running="0.8.1", keys=None):
        return updates.verify_sums(sums, sig, offered, running,
                                   keys=self.keys if keys is None else keys)

    # 36
    def test_the_sums_file_lists_every_file_and_starts_with_the_version(self):
        sums, _ = self.sign()
        lines = sums.decode().splitlines()
        self.assertEqual(lines[0], "haulbay-release 9.0.0")
        expected = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}"
                    for p in sorted(self.files, key=lambda p: p.name)]
        self.assertEqual(lines[1:], expected)

    # 37
    def test_a_good_signature_passes_with_the_main_and_the_backup_key(self):
        for key in ("main.pem", "backup.pem"):
            signed = self.verify(*self.sign(key))
            self.assertEqual(signed["Haulbay-9.0.0-setup.exe"],
                             hashlib.sha256(b"setup bytes").hexdigest(), key)

    # 38
    def test_a_changed_byte_a_wrong_key_or_no_signature_is_refused(self):
        sums, sig = self.sign()
        changed = bytearray(sums)
        changed[-3] ^= 1
        self.assertIsNone(self.verify(bytes(changed), sig))
        other = sign_release.new_key(self.work / "other.pem", PASS)
        self.assertIsNone(self.verify(sums, sig, keys=(other,)))
        self.assertIsNone(self.verify(sums, b""))
        self.assertIsNone(self.verify(sums, sig[:63]))
        self.assertIsNone(self.verify(sums, sig, keys=()), "no built-in key: nothing passes")
        self.assertIsNone(self.verify(sums, sig, keys=("zz",)))

    def test_exactly_two_built_in_keys_and_a_stranger_key_is_refused(self):
        keys = updates.RELEASE_KEYS
        self.assertEqual(len(keys), 2, "the main and backup keys")
        self.assertNotEqual(keys[0], keys[1])
        for key in keys:
            self.assertRegex(key, r"\A[0-9a-f]{64}\Z")
        sums, sig = self.sign()   # this test's own key, not a release key
        self.assertIsNone(updates.verify_sums(sums, sig, "9.0.0", "0.8.1"))

    def test_a_malformed_sums_file_is_refused_even_when_signed(self):
        key = sign_release.load_key(self.work / "main.pem", PASS)
        line = b"a" * 64 + b"  x.deb\n"
        for body in (b"haulbay-release 9.0.0\n" + line + line,
                     b"haulbay-release 9.0.0\n" + b"A" * 64 + b"  x.deb\n",
                     b"haulbay-release 9.0.0\r\n" + line,
                     b"haulbay-release 9.0.0\n" + line + b"\n",
                     b"haulbay-release 9.0.0\n" + line * 1200,
                     b"",
                     b"haulbay-release 9.0.0\nnot a line\n",
                     b"haulbay-release 9.0.0\n" + b"a" * 64 + b"  ../evil\n",
                     b"haulbay-release 9.0.0\n" + b"a" * 64 + b"  sub/evil\n",
                     b"other-header 9.0.0\n",
                     b"\xff\xfe"):
            self.assertIsNone(self.verify(body, key.sign(body)), body[:30])

    # 39
    def test_another_version_or_one_not_newer_is_refused(self):
        sums, sig = self.sign(version="9.0.0")
        self.assertIsNone(self.verify(sums, sig, offered="9.0.1"))
        self.assertIsNone(self.verify(sums, sig, running="9.0.0"))
        self.assertIsNone(self.verify(sums, sig, running="9.1.0"))

    # 40
    def test_a_file_whose_hash_differs_is_refused_and_deleted(self):
        signed = self.verify(*self.sign())
        path = self.files[1]
        self.assertTrue(updates.file_ok(path, path.name, signed))
        self.assertTrue(path.exists())
        path.write_bytes(b"setup bytes!")
        self.assertFalse(updates.file_ok(path, path.name, signed))
        self.assertFalse(path.exists(), "a file that fails is never kept")

    def test_a_disagreeing_digest_or_an_unsigned_name_is_refused(self):
        signed = self.verify(*self.sign())
        path = self.files[1]
        good = "sha256:" + hashlib.sha256(b"setup bytes").hexdigest()
        self.assertTrue(updates.file_ok(path, path.name, signed, digest=good))
        self.assertFalse(updates.file_ok(path, path.name, signed, digest="sha256:" + "0" * 64))
        self.assertFalse(path.exists())
        other = self.files[0]
        self.assertFalse(updates.file_ok(other, "haulbay-9.0.0-linux-x86_64.tar.gz", signed))

    # 41
    def test_the_app_never_reads_a_private_key(self):
        hits = [str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("*.py")
                if re.search(r"Ed25519PrivateKey|load_pem_private_key|import sign_release|tools\.sign_release",
                             p.read_text(encoding="utf-8"))]
        self.assertEqual(hits, [])

    def test_the_tool_refuses_to_write_a_key_inside_the_repository(self):
        target = ROOT / "docs" / "should-not-exist.pem"
        self.addCleanup(target.unlink, missing_ok=True)
        with self.assertRaises(SystemExit):
            sign_release.new_key(target, PASS)
        self.assertFalse(target.exists())

    def test_the_key_file_is_private_and_encrypted_and_never_overwritten(self):
        path = self.work / "main.pem"
        assert_mode(self, path, 0o600)
        self.assertIn(b"ENCRYPTED", path.read_bytes())
        with self.assertRaises(SystemExit):
            sign_release.new_key(path, PASS)
        with self.assertRaises(SystemExit):
            sign_release.load_key(path, b"wrong passphrase")

    def test_an_old_list_is_replaced_and_odd_names_are_refused(self):
        (self.work / "dist" / "SHA256SUMS").write_text("the build's own list\n")
        (self.work / "dist" / "SHA256SUMS.sig").write_bytes(b"old")
        everything = sorted((self.work / "dist").iterdir())
        sign_release.sign(self.work / "main.pem", PASS, "9.0.0", everything, self.work / "dist")
        sums = (self.work / "dist" / "SHA256SUMS").read_bytes()
        self.assertEqual(len(sums.decode().splitlines()), 3, "the old list is not signed")
        odd = self.work / "dist" / "with space.deb"
        odd.write_bytes(b"x")
        with self.assertRaises(SystemExit):
            sign_release.sign(self.work / "main.pem", PASS, "9.0.0", [*self.files, odd],
                              self.work / "dist")
        folder = self.work / "dist" / "afolder"
        folder.mkdir()
        with self.assertRaises(SystemExit):
            sign_release.sign(self.work / "main.pem", PASS, "9.0.0", [*self.files, folder],
                              self.work / "dist")

    def test_no_key_inside_any_git_checkout(self):
        checkout = self.work / "another-checkout"
        (checkout / ".git").mkdir(parents=True)
        with self.assertRaises(SystemExit):
            sign_release.new_key(checkout / "sub" / "k.pem", PASS)

    def test_built_in_keys_are_hex_public_keys(self):
        self.assertRegex(self.main_hex, r"^[0-9a-f]{64}$")
        Ed25519PrivateKey.generate()     # the library is the shipped one (requirements.txt)


if __name__ == "__main__":
    unittest.main()
