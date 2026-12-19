"""Closing the dialog while the probe still runs must not
abort the process.

The abort the human reported ("QThread::wait: Thread tried to wait on itself"
/ "Destroyed while thread is still running" / "Aborted") fires when the probe
thread's run() finally removes it from _LIVE_PROBES and that was the LAST
reference: the object then dies inside its own thread, and its __del__ wait()
aborts Qt. A test whose server never answers cannot catch it (the thread never
finishes), so this one runs a server that answers after 1.2 s, closes the
dialog mid-probe, deletes it and lets the probe finish - five times.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent

REPRO = """
import gc, os, sys, threading, time, tempfile
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
import http.server
from pathlib import Path

class Slow(http.server.BaseHTTPRequestHandler):
    \"\"\"Answers every request after 1.2 s - slow, but it DOES answer.\"\"\"
    delay = 1.2

    def log_message(self, *a):
        pass

    def do_GET(self):
        time.sleep(self.delay)
        body = b"#EXTM3U\\n#EXTINF:5.0,\\nseg.ts\\n#EXT-X-ENDLIST\\n"
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.apple.mpegurl")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()

from app.store import settings as cfg
from app.context import App
from app.ui.dialogs import DownloadDialog
from app.ui.probe_worker import _LIVE_PROBES
from PySide6.QtWidgets import QApplication
import shiboken6
qt = QApplication.instance() or QApplication([])
qt = QApplication.instance() or QApplication([])

# the child inherits the module's sandboxed XDG_* environment
app = App()

streams = [(f"http://127.0.0.1:{{port}}/{{i}}.m3u8", None) for i in range(3)]
from test_ui_smoke import fresh_capture
streams = [(u, fresh_capture()) for u, _ in streams]

dlg = DownloadDialog(app, "Slow", streams, None)
time.sleep(0.4)
dlg.close()                    # Close while the first request is in flight
shiboken6.delete(dlg)          # ... and the dialog is destroyed
del dlg
gc.collect()
print("dialog deleted while probing; live = %d" % len(_LIVE_PROBES), flush=True)

end = time.time() + 6.0
while time.time() < end:
    qt.processEvents()
    time.sleep(0.02)
    if not _LIVE_PROBES:
        print("the thread removed itself from the live list", flush=True)
        break
qt.processEvents()
print("LIVE_PROBES=%d" % len(_LIVE_PROBES), flush=True)
print("EXITING CLEANLY", flush=True)
""".format(root=str(ROOT), tests=str(TESTS))


class ProbeThreadSurvivesADeletedDialogTest(unittest.TestCase):
    """The process must exit 0 and print no QThread warning."""

    def test_close_and_delete_during_a_slow_probe(self):
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        for attempt in range(5):
            with self.subTest(attempt=attempt):
                p = subprocess.run([sys.executable, "-c", REPRO],
                                   capture_output=True, text=True,
                                   timeout=300, env=env, cwd=str(ROOT))
                self.assertEqual(p.returncode, 0,
                                 f"attempt {attempt} aborted "
                                 f"(rc={p.returncode}):\n"
                                 f"STDERR: {p.stderr[-2000:]}")
                self.assertNotIn("QThread", p.stderr,
                                 f"a QThread warning appeared: {p.stderr[-800:]}")
                self.assertNotIn("Aborted", p.stderr)
                self.assertIn("dialog deleted while probing", p.stdout)
                self.assertIn("EXITING CLEANLY", p.stdout,
                              f"the process never reached its end: "
                              f"{p.stdout[-400:]}")
                self.assertIn("LIVE_PROBES=0", p.stdout,
                              f"finished probe threads were not dropped: "
                              f"{p.stdout[-400:]}")

    def test_close_variants_survive(self):
        """Close after 0.1/0.4/1.0/2.0 s, 6 streams, accept as
        well as reject, one stream failing - none may abort or warn."""
        repro = REPRO.replace(
            "streams = [(f\"http://127.0.0.1:{{port}}/{{i}}.m3u8\", None) for i in range(3)]",
            "NSTREAMS = int(os.environ.get('SG_CLOSE_NSTREAMS', '3'))\n"
            "streams = [(f\"http://127.0.0.1:{{port}}/{{i}}.m3u8\", None) for i in range(NSTREAMS)]"
        ).replace("time.sleep(0.4)", "time.sleep(float(os.environ.get('SG_CLOSE_DELAY', '0.4')))"
        ).replace("streams = [(u, fresh_capture()) for u, _ in streams]",
                  "streams = [(u, fresh_capture()) for u, _ in streams]\n"
                  "if os.environ.get('SG_FAIL_ONE'):\n"
                  "    streams[0] = (f\"http://127.0.0.1:{{port}}/gone.m3u8\", fresh_capture())"
        ).replace("dlg.close()                    # Close while the first request is in flight",
                  "from PySide6.QtWidgets import QMessageBox as _QB\n"
                  "_QB.information = lambda *a, **k: 0\n"
                  "_QB.warning = lambda *a, **k: 0\n"
                  "_QB.critical = lambda *a, **k: 0\n"
                  "METHOD = os.environ.get('SG_CLOSE_METHOD', 'close')\n"
                  "if METHOD == 'accept':\n"
                  "    dlg.accept_with_current()              # Download pressed while probing\n"
                  "    dlg.close()                 # ... then the window is closed\n"
                  "elif METHOD == 'reject':\n"
                  "    dlg.reject()                # Cancel while probing\n"
                  "else:\n"
                  "    dlg.close()                 # Close while probing")
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        variants = [
            {"SG_CLOSE_DELAY": "0.1", "SG_CLOSE_METHOD": "close", "SG_CLOSE_NSTREAMS": "3"},
            {"SG_CLOSE_DELAY": "1.0", "SG_CLOSE_METHOD": "close", "SG_CLOSE_NSTREAMS": "3"},
            {"SG_CLOSE_DELAY": "2.0", "SG_CLOSE_METHOD": "close", "SG_CLOSE_NSTREAMS": "3"},
            {"SG_CLOSE_DELAY": "0.4", "SG_CLOSE_METHOD": "close", "SG_CLOSE_NSTREAMS": "6"},
            {"SG_CLOSE_DELAY": "0.4", "SG_CLOSE_METHOD": "reject", "SG_CLOSE_NSTREAMS": "3"},
            {"SG_CLOSE_DELAY": "0.4", "SG_CLOSE_METHOD": "accept", "SG_CLOSE_NSTREAMS": "3"},
            {"SG_CLOSE_DELAY": "0.4", "SG_CLOSE_METHOD": "close", "SG_CLOSE_NSTREAMS": "3",
             "SG_FAIL_ONE": "1"},
        ]
        sandbox = tempfile.mkdtemp(prefix="sg-close-home-")
        self.addCleanup(lambda: shutil.rmtree(sandbox, ignore_errors=True))
        for sub in ("home", "cfg", "state", "cache", "runtime"):
            os.makedirs(os.path.join(sandbox, sub), exist_ok=True)
        env["HOME"] = os.path.join(sandbox, "home")
        env["XDG_CONFIG_HOME"] = os.path.join(sandbox, "cfg")
        env["XDG_STATE_HOME"] = os.path.join(sandbox, "state")
        env["XDG_CACHE_HOME"] = os.path.join(sandbox, "cache")
        env["XDG_RUNTIME_DIR"] = os.path.join(sandbox, "runtime")
        for v in variants:
            with self.subTest(**v):
                e = dict(env, **v)
                p = subprocess.run([sys.executable, "-c", repro],
                                   capture_output=True, text=True,
                                   timeout=300, env=e, cwd=str(ROOT))
                self.assertEqual(p.returncode, 0,
                                 f"{v} aborted (rc={p.returncode}):\n"
                                 f"STDERR: {p.stderr[-2000:]}")
                self.assertNotIn("QThread", p.stderr,
                                 f"{v}: a QThread warning appeared: {p.stderr[-800:]}")
                self.assertNotIn("Aborted", p.stderr)
                self.assertIn("EXITING CLEANLY", p.stdout,
                              f"{v}: the process never reached its end: {p.stdout[-400:]}")
                self.assertIn("LIVE_PROBES=0", p.stdout,
                              f"{v}: live probes remain: {p.stdout[-400:]}")


if __name__ == "__main__":
    unittest.main()
