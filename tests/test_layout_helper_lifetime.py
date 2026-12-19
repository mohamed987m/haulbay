"""A window must not depend on a
separate Python helper object that overrides a Qt virtual (`eventFilter`).

When Python drops such a helper (the cycle collector clears the window's
attributes, or the window's Python side goes first) while Qt keeps the C++
object as the window's child, Qt still calls the override: PySide builds
an empty wrapper and the call fails ("Error calling Python override of
QObject::eventFilter(): ... no attribute") - in the c3 gate this ended in
a segmentation fault that took the whole suite down.

The child process drops every such helper reference of each dialog and the
main window, then shows, resizes and re-fonts them. It must exit cleanly
with no "Error calling Python override" on stderr.
"""

import os
import subprocess
import sys
import tempfile
import shutil
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import communicate_or_explain, sandboxed_xdg  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
_sandbox = None


def setUpModule():
    # the child inherits these XDG folders (never the real home)
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

CHILD = r"""
import faulthandler, gc, os, signal, sys
if hasattr(faulthandler, "register"):     # the stacks of a hang (no SIGUSR1 on Windows)
    faulthandler.register(signal.SIGUSR1, all_threads=True)
sys.path.insert(0, {root!r}); sys.path.insert(0, {tests!r})
from pathlib import Path
from types import SimpleNamespace
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QWidget
from app.platform import paths
ctx = paths.use_paths({work!r}); ctx.__enter__()
qt = QApplication([])
from app.context import App
from app.core.resume import ResumeInspection
from app.ipc.server import ExtensionServer
from app.ui.already_dialog import AlreadyDownloadedDialog
from app.ui.continue_dialog import ContinueDialog
from app.ui.main_window import MainWindow
from app.ui import settings as settings_module
from app.ui.settings import SettingsDialog
if {slow}:      # About's version lookup as slow as starting ffmpeg can be on Windows
    import time
    _lookup = settings_module.tool_versions
    settings_module.tool_versions = lambda: (time.sleep({slow}), _lookup())[1]

def drop_helpers(window):
    # a helper = a non-widget QObject whose Python class overrides eventFilter
    for name, value in list(vars(window).items()):
        if (isinstance(value, QObject) and not isinstance(value, QWidget)
                and "eventFilter" in vars(type(value))):
            delattr(window, name)
    gc.collect()

def exercise(window):
    window.show(); qt.processEvents()
    window.resize(window.width() + 40, window.height() + 40); qt.processEvents()
    font = qt.font(); font.setPointSizeF(font.pointSizeF() * 1.25)
    window.setFont(font); qt.processEvents()
    window.hide(); qt.processEvents()

app = App()
job = SimpleNamespace(filename_base="n", title="t", page_title="t", segments_done=1,
                      segments_total=4, out_dir="/data/out", quality="720p")
server = ExtensionServer(app, path=Path({work!r}) / "s.sock"); server.start()
windows = []
for make in (lambda: SettingsDialog(app),
             lambda: ContinueDialog(job, ResumeInspection(matches=True, segment_count=4)),
             lambda: AlreadyDownloadedDialog("t", None, ""),
             lambda: MainWindow(app, server)):
    window = make()
    drop_helpers(window)
    exercise(window)
    windows.append(window)
from app.ui.report_dialog import join_report_workers
join_report_workers(10000)    # the app's aboutToQuit step: no worker outlives Qt
from app.main import close_ui
close_ui(*windows)       # the app's own order: the windows go before the QApplication
del window, windows
gc.collect()
server.stop()
app.history.close()
# nothing of Qt is left for Python's own shutdown, which
# frees objects in any order (the flaky Windows exit crash, 0xC0000409)
import shiboken6
print("LEFT", sorted(type(w).__name__ for w in qt.topLevelWidgets()), flush=True)
shiboken6.delete(qt)
print("ALIVE", sorted(type(o).__name__ for o in shiboken6.getAllValidWrappers()
                      if isinstance(o, QObject)), flush=True)
print("DONE", flush=True)
"""

# the app's own exit order (main's `_finish` closes the UI
# with `close_ui(wake, window)` first, which test_platform_seams pins) leaves
# nothing of Qt for Python's shutdown once the QApplication is gone
EXIT_CHILD = r"""
import sys
sys.path.insert(0, {root!r})
from pathlib import Path
import shiboken6
from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication
from app.platform import paths
ctx = paths.use_paths({work!r}); ctx.__enter__()
qt = QApplication([])
from app import main as entry
from app.context import App
from app.ipc.server import ExtensionServer
from app.ui import theme
from app.ui.main_window import MainWindow
app = App()
server = ExtensionServer(app, path=Path({work!r}) / "s.sock"); server.start()
window = MainWindow(app, server)
window.show(); theme.apply(theme.DARK); qt.processEvents()
wake = QTimer(); wake.start(250)
server.stop()
entry.close_ui(wake, window)
app.history.close()
print("LEFT", sorted(type(w).__name__ for w in qt.topLevelWidgets()), flush=True)
shiboken6.delete(qt)
print("ALIVE", sorted(type(o).__name__ for o in shiboken6.getAllValidWrappers()
                      if isinstance(o, QObject)), flush=True)
print("DONE", flush=True)
"""


def run_child(test, source, **values):
    work = tempfile.mkdtemp(prefix="sg-lifetime-")
    test.addCleanup(shutil.rmtree, work, True)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    proc = subprocess.Popen(
        [sys.executable, "-c", source.format(root=str(ROOT), work=work, **values)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=str(ROOT))
    test.addCleanup(lambda: proc.poll() is None and proc.kill())
    out, err = communicate_or_explain(test, proc, 60, "the window child")
    test.assertEqual(proc.returncode, 0, err[-3000:])
    test.assertIn("DONE", out)
    test.assertIn("LEFT []", out, "windows still open when the QApplication goes")
    test.assertIn("ALIVE []", out, "Qt objects outlive the QApplication")
    return out, err


class HelperLifetimeTest(unittest.TestCase):
    def test_windows_work_after_python_drops_their_helper_objects(self):
        _out, err = run_child(self, CHILD, tests=str(ROOT / "tests"), slow=0)
        self.assertNotIn("Error calling Python override", err, err[-3000:])

    def test_a_worker_still_running_is_waited_for_before_qt_goes(self):
        # Settings' About worker outlived the QApplication on Windows
        # ("QThread: Destroyed while thread is still running", 0xC0000409)
        run_child(self, CHILD, tests=str(ROOT / "tests"), slow=2)

    def test_the_apps_exit_steps_leave_no_qt_object_behind(self):
        run_child(self, EXIT_CHILD)


if __name__ == "__main__":
    unittest.main()
