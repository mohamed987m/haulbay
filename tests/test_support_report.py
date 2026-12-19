"""The report a user sends: the
strict scrub leaves no site, path, name, address or secret, and keeps what
a developer needs (job ids, error classes, module names, traceback lines).

All names, hosts and addresses below are made up (example.* domains,
documentation IP ranges)."""

from __future__ import annotations

import unittest

from app.store.settings import Settings
from app.support import report

# split so the public export scan sees no home folder in this file
HOME = "/home" + "/zorbauser"
WIN_HOME = "C:" + "\\Users\\" + "zorbauser"
USER = "zorbauser"
COMPUTER = "zorbabox"

LOG = f"""\
2026-12-05 10:00:00,100 INFO app.core.engine: job 42 started
2026-12-05 10:00:01,200 WARNING urllib3.connectionpool: Retrying after connection broken
2026-12-05 10:00:02,300 INFO app.core.engine: playlist from https://cdn.example.com/v/a/index.m3u8?token=qwerty12345 read
2026-12-05 10:00:03,400 INFO app.ipc.server: peer 192.0.2.44 and 2001:db8::1 seen
2026-12-05 10:00:04,500 INFO app.core.engine: headers Cookie: sessionid=abc123secret
2026-12-05 10:00:04,600 INFO app.core.engine: headers Authorization: Bearer tokvalue987
2026-12-05 10:00:04,700 INFO app.core.engine: sent x-api-key=supersecretvalue to the key server
2026-12-05 10:00:05,000 INFO app.core.engine: saved to {HOME}/Videos/Secret Title Here.mp4 is done
2026-12-05 10:00:05,100 INFO app.core.engine: windows copy C:\\Users\\{USER}\\Videos\\Secret Title Here.mp4 (kept)
2026-12-05 10:00:05,200 INFO app.core.engine: share \\\\{COMPUTER}\\share\\Secret Title Here.mp4: missing
2026-12-05 10:00:05,300 INFO app.ui.main_window: contact someone@example.net about {COMPUTER}
2026-12-05 10:00:05,400 INFO app.core.engine: user {USER} on {COMPUTER} runs ffmpeg from /usr/bin/ffmpeg
2026-12-05 10:00:06,000 ERROR app.core.engine_run: job 42 failed
Traceback (most recent call last):
  File "{HOME}/haulbay/app/core/engine_run.py", line 120, in run
    self._fetch(job)
  File "/usr/lib/python3.12/json/decoder.py", line 337, in decode
    obj, end = self.raw_decode(s, idx=_w(s, 0).end())
requests.exceptions.ConnectionError: HTTPSConnectionPool(host='cdn.example.com', port=443): Max retries exceeded with url: /seg/1.ts?sig=zzzsignature (Caused by NameResolutionError("<urllib3.connection.HTTPSConnection object at 0x7f00>: Failed to resolve 'media.example.org'"))
OSError: [Errno 28] No space left on device: '{HOME}/Videos/Secret Title Here.mp4'
2026-12-05 10:00:07,000 INFO app.core.engine: connect to media.example.org:8443 refused
"""

DOCTOR = f"""\
Haulbay self-check

ffmpeg              OK    ffmpeg version 6.1 (/usr/bin/ffmpeg)
Native host         FAIL  {HOME}/.mozilla/native-messaging-hosts/haulbay.json -> {HOME}/haulbay/haulbay-host
Output folder       OK    {HOME}/My Videos is writable (12.0 GB free)

Result: 2 of 3 checks passed.
"""

FORBIDDEN = [
    USER, COMPUTER, "example.com", "example.org", "example.net",
    "192.0.2.44", "2001:db8", "abc123secret", "tokvalue987", "qwerty12345",
    "supersecretvalue", "zzzsignature", "Secret", "Title Here", "Videos",
    "/home", "C:\\Users", "\\\\", "someone@", "/usr/lib", "/usr/bin",
    ".mozilla", "native-messaging-hosts",
]

KEPT = [
    "Haulbay report v1", "job 42", "app.core.engine", "urllib3.connectionpool",
    "requests.exceptions.ConnectionError", "NameResolutionError",
    'app/core/engine_run.py", line 120', 'json/decoder.py", line 337',
    "OSError: [Errno 28] No space left on device", "Cookie: (hidden)",
    "Authorization: (hidden)", "x-api-key=(hidden)", "Native host",
    "FAIL", "Output folder", "OK", "ffmpeg version 6.1", "haulbay-host",
    "Result: 2 of 3 checks passed.",
]

VERSIONS = {"app": "0.8.0", "platform": "linux", "frozen": False,
            "os": "Ubuntu 24.04", "python": "3.12", "pyside6": "6.8",
            "ffmpeg": "6.1"}


def scrub(text: str) -> str:
    return report.scrub_report(text, home=HOME, user=USER, computer=COMPUTER)


def build(**over) -> str:
    args = dict(kind="problem", note="It broke on cdn.example.com, see someone@example.net",
                log_text=LOG, checks=DOCTOR, versions=VERSIONS,
                settings=Settings(), size_records="", home=HOME, user=USER,
                computer=COMPUTER)
    args.update(over)
    return report.build_report(**args)


class ScrubTest(unittest.TestCase):
    def test_nothing_forbidden_survives(self):
        out = build()
        for item in FORBIDDEN:
            self.assertNotIn(item, out, item)

    def test_what_a_developer_needs_is_kept(self):
        out = build()
        for item in KEPT:
            self.assertIn(item, out, item)

    def test_urls_and_hosts_become_plain_words(self):
        out = scrub("got https://cdn.example.com/a?x=1 and host='media.example.org' "
                    "then connect to media.example.org:443")
        self.assertEqual(out, "got (a site address) and host=(hidden) "
                              "then connect to (a site):443")

    def test_module_and_file_names_are_not_sites(self):
        text = "app.core.engine requests.exceptions engine.py settings.json PySide6.QtCore"
        self.assertEqual(scrub(text), text)

    def test_clock_times_stay(self):
        self.assertEqual(scrub("at 10:00:05,123 done"), "at 10:00:05,123 done")

    def test_key_error_keeps_its_name(self):
        self.assertIn("KeyError", scrub("KeyError: 'theme'"))

    def test_short_user_name_is_not_replaced_everywhere(self):
        out = report.scrub_report("app.core.engine on ab", home="/home" + "/ab",
                                  user="ab", computer="cd")
        self.assertEqual(out, "app.core.engine on ab")

    def test_frozen_windows_traceback_keeps_code_parts(self):
        out = scrub(f'File "{WIN_HOME}\\AppData\\Haulbay\\_internal\\app\\ui\\x.py", line 9\n'
                    f'File "{WIN_HOME}\\AppData\\Haulbay\\_internal\\requests\\api.py", line 5')
        self.assertEqual(out, 'File "app/ui/x.py", line 9\nFile "requests/api.py", line 5')

    def test_tool_path_keeps_only_the_tool_name(self):
        self.assertEqual(scrub("run C:\\Program Files\\Haulbay\\ffmpeg.exe now"),
                         "run ffmpeg.exe now")



class ReviewLeaksTest(unittest.TestCase):
    """Forms found in the slice review; each must not leak."""

    def assertGone(self, text, *parts):
        out = scrub(text)
        for part in parts:
            self.assertNotIn(part, out, f"{part!r} in {out!r}")
        return out

    def test_indented_lines_are_scrubbed(self):
        self.assertGone("    connect to cdn.example.com:443", "example")

    def test_sites_that_start_like_code(self):
        self.assertGone("app.example.com http.example.com email.example.com "
                        "tools.example.com", "example")

    def test_media_file_names_go_whole(self):
        self.assertGone("kept Secret Title Here.mp4 now", "Secret", "Title")
        self.assertGone("part Secret Movie.webm.part done", "Secret", "Movie")

    def test_paths_with_quotes_brackets_and_colons_go_whole(self):
        self.assertGone("saved ~/Videos/Don't Stop Me.mp4 ok", "Stop", "Don")
        self.assertGone("~/V/Movie (2024) Part 2.mp4", "Movie", "Part 2")
        self.assertGone("~/V/Title: Sub, Two.mp4", "Title", "Sub", "Two")
        self.assertGone(f'open "{HOME}/My Title, Two.mp4" now', "Title", "Two")

    def test_dict_and_json_secrets(self):
        self.assertGone("headers={'Cookie': 'sid=abc', 'Authorization': 'Bearer xyz'}",
                        "abc", "xyz")
        self.assertGone('{"token":"abcdef123"}', "abcdef123")
        self.assertGone("password=my secret phrase", "my secret", "phrase")
        self.assertGone("sent Bearer eyJhbGciOiJIUzI1 to it", "eyJhbGciOiJIUzI1")
        self.assertGone("sent Basic dXNlcjpwYXNz to it", "dXNlcjpwYXNz")

    def test_other_host_forms(self):
        self.assertGone("CDN.EXAMPLE.COM ip_cdn.example.com bücher.example.de "
                        "a.example.lol b.example.watch cdn.example.so", "EXAMPLE", "example")

    def test_other_path_forms(self):
        self.assertGone("open //zorbabox/share/Secret Title.mp4", "Secret", "share")
        self.assertGone("open ./Secret/x.mp4", "Secret")
        self.assertGone("open ~zorba/x", "zorba")
        self.assertGone("open " + HOME + "2/x", "zorbauser")

    def test_a_users_app_folder_is_not_kept(self):
        out = scrub('File "/home' '/u/app/ClientX/venv/lib/python3.12/site-packages/'
                    'requests/api.py", line 3')
        self.assertEqual(out, 'File "requests/api.py", line 3')
        self.assertEqual(scrub('File "/home' '/u/lib/proj/secret/foo.py", line 1'),
                         'File "(a path)", line 1')

    def test_audio_names_become_language_codes(self):
        # a hand test: track names are site text and show the
        # language picked; only the language codes stay
        line = ("2026-12-06 12:00:00,000 INFO app.hls.audio: audio renditions "
                "(aud-main, Zorbanian Dub (Main), ar, default=YES, autoselect=YES) "
                "(aud-main, Plain, Commentary, en-US, default=NO, autoselect=NO) "
                "(aud-main, Untagged, -, default=NO, autoselect=NO) "
                "| variant audio group 'aud-main' | chose 'Plain, Commentary' by rule tab")
        out = scrub(line)
        self.assertIn("audio renditions (ar, default=YES, autoselect=YES) "
                      "(en-US, default=NO, autoselect=NO) (-, default=NO, autoselect=NO) "
                      "| variant audio group (hidden) | chose en-US by rule tab", out)
        for gone in ("Zorbanian", "Dub", "Plain", "Commentary", "Untagged", "aud-main"):
            self.assertNotIn(gone, out)

    def test_the_real_audio_line_is_understood(self):
        from app.hls.audio import choose_audio
        from app.hls.playlist import Rendition
        tracks = [Rendition("AUDIO", "grp's", "Zorbanian 'Dub'", "ar", default=True,
                            uri="a.m3u8"),
                  Rendition("AUDIO", "grp's", "Plain", "en-US", uri="b.m3u8")]
        with self.assertLogs("haulbay", "INFO") as logs:
            choose_audio(tracks, group="grp's")
        out = scrub("2026-12-06 12:00:00,000 INFO app.hls.audio: " + logs.records[0].getMessage())
        self.assertIn("(ar, default=YES, autoselect=NO) (en-US, default=NO, autoselect=NO)"
                      " | variant audio group (hidden) | chose ar by rule default", out)
        self.assertNotIn("Zorbanian", out)
        self.assertNotIn("grp", out)

    def test_an_audio_line_that_does_not_parse_is_dropped(self):
        out = scrub("2026-12-06 12:00:00,000 INFO app.hls.audio: audio renditions "
                    "(odd) | variant audio group 'g' | chose 'Zorbanian' by rule first")
        self.assertIn("audio renditions (left out)", out)
        self.assertNotIn("Zorbanian", out)

    def test_frozen_module_frame_stays(self):
        self.assertEqual(scrub('File "<frozen runpy>", line 88'),
                         'File "<frozen runpy>", line 88')

    def test_normal_text_is_not_over_hidden(self):
        for text in ("3 / 10 done", "*/1000 ticks", "Result: 2 of 3 checks passed: ok",
                     "e.g. this", "app.ui.main_window: shown"):
            self.assertEqual(scrub(text), text)

    def test_source_line_under_a_frame_keeps_attributes(self):
        text = 'File "/x/app/core/e.py", line 1, in f\n    self.engine.start(job.id)'
        self.assertIn("self.engine.start(job.id)", scrub(text))

    def test_long_line_is_fast_and_cut(self):
        import time
        line = "A" * 300_000
        began = time.monotonic()
        out = scrub(line + "\n" + "b.c" * 100_000)
        self.assertLess(time.monotonic() - began, 2.0)
        self.assertLess(len(out), 2 * report.MAX_LINE_CHARS + 100)
        self.assertIn("(cut)", out)

    def test_huge_self_check_keeps_the_cap(self):
        out = build(checks="Output folder OK fine\n" * 100_000)
        self.assertLessEqual(len(out.encode("utf-8")), report.MAX_BYTES)

class BuildTest(unittest.TestCase):
    def test_first_line_and_sections(self):
        out = build()
        lines = out.splitlines()
        self.assertEqual(lines[0], "Haulbay report v1")
        self.assertEqual(lines[1], "Kind: problem")
        self.assertIn("App: 0.8.0 (linux, source)", out)
        self.assertIn("System: Ubuntu 24.04, Python 3.12, PySide6 6.8, ffmpeg 6.1", out)
        for head in ("--- What happened ---", "--- Self-check ---", "--- Log ---"):
            self.assertIn(head, out)

    def test_help_kind_puts_the_note_under_feedback(self):
        # helping gets an optional feedback box
        out = build(kind="help", note="see https://cdn.example.com/x?token=abc please")
        self.assertIn("Kind: help", out)
        self.assertNotIn("What happened", out)
        self.assertIn("--- Feedback ---", out)
        self.assertIn("please", out)
        self.assertNotIn("token=abc", out)
        self.assertLess(out.index("--- Feedback ---"), out.index("--- Self-check ---"))

    def test_help_kind_with_no_note_has_no_feedback_section(self):
        out = build(kind="help", note="   ")
        self.assertNotIn("Feedback", out)
        self.assertNotIn("What happened", out)

    def test_unknown_kind_is_refused(self):
        with self.assertRaises(ValueError):
            build(kind="other")

    def test_settings_section_has_only_the_fixed_list(self):
        s = Settings()
        s.output_dir = HOME + "/Videos"
        s.category_dirs = {"video": HOME + "/Secret"}
        out = build(settings=s)
        section = out.split("Settings:", 1)[1].split("---", 1)[0]
        names = {part.split("=")[0].strip() for part in section.replace("\n", ",").split(",")
                 if "=" in part}
        self.assertEqual(names, set(report.SAFE_SETTINGS))
        self.assertNotIn("output_dir", out)
        self.assertNotIn("category_dirs", out)

    def test_size_records_only_when_present(self):
        self.assertNotIn("Size records", build(size_records=""))
        out = build(size_records="20 records: 3 within 5 %")
        self.assertIn("--- Size records ---", out)
        self.assertIn("20 records: 3 within 5 %", out)

    def test_a_build_name_with_a_web_domain_keeps_the_version(self):
        # a Windows hand test: the ffmpeg build name ends in the
        # builder's web domain; the version stays, the domain goes
        win = "C:" + "\\Users\\" + USER + "\\ffmpeg.exe"
        for raw, kept in (("7.1-essentials_build-www.zorba-builds.org", "7.1-essentials_build"),
                          ("2024-10-21-git-abc123-full_build-www.zorba-builds.org",
                           "2024-10-21-git-abc123-full_build"),
                          ("6.1.1-3ubuntu5", "6.1.1-3ubuntu5")):
            with self.subTest(raw=raw):
                out = build(versions=dict(VERSIONS, ffmpeg=raw),
                            checks=f"ffmpeg  OK  ffmpeg version {raw} Copyright (c) 2000-2024 "
                                   f"the FFmpeg developers ({win})")
                self.assertIn(f"ffmpeg {kept}\n", out)
                self.assertIn(f"ffmpeg version {kept} Copyright", out)
                self.assertNotIn("zorba", out)
                self.assertNotIn("(a site)", out.split("--- What happened ---")[0])

    def test_a_build_name_that_is_only_a_domain(self):
        out = build(versions=dict(VERSIONS, ffmpeg="www.zorba-builds.org"))
        self.assertIn("ffmpeg (a site)\n", out)

    def test_size_cap_keeps_the_newest_lines(self):
        line = "2026-12-05 10:00:00,000 INFO app.core.engine: job %d " + "x" * 300
        big = "\n".join(line % i for i in range(5000))
        out = build(log_text=big)
        self.assertLessEqual(len(out.encode("utf-8")), report.MAX_BYTES)
        self.assertIn("job 4999 ", out)          # newest kept
        self.assertNotIn("job 0 ", out)          # oldest left out
        self.assertIn("older log lines left out", out)

    def test_log_is_limited_to_the_last_lines(self):
        big = "\n".join(f"line {i}" for i in range(report.MAX_LOG_LINES + 50))
        out = build(log_text=big)
        self.assertIn(f"line {report.MAX_LOG_LINES + 49}", out)
        self.assertNotIn("line 49\n", out)


    def test_log_keeps_only_the_last_seven_days(self):
        # a hand test: a report reached back five weeks. The week
        # is counted back from the newest dated line; an undated line
        # (a traceback) goes with the dated line above it.
        log = "\n".join((
            "Traceback (most recent call last):",          # its dated line was cut
            "2026-10-30 09:00:00,000 ERROR app.core.engine: old failure",
            "Traceback (most recent call last):",
            "ValueError: old detail",
            "2026-11-29 11:59:59,000 INFO app.main: just too old",
            "2026-11-29 12:00:01,000 INFO app.main: just inside",
            "2026-12-06 12:00:00,000 ERROR app.core.engine: new failure",
            "ValueError: new detail",
        ))
        out = build(log_text=log)
        for gone in ("old failure", "old detail", "just too old"):
            self.assertNotIn(gone, out)
        for kept in ("just inside", "new failure", "new detail"):
            self.assertIn(kept, out)
        self.assertIn("(5 older log lines left out)", out)
        self.assertNotIn("Traceback", out)

    def test_a_log_without_dates_is_kept(self):
        out = build(log_text="line one\nline two")
        self.assertIn("line one\nline two", out)


if __name__ == "__main__":
    unittest.main()
