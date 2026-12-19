"""Fast, honest sizes. Every quality
in the list gets a close size within 5 s from 2 REAL parts fetched whole
with plain GETs (same two positions in every quality, audio once); HEAD
answers are never used for a size; a declared rate x duration is never
shown anywhere (list, form, row, popup); the chosen quality refines and
its parts are reused by the download (never fetched twice). The size
record keeps which of the old checks failed and every part's size.

Fixture: a local site with 7 qualities, variable part sizes (the first two
parts of every track 2x and 1.5x, then +-10 % noise), separate audio, a
slow server (0.2 s per request), a HEAD that is refused (or lies) and a
Range header that is ignored - the answers the old sampler gave up on.
The declared rates are 3x (peak) and 2x (average) the real rates, so a
declared number would be visible. Invented hosts only."""

import http.server
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from app.core import size_record, stream_size  # noqa: E402
from app.hls import size as hls_size  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ui import view_model as vm  # noqa: E402

QUALITIES = 7
PARTS = 60
SECONDS = 4.0


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class SevenSite:
    """7 qualities + one audio track, served slowly, every request logged."""

    def __init__(self, delay: float = 0.2, head: str = "refuse"):
        assert head in ("refuse", "lie", "ok")
        self.delay, self.head = delay, head
        self.log: list[tuple[str, str]] = []
        self.lock = threading.Lock()
        self._httpd = None

    @staticmethod
    def part_bytes(track: str, i: int) -> int:
        base = 8_000 if track == "a" else 20_000 * (int(track[1:]) + 1)
        noise = random.Random(f"{track}-{i}").uniform(0.9, 1.1)
        start = 2.0 if i == 0 else 1.5 if i == 1 else 1.0
        return int(base * noise * start)

    def true_total(self, q: int) -> int:
        return sum(self.part_bytes(f"v{q}", i) + self.part_bytes("a", i) for i in range(PARTS))

    def rate(self, q: int) -> int:
        """The real bits per second of quality q (video + audio)."""
        return int(self.true_total(q) * 8 / (PARTS * SECONDS))

    def declared_numbers(self) -> set:
        """The texts a declared rate x duration would show."""
        out = set()
        for q in range(QUALITIES):
            for factor in (2, 3):
                n = int(self.rate(q) * factor * PARTS * SECONDS / 8)
                out.add(vm.approx_size(n).lstrip("~"))
                out.add(vm.human_size(n))
        return out

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    @property
    def master_url(self) -> str:
        return self.base + "/master.m3u8"

    def variant_url(self, q: int) -> str:
        return f"{self.base}/v{q}/index.m3u8"

    @property
    def audio_url(self) -> str:
        return self.base + "/a/index.m3u8"

    def text(self, path: str) -> str | None:
        if path == "/master.m3u8":
            lines = ["#EXTM3U",
                     f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,'
                     f'URI="{self.audio_url}"']
            for q in range(QUALITIES):
                lines += [f"#EXT-X-STREAM-INF:BANDWIDTH={self.rate(q) * 3},"
                          f"AVERAGE-BANDWIDTH={self.rate(q) * 2},"
                          f'RESOLUTION={(q + 1) * 160}x{(q + 1) * 90},AUDIO="aud"',
                          self.variant_url(q)]
            return "\n".join(lines) + "\n"
        if path.endswith("/index.m3u8"):
            track = path.split("/")[1]
            lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4", "#EXT-X-PLAYLIST-TYPE:VOD"]
            for i in range(PARTS):
                lines += [f"#EXTINF:{SECONDS},", f"{self.base}/{track}/s{i}.ts"]
            return "\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n"
        return None

    def gets(self, prefix: str = "/") -> list[str]:
        with self.lock:
            return [p for m, p in self.log if m == "GET" and p.startswith(prefix)]

    def start(self) -> "SevenSite":
        site = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self, head: bool):
                method = "HEAD" if head else ("GET-RANGE" if self.headers.get("Range") else "GET")
                with site.lock:
                    site.log.append((method, self.path))
                time.sleep(site.delay)
                text = site.text(self.path)
                if text is not None:
                    body, ctype = text.encode(), "application/vnd.apple.mpegurl"
                else:
                    track, name = self.path.split("/")[1:3]
                    if track == "gone":           # a link the site refuses
                        self.send_response(403)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = b"\x47" * site.part_bytes(track, int(name[1:].split(".")[0]))
                    ctype = "video/mp2t"
                    if head and site.head == "refuse":
                        self.send_response(403)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                length = len(body) * (2 if head and site.head == "lie" else 1)
                self.send_response(200)          # Range is ignored on purpose
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(length))
                self.end_headers()
                if not head:
                    self.wfile.write(body)

            def do_GET(self):
                self._answer(False)

            def do_HEAD(self):
                self._answer(True)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


CAPTURE = Capture(headers={"User-Agent": "Fixture"}, user_agent="Fixture",
                  origin_host="127.0.0.1")


class MeasureCase(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-measure-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db")

    def site(self, **kw) -> SevenSite:
        site = SevenSite(**kw).start()
        self.addCleanup(site.stop)
        return site

    def measure_all(self, site, service=None):
        service = service or stream_size.SizeService()
        answers, lock = {}, threading.Lock()
        t0 = time.monotonic()
        for q in range(QUALITIES):
            def done(answer, q=q):
                with lock:
                    answers[q] = (answer, time.monotonic() - t0)
            service.request(site.master_url, CAPTURE, done,
                            variant_uri=site.variant_url(q), audio_uri=site.audio_url)
        end = time.monotonic() + 30
        while len(answers) < QUALITIES and time.monotonic() < end:
            time.sleep(0.02)
        return answers, service


class EveryQualityTest(MeasureCase):
    def test_every_quality_has_a_close_size_within_five_seconds(self):
        site = self.site()
        answers, _service = self.measure_all(site)
        self.assertEqual(len(answers), QUALITIES)
        for q, (answer, seconds) in answers.items():
            self.assertLessEqual(seconds, 5.0, f"quality {q} after {seconds:.1f} s")
            self.assertTrue(answer is not None and answer.total, (q, answer))
            error = abs(answer.total - site.true_total(q)) / site.true_total(q)
            self.assertLessEqual(error, 0.10, f"quality {q}: {error:.1%} off")

    def test_every_quality_is_measured_by_two_parts_and_the_audio_once(self):
        site = self.site(delay=0.0)
        self.measure_all(site)
        for q in range(QUALITIES):
            self.assertEqual(sorted(site.gets(f"/v{q}/s")), sorted(
                f"/v{q}/s{p}.ts" for p in hls_size.measure_positions(PARTS)))
        self.assertEqual(len(site.gets("/a/s")), 2)
        self.assertEqual(site.gets("/master.m3u8"), [])   # the dialog names both URIs

    def test_a_head_that_lies_still_gets_sizes(self):
        site = self.site(delay=0.0, head="lie")
        answers, _s = self.measure_all(site)
        for q, (answer, _t) in answers.items():
            self.assertLessEqual(abs(answer.total - site.true_total(q)) / site.true_total(q), 0.10)

    def test_the_popup_question_without_a_quality_measures_the_highest(self):
        site = self.site(delay=0.0)
        got = []
        stream_size.SizeService().request(site.master_url, CAPTURE, got.append)
        end = time.monotonic() + 10
        while not got and time.monotonic() < end:
            time.sleep(0.02)
        q = QUALITIES - 1
        self.assertLessEqual(abs(got[0].total - site.true_total(q)) / site.true_total(q), 0.10)


class AnswerLineTest(MeasureCase):
    """Each fresh size answer (the window's or the
    pop-up's) as numbers and fixed words; a cached answer is not repeated."""

    def ask(self, service, url):
        got = []
        service.request(url, CAPTURE, got.append)
        end = time.monotonic() + 10
        while not got and time.monotonic() < end:
            time.sleep(0.02)
        return got[0]

    def lines(self, logs):
        from app.support.report import scrub_report
        out = [r.getMessage() for r in logs.records if "size answer" in r.getMessage()]
        for line in out:
            self.assertNotIn("127.0.0.1", line)
            self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                          computer="fakebox"), line)
        return out

    def test_a_measured_answer_once(self):
        site = self.site(delay=0.0)
        service = stream_size.SizeService()
        with self.assertLogs("app.diag", "INFO") as logs:
            answer = self.ask(service, site.master_url)
            self.ask(service, site.master_url)          # from the cache: no second line
        parts = sum(len(pl.segments) for pl in answer.media.values())
        measured = sum(len(t.samples) for t in answer.sizes.values())
        quality = {2: "sampled", 3: "measured"}[answer.quality]
        self.assertEqual(self.lines(logs), [
            f"diag size answer measure: total={answer.total / 1048576:.1f}MiB "
            f"quality={quality} measured={measured}/{parts} encrypted=no why=none"])

    def test_a_refused_answer_says_why(self):
        refused = stream_size.StreamSize(0, hls_size.ROUGH, why=stream_size.WHY_REFUSED)
        service = stream_size.SizeService(measure_fn=lambda *a, **k: refused)
        with self.assertLogs("app.diag", "INFO") as logs:
            self.ask(service, "http://127.0.0.1:1/master.m3u8")
        self.assertEqual(self.lines(logs), [
            "diag size answer measure: total=none quality=rough measured=0/0 "
            "encrypted=no why=refused"])


class PositionsTest(unittest.TestCase):
    def test_one_early_part_that_is_not_the_first_and_one_in_the_middle(self):
        self.assertEqual(hls_size.measure_positions(60), [15, 30])
        for n in range(2, 200):
            pos = hls_size.measure_positions(n)
            self.assertNotIn(0, pos, n)
            self.assertTrue(all(0 < p < n for p in pos), n)
        self.assertEqual(hls_size.measure_positions(1), [0])
        self.assertEqual(hls_size.measure_positions(0), [])


class NoHeadForSizesTest(MeasureCase):
    def test_no_head_request_is_used_for_a_size(self):
        site = self.site(delay=0.0)
        service = stream_size.SizeService()
        self.measure_all(site, service)
        # one diagnosis per stream (two header-only requests), never per part
        heads = [p for m, p in site.log if m == "HEAD"]
        self.assertEqual(len(heads), 1, heads)
        self.assertEqual(len([p for m, p in site.log if m == "GET-RANGE"]), 1)

    def test_the_diagnosis_names_the_old_check_that_failed(self):
        site = self.site(delay=0.0)
        answers, service = self.measure_all(site)
        end = time.monotonic() + 10       # the diagnosis runs after the answer
        while not (service.check(site.master_url) or {}).get("verdict") and \
                time.monotonic() < end:
            time.sleep(0.02)
        check = service.check(site.master_url)
        self.assertEqual(check["head"], 403)
        self.assertEqual(check["get"], 200)
        self.assertFalse(check["content_range"])
        self.assertEqual(check["verdict"], "one refused")
        self.assertGreater(check["bytes"], 0)


class RefineAndReuseTest(MeasureCase):
    def test_the_chosen_quality_refines_once_and_keeps_its_parts(self):
        site = self.site(delay=0.0)
        _answers, service = self.measure_all(site)
        got = []
        service.refine(site.master_url, CAPTURE, got.append,
                       variant_uri=site.variant_url(3), audio_uri=site.audio_url)
        end = time.monotonic() + 15
        while not got and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(0.2)
        self.assertEqual(len(got), 1)
        self.assertLessEqual(len(site.gets("/v3/s")), hls_size.REFINE_PARTS)
        self.assertGreater(len(site.gets("/v3/s")), 2)
        self.assertLessEqual(abs(got[0].total - site.true_total(3)) / site.true_total(3), 0.05)
        parts = service.take_parts(site.master_url, [site.variant_url(3), site.audio_url])
        self.assertEqual(len(parts), len(site.gets("/v3/s")) + len(site.gets("/a/s")))
        self.assertTrue(all(os.path.getsize(p) > 0 for p in parts.values()))
        # the other qualities' parts went with the stream's release
        left = [f for f in Path(self.work).rglob("*.seg") if str(f) not in parts.values()]
        self.assertEqual(left, [])

    def test_closing_the_window_deletes_the_measured_parts(self):
        site = self.site(delay=0.0)
        _answers, service = self.measure_all(site)
        self.assertTrue(list(Path(self.work).rglob("*.seg")))
        service.release(site.master_url)
        self.assertEqual(list(Path(self.work).rglob("*.seg")), [])


class NoDeclaredNumberTest(MeasureCase):
    def test_a_failed_quality_says_unknown_with_a_reason_never_a_guess(self):
        answer = stream_size.StreamSize(0, hls_size.ROUGH, why=stream_size.WHY_REFUSED)
        text, hover = vm.measured_size_text(answer)
        self.assertEqual(text, vm.SIZE_UNKNOWN)
        self.assertIn("refused", hover)

    def test_the_popup_reply_has_no_total_without_measured_parts(self):
        from types import SimpleNamespace
        from app.context import App

        class Refusing:
            def request(self, url, capture, done, **kw):
                done(stream_size.StreamSize(0, hls_size.ROUGH, why="x"))
        fake = SimpleNamespace(sizes=Refusing(), **{"_capture_from": lambda c, u: CAPTURE})
        replies = []
        App.handle_size_request(fake, {"streams": [{"playlistUrl": "https://cdn.example.invalid/m"}]},
                                replies.append)
        self.assertIsNone(replies[0]["sizes"][0]["total"])


class EdgeCaseTest(MeasureCase):
    """Byte ranges, encrypted parts, refusals, the byte cap, the adoption's
    path check and the download order."""

    def media(self, lines):
        from app.hls.playlist import parse_playlist
        return parse_playlist("#EXTM3U\n#EXT-X-TARGETDURATION:4\n" + "\n".join(lines)
                              + "\n#EXT-X-ENDLIST\n", "https://cdn.example.invalid/v.m3u8")

    def test_byte_range_parts_are_exact_without_a_request(self):
        lines = []
        for i in range(10):
            lines += ["#EXTINF:4.0,", f"#EXT-X-BYTERANGE:{1000 + i}@{i * 2000}",
                      "https://cdn.example.invalid/one.ts"]
        store = stream_size.TrackStore(keep=False)
        track = store.measure("u", self.media(lines), CAPTURE, [2, 5])
        self.assertEqual(sum(track.sizes.samples), sum(1000 + i for i in range(10)))
        self.assertEqual(track.parts, {})        # nothing fetched, nothing kept

    def test_an_encrypted_part_is_counted_but_never_kept(self):
        site = self.site(delay=0.0)
        lines = ['#EXT-X-KEY:METHOD=AES-128,URI="https://keys.example.invalid/k"']
        for i in range(PARTS):
            lines += ["#EXTINF:4.0,", f"{site.base}/v0/s{i}.ts"]
        store = stream_size.TrackStore()
        track = store.measure("enc", self.media(lines), CAPTURE, [15])
        self.assertEqual(track.sizes.samples, [site.part_bytes("v0", 15)])
        self.assertEqual(track.parts, {})
        self.assertEqual(list(Path(self.work).rglob("*.seg")), [])

    def test_refused_parts_say_size_unknown_with_the_reason(self):
        site = self.site(delay=0.0)
        lines = []
        for i in range(PARTS):
            lines += ["#EXTINF:4.0,", f"{site.base}/gone/s{i}.ts"]
        store = stream_size.TrackStore(keep=False)
        track = store.measure("gone", self.media(lines), CAPTURE, [15, 30])
        answer = stream_size.answer_of({"v": self.media(lines)}, {"v": track})
        self.assertEqual(answer.total, 0)
        self.assertEqual(vm.measured_size_text(answer)[1], stream_size.WHY_REFUSED)
        self.assertEqual(len(site.gets("/gone/")), 1, "a refusal ends the track's asking")

    def test_the_refinement_stops_at_the_byte_cap(self):
        from unittest import mock
        site = self.site(delay=0.0)
        service = stream_size.SizeService()
        got = []
        with mock.patch.object(hls_size, "REFINE_BYTES", 100_000):
            service.refine(site.master_url, CAPTURE, got.append,
                           variant_uri=site.variant_url(6), audio_uri=site.audio_url)
            end = time.monotonic() + 10
            while not got and time.monotonic() < end:
                time.sleep(0.02)
        self.assertTrue(got)
        self.assertLess(len(site.gets("/v6/s")), hls_size.REFINE_PARTS)

    def test_a_part_outside_the_apps_folder_is_never_adopted(self):
        from types import SimpleNamespace
        from app.core import size_estimate
        from app.core.job import SegTask
        from app.hls.keys import stable_url_key
        outside = Path(self.work).parent / "not-ours.seg"
        url = "https://cdn.example.invalid/v/s1.ts"
        task = SegTask("v", 1, url, str(Path(self.work) / "v00000001.seg"))
        job = SimpleNamespace(measured_parts={(stable_url_key(url), (), 1): str(outside)})
        self.assertEqual(size_estimate.adopt(job, [task], []), 0)
        self.assertFalse(task.skip)

    def test_video_and_audio_parts_are_fetched_in_media_order(self):
        from app.core import engine_fetch
        from app.core.job import SegTask
        v = [SegTask("i", -1, "i", "i")] + [SegTask("v", i, f"v{i}", f"v{i}") for i in range(4)]
        a = [SegTask("a", i, f"a{i}", f"a{i}") for i in range(8)]
        order = [t.uri for t in engine_fetch.interleaved(v, a)]
        self.assertEqual(order[0], "i")
        self.assertLess(order.index("a0"), order.index("v1"))
        self.assertEqual(sorted(order), sorted(t.uri for t in v + a))


class ReviewFixTest(MeasureCase):
    """A part that lands after its track was handed over is
    deleted; nothing is kept after close; ranged parts are fetched as
    ranges; a part the adoption cannot move is deleted."""

    def media(self, site, ranged=False):
        from app.hls.playlist import parse_playlist
        lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4"]
        for i in range(PARTS):
            lines.append("#EXTINF:4.0,")
            if ranged and i == 15:
                lines.append("#EXT-X-BYTERANGE:1000@0")
            lines.append(f"{site.base}/v0/s{i}.ts")
        return parse_playlist("\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n", site.base + "/v.m3u8")

    def test_a_part_landing_after_the_hand_over_is_not_kept(self):
        site = self.site(delay=0.5)
        store = stream_size.TrackStore()
        worker = threading.Thread(target=store.measure, args=("u", self.media(site), CAPTURE, [15]))
        worker.start()
        time.sleep(0.2)                 # the part is in flight
        self.assertEqual(store.take(["u"]), {})
        worker.join(10)
        self.assertEqual(list(Path(self.work).rglob("*.seg")), [])
        self.assertEqual(store.take(["u"]), {}, "a late part reached a handed-over track")

    def test_nothing_is_fetched_or_kept_after_close(self):
        site = self.site(delay=0.0)
        store = stream_size.TrackStore()
        store.measure("u", self.media(site), CAPTURE, [15])
        store.close()
        self.assertEqual(list(Path(self.work).rglob("measure-*")), [])
        store.measure("u", self.media(site), CAPTURE, [30])
        self.assertEqual(site.gets("/v0/s30"), [])
        self.assertEqual(list(Path(self.work).rglob("measure-*")), [])

    def test_a_ranged_part_among_whole_parts_is_exact_without_a_request(self):
        site = self.site(delay=0.0)
        store = stream_size.TrackStore()
        track = store.measure("u", self.media(site, ranged=True), CAPTURE, [15, 30])
        self.assertEqual(track.sizes.samples, [1000, site.part_bytes("v0", 30)])
        self.assertEqual(site.gets("/v0/s15"), [])
        self.assertEqual(list(track.parts), [30], "a ranged part is never kept as a whole file")

    def test_a_part_the_adoption_cannot_move_is_deleted(self):
        from types import SimpleNamespace
        from unittest import mock
        from app.core import size_estimate, stream_size as ss
        from app.core.job import SegTask
        from app.hls.keys import stable_url_key
        from app.store import workdir
        folder = workdir.jobs_root() / "measure-test"
        folder.mkdir(parents=True)
        part = folder / "a.seg"
        part.write_bytes(b"x" * 10)
        url = "https://cdn.example.invalid/v/s1.ts"
        task = SegTask("v", 1, url, str(Path(self.work) / "v00000001.seg"))
        job = SimpleNamespace(measured_parts={(stable_url_key(url), (), 1): str(part)})
        with mock.patch.object(size_estimate.os, "replace", side_effect=OSError("cross-device")):
            self.assertEqual(size_estimate.adopt(job, [task], []), 0)
        self.assertFalse(part.exists())
        self.assertIsNotNone(ss)


class RecordTest(MeasureCase):
    def setUp(self):
        super().setUp()
        # the record is written only with detailed logs on
        self.addCleanup(setattr, size_record, "ENABLED", size_record.ENABLED)
        size_record.ENABLED = True

    def test_the_record_keeps_the_check_and_every_part_size(self):
        record = size_record.open_for(7)
        record.check({"head": 403, "get": 200, "content_range": False, "bytes": 163840,
                      "encoding": "identity", "verdict": "one refused",
                      "url": "https://cdn.example.invalid/secret"})
        record.parts({"v": [3, 3, 3, 0, {0: 400_000, 1: 160_000, 2: 170_000}, []]})
        record.save()
        data = size_record.load_recent(1)[0]
        self.assertEqual(data["parts"], {"v": [400_000, 160_000, 170_000]})
        self.assertEqual(data["check"]["verdict"], "one refused")
        self.assertNotIn("url", data["check"])
        text = size_record.report([data])
        self.assertIn("check: HEAD 403", text)
        self.assertIn("one refused", text)
        self.assertIn("parts: video 3 (smallest 156 KiB", text)
        self.assertNotIn("example", text)


class OwnPlaceTest(MeasureCase):
    """Parts whose addresses differ only in a value the
    stable key drops (`?id=N`, `/source/N/`) all had one key, so part 0 of
    the saved file was the last measured part. Every reused part must land
    in its own place (checked by its bytes), or not be reused at all."""

    COUNT = 40

    def serve(self, form):
        count = self.COUNT

        def address(n):
            return f"/get?id={n}" if form == "query" else f"/source/{n}/seg.ts"

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = self.path
                if path.startswith("/v.m3u8"):
                    lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4"]
                    for n in range(count):
                        lines += ["#EXTINF:4.0,", address(n)]
                    body = ("\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n").encode()
                else:
                    n = int(path.split("id=")[1] if form == "query" else path.split("/")[2])
                    body = f"PART-{n:04d};".encode() * 100
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_port}/v.m3u8"
        from app.hls import fetch
        from app.hls.playlist import parse_playlist
        return url, parse_playlist(fetch.fetch_playlist(url, CAPTURE.replay(url)), url)

    def adopted(self, form, plan=None, audio_too=False):
        from types import SimpleNamespace
        from app.core import size_estimate
        from app.core.job import SegTask
        url, pl = self.serve(form)
        store = stream_size.TrackStore()
        store.measure(url, pl, CAPTURE, hls_size.measure_positions(self.COUNT), stream=url)
        store.measure(url, pl, CAPTURE, hls_size.sample_order(self.COUNT, 6), stream=url)
        if audio_too:      # a second track whose parts have the same addresses
            store.measure(url + "#a", pl, CAPTURE, [0, 5], stream=url)
        parts = store.take([url, url + "#a"] if audio_too else [url])
        plan = range(self.COUNT) if plan is None else plan
        tasks = [SegTask("v", i, pl.segments[i].uri, str(Path(self.work) / f"v{i:08d}.seg"))
                 for i in plan]
        a_tasks = ([SegTask("a", i, pl.segments[i].uri, str(Path(self.work) / f"a{i:08d}.seg"))
                    for i in (0, 5)] if audio_too else [])   # the audio shares parts 0 and 5
        size_estimate.adopt(SimpleNamespace(measured_parts=parts), tasks, a_tasks)
        out = {}
        for t in (*tasks, *a_tasks):
            if t.skip:
                out[(t.track, t.index)] = Path(t.out_path).read_bytes()[:10].decode()
        return out

    def assert_own_places(self, got):
        wrong = {k: v for k, v in got.items() if v != f"PART-{k[1]:04d};"}
        self.assertEqual(wrong, {}, "a measured part landed in another part's place")

    def test_parts_told_apart_only_by_a_query_value_land_in_their_own_place(self):
        got = self.adopted("query")
        self.assert_own_places(got)
        self.assertGreater(len(got), 2, "the measured parts are still reused")

    def test_parts_told_apart_only_by_a_path_value_land_in_their_own_place(self):
        got = self.adopted("path")
        self.assert_own_places(got)
        self.assertGreater(len(got), 2, "the measured parts are still reused")

    def test_a_range_never_takes_a_part_measured_outside_it(self):
        self.assert_own_places(self.adopted("query", plan=[3]))
        got = self.adopted("query", plan=[10])        # 10 is measured: reused in place
        self.assertEqual(got, {("v", 10): "PART-0010;"})

    def test_two_tracks_with_the_same_addresses_reuse_nothing_wrongly(self):
        got = self.adopted("query", audio_too=True)
        self.assert_own_places(got)
        self.assertNotIn(("a", 0), got, "a part both tracks claim is never reused")
        self.assertNotIn(("v", 0), got, "a part both tracks claim is never reused")
        self.assertIn(("v", 10), got, "a part only the video track measured is still reused")

    def test_no_measured_part_is_left_behind_after_the_hand_over(self):
        self.adopted("query")
        self.assertEqual(list(Path(self.work).rglob("measure-*/*.seg")), [])


if __name__ == "__main__":
    unittest.main()
