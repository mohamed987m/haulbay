"""The SignedHlsSite fixture proves itself before any app test
relies on it (fresh signatures, expiry on a fake clock, two origins, a 302 hop,
206 ranges, AES with implicit and explicit IV, the request log)."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import requests  # noqa: E402

from app.media import tools  # noqa: E402
from fixtures.signed_hls import (COOKIE, EXPLICIT_IV, KEY, SignedHlsSite,  # noqa: E402
                                 build_content)

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None


def decrypt(data: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    dec = Cipher(algorithms.AES(KEY), modes.CBC(iv)).decryptor()
    padded = dec.update(data) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(padded) + unpadder.finalize()


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SignedHlsSiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-signed-site-")
        cls.content = build_content(cls.work)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def site(self, **kw) -> SignedHlsSite:
        s = SignedHlsSite(self.content, **kw).start()
        self.addCleanup(s.stop)
        return s

    def get(self, url, cookie=True, referer=True, **kw):
        headers = {}
        if cookie:
            headers["Cookie"] = COOKIE
        if referer:
            headers["Referer"] = "https://video.example.invalid/watch?v=fixture"
        return requests.get(url, headers=headers, timeout=10, **kw)

    def media_urls(self, site, text):
        base = site.master_url
        from urllib.parse import urljoin

        lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
        return [urljoin(base, ln) for ln in lines]

    def test_master_needs_the_session_cookie(self):
        site = self.site()
        self.assertEqual(self.get(site.master_url, cookie=False).status_code, 403)
        r = self.get(site.master_url)
        self.assertEqual(r.status_code, 200)
        self.assertIn("mpegurl", r.headers["Content-Type"])
        self.assertIn('NAME="English original"', r.text)
        self.assertIn("DEFAULT=YES", r.text)

    def test_every_master_fetch_mints_fresh_signatures(self):
        site = self.site()
        first = self.media_urls(site, self.get(site.master_url).text)
        second = self.media_urls(site, self.get(site.master_url).text)
        self.assertEqual(len(first), 2)
        self.assertNotEqual(first, second)
        self.assertTrue(first[0].startswith(site.playlist_origin))   # relative
        self.assertTrue(first[1].startswith(site.cdn_origin))        # absolute

    def test_old_signature_answers_403_after_the_ttl(self):
        site = self.site(ttl=30)
        variant = self.media_urls(site, self.get(site.master_url).text)[0]
        self.assertEqual(self.get(variant).status_code, 200)
        site.clock.advance(31)
        self.assertEqual(self.get(variant).status_code, 403)
        fresh = self.media_urls(site, self.get(site.master_url).text)[0]
        self.assertEqual(self.get(fresh).status_code, 200)

    def test_expiry_modes(self):
        for mode, status in (("html", 200), ("json401", 401)):
            with self.subTest(mode=mode):
                site = self.site(ttl=5, expiry=mode)
                variant = self.media_urls(site, self.get(site.master_url).text)[0]
                site.clock.advance(6)
                r = self.get(variant)
                self.assertEqual(r.status_code, status)
                self.assertNotIn("mpegurl", r.headers["Content-Type"])

    def test_media_playlist_shape_and_origins(self):
        site = self.site()
        variant = self.media_urls(site, self.get(site.master_url).text)[0]
        text = self.get(variant).text
        self.assertIn("#EXT-X-MEDIA-SEQUENCE:7", text)
        self.assertIn("#EXT-X-MAP:URI=", text)
        segs = [ln for ln in text.splitlines() if ln.startswith("http")]
        self.assertTrue(segs and all(s.startswith(site.cdn_origin) for s in segs))
        # the CDN wants a Referer, never a cookie; the playlist host is refused
        self.assertEqual(self.get(segs[0], cookie=False).status_code, 200)
        self.assertEqual(self.get(segs[0], referer=False).status_code, 403)
        on_playlist_host = segs[0].replace(site.cdn_origin, site.playlist_origin)
        self.assertEqual(self.get(on_playlist_host).status_code, 403)

    def test_one_302_hop_to_a_path_signed_audio_playlist(self):
        site = self.site()
        r = self.get(site.playlist_origin + "/hop/a/en", allow_redirects=False)
        self.assertEqual(r.status_code, 302)
        target = r.headers["Location"]
        self.assertRegex(target, r"/a/en/sig/[0-9a-f]+/expire/\d+/index\.m3u8$")
        followed = self.get(site.playlist_origin + "/hop/a/en", cookie=False)
        self.assertEqual(followed.status_code, 200)
        self.assertIn("#EXTINF", followed.text)

    def test_byte_range_answers_206(self):
        site = self.site()
        variant = self.media_urls(site, self.get(site.master_url).text)[0]
        seg = [ln for ln in self.get(variant).text.splitlines()
               if ln.startswith("http")][0]
        r = requests.get(seg, headers={"Referer": "x", "Range": "bytes=0-99"},
                         timeout=10)
        self.assertEqual(r.status_code, 206)
        self.assertEqual(len(r.content), 100)

    def test_request_log_records_origin_cookie_referer_and_age(self):
        site = self.site()
        self.get(site.master_url)
        site.clock.advance(3)
        variant = self.media_urls(site, self.get(site.master_url).text)[1]
        self.get(variant, cookie=False)
        cdn = [r for r in site.requests if r.origin == "cdn"]
        self.assertTrue(cdn)
        self.assertFalse(cdn[-1].has_cookie)
        self.assertTrue(cdn[-1].has_referer)
        self.assertEqual(cdn[-1].age, 0.0)
        self.assertTrue(any(r.has_cookie for r in site.requests if r.origin == "playlist"))

    def test_aes_implicit_and_explicit_iv(self):
        for mode in ("implicit", "explicit"):
            with self.subTest(aes=mode):
                site = self.site(aes=mode)
                variant = self.media_urls(site, self.get(site.master_url).text)[0]
                text = self.get(variant).text
                self.assertIn("#EXT-X-KEY:METHOD=AES-128", text)
                self.assertEqual("IV=0x" in text, mode == "explicit")
                segs = [ln for ln in text.splitlines()
                        if ln.startswith("http") and "/init-" not in ln]
                site_name = segs[1].split("?")[0].rsplit("/", 1)[1]
                with open(os.path.join(self.content, site_name), "rb") as f:
                    raw_name = f.read()
                enc = self.get(segs[1], cookie=False).content
                iv = EXPLICIT_IV if mode == "explicit" else (7 + 1).to_bytes(16, "big")
                self.assertNotEqual(enc, raw_name)
                self.assertEqual(decrypt(enc, iv), raw_name)
                key_line = [ln for ln in text.splitlines() if "EXT-X-KEY" in ln][0]
                key_uri = key_line.split('URI="')[1].split('"')[0]
                self.assertEqual(self.get(key_uri, cookie=False).status_code, 403)
                self.assertEqual(self.get(key_uri).content, KEY)


if __name__ == "__main__":
    unittest.main()
