"""On the app side: a download the user started in
Firefox, handed over by extension 0.6.0 (`download.offer`, F2-6):

- the protocol check: like a file.request (http/https only, no
  credentials in the address, caps) plus a safe `offer_id`;
- the welcome lists "takeover"; an offer is acked and reaches the window;
  a headless app answers no (Firefox keeps the download);
- the offer's answer goes to the browser ONCE: `download.taken` or
  `download.release` with the extension's offer id;
- the file job's first request decides: it worked -> taken; a
  one-time link the site refuses -> released (Firefox resumes its copy) and
  the job needs a fresh link with a plain message; the window's No ->
  released.
The extension's side is tests_js/takeover.test.js."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import file_jobs  # noqa: E402
from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.ipc import protocol  # noqa: E402
from app.ipc.file_requests import FileRequests  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from fixtures.file_site import FileSite  # noqa: E402
from test_size_before_start import Client  # noqa: E402

URL = "https://files.example.invalid/dl/tool.zip"


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def offer(**kw):
    msg = {"v": 2, "type": "download.offer", "id": "d1", "offer_id": "lq3-101", "url": URL,
           "page": "https://page.example.invalid/", "referrer": "https://page.example.invalid/",
           "capture": {"headers": {"Cookie": "session=invented"}, "userAgent": "agent"},
           "suggestedName": "tool.zip", "mime": "application/zip", "totalBytes": 3000000}
    msg.update(kw)
    return msg


def wait_for(cond, timeout=30.0, pump=None):
    end = time.time() + timeout
    while time.time() < end:
        if pump is not None:
            pump()
        if cond():
            return True
        time.sleep(0.01)
    return False


class ProtocolTest(unittest.TestCase):
    def test_a_good_offer_passes(self):
        self.assertEqual(protocol.check(offer()), "download.offer")

    def test_bad_offers_are_refused(self):
        bad = [dict(offer_id=None), dict(offer_id=""), dict(offer_id="a" * 65),
               dict(offer_id="x y"), dict(offer_id=5), dict(url="blob:https://p.invalid/1"),
               dict(url="data:application/zip;base64,AA"), dict(url="file:///etc/passwd"),
               dict(url="https://user:pw@files.example.invalid/x"), dict(totalBytes="lots"),
               dict(capture={"headers": {"Cookie": 5}})]
        for change in bad:
            with self.subTest(change=str(change)[:60]):
                with self.assertRaises(protocol.ProtocolError):
                    protocol.check(offer(**change))


class AnswerOnceTest(unittest.TestCase):
    def test_the_answer_goes_to_the_browser_once(self):
        got, said = [], []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        self.assertTrue(FileRequests().offer(offer(), signals, answer=said.append))
        item = got[0]
        self.assertTrue(item.takeover)
        item.settle(True)
        item.settle(False)
        self.assertEqual(said, [True])

    def test_a_right_click_offer_settles_nothing(self):
        got = []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        FileRequests().offer(dict(offer(), type="file.request"), signals)
        self.assertFalse(got[0].takeover)
        got[0].settle(True)          # a no-op


class SocketTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-takeover-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.engine.shutdown)
        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.offers = []
        self.app.signals.file_requested.connect(self.offers.append)

    def client(self):
        c = Client(Path(self.work) / "s.sock", version="0.6.0")
        self.addCleanup(c.close)
        return c

    def test_welcome_lists_takeover_and_an_offer_is_answered_by_its_settle(self):
        c = self.client()
        welcome = c.read(lambda m: m.get("type") == "welcome")
        self.assertIn("takeover", welcome["config"]["features"])
        c.send(offer())
        ack = c.read(lambda m: m.get("re") == "d1")
        self.assertEqual((ack["type"], ack["ok"]), ("ack", True))
        self.assertTrue(wait_for(lambda: self.offers, 5, self.qt.processEvents))
        self.offers[0].settle(False)
        told = c.read(lambda m: m.get("type") in ("download.taken", "download.release"))
        self.assertEqual((told["type"], told["offer_id"]), ("download.release", "lq3-101"))

    def test_a_headless_app_answers_no(self):
        self.server.headless = True
        c = self.client()
        c.read(lambda m: m.get("type") == "welcome")
        c.send(offer())
        self.assertFalse(c.read(lambda m: m.get("re") == "d1")["ok"])


class HandOverTest(unittest.TestCase):
    """The file job's first request decides."""

    @classmethod
    def setUpClass(cls):
        cls.site = FileSite({"small.bin": 300_000}).start()

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-handover-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.engine, self.settings = make_engine(self, self.work)

    def run_job(self, path):
        said = []
        url = self.site.url(path)
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.settings.output_dir)
        job.on_handover = said.append
        self.engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in (states.DONE, states.FAILED,
                                                       states.NEEDS_LINK), 60), job.state)
        return job, said

    def test_a_working_first_request_takes_the_download(self):
        job, said = self.run_job("/f/small.bin")
        self.assertEqual(job.state, states.DONE, job.error)
        self.assertEqual(said, [True])

    def test_a_one_time_link_goes_back_to_firefox_and_needs_a_link(self):
        self.site.reset_once()
        __import__("requests").get(self.site.url("/once/small.bin"))   # Firefox's use
        job, said = self.run_job("/once/small.bin")
        self.assertEqual(said, [False])
        self.assertIn(job.state, (states.NEEDS_LINK, states.FAILED))
        self.assertIn("Firefox keeps its own download", job.error)


    def test_a_job_that_never_makes_its_first_request_gives_the_download_back(self):
        # Quit has begun, the job is cancelled without a plan
        self.engine.refuse_new_work()
        said = []
        url = self.site.url("/f/small.bin")
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.settings.output_dir)
        job.on_handover = said.append
        self.engine.submit(job)
        self.assertEqual(job.state, states.CANCELLED)
        self.assertEqual(said, [False])
        self.engine.remove(job.id)
        self.assertEqual(said, [False], "answered once")

    def test_removing_a_job_before_it_answered_gives_the_download_back(self):
        said = []
        url = self.site.url("/f/small.bin")
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.settings.output_dir)
        job.on_handover = said.append
        self.engine.refuse_new_work()
        self.engine.submit(job)
        self.assertEqual(said, [False])
        job.on_handover = said.append      # as if it had not been answered yet
        self.engine.remove(job.id)
        self.assertEqual(said, [False, False])

    def test_a_failure_after_the_probe_gives_the_download_back(self):
        # "taken" only once the part file exists; a folder that
        # cannot be made releases the download
        said = []
        url = self.site.url("/f/small.bin")
        blocked = Path(self.work) / "blocked"
        blocked.write_text("a file where the folder should be")
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url), out_dir=str(blocked))
        job.on_handover = said.append
        self.engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in (states.FAILED, states.DONE), 30), job.state)
        self.assertEqual(job.state, states.FAILED)
        self.assertEqual(said, [False])


class SettleOnceTest(unittest.TestCase):
    """A job's answer is taken once, under a lock."""

    def test_the_job_answer_is_given_once(self):
        from app.core.job import settle_handover
        said = []
        job = SimpleNamespace(on_handover=None)
        offer_answer = said.append
        settle_handover(job, False)                 # nothing pending: nothing said
        job.on_handover = offer_answer
        settle_handover(job, False)
        settle_handover(job, True)
        self.assertEqual(said, [False])


if __name__ == "__main__":
    unittest.main()
