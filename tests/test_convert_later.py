"""A stitched stream is saved playable.

- a playlist stitched from pieces (`#EXT-X-DISCONTINUITY`, skip-intro and
  skip-credits markers) used to be saved, with Convert to MP4 off, as a byte
  join that kept each piece's timestamp restart: a player read a wrong
  length and could not seek;
- Convert to MP4 is on by default again; off, a .ts is written by a quick
  ffmpeg copy;
- a save whose copy could not be done is joined as it came and carries a
  "Not converted" mark, kept in history;
- Convert to MP4 later: the same light copy for a saved .ts, the .ts removed
  only after the copy worked.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths  # noqa: E402
from app.context import App  # noqa: E402
from app.core import convert_later, states  # noqa: E402
from app.media import assemble, contents, tools  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.ui import view_model as vm  # noqa: E402
from test_pipeline import HAVE_FFMPEG, fresh_capture, start_server, wait_for  # noqa: E402

PIECES = ((6, "red"), (12, "green"), (6, "blue"))      # 24 s in all


def _ff(*args):
    subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", *args], check=True)


def _length(path) -> float:
    out = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-show_entries",
                          "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout.strip()
    return float(out or -1)


def _backward_jumps(path) -> int:
    out = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "packet=dts_time", "-of", "csv=p=0", path],
                         capture_output=True, text=True).stdout
    ts = _floats(out)
    return sum(1 for a, b in zip(ts, ts[1:]) if b < a)


def _floats(csv_text: str) -> list[float]:
    """The first field of each csv line (ffprobe 9 ends packet lines with a comma)."""
    fields = (line.split(",")[0].strip() for line in csv_text.splitlines())
    return [float(x) for x in fields if x not in ("", "N/A")]


def make_stitched_site(work) -> str:
    """Three pieces encoded on their own (each one's timestamps start again)
    in one playlist with `#EXT-X-DISCONTINUITY` and two skip markers."""
    site = os.path.join(work, "site")
    os.makedirs(site)
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
             "#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00.000Z",
             '#EXT-X-DATERANGE:ID="intro",CLASS="skip-intro",'
             'START-DATE="2026-01-01T00:00:00.000Z",DURATION=6.0']
    for n, (secs, colour) in enumerate(PIECES):
        _ff("-f", "lavfi", "-i", f"color=c={colour}:s=160x120:r=25:d={secs}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={secs}",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "50", "-keyint_min", "50",
            "-sc_threshold", "0", "-c:a", "aac", "-shortest", "-f", "hls", "-hls_time", "2",
            "-hls_list_size", "0", "-hls_segment_type", "mpegts",
            "-hls_segment_filename", os.path.join(site, f"p{n}_%03d.ts"),
            os.path.join(site, f"p{n}.m3u8"))
        if n:
            lines.append("#EXT-X-DISCONTINUITY")
        if n == 2:
            lines.append('#EXT-X-DATERANGE:ID="credits",CLASS="skip-credits",'
                         'START-DATE="2026-01-01T00:00:18.000Z",DURATION=6.0')
        own = Path(site, f"p{n}.m3u8").read_text().splitlines()
        for i, line in enumerate(own):
            if line.startswith("#EXTINF"):
                lines += [line, own[i + 1]]
    lines.append("#EXT-X-ENDLIST")
    # the test site serves out.m3u8 (test_pipeline.SiteHandler)
    Path(site, "out.m3u8").write_text("\n".join(lines) + "\n")
    return site


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class StitchedStreamTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-stitched-")
        cls.site = make_stitched_site(cls.work)
        cls.httpd, cls.base = start_server(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def download(self, convert: bool):
        out = tempfile.mkdtemp(prefix="out-", dir=self.work)
        engine, _s = make_engine(self, self.work, cfg.Settings(output_dir=out,
                                                               convert_mp4=convert))
        job = App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="Stitched",
            filename_base="Stitched", out_dir=out, page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), timeout=120))
        self.assertEqual(job.state, "done", job.error)
        return engine, job

    def test_convert_off_saves_a_ts_with_the_whole_length_that_seeks(self):
        _e, job = self.download(convert=False)
        self.assertTrue(job.path.endswith(".ts"))
        self.assertGreater(_length(job.path), 23.0)   # a byte join reads 12 s
        self.assertEqual(_backward_jumps(job.path), 0)
        self.assertFalse(assemble.is_mark(job.note))

    def test_convert_on_saves_an_mp4_with_the_whole_length(self):
        _e, job = self.download(convert=True)
        self.assertTrue(job.path.endswith(".mp4"))
        self.assertGreater(_length(job.path), 23.0)

    def test_a_copy_that_fails_leaves_the_parts_joined_and_a_kept_mark(self):
        def crash(args, **kw):
            raise tools.MediaToolsError("ffmpeg could not finish the video: exit code -11")
        with mock.patch.object(tools, "run", crash):
            engine, job = self.download(convert=True)
        old = job.path
        self.assertTrue(old.endswith(".ts"))
        self.assertTrue(assemble.is_mark(job.note), job.note)
        row = next(r for r in engine.history.recent(10) if r["id"] == job.id)
        self.assertEqual(row["not_converted"], assemble.MARK_FAILED)
        # Convert to MP4 later: the light copy, the .ts goes only after it worked
        try:
            new = convert_later.convert_saved(old)
        except tools.MediaToolsError as e:     # the Windows run: say which check
            self.fail(f"{e} ({getattr(e, 'detail', '')})")
        engine.note_converted(job.id, new)
        self.assertTrue(new.endswith(".mp4"))
        self.assertFalse(os.path.exists(old))
        self.assertGreater(_length(new), 23.0)
        row = next(r for r in engine.history.recent(10) if r["id"] == job.id)
        self.assertEqual((row["path"], row["not_converted"]), (new, ""))
        self.assertFalse(assemble.is_mark(job.note))


class CsvTest(unittest.TestCase):
    def test_ffprobe_9_trailing_commas_are_read(self):
        # the Windows run: ffprobe 9.0.2 printed "1.423222," per packet
        self.assertEqual(_floats("1.4,\n1.423222,\nN/A,\n\n2.0\n"), [1.4, 1.423222, 2.0])


class Recorder:
    def __init__(self, fail=0):
        self.cmds, self.fail = [], fail

    def __call__(self, args, **kw):
        self.cmds.append(list(args))
        if len(self.cmds) <= self.fail:
            raise tools.MediaToolsError("ffmpeg could not finish the video: exit code -11")
        Path(args[-1]).write_bytes(b"x")


class CheckDetailTest(unittest.TestCase):
    """The check after the copy said no, and nothing
    said which part. It is named now (counts only, never a path)."""

    def test_the_failed_check_is_named(self):
        work = tempfile.mkdtemp(prefix="sg-check-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        src = Path(work, "joined.ts")
        src.write_bytes(b"\x47" * 188)
        two = [("v", "h264", ""), ("a", "aac", ""), ("a", "aac", "")]
        read = lambda p: two if p.endswith(".ts") else two[:2]  # noqa: E731
        with mock.patch.object(tools, "ffmpeg_available", return_value=True), \
                mock.patch.object(tools, "run", Recorder()), \
                mock.patch.object(convert_later, "tracks", side_effect=read), \
                self.assertLogs("haulbay", "WARNING") as logs, \
                self.assertRaises(tools.MediaToolsError) as err:
            convert_later.convert_saved(str(src))
        self.assertEqual(str(err.exception), convert_later.FAILED)
        self.assertIn("audio tracks 2 -> 1", err.exception.detail)
        self.assertIn("audio tracks 2 -> 1", "\n".join(logs.output))
        self.assertNotIn(work, "\n".join(logs.output))
        self.assertTrue(src.exists())


class SaveRulesTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-rules-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def save(self, convert, rec=None, have=True):
        parts = []
        for i in range(2):
            parts.append(os.path.join(self.work, f"{i}.seg"))
            Path(parts[-1]).write_bytes(b"\x47" * 188)
        rec = rec or Recorder()
        with mock.patch.object(tools, "ffmpeg_available", return_value=have), \
                mock.patch.object(tools, "run", rec):
            final, note = assemble.assemble(parts, [], os.path.join(self.work, "out"),
                                            None, None, False, convert=convert)
        return final, note, rec.cmds

    def test_off_is_one_light_copy_into_ts(self):
        final, note, cmds = self.save(convert=False)
        self.assertTrue(final.endswith(".ts"))
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0][cmds[0].index("-c") + 1], "copy")
        self.assertEqual(cmds[0][cmds[0].index("-f") + 1], "mpegts")
        self.assertIsNone(note)

    def test_off_and_the_copy_fails_joins_and_marks(self):
        final, note, _cmds = self.save(convert=False, rec=Recorder(fail=1))
        self.assertEqual(os.path.getsize(final), 2 * 188)
        self.assertEqual(note, assemble.MARK_FAILED)

    def test_without_ffmpeg_the_mark_says_so(self):
        final, note, cmds = self.save(convert=True, have=False)
        self.assertEqual((final.endswith(".ts"), cmds, note),
                         (True, [], assemble.MARK_NO_FFMPEG))


class DefaultTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-default-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.path = Path(self.work, "s.json")
        sandbox_paths(self, settings=self.path)

    def test_mp4_is_the_default(self):
        self.assertIs(cfg.Settings().convert_mp4, True)

    def test_a_saved_off_from_before_is_turned_on_once(self):
        self.path.write_text(json.dumps({"convert_mp4": False}))
        s = cfg.Settings.load()
        self.assertIs(s.convert_mp4, True)
        s.convert_mp4 = False          # the user turns it off again: it stays off
        self.assertIs(s.save(), True)
        self.assertIs(cfg.Settings.load().convert_mp4, False)


class ActionTest(unittest.TestCase):
    def facts(self, path, exists=True, state=states.DONE):
        return vm.RowFacts(job_id=1, state=state, name="v", page_title="v", live=False,
                           path=path, file_exists=exists)

    def test_offered_for_a_saved_ts_even_when_it_was_moved(self):
        self.assertTrue(vm.action(self.facts("/x/v.ts"), vm.CONVERT).enabled)
        self.assertTrue(vm.action(self.facts("/x/v.ts", exists=False), vm.CONVERT).enabled)

    def test_not_offered_for_an_mp4_or_an_unfinished_row(self):
        self.assertFalse(vm.action(self.facts("/x/v.mp4"), vm.CONVERT).enabled)
        self.assertFalse(vm.action(self.facts("", state=states.FAILED), vm.CONVERT).enabled)

    def test_offered_for_every_video_that_is_not_an_mp4(self):
        # any video that is not an MP4 is converted
        for name in ("v.mkv", "v.webm", "v.mov", "v.avi", "V.MKV"):
            with self.subTest(name=name):
                self.assertTrue(vm.action(self.facts("/x/" + name), vm.CONVERT).enabled)
        for name in ("song.mp3", "book.pdf", "tool.zip"):
            with self.subTest(name=name):
                self.assertFalse(vm.action(self.facts("/x/" + name), vm.CONVERT).enabled)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ConvertSavedTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-conv-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.ts = os.path.join(self.work, "v.ts")
        _ff("-f", "lavfi", "-i", "color=c=red:s=160x120:r=25:d=2", "-c:v", "libx264",
            "-preset", "ultrafast", "-f", "mpegts", self.ts)

    def test_a_failed_copy_keeps_the_ts(self):
        with mock.patch.object(tools, "run", Recorder(fail=5)):
            with self.assertRaises(tools.MediaToolsError):
                convert_later.convert_saved(self.ts)
        self.assertTrue(os.path.exists(self.ts))
        self.assertEqual(sorted(os.listdir(self.work)), ["v.ts"])

    def test_an_mkv_is_copied_into_an_mp4_and_kept_until_then(self):
        mkv = os.path.join(self.work, "m.mkv")
        _ff("-i", self.ts, "-c", "copy", mkv)
        new = convert_later.convert_saved(mkv)
        self.assertEqual(os.path.basename(new), "m.mp4")
        self.assertFalse(os.path.exists(mkv))

    def test_a_codec_mp4_refuses_is_re_encoded_only_on_a_checked_chip(self):
        rec = Recorder(fail=1)              # the copy into MP4 fails
        with mock.patch.object(tools, "run", rec), \
                mock.patch.object(convert_later.encoders, "known", return_value=None):
            with self.assertRaises(tools.MediaToolsError) as told:
                convert_later.convert_saved(self.ts)
        self.assertIn("graphics chip", str(told.exception))
        self.assertTrue(os.path.exists(self.ts))
        self.assertEqual(len(rec.cmds), 1, "no re-encode without a checked chip")
        rec = Recorder(fail=1)
        with mock.patch.object(tools, "run", rec), \
                mock.patch.object(convert_later.encoders, "known", return_value="h264_nvenc"), \
                mock.patch.object(convert_later, "tracks", return_value=[("v", "h264", "")]):
            new = convert_later.convert_saved(self.ts)
        self.assertEqual(rec.cmds[1][rec.cmds[1].index("-c:v") + 1], "h264_nvenc")
        self.assertTrue(new.endswith(".mp4"))

    def test_an_mp4_with_no_video_never_replaces_the_original(self):
        real = convert_later.tracks      # the MP4 reads with no picture track
        with mock.patch.object(convert_later, "tracks",
                               side_effect=lambda p: real(p) if p == self.ts else []):
            with self.assertRaises(tools.MediaToolsError):
                convert_later.convert_saved(self.ts)
        self.assertEqual(sorted(os.listdir(self.work)), ["v.ts"])

    def count(self, path, kind):
        out = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-select_streams", kind,
                              "-show_entries", "stream=index", "-of", "csv=p=0", path],
                             capture_output=True, text=True).stdout.split()
        return len(out)

    def test_every_audio_track_goes_into_the_mp4(self):
        # review: -c copy without -map kept one audio track, then deleted the original
        mkv = os.path.join(self.work, "two.mkv")
        _ff("-f", "lavfi", "-i", "color=c=red:s=160x120:r=25:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-f", "lavfi", "-i", "sine=frequency=880:duration=2",
            "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-preset",
            "ultrafast", "-c:a", "aac", mkv)
        new = convert_later.convert_saved(mkv)
        self.assertEqual(self.count(new, "a"), 2)
        self.assertFalse(os.path.exists(mkv))

    def test_text_subtitle_tracks_go_into_the_mp4(self):
        # text subtitles are carried as mov_text,
        # so the original no longer has to be kept for them
        srt = os.path.join(self.work, "s.srt")
        Path(srt).write_text("1\n00:00:00,500 --> 00:00:01,500\nHi\n")
        mkv = os.path.join(self.work, "subs.mkv")
        _ff("-i", self.ts, "-i", srt, "-map", "0", "-map", "1", "-c", "copy",
            "-metadata:s:s:0", "language=deu", mkv)
        new = convert_later.convert_saved(mkv)
        self.assertTrue(new.endswith(".mp4") and os.path.exists(new))
        out = subprocess.run([tools.find_tool("ffprobe"), "-v", "error", "-select_streams", "s",
                              "-show_entries", "stream=codec_name:stream_tags=language",
                              "-of", "csv=p=0", new], capture_output=True, text=True).stdout
        self.assertEqual(out.split(), ["mov_text,deu"])
        self.assertFalse(os.path.exists(mkv))

    def test_a_copy_that_cannot_be_judged_keeps_the_original(self):
        real = convert_later.tracks      # the MP4 cannot be read
        with mock.patch.object(convert_later, "tracks",
                               side_effect=lambda p: real(p) if p == self.ts else None):
            with self.assertRaises(tools.MediaToolsError):
                convert_later.convert_saved(self.ts)
        self.assertEqual(sorted(os.listdir(self.work)), ["v.ts"])

    def test_a_full_disk_says_so_and_never_tries_a_re_encode(self):
        cmds = []

        def full(args, **kw):
            cmds.append(args)
            raise tools.MediaToolsError("There is not enough disk space to write the video "
                                        "file. Free some disk space, then click Continue.")
        with mock.patch.object(tools, "run", full), \
                mock.patch.object(convert_later.encoders, "known", return_value="h264_nvenc"):
            with self.assertRaises(tools.MediaToolsError) as told:
                convert_later.convert_saved(self.ts)
        self.assertIn("disk space", str(told.exception))
        self.assertEqual(len(cmds), 1)

    def test_an_mp4_picked_with_browse_is_left_alone(self):
        mp4 = os.path.join(self.work, "v.mp4")
        Path(mp4).write_bytes(b"mine")
        with self.assertRaises(tools.MediaToolsError):
            convert_later.convert_saved(mp4)
        self.assertEqual(Path(mp4).read_bytes(), b"mine")

    def test_an_mp4_already_there_is_never_overwritten(self):
        Path(self.work, "v.mp4").write_bytes(b"someone else's")
        new = convert_later.convert_saved(self.ts)
        self.assertEqual(Path(self.work, "v.mp4").read_bytes(), b"someone else's")
        self.assertEqual(os.path.basename(new), "v (1).mp4")


DUMP_TS = """Input #0, mpegts, from 'x.ts':
  Duration: 00:00:24.00, start: 1.400000, bitrate: 80 kb/s
  Program 1
    Metadata:
      service_name    : Service01
  Stream #0:0[0x100]: Video: h264 (High) ([27][0][0][0] / 0x001B), yuv420p, 160x120, 25 fps
  Stream #0:1[0x101](und): Audio: aac (LC) ([15][0][0][0] / 0x000F), 44100 Hz, mono, fltp
  Stream #0:2: Video: mjpeg (Baseline), yuvj420p, 300x300, 90k tbn (attached pic)
  Stream #0:3(deu): Subtitle: subrip (srt)
At least one output file must be specified
"""


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class CodecCheckTest(unittest.TestCase):
    """A Windows test found that a VP9 + Opus
    WebM was copied into an MP4 that players could not play, then the
    playable original was deleted. The route is chosen per track and the
    MP4 is accepted only with MP4-player codecs."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-codec-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def make(self, name, vcodec, acodec):
        path = os.path.join(self.work, name)
        _ff("-f", "lavfi", "-i", "color=c=red:s=160x120:r=25:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", vcodec, *(["-preset", "ultrafast"] if vcodec == "libx264" else []),
            "-c:a", acodec, "-shortest", path)
        return path

    def test_the_bitrate_is_read_from_ffmpeg_itself(self):
        self.assertEqual(contents.parse_kbps(DUMP_TS, 0), 80)
        no_rate = DUMP_TS.replace("bitrate: 80 kb/s", "bitrate: N/A")
        self.assertEqual(contents.parse_kbps(no_rate, 3_000_000), 1000)   # 3 MB in 24 s
        self.assertIsNone(contents.parse_kbps("Invalid data", 3_000_000))

    def test_the_tracks_are_read_from_ffmpeg_itself(self):
        # the installed app ships ffmpeg only, no ffprobe; a cover picture is no track
        self.assertEqual([t[:2] for t in contents.parse_tracks(DUMP_TS)],
                         [("v", "h264"), ("a", "aac"), ("s", "subrip")])
        self.assertIsNone(contents.parse_tracks("x.ts: Invalid data found when processing"))

    def test_a_picture_mp4_players_cannot_play_is_never_copied_and_kept_without_a_chip(self):
        mkv = self.make("m.mkv", "mpeg2video", "aac")     # MP4 takes the copy; players do not
        with mock.patch.object(convert_later.encoders, "known", return_value=None):
            with self.assertRaises(tools.MediaToolsError) as told:
                convert_later.convert_saved(mkv)
        self.assertIn("graphics chip", str(told.exception))
        self.assertEqual(sorted(os.listdir(self.work)), ["m.mkv"])

    def test_a_picture_mp4_players_cannot_play_is_re_encoded_on_a_checked_chip(self):
        mkv = self.make("m.mkv", "mpeg2video", "aac")
        real = convert_later.tracks
        rec = Recorder()
        with mock.patch.object(tools, "run", rec), \
                mock.patch.object(convert_later.encoders, "known", return_value="h264_nvenc"), \
                mock.patch.object(convert_later, "tracks", side_effect=lambda p: real(p)
                                  if p == mkv else [("v", "h264", ""), ("a", "aac", "")]):
            new = convert_later.convert_saved(mkv)
        self.assertEqual(len(rec.cmds), 1, "no copy of a picture players cannot play")
        cmd = rec.cmds[0]
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "h264_nvenc")
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "copy")
        self.assertTrue(new.endswith(".mp4"))
        self.assertFalse(os.path.exists(mkv))

    def test_a_re_encode_aims_at_the_source_s_own_bitrate(self):
        # a hand test: fixed quality made a 300 MB WebM 1.9 GB
        mkv = self.make("m.mkv", "mpeg2video", "aac")
        source = contents.bitrate_kbps(mkv)
        self.assertGreater(source, 0)
        real = convert_later.tracks
        rec = Recorder()
        with mock.patch.object(tools, "run", rec), \
                mock.patch.object(convert_later.encoders, "known", return_value="h264_nvenc"), \
                mock.patch.object(convert_later, "tracks", side_effect=lambda p: real(p)
                                  if p == mkv else [("v", "h264", ""), ("a", "aac", "")]):
            convert_later.convert_saved(mkv)
        cmd = rec.cmds[0]
        self.assertEqual(cmd[cmd.index("-b:v") + 1],
                         f"{convert_later.encoders.target_kbps('mpeg2video', source)}k")

    def test_an_mp4_over_twice_the_size_keeps_the_original_unless_allowed(self):
        # over 2x the original is not kept; Convert to MP4
        # asks first and then converts anyway (allow_big)
        mkv = self.make("k.mkv", "libx264", "aac")
        size = os.path.getsize(mkv)
        real = convert_later.tracks

        def run(args, **kw):
            Path(args[-1]).write_bytes(b"x" * (size * 3))
        read = lambda p: real(p) if p == mkv else [("v", "h264", ""), ("a", "aac", "")]  # noqa: E731
        with mock.patch.object(tools, "run", run), \
                mock.patch.object(convert_later, "tracks", side_effect=read):
            with self.assertRaises(tools.MediaToolsError) as told:
                convert_later.convert_saved(mkv)
            self.assertTrue(str(told.exception).startswith(convert_later.TOO_BIG_START))
            self.assertIn("3.0 times", str(told.exception))
            self.assertEqual(sorted(os.listdir(self.work)), ["k.mkv"])
            new = convert_later.convert_saved(mkv, allow_big=True)
        self.assertTrue(os.path.exists(new))
        self.assertFalse(os.path.exists(mkv))

    def test_sound_mp4_players_cannot_play_becomes_aac_and_the_picture_is_copied(self):
        mkv = self.make("f.mkv", "libx264", "flac")
        new = convert_later.convert_saved(mkv)
        self.assertEqual([t[:2] for t in convert_later.tracks(new)],
                         [("v", "h264"), ("a", "aac")])
        self.assertFalse(os.path.exists(mkv))

    def test_an_mp4_holding_a_codec_players_cannot_play_never_replaces_the_original(self):
        mkv = self.make("k.mkv", "libx264", "aac")
        real = convert_later.tracks
        with mock.patch.object(convert_later, "tracks", side_effect=lambda p: real(p)
                               if p == mkv else [("v", "vp9", ""), ("a", "opus", "")]):
            with self.assertRaises(tools.MediaToolsError):
                convert_later.convert_saved(mkv)
        self.assertEqual(sorted(os.listdir(self.work)), ["k.mkv"])

    def test_each_step_is_logged_without_a_name(self):
        # the Windows run logged only "action convert on job 1"; the lines go
        # to the haulbay logger (its own logger let warnings through only)
        mkv = self.make("My Holiday.mkv", "libx264", "flac")
        with self.assertLogs("haulbay", "INFO") as logs:
            convert_later.convert_saved(mkv)
        text = "\n".join(logs.output)
        for line in ("source .mkv: video h264, audio flac, subtitles 0",
                     "video copy, audio to AAC", "check passed: video h264, audio aac",
                     "original deleted"):
            self.assertIn(line, text)
        self.assertNotIn("Holiday", text)
        self.assertNotIn(self.work, text)
        mkv = self.make("m.mkv", "mpeg2video", "aac")
        with mock.patch.object(convert_later.encoders, "known", return_value=None), \
                self.assertLogs("haulbay", "WARNING") as logs, \
                self.assertRaises(tools.MediaToolsError):
            convert_later.convert_saved(mkv)
        self.assertIn("original kept: This video's picture must be converted",
                      "\n".join(logs.output))

    def test_both_sizes_are_logged_without_a_name(self):
        # a hand test: 300 MB became 1.9 GB and the log said nothing
        mkv = self.make("My Trip.mkv", "libx264", "flac")
        with self.assertLogs("haulbay", "INFO") as logs:
            convert_later.convert_saved(mkv)
        text = "\n".join(logs.output)
        self.assertRegex(text, r"convert to MP4: sizes: source [\d.]+ \S*B, MP4 [\d.]+ \S*B "
                               r"\([\d.]+x\)")
        self.assertNotIn("Trip", text)

    def test_the_sizes_use_the_window_s_unit(self):
        # Windows production test 3: the window said 355 MiB ("355 MB"), the log 372.2 MB
        from app.util import human_size
        mkv = self.make("u.mkv", "libx264", "flac")
        before = os.path.getsize(mkv)
        with self.assertLogs("haulbay", "INFO") as logs:
            new = convert_later.convert_saved(mkv)
        self.assertIn(f"sizes: source {human_size(before)}, MP4 "
                      f"{human_size(os.path.getsize(new))} (", "\n".join(logs.output))

    def test_a_failed_check_lists_every_track_on_both_sides(self):
        # the Windows test read "audio tracks 2 -> 1" with no way to tell why
        self.assertEqual(contents.parse_tracks(DUMP_TS)[1], ("a", "aac", "[0x101](und) mono"))
        mkv = self.make("k.mkv", "libx264", "aac")
        real = convert_later.tracks
        with mock.patch.object(convert_later, "tracks", side_effect=lambda p: real(p)
                               if p == mkv else [("v", "h264", "#0:0")]):
            with self.assertRaises(tools.MediaToolsError) as told:
                convert_later.convert_saved(mkv)
        detail = told.exception.detail
        self.assertIn("audio tracks 1 -> 0", detail)
        self.assertRegex(detail, r"in: video h264( \S+)?, audio aac( \S+)? mono; out: video h264 #0:0")
        self.assertNotIn(self.work, detail)

    def test_a_raw_ffmpeg_line_never_passes_for_a_full_disk(self):
        # review: "disk space" in a file name let ffmpeg's raw line (with
        # the path) out to the log and the window
        mkv = self.make("k.mkv", "libx264", "aac")
        raw = tools.MediaToolsError(f"ffmpeg could not finish the video: {mkv} disk space")
        with mock.patch.object(tools, "run", side_effect=raw), \
                mock.patch.object(convert_later.encoders, "known", return_value=None), \
                self.assertLogs("haulbay", "WARNING") as logs, \
                self.assertRaises(tools.MediaToolsError) as told:
            convert_later.convert_saved(mkv)
        self.assertNotIn(self.work, str(told.exception))
        self.assertNotIn(self.work, "\n".join(logs.output))

    def test_an_original_that_cannot_be_removed_leaves_both(self):
        mkv = self.make("k.mkv", "libx264", "aac")
        with mock.patch.object(convert_later.os, "remove", side_effect=OSError("busy")), \
                self.assertLogs("haulbay", "INFO") as logs:
            new = convert_later.convert_saved(mkv)
        self.assertTrue(os.path.exists(new) and os.path.exists(mkv))
        self.assertIn("original kept", "\n".join(logs.output))

    def test_a_file_ffmpeg_cannot_read_is_left_alone(self):
        bad = Path(self.work, "x.webm")
        bad.write_bytes(b"not a video")
        with self.assertRaises(tools.MediaToolsError):
            convert_later.convert_saved(str(bad))
        self.assertEqual(sorted(os.listdir(self.work)), ["x.webm"])


class RemedyWordsTest(unittest.TestCase):
    """The warning said "not kept" for the FIRST MP4 copy; in a
    warnings-only log it read as if the download was lost. It names the remedy."""

    def said(self, found, encoder=None, exact=False, remedy=None):
        with mock.patch.object(contents, "tracks", return_value=found), \
                self.assertLogs("haulbay", "WARNING") as logs:
            self.assertEqual(assemble.mp4_remedy("x.mp4", encoder, exact), remedy)
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertNotIn("not kept", logs.output[0])
        return logs.output[0]

    def test_the_words_name_what_happens_instead(self):
        self.assertIn("the sound as AAC", self.said([("v", "h264", ""), ("a", "opus", "")],
                                                remedy=[(".mp4", False, True)]))
        self.assertIn("the picture re-encoded on the chip",
                      self.said([("v", "vp9", ""), ("a", "aac", "")], encoder="h264_nvenc",
                                remedy=[(".mp4", True, False)]))
        line = self.said([("v", "vp9", ""), ("a", "aac", "")], remedy=[])
        self.assertIn("kept as MKV", line)
        self.assertIn("vp9, aac", line)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class StreamCodecTest(unittest.TestCase):
    """A stream (and the cut part of a plain video) gets the
    same rule. Its save copied any picture into .mp4 first; now an MP4 holds
    only MP4-player codecs: the picture re-encoded on a checked chip, else
    the copy into .mkv (today's fallback); the sound made AAC.
    Judged on the MP4 itself (MP2 sound reads as mp3 there: one MPEG family)."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-stream-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def part(self, name, *codec_args):
        path = os.path.join(self.work, name)
        _ff(*codec_args, "-f", "mpegts", path)
        return path

    def picture(self, vcodec):
        return self.part(f"v-{vcodec}.ts", "-f", "lavfi", "-i",
                         "color=c=red:s=160x120:r=25:d=2", "-c:v", vcodec,
                         *(["-preset", "ultrafast"] if vcodec == "libx264" else []))

    def save(self, video, audio=(), encoder=None):
        return assemble.assemble([video], list(audio), os.path.join(self.work, "out"),
                                 None, None, False, convert=True, encoder=encoder)

    def test_a_picture_mp4_players_cannot_play_is_saved_as_mkv_without_a_chip(self):
        final, _note = self.save(self.picture("mpeg2video"))
        self.assertTrue(final.endswith(".mkv"), final)

    def test_on_a_checked_chip_it_is_re_encoded_into_mp4(self):
        cmds, real = [], tools.run

        def run(args, **kw):            # the copy is real; the chip is not here
            cmds.append(list(args))
            if "h264_nvenc" not in args:
                return real(args, **kw)
            Path(args[-1]).write_bytes(b"x")
        with mock.patch.object(tools, "run", run):
            final, _note = self.save(self.picture("mpeg2video"), encoder="h264_nvenc")
        self.assertTrue(final.endswith(".mp4"), final)
        self.assertEqual(len(cmds), 2)
        self.assertEqual(cmds[1][cmds[1].index("-c:v") + 1], "h264_nvenc")

    def test_sound_mp4_players_cannot_play_becomes_aac(self):
        sound = self.part("a.ts", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                          "-c:a", "ac3")
        final, _note = self.save(self.picture("libx264"), [sound])
        self.assertTrue(final.endswith(".mp4"), final)
        self.assertEqual([t[:2] for t in convert_later.tracks(final)],
                         [("v", "h264"), ("a", "aac")])

    def test_a_remedy_is_tried_once(self):
        # review: an MP4 still off the list after the chip's re-encode added
        # the same try again, without end
        cmds, real = [], tools.run

        def run(args, **kw):
            cmds.append(list(args))
            if "h264_nvenc" not in args:
                return real(args, **kw)
            Path(args[-1]).write_bytes(b"x")
        with mock.patch.object(tools, "run", run), \
                mock.patch.object(assemble.contents, "tracks", side_effect=lambda p: [
                    ("v", "vp9", "")] if p.endswith(".mp4") else None):
            final, _note = self.save(self.picture("libx264"), encoder="h264_nvenc")
        self.assertTrue(final.endswith(".mkv"), final)
        self.assertLessEqual(len(cmds), 3)

    def test_the_exact_cut_aims_at_its_input_s_bitrate(self):
        part = self.picture("libx264")
        rec = Recorder()
        with mock.patch.object(tools, "run", rec):
            assemble.assemble([part], [], os.path.join(self.work, "out"), 0.5, 1.5, True,
                              convert=True, encoder="h264_nvenc")
        cmd = rec.cmds[0]
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "h264_nvenc")
        self.assertEqual(cmd[cmd.index("-b:v") + 1],
                         f"{assemble.encoders.target_kbps('h264', contents.bitrate_kbps(part))}k")

    def test_an_mp4_read_with_a_codec_players_cannot_play_is_not_kept(self):
        real = assemble.contents.tracks
        with mock.patch.object(assemble.contents, "tracks", side_effect=lambda p: [
                ("v", "vp9", "")] if p.endswith(".mp4") else real(p)):
            final, _note = self.save(self.picture("libx264"))
        self.assertTrue(final.endswith(".mkv"), final)
        self.assertEqual(sorted(os.listdir(self.work)), ["out.mkv", "v-libx264.ts"])


if __name__ == "__main__":
    unittest.main()
