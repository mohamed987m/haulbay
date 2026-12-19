"""Extension items: smaller checks.

- the extension's re-signed-playlist key uses the same rules as the
  app's `hls/keys.stable_url_key` (the lists are compared here).
- the app picks one playlist from a waiting job's `streams` list.
- the content script reads no stream fields.
- dead code: the removed names stay removed.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from app.context import pick_fresh_stream
from app.privacy.urlparts import (
    PATH_KEEP_KEYS, PATH_VOLATILE_KEYS, VOLATILE_QUERY_PARAMS)

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"


def _js_set(src: str, name: str) -> set[str]:
    m = re.search(name + r"\s*=\s*new Set\(\[(.*?)\]\)", src, re.S)
    if not m:
        raise AssertionError(f"{name} not found in streams.js")
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def _ext_sources() -> dict[str, str]:
    files = list(EXT.glob("js/*.js")) + [EXT / "content.js"] + list(EXT.glob("popup/*.js"))
    return {str(p.relative_to(ROOT)): p.read_text() for p in files}


def _stream(url, capture=True):
    out = {"playlistUrl": url, "kind": "hls"}
    if capture:
        out["capture"] = {"headers": {"Referer": "https://page.example.invalid/"}}
    return out


class KeyRulesMatchTest(unittest.TestCase):
    def test_extension_key_lists_match_the_app(self):
        src = (EXT / "js" / "streams.js").read_text()
        self.assertEqual(_js_set(src, "VOLATILE_QUERY_PARAMS"), set(VOLATILE_QUERY_PARAMS))
        self.assertEqual(_js_set(src, "PATH_VOLATILE_KEYS"), set(PATH_VOLATILE_KEYS))
        self.assertEqual(_js_set(src, "PATH_KEEP_KEYS"), set(PATH_KEEP_KEYS))


class PickFreshStreamTest(unittest.TestCase):
    OLD = "https://cdn.example.invalid/v/master.m3u8?sig=old"

    def test_same_rendition_in_the_list_wins_over_the_first(self):
        payload = {"stream": _stream("https://cdn.example.invalid/v/720.m3u8?sig=n"),
                   "streams": [_stream("https://cdn.example.invalid/v/720.m3u8?sig=n"),
                               _stream("https://cdn.example.invalid/v/master.m3u8?sig=new")]}
        self.assertIn("master.m3u8?sig=new",
                      pick_fresh_stream(payload, self.OLD)["playlistUrl"])

    def test_no_match_keeps_the_first_playlist_seen(self):
        payload = {"stream": _stream("https://cdn.example.invalid/v/a.m3u8"),
                   "streams": [_stream("https://cdn.example.invalid/v/a.m3u8"),
                               _stream("https://cdn.example.invalid/v/b.m3u8")]}
        self.assertIn("/a.m3u8", pick_fresh_stream(payload, self.OLD)["playlistUrl"])

    def test_a_list_without_the_old_field_works(self):
        payload = {"streams": [_stream("https://cdn.example.invalid/v/a.m3u8", capture=False),
                               _stream("https://cdn.example.invalid/v/b.m3u8")]}
        self.assertIn("/b.m3u8", pick_fresh_stream(payload, self.OLD)["playlistUrl"])

    def test_an_older_extension_sends_only_the_stream_field(self):
        payload = {"stream": _stream("https://cdn.example.invalid/v/a.m3u8")}
        self.assertIn("/a.m3u8", pick_fresh_stream(payload, self.OLD)["playlistUrl"])
        self.assertEqual(pick_fresh_stream({}, self.OLD), {})


class ContentScriptTest(unittest.TestCase):
    def test_content_script_reads_no_stream_fields(self):
        src = (EXT / "content.js").read_text()
        for name in ("res.streams", "playlistUrl", "res.diagnostics", "res.media"):
            self.assertNotIn(name, src)


class DeadCodeTest(unittest.TestCase):
    REMOVED = [
        (r"\bensurePort\b", "ensurePort"),
        (r"\bMSG_ID\b", "MSG_ID"),
        (r"\boverlay:\s*true", "config.overlay default"),
        (r'"open_page"', "open_page handler"),
        (r'msg\.type === "config"', "config handler"),
        (r'action:\s*"detect"', 'the action:"detect" field'),
        (r"payload\.action", "the action fallback"),
        (r'\?\s*"disconnected"\s*:\s*"disconnected"', "the dead ternary"),
    ]

    def test_removed_code_stays_removed(self):
        for rel, src in _ext_sources().items():
            for pattern, what in self.REMOVED:
                self.assertIsNone(re.search(pattern, src), f"{what} is back in {rel}")

    def test_connect_app_is_called_once_at_startup(self):
        # Firefox's start-up connect sits behind the consent check
        calls = sum(len(re.findall(r"^(?:if \(!consentNeeded\(\)\) )?connectApp\(\);", src, re.M))
                    for src in _ext_sources().values())
        self.assertEqual(calls, 1)

    def test_one_flush_and_reconnect_function(self):
        state = (EXT / "js" / "state.js").read_text()
        self.assertEqual(state.count("for (const finish of state.pending.values())"), 1)


if __name__ == "__main__":
    unittest.main()
