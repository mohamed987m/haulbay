"""Subtitles as a .vtt next to the video.

- the Download window lists the stream's subtitle tracks (the stream's
  default one chosen, "None" possible) instead of "not included";
- the chosen track's WebVTT parts are joined into one file named after the
  video (`<name>.<language>.vtt`), the times moved to the saved file's own
  start (a range starts at 0), cues repeated across parts kept once;
- a subtitle that cannot be read never fails the video.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402
from app.context import App  # noqa: E402
from app.hls import playlist, subtitles  # noqa: E402
from app.media import assemble, tools  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from test_pipeline import (HAVE_FFMPEG, fresh_capture, make_site,  # noqa: E402
                           start_server, wait_for)

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


PART0 = """WEBVTT
X-TIMESTAMP-MAP=MPEGTS:900000,LOCAL:00:00:00.000

1
00:00:01.000 --> 00:00:02.500
Hello

2
00:00:05.000 --> 00:00:06.000 align:start
Over the edge
"""
PART1 = """WEBVTT
X-TIMESTAMP-MAP=MPEGTS:900000,LOCAL:00:00:00.000

00:00:05.000 --> 00:00:06.000 align:start
Over the edge

00:00:08.000 --> 00:00:09.250
Bye
"""
MASTER = """#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",DEFAULT=YES,AUTOSELECT=YES,URI="subs_en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Deutsch",LANGUAGE="de",URI="subs_de.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=320x240,SUBTITLES="subs"
out.m3u8
"""
SUBS = """#EXTM3U
#EXT-X-TARGETDURATION:6
#EXT-X-PLAYLIST-TYPE:VOD
#EXTINF:6.0,
{lang}0.vtt
#EXTINF:6.0,
{lang}1.vtt
#EXT-X-ENDLIST
"""


# subtitle FILES a page loads (not in the stream's playlist)
PAGE_SRT = """1
00:00:01,000 --> 00:00:02,500
Hello

2
00:00:08,000 --> 00:00:09,250
Bye
"""
PAGE_VTT = """WEBVTT

00:00:01.000 --> 00:00:02.500
Hello

00:00:05.000 --> 00:00:06.000
Over the edge
"""


def add_page_files(site: str) -> None:
    page = Path(site, "page")
    page.mkdir(exist_ok=True)
    (page / "ep-en.srt").write_text(PAGE_SRT)
    (page / "ep-en.vtt").write_text(PAGE_VTT)
    (page / "ep-ar.srt").write_bytes(PAGE_SRT.replace("Hello", "\u0645\u0631\u062d\u0628\u0627")
                                     .encode("cp1256"))
    (page / "notsubs.vtt").write_text("<!DOCTYPE html><html><body>Sign in</body></html>")


def add_subtitles(site: str) -> None:
    add_page_files(site)
    Path(site, "master.m3u8").write_text(MASTER)
    for lang in ("en", "de"):
        Path(site, f"subs_{lang}.m3u8").write_text(SUBS.format(lang=lang))
        Path(site, f"{lang}0.vtt").write_text(PART0)
        Path(site, f"{lang}1.vtt").write_text(PART1)


def box(kind: bytes, body: bytes) -> bytes:
    """One MP4 box: 32-bit size, type, body."""
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def text_movie(stsd: bytes) -> bytes:
    """moov/trak/mdia/minf/stbl around the given sample description box."""
    return box(b"moov", box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", stsd)))))


class MergeTest(unittest.TestCase):
    def test_parts_join_into_one_file_with_each_cue_once(self):
        text = subtitles.merge_vtt([PART0, PART1])
        self.assertTrue(text.startswith("WEBVTT\n\n"))
        self.assertEqual(text.count("WEBVTT"), 1)
        self.assertNotIn("X-TIMESTAMP-MAP", text)
        self.assertEqual(text.count("Over the edge"), 1)
        self.assertIn("00:00:01.000 --> 00:00:02.500\nHello", text)
        self.assertIn("00:00:05.000 --> 00:00:06.000 align:start\nOver the edge", text)

    def test_a_range_starts_at_zero_and_ends_with_the_file(self):
        text = subtitles.merge_vtt([PART0, PART1], start=4.0, end=8.5)
        self.assertNotIn("Hello", text)            # before the saved part
        self.assertIn("00:00:01.000 --> 00:00:02.000 align:start\nOver the edge", text)
        self.assertIn("00:00:04.000 --> 00:00:05.250\nBye", text)

    def test_a_cancel_stops_between_parts(self):
        # review: a long track kept Cancel waiting for every part
        from app.hls.cancel import CancelToken, Cancelled
        from app.hls.capture import Capture
        token = CancelToken()
        got = []

        class Answer:
            content = PART0.encode()

            def raise_for_status(self):
                pass

        def get(url, **kw):
            got.append(url)
            token.cancel()
            return Answer()

        media = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n" + "".join(
            f"#EXTINF:6.0,\np{i}.vtt\n" for i in range(50)) + "#EXT-X-ENDLIST\n"
        out = os.path.join(tempfile.mkdtemp(prefix="sg-subs-cancel-"), "x.vtt")
        self.addCleanup(lambda: shutil.rmtree(os.path.dirname(out), ignore_errors=True))
        from unittest import mock
        with mock.patch.object(subtitles.fetch, "fetch_playlist", return_value=media):
            with self.assertRaises(Cancelled):
                subtitles.save_vtt("https://cdn.example.invalid/s.m3u8", Capture(), out,
                                   cancel=token, get=get)
        self.assertEqual(len(got), 1)

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
    def test_a_track_ffmpeg_cannot_add_leaves_the_video_untouched(self):
        work = tempfile.mkdtemp(prefix="sg-subs-bad-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        video = os.path.join(work, "v.mp4")
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=red:s=160x120:r=25:d=2", "-c:v", "libx264", "-preset",
                        "ultrafast", video], check=True)
        with self.assertRaises(tools.MediaToolsError):
            assemble.add_subtitles(video, os.path.join(work, "gone.vtt"), "eng")
        self.assertEqual(sorted(os.listdir(work)), ["v.mp4"])

    @unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
    def test_a_failed_forced_mark_keeps_the_video_with_its_subtitles(self):
        # review: the mark is extra; any error in it must not undo a finished save
        from unittest import mock
        work = tempfile.mkdtemp(prefix="sg-subs-mark-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        video, vtt = os.path.join(work, "v.mp4"), os.path.join(work, "s.vtt")
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=red:s=160x120:r=25:d=2", "-c:v", "libx264", "-preset",
                        "ultrafast", video], check=True)
        Path(vtt).write_text("WEBVTT\n\n00:00:00.500 --> 00:00:01.500\nHello\n")
        with mock.patch.object(assemble, "force_text_tracks", side_effect=RecursionError):
            out = assemble.add_subtitles(video, vtt, "eng")
        self.assertEqual(sorted(os.listdir(work)), ["s.vtt", "v.subs.mp4"])
        self.assertEqual(out, os.path.join(work, "v.subs.mp4"))

    def test_a_short_tx3g_box_is_left_alone(self):
        # review: a box too short for its flags must not have the next box's bytes written
        stsd = box(b"stsd", bytes(8) + box(b"tx3g", bytes(4)) + box(b"free", b"\xab" * 8))
        self.assert_untouched(text_movie(stsd))

    def test_an_mp4_without_a_text_track_is_left_alone(self):
        self.assert_untouched(text_movie(box(b"stsd", bytes(8) + box(b"avc1", bytes(16)))))

    def test_box_sizes_that_do_not_add_up_leave_the_file_alone(self):
        # a good text track first, then a box running past its parent: nothing is written
        movie = text_movie(box(b"stsd", bytes(8) + box(b"tx3g", bytes(20))))
        self.assert_untouched((len(movie) + 100).to_bytes(4, "big") + movie[4:])   # moov cut short
        good = box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", box(
            b"stsd", bytes(8) + box(b"tx3g", bytes(20)))))))
        self.assert_untouched(box(b"moov", good + (64).to_bytes(4, "big") + b"udta"))

    def test_every_text_track_gets_the_mark_and_nothing_else_changes(self):
        trak = box(b"trak", box(b"mdia", box(b"minf", box(b"stbl", box(
            b"stsd", bytes(8) + box(b"tx3g", bytes(20)))))))
        movie = box(b"ftyp", b"isom" + bytes(4)) + box(b"moov", trak + trak) + box(b"mdat", b"tx3g" * 4)
        path = self.write(movie)
        self.assertEqual(assemble.force_text_tracks(path), 2)
        after = Path(path).read_bytes()
        changed = [i for i in range(len(movie)) if after[i] != movie[i]]
        self.assertEqual(len(after), len(movie))
        self.assertEqual(len(changed), 2, changed)          # the top byte of each track's flags
        self.assertTrue(all(after[i] == 0xC0 for i in changed))

    def write(self, data: bytes) -> str:
        path = os.path.join(tempfile.mkdtemp(prefix="sg-subs-box-"), "x.mp4")
        self.addCleanup(lambda: shutil.rmtree(os.path.dirname(path), ignore_errors=True))
        Path(path).write_bytes(data)
        return path

    def assert_untouched(self, data: bytes) -> None:
        path = self.write(data)
        self.assertEqual(assemble.force_text_tracks(path), 0)
        self.assertEqual(Path(path).read_bytes(), data)

    def test_the_message_carries_the_pages_subtitle_files(self):
        from app.ipc import protocol
        msg = {"v": 2, "type": "stream.detected", "tabId": 1,
               "streams": [{"playlistUrl": "https://media.example.invalid/v/master.m3u8"}],
               "subtitles": [{"url": "https://subs.example.invalid/t/ep-en.vtt?sig=1", "at": 5}]}
        self.assertEqual(protocol.check(msg), "stream.detected")
        self.assertEqual(App.parse_detect(msg).subtitles,
                         [{"url": "https://subs.example.invalid/t/ep-en.vtt?sig=1", "at": 5.0}])
        for bad in ("x", [{"url": 3}], [{"at": 1}], [{"url": "https://a.invalid/x.vtt"}] * 7):
            with self.subTest(bad=bad), self.assertRaises(protocol.ProtocolError):
                protocol.check(dict(msg, subtitles=bad))
        with self.assertRaises(protocol.ProtocolError):     # review: web addresses only
            protocol.check(dict(msg, subtitles=[{"url": "file:///srv/x.vtt"}]))
        del msg["subtitles"]
        self.assertEqual(App.parse_detect(msg).subtitles, [])

    def test_parse_detect_keeps_only_entries_with_an_address(self):
        # review: parse_detect is also called without protocol.check
        msg = {"tabId": 1, "subtitles": ["x", 3, {"at": 1}, {"url": "https://s.invalid/a.vtt"}]
               + [{"url": f"https://s.invalid/{i}.vtt"} for i in range(9)]}
        got = App.parse_detect(msg).subtitles
        self.assertEqual(len(got), 6)
        self.assertEqual(got[0], {"url": "https://s.invalid/a.vtt"})

    def test_a_page_file_name_never_shows_a_token_or_control_characters(self):
        from app.ui import subtitle_row
        got = subtitle_row.page_choices([
            {"url": "https://s.invalid/t/Ab3dE5fG7hJ9kL1mN3pQ5rS7.vtt", "at": 3},
            {"url": "https://s.invalid/t/ev%E2%80%AEil%0A-en.srt", "at": 2},
            {"url": "file:///srv/x.vtt", "at": 1}, {"url": 5, "at": 0}])
        self.assertEqual([c["label"] for c in got],
                         ["From the page: subtitles", "From the page: evil-en.srt"])
        self.assertNotIn("Ab3dE5fG7hJ9kL1mN3pQ5rS7", repr(got[0]["label"]))

    def test_page_files_are_listed_after_the_streams_own_tracks(self):
        from app.ui import subtitle_row
        own = [{"label": "English (en)", "name": "English", "language": "en",
                "uri": "https://cdn.example.invalid/v/subs_en.m3u8", "default": True}]
        page = [{"url": "https://subs.example.invalid/t/ep-ar.srt?sig=2", "at": 9.0},
                {"url": "https://subs.example.invalid/t/ep-en.vtt", "at": 3.0},
                {"url": "https://cdn.example.invalid/v/en0.vtt", "at": 4.0},    # a part of "own"
                {"url": "https://subs.example.invalid/t/track-12.vtt", "at": 1.0}]
        got = subtitle_row.page_choices(page, own)
        self.assertEqual([(c["label"], c["language"]) for c in got],
                         [("From the page: ep-ar.srt", "ar"), ("From the page: ep-en.vtt", "en"),
                          ("From the page: track-12.vtt", "")])
        self.assertTrue(all(c["page"] and not c["default"] for c in got))

    def test_the_choices_of_a_master(self):
        parsed = playlist.parse_playlist(MASTER, "https://cdn.example.invalid/v/master.m3u8")
        choices = subtitles.choices(parsed)
        self.assertEqual([(c["name"], c["language"], c["default"]) for c in choices],
                         [("English", "en", True), ("Deutsch", "de", False)])
        self.assertEqual(choices[0]["uri"], "https://cdn.example.invalid/v/subs_en.m3u8")


def make_ts_site(work) -> str:
    """An MPEG-TS stream (what Convert to MP4 off keeps as .ts) with the
    same subtitle files."""
    site = os.path.join(work, "ts-site")
    os.makedirs(site)
    subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=160x120:rate=25:duration=12", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=12", "-c:v", "libx264", "-preset", "ultrafast",
                    "-g", "50", "-c:a", "aac", "-shortest", "-f", "hls", "-hls_time", "4",
                    "-hls_list_size", "0", "-hls_segment_type", "mpegts",
                    "-hls_segment_filename", os.path.join(site, "seg%d.ts"),
                    os.path.join(site, "out.m3u8")], check=True)
    add_subtitles(site)
    return site


def subtitle_tracks(path):
    """[(codec, language)] of the file's subtitle streams."""
    out = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-select_streams", "s",
                          "-show_entries", "stream=codec_name:stream_tags=language",
                          "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    return [tuple(line.split(",")) for line in out.split()]


def subtitles_shown_by_default(path):
    """[True/False] per subtitle stream: marked default, so players show it."""
    out = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-select_streams", "s",
                          "-show_entries", "stream_disposition=default",
                          "-of", "csv=p=0", path], capture_output=True, text=True).stdout
    shown = [line.strip() == "1" for line in out.split()]
    assert shown, "ffprobe found no subtitle stream"    # review: an empty answer is not a pass or a False
    return shown


# the test stream runs at 15 frames a second (tests/fixture_stream.py): a cue
# within one frame of its time shows on the right frame; ffmpeg 4.4 (Ubuntu
# 22.04) puts it 0.05 s early, newer ffmpeg on the dot
ONE_FRAME = 1 / 15


def first_cue_into_the_video(path) -> float:
    """Seconds from the video's first frame to its first cue ("Hello" at 1.0)."""
    import re
    m = re.search(r"(?:(\d+):)?(\d+):(\d+\.\d+) -->", cues_of(path))
    cue = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    first = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-select_streams", "v",
                            "-show_entries", "packet=pts_time", "-of", "csv=p=0", path],
                           capture_output=True, text=True).stdout.split()
    return round(cue - min(float(t) for t in first if t != "N/A"), 2)


def cues_of(path) -> str:
    """The first subtitle track as WebVTT text, on the video's own clock."""
    return subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-i", path, "-map",
                           "0:s:0", "-f", "webvtt", "-"], capture_output=True,
                          text=True).stdout


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class InsideTheVideoTest(unittest.TestCase):
    """The track goes INSIDE the video (mov_text in
    an MP4, WebVTT in an MKV), never a .vtt beside it; with Convert to MP4
    off a .ts with subtitles is saved as .mkv (a .ts cannot hold text)."""

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-subs-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        add_subtitles(cls.site)
        cls.httpd, cls.base = start_server(cls.site)
        cls.ts_httpd, cls.ts_base = start_server(make_ts_site(cls.work))

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.ts_httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def run_job(self, base, subtitle_uri, convert=True, **kw):
        out = tempfile.mkdtemp(prefix="out-", dir=self.work)
        engine, _s = make_engine(self, tempfile.mkdtemp(prefix="run-", dir=self.work),
                                 cfg.Settings(output_dir=out, convert_mp4=convert))
        args = dict(mode="full", start=None, end=None)
        args.update(kw)
        job = App.__new__(App).create_job(
            stream_url=base + "/out.m3u8", capture=fresh_capture(), exact=False,
            quality="", title="Subbed", filename_base="Subbed", out_dir=out,
            page_url="https://page.test/watch/42", is_master=False,
            subtitle_uri=subtitle_uri and base + subtitle_uri, subtitle_lang="en", **args)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), timeout=60))
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(list(Path(out).glob("*.vtt")), [], "a .vtt beside the video")
        return engine, job

    def test_an_mp4_carries_the_track_on_the_videos_clock(self):
        _e, job = self.run_job(self.base, "/subs_en.m3u8")
        self.assertTrue(job.path.endswith(".mp4"))
        self.assertEqual(subtitle_tracks(job.path), [("mov_text", "eng")])
        self.assertAlmostEqual(first_cue_into_the_video(job.path), 1.0, delta=ONE_FRAME)
        self.assertEqual(cues_of(job.path).count("Over the edge"), 1)

    def test_convert_off_saves_an_mkv_with_the_webvtt_track(self):
        _e, job = self.run_job(self.ts_base, "/subs_en.m3u8", convert=False)
        self.assertTrue(job.path.endswith(".mkv"), job.path)
        self.assertEqual(subtitle_tracks(job.path), [("webvtt", "eng")])
        self.assertAlmostEqual(first_cue_into_the_video(job.path), 1.0, delta=ONE_FRAME)

    def test_the_mp4_track_is_shown_without_turning_it_on(self):
        # a normal user may not know how to turn the subtitle on
        _e, job = self.run_job(self.base, "/subs_en.m3u8")
        self.assertEqual(subtitles_shown_by_default(job.path), [True])

    def test_the_mp4_track_is_forced_so_vlc_shows_it(self):
        # VLC 3 ignores 'default' in an MP4; it starts a
        # tx3g track only with both "forced" display flags set
        _e, job = self.run_job(self.base, "/subs_en.m3u8")
        data = Path(job.path).read_bytes()
        at = data.find(b"tx3g")      # the sample entry; its displayFlags follow 6+2 bytes
        self.assertGreater(at, 0, "no tx3g sample entry")
        flags = int.from_bytes(data[at + 12:at + 16], "big")
        self.assertEqual(flags & 0xC0000000, 0xC0000000, hex(flags))

    def test_the_mkv_track_is_shown_without_turning_it_on(self):
        _e, job = self.run_job(self.ts_base, "/subs_en.m3u8", convert=False)
        self.assertEqual(subtitles_shown_by_default(job.path), [True])

    def test_convert_off_without_subtitles_stays_ts(self):
        _e, job = self.run_job(self.ts_base, "", convert=False)
        self.assertTrue(job.path.endswith(".ts"), job.path)

    def test_a_subtitle_that_cannot_be_read_never_fails_the_video(self):
        _e, job = self.run_job(self.base, "/missing_subs.m3u8")
        self.assertTrue(job.path.endswith(".mp4"))
        self.assertIn("subtitles could not be added", job.note)
        self.assertFalse(assemble.is_mark(job.note), "an MP4 needs no Convert later")

    def test_a_page_srt_file_goes_inside_the_mp4(self):
        # a file the page loaded, not a playlist track
        _e, job = self.run_job(self.base, "/page/ep-en.srt")
        self.assertTrue(job.path.endswith(".mp4"))
        self.assertEqual(subtitle_tracks(job.path), [("mov_text", "eng")])
        self.assertAlmostEqual(first_cue_into_the_video(job.path), 1.0, delta=ONE_FRAME)
        self.assertIn("Bye", cues_of(job.path))

    def test_a_page_vtt_file_with_convert_off_gives_an_mkv(self):
        _e, job = self.run_job(self.ts_base, "/page/ep-en.vtt", convert=False)
        self.assertTrue(job.path.endswith(".mkv"), job.path)
        self.assertEqual(subtitle_tracks(job.path), [("webvtt", "eng")])

    def test_a_part_of_the_video_gets_the_page_files_cues_from_its_start(self):
        _e, job = self.run_job(self.base, "/page/ep-en.vtt", mode="range", start=4.5, end=7.5)
        self.assertNotIn("Hello", cues_of(job.path))
        first = job.saved_range[0] if job.saved_range else 4.5
        self.assertAlmostEqual(first_cue_into_the_video(job.path), 5.0 - first, delta=ONE_FRAME)

    def test_a_web_page_instead_of_subtitles_keeps_the_video(self):
        _e, job = self.run_job(self.base, "/page/notsubs.vtt")
        self.assertTrue(job.path.endswith(".mp4"))
        self.assertIn("subtitles could not be added", job.note)
        self.assertEqual(subtitle_tracks(job.path), [])

    def test_a_range_carries_its_cues_from_its_own_start(self):
        _e, job = self.run_job(self.base, "/subs_en.m3u8", mode="range", start=4.5, end=7.5)
        text = cues_of(job.path)
        self.assertNotIn("Hello", text)            # before the saved part
        first = job.saved_range[0] if job.saved_range else 4.5
        self.assertAlmostEqual(first_cue_into_the_video(job.path), 5.0 - first, delta=ONE_FRAME)

    def test_a_quit_while_the_subtitles_are_read_ends_cancelled(self):
        # only Quit stops a save
        from unittest import mock
        out = tempfile.mkdtemp(prefix="out-", dir=self.work)
        engine, _s = make_engine(self, tempfile.mkdtemp(prefix="run-", dir=self.work),
                                 cfg.Settings(output_dir=out))
        job = App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="Subbed",
            filename_base="Subbed", out_dir=out, page_url="https://page.test/watch/42",
            is_master=False, subtitle_uri=self.base + "/subs_en.m3u8", subtitle_lang="en")
        real = subtitles.save_vtt

        def cancel_first(*a, **k):
            engine.quit_jobs()                     # Quit lands while they are read
            return real(*a, **k)

        with mock.patch.object(subtitles, "save_vtt", cancel_first):
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("cancelled", "done", "failed"), 60))
            engine.join_runner(job.id, timeout=10)     # Quit writes the row first
        self.assertEqual(job.state, "cancelled", job.error)
        self.assertEqual(list(Path(out).iterdir()), [])

    def test_a_failed_mux_keeps_the_ts_with_the_mark(self):
        def fail(*a, **k):
            raise tools.MediaToolsError("ffmpeg could not finish the video: exit code -11")
        from unittest import mock
        with mock.patch.object(assemble, "add_subtitles", fail):
            engine, job = self.run_job(self.ts_base, "/subs_en.m3u8", convert=False)
        self.assertTrue(job.path.endswith(".ts"), job.path)
        self.assertIn(assemble.MARK_NO_SUBTITLES, job.note)     # one sentence, the mark
        row = next(r for r in engine.history.recent(10) if r["id"] == job.id)
        self.assertTrue(row["not_converted"].startswith(assemble.NOT_CONVERTED))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class PageFileReadTest(unittest.TestCase):
    """`save_vtt` reads a page's .vtt or .srt file as one
    part (SRT times become WebVTT times), in UTF-8 or the declared charset,
    cues moved for a range; a web page is no subtitle file."""

    @classmethod
    def setUpClass(cls):
        import http.server
        import threading
        cls.work = tempfile.mkdtemp(prefix="sg-subs-page-")
        add_page_files(cls.work)
        work = cls.work
        asked = cls.asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                asked.append(self.path)
                path = Path(work, self.path.split("?")[0].lstrip("/"))
                if not path.is_file():
                    self.send_error(404)
                    return
                body = path.read_bytes()
                ctype = {"ep-ar.srt": "application/x-subrip; charset=windows-1256",
                         "notsubs.vtt": "text/html"}.get(path.name, "text/plain")
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.work, ignore_errors=True)

    def read(self, name, start=0.0, end=None):
        out = os.path.join(self.work, f"out-{name}-{start}.vtt")
        subtitles.save_vtt(f"{self.base}/page/{name}", fresh_capture(), out, start, end)
        return Path(out).read_text(encoding="utf-8")

    def test_an_srt_file_becomes_webvtt(self):
        text = self.read("ep-en.srt")
        self.assertTrue(text.startswith("WEBVTT"))
        self.assertIn("00:00:01.000 --> 00:00:02.500\nHello", text)
        self.assertIn("00:00:08.000 --> 00:00:09.250\nBye", text)

    def test_a_vtt_file_is_one_part_and_a_range_moves_its_cues(self):
        text = self.read("ep-en.vtt", start=4.5, end=7.5)
        self.assertNotIn("Hello", text)
        self.assertIn("00:00:00.500 --> 00:00:01.500\nOver the edge", text)

    def test_a_file_in_its_declared_charset_is_read_right(self):
        self.assertIn("\u0645\u0631\u062d\u0628\u0627", self.read("ep-ar.srt"))

    def test_a_subtitle_file_address_is_asked_once(self):
        # review: a link that works once must not be spent on a playlist try
        before = len(self.asked)
        self.read("ep-en.vtt")
        self.assertEqual(len(self.asked) - before, 1)

    def test_a_file_over_the_limit_is_refused(self):
        from unittest import mock
        with mock.patch.object(subtitles, "MAX_FILE_BYTES", 40):
            with self.assertRaises(playlist.HlsError):
                self.read("ep-en.srt")

    def test_a_web_page_is_not_a_subtitle_file(self):
        with self.assertRaises(playlist.HlsError):
            self.read("notsubs.vtt")


class DownloadWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-subs-ui-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        add_subtitles(cls.site)
        cls.httpd, cls.base = start_server(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_the_streams_default_track_is_chosen_and_can_be_changed(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui.dialogs import DownloadDialog

        qt = QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(dir=self.work, prefix="dlg-")
        sandbox_paths(self, cache=work, db=Path(work) / "t.db",
                      settings=Path(work) / "settings.json")
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        dlg = DownloadDialog(app, "Subbed", [(self.base + "/master.m3u8", fresh_capture())],
                             None, video_duration=None)
        self.addCleanup(dlg.deleteLater)
        deadline = time.time() + 30
        while time.time() < deadline and dlg.subtitle_combo.count() < 3:
            qt.processEvents()
            time.sleep(0.02)
        names = [dlg.subtitle_combo.itemText(i) for i in range(dlg.subtitle_combo.count())]
        self.assertEqual(names, ["None", "English (en)", "Deutsch (de)"])
        self.assertEqual(dlg.subtitle_combo.currentText(), "English (en)")
        self.assertNotIn("not included", dlg.warning_label.text())
        dlg.subtitle_combo.setCurrentIndex(2)
        dlg.accept_with_current()
        self.assertEqual(dlg.result_data["subtitle_uri"], self.base + "/subs_de.m3u8")
        self.assertEqual(dlg.result_data["subtitle_lang"], "de")

    def window(self, stream, page):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui.dialogs import DownloadDialog

        qt = QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(dir=self.work, prefix="dlg-")
        sandbox_paths(self, cache=work, db=Path(work) / "t.db",
                      settings=Path(work) / "settings.json")
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        dlg = DownloadDialog(app, "Subbed", [(self.base + stream, fresh_capture())],
                             None, video_duration=None, page_subtitles=page)
        self.addCleanup(dlg.deleteLater)
        deadline = time.time() + 30
        while time.time() < deadline and not (dlg.probe_finished() and dlg.subtitle_combo.count() > 1):
            qt.processEvents()
            time.sleep(0.02)
        return dlg

    def test_a_page_file_is_listed_and_chosen_when_the_stream_has_none(self):
        # a site with no subtitle track in the playlist
        dlg = self.window("/out.m3u8", [{"url": self.base + "/page/ep-en.srt", "at": 5.0}])
        names = [dlg.subtitle_combo.itemText(i) for i in range(dlg.subtitle_combo.count())]
        self.assertEqual(names, ["None", "From the page: ep-en.srt"])
        self.assertEqual(dlg.subtitle_combo.currentText(), "From the page: ep-en.srt")
        dlg.accept_with_current()
        self.assertEqual(dlg.result_data["subtitle_uri"], self.base + "/page/ep-en.srt")
        self.assertEqual(dlg.result_data["subtitle_lang"], "en")

    def test_a_page_file_is_never_the_default_when_the_stream_has_tracks(self):
        # review: with own tracks but none marked default, "None" stays chosen
        from types import SimpleNamespace
        from app.ui import subtitle_row
        from PySide6.QtWidgets import QApplication, QComboBox
        QApplication.instance() or QApplication([])
        combo = QComboBox()
        own = [{"label": "English (en)", "name": "English", "language": "en",
                "uri": "https://cdn.example.invalid/v/subs_en.m3u8", "default": False}]
        subtitle_row.fill(combo, SimpleNamespace(ok=True, subtitle_choices=own),
                          [{"url": "https://s.invalid/p/ep-en.vtt", "at": 1.0}])
        self.assertEqual(combo.currentText(), "None")

    def test_the_streams_own_default_stays_first_and_its_parts_are_not_listed(self):
        dlg = self.window("/master.m3u8", [{"url": self.base + "/page/ep-en.vtt", "at": 5.0},
                                           {"url": self.base + "/en0.vtt", "at": 6.0}])
        names = [dlg.subtitle_combo.itemText(i) for i in range(dlg.subtitle_combo.count())]
        self.assertEqual(names, ["None", "English (en)", "Deutsch (de)", "From the page: ep-en.vtt"])
        self.assertEqual(dlg.subtitle_combo.currentText(), "English (en)")


if __name__ == "__main__":
    unittest.main()
