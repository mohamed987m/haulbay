"""The fuse on every ffmpeg run (low priority, a thread
cap, one save at a time), "Convert to MP4" off by default, and re-encoding
only on a graphics chip that passed a 1 s test encode. Command lines are
checked with a recording stand-in for ffmpeg; the chip check with a fake
runner (no graphics chip is used by these tests)."""

import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.media import assemble, encoders, tools  # noqa: E402
from app.platform import spawn as priority  # noqa: E402
from helpers import sandbox_paths  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402


def fake_ffmpeg(folder: str, body: str) -> str:
    path = os.path.join(folder, "fake-ffmpeg")
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


class Work(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-fuse-")
        self.addCleanup(shutil.rmtree, self.work, True)


class PriorityTest(unittest.TestCase):
    @linux_only("nice and ionice, the Linux branch")
    def test_linux_puts_nice_and_idle_io_in_front_when_installed(self):
        with mock.patch.object(priority.shutil, "which", return_value="/bin/x"):
            self.assertEqual(priority.low_priority(["ffmpeg", "-i", "a"]),
                             ["nice", "-n", "10", "ionice", "-c", "3", "-t",
                              "ffmpeg", "-i", "a"])
        with mock.patch.object(priority.shutil, "which", return_value=None):
            self.assertEqual(priority.low_priority(["ffmpeg"]), ["ffmpeg"])

    def test_other_systems_are_unchanged_for_now(self):
        with mock.patch.object(priority, "SYSTEM", "win32"):
            self.assertEqual(priority.low_priority(["ffmpeg"]), ["ffmpeg"])


@linux_only("a fake ffmpeg written as a shell script")
class FuseRunTest(Work):
    def test_ffmpeg_runs_niced_with_a_thread_cap_before_the_output(self):
        exe = fake_ffmpeg(self.work, 'for last; do :; done\n'
                                     'echo "$(nice) $*" > "$last"')
        out = os.path.join(self.work, "o.mp4")
        with mock.patch.object(tools, "ffmpeg_path", return_value=exe):
            tools.run(["-y", "-i", "in", "-c", "copy", out], timeout=30)
        nice, *args = Path(out).read_text().split()
        if sys.platform.startswith("linux") and shutil.which("nice"):
            self.assertEqual(int(nice), min(19, os.nice(0) + 10))
        cap = str(max(1, (os.cpu_count() or 2) // 2))
        self.assertEqual(args[-3:], ["-threads", cap, out], "the cap is an output option")


class EncoderCheckTest(Work):
    """The 1 s test encode, its order, its timeout and its cache."""

    def setUp(self):
        super().setUp()
        sandbox_paths(self, cache=self.work)
        encoders.forget()
        self.addCleanup(encoders.forget)
        self.ffmpeg = fake_ffmpeg(self.work, "exit 0")
        self.tried = []

    def runner(self, passing=(), hangs=()):
        def run(cmd, **kw):
            self.assertEqual(kw.get("timeout"), encoders.TIMEOUT)
            enc = cmd[cmd.index("-c:v") + 1]
            dev = cmd[cmd.index("-vaapi_device") + 1] if "-vaapi_device" in cmd else ""
            self.tried.append(enc + (f"@{dev}" if dev else ""))
            if enc in hangs:
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            ok = enc in passing or f"{enc}@{dev}" in passing
            return subprocess.CompletedProcess(cmd, 0 if ok else 1)
        return run

    def linux(self, nodes=("/dev/dri/renderD128", "/dev/dri/renderD129")):
        return (mock.patch.object(encoders, "SYSTEM", "linux"),
                mock.patch.object(encoders.glob, "glob", return_value=list(nodes)))

    def test_the_first_chip_that_passes_in_order(self):
        p, g = self.linux()
        with p, g:
            found = encoders.check(self.ffmpeg, run=self.runner(
                passing={"h264_vaapi@/dev/dri/renderD129", "h264_qsv"}))
        self.assertEqual(found, "h264_vaapi@/dev/dri/renderD129")
        self.assertEqual(self.tried, ["h264_nvenc", "h264_vaapi@/dev/dri/renderD128",
                                      "h264_vaapi@/dev/dri/renderD129"],
                         "nvenc first; each render node of VA-API")
        self.assertEqual(encoders.known(self.ffmpeg), found)

    def test_none_passes_no_encoding(self):
        p, g = self.linux()
        with p, g:
            self.assertIsNone(encoders.check(self.ffmpeg, run=self.runner(
                hangs={"h264_nvenc"})))
        self.assertIsNone(encoders.known(self.ffmpeg))
        self.assertIn("No graphics chip", encoders.describe(None))

    def test_not_checked_yet_is_said_and_never_starts_a_check(self):
        self.assertIs(encoders.known(self.ffmpeg), False)
        self.assertIn("still checking", encoders.describe(False))
        self.assertIsNone(encoders.known(None))

    def test_an_answer_kept_for_the_old_settings_is_checked_again(self):
        # the settings changed (an average and a cap), so a chip
        # that passed the old fixed-quality test must pass the new one too
        import hashlib
        import json
        st = os.stat(self.ffmpeg)
        old = hashlib.sha256(f"{os.path.realpath(self.ffmpeg)}|{st.st_size}|"
                             f"{st.st_mtime_ns}".encode()).hexdigest()[:32]
        (Path(self.work) / encoders.CACHE_NAME).write_text(json.dumps({old: "h264_nvenc"}))
        p, g = self.linux()
        with p, g:
            self.assertIsNone(encoders.check(self.ffmpeg, run=self.runner()))
        self.assertIn("h264_nvenc", self.tried)

    def test_the_answer_is_kept_per_ffmpeg_and_read_back_after_a_restart(self):
        p, g = self.linux()
        with p, g:
            encoders.check(self.ffmpeg, run=self.runner(passing={"h264_nvenc"}))
            encoders.forget()                       # a new start of Haulbay
            self.tried.clear()
            self.assertEqual(encoders.check(self.ffmpeg, run=self.runner()), "h264_nvenc")
            self.assertEqual(self.tried, [], "read from the cache folder")
            time.sleep(0.01)
            Path(self.ffmpeg).write_text("#!/bin/sh\nexit 0\n# a newer ffmpeg\n")
            self.assertIsNone(encoders.check(self.ffmpeg, run=self.runner()),
                              "another ffmpeg is checked again")
            self.assertNotIn(self.work, (Path(self.work) / encoders.CACHE_NAME).read_text(),
                             "no path in the cache file")
            # review: "none passed" may be a busy moment: checked again at the next start
            encoders.forget()
            self.tried.clear()
            self.assertEqual(encoders.check(self.ffmpeg, run=self.runner(
                passing={"h264_nvenc"})), "h264_nvenc")
            self.assertEqual(self.tried, ["h264_nvenc"])
        self.assertIn("NVIDIA", encoders.describe("h264_nvenc"))

    def test_the_test_command(self):
        cmd = encoders.probe_command("ff", "h264_vaapi@/dev/dri/renderD129")
        self.assertEqual(cmd[:6], ["ff", "-hide_banner", "-loglevel", "error",
                                   "-vaapi_device", "/dev/dri/renderD129"])
        self.assertIn("testsrc2=size=1280x720:rate=30", cmd)
        self.assertEqual(cmd[cmd.index("-t") + 1], "1")
        self.assertEqual(cmd[-3:], ["-f", "null", "-"])


class Recorder:
    """tools.run stand-in: records each command and writes its output."""

    def __init__(self, fail=0):
        self.cmds, self.fail = [], fail

    def __call__(self, args, **kw):
        self.cmds.append(list(args))
        if len(self.cmds) <= self.fail:
            raise tools.MediaToolsError("ffmpeg could not finish the video: codec")
        Path(args[-1]).write_bytes(b"x")


class BitrateTest(unittest.TestCase):
    """A hand test: a 300 MB VP9 WebM became a 1.9 GB
    MP4. Every chip setting was a fixed quality with no bitrate limit; now an
    average from the source's own bitrate (times the codec's factor) and a
    cap."""

    def test_every_chip_gets_an_average_and_a_cap_never_a_fixed_quality(self):
        for choice in ("h264_nvenc", "h264_vaapi@/dev/dri/renderD128", "h264_qsv",
                       "h264_amf", "h264_mf"):
            args = encoders.output_args(choice, 2600)
            self.assertEqual(args[args.index("-b:v") + 1], "2600k", choice)
            self.assertEqual(args[args.index("-maxrate") + 1], "3900k", choice)
            for fixed in ("-qp", "-cq", "-global_quality", "-qp_i", "-rc_mode"):
                self.assertNotIn(fixed, args, choice)

    def test_the_target_follows_the_source_and_its_codec(self):
        self.assertEqual(encoders.target_kbps("vp9", 1700), 2125)     # x1.25
        self.assertEqual(encoders.target_kbps("hevc", 1700), 2125)
        self.assertEqual(encoders.target_kbps("av1", 1700), 2550)     # x1.5
        self.assertEqual(encoders.target_kbps("h264", 1700), 1700)
        self.assertEqual(encoders.target_kbps("mpeg2video", 1700), 1700)
        self.assertEqual(encoders.target_kbps("vp9", 100), 300)       # the floor
        self.assertEqual(encoders.target_kbps("h264", 90000), 20000)  # the ceiling
        self.assertEqual(encoders.target_kbps("vp9", None), encoders.UNKNOWN_KBPS)


class SaveCommandTest(Work):
    def parts(self, first=b"\x47" * 188):
        paths = []
        for i, data in enumerate((first, b"\x47" * 188)):
            paths.append(os.path.join(self.work, f"{i}.seg"))
            Path(paths[-1]).write_bytes(data)
        return paths

    def save(self, video, audio=(), rec=None, **kw):
        rec = rec or Recorder()
        with mock.patch.object(tools, "ffmpeg_available", return_value=True), \
                mock.patch.object(tools, "run", rec):
            final, note = assemble.assemble(video, list(audio),
                                            os.path.join(self.work, "out"),
                                            kw.pop("trim_start", None),
                                            kw.pop("trim_end", None),
                                            kw.pop("exact", False), **kw)
        return final, note, rec.cmds

    def test_off_writes_the_ts_with_one_light_copy(self):
        # a byte join kept a stitched stream's
        # timestamp restarts, so Off is now one copy into .ts, never a re-encode
        final, note, cmds = self.save(self.parts(), convert=False)
        self.assertEqual((os.path.splitext(final)[1], len(cmds)), (".ts", 1))
        self.assertIn("copy", cmds[0])
        self.assertNotIn("-c:v", cmds[0])
        self.assertIsNone(note)

    def test_off_copies_an_fmp4_stream_once_so_it_starts_at_zero(self):
        final, note, cmds = self.save(self.parts(b"\0\0\0\x18ftypiso6" + b"\0" * 12),
                                      convert=False)
        self.assertEqual((os.path.splitext(final)[1], len(cmds)), (".mp4", 1))
        self.assertIn("make_zero", cmds[0])
        self.assertNotIn("-c:v", cmds[0])
        self.assertIsNone(note)

    def test_off_with_a_separate_sound_track_is_one_light_copy(self):
        final, note, cmds = self.save(self.parts(), audio=self.parts(), convert=False)
        self.assertEqual(len(cmds), 1)
        self.assertIn("copy", cmds[0])
        self.assertTrue(final.endswith(".mp4"))
        self.assertIn("quick copy", note)

    def test_on_copies_into_mp4(self):
        final, _note, cmds = self.save(self.parts(), convert=True)
        self.assertTrue(final.endswith(".mp4"))
        self.assertEqual(len(cmds), 1)
        self.assertNotIn("-c:v", cmds[0])

    def test_no_chip_never_re_encodes(self):
        rec = Recorder(fail=5)
        final, note, _cmds = self.save(self.parts(), convert=True, rec=rec, encoder=None)
        self.assertEqual(len(rec.cmds), 2, "mp4 copy, mkv copy; no re-encode")
        self.assertFalse(any("libx264" in c for c in rec.cmds))
        # then the parts as they came, marked for later
        self.assertEqual((os.path.splitext(final)[1], note), (".ts", assemble.MARK_FAILED))

    def test_the_last_resort_repair_uses_the_chip(self):
        rec = Recorder(fail=2)
        final, _note, cmds = self.save(self.parts(), convert=True, rec=rec,
                                       encoder="h264_nvenc")
        self.assertEqual(cmds[2][cmds[2].index("-c:v") + 1], "h264_nvenc")
        self.assertTrue(final.endswith(".mkv"))

    def test_a_failing_exact_cut_is_tried_twice_not_three_times(self):
        rec = Recorder(fail=5)
        with self.assertRaises(tools.MediaToolsError):
            self.save(self.parts(), trim_start=2.0, trim_end=5.0, exact=True,
                      rec=rec, encoder="h264_nvenc")
        self.assertEqual([os.path.splitext(c[-1])[1] for c in rec.cmds], [".mp4", ".mkv"])

    def test_the_exact_cut_encodes_on_the_chip_never_with_libx264(self):
        _f, _n, cmds = self.save(self.parts(), audio=self.parts(), trim_start=2.0,
                                 trim_end=5.0, exact=True, convert=True,
                                 encoder="h264_vaapi@/dev/dri/renderD129")
        cmd = cmds[0]
        self.assertEqual(cmd[:3], ["-vaapi_device", "/dev/dri/renderD129", "-y"])
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "h264_vaapi")
        self.assertNotIn("libx264", cmd)


class CutPlanTest(unittest.TestCase):
    """Without a chip the exact cut becomes the fast cut, said on the row."""

    def test_the_table(self):
        plan = assemble.cut_plan
        self.assertEqual(plan("range", True, "h264_nvenc"), (True, True, None))
        exact, trim, note = plan("range", True, None)
        self.assertEqual((exact, trim), (False, False), "whole parts, as the fast cut")
        self.assertEqual(note, assemble.NO_CHIP)
        self.assertEqual(plan("range-full", True, None)[:2], (False, True),
                         "a whole video is cut by copy at keyframes")
        self.assertEqual(plan("range", False, None), (False, False, None))
        self.assertEqual(plan("range", True, False), (False, False, assemble.NOT_CHECKED),
                         "the check still running is said as such")
        self.assertEqual(plan("full", True, None), (False, False, None))


class OneSaveAtATimeTest(Work):
    def test_a_second_save_waits_and_says_so_and_cancel_ends_the_wait(self):
        from app.core.engine_shared import JobCancelled
        from app.core.job import Job, StreamInfo
        from app.hls.capture import Capture
        from helpers import make_engine

        engine, _s = make_engine(self, self.work)
        a, b = (Job(stream=StreamInfo(playlist_url=f"http://127.0.0.1/{n}.m3u8",
                                      is_master=False), capture=Capture(), id=n)
                for n in (1, 2))
        b.note = "an earlier note"
        seen = {}

        def second():
            try:
                with engine.one_save(b):
                    seen["ran"] = True
            except JobCancelled:
                seen["cancelled"] = True

        with engine.one_save(a):
            t = threading.Thread(target=second)
            t.start()
            deadline = time.monotonic() + 5
            while b.note != "Waiting to save" and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(b.note, "Waiting to save")
            b.cancel_flag.set()
            t.join(5)
        self.assertEqual(seen, {"cancelled": True})
        b.cancel_flag.clear()
        with engine.one_save(b):
            pass
        self.assertEqual(b.note, "an earlier note", "the note is given back")


class StartCheckTest(unittest.TestCase):
    """The chip check runs once at the real start, in the background; an App
    built by a test never runs it."""

    def test_the_start_runs_it_on_its_own_thread_only_with_ffmpeg(self):
        from app import main
        seen = []
        with mock.patch.object(tools, "find_tool", return_value="/x/ffmpeg"), \
                mock.patch.object(encoders, "check",
                                  side_effect=lambda f: seen.append(
                                      (f, threading.current_thread().name))):
            main.start_encoder_check().join(5)
        self.assertEqual(seen, [("/x/ffmpeg", "haulbay-encoders")])
        with mock.patch.object(tools, "find_tool", return_value=None):
            self.assertIsNone(main.start_encoder_check())

    def test_an_app_never_checks_by_itself(self):
        import app.context as context
        self.assertNotIn("encoders.check", Path(context.__file__).read_text())


if __name__ == "__main__":
    unittest.main()
