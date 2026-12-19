"""The public privacy page (server/privacy_page/) says exactly what
PRIVACY.md says: it is generated from it, has no script and loads nothing
from elsewhere."""

from __future__ import annotations

import html
import importlib.util
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "server" / "privacy_page"

_spec = importlib.util.spec_from_file_location("privacy_page_build", FOLDER / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


def squeeze(text: str) -> str:
    # tags become spaces, so drop spaces next to brackets and before punctuation
    flat = " ".join(text.split())
    return re.sub(r" ([.,;:)])", r"\1", re.sub(r"\( ", "(", flat))


class PrivacyPageTest(unittest.TestCase):
    def setUp(self):
        self.source = (ROOT / "PRIVACY.md").read_text(encoding="utf-8")
        self.page = (FOLDER / "site" / "index.html").read_text(encoding="utf-8")

    def test_the_committed_page_is_the_generated_one(self):
        self.assertEqual(build.render(self.source), self.page,
                         "PRIVACY.md changed: run python3 server/privacy_page/build.py and commit")

    def test_the_page_shows_every_word_of_privacy_md(self):
        main = self.page.split("<main>", 1)[1].split("</main>", 1)[0]
        shown = html.unescape(re.sub(r"<[^>]+>", " ", main))
        plain = re.sub(r"^(#+|-) ", "", self.source, flags=re.M)
        plain = plain.replace("**", "").replace("`", "")
        self.assertEqual(squeeze(plain), squeeze(shown))

    def test_no_script_and_nothing_loaded_from_elsewhere(self):
        lowered = self.page.lower()
        for bad in ("<script", "javascript:", "<link", "<img", "<iframe", "<object",
                    "@import", "url(", "src=", "href=", "http://", "https://"):
            self.assertNotIn(bad, lowered)
        self.assertNotRegex(lowered, r"<[a-z]+ [^>]*\bon[a-z]+=")

    def test_phone_and_dark_mode(self):
        self.assertIn('name="viewport"', self.page)
        self.assertIn("prefers-color-scheme: dark", self.page)
        self.assertIn('<html lang="en">', self.page)

    def test_it_wears_the_websites_colours_and_logo(self):
        # the store's privacy page matches the website design
        website = ROOT / "server" / "website" / "site"
        css = (website / "style.css").read_text(encoding="utf-8")
        colours = css[:css.index("* {")]  # the light and dark :root blocks
        self.assertIn(colours.strip(), self.page)
        for part in re.findall(r"<(?:rect|path) [^>]*>", (website / "mark.svg").read_text(encoding="utf-8")):
            self.assertIn(part, self.page)

    def test_only_the_page_and_its_headers_are_deployed(self):
        site = FOLDER / "site"
        self.assertEqual(sorted(p.name for p in site.iterdir()), ["_headers", "index.html"])
        headers = (site / "_headers").read_text(encoding="utf-8")
        self.assertTrue(headers.startswith("/*\n  "), "the rules must apply to every path")
        for rule in ("default-src 'none'", "frame-ancestors 'none'", "form-action 'none'",
                     "X-Content-Type-Options: nosniff", "Referrer-Policy: no-referrer"):
            self.assertIn(rule, headers)
        self.assertNotIn("script-src", headers)

    def test_search_engines_are_asked_not_to_list_it(self):
        # public but hidden; people reach it from the store listing only
        self.assertIn('<meta name="robots" content="noindex">', self.page)
        headers = (FOLDER / "site" / "_headers").read_text(encoding="utf-8")
        self.assertIn("  X-Robots-Tag: noindex\n", headers)

    def test_unknown_markdown_stops_the_build(self):
        for text in ("a [link](https://example.invalid)", "> quoted", "1. numbered",
                     "### deeper", "a *single* star", "- item\nnot indented",
                     "## title\nwith a second line"):
            with self.assertRaises(ValueError, msg=text):
                build.convert(text)

    def test_text_is_escaped(self):
        self.assertEqual(build.convert("a <b> & c > d"), "<p>a &lt;b&gt; &amp; c &gt; d</p>")


class PrivacyFactsTest(unittest.TestCase):
    """PRIVACY.md is dated and names Settings and menu labels as the app and
    add-on show them, and the storage places of both systems."""

    def setUp(self):
        self.flat = " ".join((ROOT / "PRIVACY.md").read_text(encoding="utf-8").split())

    def test_dated(self):
        self.assertRegex(self.flat, r"^# Privacy Last updated: \d{4}-\d{2}-\d{2}\. ")

    def test_quoted_labels_exist(self):
        # labels may be split over two string literals in the source
        source = (ROOT / "app" / "ui" / "settings.py").read_text(encoding="utf-8")
        settings = " ".join(re.sub(r'"\s*\n\s*"', "", source).split())
        for label in ("Keep detailed logs for troubleshooting",
                      "Delete unfinished downloads automatically",
                      "Remember the site login so a stopped download can be continued later"):
            self.assertIn(label, self.flat)
            self.assertIn(label, settings)
        menu = (ROOT / "extension" / "js" / "files.js").read_text(encoding="utf-8")
        self.assertIn('"Download with Haulbay"', self.flat)
        self.assertIn("Download with Haulbay", menu)

    def test_both_systems_storage_places(self):
        for place in ("/.config/haulbay", "/.local/state/haulbay", "/.cache/haulbay",
                      "%APPDATA%\\haulbay", "%LOCALAPPDATA%\\haulbay",
                      "%LOCALAPPDATA%\\cache\\haulbay"):
            self.assertIn(place, self.flat)


if __name__ == "__main__":
    unittest.main()
