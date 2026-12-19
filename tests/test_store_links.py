"""app/store/links - version-1 files from before this round
still load, damaged files are ignored with one log line, writes are atomic
and private, the sweep drops crashed-write temp files and, with automatic
cleanup off (the default), never deletes the link of an unfinished job."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.store.links import LinkStore  # noqa: E402
from test_pipeline import fresh_capture  # noqa: E402

# a link file exactly as older versions wrote it (no "name" field)
V1_RECORD = {
    "version": 1, "saved_at": 1700000000.0, "job_id": 41,
    "stream_url": "https://cdn.example.invalid/hls/master.m3u8?sig=abc",
    "page_url": "https://page.example.invalid/watch", "page_title": "A page",
    "title": "A page", "filename_base": "My typed name", "out_dir": "/data/Videos",
    "quality": "720p", "mode": "full", "start": None, "end": None, "exact": False,
    "is_master": True, "variant_uri": "", "variant_attrs": {"RESOLUTION": "1280x720"},
    "variant_index": 1, "audio_key": ["https", "cdn.example.invalid", ["a"], []],
    "audio_name": "English", "tab_playlists": [["https://cdn.example.invalid/a.m3u8", 3]],
    "headers": {"Referer": "https://page.example.invalid/"}, "user_agent": "UA",
    "captured_at": 1700000000.0, "origin_host": "cdn.example.invalid",
}


def _blank_job(work, jid):
    job = App.__new__(App).create_job(
        stream_url="", capture=fresh_capture(), mode="full", start=None, end=None,
        exact=False, quality="", title="", filename_base="", out_dir=work,
        page_url="", is_master=False)
    job.id = jid
    return job


class LinkStoreTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-links-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.root = Path(self.work, "links")
        self.root.mkdir()
        self.store = LinkStore(self.root, capture_factory=Capture)

    def test_a_v1_file_from_before_this_round_loads_and_applies(self):
        self.store.path(41).write_text(json.dumps(V1_RECORD))
        record = self.store.load(41)
        self.assertEqual(record["name"], "My typed name")      # filename_base fallback
        job = _blank_job(self.work, 41)
        self.assertTrue(self.store.apply(job))
        self.assertEqual(job.stream.playlist_url, V1_RECORD["stream_url"])
        self.assertEqual(job.filename_base, "My typed name")
        self.assertEqual(job.capture.headers, {"Referer": "https://page.example.invalid/"})
        self.assertIsInstance(job.capture, Capture)
        self.assertEqual(job.audio_key, ("https", "cdn.example.invalid", ("a",), ()))

    def test_damaged_and_foreign_files_load_as_none_with_one_log_line(self):
        for text in ("{not json", "[1, 2]", json.dumps(dict(V1_RECORD, version=2))):
            with self.subTest(text=text[:12]):
                self.store.path(5).write_text(text)
                with self.assertLogs("haulbay", level="WARNING") as logs:
                    self.assertIsNone(self.store.load(5))
                self.assertEqual(len(logs.output), 1)
                self.assertNotIn("example.invalid", logs.output[0])

    def test_a_missing_file_is_none_without_a_warning(self):
        with self.assertNoLogs("haulbay", level="WARNING"):
            self.assertIsNone(self.store.load(404))

    def test_save_is_atomic_private_and_names_the_job(self):
        job = _blank_job(self.work, 9)
        job.filename_base = "Typed"
        self.store.save(job)
        path = self.store.path(9)
        assert_mode(self, path, 0o600)
        self.assertEqual(json.loads(path.read_text())["name"], "Typed")
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["9.json"])

    def test_forgetting_secrets_rewrites_every_link_file(self):
        # switching "Remember login cookies" off removed
        # nothing already on disk
        for jid in (3, 4):
            job = _blank_job(self.work, jid)
            job.capture.headers = {"Cookie": "s=1", "Authorization": "Bearer t",
                                   "Referer": "https://page.example.invalid/"}
            self.store.save(job, remember=True)
        self.assertIn("Cookie", json.loads(self.store.path(3).read_text())["headers"])
        self.store.forget_secrets()
        for jid in (3, 4):
            path = self.store.path(jid)
            self.assertEqual(json.loads(path.read_text())["headers"],
                             {"Referer": "https://page.example.invalid/"})
            assert_mode(self, path, 0o600)

    def test_sweep_removes_temp_files_of_crashed_writes(self):
        (self.root / ".tmp-7.json-abcd").write_text("half")
        (self.root / ".7-k2j3h4").write_text("half")        # the old temp name
        self.store.sweep([], None)
        self.assertEqual(list(self.root.iterdir()), [])

    def _old_link(self, jid, hours=48):
        path = self.store.path(jid)
        path.write_text(json.dumps(dict(V1_RECORD, job_id=jid)))
        old = time.time() - hours * 3600
        os.utime(path, (old, old))
        return path

    def test_with_cleanup_off_unfinished_links_stay_at_any_age(self):
        failed = self._old_link(1)
        cancelled = self._old_link(2)
        done = self._old_link(3, hours=0)
        orphan = self._old_link(4, hours=0)
        rows = [{"id": 1, "state": "failed"}, {"id": 2, "state": "cancelled"},
                {"id": 3, "state": "done"}]
        self.store.sweep(rows, None)
        self.assertTrue(failed.exists() and cancelled.exists())
        self.assertFalse(done.exists(), "a done job needs no link")
        self.assertFalse(orphan.exists(), "a link without a row is an orphan")

    def test_with_cleanup_on_old_unfinished_links_go_but_paused_stay(self):
        old = self._old_link(1)
        fresh = self._old_link(2, hours=1)
        paused = self._old_link(3)
        rows = [{"id": 1, "state": "failed"}, {"id": 2, "state": "failed"},
                {"id": 3, "state": "paused"}]
        self.store.sweep(rows, 24)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(paused.exists())


class CookiesOffTest(unittest.TestCase):
    """Settings, Remember login cookies on -> off, Save:
    the saved link files lose their cookies at once."""

    def test_turning_it_off_forgets_the_saved_cookies(self):
        from PySide6.QtWidgets import QApplication
        from unittest import mock
        from helpers import sandboxed_xdg
        from app.store import settings as cfg
        from app.ui import settings as ui_settings

        box = sandboxed_xdg()
        box.__enter__()
        self.addCleanup(box.__exit__, None, None, None)
        QApplication.instance() or QApplication([])
        app = App()
        app.settings.remember_cookies = True
        dialog = ui_settings.SettingsDialog(app)
        self.addCleanup(dialog.deleteLater)
        dialog.remember_check.setChecked(False)
        with mock.patch.object(app.engine.links, "forget_secrets") as forget, \
                mock.patch.object(cfg.Settings, "save", return_value=True):
            dialog.accept_with_current()
        forget.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
