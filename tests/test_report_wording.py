"""The words around sending a report say what the
code does: only on Send, never automatically, what a report never holds,
the 30 days, the daily limit, the deletion contact. The store texts are the
maintainer's private packs and are checked only where they exist."""

from __future__ import annotations

import unittest
from pathlib import Path

from app.support import report, upload
from app.ui import report_dialog

ROOT = Path(__file__).resolve().parent.parent


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


class PrivacyPageTest(unittest.TestCase):
    def setUp(self):
        self.page = read("PRIVACY.md")
        self.flat = " ".join(self.page.replace("> ", " ").split())

    def test_the_old_never_sends_claim_is_gone(self):
        self.assertNotIn("does not send anything to the developers", self.flat)
        self.assertNotIn("Nothing is ever sent anywhere", self.flat)
        self.assertIn("never sends anything to its developers by itself", self.flat)

    def test_the_report_section(self):
        self.assertIn("## Reports you choose to send", self.page)
        for words in ("only when you press Send", "never automatically",
                      "Send a report…", "Report a problem…", "save it to a file"):
            self.assertIn(words, self.flat)

    def test_what_haulbay_removes_and_the_users_part(self):
        # the scrub is automatic, so no absolute "never"
        self.assertNotIn("A report never holds", self.flat)
        self.assertIn("read it before you press Send", self.flat)
        self.assertIn("do not type anything private", self.flat)
        never = self.flat.split("Haulbay removes", 1)[1].split(" before ", 1)[0]
        for item in ("links or site names", "file names or folders", "page titles",
                     "audio track names (only their language codes stay)",
                     "cookies", "passwords or tokens", "IP addresses", "your user name",
                     "your computer's name"):
            self.assertIn(item, never)

    def test_numbers_match_the_code(self):
        self.assertIn(f"more than {upload.DAILY_LIMIT} reports a day", self.flat)
        self.assertIn("deleted after 30 days", self.flat)
        self.assertIn("30 days", report_dialog.CONSENT)
        self.assertIn(f"the log lines of the last {report.LOG_DAYS} days", self.flat)

    def test_who_receives_it_and_how_to_ask(self):
        for words in ("Cloudflare", "legal basis: your consent", "legitimate interest",
                      "report ID", "issue", "data protection authority"):
            self.assertIn(words, self.flat)
        self.assertNotIn("<contact", self.page)
        self.assertIn("Cloudflare sees your IP address", self.flat)
        self.assertIn("unless you send a report", self.flat)

    def test_the_add_on_part_says_it_sends_nothing(self):
        self.assertIn("The add-on itself never sends anything to the developers", self.flat)

    def test_the_detailed_logs_default_matches_the_code(self):
        # on for a new install, off for one from before
        from app.store.settings import Settings
        self.assertIs(Settings().diagnostic_logging, True)
        self.assertIn("on for a new install; an install from before keeps it off", self.flat)
        self.assertNotIn("(off by default)", self.flat)


class ReadmeAndSettingsTest(unittest.TestCase):
    def test_readme_names_the_button_and_the_rule(self):
        flat = " ".join(read("README.md").split())
        self.assertIn("Logs stay on your computer.", flat)
        self.assertIn("Send a report…", flat)
        self.assertIn("only when you press Send", flat)
        self.assertNotIn("are never in it", flat)

    def test_the_window_does_not_overclaim(self):
        self.assertNotIn("It is what you see", report_dialog.CONSENT)
        self.assertIn("read it before you press Send", report_dialog.CONSENT)

    def test_settings_note_points_at_the_button(self):
        flat = " ".join(read("app/ui/settings.py").replace('"', " ").split())
        self.assertIn("a report you choose to send", flat)
        self.assertNotIn("so you can send them with a problem report", flat)


class StoreTextsTest(unittest.TestCase):
    def test_store_texts_where_present(self):
        sentence = "Logs stay on your computer; the desktop app sends a report only when you choose to."
        for name in ("extension/STORE.md", "extension/STORE_chromium.md"):
            path = ROOT / name
            if not path.exists():
                continue        # private packs: the public copy leaves them out
            with self.subTest(name=name):
                self.assertIn(sentence, " ".join(path.read_text(encoding="utf-8").split()))
        mozilla = ROOT / "extension/STORE.md"
        if mozilla.exists():
            privacy = " ".join(mozilla.read_text(encoding="utf-8").split("## Privacy", 1)[1]
                               .split("## Screenshots", 1)[0].replace("> ", " ").split())
            self.assertIn("The Haulbay desktop app can send a cleaned problem report, "
                          "only when you press Send.", privacy)
            self.assertIn("Haulbay removes", privacy)
            self.assertIn("Nothing the add-on collects is shared with anyone else.", privacy)
            self.assertNotIn("A report never holds", privacy)


if __name__ == "__main__":
    unittest.main()
