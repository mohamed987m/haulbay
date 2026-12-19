"""`_stable_url_key` ignored only volatile QUERY parameters, so
rule b (stable URI) never matched a site that signs its URIs path-style
(`/videoplayback/itag/137/sig/<rot>/ip/<addr>/...`), the engine fell through to
the weaker rules and logged a warning on every single download.

The normalizer is now shared with the audio choice (it drops the same volatile
path pairs), and a later rule is an INFO line - a warning is only for the case
where nothing matched at all.
"""

import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.hls import playlist, variants

HOST = "https://cdn.example.test"


def signed(itag: str, n: int) -> str:
    """A path-style signed variant URI, like a real rotating site uses."""
    return (f"{HOST}/videoplayback/itag/{itag}/sig/sig{n}/lsig/lsig{n}/"
            f"ip/2001:db8::{n % 250}/expire/{99000 + n}/mime/video/mp4")


def master_with(variant_uris: list[str]) -> str:
    lines = ["#EXTM3U"]
    for i, uri in enumerate(variant_uris):
        height = 240 + 120 * i
        bw = 500000 * (i + 1)
        lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION=640x{height},"
                     'CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aud"')
        lines.append(uri)
    return "\n".join(lines) + "\n"


ATTRS = {"height": 360, "bandwidth": 1000000, "resolution": "640x360",
         "codecs": "avc1.4d401f,mp4a.40.2", "frame_rate": "",
         "video_range": "", "audio_group": "aud"}


class PathSignedVariantTest(unittest.TestCase):
    def test_a_re_signed_path_matches_by_rule_b(self):
        master = playlist.parse_playlist(master_with([signed("137", 1), signed("248", 1)]),
                                    HOST + "/master.m3u8")
        # nothing may be logged: rule b matched cleanly
        with self.assertNoLogs():
            variant, rule = variants.match_variant(master, signed("137", 999))
        self.assertEqual(rule, "uri-stable")
        self.assertIn("itag/137", variant.uri)

    def test_the_client_address_must_not_matter(self):
        master = playlist.parse_playlist(
            master_with([signed("137", 3)]), HOST + "/m.m3u8")
        other = signed("137", 3).replace("ip/2001:db8::3", "ip/2001:db8::99")
        variant, rule = variants.match_variant(master, other)
        self.assertEqual(rule, "uri-stable")

    def test_a_different_itag_is_not_the_same_variant(self):
        master = playlist.parse_playlist(
            master_with([signed("137", 1), signed("248", 1)]), HOST + "/m.m3u8")
        variant, rule = variants.match_variant(master, signed("248", 7))
        self.assertEqual(rule, "uri-stable")
        self.assertIn("itag/248", variant.uri)

    def test_later_rules_are_info_not_warning(self):
        master = playlist.parse_playlist(
            master_with([signed("137", 1), signed("248", 1)]), HOST + "/m.m3u8")
        with self.assertLogs("haulbay", level="INFO") as logs:
            variant, rule = variants.match_variant(
                master, f"{HOST}/videoplayback/itag/999/x.mp4", attrs=ATTRS)
        self.assertEqual(rule, "attributes")
        self.assertTrue(any("matched by attributes" in line for line in logs.output))
        self.assertFalse(any(l.levelno >= logging.WARNING for r in logs.records
                             for l in [r]))

    def test_nothing_matched_warns_with_counts_not_urls(self):
        master = playlist.parse_playlist(
            master_with([signed("137", 1), signed("248", 1)]), HOST + "/m.m3u8")
        with self.assertLogs("haulbay", level="WARNING") as logs:
            variant, rule = variants.match_variant(
                master, f"{HOST}/somewhere/else.m3u8")
        self.assertEqual(rule, "closest")
        line = logs.output[0]
        self.assertIn("2 variant", line)
        self.assertIn("137", line, "the itags are the useful diagnostic")
        self.assertIn("248", line)
        self.assertNotIn("sig", line, "the warning must not carry signed URLs")
        self.assertNotIn("sig1", line)

    def test_position_rule_is_info_too(self):
        master = playlist.parse_playlist(
            master_with([signed("137", 1), signed("248", 1), signed("271", 1)]),
            HOST + "/m.m3u8")
        with self.assertLogs("haulbay", level="INFO") as logs:
            variant, rule = variants.match_variant(
                master, "", index=2)
        self.assertEqual(rule, "position")
        self.assertIn("itag/271", variant.uri)
        self.assertTrue(any("matched by position" in l for l in logs.output))


MEDIA = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nseg0.ts\n#EXT-X-ENDLIST\n"


class _NoHeaders:
    def replay(self, url):
        return {}


class SizeEstimateLogTest(unittest.TestCase):
    """Windows production test 3: the window's size estimate asks for a
    quality by its address alone; a re-signed master it cannot find it in
    again is no problem of the download, so it is not a WARNING."""

    def _measure(self, wanted):
        """The window's size question for one quality, through the public
        measure(); the parts are not measured (Cancelled), so no network."""
        from unittest import mock
        from app.core import stream_size
        from app.hls.cancel import Cancelled
        master_url = HOST + "/m.m3u8"
        pages = {master_url: master_with([signed("137", 1), signed("248", 1)]),
                 wanted: MEDIA}
        asked = []

        def fetch(url, headers, cancel=None):
            asked.append(url)
            return pages[url]

        with mock.patch.object(stream_size.fetch, "fetch_playlist", fetch), \
                mock.patch.object(stream_size.TrackStore, "measure", side_effect=Cancelled()):
            stream_size.measure(master_url, _NoHeaders(), variant_uri=wanted)
        return asked

    def test_the_size_estimate_does_not_warn(self):
        wanted = f"{HOST}/somewhere/else.m3u8"
        with self.assertLogs("haulbay", level="INFO") as logs:
            asked = self._measure(wanted)
        self.assertIn(wanted, asked, "the quality's own address is measured")
        self.assertEqual([r.getMessage() for r in logs.records if r.levelno >= logging.WARNING],
                         [], "a size estimate's lookup logged a WARNING")
        self.assertTrue(any("size estimate" in r.getMessage() for r in logs.records))

    def test_a_download_lookup_still_warns(self):
        from app.core import resume
        master = playlist.parse_playlist(
            master_with([signed("137", 1), signed("248", 1)]), HOST + "/m.m3u8")
        with self.assertLogs("haulbay", level="WARNING"):
            _v, rule = resume.choose_variant(master, variant_uri=f"{HOST}/else.m3u8",
                                             attrs={"bandwidth": 7})
        self.assertEqual(rule, "closest")


if __name__ == "__main__":
    unittest.main()
