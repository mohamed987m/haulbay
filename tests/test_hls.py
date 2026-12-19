import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.hls import playlist
from app.hls.playlist import HlsError

MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360,CODECS="avc1.4d401e"
360p.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2"
720p.m3u8
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aac",NAME="English",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aac",NAME="Spanish",URI="audio/es.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",URI="subs/en.m3u8"
"""

MEDIA = """#EXTM3U
#EXT-X-TARGETDURATION:10
#EXT-X-MEDIA-SEQUENCE:0
#EXT-X-PLAYLIST-TYPE:VOD
#EXT-X-KEY:METHOD=AES-128,URI="key.bin",IV=0x0123456789abcdef0123456789abcdef
#EXTINF:10.0,
seg0.ts
#EXTINF:10.0,
seg1.ts
#EXTINF:8.32,
seg2.png
#EXT-X-ENDLIST
"""

LIVE = """#EXTM3U
#EXT-X-TARGETDURATION:6
#EXTINF:6.0,
live.ts
"""

BYTERANGE = """#EXTM3U
#EXT-X-TARGETDURATION:5
#EXT-X-MAP:URI="init.mp4",BYTERANGE="600@0"
#EXTINF:5.0,
#EXT-X-BYTERANGE:4000@600
seg.mp4
#EXTINF:5.0,
#EXT-X-BYTERANGE:4000@4600
seg.mp4
#EXT-X-ENDLIST
"""

BASE = "https://cdn.test/videos/42/master.m3u8"


class TestMaster(unittest.TestCase):
    def setUp(self):
        self.pl = playlist.parse_playlist(MASTER, BASE)

    def test_variants(self):
        self.assertIsInstance(self.pl, playlist.MasterPlaylist)
        self.assertEqual(len(self.pl.variants), 2)
        self.assertEqual(self.pl.variants[0].uri, "https://cdn.test/videos/42/360p.m3u8")
        self.assertEqual(self.pl.variants[1].height, 720)
        self.assertEqual(self.pl.variants[1].bandwidth, 2400000)

    def test_renditions(self):
        audio = [r for r in self.pl.renditions if r.type == "AUDIO"]
        self.assertEqual(len(audio), 2)
        self.assertEqual(sum(1 for r in self.pl.renditions if r.type == "SUBTITLES"), 1)

    def test_non_playlist_rejected(self):
        with self.assertRaises(HlsError):
            playlist.parse_playlist("<html>not a playlist</html>", "https://x.t/index.html")


class TestMedia(unittest.TestCase):
    def setUp(self):
        self.pl = playlist.parse_playlist(MEDIA, "https://cdn.test/videos/42/v.m3u8")

    def test_duration_vod(self):
        self.assertIsInstance(self.pl, playlist.MediaPlaylist)
        self.assertTrue(self.pl.is_vod)
        self.assertAlmostEqual(self.pl.duration, 28.32)

    def test_misleading_extension(self):
        self.assertEqual(self.pl.segments[2].uri, "https://cdn.test/videos/42/seg2.png")

    def test_key_and_iv(self):
        self.assertTrue(self.pl.encrypted())
        self.assertEqual(self.pl.segments[0].key.method, "AES-128")
        self.assertEqual(self.pl.segments[0].key.iv,
                         bytes.fromhex("0123456789abcdef0123456789abcdef"))

    def test_breaks_are_counted_but_not_the_break_number(self):
        # EXT-X-DISCONTINUITY counted, -SEQUENCE is not one
        self.assertEqual(self.pl.discontinuities, 0)
        text = MEDIA.replace("#EXTINF:", "#EXT-X-DISCONTINUITY\n#EXTINF:", 2).replace(
            "#EXTM3U", "#EXTM3U\n#EXT-X-DISCONTINUITY-SEQUENCE:4", 1)
        pl = playlist.parse_playlist(text, "https://cdn.test/videos/42/v.m3u8")
        self.assertEqual((pl.discontinuities, len(pl.segments)), (2, 3))

    def test_time_mapping(self):
        self.assertEqual(self.pl.segment_starts, [0.0, 10.0, 20.0])
        self.assertEqual(self.pl.index_at(0), 0)
        self.assertEqual(self.pl.index_at(9.9), 0)
        self.assertEqual(self.pl.index_at(10.0), 1)
        self.assertEqual(self.pl.index_at(28.31), 2)
        self.assertEqual(self.pl.index_at(999), 2)


class TestLive(unittest.TestCase):
    def test_refused(self):
        with self.assertRaises(HlsError) as ctx:
            playlist.parse_playlist(LIVE, "https://cdn.test/live.m3u8")
        self.assertIn("live", str(ctx.exception).lower())


class TestByteRange(unittest.TestCase):
    def setUp(self):
        self.pl = playlist.parse_playlist(BYTERANGE, "https://cdn.test/videos/42/fmp4.m3u8")

    def test_a_range_before_its_duration_or_other_tags_is_kept(self):
        # the range applied only when the address
        # was the very next line
        text = ("#EXTM3U\n#EXT-X-VERSION:4\n#EXT-X-TARGETDURATION:5\n"
                "#EXT-X-BYTERANGE:1000@0\n#EXTINF:4,\nall.mp4\n"
                "#EXTINF:4,\n#EXT-X-BYTERANGE:1000\n"
                "#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00Z\nall.mp4\n"
                "#EXT-X-ENDLIST\n")
        pl = playlist.parse_playlist(text, "https://cdn.test/v/x.m3u8")
        self.assertEqual([s.byte_range for s in pl.segments], [(0, 1000), (1000, 1000)])
        self.assertEqual([s.duration for s in pl.segments], [4.0, 4.0])

    def test_map_and_ranges(self):
        self.assertTrue(self.pl.is_vod)
        self.assertEqual(self.pl.init_map, ("https://cdn.test/videos/42/init.mp4", (0, 600)))
        self.assertEqual(self.pl.segments[0].byte_range, (600, 4000))
        self.assertEqual(self.pl.segments[1].byte_range, (4600, 4000))
        self.assertAlmostEqual(self.pl.duration, 10.0)


if __name__ == "__main__":
    unittest.main()
