"""The audio track must follow the BROWSER, not DEFAULT.

A real site master lists the original plus dubbed tracks; the browser plays
the one selected in its audio menu, while the app used to pick DEFAULT=YES and
download a dub. These tests pin the rules and the diagnostic line; the end-to-end
path (real dialog -> engine) lives in `test_audio_end_to_end.py`.
"""

import logging
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.hls import audio, keys, playlist

# a path-signed master: the original listed 3rd, a dub flagged DEFAULT
MASTER = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360,AUDIO="aud",CODECS="avc1.4d401f,mp4a.40.2"
v1.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1500000,RESOLUTION=1280x720,AUDIO="aud",CODECS="avc1.4d401f,mp4a.40.2"
v2.m3u8
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Español (Latinoamérica)",LANGUAGE="es",DEFAULT=NO,AUTOSELECT=NO,CHANNELS="2",CHARACTERISTICS="public.accessibility.describes-music-and-sound",URI="a/es.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Français",LANGUAGE="fr",DEFAULT=NO,AUTOSELECT=NO,FORCED=NO,URI="a/fr.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English (US) original",LANGUAGE="en",DEFAULT=NO,AUTOSELECT=YES,CHANNELS="2",URI="a/en.m3u8"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Deutsch",LANGUAGE="de",DEFAULT=YES,AUTOSELECT=NO,URI="a/de.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",LANGUAGE="en",DEFAULT=YES,URI="s/en.m3u8"
"""


def parse() -> playlist.MasterPlaylist:
    return playlist.parse_playlist(MASTER, "https://cdn.example.test/hls/master.m3u8")


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

    @property
    def lines(self):
        return [r.getMessage() for r in self.records]


class RenditionAttributesTest(unittest.TestCase):
    def setUp(self):
        self.master = parse()

    def test_autoselect_characteristics_and_forced_are_parsed(self):
        by_name = {r.name: r for r in self.master.renditions}
        en = by_name["English (US) original"]
        self.assertTrue(en.autoselect)
        self.assertFalse(en.forced)
        es = by_name["Español (Latinoamérica)"]
        self.assertFalse(es.autoselect)
        self.assertIn("describes-music-and-sound", es.characteristics)
        fr = by_name["Français"]
        self.assertFalse(fr.forced)

    def test_dub_default_flag_is_read(self):
        de = [r for r in self.master.renditions if r.name == "Deutsch"][0]
        self.assertTrue(de.default, "the fixture must have a DEFAULT dub")


class ChooseAudioRulesTest(unittest.TestCase):
    def setUp(self):
        self.master = parse()
        self.cap = Capture()
        self.logger = logging.getLogger("haulbay")
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(self.cap)
        self.addCleanup(self.logger.removeHandler, self.cap)

    def _choose(self, **kw):
        return audio.choose_audio(self.master.renditions, **kw)

    def test_the_browser_wins_even_over_a_default_dub(self):
        # the browser loaded the ORIGINAL's playlist, re-signed meanwhile
        chosen, rule, warn = self._choose(
            tab_playlists=["https://cdn.example.test/hls/a/en.m3u8?sig=ROTATED123"])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "English (US) original")
        self.assertEqual(warn, "")

    def test_the_browser_can_choose_a_dub(self):
        chosen, rule, _ = self._choose(
            tab_playlists=["https://cdn.example.test/hls/a/es.m3u8"])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "Español (Latinoamérica)")

    def test_the_most_recently_loaded_playlist_wins(self):
        # the user played es, then switched to en mid-play: the tab list
        # holds both, most-recent-first (the extension stamps each entry
        # with `at`). The master lists es BEFORE en, so master order alone
        # would pick the stale track.
        chosen, rule, _ = self._choose(
            tab_playlists=[("https://cdn.example.test/hls/a/en.m3u8", 200),
                           ("https://cdn.example.test/hls/a/es.m3u8", 100)])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "English (US) original")

    def test_original_wins_over_default_when_the_browser_is_silent(self):
        chosen, rule, _ = self._choose(tab_playlists=[])
        self.assertEqual(rule, "original")
        self.assertEqual(chosen.name, "English (US) original")

    def test_characteristics_naming_an_original_wins_too(self):
        master = playlist.parse_playlist(
            MASTER.replace(
                '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English (US) original"',
                '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="Original mix"'),
            "https://cdn.example.test/hls/master.m3u8")
        # rename the default dub away from DEFAULT so rule 2 decides
        chosen, rule, _ = audio.choose_audio(master.renditions, tab_playlists=[])
        self.assertEqual(rule, "original")
        self.assertEqual(chosen.name, "Original mix")

    def test_default_then_first_without_original(self):
        text = MASTER.replace("English (US) original", "English (US) mix") \
                      .replace("AUTOSELECT=YES,CHANNELS=\"2\",URI=\"a/en.m3u8\"",
                               "URI=\"a/en.m3u8\"")
        master = playlist.parse_playlist(text, "https://cdn.example.test/hls/master.m3u8")
        chosen, rule, _ = audio.choose_audio(master.renditions, tab_playlists=[])
        self.assertEqual(rule, "default")
        self.assertEqual(chosen.name, "Deutsch")
        text2 = text.replace("Deutsch\",LANGUAGE=\"de\",DEFAULT=YES",
                             "Deutsch\",LANGUAGE=\"de\",DEFAULT=NO")
        master2 = playlist.parse_playlist(text2, "https://cdn.example.test/hls/master.m3u8")
        chosen2, rule2, warn2 = audio.choose_audio(master2.renditions, tab_playlists=[])
        self.assertEqual(rule2, "first")
        self.assertEqual(chosen2.name, "Español (Latinoamérica)")
        self.assertIn("Could not tell which audio", warn2)

    def test_ambiguous_guess_is_warned_about(self):
        chosen, rule, warn = self._choose(tab_playlists=[])
        # rule "original" is a name match, not a guess: no warning
        self.assertEqual(rule, "original")
        self.assertEqual(warn, "")

    def test_single_language_never_warns(self):
        one = [r for r in self.master.renditions if r.group_id == "aud"
               and r.name == "English (US) original"]
        master = playlist.parse_playlist(
            MASTER.replace("Español (Latinoamérica)", "English (US) alt")
                  .replace("Français", "English (UK) alt").replace("Deutsch", "Stereo mix"),
            "https://cdn.example.test/hls/master.m3u8")
        chosen, rule, warn = audio.choose_audio(master.renditions, tab_playlists=[])
        self.assertEqual(warn, "", "one language must not warn")
        self.assertTrue(chosen)

    def test_user_choice_beats_every_rule(self):
        de = [r for r in self.master.renditions if r.name == "Deutsch"][0]
        key = keys.stable_url_key(de.uri)
        chosen, rule, _ = self._choose(tab_playlists=["https://cdn.example.test/hls/a/en.m3u8"],
                                       want_key=key)
        self.assertEqual(rule, "user")
        self.assertEqual(chosen.name, "Deutsch")

    def test_one_diagnostic_line_no_urls_names_the_rule(self):
        self._choose(group="aud",
                     tab_playlists=["https://cdn.example.test/hls/a/en.m3u8?sig=ROTATED123"])
        lines = [l for l in self.cap.lines if "audio renditions" in l]
        self.assertEqual(len(lines), 1, "exactly ONE diagnostic line per master")
        line = lines[0]
        for name in ("English (US) original", "Español (Latinoamérica)", "Deutsch"):
            self.assertIn(name, line)
        self.assertIn("default=YES", line)
        self.assertIn("autoselect=YES", line)
        self.assertIn("audio group 'aud'", line)
        self.assertIn("rule browser", line)
        self.assertNotIn("http://", line)
        self.assertNotIn("https://", line)
        self.assertNotIn("m3u8", line)

    def test_one_line_only_when_told_to_log(self):
        self._choose(tab_playlists=[], log_choice=False)
        self.assertEqual([l for l in self.cap.lines if "audio renditions" in l], [])

    def test_no_audio_renditions_returns_none(self):
        master = playlist.parse_playlist(
            MASTER.split("#EXT-X-MEDIA")[0], "https://cdn.example.test/hls/master.m3u8")
        chosen, rule, warn = audio.choose_audio(master.renditions)
        self.assertIsNone(chosen)
        self.assertEqual(rule, "none")
        self.assertEqual(warn, "")


class AudioListPerGroupTest(unittest.TestCase):
    """The window listed the FIRST variant's audio
    group whatever quality was chosen, and listed tracks no variant uses."""

    TWO_GROUPS = ("#EXTM3U\n"
                  '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="lo",NAME="English",LANGUAGE="en",URI="lo/en.m3u8"\n'
                  '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="lo",NAME="Spanish",LANGUAGE="es",URI="lo/es.m3u8"\n'
                  '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="hi",NAME="English",LANGUAGE="en",URI="hi/en.m3u8"\n'
                  '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="hi",NAME="Spanish",LANGUAGE="es",URI="hi/es.m3u8"\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360,AUDIO="lo"\nlo.m3u8\n'
                  '#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080,AUDIO="hi"\nhi.m3u8\n')

    def test_each_track_names_its_group_and_every_used_group_is_listed(self):
        from app.hls import probe
        master = playlist.parse_playlist(self.TWO_GROUPS, "https://cdn.example.test/m.m3u8")
        tracks = probe.audio_tracks(master)
        self.assertEqual(sorted((t["group"], t["name"]) for t in tracks),
                         [("hi", "English"), ("hi", "Spanish"),
                          ("lo", "English"), ("lo", "Spanish")])

    def test_no_track_when_the_qualities_carry_their_own_audio(self):
        from app.hls import probe
        text = self.TWO_GROUPS.replace(',AUDIO="lo"', "").replace(',AUDIO="hi"', "")
        master = playlist.parse_playlist(text, "https://cdn.example.test/m.m3u8")
        self.assertEqual(probe.audio_tracks(master), [])


class TabPlaylistShapesTest(unittest.TestCase):
    """A saved link file brings (url, at) entries back
    from JSON as LISTS; choose_audio crashed with AttributeError on them."""

    EN = "https://cdn.example.test/hls/a/en.m3u8?sig=ROTATED"
    ES = "https://cdn.example.test/hls/a/es.m3u8"

    def _choose(self, tab):
        return audio.choose_audio(parse().renditions, tab_playlists=tab)

    def test_tab_playlists_as_lists(self):
        chosen, rule, _ = self._choose([[self.ES, 5], [self.EN, 9]])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "English (US) original")

    def test_tab_playlists_as_tuples(self):
        chosen, rule, _ = self._choose([(self.ES, 5), (self.EN, 9)])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "English (US) original")

    def test_tab_playlists_as_strings(self):
        chosen, rule, _ = self._choose([self.ES])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "Español (Latinoamérica)")

    def test_malformed_tab_playlists_skipped(self):
        chosen, rule, _ = self._choose([[], [None, 1], 5, None, [self.ES]])
        self.assertNotEqual(rule, "browser")
        chosen, rule, _ = self._choose([[], [None, 1], 5, None, [self.EN, 3]])
        self.assertEqual(rule, "browser")
        self.assertEqual(chosen.name, "English (US) original")


if __name__ == "__main__":
    unittest.main()
