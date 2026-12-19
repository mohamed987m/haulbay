#!/usr/bin/env python3
"""Sign a Haulbay release.
Runs only on the maintainer's machine; the app
never reads a private key.

  tools/sign_release.py --new-key PATH            make a key pair (twice: main, backup)
  tools/sign_release.py --key PATH --version V FILE...   write SHA256SUMS(.sig)

A key file is Ed25519, encrypted with a passphrase you type, 0600, and is
never written inside this repository or over an existing file. SHA256SUMS
starts with `haulbay-release <V>`, then `<sha256>  <file name>` per file;
SHA256SUMS.sig is the raw 64-byte signature of SHA256SUMS. Both go next to
the files.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import os
import re
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.support import updates  # noqa: E402  (the app's own parser checks the output)
_VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")


def _public_hex(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(serialization.Encoding.Raw,
                                         serialization.PublicFormat.Raw).hex()


def new_key(path: Path, passphrase: bytes) -> str:
    """Write a new encrypted private key to `path`; returns the public key
    (64 hex characters) for RELEASE_KEYS in app/support/updates.py."""
    path = Path(path).absolute()
    if any((d / ".git").exists() for d in path.resolve().parents) or path.resolve().is_relative_to(ROOT):
        sys.exit("Refused: a private key never goes inside a repository. "
                 "Choose a folder outside it, on a USB stick for example.")
    if path.exists():
        sys.exit(f"Refused: {path.name} already exists; it is never overwritten.")
    if not passphrase:
        sys.exit("Refused: the key needs a passphrase.")
    key = Ed25519PrivateKey.generate()
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.BestAvailableEncryption(passphrase))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
            f.flush()
            os.fsync(f.fileno())        # a USB stick may be pulled at once
        if _public_hex(load_key(path, passphrase)) != _public_hex(key):
            raise OSError("the key read back differs")
    except (OSError, SystemExit):
        path.unlink(missing_ok=True)
        sys.exit("The key could not be written; nothing was kept. Try again.")
    return _public_hex(key)


def load_key(path: Path, passphrase: bytes) -> Ed25519PrivateKey:
    try:
        key = serialization.load_pem_private_key(Path(path).read_bytes(), passphrase)
    except (OSError, ValueError, TypeError):
        sys.exit("Could not open the key: wrong passphrase, or not a key file.")
    if not isinstance(key, Ed25519PrivateKey):
        sys.exit("Not a Haulbay signing key (Ed25519).")
    return key


def sign(key_path: Path, passphrase: bytes, version: str, files, out: Path) -> str:
    """Write SHA256SUMS and SHA256SUMS.sig into `out`; returns the public key."""
    if not _VERSION.fullmatch(version):
        sys.exit(f"Not a version like 0.8.2: {version!r}")
    # an old list from the build or an earlier signing is replaced, not signed
    files = [Path(f) for f in files if Path(f).name not in (updates.SUMS_NAME, updates.SIG_NAME)]
    names = [f.name for f in files]
    if not files or len(set(names)) != len(names):
        sys.exit("Give each release file once.")
    for f in files:
        if not updates.FILE_NAME.fullmatch(f.name) or f.is_symlink() or not f.is_file():
            sys.exit(f"Refused: {f.name!r} is not a plain file with a simple name "
                     "(letters, digits, . _ + -).")
    key = load_key(key_path, passphrase)
    lines = [f"haulbay-release {version}"]
    for f in sorted(files, key=lambda p: Path(p).name):
        lines.append(f"{hashlib.sha256(Path(f).read_bytes()).hexdigest()}  {Path(f).name}")
    sums = ("\n".join(lines) + "\n").encode()
    sig = key.sign(sums)
    if updates.verify_sums(sums, sig, version, "0.0.0", keys=(_public_hex(key),)) is None:
        sys.exit("The signed list does not read back in Haulbay's own check; nothing was written.")
    Path(out, updates.SUMS_NAME).write_bytes(sums)
    Path(out, updates.SIG_NAME).write_bytes(sig)
    public = _public_hex(key)
    if updates.RELEASE_KEYS and public not in updates.RELEASE_KEYS:
        print("Warning: this key is not one of the two built into Haulbay; "
              "installed copies will refuse this release.", file=sys.stderr)
    return public


def main() -> int:
    parser = argparse.ArgumentParser(description="Sign a Haulbay release.")
    parser.add_argument("--new-key", metavar="PATH", help="make a new key file at PATH")
    parser.add_argument("--key", metavar="PATH", help="the key file to sign with")
    parser.add_argument("--version", help="the release version, e.g. 0.8.2")
    parser.add_argument("files", nargs="*", help="the release files")
    args = parser.parse_args()
    if args.new_key:
        first = getpass.getpass("Passphrase for the new key: ").encode()
        if getpass.getpass("The same passphrase again: ").encode() != first:
            sys.exit("The two passphrases differ; nothing was written.")
        public = new_key(Path(args.new_key), first)
        print(f"Key written to {args.new_key}. Keep it offline.\nPublic key: {public}")
        return 0
    if not (args.key and args.version and args.files):
        parser.error("signing needs --key, --version and the files")
    out = Path(args.files[0]).absolute().parent
    public = sign(Path(args.key), getpass.getpass("Passphrase: ").encode(), args.version,
                  [Path(f) for f in args.files], out)
    print(f"SHA256SUMS and SHA256SUMS.sig written to {out}.\nSigned with public key: {public}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
