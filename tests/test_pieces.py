"""A file a site hands out only in
pieces, the byte range written into the address, each piece a small answer
of its own (200, its own length, no Range header). The app builds each
piece's address, and the end of the file is proven: a shorter piece, or the
end of an MP4's top-level boxes followed by a refused piece. Never a
cut-off file saved as complete. Local fixtures only."""

import http.server
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandboxed_xdg  # noqa: E402
from app import file_jobs  # noqa: E402
from app.core import states  # noqa: E402
from app.files import piece_address, pieces, probe as fprobe  # noqa: E402
from app.media import tools  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.store.links import LinkStore  # noqa: E402

PIECE = 64 * 1024


def box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", 8 + len(body)) + kind + body


# MP4-shaped boxes around junk (the box rules; a body no player reads)
FAKE_MP4 = (box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2") + box(b"mdat", os.urandom(300_000))
            + box(b"moov", os.urandom(5_000)))
# a hand test: a site that sends the video scrambled for its own player
SCRAMBLED = os.urandom(200_000)
# a start that is no video kind but not random either (an unknown format)
UNKNOWN = b"HBAY unknown kind\x00" * 12_000
MP4 = PLAIN = b""       # real videos, made in setUpModule (moov after mdat; an MPEG-TS)
FILES: dict = {}


class PiecesHandler(http.server.BaseHTTPRequestHandler):
    """/<mode>/v/Ab12/range/<a>-<b>: "short" sends the short rest at the end,
    "mp4" and "plain416" refuse a range past the end (416). Every mode
    refuses a Range header (400), as a site that cuts by address may."""
    asked: list = []

    def do_GET(self):
        m = (re.fullmatch(r"/(\w+)/v/Ab12/range/(\d+)-(\d+)(\?.*)?", self.path)
             or re.fullmatch(r"/(q)/v/Ab12\?k=1&range=(\d+)-(\d+)", self.path))
        if self.headers.get("Range") or not m or m.group(1) not in FILES:
            return self._answer(400, b"")
        mode = m.group(1)
        data, a, b = FILES[mode], int(m.group(2)), int(m.group(3))
        self.asked.append((a, b))
        if mode == "same":                       # ignores the range: always the start
            return self._answer(200, data[:b - a + 1])
        if mode == "nohead" and b - a + 1 < 1024 and b != len(data) - 1:
            return self._answer(416, b"")       # refuses a tiny ask (a box header)
        if mode not in ("short", "nolen", "q") and b >= len(data):
            return self._answer(416, b"")
        self._answer(200, data[a:b + 1] if a < len(data) else b"", length=mode != "nolen")

    def _answer(self, status, body, length=True):
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Disposition", "attachment")
        if length:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def setUpModule():
    global _sandbox, MP4, PLAIN
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()
    ffmpeg = tools.find_tool("ffmpeg")
    if not ffmpeg:
        raise AssertionError("ffmpeg is needed (the gate never skips)")
    work = tempfile.mkdtemp(prefix="hb-pieces-src-")
    try:
        for name in ("src.mp4", "src.ts"):
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                            "testsrc=size=320x240:rate=25", "-t", "6", "-c:v", "libx264",
                            "-preset", "ultrafast", "-b:v", "1M", "-pix_fmt", "yuv420p",
                            os.path.join(work, name)], check=True, timeout=120)
        MP4 = Path(work, "src.mp4").read_bytes()
        PLAIN = Path(work, "src.ts").read_bytes()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    assert len(MP4) > 3 * PIECE and len(MP4) % PIECE and len(PLAIN) % PIECE, (len(MP4), len(PLAIN))
    FILES.update({"mp4": MP4, "short": PLAIN, "plain416": PLAIN, "nohead": MP4, "nolen": PLAIN,
                  "same": PLAIN, "q": PLAIN, "scrambled": SCRAMBLED, "junkmp4": FAKE_MP4,
                  "unknown": UNKNOWN})


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class AddressTest(unittest.TestCase):
    def test_the_range_is_rewritten_where_it_sits(self):
        self.assertEqual(piece_address.piece_url("https://h.invalid/v/Ab12/range/0-65535?k=1", 65536, 131071),
                         "https://h.invalid/v/Ab12/range/65536-131071?k=1")
        self.assertEqual(piece_address.piece_url("https://h.invalid/v/bytes=0-9", 10, 19),
                         "https://h.invalid/v/bytes=10-19")
        self.assertEqual(piece_address.piece_url("https://h.invalid/q/Ab12?k=2&range=0-1023&x=y", 1024, 2047),
                         "https://h.invalid/q/Ab12?k=2&range=1024-2047&x=y")
        self.assertTrue(piece_address.is_pieced("https://h.invalid/v/Ab12/range/0-65535"))
        for plain in ("https://h.invalid/v/movie.mp4", "https://h.invalid/a/2019-2020x", "nonsense"):
            with self.subTest(plain=plain):
                self.assertFalse(piece_address.is_pieced(plain))

    def test_p1_random_start_tells_encrypted_bytes_from_an_unknown_format(self):
        self.assertTrue(fprobe.random_start(SCRAMBLED[:1024]))
        self.assertFalse(fprobe.random_start(UNKNOWN[:1024]))
        self.assertFalse(fprobe.random_start(MP4[:1024]))           # a real video's start
        self.assertFalse(fprobe.random_start(SCRAMBLED[:100]))    # too short to tell

    def test_the_mp4_boxes_tell_where_the_file_ends(self):
        work = tempfile.mkdtemp(prefix="hb-boxes-")
        self.addCleanup(shutil.rmtree, work, True)
        path = os.path.join(work, "x.part")
        Path(path).write_bytes(FAKE_MP4)
        ftyp = 24
        self.assertEqual(pieces.boxes_end(path, len(FAKE_MP4)), len(FAKE_MP4))
        self.assertEqual(pieces.boxes_end(path, PIECE), ftyp + 8 + 300_000)   # inside mdat
        Path(path).write_bytes(SCRAMBLED)
        self.assertIsNone(pieces.boxes_end(path, len(SCRAMBLED)))


class PiecedJobTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), PiecesHandler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-pieces-")
        self.addCleanup(shutil.rmtree, self.work, True)
        # Convert to MP4 off: the saved bytes are compared with the site's as they came
        self.engine, self.settings = make_engine(self, self.work, cfg.Settings(
            output_dir=os.path.join(self.work, "out"), convert_mp4=False))
        PiecesHandler.asked = []

    def run_job(self, mode, title="Ep 22", url=None, timeout=60):
        # the add-on sends the newest piece it saw, not piece 0
        url = url or f"{self.base}/{mode}/v/Ab12/range/{2 * PIECE}-{3 * PIECE - 1}?k=1"
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.settings.output_dir, name_title=title,
                                     piece_size=PIECE)
        self.engine.submit(job)
        end = time.time() + timeout
        while job.state not in (states.DONE, states.FAILED, states.NEEDS_LINK) and time.time() < end:
            time.sleep(0.02)
        return job

    def test_a_short_last_piece_ends_the_file(self):
        job = self.run_job("short")
        self.assertEqual(job.state, states.DONE, job.error)
        self.assertEqual(Path(job.path).read_bytes(), PLAIN)
        self.assertEqual(Path(job.path).name, "Ep 22.ts")

    def test_an_mp4_ends_where_its_boxes_end(self):
        job = self.run_job("mp4")
        self.assertEqual(job.state, states.DONE, job.error)
        self.assertEqual(Path(job.path).read_bytes(), MP4)
        self.assertEqual(Path(job.path).name, "Ep 22.mp4")
        # the end: a normal piece and then a box header, both refused, after the moov box
        self.assertEqual(PiecesHandler.asked[-1], (len(MP4), len(MP4) + 7))

    def test_hand_test_3_scrambled_pieces_are_refused_at_once(self):
        # piece 0 shows no known video kind: nothing more is asked, nothing saved
        job = self.run_job("scrambled")
        self.assertEqual(job.state, states.FAILED)
        # random bytes where a video starts are said to be encrypted
        self.assertIn("sends the video encrypted", job.error)
        self.assertEqual(PiecesHandler.asked, [(0, PIECE - 1)])
        self.assertEqual([p.name for p in Path(self.settings.output_dir).iterdir()
                          if not p.name.endswith(".part")], [])

    def test_p1_an_unknown_start_that_is_not_random_is_not_called_encrypted(self):
        job = self.run_job("unknown")
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("no video kind Haulbay knows", job.error)
        self.assertNotIn("encrypted", job.error)
        self.assertEqual(PiecesHandler.asked, [(0, PIECE - 1)])
        self.assertEqual([p.name for p in Path(self.settings.output_dir).iterdir()
                          if not p.name.endswith(".part")], [])

    def test_hand_test_3_a_joined_file_no_player_reads_is_not_done(self):
        # the boxes are right, the body is junk: ffprobe finds no track
        job = self.run_job("junkmp4")
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("no video or audio", job.error)
        self.assertEqual([p.name for p in Path(self.settings.output_dir).iterdir()
                          if not p.name.endswith(".part")], [])

    def test_review_a_refused_box_header_is_no_end_before_the_moov_box(self):
        # the site refuses the 8-byte ask at the end of mdat; moov still follows
        job = self.run_job("nohead")
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("before the end of the file", job.error)

    def test_review_a_short_piece_without_a_length_is_no_end(self):
        job = self.run_job("nolen")
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("before the end of the file", job.error)

    def test_review_a_site_that_ignores_the_range_is_refused(self):
        job = self.run_job("same", timeout=10)
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("same bytes", job.error)

    def test_review_a_range_in_a_query_value(self):
        job = self.run_job("q", url=f"{self.base}/q/v/Ab12?k=1&range=0-65535")
        self.assertEqual(job.state, states.DONE, job.error)
        self.assertEqual(Path(job.path).read_bytes(), PLAIN)

    def test_review_the_title_name_is_recorded_for_a_restart(self):
        # an unfinished job keeps its link file (principle 2) with the chosen name
        job = self.run_job("plain416")
        self.assertEqual(job.state, states.FAILED)
        self.assertEqual((self.engine.links.load(job.id) or {}).get("name"), "Ep 22")

    def test_an_unproven_end_saves_nothing(self):
        job = self.run_job("plain416")
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("before the end of the file", job.error)
        # only the kept .part (principle 6), never a finished file
        self.assertEqual([p.name for p in Path(self.settings.output_dir).iterdir()
                          if not p.name.endswith(".part")], [])

    def test_the_window_names_a_pieced_file_after_the_page(self):
        url = f"{self.base}/mp4/v/Ab12/range/0-65535"
        info = file_jobs.offer_info(url, "", 0, "application/octet-stream", "Ep 22", pieced=True)
        self.assertEqual(info["name"], "Ep 22")
        self.assertEqual(file_jobs.offer_info(url, "", 0, "", "", pieced=True)["name"], "video")

    def test_a_fresh_piece_address_refreshes_the_waiting_job(self):
        url = f"{self.base}/mp4/v/Ab12/range/0-65535?k=1"
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.settings.output_dir, piece_size=PIECE)
        job.state = states.NEEDS_LINK
        fresh = f"{self.base}/mp4/v/Ab12/range/655360-720895?k=2"
        self.assertIs(file_jobs.waiting_job([job], fresh), job)

    def test_a_plain_address_is_no_pieced_file(self):
        with self.assertRaises(ValueError):
            file_jobs.new_file_job(f"{self.base}/v/movie.mp4", capture=file_jobs.capture_for(self.base),
                                   out_dir=self.settings.output_dir, piece_size=PIECE)

    def test_the_link_file_keeps_the_piece_size(self):
        url = f"{self.base}/mp4/v/Ab12/range/0-65535"
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.settings.output_dir, piece_size=PIECE)
        job.id = 7
        store = LinkStore(os.path.join(self.work, "links"))
        store.save(job)
        again = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                       out_dir=self.settings.output_dir)
        again.id = 7
        self.assertTrue(store.apply(again))
        self.assertEqual(again.stream.piece_size, PIECE)


if __name__ == "__main__":
    unittest.main()
