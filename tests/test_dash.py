"""Static DASH. The MPD is turned
into the playlists the HLS engine already downloads, so variant choice,
audio choice, sizes, download and assembly are the tested HLS ones.

- SegmentTemplate: $Number$ (with a width), $Time$, $RepresentationID$,
  $Bandwidth$, $$; a fixed duration or a SegmentTimeline with r and r=-1;
- SegmentList with media ranges; SegmentBase = one ranged file;
- BaseURL at every level; one Period only;
- refused plainly: dynamic (live), any ContentProtection, several Periods,
  a DOCTYPE (no entity tricks);
- a real ffmpeg DASH stream (template + timeline, video + audio) downloads."""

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
from app.dash import mpd  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.hls.playlist import MasterPlaylist, MediaPlaylist, parse_playlist  # noqa: E402
from app.media import contents, tools  # noqa: E402
from fixtures.file_site import FileSite  # noqa: E402

URL = "https://media.example.invalid/v/manifest.mpd"
NS = 'xmlns="urn:mpeg:dash:schema:mpd:2011"'


def doc(body, extra="", mtype="static", duration="PT8S"):
    return (f'<?xml version="1.0"?><MPD {NS} type="{mtype}" mediaPresentationDuration="{duration}"'
            f' {extra}>{body}</MPD>').encode()


VIDEO = ('<AdaptationSet contentType="video" mimeType="video/mp4">{inner}'
         '<Representation id="v1" bandwidth="800000" width="1280" height="720" frameRate="30"'
         ' codecs="avc1.64001f"/></AdaptationSet>')


def media_of(data, rep="v1", base=URL):
    return parse_playlist(mpd.to_hls(data, f"{base}#{mpd.REP}{rep}"), f"{base}#{mpd.REP}{rep}")


class TemplateTest(unittest.TestCase):
    def test_number_with_a_fixed_duration_and_a_width(self):
        inner = ('<SegmentTemplate timescale="1000" duration="2000" startNumber="1"'
                 ' initialization="init-$RepresentationID$.mp4"'
                 ' media="chunk-$RepresentationID$-$Number%05d$-$Bandwidth$.m4s"/>')
        pl = media_of(doc(f"<Period>{VIDEO.format(inner=inner)}</Period>"))
        self.assertIsInstance(pl, MediaPlaylist)
        self.assertEqual([s.uri.rsplit("/", 1)[-1] for s in pl.segments],
                         [f"chunk-v1-0000{n}-800000.m4s" for n in range(1, 5)])
        self.assertEqual(pl.init_map[0], "https://media.example.invalid/v/init-v1.mp4")
        self.assertAlmostEqual(pl.duration, 8.0)

    def test_a_timeline_with_repeats_and_r_minus_one(self):
        inner = ('<SegmentTemplate timescale="10" media="t-$Time$.m4s" initialization="i.mp4">'
                 '<SegmentTimeline><S t="0" d="20" r="1"/><S d="10"/><S d="15" r="-1"/>'
                 '</SegmentTimeline></SegmentTemplate>')
        pl = media_of(doc(f"<Period>{VIDEO.format(inner=inner)}</Period>", duration="PT8S"))
        self.assertEqual([s.uri.rsplit("-", 1)[-1] for s in pl.segments],
                         ["0.m4s", "20.m4s", "40.m4s", "50.m4s", "65.m4s"])
        self.assertAlmostEqual(pl.duration, 8.0)

    def test_a_dollar_sign_is_kept(self):
        inner = '<SegmentTemplate timescale="1" duration="4" media="a$$b-$Number$.m4s"/>'
        pl = media_of(doc(f"<Period>{VIDEO.format(inner=inner)}</Period>"))
        self.assertTrue(pl.segments[0].uri.endswith("a$b-1.m4s"))


class ListAndBaseTest(unittest.TestCase):
    def test_a_segment_list_with_media_ranges(self):
        inner = ('<SegmentList timescale="1" duration="4"><Initialization sourceURL="all.mp4"'
                 ' range="0-799"/><SegmentURL media="all.mp4" mediaRange="800-1799"/>'
                 '<SegmentURL media="all.mp4" mediaRange="1800-2299"/></SegmentList>')
        pl = media_of(doc(f"<Period>{VIDEO.format(inner=inner)}</Period>"))
        self.assertEqual([s.byte_range for s in pl.segments], [(800, 1000), (1800, 500)])
        self.assertEqual(pl.init_map[1], (0, 800))

    def test_segment_base_is_one_ranged_file(self):
        inner = '<BaseURL>whole.mp4</BaseURL><SegmentBase indexRange="800-999"/>'
        body = VIDEO.format(inner="").replace('codecs="avc1.64001f"/>',
                                              f'codecs="avc1.64001f">{inner}</Representation>')
        pl = media_of(doc(f"<Period>{body}</Period>"))
        self.assertEqual(len(pl.segments), 1)
        self.assertTrue(pl.segments[0].uri.endswith("/v/whole.mp4"))
        self.assertIsNone(pl.segments[0].byte_range)
        self.assertIsNone(pl.init_map)

    def test_base_url_at_every_level(self):
        inner = '<SegmentTemplate timescale="1" duration="4" media="$Number$.m4s"/>'
        body = (f'<BaseURL>https://cdn.example.invalid/root/</BaseURL><Period><BaseURL>p/</BaseURL>'
                + VIDEO.format(inner="<BaseURL>a/</BaseURL>" + inner) + "</Period>")
        pl = media_of(doc(body))
        self.assertEqual(pl.segments[0].uri, "https://cdn.example.invalid/root/p/a/1.m4s")


class MasterTest(unittest.TestCase):
    def test_video_qualities_and_audio_tracks(self):
        tmpl = '<SegmentTemplate timescale="1" duration="4" media="$RepresentationID$-$Number$.m4s"/>'
        body = ("<Period>"
                f'<AdaptationSet contentType="video">{tmpl}'
                '<Representation id="hi" bandwidth="2000000" width="1920" height="1080" frameRate="60/1"/>'
                '<Representation id="lo" bandwidth="500000" width="854" height="480" frameRate="30"/>'
                "</AdaptationSet>"
                f'<AdaptationSet contentType="audio" lang="en">{tmpl}'
                '<Representation id="aud" bandwidth="128000" codecs="mp4a.40.2"/></AdaptationSet>'
                "</Period>")
        master = parse_playlist(mpd.to_hls(doc(body), URL), URL)
        self.assertIsInstance(master, MasterPlaylist)
        self.assertEqual(sorted(v.height for v in master.variants), [480, 1080])
        self.assertTrue(all(v.audio_group for v in master.variants))
        audio = [r for r in master.renditions if r.type == "AUDIO"]
        self.assertEqual((len(audio), audio[0].language), (1, "en"))
        hi = next(v for v in master.variants if v.height == 1080)
        self.assertEqual(hi.frame_rate, "60.000")


class RefusalTest(unittest.TestCase):
    def test_live_protected_several_periods_and_doctype_are_refused(self):
        tmpl = '<SegmentTemplate timescale="1" duration="4" media="$Number$.m4s"/>'
        period = f"<Period>{VIDEO.format(inner=tmpl)}</Period>"
        cases = [(doc(period, mtype="dynamic"), "live"),
                 (doc(period.replace("<Representation", '<ContentProtection schemeIdUri="urn:x"/>'
                                     "<Representation")), "copy-protected"),
                 (doc(period + period), "several parts"),
                 (b'<?xml version="1.0"?><!DOCTYPE MPD [<!ENTITY a "b">]>' + doc(period)[21:],
                  "can't read")]
        for data, word in cases:
            with self.subTest(word=word):
                with self.assertRaises(mpd.DashError) as e:
                    mpd.to_hls(data, URL)
                self.assertIn(word, str(e.exception))

    def test_a_hostile_manifest_is_refused_quickly(self):
        """Huge counts, a zero timescale, odd numbers, an absurd
        length, a line break in an attribute."""
        tl = '<SegmentTemplate timescale="{ts}" media="$Time$.m4s"><SegmentTimeline>{s}</SegmentTimeline></SegmentTemplate>'
        bad = [tl.format(ts="1", s='<S d="1" r="999999999999"/>'),
               '<SegmentTemplate timescale="1000000" duration="1" media="$Number$.m4s"/>',
               tl.format(ts="0", s='<S d="1"/>'),
               tl.format(ts="x", s='<S d="1"/>'),
               tl.format(ts="1", s='<S d="seven"/>')]
        for inner in bad:
            with self.subTest(inner=inner[:50]):
                started = time.monotonic()
                with self.assertRaises(mpd.DashError):
                    media_of(doc(f"<Period>{VIDEO.format(inner=inner)}</Period>", duration="PT10H"))
                self.assertLess(time.monotonic() - started, 2.0)
        tmpl = '<SegmentTemplate timescale="1" duration="4" media="$Number$.m4s"/>'
        for duration in ("P99999999D", "PT1.2.3S"):
            with self.subTest(duration=duration):
                with self.assertRaises(mpd.DashError):
                    mpd.to_hls(doc(f"<Period>{VIDEO.format(inner=tmpl)}</Period>", duration=duration), URL)
        sneaky = doc(f"<Period>{VIDEO.format(inner=tmpl)}</Period>").replace(
            b'codecs="avc1.64001f"', b'codecs="avc1&#10;#EXT-X-ENDLIST&#10;x"')
        master = mpd.to_hls(sneaky, URL)
        self.assertFalse(any(line.startswith("#EXT-X-ENDLIST") for line in master.splitlines()),
                         "an attribute added a line")

    def test_r_minus_one_stops_at_the_next_entry(self):
        inner = ('<SegmentTemplate timescale="1" media="$Time$.m4s"><SegmentTimeline>'
                 '<S t="0" d="2" r="-1"/><S t="6" d="2" r="-1"/></SegmentTimeline></SegmentTemplate>')
        pl = media_of(doc(f"<Period>{VIDEO.format(inner=inner)}</Period>", duration="PT10S"))
        self.assertEqual([s.uri.rsplit("/", 1)[-1] for s in pl.segments],
                         ["0.m4s", "2.m4s", "4.m4s", "6.m4s", "8.m4s"])

    def test_two_representations_have_two_keys(self):
        from app.hls.keys import stable_url_key
        self.assertNotEqual(stable_url_key(f"{URL}#{mpd.REP}a1"), stable_url_key(f"{URL}#{mpd.REP}a2"))
        self.assertEqual(stable_url_key(f"{URL}#other"), stable_url_key(URL))

    def test_an_mpd_is_recognised_by_its_first_bytes(self):
        self.assertTrue(mpd.looks_like_mpd(b'<?xml version="1.0"?>\n<MPD xmlns="x">'))
        self.assertFalse(mpd.looks_like_mpd(b"#EXTM3U"))


@unittest.skipUnless(tools.find_tool("ffmpeg"), "ffmpeg not found")
class FfmpegDashTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="hb-dash-")
        src = os.path.join(cls.work, "src")
        os.makedirs(src)
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc=size=320x180:rate=25:duration=6",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                        "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "ultrafast",
                        "-g", "50", "-c:a", "aac", "-seg_duration", "2", "-use_template", "1",
                        "-use_timeline", "1", "-adaptation_sets", "id=0,streams=v id=1,streams=a",
                        "-f", "dash", "manifest.mpd"], check=True,
                       cwd=src)   # ffmpeg's DASH muxer finds the folder by "/" only: a Windows path put the parts in the working folder
        cls.site = FileSite().start()
        for name in os.listdir(src):
            with open(os.path.join(src, name), "rb") as f:
                cls.site.put(name, f.read())

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_a_dash_stream_downloads_with_its_audio(self):
        run = tempfile.mkdtemp(dir=self.work, prefix="run-")
        engine, _s = make_engine(self, run)
        job = App.__new__(App).create_job(
            stream_url=self.site.url("/f/manifest.mpd"),
            capture=Capture(headers={"Referer": "x"}, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="", title="Dash",
            filename_base="Dash", out_dir=os.path.join(run, "out"), page_url="", is_master=True)
        engine.submit(job)
        end = time.time() + 120
        while time.time() < end and job.state not in ("done", "failed"):
            time.sleep(0.05)
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(contents.stream_kinds(job.path), {"video", "audio"})


    def test_a_one_file_quality_is_not_held_to_the_part_cap(self):
        # an on-demand quality is ONE file; the 512 MB
        # cap for a stream part refused every long video of that kind
        from unittest import mock

        from app.hls import segments
        whole = os.path.join(self.work, "whole.mp4")
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi",
                        "-i", "testsrc=size=320x180:rate=25:duration=2", "-c:v", "libx264",
                        "-preset", "ultrafast", whole], check=True)
        with open(whole, "rb") as f:
            self.site.put("whole.mp4", f.read())
        body = VIDEO.format(inner="").replace(
            'codecs="avc1.64001f"/>',
            'codecs="avc1.64001f"><BaseURL>whole.mp4</BaseURL>'
            '<SegmentBase indexRange="0-0"/></Representation>')
        self.site.put("one.mpd", doc(f"<Period>{body}</Period>", duration="PT2S"))
        caps, real = [], segments.download_segment

        def spy(*a, **k):
            caps.append(k.get("max_bytes"))
            return real(*a, **k)
        run = tempfile.mkdtemp(dir=self.work, prefix="run-")
        engine, _s = make_engine(self, run)
        job = App.__new__(App).create_job(
            stream_url=self.site.url("/f/one.mpd"),
            capture=Capture(headers={"Referer": "x"}, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="", title="One",
            filename_base="One", out_dir=os.path.join(run, "out"), page_url="", is_master=True)
        with mock.patch.object(segments, "download_segment", side_effect=spy):
            engine.submit(job)
            end = time.time() + 120
            while time.time() < end and job.state not in ("done", "failed"):
                time.sleep(0.05)
        self.assertTrue(caps, job.error)
        self.assertGreater(caps[0] or 0, segments.MAX_SEGMENT_BYTES)

if __name__ == "__main__":
    unittest.main()
