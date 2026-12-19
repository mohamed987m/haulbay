"""Exact cut with a separate audio track must seek BOTH inputs.

A 1 kHz tone is placed at a known source time; after an exact cut that starts
at that time, the tone must land at ~0 s of the output. With the seek applied
only to the video input the tone stays ~rel0 seconds in (out of sync).
"""

import array
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.media import assemble, tools
from helpers import cpu_encoder  # noqa: E402

MARKER_AT = 4.0
DURATION = 12.0
TRIM_START = MARKER_AT
TRIM_END = 10.0
RATE = 8000


def ffmpeg():
    return tools.find_tool("ffmpeg")


def build_fixture(work: str) -> tuple[str, str]:
    tools.run([
        "-y", "-f", "lavfi", "-i",
        f"testsrc2=size=160x120:rate=10:duration={DURATION}",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "20",
        "-pix_fmt", "yuv420p", os.path.join(work, "v.mp4"),
    ], timeout=120)
    # a pure tone between 4.0s and 4.5s, silence everywhere else
    tools.run([
        "-y", "-f", "lavfi", "-i",
        f"sine=frequency=1000:sample_rate=44100:duration={DURATION}",
        "-af", f"volume=eval=frame:volume='if(between(t,{MARKER_AT},{MARKER_AT + 0.5}),1,0)'",
        "-c:a", "aac", os.path.join(work, "a.m4a"),
    ], timeout=120)
    return os.path.join(work, "v.mp4"), os.path.join(work, "a.m4a")


def first_tone_time(path: str) -> float | None:
    """Time of the first non-silent 50 ms block in the extracted audio."""
    raw = subprocess.run(
        [ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", path,
         "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"],
        capture_output=True, timeout=180).stdout
    step = RATE // 20  # 50 ms
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) - (len(raw) % 2)])
    limit = 2000  # amplitudes near full scale for a 1 kHz sine at volume 1
    for i in range(0, len(samples) - step, step):
        block = samples[i:i + step]
        if block and max(abs(s) for s in block) > limit:
            return i / RATE
    return None


def media_duration(path: str) -> float:
    out = subprocess.run(
        [ffmpeg(), "-hide_banner", "-i", path], capture_output=True, text=True,
        timeout=180).stderr
    import re

    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


@unittest.skipUnless(ffmpeg(), "ffmpeg not found")
class MkvFallbackTest(unittest.TestCase):
    """When the .mp4 copy fails,
    the streams are COPIED into .mkv (fast, lossless); a re-encode is the
    last step only. A failed attempt leaves no file behind."""

    def test_mkv_copy_first_then_reencode(self):
        from unittest import mock
        work = tempfile.mkdtemp(prefix="hb-mkv-")
        self.addCleanup(shutil.rmtree, work, True)
        seg = os.path.join(work, "v.seg")
        open(seg, "wb").close()
        calls = []

        def run(args, cancel=None):
            out = args[-1]
            calls.append((os.path.splitext(out)[1], "libx264" in args))
            open(out, "wb").close()
            if len(calls) < 3:
                raise tools.MediaToolsError("codec does not fit")
        with mock.patch.object(tools, "ffmpeg_available", return_value=True), \
                mock.patch.object(tools, "run", side_effect=run):
            # the re-encode only with an encoder (tests: the CPU's)
            out, _note = assemble.assemble([seg], [], os.path.join(work, "out"),
                                           None, None, exact=False,
                                           encoder=cpu_encoder(self))
        self.assertEqual(calls, [(".mp4", False), (".mkv", False), (".mkv", True)])
        self.assertEqual(out, os.path.join(work, "out.mkv"))
        self.assertFalse(os.path.exists(os.path.join(work, "out.mp4")), "a failed try left a file")


class ExactCutSyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-sync-")
        cls.video, cls.audio = build_fixture(cls.work)

    @classmethod
    def tearDownClass(cls):
        import shutil

        shutil.rmtree(cls.work, ignore_errors=True)

    def test_separate_audio_marker_lands_at_the_cut(self):
        encoder = cpu_encoder(self)     # the exact cut needs an encoder
        out_base = os.path.join(self.work, "out")
        box = {}

        def run_assemble():
            try:
                box["value"] = assemble.assemble(
                    [self.video], [self.audio], out_base,
                    trim_start=TRIM_START, trim_end=TRIM_END, exact=True,
                    encoder=encoder)
            except BaseException as e:  # noqa: BLE001 - surfaced below
                box["error"] = e

        worker = threading.Thread(target=run_assemble, daemon=True)
        worker.start()
        worker.join(150)
        self.assertFalse(worker.is_alive(),
                         "assemble() hung: exact mode with a separate audio track "
                         "never finished (the seek is applied to only one input)")
        self.assertNotIn("error", box, f"assemble raised: {box.get('error')}")
        final, note = box["value"]
        self.assertTrue(os.path.isfile(final), final)
        self.assertAlmostEqual(media_duration(final), TRIM_END - TRIM_START,
                               delta=0.8)
        tone = first_tone_time(final)
        self.assertIsNotNone(tone, "the sync marker disappeared from the output")
        self.assertLessEqual(abs(tone), 0.4,
                             f"audio is out of sync: marker at {tone:.3f}s instead of ~0")


if __name__ == "__main__":
    unittest.main()
