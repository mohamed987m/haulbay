""""is this the same video again?" - a pure identity
built from the page URL, the stream key and the probed duration."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import identity

PAGE = "https://Video.Example.invalid/watch?v=abc123"
STREAM = ("https://cdn.example.invalid/hls/itag/137/sig/SIGONE/expire/111/"
          "master.m3u8?token=TOKONE")
RESIGNED = ("https://cdn.example.invalid/hls/itag/137/sig/SIGTWO/expire/222/"
            "master.m3u8?token=TOKTWO")


class PageKeyTest(unittest.TestCase):
    def test_tracking_params_are_ignored(self):
        a = identity.page_key(PAGE)
        b = identity.page_key(PAGE + "&utm_source=x&utm_medium=y&si=q&t=42"
                              "&feature=share&fbclid=f&gclid=g&ref=r"
                              "&ref_src=s&igshid=i&start=5&time_continue=9")
        self.assertEqual(a, b)

    def test_different_video_param_differs(self):
        self.assertNotEqual(identity.page_key(PAGE),
                            identity.page_key(PAGE.replace("abc123", "zzz999")))

    def test_fragment_scheme_host_case_and_trailing_slash(self):
        self.assertEqual(identity.page_key("HTTPS://A.Example.invalid/p/?b=2&a=1#x"),
                         "https://a.example.invalid/p?a=1&b=2")

    def test_empty_or_non_http_is_empty(self):
        self.assertEqual(identity.page_key(""), "")
        self.assertEqual(identity.page_key(None), "")
        self.assertEqual(identity.page_key("ftp://example.invalid/x"), "")
        self.assertEqual(identity.page_key("about:blank"), "")


class SameVideoTest(unittest.TestCase):
    def test_same_page_and_duration_match(self):
        # a match needs the same fingerprint on both sides
        a = identity.identity_of(PAGE, STREAM, 600.0, variant=None, content="120:30=1000,60=2000")
        b = identity.identity_of(PAGE + "&utm_source=x#t", "", 601.5, variant=None,
                                 content="120:30=1000,60=2000")
        self.assertTrue(identity.same_video(a, b))

    def test_resigned_stream_key_matches_without_page(self):
        a = identity.identity_of("", STREAM, 600.0, variant=None, content="120:30=1000,60=2000")
        b = identity.identity_of("", RESIGNED, 600.4, variant=None, content="120:30=1000,60=2000")
        self.assertTrue(identity.same_video(a, b))

    def test_different_duration_does_not_match(self):
        a = identity.identity_of(PAGE, STREAM, 600.0, variant=None)
        b = identity.identity_of(PAGE, STREAM, 660.0, variant=None)
        self.assertFalse(identity.same_video(a, b))

    def test_missing_duration_or_hashes_never_match(self):
        a = identity.identity_of(PAGE, STREAM, None, variant=None)
        self.assertFalse(identity.same_video(a, a))
        empty = identity.identity_of("", "", 600.0, variant=None)
        self.assertIsNone(empty.page_hash)
        self.assertFalse(identity.same_video(empty, empty))

    def test_different_videos_on_the_same_site_differ(self):
        a = identity.identity_of(PAGE, STREAM, 600.0, variant=None)
        b = identity.identity_of(PAGE.replace("abc123", "zzz999"),
                                 STREAM.replace("137", "248"), 600.0, variant=None)
        self.assertFalse(identity.same_video(a, b))

    def test_stored_values_contain_no_url_text(self):
        ident = identity.identity_of(PAGE, STREAM, 600.0, variant=None)
        for value in (ident.page_hash, ident.stream_hash):
            self.assertRegex(value, r"^[0-9a-f]{64}$")
        text = repr((ident.page_hash, ident.stream_hash, ident.duration))
        for fragment in ("example", "abc123", "SIGONE", "TOKONE", "watch"):
            self.assertNotIn(fragment, text)

    def test_identity_is_immutable(self):
        ident = identity.identity_of(PAGE, STREAM, 600.0, variant=None)
        with self.assertRaises(Exception):
            ident.duration = 1.0



class FingerprintTest(unittest.TestCase):
    """On a single-page site every video has the same page
    address. A different stream key, or a different content fingerprint
    (the bytes of the parts the Download window measures), is another
    video; the same fingerprint is the same video even when re-signed."""

    SPA = "https://video.example.invalid/watch"
    EP11 = "https://cdn.example.invalid/hls/ep-11/master.m3u8"
    EP12 = "https://cdn.example.invalid/hls/ep-12/master.m3u8"

    def test_the_same_page_with_another_stream_is_another_video(self):
        a = identity.identity_of(self.SPA, self.EP11, 1430.0, variant=None)
        b = identity.identity_of(self.SPA, self.EP12, 1431.0, variant=None)
        self.assertFalse(identity.same_video(a, b))

    def test_streams_told_apart_only_by_id_differ_by_their_fingerprint(self):
        one = "https://cdn.example.invalid/hls/master.m3u8?id=11"
        two = "https://cdn.example.invalid/hls/master.m3u8?id=12"
        a = identity.identity_of(self.SPA, one, 1430.0, variant=None, content="286:71=1000,143=2000")
        b = identity.identity_of(self.SPA, two, 1430.0, variant=None, content="286:71=1500,143=2500")
        self.assertEqual(a.stream_hash, b.stream_hash)     # the key cannot tell them apart
        self.assertFalse(identity.same_video(a, b))

    def test_a_resigned_stream_with_the_same_fingerprint_is_the_same_video(self):
        a = identity.identity_of(self.SPA, self.EP11 + "?visit=1", 1430.0, variant=None,
                                 content="286:71=1000,143=2000")
        b = identity.identity_of(self.SPA, self.EP11 + "?visit=2", 1430.3, variant=None,
                                 content="286:71=1000,143=2000")
        self.assertNotEqual(a.stream_hash, b.stream_hash)
        self.assertTrue(identity.same_video(a, b))

    def test_without_a_fingerprint_on_both_sides_it_is_never_the_same_video(self):
        # a row before v8, or a window
        # submitted while measuring, is a fresh download, never a false match
        a = identity.identity_of(self.SPA, self.EP11, 1430.0, variant=None,
                                 content="286:71=1000,143=2000")
        b = identity.identity_of(self.SPA, self.EP11, 1430.0, variant=None)
        self.assertFalse(identity.same_video(a, b))
        self.assertFalse(identity.same_video(b, b))

    def test_a_pre_v8_row_and_an_id_only_difference_is_not_the_same_video(self):
        old = identity.identity_of(self.SPA, "https://cdn.example.invalid/m.m3u8?id=11",
                                   1430.0, variant=None)
        new = identity.identity_of(self.SPA, "https://cdn.example.invalid/m.m3u8?id=12",
                                   1430.5, variant=None, content="286:71=1500,143=2500")
        self.assertEqual(old.stream_hash, new.stream_hash)
        self.assertFalse(identity.same_video(old, new))


    def test_an_equal_fingerprint_still_needs_the_same_page_or_stream(self):
        # review: equal bytes alone never make two unrelated videos one
        a = identity.identity_of(self.SPA, self.EP11, 1430.0, variant=None,
                                 content="286:71=1000,143=2000")
        b = identity.identity_of("https://other.example.invalid/w", self.EP12, 1430.0,
                                 variant=None, content="286:71=1000,143=2000")
        self.assertFalse(identity.same_video(a, b))

    def test_a_stream_too_short_for_two_places_has_no_fingerprint(self):
        from types import SimpleNamespace
        one = SimpleNamespace(count=1, positions=[0], samples=[500])
        self.assertIsNone(identity.content_of({"v": one}))

    def test_the_fingerprint_is_the_measured_parts_at_the_fixed_places(self):
        from types import SimpleNamespace
        from app.hls import size as hls_size
        places = hls_size.measure_positions(40)          # [10, 20]
        both = SimpleNamespace(count=40, positions=[0, places[1], places[0]],
                               samples=[9, 222, 111])
        self.assertEqual(identity.content_of({"v": both}), f"40:{places[0]}=111,{places[1]}=222")
        half = SimpleNamespace(count=40, positions=[places[0]], samples=[111])
        self.assertIsNone(identity.content_of({"v": half}))
        self.assertIsNone(identity.content_of(None))
        self.assertIsNone(identity.content_of({}))


class SameTitleTest(unittest.TestCase):
    """Two known page titles that differ are
    two videos; an unknown title never decides."""

    def test_titles(self):
        self.assertFalse(identity.same_title("Episode 11", "Episode 12"))
        self.assertTrue(identity.same_title("Episode 11", "  episode   11 "))
        self.assertTrue(identity.same_title("", "Episode 12"))
        self.assertTrue(identity.same_title(None, "Episode 12"))
        # review: "video" is the app's stand-in for a page without a title
        self.assertTrue(identity.same_title("video", "Episode 12"))


if __name__ == "__main__":
    unittest.main()
