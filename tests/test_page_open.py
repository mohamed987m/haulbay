"""The page's button on a page where the add-on
caught nothing sends `page.open` (the tab's address and title, no cookie);
the app checks it like any untrusted message, lists "pagereader" in its
welcome, answers at once and hands the address to the window (Add link's
page path). Without a window (--no-ui) it says so."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.ipc import protocol  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from test_size_before_start import Client  # noqa: E402

PAGE = "https://site.example.invalid/watch?v=abc"


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def page_open(**kw):
    msg = {"v": 2, "type": "page.open", "id": "p1", "page": {"url": PAGE, "title": "A video"}}
    msg.update(kw)
    return msg


class ProtocolTest(unittest.TestCase):
    def test_a_good_page_open_passes(self):
        self.assertEqual(protocol.check(page_open()), "page.open")
        self.assertEqual(protocol.check(page_open(page={"url": PAGE})), "page.open")

    def test_bad_page_opens_are_refused(self):
        bad = [None, "x", {}, {"url": None}, {"url": "javascript:alert(1)"},
               {"url": "file:///etc/passwd"}, {"url": "https://user:pw@site.example.invalid/"},
               {"url": "https://site.example.invalid/" + "a" * 9000},
               {"url": PAGE, "title": 5}, {"url": PAGE, "title": "t" * 2000}]
        for page in bad:
            with self.subTest(page=str(page)[:60]):
                with self.assertRaises(protocol.ProtocolError):
                    protocol.check(page_open(page=page))


class SocketTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def start(self, headless=False):
        self.work = tempfile.mkdtemp(prefix="hb-pageopen-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.engine.shutdown)
        server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        server.headless = headless
        server.start()
        self.addCleanup(server.stop)
        self.pages = []
        self.app.signals.page_requested.connect(self.pages.append)
        c = Client(Path(self.work) / "s.sock", version="0.7.1")
        self.addCleanup(c.close)
        return c

    def test_welcome_lists_pagereader_and_the_page_reaches_the_window(self):
        c = self.start()
        welcome = c.read(lambda m: m.get("type") == "welcome")
        self.assertIn("pagereader", welcome["config"]["features"])
        c.send(page_open())
        ack = c.read(lambda m: m.get("re") == "p1")
        self.assertEqual((ack["type"], ack["ok"]), ("ack", True))
        end = time.time() + 5
        while not self.pages and time.time() < end:     # queued to the GUI thread
            self.qt.processEvents()
        self.assertEqual(self.pages, [PAGE])

    def test_the_addons_title_facts_are_logged(self):
        # where the add-on took the title from
        c = self.start()
        c.read(lambda m: m.get("type") == "welcome")
        with self.assertLogs("app.diag", "INFO") as logs:
            c.send(page_open(diag={"titleFrom": "tab", "tabTitle": True, "frameTitle": False}))
            c.read(lambda m: m.get("re") == "p1")
        self.assertIn("diag page open: title from=tab tab_title=set frame_title=empty",
                      [r.getMessage() for r in logs.records])

    def test_the_browsers_title_is_logged_by_its_shape(self):
        # the title the add-on sent, which the app does
        # not use, described by its shape; never the title or the address
        c = self.start()
        c.read(lambda m: m.get("type") == "welcome")
        with self.assertLogs("app.diag", "INFO") as logs:
            c.send(page_open())
            c.read(lambda m: m.get("re") == "p1")
            end = time.time() + 5
            # the shape line is written after the answer and the page signal,
            # on the server thread: wait for it too (it raced under a busy gate)
            while time.time() < end and not (self.pages and any(
                    "browser_title" in r.getMessage() for r in logs.records)):
                self.qt.processEvents()
        self.assertIn("diag page open: browser_title shape=words len=7 (not used)",
                      [r.getMessage() for r in logs.records])
        self.assertIn("diag page open: title from=unknown tab_title=unknown "
                      "frame_title=unknown", [r.getMessage() for r in logs.records])
        from app.support.report import scrub_report
        line = "diag page open: browser_title shape=words len=7 (not used)"
        self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                      computer="fakebox"), line)

    def test_without_a_window_it_says_so(self):
        c = self.start(headless=True)
        c.send(page_open())
        ack = c.read(lambda m: m.get("re") == "p1")
        self.assertFalse(ack["ok"])
        self.assertIn("Haulbay window", ack.get("message", ""))
        self.assertEqual(self.pages, [])


if __name__ == "__main__":
    unittest.main()
