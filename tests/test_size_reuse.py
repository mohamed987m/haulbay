"""Size reuse with the real engine and windows: the parts the
Download window measured for the chosen quality are reused by the download
(never fetched twice: the site's request log), and no declared rate x
duration appears in the quality list, the form or the row while the size
is measured. Real SignedHlsSite (ffmpeg-built stream, signed and
re-signed URLs, a refused HEAD) and the real JobEngine / DownloadDialog."""

import collections
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402

from app.context import App  # noqa: E402
from app.core import stream_size  # noqa: E402
from app.hls import audio, fetch, playlist  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import tools  # noqa: E402
from app.ui import view_model as vm  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
TAB = "/hop/a/en"


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def wait_for(cond, timeout=60.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ReuseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.content_dir = tempfile.mkdtemp(prefix="sg-reuse-site-")
        cls.content = build_content(cls.content_dir, seconds=40, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.content_dir, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-reuse-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.site = SignedHlsSite(self.content, variable_sizes=True, head="refuse",
                                  bandwidth_factor=3.0, average_factor=2.0).start()
        self.addCleanup(self.site.stop)
        h = self.site.capture_headers()
        self.capture = Capture(headers=dict(h), user_agent=h["User-Agent"],
                               origin_host="127.0.0.1")

    def chosen(self):
        """The variant and audio URIs the window would hand over."""
        url = self.site.master_url
        master = playlist.parse_playlist(
            fetch.fetch_playlist(url, self.capture.replay(url)), url)
        variant = max(master.variants, key=lambda v: v.bandwidth or 0)
        rend, _r, _w = audio.choose_variant_audio(
            master.renditions, variant, tab_playlists=[(self.site.playlist_origin + TAB, 9)],
            log_choice=False)
        return variant, rend

    def measured(self, service, variant, rend):
        got = []
        service.request(self.site.master_url, self.capture, got.append,
                        variant_uri=variant.uri, audio_uri=rend.uri)
        self.assertTrue(wait_for(lambda: got, 20))
        refined = []
        service.refine(self.site.master_url, self.capture, refined.append,
                       variant_uri=variant.uri, audio_uri=rend.uri)
        self.assertTrue(wait_for(lambda: refined, 20))
        return got[0], refined[0]

    def download(self, variant, parts, answer):
        engine, _s = make_engine(self, self.work)
        self.addCleanup(engine.shutdown)
        job = App.__new__(App).create_job(
            stream_url=self.site.master_url, capture=self.capture, mode="full",
            start=None, end=None, exact=False, quality="", title="Reuse video",
            filename_base="Reuse video", out_dir=os.path.join(self.work, "out"),
            page_url=self.site.page_url, is_master=True, variant_uri=variant.uri,
            tab_playlists=[(self.site.playlist_origin + TAB, 9)])
        job.size_estimate, job.size_quality = answer.total, answer.quality
        job.measured_parts, job.size_measured = parts, answer.sizes
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 90), job.state)
        self.assertEqual(job.state, "done", job.error)
        return job

    def media_gets(self):
        return collections.Counter(
            r.path for r in self.site.requests
            if r.path.startswith("/seg/") and "init-" not in r.path and not r.byte_range
            and r.status == 200)

    def test_measured_parts_are_reused_never_fetched_twice(self):
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db")
        service = stream_size.SizeService()
        variant, rend = self.chosen()
        answer, refined = self.measured(service, variant, rend)
        measured_before = sum(self.media_gets().values())
        self.assertGreater(measured_before, 4)
        parts = service.take_parts(self.site.master_url, [variant.uri, rend.uri])
        self.assertEqual(len(parts), measured_before)
        job = self.download(variant, parts, refined)
        twice = {p: n for p, n in self.media_gets().items() if n > 1}
        self.assertEqual(twice, {}, "parts fetched twice")
        self.assertGreaterEqual(job.segments_done, measured_before)
        self.assertEqual(job.size_reused, measured_before)   # the log's count
        # the measured total was close to what the parts really were
        real = self.site.raw_bytes(("v", "a"))
        self.assertLessEqual(abs(refined.total - real) / real, 0.10)
        self.assertEqual(list(Path(self.work).rglob("measure-*/*.seg")), [])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class NoDeclaredTextTest(unittest.TestCase):
    """The list, the form and the row: measuring..., then measured, never
    BANDWIDTH or AVERAGE-BANDWIDTH x duration (the site declares 3x and 2x
    the real rate)."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.qt = QApplication.instance() or QApplication([])
        cls.content_dir = tempfile.mkdtemp(prefix="sg-nodecl-site-")
        cls.content = build_content(cls.content_dir, seconds=20, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.content_dir, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-nodecl-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        self.site = SignedHlsSite(self.content, head="refuse", segment_delay=0.3,
                                  bandwidth_factor=3.0, average_factor=2.0).start()
        self.addCleanup(self.site.stop)

    def pump(self, cond, timeout=30.0):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False

    def declared(self):
        """Every text a declared rate x the duration would give (read from the
        site's own playlists, as the window read them)."""
        url = self.site.master_url
        h = self.site.capture_headers()
        master = playlist.parse_playlist(fetch.fetch_playlist(url, h), url)
        out = set()
        for v in master.variants:
            media = playlist.parse_playlist(fetch.fetch_playlist(v.uri, h), v.uri)
            seconds = media.duration
            for rate in (v.bandwidth, v.average_bandwidth):
                if rate:
                    for extra in (0, 64_000, 128_000):    # with an audio rate
                        n = int((rate + extra) * seconds / 8)
                        out |= {vm.human_size(n), vm.approx_size(n)}
        return out

    def test_list_form_and_row_show_measured_sizes_only(self):
        from app.ui.dialogs import DownloadDialog
        h = self.site.capture_headers()
        cap = Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")
        dlg = DownloadDialog(self.app, "An invented page title", [(self.site.master_url, cap)],
                             position=None)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(self.pump(lambda: dlg.probe_finished() and dlg.quality_list.count(), 60))
        texts = [dlg.quality_list.item(i).text() for i in range(dlg.quality_list.count())]
        self.assertTrue(any(vm.MEASURING in t for t in texts), texts)
        self.assertTrue(self.pump(lambda: all(
            vm.MEASURING not in dlg.quality_list.item(i).text()
            for i in range(dlg.quality_list.count())), 30))
        texts += [dlg.quality_list.item(i).text() for i in range(dlg.quality_list.count())]
        dlg.pick_current_quality()
        self.pump(lambda: not dlg.on_quality_step(), 5)
        texts.append(dlg.size_text())
        total, quality = dlg.size_estimate()
        self.assertTrue(total, texts)
        texts.append(vm.size_text(vm.RowFacts(job_id=1, state="downloading", bytes_done=0,
                                              size_estimate=total, size_quality=quality)))
        declared = self.declared()
        for text in texts:
            for number in declared:
                pattern = r"(?<![\d.])" + re.escape(number.lstrip("~")) + r"(?![\d.])"
                self.assertIsNone(re.search(pattern, text), (text, number))
        dlg.reject()
        self.assertEqual(list(Path(self.work).rglob("measure-*/*.seg")), [])
        # answers still in flight when the window closed start no
        # refinement and keep no part
        self.pump(lambda: False, 2.0)
        self.assertEqual(list(Path(self.work).rglob("measure-*/*.seg")), [])


if __name__ == "__main__":
    unittest.main()
