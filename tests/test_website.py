"""The Haulbay website (server/website/): the committed site is what build.py
makes, says nothing README.md or PRIVACY.md do not say, loads nothing from
elsewhere (only Cloudflare's visit counter may run), never links the hidden
privacy page, and lists every placeholder still to fill."""

from __future__ import annotations

import importlib.util
import json
import re
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "server" / "website"
SITE = FOLDER / "site"

_spec = importlib.util.spec_from_file_location("website_build", FOLDER / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)

# addresses that are names, not requests: XML and JSON-LD vocabularies
NAMESPACES = ("http://www.w3.org/2000/svg", "http://www.sitemaps.org/schemas/sitemap/0.9",
              "https://schema.org")
COUNTER = ("https://static.cloudflareinsights.com", "https://cloudflareinsights.com")
# files added by hand to prove the site to search engines
VERIFICATION = re.compile(r"^(google[0-9a-f]+\.html|BingSiteAuth\.xml)$")


def flat(text: str) -> str:
    return " ".join(text.split()).casefold()


def text_files() -> dict[str, str]:
    return {p.relative_to(SITE).as_posix(): p.read_text(encoding="utf-8")
            for p in SITE.rglob("*") if p.is_file() and p.relative_to(SITE).parts[0] != "img"}


def html_pages() -> dict[str, str]:
    return {k: v for k, v in text_files().items()
            if k.endswith(".html") and not VERIFICATION.match(k)}


class WebsiteBuildTest(unittest.TestCase):
    def test_the_committed_site_is_the_generated_one(self):
        files, _ = build.render()
        for rel, text in files.items():
            self.assertEqual(text, (SITE / rel).read_text(encoding="utf-8"),
                             f"site/{rel} is stale: run python3 server/website/build.py")

    def test_nothing_else_is_deployed(self):
        files, _ = build.render()
        for p in SITE.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(SITE).as_posix()
            allowed = (rel in files or VERIFICATION.match(rel)
                       or re.fullmatch(r"img/[a-z0-9-]+\.(png|webm)", rel))
            self.assertTrue(allowed, f"site/{rel} is not made by build.py")
            if rel.endswith(".png"):   # build.py reads the size from the PNG header
                self.assertEqual(p.read_bytes()[:8], b"\x89PNG\r\n\x1a\n", rel)

    def test_every_claim_is_in_readme_or_privacy(self):
        build.render()
        self.assertGreater(len(build.CLAIMS), 30)
        sources = {name: flat((ROOT / name).read_text(encoding="utf-8"))
                   for name in ("README.md", "PRIVACY.md")}
        for source, text in build.CLAIMS:
            self.assertGreaterEqual(len(text), 20, f"too short to prove anything: {text!r}")
            self.assertIn(flat(text), sources[source], f"not in {source}: {text!r}")

    def test_the_linux_table_is_the_readme_table(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        for row in build.LINUX_ROWS:
            self.assertIn("| " + " | ".join(row) + " |", readme)

    def test_the_download_buttons_fetch_this_versions_files(self):
        # a click downloads the file itself, never a page to pick from
        from app import __version__ as version
        base = f"{build.LINKS['releases']}/download/v{version}/"
        pages = html_pages()
        self.assertIn(f'href="{base}Haulbay-{version}-setup.exe"', pages["index.html"])
        self.assertIn(f'href="{base}Haulbay-{version}-setup.exe"', pages["install/index.html"])
        for _, file, _ in build.LINUX_ROWS:
            name = file.strip("`").replace("<version>", version)
            self.assertIn(f'href="{base}{name}"', pages["linux/index.html"], name)

    def test_the_chrome_buttons_download_the_ready_zip(self):
        # 0.8.3: a click downloads the Chrome package; the page says how to load it
        from app import __version__ as version
        addon = json.loads((ROOT / "extension" / "manifest.json").read_text())["version"]
        href = f'href="{build.LINKS["releases"]}/download/v{version}/haulbay-chrome-{addon}.zip"'
        pages = html_pages()
        for page in ("install/index.html", "chrome/index.html"):
            self.assertIn(href, pages[page], page)
        chrome = flat(pages["chrome/index.html"])
        for step in ("unzip", "load unpacked", f"haulbay-chrome-{addon}", "how-to-install.txt"):
            self.assertIn(step, chrome)
        self.assertNotIn("build_extension.sh", chrome)

    def test_the_build_refuses_markdown_it_does_not_know(self):
        for text in ("a *single* star", "an `open code", "a **half"):
            with self.assertRaises(ValueError, msg=text):
                build.inline(text)
        self.assertEqual(build.inline("a <b> & `c<d>`"),
                         "a &lt;b&gt; &amp; <code>c&lt;d&gt;</code>")


class WebsiteRequestsTest(unittest.TestCase):
    def test_nothing_is_loaded_from_elsewhere(self):
        for rel, text in text_files().items():
            lowered = text.lower()
            # style-src 'self': an inline style would be dropped without a word
            for bad in ("@import", "javascript:", "<iframe", "<object", "<embed", "<base",
                        "<style", " style="):
                self.assertNotIn(bad, lowered, rel)
            self.assertNotRegex(lowered, r"<[a-z]+ [^>]*\bon[a-z]+=", rel)
            # every script is a data block (structured data), never code
            for tag in re.findall(r"<script[^>]*>", lowered):
                self.assertEqual(tag, '<script type="application/ld+json">', rel)
            # pictures, styles, icons, media: from the site itself
            for url in re.findall(r'\b(?:src|poster)="([^"]*)"', text):
                self.assertTrue(url.startswith("/") and not url.startswith("//"), (rel, url))
            for tag in re.findall(r"<link [^>]*>", text):
                url = re.search(r'href="([^"]*)"', tag).group(1)
                if 'rel="canonical"' not in tag:
                    self.assertTrue(url.startswith("/") and not url.startswith("//"), (rel, tag))
            self.assertNotRegex(lowered, r"url\(\s*['\"]?(https?:)?//", rel)

    def test_every_outside_address_is_known(self):
        allowed = (build.SITE_URL,) + NAMESPACES + COUNTER + tuple(build.LINKS.values())
        for rel, text in text_files().items():
            for url in re.findall(r"https?://[^\s\"'<>);]+", text):
                self.assertTrue(any(url == a or url.startswith(a.rstrip("/") + "/")
                                    for a in allowed), f"site/{rel}: {url}")

    def test_only_the_counter_may_run(self):
        headers = (SITE / "_headers").read_text(encoding="utf-8")
        self.assertTrue(headers.startswith("/*\n  "), "the rules must apply to every path")
        csp = re.search(r"Content-Security-Policy: (.*)", headers).group(1)
        rules = dict(part.strip().split(" ", 1) for part in csp.split(";"))
        self.assertEqual(rules["default-src"], "'none'")
        self.assertEqual(rules["script-src"], "https://static.cloudflareinsights.com")
        self.assertEqual(rules["connect-src"], "https://cloudflareinsights.com")
        for name in ("style-src", "img-src", "media-src"):
            self.assertEqual(rules[name], "'self'")
        for name in ("base-uri", "form-action", "frame-ancestors"):
            self.assertEqual(rules[name], "'none'")
        self.assertNotIn("unsafe", csp)
        self.assertIn("X-Content-Type-Options: nosniff", headers)

    def test_links_are_placeholders_or_https(self):
        for key, url in build.LINKS.items():
            self.assertTrue(url.startswith(("#PLACEHOLDER-", "https://")), (key, url))


class WebsitePrivacyTest(unittest.TestCase):
    def test_the_hidden_privacy_page_is_never_linked(self):
        # the privacy page is public but hidden, reached from the stores only
        for rel, text in text_files().items():
            self.assertNotIn("haulbay-privacy", text, rel)
            self.assertNotIn("privacy_page", text, rel)

    def test_the_site_may_be_listed_by_search_engines(self):
        for rel, text in text_files().items():
            self.assertNotIn("noindex", text.lower(), rel)

    def test_the_counter_is_named_in_privacy_md_and_on_the_site(self):
        words = "Cloudflare Web Analytics, which sets no cookies"
        self.assertIn(words, " ".join((ROOT / "PRIVACY.md").read_text(encoding="utf-8").split()))
        self.assertIn(words, " ".join(html_pages()["index.html"].split()))


class WebsiteSearchTest(unittest.TestCase):
    def test_each_page_has_title_description_and_one_heading(self):
        for rel, text in html_pages().items():
            self.assertIn('<html lang="en">', text, rel)
            self.assertIn('name="viewport"', text, rel)
            self.assertRegex(text, r"<title>[^<]{10,70}</title>", rel)
            self.assertRegex(text, r'<meta name="description" content="[^"]{10,170}">', rel)
            self.assertEqual(text.count("<h1>"), 1, rel)

    def test_the_indexnow_key_file_holds_its_own_name(self):
        # Bing (and other IndexNow engines) accept a notice only for a site
        # that serves <key>.txt with the key in it; the key is public by design
        files, _ = build.render()
        keys = [rel for rel in files if re.fullmatch(r"[a-f0-9]{32}\.txt", rel)]
        self.assertEqual(len(keys), 1, "one IndexNow key file at the site root")
        self.assertEqual(files[keys[0]], keys[0][:-4])

    def test_sitemap_canonical_and_robots_agree(self):
        sitemap = (SITE / "sitemap.xml").read_text(encoding="utf-8")
        listed = re.findall(r"<loc>([^<]+)</loc>", sitemap)
        self.assertEqual(listed, [build.SITE_URL + p for p in build.PAGES])
        canonical = {}
        for rel, text in html_pages().items():
            m = re.search(r'<link rel="canonical" href="([^"]+)">', text)
            if m:
                canonical[m.group(1)] = rel
        self.assertEqual(sorted(canonical), sorted(listed))
        for url, rel in canonical.items():
            path = url[len(build.SITE_URL):].strip("/")
            self.assertEqual(rel, f"{path}/index.html" if path else "index.html")
        robots = (SITE / "robots.txt").read_text(encoding="utf-8")
        self.assertIn(f"Sitemap: {build.SITE_URL}/sitemap.xml", robots)
        self.assertNotIn("Disallow: /\n", robots)

    def test_structured_data_has_no_invented_ratings(self):
        home = html_pages()["index.html"]
        data = re.search(r'<script type="application/ld\+json">(.*?)</script>', home).group(1)
        for word in ("aggregateRating", "review", "ratingValue"):
            self.assertNotIn(word, data)

    def test_structured_data_names_the_site_and_follows_the_build(self):
        pages = html_pages()
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', pages["index.html"])
        self.assertEqual(len(blocks), 1)
        nodes = {n["@type"]: n for n in json.loads(blocks[0])["@graph"]}
        self.assertEqual(set(nodes), {"WebSite", "SoftwareApplication"})
        self.assertEqual(nodes["WebSite"]["name"], "Haulbay")
        # the spaced spelling only: a list of typos would be keyword stuffing
        self.assertEqual(nodes["WebSite"]["alternateName"], "Haul Bay")
        app = nodes["SoftwareApplication"]
        self.assertEqual(app["softwareVersion"], build.VERSION)
        self.assertTrue(set(app["sameAs"]) <= set(build.LINKS.values()), app["sameAs"])
        for rel, text in pages.items():
            if rel != "index.html":
                self.assertNotIn("ld+json", text, rel)

    def test_the_sharing_picture_is_a_wide_card_of_the_stated_size(self):
        home = html_pages()["index.html"]
        meta = dict(re.findall(r'<meta property="(og:image[^"]*)" content="([^"]*)">', home))
        png = (SITE / meta["og:image"].removeprefix(build.SITE_URL + "/")).read_bytes()
        width, height = struct.unpack(">II", png[16:24])
        self.assertEqual((meta["og:image:width"], meta["og:image:height"]), (str(width), str(height)))
        self.assertEqual((width, height), (1200, 630))   # the size link previews expect

    def test_verification_files_keep_the_given_form(self):
        for p in SITE.iterdir():
            if p.name.startswith("google") and p.name.endswith(".html"):
                self.assertRegex(p.name, VERIFICATION)
                self.assertEqual(p.read_text(encoding="utf-8").strip(),
                                 f"google-site-verification: {p.name}")


if __name__ == "__main__":
    unittest.main()
