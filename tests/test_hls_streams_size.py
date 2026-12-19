"""Amendment C2 (one entry per video: group_streams) and
(the old estimate_size is gone: a declared rate is never a size). Pure functions on fixture playlists."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.hls.playlist import parse_playlist  # noqa: E402
from app.hls.streams import group_streams  # noqa: E402

CDN = "https://cdn.example.invalid"


def master(video, sig="a"):
    return parse_playlist(f"""#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,URI="/{video}/hls_variant/a/index.m3u8?sig={sig}"
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=854x480,AUDIO="aud"
/{video}/hls_variant/480/index.m3u8?sig={sig}
#EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720,AUDIO="aud"
/{video}/hls_variant/720/index.m3u8?sig={sig}
""", f"{CDN}/{video}/hls_playlist/index.m3u8?sig={sig}")


def media(n=6, seg=4.0):
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4", "#EXT-X-MEDIA-SEQUENCE:3"]
    for i in range(n):
        lines += [f"#EXTINF:{seg},", f"s{i}.ts"]
    lines.append("#EXT-X-ENDLIST")
    return parse_playlist("\n".join(lines) + "\n", f"{CDN}/v/480/index.m3u8")


def murl(video, sig="a"):
    return f"{CDN}/{video}/hls_playlist/index.m3u8?sig={sig}"


def vurl(video, q="480", sig="a"):
    return f"{CDN}/{video}/hls_variant/{q}/index.m3u8?sig={sig}"


class GroupStreamsTest(unittest.TestCase):
    def test_master_and_its_variant_are_one_entry_and_the_master_wins(self):
        for order in ("variant first", "master first"):
            with self.subTest(order=order):
                items = [(vurl("v1"), media()), (murl("v1"), master("v1"))]
                if order == "master first":
                    items.reverse()
                groups = group_streams(items)
                self.assertEqual(len(groups), 1)
                self.assertEqual(groups[0].url, murl("v1"))
                self.assertTrue(groups[0].is_master)
                self.assertEqual(set(groups[0].members), {murl("v1"), vurl("v1")})

    def test_a_variant_alone_stays_as_it_is(self):
        groups = group_streams([(vurl("v1"), media())])
        self.assertEqual([(g.url, g.is_master) for g in groups], [(vurl("v1"), False)])

    def test_two_videos_in_one_tab_stay_two_entries(self):
        groups = group_streams([(murl("v1"), master("v1")), (vurl("v1"), media()),
                                (murl("v2"), master("v2")), (vurl("v2", "720"), media())])
        self.assertEqual([g.url for g in groups], [murl("v1"), murl("v2")])
        self.assertEqual(groups[1].members, [murl("v2"), vurl("v2", "720")])

    def test_the_same_video_seen_twice_is_one_entry_also_re_signed(self):
        groups = group_streams([(murl("v1", "a"), master("v1", "a")),
                                (murl("v1", "b"), master("v1", "b")),
                                (vurl("v1", sig="c"), media())])
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0].members), 3)

    def test_an_audio_playlist_goes_under_its_master_and_unreadable_ones_stay(self):
        audio = f"{CDN}/v1/hls_variant/a/index.m3u8?sig=z"
        other = f"{CDN}/elsewhere/x.m3u8"
        groups = group_streams([(murl("v1"), master("v1")), (audio, media()),
                                (other, None)])
        self.assertEqual([g.url for g in groups], [murl("v1"), other])
        self.assertIsNone(groups[1].playlist)


if __name__ == "__main__":
    unittest.main()
