"""After a segfault in the suite: no Qt object of the app
may be destroyed on a worker thread. The crash dump showed a worker thread
inside garbage collection; a QObject whose last Python reference goes away
there is deleted there. Engine runners, the kept-parts scan and the
inspection worker hold the App (and so its signal bridge), and the page
probe holds the window's bridge. Here the garbage is collected on a worker
thread on purpose, and every destroyed QObject reports its thread."""

import gc
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def collect_on_a_worker_thread():
    t = threading.Thread(target=gc.collect, name="gc-worker")
    t.start()
    t.join()


class OwnershipTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-qt-owner-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.destroyed_on = []

    def watch(self, qobject):
        qobject.destroyed.connect(
            lambda *_: self.destroyed_on.append(threading.current_thread().name),
            Qt.DirectConnection)

    def test_the_app_bridge_is_never_destroyed_on_a_worker_thread(self):
        from app.context import App

        app = App()
        self.watch(app.signals)
        # the App's own kept-parts scan and a runner-like thread outlive it
        release = threading.Event()
        holder = threading.Thread(target=lambda a=app: release.wait(5), daemon=True)
        holder.start()
        del app
        gc.collect()
        release.set()
        holder.join(5)
        collect_on_a_worker_thread()
        self.qt.processEvents()
        self.assertEqual([n for n in self.destroyed_on if n != "MainThread"], [])

    def test_the_page_probe_bridge_goes_with_its_window_on_the_gui_thread(self):
        # the page probe thread holds this bridge: owned by the window, it is
        # deleted with the window, on the GUI thread - never when the probe
        # thread lets go of it
        from app.context import App
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        app = App()
        window = MainWindow(app, ExtensionServer(app, path=Path(self.work) / "s.sock"))
        bridge = window.page_bridge()
        self.watch(bridge)
        self.assertIs(bridge.parent(), window)
        window.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
        self.qt.processEvents()
        self.assertEqual(self.destroyed_on, ["MainThread"],
                         "the bridge outlived its window (a worker could delete it)")


if __name__ == "__main__":
    unittest.main()
