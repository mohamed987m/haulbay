"""HLS completion. Each case either produces a playable file
or a plain refusal with nothing left on disk:

- SAMPLE-AES / SAMPLE-AES-CTR / a DRM key format / a session key: refused
  before any part is fetched (K-H4, principle 8);
- an encrypted init section: decrypted with its key and explicit IV; one
  without an IV is refused;
- a variant with no AUDIO group gets no separate audio track;
- discontinuities with one init are allowed; a second, different init or a
  GAP is refused; I-frame and low-latency tags are ignored;
- a single-file byte-range fMP4 stream (made with ffmpeg) is sized exactly
  before the start and downloads to a playable file."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine  # noqa: E402

from app.context import App  # noqa: E402
from app.hls import audio, size as hls_size  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.hls.playlist import HlsError, MasterPlaylist, parse_playlist  # noqa: E402
from app.media import contents, tools  # noqa: E402
from fixtures.file_site import FileSite  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402

BASE = "https://cdn.example.invalid/v/index.m3u8"


def media(*lines, end=True):
    text = "\n".join(["#EXTM3U", "#EXT-X-TARGETDURATION:4", *lines]
                     + (["#EXT-X-ENDLIST"] if end else [])) + "\n"
    return parse_playlist(text, BASE)


SEGS = ["#EXTINF:4.0,", "s0.ts", "#EXTINF:4.0,", "s1.ts"]


def wait_for(cond, timeout=120.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class ProtectedTest(unittest.TestCase):
    def test_copy_protected_streams_are_refused(self):
        for key in ('#EXT-X-KEY:METHOD=SAMPLE-AES,URI="k"',
                    '#EXT-X-KEY:METHOD=SAMPLE-AES-CTR,URI="k"',
                    '#EXT-X-KEY:METHOD=AES-128,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"',
                    '#EXT-X-KEY:METHOD=FUTURE-AES,URI="k"'):
            with self.subTest(key=key[:40]):
                with self.assertRaises(HlsError) as e:
                    media(key, *SEGS)
                self.assertIn("copy-protected", str(e.exception))

    def test_a_protected_session_key_in_the_master_is_refused(self):
        text = ('#EXTM3U\n#EXT-X-SESSION-KEY:METHOD=SAMPLE-AES,URI="skd://x",'
                'KEYFORMAT="com.apple.streamingkeydelivery"\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=1000\nv.m3u8\n')
        with self.assertRaises(HlsError):
            parse_playlist(text, BASE)

    def test_a_lower_case_method_is_still_decrypted(self):
        # METHOD=aes-128 must not save the parts (or init) encrypted
        pl = media('#EXT-X-KEY:METHOD=aes-128,URI="k",IV=0x000102030405060708090a0b0c0d0e0f',
                   '#EXT-X-MAP:URI="init.mp4"', *SEGS)
        self.assertTrue(pl.encrypted())
        self.assertEqual(pl.init_key.method, "AES-128")

    def test_plain_aes_128_stays_supported(self):
        pl = media('#EXT-X-KEY:METHOD=AES-128,URI="k",KEYFORMAT="identity"', *SEGS)
        self.assertTrue(pl.encrypted())


class InitAndDiscontinuityTest(unittest.TestCase):
    def test_an_encrypted_init_needs_its_iv(self):
        with self.assertRaises(HlsError) as e:
            media('#EXT-X-KEY:METHOD=AES-128,URI="k"', '#EXT-X-MAP:URI="init.mp4"', *SEGS)
        self.assertIn("start section", str(e.exception))
        pl = media('#EXT-X-KEY:METHOD=AES-128,URI="k",IV=0x000102030405060708090a0b0c0d0e0f',
                   '#EXT-X-MAP:URI="init.mp4"', *SEGS)
        self.assertEqual(pl.init_key.method, "AES-128")
        self.assertEqual(len(pl.init_key.iv), 16)
        self.assertIsNone(media('#EXT-X-MAP:URI="init.mp4"', *SEGS).init_key)

    def test_discontinuities_with_one_init_are_allowed(self):
        pl = media('#EXT-X-MAP:URI="init.mp4"', *SEGS[:2], "#EXT-X-DISCONTINUITY",
                   '#EXT-X-MAP:URI="init.mp4"', *SEGS[2:])
        self.assertEqual(len(pl.segments), 2)
        ts = media(*SEGS[:2], "#EXT-X-DISCONTINUITY", *SEGS[2:])
        self.assertEqual(len(ts.segments), 2)

    def test_a_second_init_or_a_gap_is_refused(self):
        with self.assertRaises(HlsError) as e:
            media('#EXT-X-MAP:URI="a.mp4"', *SEGS[:2], "#EXT-X-DISCONTINUITY",
                  '#EXT-X-MAP:URI="b.mp4"', *SEGS[2:])
        self.assertIn("format part-way", str(e.exception))
        with self.assertRaises(HlsError) as e:
            media(*SEGS[:2], "#EXT-X-GAP", *SEGS[2:])
        self.assertIn("missing parts", str(e.exception))

    def test_iframe_and_low_latency_tags_are_ignored(self):
        text = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000,RESOLUTION=640x360\nv.m3u8\n"
                '#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=100,URI="iframes.m3u8"\n')
        master = parse_playlist(text, BASE)
        self.assertIsInstance(master, MasterPlaylist)
        self.assertEqual([v.uri.rsplit("/", 1)[-1] for v in master.variants], ["v.m3u8"])
        pl = media("#EXT-X-SERVER-CONTROL:CAN-BLOCK-RELOAD=YES", "#EXT-X-PART-INF:PART-TARGET=1.0",
                   '#EXT-X-PART:DURATION=1.0,URI="p0.mp4"', *SEGS)
        self.assertEqual(len(pl.segments), 2)


class MuxedAudioTest(unittest.TestCase):
    def test_a_variant_without_an_audio_group_gets_no_foreign_audio(self):
        text = ('#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="dub",NAME="Dub",DEFAULT=YES,URI="dub.m3u8"\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=1000\nmuxed.m3u8\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=2000,AUDIO="dub"\nsplit.m3u8\n')
        master = parse_playlist(text, BASE)
        muxed, split = master.variants
        self.assertIsNone(audio.choose_variant_audio(master.renditions, muxed)[0])
        self.assertEqual(audio.choose_variant_audio(master.renditions, split)[0].name, "Dub")


@unittest.skipUnless(tools.find_tool("ffmpeg"), "ffmpeg not found")
class EngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="hb-hls16-")
        cls.content = build_content(cls.work, seconds=8, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def engine(self):
        run = tempfile.mkdtemp(dir=self.work, prefix="run-")
        engine, _s = make_engine(self, run)
        return engine, run

    def job(self, url, capture, run):
        return App.__new__(App).create_job(
            stream_url=url, capture=capture, mode="full", start=None, end=None, exact=False,
            quality="", title="Fixture video", filename_base="Fixture video",
            out_dir=os.path.join(run, "out"), page_url="", is_master=url.endswith("master.m3u8"))

    def test_an_encrypted_init_section_is_decrypted(self):
        site = SignedHlsSite(self.content, aes="init").start()
        self.addCleanup(site.stop)
        engine, run = self.engine()
        h = site.capture_headers()
        job = self.job(site.master_url, Capture(headers=dict(h), user_agent=h["User-Agent"],
                                                origin_host="127.0.0.1"), run)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed")), job.state)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(contents.has_video(job.path))

    def test_a_protected_stream_fetches_no_part_and_leaves_nothing(self):
        site = FileSite().start()
        self.addCleanup(site.stop)
        site.put("p.m3u8", ("#EXTM3U\n#EXT-X-TARGETDURATION:4\n"
                            '#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://invented"\n'
                            "#EXTINF:4.0,\n/f/s0.ts\n#EXT-X-ENDLIST\n").encode())
        engine, run = self.engine()
        job = self.job(site.url("/f/p.m3u8"), Capture(headers={"Referer": "x"}, origin_host="127.0.0.1"),
                       run)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed", "needs_link"), 30))
        self.assertEqual(job.state, "failed")
        self.assertIn("copy-protected", job.error)
        self.assertFalse(any(r.path.endswith(".ts") for r in site.requests), "a part was fetched")
        out = os.path.join(run, "out")
        self.assertEqual([f for _r, _d, fs in os.walk(out) for f in fs], [])

    def test_a_byte_range_single_file_stream_is_exact_and_plays(self):
        src = os.path.join(self.work, "br")
        os.makedirs(src, exist_ok=True)
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=size=160x90:rate=25:duration=8", "-c:v", "libx264", "-preset",
                        "ultrafast", "-g", "50", "-hls_time", "2", "-hls_list_size", "0",
                        "-hls_segment_type", "fmp4", "-hls_flags", "single_file",
                        "-hls_segment_filename", os.path.join(src, "all.mp4"),
                        os.path.join(src, "index.m3u8")], check=True)
        site = FileSite().start()
        self.addCleanup(site.stop)
        for name in ("index.m3u8", "all.mp4"):
            with open(os.path.join(src, name), "rb") as f:
                site.put(name, f.read())
        pl = parse_playlist(site.content("index.m3u8").decode(), site.url("/f/index.m3u8"))
        self.assertTrue(all(s.byte_range for s in pl.segments), "ffmpeg wrote no byte ranges")
        engine, run = self.engine()
        job = self.job(site.url("/f/index.m3u8"), Capture(headers={"Referer": "x"},
                                                          origin_host="127.0.0.1"), run)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading" or job.state in ("done", "failed")))
        self.assertTrue(wait_for(lambda: job.size_estimate is not None, 30))
        parts = sum(s.byte_range[1] for s in pl.segments) + (pl.init_map[1][1] if pl.init_map[1] else 0)
        self.assertEqual(job.size_estimate, parts, "the size before the start is not exact")
        self.assertEqual(job.size_quality in (hls_size.MEASURED, hls_size.REAL), True)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed")), job.state)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(contents.has_video(job.path))


if __name__ == "__main__":
    unittest.main()
