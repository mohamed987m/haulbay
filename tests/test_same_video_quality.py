""""the same video" = the same page (as
before) + the same quality (the variant's attributes or its index in the
master, never URL keys) + the same audio track (name/language), through the
functions of the resume decision (core/resume). A different quality or audio
never offers "Already downloaded" or a Resume of the other row; a re-signed
link is still the same video; a row without a quality identity (older
versions) never matches. History schema v3 stores the quality and audio
identity of a row plus its size (`size_bytes`, `size_estimated`), with a
`history.db.bak-2` backup."""

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import identity  # noqa: E402
from app.context import App, DetectedStream, DetectionRequest  # noqa: E402
from app.core import resume as core_resume  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.store.history import History  # noqa: E402

PAGE = "https://video.example.invalid/watch?v=abc"
P720 = {"height": 720, "bandwidth": 2_500_000, "resolution": "1280x720",
        "codecs": "avc1.64001f,mp4a.40.2"}
P1080 = {"height": 1080, "bandwidth": 5_000_000, "resolution": "1920x1080",
         "codecs": "avc1.640028,mp4a.40.2"}


def signed(n, extra=""):
    """A stream URL with a fresh signature and a rotating unlisted token."""
    return f"https://cdn.example.invalid/v/master.m3u8?sig=s{n}&tok=t{n}{extra}"


# the measured parts' bytes of the one video these tests download
FP = "300:75=1000,150=2000"


def measured(samples=(1000, 2000)):
    """The Download window's size answer whose fingerprint is FP (default)."""
    from types import SimpleNamespace
    return SimpleNamespace(sizes={"v": SimpleNamespace(count=300, positions=[75, 150],
                                                       samples=list(samples))},
                           why="", check=None, error=0)


def ident(quality=P720, index=1, audio="English", stream=1, page=PAGE,
          duration=600.0, content=FP):
    return identity.identity_of(
        page, signed(stream), duration,
        variant=core_resume.variant_identity_from_attrs(quality, index),
        audio=core_resume.audio_identity(audio, "") if audio else None, content=content)


_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class IdentityRulesTest(unittest.TestCase):
    def test_different_quality_never_matches(self):
        self.assertFalse(identity.same_video(ident(P720, 1), ident(P1080, 2)))

    def test_same_quality_matches_also_re_signed(self):
        self.assertTrue(identity.same_video(ident(P720, 1, stream=1),
                                            ident(P720, 1, stream=2)))

    def test_re_signed_with_an_unknown_token_and_no_fingerprint_is_not_matched(self):
        # two stream keys that differ are two videos when
        # nothing was measured (a fresh download, never a
        # false "already downloaded" on a single-page site)
        self.assertFalse(identity.same_video(ident(stream=1, content=None),
                                             ident(stream=2, content=None)))

    def test_different_audio_never_matches(self):
        self.assertFalse(identity.same_video(ident(audio="English"),
                                             ident(audio="Deutsch")))

    def test_an_identity_without_quality_never_matches(self):
        legacy = identity.identity_of(PAGE, signed(1), 600.0)
        self.assertIsNone(legacy.quality)
        self.assertFalse(identity.same_video(legacy, ident()))
        self.assertFalse(identity.same_video(ident(), legacy))
        self.assertFalse(identity.same_video(legacy, legacy))

    def test_one_definition_of_a_variant(self):
        # the dialog's attrs and the resume identity of the same variant agree
        from app.hls.playlist import parse_playlist

        master = parse_playlist(
            "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1280x720,"
            'CODECS="avc1.64001f,mp4a.40.2"\nv720.m3u8\n', "https://cdn.example.invalid/m.m3u8")
        v = master.variants[0]
        from_master = core_resume.identity(master, v, None)["variant"]
        from_dialog = core_resume.variant_identity_from_attrs(P720, 0)
        self.assertTrue(core_resume.same_variant(from_master, from_dialog))


class AppMatchTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-svq-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        self.next_id = 100

    def _row(self, state, quality=P720, index=1, audio="English", path=""):
        self.next_id += 1
        job = self.app.create_job(
            stream_url=signed(self.next_id), capture=Capture(), mode="full",
            start=None, end=None, exact=False, quality=f"{quality['height']}p",
            title="T", filename_base="T", out_dir=self.work, page_url=PAGE,
            is_master=True, variant_attrs=quality, variant_index=index,
            audio_name=audio, duration=600.0, identity_content=FP)
        job.id = self.next_id
        row = self.app.engine.history_row(job)
        row.update(state=state, path=path)
        self.app.history.insert(job.id, row)
        return job.id

    def _find(self, quality, index, audio="English"):
        return self.app.find_same_video(ident(quality, index, audio, stream=999))

    def test_finished_720_then_1080_is_a_new_download(self):
        self._row("done", P720, 1)
        self.assertIsNone(self._find(P1080, 2))

    def test_finished_720_then_720_is_already_downloaded(self):
        jid = self._row("done", P720, 1)
        match = self._find(P720, 1)
        self.assertEqual((match.kind, match.row["id"]), ("done", jid))

    def test_cancelled_1080_then_1080_offers_resume(self):
        jid = self._row("cancelled", P1080, 2)
        match = self._find(P1080, 2)
        self.assertEqual((match.kind, match.row["id"]), ("resumable", jid))

    def test_cancelled_1080_then_720_offers_nothing(self):
        self._row("cancelled", P1080, 2)
        self.assertIsNone(self._find(P720, 1))

    def test_same_quality_other_audio_is_a_new_download(self):
        self._row("done", P720, 1, audio="English")
        self.assertIsNone(self._find(P720, 1, audio="Deutsch"))

    def test_a_legacy_row_never_matches(self):
        jid = self._row("done", P720, 1)
        db = sqlite3.connect(str(self.app.history.path))
        db.execute("UPDATE jobs SET identity_quality=NULL, identity_audio=NULL WHERE id=?",
                   (jid,))
        db.commit()
        db.close()
        self.assertIsNone(self._find(P720, 1))

    def test_a_part_download_keeps_todays_rule(self):
        # cuts carry no identity: they never match and are never matched
        cut = self.app.create_job(
            stream_url=signed(1), capture=Capture(), mode="range", start=10.0,
            end=20.0, exact=False, quality="720p", title="T", filename_base="T",
            out_dir=self.work, page_url=PAGE, is_master=True, variant_attrs=P720,
            variant_index=1, audio_name="English", duration=600.0)
        self.assertIsNone(cut.identity)


class WindowSeesTheChosenQualityTest(unittest.TestCase):
    """The check runs at submit, with the quality chosen in the dialog."""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-svq-win-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.window = MainWindow(self.app, self.server)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.app.engine.set_test_hooks(on_start=lambda j: None)
        # a finished 720p download of the page (the file exists)
        out = Path(self.work, "done.mp4")
        out.write_bytes(b"x")
        done = self.app.create_job(
            stream_url=signed(1), capture=Capture(), mode="full", start=None,
            end=None, exact=False, quality="720p", title="T", filename_base="T",
            out_dir=self.work, page_url=PAGE, is_master=True, variant_attrs=P720,
            variant_index=1, audio_name="English", duration=600.0, identity_content=FP)
        done.id = 7
        row = self.app.engine.history_row(done)
        row.update(state="done", path=str(out))
        self.app.history.insert(7, row)

    _extra: dict = {"size_answer": measured()}

    def _submit(self, quality, index):
        url = "http://127.0.0.1:1/master.m3u8"
        cap = Capture(headers={"Referer": "https://page.example.invalid/w"},
                      origin_host="127.0.0.1")
        req = DetectionRequest(tab_id=1, title="T", page_url=PAGE,
                               streams=[DetectedStream(playlist_url=url, capture={})])
        data = {"stream_url": url, "quality_uri": "http://127.0.0.1:1/v.m3u8",
                "quality": f"{quality['height']}p", "quality_attrs": quality,
                "quality_index": index, "audio_key": None, "audio_name": "English",
                "mode": "full", "start": None, "end": None, "exact": False,
                "filename": "T", "out_dir": self.work, "duration": 600.0}
        data.update(self._extra)
        shown = []
        with mock.patch("app.ui.already_dialog.AlreadyDownloadedDialog.exec",
                        side_effect=lambda: shown.append(1) or 0):
            self.window.submit_detection(req, data, [(url, cap)])
        return shown

    def _fingerprint_the_done_row(self, content):
        db = sqlite3.connect(str(self.app.history.path))
        db.execute("UPDATE jobs SET identity_content=? WHERE id=7", (content,))
        db.commit()
        db.close()

    def _submit_measured(self, samples):
        with mock.patch.dict(self._extra, {"size_answer": measured(samples)}):
            return self._submit(P720, 1)

    def test_another_video_of_the_same_page_and_length_is_not_already_downloaded(self):
        # a single-page site, another episode of the same length
        self._fingerprint_the_done_row("300:75=1000,150=2000")
        before = len(self.app.engine.jobs())
        self.assertEqual(self._submit_measured([1500, 2500]), [])
        self.assertEqual(len(self.app.engine.jobs()), before + 1)

    def test_the_same_video_by_its_fingerprint_is_already_downloaded(self):
        self._fingerprint_the_done_row("300:75=1000,150=2000")
        self.assertEqual(self._submit_measured([1000, 2000]), [1])

    def test_the_chosen_1080_is_not_the_finished_720(self):
        before = len(self.app.engine.jobs())
        self.assertEqual(self._submit(P1080, 2), [])
        self.assertEqual(len(self.app.engine.jobs()), before + 1)

    def test_the_chosen_720_is_already_downloaded(self):
        self.assertEqual(self._submit(P720, 1), [1])

    def _row_stream(self, url, content):
        db = sqlite3.connect(str(self.app.history.path))
        db.execute("UPDATE jobs SET identity_content=?, identity_stream=? WHERE id=7",
                   (content, identity.identity_of("", url, 600.0).stream_hash))
        db.commit()
        db.close()

    def _submit_id(self, url, answer, title="T"):
        cap = Capture(headers={}, origin_host="127.0.0.1")
        req = DetectionRequest(tab_id=1, title=title, page_url=PAGE,
                               streams=[DetectedStream(playlist_url=url, capture={})])
        data = {"stream_url": url, "quality_uri": url + "&v=720", "quality": "720p",
                "quality_attrs": P720, "quality_index": 1, "audio_key": None,
                "audio_name": "English", "mode": "full", "start": None, "end": None,
                "exact": False, "filename": "T", "out_dir": self.work, "duration": 600.0,
                "size_answer": answer}
        shown = []
        with mock.patch("app.ui.already_dialog.AlreadyDownloadedDialog.exec",
                        side_effect=lambda: shown.append(1) or 0):
            self.window.submit_detection(req, data, [(url, cap)])
        return shown

    def test_a_pre_v8_row_of_another_id_is_not_already_downloaded(self):
        # the earlier row has no fingerprint, the masters differ in id= only
        self._row_stream("http://127.0.0.1:1/master.m3u8?id=11", None)
        self.assertEqual(self._submit_id("http://127.0.0.1:1/master.m3u8?id=12",
                                         measured([1500, 2500])), [])

    def test_a_window_submitted_while_measuring_is_not_already_downloaded(self):
        # no size answer yet on the new side
        self._row_stream("http://127.0.0.1:1/master.m3u8?id=11", FP)
        self.assertEqual(self._submit_id("http://127.0.0.1:1/master.m3u8?id=12", None), [])

    def test_another_page_title_is_not_already_downloaded(self):
        # equal measured bytes, another video's title
        self.assertEqual(self._submit_id("http://127.0.0.1:1/master.m3u8?id=12",
                                         measured(), title="Another episode"), [])

    def test_the_log_says_whether_the_chosen_playlist_lists_qualities(self):
        # a next report shows whether a master ever arrived
        with self.assertLogs("haulbay", "INFO") as logs:
            self._submit(P1080, 2)
        line = next(m for m in logs.output if "from the page" in m)
        self.assertIn("1 playlist(s)", line)
        self.assertIn("lists qualities", line)
        self.assertNotIn("127.0.0.1", line)
        url = "http://127.0.0.1:1/single.m3u8"
        req = DetectionRequest(tab_id=1, title="Other", page_url=PAGE,
                               streams=[DetectedStream(playlist_url=url, capture={})])
        data = {"stream_url": url, "quality_uri": url, "quality": "", "quality_attrs": None,
                "quality_index": 0, "audio_key": None, "audio_name": "", "mode": "full",
                "start": None, "end": None, "exact": False, "filename": "S",
                "out_dir": self.work, "duration": 30.0, "size_answer": None}
        with self.assertLogs("haulbay", "INFO") as logs:
            self.window.submit_detection(req, data, [(url, Capture(headers={}, origin_host="127.0.0.1"))])
        self.assertTrue(any("is a single quality" in m for m in logs.output), logs.output)

    def test_the_match_is_logged_without_an_address(self):
        with self.assertLogs("haulbay", "INFO") as logs:
            self.assertEqual(self._submit(P720, 1), [1])
        line = next(m for m in logs.output if "earlier download" in m)
        self.assertIn("fingerprint", line)
        self.assertNotIn("127.0.0.1", line)


def build_v2(path: Path) -> None:
    db = sqlite3.connect(str(path))
    db.execute("""CREATE TABLE jobs(id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, page_url TEXT, stream_url TEXT, quality TEXT, mode TEXT,
        start REAL, end REAL, exact INTEGER, state TEXT, path TEXT, size INTEGER,
        tmp_dir TEXT, segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
        error TEXT, keep INTEGER DEFAULT 0, created REAL, updated REAL,
        last_attempt REAL, identity_page TEXT, identity_stream TEXT,
        identity_duration REAL, name TEXT, name_is_default INTEGER, reason TEXT)""")
    db.execute("INSERT INTO jobs(id,title,state,size,path,identity_page) "
               "VALUES(1,'old','done',1234,'/data/out/old.mp4','h')")
    db.execute("PRAGMA user_version=2")
    db.commit()
    db.close()


def version_of(path: Path) -> int:
    db = sqlite3.connect(str(path))
    try:
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


class ProbeLogTest(unittest.TestCase):
    """The window's probe logs what
    each playlist of the click is, so a test needs no download; no address."""

    def test_each_probed_playlist_says_what_it_is(self):
        from app.hls.probe import ProbeResult, Quality
        from app.ui.probe_worker import _ProbeThread

        answers = [ProbeResult(ok=True, is_master=True,
                               qualities=[Quality(label=str(n), uri=f"q{n}") for n in (1, 2, 3)]),
                   ProbeResult(ok=True),
                   ProbeResult(ok=False, error="no")]
        urls = [f"http://127.0.0.1:1/p{n}.m3u8?id={n}" for n in range(3)]
        thread = _ProbeThread(urls, [None] * 3, probe=lambda *a, **k: answers.pop(0))
        with self.assertLogs("haulbay", "INFO") as logs:
            thread.run()
        lines = [m for m in logs.output if "the window's playlist" in m]
        self.assertEqual(len(lines), 3, logs.output)
        self.assertIn("1 of 3: a list of 3 qualities", lines[0])
        self.assertIn("2 of 3: a single quality", lines[1])
        self.assertIn("3 of 3: not read", lines[2])
        self.assertFalse(any("127.0.0.1" in m for m in lines))


class HistoryV3Test(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sg-hv3-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = self.dir / "history.db"

    def test_v2_to_v3_adds_columns_keeps_rows_and_backs_up(self):
        build_v2(self.db)
        h = History(self.db)
        self.addCleanup(h.close)
        self.assertEqual(h.schema_version, 8)   # kind; Queues
        row = h.recent()[0]
        for col in ("identity_quality", "identity_audio", "size_bytes", "size_estimated"):
            self.assertIn(col, row)
        self.assertIsNone(row["identity_quality"])          # an older row: unknown
        self.assertEqual((row["size_bytes"], row["size_estimated"]), (1234, 0))
        bak = self.dir / "history.db.bak-2"
        self.assertEqual(version_of(bak), 2)
        assert_mode(self, bak, 0o600)

    def test_an_existing_bak_2_is_never_overwritten(self):
        build_v2(self.db)
        bak = self.dir / "history.db.bak-2"
        bak.write_bytes(b"older")
        History(self.db).close()
        self.assertEqual(bak.read_bytes(), b"older")

    def test_v0_passes_1_2_3_in_one_start(self):
        db = sqlite3.connect(str(self.db))
        db.execute("""CREATE TABLE jobs(id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT, page_url TEXT, stream_url TEXT, quality TEXT, mode TEXT,
            start REAL, end REAL, exact INTEGER, state TEXT, path TEXT, size INTEGER,
            tmp_dir TEXT, segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
            error TEXT, keep INTEGER DEFAULT 0, created REAL, updated REAL)""")
        db.execute("INSERT INTO jobs(id,title,state) VALUES(1,'w','waiting')")
        db.commit()
        db.close()
        h = History(self.db)
        self.addCleanup(h.close)
        self.assertEqual(h.schema_version, 8)
        baks = [self.dir / f"history.db.bak-{n}" for n in (0, 1, 2, 3)]
        self.assertEqual([version_of(b) for b in baks], [0, 1, 2, 3])
        times = [b.stat().st_mtime_ns for b in baks]
        self.assertEqual(times, sorted(times))
        self.assertEqual(h.recent()[0]["state"], "needs_link")


if __name__ == "__main__":
    unittest.main()
