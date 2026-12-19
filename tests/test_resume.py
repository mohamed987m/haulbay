"""A cancelled or failed download keeps its folder and its
in-memory browser capture, so Retry can pull only the missing segments and a
Re-detect can resume the same stream (re-signed URLs included)."""

import http.server
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.store import settings as cfg
from app.media import tools
from app.context import App
from app.core.engine import JobEngine, LINK_WAITING_MESSAGE
from app.store.links import LinkStore
from fixture_stream import build_hls_tracks
from test_pipeline import fresh_capture, wait_for
from helpers import make_engine, wait_stopped

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
SEGMENT_RE = re.compile(r"v-(\d+)\.m4s")


class CountingSite(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        with self.server.tracker["lock"]:
            self.server.tracker["paths"].append(path)
        if getattr(self.server, "refuse", None):
            self.send_response(int(self.server.refuse))
            self.end_headers()
            return
        if path.endswith((".m4s", ".mp4")):
            time.sleep(self.server.delay)
        return super().do_GET()


def start_site(site: str):
    handler = lambda *a, **kw: CountingSite(  # noqa: E731
        *a, directory=site, **kw)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.tracker = {"lock": threading.Lock(), "paths": []}
    httpd.delay = 0.20
    httpd.refuse = None
    httpd.site = site
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def count_segments(tracker) -> list[int]:
    with tracker["lock"]:
        paths = list(tracker["paths"])
    out = []
    for path in paths:
        m = SEGMENT_RE.search(path)
        if m:
            out.append(int(m.group(1)))
    return out


def clear_count(tracker):
    with tracker["lock"]:
        tracker["paths"].clear()


def sign_playlist(site: str, sig: str, keep: int | None = None):
    path = Path(site) / "v.m3u8"
    lines = path.read_text().splitlines()
    prefix, pairs, suffix = [], [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#EXTINF:"):
            pairs.append((line, lines[i + 1]))
            i += 2
            continue
        if line == "#EXT-X-ENDLIST":
            suffix.append(line)
        elif pairs:
            suffix.append(line)
        else:
            prefix.append(line)
        i += 1
    if keep is not None:
        pairs = pairs[:keep]
    out = []
    for line in prefix:
        if line.startswith("#EXT-X-MAP:"):
            line = re.sub(r'URI="([^"?]+)"', rf'URI="\1?sig={sig}"', line)
        out.append(line)
    for extinf, uri in pairs:
        out.extend([extinf, f"{uri}?sig={sig}"])
    out.extend(suffix)
    path.write_text("\n".join(out) + "\n")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ResumeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-resume-")
        cls.site = build_hls_tracks(cls.work, seconds=32, seg=4)
        cls.httpd, cls.base = start_site(cls.site)
        cls.playlist = Path(cls.site, "v.m3u8").read_text()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def setUp(self):
        Path(self.site, "v.m3u8").write_text(self.playlist)
        self.httpd.delay = 0.20
        clear_count(self.httpd.tracker)
        self.run_dir = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(self.run_dir, ignore_errors=True))

    def _engine(self, settings=None):
        engine, s = make_engine(self, self.run_dir, settings)
        engine.set_clock(lambda: self._now)
        engine.links = LinkStore(Path(self.run_dir) / "links")
        self._now = 1000.0
        return engine, s

    def _job(self, engine, work, mode="full"):
        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        return App.__new__(App).create_job(
            stream_url=self.base + "/v.m3u8", capture=fresh_capture(),
            mode=mode, start=None, end=None, exact=False, quality="",
            title="Resume", filename_base="Resume", out_dir=out,
            page_url="https://page.test/watch/42", is_master=False)

    def _cancel_after_two(self, engine, job):
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.segments_done >= 2, 60),
                        f"job never started: {job.state} {job.error}")
        engine.cancel(job.id)
        self.assertEqual(wait_stopped(engine, job), "cancelled",
                         f"job did not cancel: {job.state} {job.error}")
        self.assertTrue(job.tmp_dir and Path(job.tmp_dir).is_dir(),
                        "cancel must keep the partial folder")
        return sorted(int(p.stem[1:]) for p in Path(job.tmp_dir).glob("v*.seg"))

    def _wait_done(self, job):
        self.assertTrue(wait_for(
            lambda: job.state in ("done", "failed", "cancelled"), 120),
            f"job never ended: {job.state} {job.error}")
        self.assertEqual(job.state, "done", job.error)

    def test_cancel_then_retry_requests_only_missing_segments(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        on_disk = self._cancel_after_two(engine, job)
        self.assertTrue(engine.has_capture(job), "cancel must keep the capture")
        clear_count(self.httpd.tracker)
        self.httpd.delay = 0.0
        engine.continue_job(job.id)
        self._wait_done(job)
        requested = set(count_segments(self.httpd.tracker))
        missing = set(range(len(self.playlist_segments()))) - set(on_disk)
        self.assertEqual(requested, missing,
                         "retry must fetch exactly the missing segments")
        m = re.search(r"Resumed: (\d+) of (\d+) segments", job.note or "")
        self.assertIsNotNone(m, f"missing resume note: {job.note!r}")
        self.assertEqual(int(m.group(1)), len(on_disk))
        self.assertEqual(int(m.group(2)), len(self.playlist_segments()))

    def test_cancel_then_redetect_resigns_and_reuses_the_folder(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        on_disk = self._cancel_after_two(engine, job)
        folder = job.tmp_dir
        clear_count(self.httpd.tracker)
        self.httpd.delay = 0.0
        sign_playlist(self.site, "new")
        engine.rebind(job.id, fresh_capture())
        self._wait_done(job)
        self.assertEqual(job.tmp_dir, "", "a done job removes its work folder")
        requested = count_segments(self.httpd.tracker)
        for index in on_disk:
            self.assertNotIn(index, requested,
                             f"re-detect downloaded already-complete segment {index}")
        self.assertIn("Resumed:", job.note or "")
        self.assertNotIn("starting over", job.note or "")
        self.assertFalse(Path(folder).exists())

    def test_changed_playlist_starts_over_and_says_so(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        on_disk = self._cancel_after_two(engine, job)
        self.assertTrue(on_disk, "the first run should have saved a segment")
        clear_count(self.httpd.tracker)
        self.httpd.delay = 0.0
        sign_playlist(self.site, "new", keep=4)
        engine.rebind(job.id, fresh_capture())
        self._wait_done(job)
        self.assertIn("The stream changed, starting over", job.note or "")
        requested = set(count_segments(self.httpd.tracker))
        self.assertTrue(requested & set(on_disk),
                        "a changed stream must download the kept segments again")
        self.assertEqual(requested, {0, 1, 2, 3})

    def test_remove_deletes_the_kept_folder_and_scrubs_the_capture(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        self._cancel_after_two(engine, job)
        folder = job.tmp_dir
        capture = job.capture
        engine.remove(job.id)
        self.assertFalse(Path(folder).exists(), "Remove must delete the folder")
        self.assertEqual(capture.headers, {})
        self.assertEqual(capture.user_agent, "")
        self.assertIsNone(engine.job(job.id))

    def test_keep_partial_hours_zero_restores_delete_on_cancel(self):
        settings = cfg.Settings(output_dir=os.path.join(self.run_dir, "out"),
                                auto_clean_partials=True, partials_keep_hours=0)
        engine, _s = self._engine(settings)
        job = self._job(engine, self.run_dir)
        folder = None
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.segments_done >= 2, 60),
                        f"job never started: {job.state} {job.error}")
        folder = job.tmp_dir
        engine.cancel(job.id)
        self.assertEqual(wait_stopped(engine, job), "cancelled")
        self.assertEqual(job.tmp_dir, "")
        self.assertFalse(Path(folder).exists())
        self.assertFalse(engine.has_capture(job))

    def test_startup_sweep_keeps_fresh_and_drops_orphan_and_old(self):
        jobs = Path(self.run_dir, "jobs")
        jobs.mkdir(parents=True, exist_ok=True)
        fresh = jobs / "11-fresh"
        old = jobs / "12-old"
        orphan = jobs / "13-orphan"
        crash = jobs / "14-crash"
        paused = jobs / "15-paused"
        for folder in (fresh, old, orphan, crash, paused):
            folder.mkdir()
            (folder / "v00000000.seg").write_bytes(b"data")
        old_time = time.time() - 25 * 3600
        os.utime(old, (old_time, old_time))
        os.utime(paused, (old_time, old_time))

        engine, _settings = self._engine(cfg.Settings(
            output_dir=os.path.join(self.run_dir, "out"),
            auto_clean_partials=True))        # age cleanup is opt-in
        history = engine.history
        row = {"title": "t", "state": "cancelled", "tmp_dir": str(fresh)}
        history.insert(11, row)
        history.insert(12, dict(row, state="failed", tmp_dir=str(old)))
        history.insert(14, dict(row, state="downloading", tmp_dir=str(crash)))
        history.insert(15, dict(row, state="paused", tmp_dir=str(paused)))
        engine.recover_interrupted()
        self.assertTrue(fresh.exists(), "a fresh cancelled folder must survive")
        self.assertFalse(old.exists(), "a folder older than 24 h must be deleted")
        self.assertFalse(orphan.exists(), "a folder with no history row must go")
        self.assertTrue(crash.exists(), "a crash folder is kept for Re-detect")
        # a paused row is recovered to cancelled; its parts' age starts
        # at the recovery, so the sweep right after it keeps them
        self.assertTrue(paused.exists(), "a paused job's parts survive its recovery")
        rows = {r["id"]: r for r in history.recent(20)}
        self.assertEqual(rows[11]["tmp_dir"], str(fresh))
        self.assertEqual(rows[12]["tmp_dir"], "", "deleted folder must be cleared")
        self.assertEqual(rows[14]["state"], "cancelled")   # recovered
        self.assertTrue(rows[14]["tmp_dir"])
        self.assertIn("re-detect", (rows[14]["error"] or "").lower())
        self.assertEqual(rows[15]["state"], "cancelled")
        self.assertEqual(rows[15]["tmp_dir"], str(paused))

    def test_capture_survives_past_an_hour_and_is_never_written_to_disk(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        self._cancel_after_two(engine, job)
        self.assertTrue(engine.has_capture(job))
        self._now += 7200
        self.assertTrue(engine.has_capture(job),
                        "captures no longer expire after 60 minutes")
        self.assertTrue(job.capture.headers)
        for path in Path(self.run_dir).rglob("*"):
            if path.is_file() and "links" not in path.parts:
                data = path.read_bytes()
                self.assertNotIn(b"session=abc", data, f"capture leaked into {path}")
                self.assertNotIn(b"Referer", data, f"capture leaked into {path}")

    def test_retry_two_hours_later_resumes_only_missing_segments(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        on_disk = self._cancel_after_two(engine, job)
        clear_count(self.httpd.tracker)
        self.httpd.delay = 0.0
        self._now += 7200
        engine.continue_job(job.id)
        self._wait_done(job)
        requested = set(count_segments(self.httpd.tracker))
        missing = set(range(len(self.playlist_segments()))) - set(on_disk)
        self.assertEqual(requested, missing)
        self.assertIn("Resumed:", job.note or "")

    def test_retry_after_app_restart_uses_the_private_link_file(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        on_disk = self._cancel_after_two(engine, job)
        self.assertTrue(engine.links.exists(job.id))
        row = next(r for r in engine.history.recent(20) if r["id"] == job.id)
        clear_count(self.httpd.tracker)
        self.httpd.delay = 0.0

        restarted, _s2 = make_engine(self, self.run_dir)
        restarted.links = LinkStore(Path(self.run_dir) / "links")
        revived = restarted.adopt_history(row)
        self.assertTrue(restarted.has_capture(revived),
                        "the private link file restores the non-secret headers")
        restarted.continue_job(revived.id)
        self._wait_done(revived)
        requested = set(count_segments(self.httpd.tracker))
        missing = set(range(len(self.playlist_segments()))) - set(on_disk)
        self.assertEqual(requested, missing)
        self.assertEqual(revived.stream.playlist_url, self.base + "/v.m3u8")
        self.assertNotIn("Cookie", revived.capture.headers,
                         "the default private link file has no cookies")

    def test_downloaded_bytes_count_the_kept_parts_after_a_restart(self):
        # the Size column's "downloaded" part is the engine's real
        # byte count; after a restart it starts from the kept parts, not 0
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        self._cancel_after_two(engine, job)
        kept = sum(p.stat().st_size for p in Path(job.tmp_dir).glob("*.seg"))
        self.assertGreater(kept, 0)
        row = next(r for r in engine.history.recent(20) if r["id"] == job.id)
        self.httpd.delay = 0.0
        restarted, _s2 = make_engine(self, self.run_dir)
        restarted.links = LinkStore(Path(self.run_dir) / "links")
        revived = restarted.adopt_history(row)
        # counted in the background (never on the GUI thread)
        wait_for(lambda: revived.bytes_done == kept, 10)
        self.assertEqual(revived.bytes_done, kept, "the kept parts are counted")
        restarted.continue_job(revived.id)
        self._wait_done(revived)
        site = Path(self.site)
        total = (site / "init-v.mp4").stat().st_size + sum(
            (site / name).stat().st_size for name in self.playlist_segments())
        self.assertEqual(revived.bytes_done, total,
                         "downloaded = kept parts + the newly fetched ones")


    def test_retry_from_link_file_with_audio_group_tab_playlists(self):
        """Retry after a restart loads tab_playlists
        from JSON as lists; _plan must not crash in choose_audio."""
        Path(self.site, "master.m3u8").write_text(
            "#EXTM3U\n"
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",'
            'LANGUAGE="en",DEFAULT=YES,URI="a.m3u8"\n'
            '#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x480,AUDIO="aud"\n'
            "v.m3u8\n")
        engine, _s = self._engine()
        out = os.path.join(self.run_dir, "out")
        os.makedirs(out, exist_ok=True)
        job = App.__new__(App).create_job(
            stream_url=self.base + "/master.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Group", filename_base="Group", out_dir=out,
            page_url="https://page.test/watch/42", is_master=True,
            variant_uri=self.base + "/v.m3u8",
            tab_playlists=[(self.base + "/a.m3u8", 9)])
        self._cancel_after_two(engine, job)
        row = next(r for r in engine.history.recent(20) if r["id"] == job.id)
        self.httpd.delay = 0.0

        restarted, _s2 = make_engine(self, self.run_dir)
        restarted.links = LinkStore(Path(self.run_dir) / "links")
        revived = restarted.adopt_history(row)
        restarted.continue_job(revived.id)
        self._wait_done(revived)
        self.assertEqual(revived.state, "done",
                         f"retry ended {revived.state}: {revived.error}")

    def test_retry_403_switches_to_waiting_for_the_browser(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        self._cancel_after_two(engine, job)
        self.httpd.delay = 0.0
        self.httpd.refuse = 403
        self.addCleanup(lambda: setattr(self.httpd, "refuse", None))
        engine.continue_job(job.id)
        self.assertTrue(wait_for(lambda: job.state == "needs_link", 20),
                        f"{job.state}: {job.error}")
        self.assertEqual(job.error, LINK_WAITING_MESSAGE)
        self.assertEqual(job.state, "needs_link")
        self.assertTrue(Path(job.tmp_dir).is_dir(), "waiting keeps the partials")
        self.assertTrue(engine.links.exists(job.id))

    def test_link_file_is_private_and_secrets_are_opt_in(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        job.id = 8701
        job.capture.headers.update({"Cookie": "session=secret-cookie",
                                    "Authorization": "Bearer secret-token"})
        engine.links.save(job, remember=False)
        path = engine.links.path(job.id)
        assert_mode(self, path, 0o600)
        assert_mode(self, path.parent, 0o700)
        raw = path.read_text()
        self.assertNotIn("secret-cookie", raw)
        self.assertNotIn("secret-token", raw)
        engine.links.save(job, remember=True)
        raw = path.read_text()
        self.assertIn("secret-cookie", raw)
        self.assertIn("secret-token", raw)
        assert_mode(self, path, 0o600)

    def test_saved_secrets_never_reach_history_or_logs(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        token = "TOKEN-15b-PRIVATE"
        job.stream.playlist_url += f"?token={token}"
        job.capture.headers.update({"Cookie": "session=COOKIE-15b-PRIVATE"})
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.segments_done >= 2, 60))
        engine.cancel(job.id)
        self.assertEqual(wait_stopped(engine, job), "cancelled")
        self.assertIn(token, engine.links.path(job.id).read_text())
        history = Path(self.run_dir, "test.db").read_bytes()
        self.assertNotIn(token.encode(), history)
        self.assertNotIn(b"COOKIE-15b-PRIVATE", history)
        for path in Path(self.run_dir).rglob("*"):
            if path.is_file() and path != engine.links.path(job.id):
                self.assertNotIn(token.encode(), path.read_bytes(), str(path))
                self.assertNotIn(b"COOKIE-15b-PRIVATE", path.read_bytes(), str(path))

    def test_remove_done_age_and_sweep_delete_the_link_file(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        self._cancel_after_two(engine, job)
        self.assertTrue(engine.links.exists(job.id))
        engine.remove(job.id)
        self.assertFalse(engine.links.exists(job.id))

        engine2, _s2 = self._engine()
        done = self._job(engine2, self.run_dir)
        engine2.submit(done)
        self._wait_done(done)
        self.assertFalse(engine2.links.exists(done.id))

        engine3, _s3 = self._engine(cfg.Settings(
            output_dir=os.path.join(self.run_dir, "out"),
            auto_clean_partials=True))        # age cleanup is opt-in
        old = self._job(engine3, self.run_dir)
        old.id = 8801
        engine3.links.save(old, remember=False)
        old_path = engine3.links.path(old.id)
        old_time = time.time() - 25 * 3600
        os.utime(old_path, (old_time, old_time))
        engine3.history.insert(old.id, dict(
            title="old", state="failed", page_url="https://page.test/x",
            stream_url="https://cdn.test/x.m3u8", tmp_dir=""))
        engine3.recover_interrupted()
        self.assertFalse(old_path.exists(), "the age sweep must delete stale links")
        orphan = engine3.links.path(9999)
        orphan.write_text("{}")
        engine3.recover_interrupted()
        self.assertFalse(orphan.exists(), "an orphan link file must go")

    def playlist_segments(self):
        return [line for line in self.playlist.splitlines()
                if line and not line.startswith("#")]


class LinkRoundTripTest(unittest.TestCase):
    """What Retry loads from the private link file must
    be usable by choose_audio (tuples come back from JSON as lists)."""

    EN = "https://cdn.example.test/hls/a/en.m3u8?sig=ROTATED"
    ES = "https://cdn.example.test/hls/a/es.m3u8"

    def _round_trip(self, **kw):
        from app.hls.keys import stable_url_key

        root = tempfile.mkdtemp(prefix="sg-link-rt-")
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        store = LinkStore(Path(root) / "links")
        job = App.__new__(App).create_job(
            stream_url="https://cdn.example.test/hls/master.m3u8",
            capture=fresh_capture(), mode="full", start=None, end=None,
            exact=False, quality="", title="Trip", filename_base="Trip",
            out_dir=root, page_url="https://page.example.invalid/watch",
            is_master=True, **kw)
        job.id = 7
        store.save(job)
        loaded = App.__new__(App).create_job(
            stream_url="", capture=fresh_capture(), mode="full", start=None,
            end=None, exact=False, quality="", title="", filename_base="",
            out_dir=root, page_url="", is_master=False)
        loaded.id = 7
        self.assertTrue(store.apply(loaded))
        return loaded, stable_url_key

    def test_link_round_trip_tab_playlists_choose_audio(self):
        from app.hls import audio
        from test_audio_choice import parse

        loaded, _key = self._round_trip(
            tab_playlists=[(self.EN, 9), (self.ES, 5)])
        chosen, rule, _ = audio.choose_audio(
            parse().renditions, tab_playlists=loaded.tab_playlists)
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "English (US) original")

    def test_link_round_trip_keeps_audio_key(self):
        from app.hls import audio
        from test_audio_choice import parse

        from app.hls.keys import stable_url_key
        want = stable_url_key(self.ES)
        loaded, _key = self._round_trip(audio_key=want)
        self.assertEqual(loaded.audio_key, want)
        chosen, rule, _ = audio.choose_audio(
            parse().renditions, want_key=loaded.audio_key)
        self.assertEqual(rule, "user")
        self.assertEqual(chosen.name, "Español (Latinoamérica)")


if __name__ == "__main__":
    unittest.main()
