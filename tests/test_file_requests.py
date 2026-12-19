"""The extension's `file.request` on the app side, and
the feature list in `welcome`:

- the protocol check refuses anything that is not a plain http(s) link or
  whose fields are not the right type or too long (the message is untrusted);
- the app's welcome lists "file"; an older extension (0.4.0) is welcomed as
  before; a file.request is acked and reaches the window; an app without a
  window (headless) answers ok False;
- at most 16 wait for the user's answer;
- a file job waiting for a fresh link takes a link with the same
  resource and size; another size is a new download."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from app import file_jobs  # noqa: E402
from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.ipc import protocol  # noqa: E402
from app.ipc.file_requests import FileRequests  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from test_size_before_start import Client  # noqa: E402

URL = "https://files.example.invalid/dl/report.pdf?token=invented"


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def request(**kw):
    msg = {"v": 2, "type": "file.request", "id": "f1", "url": URL,
           "page": "https://page.example.invalid/", "referrer": "https://page.example.invalid/",
           "capture": {"headers": {"Cookie": "a=b"}, "userAgent": "agent"},
           "suggestedName": "report.pdf", "mime": "application/pdf", "totalBytes": 1234,
           "etag": '"x"'}
    msg.update(kw)
    return msg


class ProtocolTest(unittest.TestCase):
    def test_a_good_request_passes(self):
        self.assertEqual(protocol.check(request()), "file.request")

    def test_bad_requests_are_refused(self):
        bad = [dict(url="javascript:alert(1)"), dict(url="file:///etc/passwd"), dict(url=None),
               dict(url="https://user:secret@files.example.invalid/x.bin"), dict(url="https:"),
               dict(url="https://x.invalid/" + "a" * 9000), dict(page=5), dict(totalBytes="lots"),
               dict(capture="cookie"), dict(capture={"headers": ["Cookie"]}),
               dict(capture={"headers": {"Cookie": 5}}),
               dict(capture={"headers": {f"H{i}": "v" for i in range(65)}}),
               dict(title=5), dict(title="t" * 9000)]      # the title is checked
        for change in bad:
            with self.subTest(change=str(change)[:60]):
                with self.assertRaises(protocol.ProtocolError):
                    protocol.check(request(**change))


class PiecesRequestTest(unittest.TestCase):
    """A file a site hands out only in pieces (the byte range in the
    address) comes with the piece size; the app checks it at the boundary."""

    PIECE = "https://files.example.invalid/v/Ab12/range/0-838879?k=1"

    def test_a_piece_size_is_checked_and_kept(self):
        self.assertEqual(protocol.check(request(url=self.PIECE, pieceSize=838880)), "file.request")
        # review: a piece size goes only with an address that holds a byte range
        with self.assertRaises(protocol.ProtocolError):
            protocol.check(request(pieceSize=838880))
        for bad in (100, 10 ** 9, "838880", True, 1.5, -1):
            with self.subTest(bad=bad):
                with self.assertRaises(protocol.ProtocolError):
                    protocol.check(request(url=self.PIECE, pieceSize=bad))
        got = []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        FileRequests().offer(request(url=self.PIECE, pieceSize=838880), signals)
        FileRequests().offer(request(), signals)
        self.assertEqual([o.piece_size for o in got], [838880, 0])


class PendingCapTest(unittest.TestCase):
    def test_at_most_sixteen_wait(self):
        got = []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        reqs = FileRequests()
        answers = [reqs.offer(request(), signals) for _ in range(17)]
        self.assertEqual(answers.count(True), 16)
        self.assertFalse(answers[-1])
        got[0].done()
        got[0].done()             # twice is harmless
        self.assertEqual(reqs.pending, 15)
        self.assertTrue(reqs.offer(request(), signals))

    def test_the_offer_keeps_only_what_the_window_needs(self):
        got = []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        FileRequests().offer(request(extra="ignored"), signals)
        offer = got[0]
        self.assertEqual((offer.url, offer.name, offer.total), (URL, "report.pdf", 1234))
        self.assertEqual(offer.headers, {"Cookie": "a=b"})
        self.assertFalse(hasattr(offer, "extra"))

    def test_the_offer_carries_the_page_title(self):
        # capped like the other texts; none is ""
        got = []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        FileRequests().offer(request(title="My Holiday Video"), signals)
        FileRequests().offer(request(title="t" * 5000), signals)
        FileRequests().offer(request(), signals)
        self.assertEqual([o.title for o in got],
                         ["My Holiday Video", "t" * protocol.MAX_TEXT, ""])

    def test_odd_totals_never_take_a_slot(self):
        got = []
        signals = SimpleNamespace(file_requested=SimpleNamespace(emit=got.append))
        reqs = FileRequests()
        self.assertFalse(reqs.offer(request(totalBytes="--5"), signals))
        self.assertEqual(reqs.pending, 0)
        for total in ("--5", "\u00b2", "9" * 40, True):
            with self.subTest(total=total):
                with self.assertRaises(protocol.ProtocolError):
                    protocol.check(request(totalBytes=total))

    def test_no_window_no_offer(self):
        self.assertFalse(FileRequests().offer(request(), SimpleNamespace()))


class SocketTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-filereq-")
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

    def client(self, version="0.5.0"):
        c = Client(Path(self.work) / "s.sock", version=version)
        self.addCleanup(c.close)
        return c

    def test_welcome_lists_file_and_a_request_reaches_the_window(self):
        c = self.client()
        welcome = c.read(lambda m: m.get("type") == "welcome")
        self.assertEqual(welcome["config"]["features"],
                         ["file", "sniff", "dash", "takeover", "pieces",
                          "pagereader"])
        c.send(request())
        ack = c.read(lambda m: m.get("re") == "f1")
        self.assertEqual((ack["type"], ack["ok"]), ("ack", True))
        import time
        end = time.time() + 5
        while not self.offers and time.time() < end:    # queued to the GUI thread
            self.qt.processEvents()
            time.sleep(0.01)
        self.assertTrue(self.offers and self.offers[0].url == URL)

    def test_the_addons_title_facts_are_logged(self):
        # a file request says whether the tab had a title
        c = self.client()
        c.read(lambda m: m.get("type") == "welcome")
        with self.assertLogs("app.diag", "INFO") as logs:
            c.send(request(title="Secret Page", diag={"titleFrom": "tab", "tabTitle": True}))
            c.read(lambda m: m.get("re") == "f1")
        self.assertEqual([r.getMessage() for r in logs.records],
                         ["diag file request: title from=tab tab_title=set"])

    def test_an_older_extension_is_still_welcomed(self):
        welcome = self.client("0.4.0").read(lambda m: m.get("type") == "welcome")
        self.assertIsNotNone(welcome)

    def test_a_headless_app_answers_no(self):
        self.server.headless = True
        c = self.client()
        c.read(lambda m: m.get("type") == "welcome")
        c.send(request())
        self.assertFalse(c.read(lambda m: m.get("re") == "f1")["ok"])

    def test_a_bad_request_gets_an_error_and_no_offer(self):
        c = self.client()
        c.read(lambda m: m.get("type") == "welcome")
        c.send(request(url="javascript:alert(1)"))
        err = c.read(lambda m: m.get("re") == "f1")
        self.assertEqual(err["type"], "error")
        self.assertEqual(self.offers, [])


class FileDialogTest(unittest.TestCase):
    """The ONE window for a file: its name and
    folder, both changeable, Download / Cancel; start/end is for videos only."""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def dialog(self, category="Video"):
        from app.ui.file_dialog import FileDialog
        dlg = FileDialog({"name": "x.bin", "total": 2048, "category": category}, "/nonexistent/x")
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_no_start_or_end_even_for_a_video_file(self):
        from PySide6.QtWidgets import QRadioButton
        dlg = self.dialog("Video")
        self.assertEqual(dlg.findChildren(QRadioButton), [])
        self.assertEqual(dlg.name_edit.text(), "x.bin")
        texts = " ".join(w.text() for w in dlg.findChildren(QLabel))
        self.assertIn("2.0 KiB", texts)
        self.assertIn("/nonexistent/x", texts)

    def test_the_remember_box_names_the_category(self):
        # "Remember this as the <category> location", off by default
        self.assertEqual(self.dialog("Video").remember_check.text(), "Remember this as the video location")
        box = self.dialog("Documents").remember_check
        self.assertEqual(box.text(), "Remember this as the documents location")
        self.assertFalse(box.isChecked())

    def test_the_name_and_folder_as_shown(self):
        # the window also says whether "Add to queue" was pressed
        self.assertEqual(self.dialog().accept_with(),
                         {"mode": "full", "name": "", "folder": "", "to_queue": None})

    def test_a_changed_name_and_folder(self):
        self.assertEqual(self.dialog().accept_with(name="mine.bin", folder="/nonexistent/y"),
                         {"mode": "full", "name": "mine.bin", "folder": "/nonexistent/y",
                          "to_queue": None})

    def test_an_empty_name_is_refused(self):
        dlg = self.dialog()
        self.assertIsNone(dlg.accept_with(name="  "))
        self.assertIn("name", dlg.hint.text())

    def test_cancel_gives_no_choice(self):
        dlg = self.dialog()
        dlg.reject()
        self.assertIsNone(dlg.choice)


class WaitingJobTest(unittest.TestCase):
    def job(self, url, state, total):
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url), out_dir="/nonexistent")
        job.state, job.size_estimate = state, total
        return job

    def test_a_fresh_link_with_the_same_resource_and_size_continues_the_job(self):
        waiting = self.job("https://files.example.invalid/dl/report.pdf?token=old", states.NEEDS_LINK, 1234)
        other = self.job("https://files.example.invalid/dl/other.pdf", states.NEEDS_LINK, 1234)
        self.assertIs(file_jobs.waiting_job([other, waiting], URL, 1234), waiting)
        self.assertIsNone(file_jobs.waiting_job([waiting], URL, 999), "another size is another file")
        waiting.state = states.CANCELLED
        self.assertIsNone(file_jobs.waiting_job([waiting], URL, 1234))

    def test_cookies_go_only_to_the_file_host(self):
        cap = file_jobs.browser_capture(URL, {"Cookie": "a=b"}, "agent", "https://page.example.invalid/")
        self.assertIn("Cookie", cap.replay(URL))
        self.assertNotIn("Cookie", cap.replay("https://cdn.example.invalid/x"))
        self.assertEqual(cap.replay(URL)["Referer"], "https://page.example.invalid/")


if __name__ == "__main__":
    unittest.main()
