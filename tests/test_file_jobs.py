"""File jobs through the real engine (JobEngine.transition
only), against the file fixture on localhost:

- a file lands in <base>/<Category>/<name>, exact, the part gone;
- the name comes from Content-Disposition and never leaves the folder;
- a manifest behind a file link is refused plainly, nothing left behind;
- a cancelled job keeps its part and record; Continue resumes with the
  strong validator (If-Range), without fetching the first bytes again;
- a file that changed meanwhile starts over;
- a refused link asks for a fresh one; Remove deletes the part;
- the history row says kind "file"."""

import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths, sandboxed_xdg, stop_runners  # noqa: E402

from app import file_jobs  # noqa: E402
from app.core import states  # noqa: E402
from fixtures.file_site import FileSite  # noqa: E402
from app.files.probe import SNIFF  # noqa: E402

PROBE_RANGE = f"bytes=0-{SNIFF - 1}"     # the first look at a file

MIB = 1024 * 1024


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def wait_for(cond, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class FileJobCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = FileSite({"big.bin": 24 * MIB, "movie.mp4": 2 * MIB,
                             "small.bin": 300_000}).start()

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def setUp(self):
        self.site.requests.clear()
        self.work = tempfile.mkdtemp(prefix="hb-filejobs-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.engine, self.settings = make_engine(self, self.work)
        self.base = self.settings.output_dir

    def submit(self, path, name=""):
        url = self.site.url(path)
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.base, name=name)
        return self.engine.submit(job)

    def finished(self, job, timeout=60):
        self.assertTrue(wait_for(lambda: job.state in (states.DONE, states.FAILED,
                                                       states.NEEDS_LINK,
                                                       states.CANCELLED), timeout),
                        job.state)
        return job.state

    def assert_same(self, path, name, version=1):
        with open(path, "rb") as f:
            got = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(got, hashlib.sha256(self.site.content(name, version)).hexdigest())

    def parts_left(self):
        return [str(p) for p in Path(self.base).rglob("*.part")]


class SpeedLimitTest(FileJobCase):
    """The limits for all downloads together and for each one, in
    Settings and per queue (the queue's only for its members)."""

    def timed(self, path):
        began = time.monotonic()
        job = self.submit(path)
        self.assertEqual(self.finished(job), states.DONE, job.error)
        return time.monotonic() - began, job

    def test_each_download_keeps_to_its_limit(self):
        self.settings.limit_each_kib = 128       # 300 000 bytes: one second free, then ~1.3 s
        took, job = self.timed("/f/small.bin")
        self.assert_same(job.path, "small.bin")
        self.assertGreater(took, 1.0)
        self.assertLess(took, 15.0)

    def test_without_a_limit_it_is_quick(self):
        took, _job = self.timed("/f/small.bin")
        self.assertLess(took, 1.0)

    def test_pause_and_cancel_end_a_limit_wait_at_once(self):
        # review: the wait slept on the cancel flag only, so a paused
        # download kept its connections for the whole wait
        self.settings.limit_each_kib = 64
        url = self.site.url("/f/small.bin")
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.base, name="")
        for stop in (job.pause_flag.clear, job.cancel_flag.set):
            job.pause_flag.set()
            job.cancel_flag.clear()
            done = threading.Event()
            t = threading.Thread(target=lambda: (self.engine.on_wire(job, 10 * MIB),
                                                 done.set()), daemon=True)
            t.start()
            time.sleep(0.3)
            self.assertFalse(done.is_set(), "10 MiB at 64 KiB/s waits")
            began = time.monotonic()
            stop()
            self.assertTrue(done.wait(2), "the wait did not end")
            self.assertLess(time.monotonic() - began, 1.0)
            job.bucket = type(job.bucket)()          # no debt into the next round

    def test_the_buckets_that_apply(self):
        from app.core.queue_book import QueueBook
        from app.core.queues import MAIN, Queue
        book = QueueBook(self.engine, self.engine.history, self.settings)
        self.addCleanup(book.close)
        self.settings.limit_all_kib, self.settings.limit_each_kib = 1024, 256
        night = book.create_queue("Night")
        book.update_queue(night.id, lambda q: Queue(**{**vars(q), "limit_all": 512,
                                                        "limit_each": 64}))

        def job(queue_id):
            url = self.site.url("/f/small.bin")
            j = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                       out_dir=self.base, name="")
            j.queue_id = queue_id
            return j
        odd = book.create_queue("Odd")       # a stored value below one read chunk
        book.update_queue(odd.id, lambda q: Queue(**{**vars(q), "limit_each": 1}))
        self.assertEqual(self.engine.speed_buckets(job(odd.id))[-1][1], 64 * 1024)
        a, b, c, d = job(MAIN), job(MAIN), job(night.id), job(None)
        rates = {k: [(bk, r) for bk, r in self.engine.speed_buckets(j)]
                 for k, j in (("a", a), ("b", b), ("c", c), ("d", d))}
        everyone = rates["a"][0][0]
        for k in "abcd":
            self.assertIs(rates[k][0][0], everyone, "one bucket for all downloads")
            self.assertEqual(rates[k][0][1], 1024 * 1024)
        self.assertEqual([r for _b, r in rates["a"][1:]], [256 * 1024], "main queue follows")
        self.assertIsNot(rates["a"][1][0], rates["b"][1][0], "each download its own")
        self.assertEqual([r for _b, r in rates["c"][1:]], [512 * 1024, 64 * 1024])
        self.assertEqual([r for _b, r in rates["d"][1:]], [256 * 1024], "no queue: Settings")


class RememberTest(FileJobCase):
    def test_a_ticked_box_makes_the_folder_the_category_location(self):
        # the file window's box, through the real main window
        import json
        from unittest import mock
        from app.context import App
        from app.ipc.server import ExtensionServer
        from app.ui import main_window as mw
        from app.ui.file_dialog import FileDialog
        from PySide6.QtWidgets import QApplication, QDialog
        qt = QApplication.instance() or QApplication([])
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        app = App()
        app.settings.output_dir = ""          # the per-category rules, not the tests' one folder
        app.settings.category_dirs = {"Video": self.base}
        server = ExtensionServer(app, path=Path(self.work) / "s.sock")
        server.start()
        self.addCleanup(server.stop)
        self.addCleanup(stop_runners, app.engine)
        window = mw.MainWindow(app, server)
        self.addCleanup(window.deleteLater)
        mine = Path(self.work, "kept here")
        mine.mkdir()

        def press(dialog):
            self.assertEqual(dialog.folder_label.text(), self.base)
            dialog.remember_check.setChecked(True)
            dialog.accept_with(folder=str(mine))
            return QDialog.Accepted

        with mock.patch.object(FileDialog, "show", press):
            window.add_link(self.site.url("/f/movie.mp4"))   # "Add link"
            self.assertTrue(wait_for(lambda: (qt.processEvents(), bool(
                [j for j in app.engine.jobs() if j.kind == "file"]))[1], 15))
        self.assertEqual(app.settings.category_dirs["Video"], str(mine))
        saved = json.loads(Path(self.work, "s.json").read_text())
        self.assertEqual(saved["category_dirs"]["Video"], str(mine))


class ByteKindTest(FileJobCase):
    """A hand test: an MP4 served as octet-stream under a number name
    was saved without `.mp4`. The first bytes add the extension on saving."""

    MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00" + b"\x00" * (2 * MIB)
    NUMBER = "4.1234567.7654321.1.0"

    def test_an_mp4_under_a_number_name_gets_mp4(self):
        self.site.put(self.NUMBER, self.MP4)
        job = self.submit("/f/" + self.NUMBER, name="Ep 22")     # the window's name
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertEqual(Path(job.path).name, "Ep 22.mp4")
        self.assert_same(job.path, self.NUMBER)
        row = next(r for r in self.engine.history.recent(5) if r["id"] == job.id)
        self.assertEqual(row["name"], "Ep 22.mp4")

    def test_no_name_given_keeps_the_number_and_adds_mp4(self):
        self.site.put("5.7654321.2", self.MP4)
        job = self.submit("/f/5.7654321.2")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertEqual(Path(job.path).name, "5.7654321.2.mp4")

    def test_a_zip_gets_no_media_extension(self):
        self.site.put("6.1.2", b"PK\x03\x04" + b"\x00" * (2 * MIB))
        job = self.submit("/f/6.1.2")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertEqual(Path(job.path).name, "6.1.2")


class FileJobTest(FileJobCase):
    def test_a_file_lands_straight_in_its_folder(self):
        # no category subfolder inside the job's folder
        job = self.submit("/f/movie.mp4")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertEqual(job.path, os.path.join(self.base, "movie.mp4"))
        self.assertFalse(Path(self.base, "Video").exists(), "a category folder was made")
        self.assert_same(job.path, "movie.mp4")
        self.assertEqual(self.parts_left(), [])
        row = self.engine.history.recent()[0]
        self.assertEqual((row["kind"], row["state"], row["size"]), ("file", "done", 2 * MIB))

    def test_a_quit_that_lands_as_the_file_is_moved_in_keeps_the_part(self):
        # the row ends "cancelled" (it stayed "cancelling"
        # with the file saved), and the whole download stays as the .part.
        # Only Quit stops a save.
        from unittest import mock
        from app.core import engine_file
        holder = {}
        real = os.replace

        def replace_then_cancel(src, dst):
            real(src, dst)
            if str(dst).endswith("small.bin"):
                self.engine.quit_jobs()

        with mock.patch.object(engine_file.os, "replace", replace_then_cancel):
            holder["job"] = job = self.submit("/f/small.bin")
            self.assertEqual(self.finished(job), states.CANCELLED, job.error)
            self.engine.join_runner(job.id, timeout=10)     # Quit writes the row first
        self.assertFalse(Path(self.base, "small.bin").exists())
        self.assertEqual(len(self.parts_left()), 1)
        self.assertEqual(os.path.getsize(self.parts_left()[0]), 300_000)

    def test_the_last_step_is_a_rename_in_the_same_folder(self):
        from unittest import mock
        from app.core import engine_file
        with mock.patch.object(engine_file.os, "replace", wraps=os.replace) as replace:
            job = self.submit("/f/small.bin")
            self.assertEqual(self.finished(job), states.DONE, job.error)
        final = [c[0] for c in replace.call_args_list if c[0][1] == job.path]
        self.assertEqual(len(final), 1, "the file was not renamed into place")
        part, target = final[0]
        self.assertEqual(Path(part).parent, Path(job.path).parent)
        self.assertTrue(part.endswith(".part"))

    def test_a_pause_gives_the_sites_connections_back(self):
        # a paused file kept its connections, so every other
        # download from that site waited until Resume
        import contextlib

        from app.core.host_limit import PER_HOST, SHARED
        job = self.submit("/slow/big.bin")
        self.assertTrue(wait_for(lambda: job.bytes_done > 0, 30))
        self.assertTrue(self.engine.pause(job.id))
        got = threading.Event()

        def take_every_slot():
            with contextlib.ExitStack() as stack:
                for _ in range(PER_HOST):
                    stack.enter_context(SHARED.slot("127.0.0.1"))   # the site's host
                got.set()
        taker = threading.Thread(target=take_every_slot, daemon=True)
        taker.start()
        free = got.wait(5)
        self.engine.resume(job.id)
        taker.join(30)
        self.assertTrue(free, "the paused download still held connections")
        self.assertEqual(self.finished(job, 120), states.DONE, job.error)
        self.assert_same(job.path, "big.bin")

    def test_a_large_file_is_exact(self):
        job = self.submit("/f/big.bin")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assert_same(job.path, "big.bin")
        self.assertEqual(Path(job.path).parent, Path(self.base))   # no Programs subfolder

    def test_the_name_from_the_site_never_leaves_the_folder(self):
        job = self.submit("/cd/traversal")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertTrue(Path(job.path).resolve().is_relative_to(Path(self.base).resolve()))
        self.assertEqual(Path(job.path).name, "x")

    def test_add_link_keeps_the_address_name(self):
        # no title from the browser, today's name
        self.site.add_file("Xk29fQ7aLp", 300_000)
        job = self.submit("/media/Xk29fQ7aLp")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertEqual(os.path.basename(job.path), "Xk29fQ7aLp")
        self.assertEqual(file_jobs.offer_info(self.site.url("/media/Xk29fQ7aLp"), "Xk29fQ7aLp",
                                              mime="video/mp4")["name"], "Xk29fQ7aLp")

    def test_a_second_download_of_the_same_name_gets_a_number(self):
        a = self.submit("/f/small.bin")
        self.finished(a)
        b = self.submit("/f/small.bin")
        self.assertEqual(self.finished(b), states.DONE, b.error)
        self.assertEqual(Path(b.path).name, "small (1).bin")

    def test_a_manifest_behind_a_file_link_is_refused(self):
        job = self.submit("/fake/video.mp4")
        self.assertEqual(self.finished(job), states.FAILED)
        self.assertIn("playlist", job.error)
        self.assertEqual(self.parts_left(), [])
        self.assertFalse(any(Path(self.base).rglob("video.mp4")))

    def test_a_refused_link_needs_a_fresh_one(self):
        self.site.reset_once()
        url = self.site.url("/once/small.bin")
        __import__("requests").get(url)         # the one use is gone
        job = self.submit("/once/small.bin")
        self.assertIn(self.finished(job), (states.FAILED, states.NEEDS_LINK))
        self.assertIn("expired", job.error.lower())


class NameLineTest(FileJobCase):
    """One log line says which rule named a file and
    what its address name looked like; never the name, title or address."""

    TITLE = "My Secret Holiday Title"

    def named(self, name, folder="/f/"):
        self.site.add_file(name, 2 * MIB)
        url = self.site.url(folder + name)
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.base, name_title=self.TITLE)
        with self.assertLogs("app.diag", "INFO") as logs:
            self.engine.submit(job)
            self.assertEqual(self.finished(job), states.DONE, job.error)
        lines = [r.getMessage() for r in logs.records if " file name " in r.getMessage()]
        self.assertEqual(len(lines), 1, logs.output)
        return job, lines[0]

    def assert_clean(self, line, *secrets):
        from app.support.report import scrub_report
        for secret in (self.TITLE, "127.0.0.1", "localhost") + secrets:
            self.assertNotIn(secret, line)
        self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                      computer="fakebox"), line)

    def test_a_token_name_with_an_extension_is_kept_and_said(self):
        # not hex, so the page title is never used
        job, line = self.named("k8Fh2LxQ3z.mp4")
        self.assertEqual(line, f"diag job {job.id}: file name from=address address_name "
                               "shape=token len=14 ext=yes meaningless=no title=set")
        self.assert_clean(line, "k8Fh2LxQ3z")

    def test_a_failing_line_never_fails_the_download(self):
        from unittest import mock
        from app.files import names
        self.site.add_file("plain.mp4", 2 * MIB)
        with mock.patch.object(names, "name_facts", side_effect=RuntimeError("boom")):
            job = self.submit("/f/plain.mp4")
            self.assertEqual(self.finished(job), states.DONE, job.error)

    def test_a_name_without_an_extension_takes_the_title(self):
        job, line = self.named("Ab3xQ9kLmZ", "/media/")     # served as video/mp4
        self.assertEqual(line, f"diag job {job.id}: file name from=title address_name "
                               "shape=token len=10 ext=no meaningless=yes title=set")
        self.assert_clean(line, "Ab3xQ9kLmZ")


class SizeLineTest(FileJobCase):
    """A file job's size as announced and as saved."""

    def test_the_announced_and_the_saved_size(self):
        from app.support.report import scrub_report
        with self.assertLogs("app.diag", "INFO") as logs:
            job = self.submit("/f/movie.mp4")
            self.assertEqual(self.finished(job), states.DONE, job.error)
        lines = [r.getMessage() for r in logs.records if ": size file" in r.getMessage()]
        self.assertEqual(lines, [
            f"diag job {job.id}: size file announced={2 * MIB} kind=exact ranges=yes pieces=no",
            f"diag job {job.id}: size file end file={2 * MIB} announced={2 * MIB} converted=no"])
        for line in lines:
            self.assertNotIn("movie", line)
            self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                          computer="fakebox"), line)


class ResumeTest(FileJobCase):
    def cancel_half_way(self, path):
        self.site.slow_delay = 0.01
        job = self.submit(path)
        self.assertTrue(wait_for(lambda: job.bytes_done > 2 * MIB, 60))
        self.engine.cancel(job.id)
        self.assertEqual(self.finished(job), states.CANCELLED)
        self.site.slow_delay = 0.0
        return job

    def test_continue_resumes_with_the_strong_validator(self):
        job = self.cancel_half_way("/slow/big.bin")
        self.assertTrue(self.parts_left(), "the part is kept for a resume")
        self.site.requests.clear()
        self.assertTrue(self.engine.continue_job(job.id))
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assert_same(job.path, "big.bin")
        ranged = [r for r in self.site.requests if r.byte_range and r.byte_range != PROBE_RANGE]
        self.assertTrue(ranged)
        self.assertTrue(all(r.if_range == self.site.etag("big.bin") for r in ranged))
        self.assertFalse(any(r.byte_range.startswith("bytes=0-") and r.byte_range != PROBE_RANGE
                             for r in ranged), "the kept bytes were fetched again")

    def test_after_a_restart_continue_resumes_from_the_link_file(self):
        job = self.cancel_half_way("/slow/big.bin")
        jid = job.id
        row = self.engine.history.recent()[0]
        self.assertEqual(row["kind"], "file")
        self.assertNotIn("?", row["stream_url"] or "")
        from app.core.engine import JobEngine
        from app.platform import paths
        from app.store.history import History
        self.engine.history.flush()
        history2 = History(paths.db_path())      # the same sandbox: a restart
        self.addCleanup(history2.close)
        engine2 = JobEngine(self.settings, history2, lambda j: None)
        self.addCleanup(stop_runners, engine2)
        again = engine2.adopt_history(engine2.history.recent()[0])
        self.assertEqual((again.id, again.kind), (jid, "file"))
        self.site.requests.clear()
        self.assertTrue(engine2.continue_job(jid))
        self.assertEqual(self.finished(again), states.DONE, (again.error, again.reason))
        self.assert_same(again.path, "big.bin")
        self.assertTrue(any(r.if_range for r in self.site.requests), "not resumed")

    def test_a_changed_file_starts_over(self):
        job = self.cancel_half_way("/etagchange/big.bin")
        self.assertTrue(self.engine.continue_job(job.id))
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assert_same(job.path, "big.bin", self.site.version("big.bin"))

    def test_a_file_that_changes_during_a_fresh_download_is_not_spliced(self):
        # every range carries If-Range; a change gives one stream from zero
        job = self.submit("/etagchange/big.bin")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assert_same(job.path, "big.bin", self.site.version("big.bin"))

    def test_a_long_name_from_the_site_still_saves(self):
        job = self.submit("/cd/long")
        self.assertEqual(self.finished(job), states.DONE, job.error)
        self.assertLessEqual(len(Path(job.path).name.encode()), 240)

    def test_remove_deletes_the_part(self):
        job = self.cancel_half_way("/slow/big.bin")
        self.assertTrue(self.parts_left())
        self.assertTrue(self.engine.dismiss(job.id))
        self.assertEqual(self.parts_left(), [])

    def test_the_windows_remove_deletes_the_part(self):
        # the window's Remove goes through remove_history,
        # which left the .part of a cancelled file download behind
        job = self.cancel_half_way("/slow/big.bin")
        self.assertTrue(self.parts_left())
        row = next(r for r in self.engine.history.recent(10) if r["id"] == job.id)
        self.engine.remove_history(row)
        self.assertEqual(self.parts_left(), [])

    def test_the_automatic_clean_up_deletes_the_part(self):
        job = self.cancel_half_way("/slow/big.bin")
        self.assertTrue(self.parts_left())
        from app.store import settings as cfg
        later, _s = make_engine(self, self.work, cfg.Settings(
            output_dir=self.base, auto_clean_partials=True, partials_keep_hours=0))
        later.recover_interrupted()             # what a start runs
        self.assertEqual(self.parts_left(), [])
        self.assertFalse(any(r["id"] == job.id for r in later.history.recent(10)))

    def test_remove_after_a_restart_deletes_the_part(self):
        job = self.cancel_half_way("/slow/big.bin")
        self.assertTrue(self.parts_left())
        row = next(r for r in self.engine.history.recent(10) if r["id"] == job.id)
        later, _s = make_engine(self, self.work)      # a new session: no live job
        later.remove_history(row)
        self.assertEqual(self.parts_left(), [])


class VideoPartTest(FileJobCase):
    """Part of a video file = the whole file, then the ffmpeg trim
    (the range-full path); the part file and the whole copy are gone."""

    def test_a_part_of_a_video_file_is_cut(self):
        import subprocess
        from app.media import tools
        ffmpeg, ffprobe = tools.find_tool("ffmpeg"), tools.find_tool("ffprobe")
        if not (ffmpeg and ffprobe):
            self.fail("ffmpeg and ffprobe are needed (the gate never skips)")
        src = os.path.join(self.work, "src.mp4")
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=25",
                        "-t", "10", "-g", "25", "-pix_fmt", "yuv420p", src], check=True)
        with open(src, "rb") as f:
            self.site.put("clip.mp4", f.read())
        url = self.site.url("/f/clip.mp4")
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url), out_dir=self.base,
                                     mode="range-full", start=2.0, end=6.0)
        self.engine.submit(job)
        self.assertEqual(self.finished(job, 120), states.DONE, job.error)
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", job.path], capture_output=True, text=True)
        self.assertAlmostEqual(float(out.stdout.strip()), 4.0, delta=1.1)
        self.assertEqual(Path(job.path).parent, Path(self.base))
        self.assertEqual(self.parts_left(), [])
        self.assertIn(Path(job.path).name, [p.name for p in Path(self.base).iterdir()])
        # a number name keeps its last ".1" (no stem cut) and gets the cut's kind
        named = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url), out_dir=self.base,
                                       mode="range-full", start=2.0, end=6.0, name="7.1234567.1")
        self.engine.submit(named)
        self.assertEqual(self.finished(named, 120), states.DONE, named.error)
        self.assertEqual(Path(named.path).name, "7.1234567.1.mp4")
        dotted = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url), out_dir=self.base,
                                        mode="range-full", start=2.0, end=6.0, name="my.video.title")
        self.engine.submit(dotted)
        self.assertEqual(self.finished(dotted, 120), states.DONE, dotted.error)
        self.assertEqual(Path(dotted.path).name, "my.video.title.mp4")     # review: no word lost


class ConvertPlainVideoTest(FileJobCase):
    """With "Convert
    videos to MP4" on, a plain video file (WebM, MKV, ...) becomes an MP4
    too, a part of one included; a convert that cannot be done never fails
    the download: the file stays as it came, with the "Not converted" mark."""

    def clip(self, name, vcodec):
        import subprocess
        from app.media import tools
        src = os.path.join(self.work, "src-" + name)
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-f", "lavfi", "-i",
                        "testsrc=size=160x90:rate=25", "-f", "lavfi", "-i",
                        "sine=frequency=440", "-t", "6", "-g", "25", "-c:v", vcodec,
                        "-c:a", "flac", "-pix_fmt", "yuv420p", src], check=True)
        with open(src, "rb") as f:
            self.site.put(name, f.read())
        return self.site.url("/f/" + name)

    def get(self, url, **kw):
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.base, **kw)
        self.engine.submit(job)
        self.assertEqual(self.finished(job, 120), states.DONE, job.error)
        return job, next(r for r in self.engine.history.recent(10) if r["id"] == job.id)

    def test_a_plain_mkv_becomes_an_mp4_when_the_setting_is_on(self):
        from app.core import convert_later
        job, row = self.get(self.clip("clip.mkv", "libx264"))
        self.assertEqual(Path(job.path).name, "clip.mp4")
        self.assertEqual(sorted(p.name for p in Path(self.base).iterdir()), ["clip.mp4"])
        self.assertEqual([t[:2] for t in convert_later.tracks(job.path)],
                         [("v", "h264"), ("a", "aac")])
        self.assertEqual((row["path"], row["size"]), (job.path, os.path.getsize(job.path)))

    def test_off_keeps_its_own_kind(self):
        self.settings.convert_mp4 = False
        job, _row = self.get(self.clip("off.mkv", "libx264"))
        self.assertEqual(Path(job.path).name, "off.mkv")

    def test_a_convert_that_cannot_be_done_keeps_the_download_with_the_mark(self):
        from unittest import mock
        from app.core import convert_later
        url = self.clip("old.mkv", "mpeg2video")      # the picture needs a chip
        with mock.patch.object(convert_later.encoders, "known", return_value=None):
            job, row = self.get(url)
        self.assertEqual(Path(job.path).name, "old.mkv")
        self.assertIn("Not converted", job.note)
        self.assertIn("graphics chip", row["not_converted"])

    def test_an_unexpected_error_in_the_convert_never_fails_the_download(self):
        # review: an OSError from the convert reached the runner and failed the job
        from unittest import mock
        from app.core import convert_later
        with mock.patch.object(convert_later, "convert_saved", side_effect=OSError("busy")):
            job, row = self.get(self.clip("err.mkv", "libx264"))
        self.assertEqual(Path(job.path).name, "err.mkv")
        self.assertIn("Not converted", row["not_converted"])

    def test_a_full_disk_mark_fits_a_finished_row(self):
        from unittest import mock
        from app.core import convert_later
        from app.media import tools
        full = tools.MediaToolsError("There is not enough disk space to write the video "
                                     "file. Free some disk space, then click Continue.")
        with mock.patch.object(convert_later, "convert_saved", side_effect=full):
            job, _row = self.get(self.clip("full.mkv", "libx264"))
        self.assertIn("disk space", job.note)
        self.assertIn("Convert to MP4", job.note)
        self.assertNotIn("Continue", job.note)

    def cancel_during_convert(self, name, act):
        from unittest import mock
        from app.core import convert_later
        holder = {}

        def convert(path, cancel=None):
            return act(holder["job"], path)
        url = self.clip(name, "libx264")
        with mock.patch.object(convert_later, "convert_saved", side_effect=convert):
            holder["job"] = job = file_jobs.new_file_job(
                url, capture=file_jobs.capture_for(url), out_dir=self.base)
            self.engine.submit(job)
            self.assertEqual(self.finished(job), states.CANCELLED, job.error)
            self.engine.join_runner(job.id, timeout=10)     # Quit writes the row first
        self.assertEqual([p.suffix for p in Path(self.base).iterdir()], [".part"])
        self.assertEqual(os.path.getsize(self.parts_left()[0]), len(self.site.content(name)))

    def test_a_quit_during_the_convert_keeps_the_whole_download_as_its_part(self):
        # review: quit writes "cancelled" first; the file stayed in the folder
        from app.media import tools

        def quit_now(job, path):
            self.engine.quit_jobs()
            raise tools.MediaCancelled("The merge was cancelled.")
        self.cancel_during_convert("quit.mkv", quit_now)

    def test_a_quit_after_a_convert_that_kept_the_original_keeps_it_as_the_part(self):
        # review: an MP4 made while the original was kept (a subtitle left
        # out); the stop dropped both and the original stayed in the folder.
        # Only Quit stops a save.
        def made_both(job, path):
            out = str(Path(path).with_suffix(".mp4"))
            Path(out).write_bytes(b"mp4")
            self.assertFalse(self.engine.request_cancel(job.id), "a Cancel stopped the save")
            self.engine.quit_jobs()
            return out
        self.cancel_during_convert("both.mkv", made_both)

    def test_a_part_of_a_plain_video_becomes_an_mp4(self):
        job, _row = self.get(self.clip("part.mkv", "libx264"), mode="range-full",
                             start=1.0, end=4.0)
        self.assertEqual(Path(job.path).suffix, ".mp4")
        self.assertEqual([p.suffix for p in Path(self.base).iterdir()], [".mp4"])


class AddressFieldTest(FileJobCase):
    """The window's address field: a direct file link is offered as a file
    download with one confirm; a web page is searched as before."""

    def test_a_file_link_is_offered_and_downloaded(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock
        from PySide6.QtWidgets import QApplication, QDialog
        from app.ui.file_dialog import FileDialog
        from app.context import App
        from app.ipc.server import ExtensionServer
        from app.ui import main_window as mw
        qt = QApplication.instance() or QApplication([])
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        app = App()
        app.settings.output_dir = self.base
        server = ExtensionServer(app, path=Path(self.work) / "s.sock")
        server.start()
        self.addCleanup(server.stop)
        self.addCleanup(stop_runners, app.engine)
        window = mw.MainWindow(app, server)
        self.addCleanup(window.deleteLater)
        url = self.site.url("/f/movie.mp4")

        def files():
            qt.processEvents()
            return [j for j in app.engine.jobs() if j.kind == "file"]

        seen = []

        def press_download(dialog):
            texts = [w.text() for w in dialog.findChildren(__import__("PySide6.QtWidgets",
                                                               fromlist=["QLabel"]).QLabel)]
            seen.append(texts + [dialog.name_edit.text()])     # 0.6.1: the name is editable
            dialog.accept_with()
            return QDialog.Accepted

        with mock.patch.object(FileDialog, "show", press_download):
            window.add_link(url)                       # "Add link"
            self.assertTrue(wait_for(lambda: bool(files()), 15))
        self.assertEqual(len(seen), 1, "one confirm")
        self.assertTrue(any("movie.mp4" in t for t in seen[0]), seen)
        self.assertTrue(any(self.base in t for t in seen[0]), seen)
        jobs = files()
        self.assertEqual(len(jobs), 1)
        self.assertEqual(self.finished(jobs[0]), states.DONE, jobs[0].error)
        self.assertEqual(jobs[0].path, os.path.join(self.base, "movie.mp4"))


class FileWindowTest(FileJobCase):
    """0.6.1: the file window's name, folder and Cancel reach the job and,
    for a download taken from Firefox, Firefox (Cancel cancels its copy)."""

    def window(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.context import App
        from app.ipc.server import ExtensionServer
        from app.ui import main_window as mw
        self.qt = QApplication.instance() or QApplication([])
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        app = App()
        app.settings.output_dir = self.base
        server = ExtensionServer(app, path=Path(self.work) / "s.sock")
        server.start()
        self.addCleanup(server.stop)
        self.addCleanup(stop_runners, app.engine)
        window = mw.MainWindow(app, server)
        self.addCleanup(window.deleteLater)
        from unittest import mock
        # a modal error box would hang the test: record it instead
        self.errors = []
        boxes = mock.patch.object(mw.QMessageBox, "critical",
                                  side_effect=lambda *a, **k: self.errors.append(a[2]))
        boxes.start()
        self.addCleanup(boxes.stop)
        return app, window

    def offer(self, said=None):
        from app.ipc.file_requests import FileOffer
        return FileOffer(url=self.site.url("/f/movie.mp4"), name="movie.mp4",
                         answer=said.append if said is not None else None)

    def press(self, **answer):
        from unittest import mock
        from PySide6.QtWidgets import QDialog
        from app.ui.file_dialog import FileDialog

        def exec_(dialog):
            if answer.get("cancel"):
                dialog.reject()
                return QDialog.Rejected
            dialog.accept_with(name=answer.get("name"), folder=answer.get("folder"))
            return QDialog.Accepted
        return mock.patch.object(FileDialog, "show", exec_)   # the window opens without blocking

    def test_a_picked_name_and_folder_are_used_as_is(self):
        app, window = self.window()
        picked = os.path.join(self.work, "picked")
        with self.press(name="mine.mp4", folder=picked):
            app.signals.file_requested.emit(self.offer())
        jobs = [j for j in app.engine.jobs() if j.kind == "file"]
        self.assertEqual(self.errors, [])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(self.finished(jobs[0]), states.DONE, jobs[0].error)
        self.assertEqual(jobs[0].path, os.path.join(picked, "mine.mp4"))

    def test_cancel_on_a_firefox_download_cancels_firefox_copy(self):
        app, window = self.window()
        said = []
        with self.press(cancel=True):
            app.signals.file_requested.emit(self.offer(said))
        self.assertEqual(said, [True], "taken: Firefox drops its paused copy")
        self.assertEqual([j for j in app.engine.jobs() if j.kind == "file"], [])

    def test_a_token_video_is_named_after_the_page_title(self):
        # the window shows, and the file gets,
        # the page's title when the address ends in a random token
        from app.ipc.file_requests import FileOffer
        self.site.add_file("Ab3xQ9kLmZ", 2 * MIB)
        app, window = self.window()
        shown = []
        from unittest import mock
        from PySide6.QtWidgets import QDialog
        from app.ui.file_dialog import FileDialog

        def exec_(dialog):
            shown.append(dialog.name_edit.text())
            dialog.accept_with()
            return QDialog.Accepted
        with mock.patch.object(FileDialog, "show", exec_):
            app.signals.file_requested.emit(FileOffer(
                url=self.site.url("/media/Ab3xQ9kLmZ"), name="Ab3xQ9kLmZ", mime="video/mp4",
                title="My Holiday Video"))
        jobs = [j for j in app.engine.jobs() if j.kind == "file"]
        self.assertEqual((self.errors, shown), ([], ["My Holiday Video.mp4"]))
        self.assertEqual(self.finished(jobs[0]), states.DONE, jobs[0].error)
        self.assertEqual(os.path.basename(jobs[0].path), "My Holiday Video.mp4")

    def test_the_job_line_says_the_path_and_who_named_it(self):
        # the diagnostic lines for files: never the name or the address
        from app.support.report import scrub_report
        app, window = self.window()
        for answer, want in (({}, "name from=prepare"), ({"name": "mine.mp4"}, "name from=typed")):
            with self.subTest(answer=answer), self.assertLogs("app.diag", "INFO") as logs, \
                    self.press(**answer):
                app.signals.file_requested.emit(self.offer())
            job = max((j for j in app.engine.jobs() if j.kind == "file"), key=lambda j: j.id)
            line = next(r.getMessage() for r in logs.records if "kind=file" in r.getMessage())
            self.assertEqual(line, f"diag job {job.id}: kind=file path=file title shape=empty "
                                   f"len=0 {want}")
            self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                          computer="fakebox"), line)
            self.finished(job)

    def test_cancel_on_a_right_click_starts_nothing(self):
        app, window = self.window()
        with self.press(cancel=True):
            app.signals.file_requested.emit(self.offer())
        self.assertEqual([j for j in app.engine.jobs() if j.kind == "file"], [])


if __name__ == "__main__":
    unittest.main()
