"""AES-128 (CBC) decryption of one downloaded segment."""

from __future__ import annotations

from .playlist import HlsError


class StreamDecryptor:
    """AES-128-CBC decryption fed chunk by chunk so
    a segment never has to be held in memory. The last block is held back
    until `finish()`, which strips the padding the same lenient way."""

    def __init__(self, key: bytes, iv: bytes | None):
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        if iv is None:
            raise HlsError("An encrypted segment is missing its IV.")
        self._dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
        self._tail = b""

    def update(self, chunk: bytes) -> bytes:
        out = self._tail + self._dec.update(chunk)
        self._tail = out[-16:]
        return out[:-16]

    def finish(self) -> bytes:
        out = self._tail + self._dec.finalize()
        self._tail = b""
        if out:
            pad = out[-1]
            if 1 <= pad <= 16:
                out = out[:-pad]
        return out
