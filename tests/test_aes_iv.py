"""An AES-128 key without an IV attribute uses the
media sequence number (EXT-X-MEDIA-SEQUENCE + segment position) as the IV,
not the list index. An explicit IV attribute keeps working."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.hls import aes
from app.hls import playlist as hls_playlist

KEY = bytes(range(16))


def encrypt(plain: bytes, iv: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    data = padder.update(plain) + padder.finalize()
    enc = Cipher(algorithms.AES(KEY), modes.CBC(iv)).encryptor()
    return enc.update(data) + enc.finalize()


def _dec(data, key, iv):
    d = aes.StreamDecryptor(key, iv)
    return d.update(data) + d.finish()


def playlist(sequence: int | None, iv_attr: str = "") -> hls_playlist.MediaPlaylist:
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:4"]
    if sequence is not None:
        lines.append(f"#EXT-X-MEDIA-SEQUENCE:{sequence}")
    lines.append(f'#EXT-X-KEY:METHOD=AES-128,URI="k.bin"{iv_attr}')
    for i in range(3):
        lines += ["#EXTINF:4.0,", f"s{i}.ts"]
    lines.append("#EXT-X-ENDLIST")
    return hls_playlist.parse_playlist("\n".join(lines) + "\n",
                                       "https://cdn.example.invalid/hls/media.m3u8")


class AesIvTest(unittest.TestCase):
    def test_media_sequence_is_parsed(self):
        self.assertEqual(playlist(7).media_sequence, 7)
        self.assertEqual(playlist(None).media_sequence, 0)

    def test_iv_is_media_sequence_plus_position(self):
        pl = playlist(7)
        for i in range(3):
            self.assertEqual(hls_playlist.segment_iv(pl, i), (7 + i).to_bytes(16, "big"))

    def test_segment_encrypted_with_sequence_iv_decrypts(self):
        pl = playlist(7)
        plain = b"segment-two-payload" * 5
        data = encrypt(plain, (7 + 2).to_bytes(16, "big"))
        self.assertEqual(_dec(data, KEY, hls_playlist.segment_iv(pl, 2)), plain)

    def test_explicit_iv_attribute_still_wins(self):
        iv = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
        pl = playlist(7, iv_attr=",IV=0x000102030405060708090a0b0c0d0e0f")
        self.assertEqual(hls_playlist.segment_iv(pl, 1), iv)
        plain = b"explicit-iv" * 4
        self.assertEqual(_dec(encrypt(plain, iv), KEY,
                              hls_playlist.segment_iv(pl, 1)), plain)

    def test_unencrypted_segment_has_no_iv(self):
        pl = hls_playlist.parse_playlist(
            "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\na.ts\n#EXT-X-ENDLIST\n",
            "https://cdn.example.invalid/m.m3u8")
        self.assertIsNone(hls_playlist.segment_iv(pl, 0))


if __name__ == "__main__":
    unittest.main()
