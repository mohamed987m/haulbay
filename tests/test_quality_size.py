"""The size before a download belongs to the
CHOSEN quality, and qualities are named as players name them.

1. Two qualities whose URIs differ only in a parameter the stable key drops
   (`id=`, `key=`, a signature) must get two answers: the size cache never
   hands one quality the other's size, and `stream_size.measure` measures
   the variant the dialog chose, not the first one of a re-fetched master.
2. Labels: the nearest standard tier of the frame (a 1280x702 frame is
   720p) plus the frame rate when the list has more than one rate above
   30 (Shaka's rule)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import stream_size  # noqa: E402
from app.core import resume as core_resume  # noqa: E402
from app.hls import fetch, segments, variants  # noqa: E402
from app.hls.playlist import parse_playlist  # noqa: E402

CDN = "https://cdn.example.invalid"
MASTER = f"{CDN}/v/master.m3u8"
PART_BYTES = {"hi": 900_000, "lo": 100_000}


def master_text(sig):
    return ("#EXTM3U\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=3840x2108,FRAME-RATE=60.000\n"
            f"{CDN}/v/index.m3u8?id=hi&sig={sig}\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=600000,RESOLUTION=1280x702,FRAME-RATE=48.000\n"
            f"{CDN}/v/index.m3u8?id=lo&sig={sig}\n")


def media_text(q):
    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4"]
    for i in range(6):
        lines += ["#EXTINF:4.0,", f"{CDN}/v/{q}/s{i}.ts"]
    return "\n".join(lines + ["#EXT-X-ENDLIST", ""])


class FakeCapture:
    def replay(self, url):
        return {}


class FakeSite:
    """A master re-signed on every fetch; parts sized by quality."""

    def __init__(self):
        self.fetches = 0

    def playlist(self, url, headers, cancel=None, **kw):
        if url == MASTER:
            self.fetches += 1
            return master_text(f"s{self.fetches}")
        return media_text("hi" if "id=hi" in url else "lo")

    def download_segment(self, url, headers, out_path, **kw):
        # parts are measured whole (the download's function)
        n = PART_BYTES["hi" if "/hi/" in url else "lo"]
        with open(out_path, "wb") as f:
            f.write(b"\x47" * n)
        return n


class SizeFollowsQualityTest(unittest.TestCase):
    def setUp(self):
        self.site = FakeSite()
        patches = [mock.patch.object(fetch, "fetch_playlist", self.site.playlist),
                   mock.patch.object(segments, "download_segment", self.site.download_segment)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        # the dialog's probe saw this master (signature s0)
        self.first = parse_playlist(master_text("s0"), MASTER)

    def test_measure_takes_the_chosen_variant_of_a_re_signed_master(self):
        low = self.first.variants[1].uri
        answer = stream_size.measure(MASTER, FakeCapture(), variant_uri=low)
        self.assertIsNotNone(answer)
        self.assertEqual(answer.total, 6 * PART_BYTES["lo"])

    def test_the_answer_names_its_quality_and_is_within_two_percent(self):
        # the answer names its quality; 2 measured parts give an
        # error bar (SAMPLED, "~"), never MEASURED before more parts are known
        answer = stream_size.measure(MASTER, FakeCapture())
        self.assertEqual((answer.label, answer.quality), ("2160p60", 2))
        self.assertEqual(answer.total, 6 * PART_BYTES["hi"])
        # the dialog's quality on a re-signed master cannot be named from the
        # new master: no label rather than a wrong one (the dialog shows its own)
        low = stream_size.measure(MASTER, FakeCapture(), variant_uri=self.first.variants[1].uri)
        self.assertEqual(low.label, "")

    def test_the_popup_reply_carries_the_quality_label(self):
        from types import SimpleNamespace
        from app.context import App
        answer = stream_size.StreamSize(total=1234, quality=3, label="1080p60")
        fake = SimpleNamespace(
            sizes=SimpleNamespace(request=lambda url, cap, done, **kw: done(answer)),
            _capture_from=lambda capture, url: FakeCapture())
        replies = []
        App.handle_size_request(fake, {"streams": [{"streamId": "s1", "playlistUrl": MASTER}]},
                                replies.append)
        self.assertEqual(replies[0]["sizes"],
                         [{"streamId": "s1", "total": 1234, "quality": 3, "label": "1080p60"}])

    def test_two_qualities_never_share_a_cached_size(self):
        calls = []

        def measure(url, capture, variant_uri="", audio_uri=""):
            calls.append(variant_uri)
            return stream_size.StreamSize(total=len(calls), quality=2)

        service = stream_size.SizeService(measure_fn=measure)
        got = []
        done = __import__("threading").Event()

        def deliver(answer):
            got.append(answer.total)
            if len(got) == 2:
                done.set()

        for v in self.first.variants:
            service.request(MASTER, FakeCapture(), deliver, variant_uri=v.uri)
        self.assertTrue(done.wait(5))
        self.assertEqual(len(calls), 2, "the second quality got the first one's size")
        self.assertEqual(sorted(got), [1, 2])


def variant(res, fps=None, bw=500_000):
    text = (f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION={res}"
            + (f",FRAME-RATE={fps}" if fps else "") + f"\n{CDN}/v.m3u8\n")
    return parse_playlist(text, MASTER).variants[0]


class PlayerLabelTest(unittest.TestCase):
    def test_frames_that_are_not_16_9_get_the_standard_tier(self):
        for res, want in [("3840x2108", "2160p"), ("2560x1406", "1440p"),
                          ("1920x1054", "1080p"), ("1280x702", "720p"),
                          ("854x468", "480p"), ("1920x1080", "1080p"),
                          ("1440x1080", "1080p"), ("1080x1920", "1080p"),
                          ("640x360", "360p"), ("800x600", "600p")]:
            with self.subTest(res=res):
                self.assertEqual(variants.quality_label(variant(res), many_rates=False), want)

    def test_the_frame_rate_tells_60_and_48_apart(self):
        ladder = [variant("1280x702", "60.000"), variant("1280x702", "48.000"),
                  variant("854x468", "29.970")]
        self.assertEqual(variants.ladder_labels(ladder), ["720p60", "720p48", "480p"])

    def test_one_rate_for_the_whole_list_adds_no_suffix(self):
        ladder = [variant("1920x1080", "59.940"), variant("1280x720", "59.940")]
        self.assertEqual(variants.ladder_labels(ladder), ["1080p", "720p"])

    def test_no_resolution_falls_back_to_the_bandwidth(self):
        text = f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000\n{CDN}/v.m3u8\n"
        v = parse_playlist(text, MASTER).variants[0]
        self.assertEqual(variants.quality_label(v), "900k")

    def test_the_dialog_lists_player_labels(self):
        from app.hls import probe
        site = FakeSite()
        with mock.patch.object(fetch, "fetch_playlist", site.playlist):
            result = probe.probe(MASTER, FakeCapture())
        self.assertTrue(result.ok, result.error)
        self.assertEqual([q.label for q in result.qualities], ["2160p60", "720p48"])

    def test_a_typed_old_height_label_still_finds_its_variant(self):
        master = parse_playlist(master_text("s0"), MASTER)
        v, rule = core_resume.choose_variant(master, quality="702p")
        self.assertEqual((v.uri, rule), (master.variants[1].uri, "label"))


if __name__ == "__main__":
    unittest.main()
