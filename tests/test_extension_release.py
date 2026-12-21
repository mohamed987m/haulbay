"""Extension store-readiness checks."""

import json
import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "extension" / "manifest.json"


class ExtensionReleaseTest(unittest.TestCase):
    def setUp(self):
        self.m = json.loads(MANIFEST.read_text())

    def test_app_and_addon_speak_the_same_protocol(self):
        """Replaces
        test_version_matches_the_app. The app and the add-on keep their own
        versions; what lets them work together is the message protocol. The
        app refuses only a different protocol (app/ipc/server.py hello),
        never an older or newer add-on version."""
        from app.ipc.protocol import PROTOCOL

        hello = re.findall(r"type: \"hello\"[^}]*?\bprotocol:\s*(\d+)",
                           (ROOT / "extension" / "js" / "state.js").read_text())
        self.assertEqual(len(hello), 1, "the hello's protocol number in state.js")
        self.assertEqual(int(hello[0]), PROTOCOL)
        sent = [int(n) for path in sorted((ROOT / "extension").rglob("*.js"))
                for n in re.findall(r"\bv:\s*(\d+)", path.read_text())]
        self.assertGreater(len(sent), 3, "the add-on's messages carry v: <protocol>")
        self.assertEqual(set(sent), {PROTOCOL})

    def test_desktop_only_no_android_entry_and_desktop_stays_140(self):
        """0.7.1: no gecko_android entry. With it, Mozilla's listing said
        "Available on Firefox for Android" for 0.7.0, but the add-on needs the
        desktop app."""
        settings = self.m["browser_specific_settings"]
        self.assertEqual(settings["gecko"]["strict_min_version"], "140.0")
        self.assertNotIn("gecko_android", settings)

    def test_addon_version_is_0_8_1(self):
        # Until 0.8.1 the app and the add-on moved in lockstep (this test was
        # test_version_is_0_8_1_in_lockstep); since then each
        # has its own version (tools/bump_version.py --addon).
        # 0.6.1: the fixes of the 0.6.0 hand test; 0.6.2:
        # embedded players; 0.6.3: the clicking frame's files; 0.6.4: a clean-up, unsigned;
        # 0.6.5: the fixes of the 0.6.4 hand test; 0.7.0:
        # the installers; 0.7.1: the page's
        # button hands a page with nothing caught to the app (0.7.0 is with Mozilla);
        # 0.8.0: the Chrome-family package, its first shared change
        # (the stream listeners attach at load); 0.8.1: the Windows window-front
        # fix (a fresh host per window-opening message) and the Chrome-family
        # On-click message, Firefox otherwise unchanged
        chromium = json.loads((ROOT / "extension" / "chromium" / "manifest.json").read_text())
        self.assertEqual((self.m["version"], chromium["version"]), ("0.8.1", "0.8.1"))

    def test_app_version_is_0_8_2(self):
        # the app's own version (tools/bump_version.py --app): 0.8.2, the first
        # public release, with the add-on staying 0.8.1
        from app import __version__

        self.assertEqual(__version__, "0.8.2")

    def test_no_new_permission(self):
        # 0.5.0 added `contextMenus`; 0.6.0
        # 0.6.0 adds exactly `downloads` and `cookies`, approved by the user
        # in 0.6.0; 0.6.1: `webRequestBlocking`,
        # approved by the user so a form (POST) download is never paused
        self.assertEqual(sorted(self.m["permissions"]),
                         sorted(["webRequest", "nativeMessaging", "tabs", "<all_urls>",
                                 "contextMenus", "downloads", "cookies", "webRequestBlocking"]))
        gecko = self.m["browser_specific_settings"]["gecko"]
        self.assertEqual(gecko["data_collection_permissions"],
                         {"required": ["authenticationInfo", "browsingActivity"]})

    def test_strict_min_version_at_least_140(self):
        minv = self.m["browser_specific_settings"]["gecko"]["strict_min_version"]
        self.assertEqual(minv, "140.0")

    def test_data_collection_permissions_declared(self):
        # Must be inside browser_specific_settings.gecko, not top level
        self.assertNotIn("data_collection_permissions", self.m,
                         "data_collection_permissions must not be at top level")
        gecko = self.m["browser_specific_settings"]["gecko"]
        self.assertIn("data_collection_permissions", gecko)
        dcp = gecko["data_collection_permissions"]
        self.assertIn("required", dcp)
        required = dcp["required"]
        # Only allowed categories
        allowed = {"none", "authenticationInfo", "bookmarksInfo",
                   "browsingActivity", "financialAndPaymentInfo", "healthInfo",
                   "locationInfo", "personalCommunications",
                   "personallyIdentifyingInfo", "searchTerms",
                   "technicalAndInteraction", "websiteActivity",
                   "websiteContent"}
        for cat in required:
            self.assertIn(cat, allowed, f"unknown category: {cat}")
        self.assertIn("authenticationInfo", required)
        self.assertIn("browsingActivity", required)

    def test_no_remote_urls_in_manifest(self):
        text = MANIFEST.read_text()
        for m in re.finditer(r"https?://[^\s\"'<>]+", text):
            self.fail(f"remote URL in manifest: {m.group(0)}")

    def test_no_eval_or_inline_scripts(self):
        for path in (ROOT / "extension").rglob("*.js"):
            text = path.read_text()
            self.assertNotIn("eval(", text, f"eval in {path}")
            self.assertNotIn("new Function", text, f"new Function in {path}")
        html = (ROOT / "extension" / "popup" / "popup.html").read_text()
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html)

    def test_no_placeholder_install_address(self):
        # no install address exists yet, so the
        # add-on links nowhere; the words say how to start Haulbay
        for path in (ROOT / "extension").rglob("*"):
            if path.suffix in (".js", ".html", ".css"):
                self.assertFalse("example.invalid" in path.read_text(encoding="utf-8"), str(path))

    def test_brand_colours(self):
        # the old blue gives way to the brand orange (white on it
        # 5.18:1); amber only as the focus ring drawn inside the orange
        # button (3.59:1 against orange; on white it is only 1.44:1)
        ext = ROOT / "extension"
        for path in ext.rglob("*"):
            if path.suffix in (".js", ".html", ".css"):
                self.assertFalse("#1a73e8" in path.read_text(encoding="utf-8").lower(), str(path))
        content = (ext / "content.js").read_text(encoding="utf-8")
        self.assertIn("background:#c2410c;color:#fff", content)
        self.assertIn("2px solid #ffd166", content)       # the in-page button's focus ring
        self.assertIn('color: "#c2410c"', (ext / "js" / "streams.js").read_text(encoding="utf-8"))
        css = (ext / "popup" / "popup.css").read_text(encoding="utf-8")
        self.assertIn("background: #c2410c; color: #fff", css)
        self.assertRegex(css, r":focus-visible\s*\{[^}]*outline: 2px solid #ffd166;[^}]*outline-offset: -3px")

    def test_frames_talk_only_through_the_background(self):
        # an embedded player's button is drawn by
        # the frame around it; the page must not be able to see or fake that
        # talk, so no window.postMessage, and the click is relayed by frame id
        content = (ROOT / "extension" / "content.js").read_text(encoding="utf-8")
        main = (ROOT / "extension" / "js" / "main.js").read_text(encoding="utf-8")
        self.assertNotIn("postMessage", content)
        self.assertIn("browser.runtime.getFrameId", content)
        # the parent is named by the frame (Firefox) or by webNavigation
        self.assertIn('browser.tabs.sendMessage(tabId, child, { frameId: parent })', main)
        self.assertIn('{ frameId: msg.frameId }', main)
        # without getFrameId the background asks webNavigation
        self.assertIn("browser.webNavigation.getFrame", main)

    def test_the_listing_pack(self):
        # extension/STORE.md is what the maintainer pastes into
        # Mozilla's listing: every permission and data type with its reason,
        # the privacy note, the screenshots and the notes for the reviewer
        path = ROOT / "extension" / "STORE.md"
        if not path.exists():
            return      # the store pack is private: the public copy leaves it out
        store = path.read_text(encoding="utf-8")
        for heading in ("## Summary", "## Permissions", "## Data collection", "## Privacy",
                        "## Screenshots", "## Notes for the reviewer"):
            self.assertIn(heading, store)
        for perm in self.m["permissions"]:
            self.assertIn(f"`{perm}`", store, perm)
        for kind in self.m["browser_specific_settings"]["gecko"]["data_collection_permissions"]["required"]:
            self.assertIn(f"`{kind}`", store, kind)
        self.assertNotIn("example.invalid", store)
        self.assertNotIn("Install the companion app", store)     # 44: no such link any more

    def test_no_browserActivity_string(self):
        text = (ROOT / "extension" / "manifest.json").read_text()
        self.assertNotIn("browserActivity", text)

    def test_no_optional_permission(self):
        # nothing hides in optional permissions (W5 made `webRequestBlocking`
        # a required, approved permission; the list above pins it)
        self.assertNotIn("optional_permissions", self.m)

    def test_background_scripts_are_split_modules(self):
        scripts = self.m["background"]["scripts"]
        self.assertEqual(scripts, ["js/state.js", "js/streams.js", "js/files.js",
                                   "js/candidates.js", "js/subtitles.js", "js/commands.js",
                                   "js/takeover.js",
                                   "js/main.js"])
        for rel in scripts:
            self.assertTrue((ROOT / "extension" / rel).is_file(), rel)

    def test_no_monolithic_background_bundle(self):
        self.assertFalse((ROOT / "extension" / "background.js").exists())
        self.assertNotIn('"background.js"', MANIFEST.read_text())


class ReleaseWorkflowTest(unittest.TestCase):
    """The release workflow builds through
    tools/build_extension.sh, so the RELEASES.md ledger and the add-on
    version checks run in CI as well."""

    def test_release_workflow_uses_the_build_script(self):
        text = (Path(__file__).resolve().parent.parent / ".github" / "workflows"
                / "release.yml").read_text()
        self.assertIn("tools/build_extension.sh", text)
        self.assertNotIn("web-ext build", text)
        # the Linux packages are built by build.yml, not here
        self.assertNotIn("deb packaging TODO", text)

    def test_release_checksums_and_uploads_files_only(self):
        """Reviewer finding: dist/ now also holds the
        unpacked Chromium folder; sha256sum of a folder fails the job."""
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
        self.assertNotIn("sha256sum dist/* ", text)
        self.assertIn("sha256sum dist/*.zip", text)
        self.assertNotRegex(text, r"path:\s*dist/\*\s*$")


class ReleaseAddonStepTest(unittest.TestCase):
    """An app release tag whose add-on version is
    already published (the build refuses to rebuild it, on purpose) skips
    the add-on with a notice instead of failing the release; any other
    build failure still fails it. The step's own shell text is run against
    stand-in build scripts."""

    def step(self):
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        m = re.search(r"\n        id: addon\n        run: \|\n((?:          .*\n)+)", text)
        self.assertIsNotNone(m, "the add-on build step has id: addon and a run block")
        return "".join(line[10:] + "\n" for line in m.group(1).splitlines())

    def run_step(self, fake_build):
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tools").mkdir()
            (Path(tmp) / "tools" / "build_extension.sh").write_text(fake_build, encoding="utf-8")
            out = Path(tmp) / "out"
            out.write_text("", encoding="utf-8")
            run = subprocess.run(["bash", "-e", "-c", self.step()], cwd=tmp, capture_output=True,
                                 text=True, env={**os.environ, "GITHUB_OUTPUT": str(out)})
            return run, out.read_text(encoding="utf-8")

    @linux_only("runs a bash script")
    def test_a_new_add_on_version_is_built(self):
        run, out = self.run_step("echo built\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("built=yes", out)

    @linux_only("runs a bash script")
    def test_an_already_published_add_on_is_skipped_with_a_notice(self):
        run, out = self.run_step(
            "echo 'build_extension: 0.8.1 is already published; bump the version first' >&2\n"
            "exit 2\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("built=no", out)
        self.assertIn("::notice::", run.stdout)

    @linux_only("runs a bash script")
    def test_any_other_failure_fails_the_release(self):
        for fake in ("echo 'lint failed' >&2\nexit 1\n", "echo 'ledger unreadable' >&2\nexit 2\n"):
            run, out = self.run_step(fake)
            self.assertNotEqual(run.returncode, 0, fake)
            self.assertNotIn("built=", out)

    def test_a_published_add_on_still_gets_the_ready_chrome_zip(self):
        # 0.8.3: the website's Chrome download is in every release; it replaces
        # "checksums and upload wait for a build" (an app-only release now
        # uploads the Chrome zip, never the published Firefox zip)
        text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        m = re.search(r"if: steps\.addon\.outputs\.built == 'no'\n\s+run: (.*)\n", text)
        self.assertIsNotNone(m, "a step for built=no")
        self.assertEqual(m.group(1).strip(), "bash tools/build_extension.sh --chrome-only")
        self.assertNotIn("if: steps.addon.outputs.built == 'yes'", text)
        self.assertIn("sha256sum dist/*.zip > dist/SHA256SUMS", text)
        self.assertNotIn("lockstep", text)


class ChromiumManifestTest(unittest.TestCase):
    """The Chrome-family package is a Manifest V3
    copy of Firefox's add-on, from the same scripts; Firefox's own manifest
    is untouched."""

    def setUp(self):
        self.firefox = json.loads(MANIFEST.read_text())
        self.m = json.loads((ROOT / "extension" / "chromium" / "manifest.json").read_text())
        self.worker = (ROOT / "extension" / "chromium" / "worker.js").read_text()

    def test_manifest_v3_with_the_exact_permissions(self):
        self.assertEqual(self.m["manifest_version"], 3)
        # webNavigation names an embedded player's parent frame
        self.assertEqual(self.m["permissions"], ["webRequest", "nativeMessaging", "tabs",
                                                 "contextMenus", "downloads", "cookies",
                                                 "webNavigation", "storage"])
        self.assertNotIn("webNavigation", self.firefox["permissions"])
        self.assertNotIn("storage", self.firefox["permissions"])   # the notice's answer
        self.assertEqual(self.m["host_permissions"], ["<all_urls>"])
        self.assertEqual(self.m["minimum_chrome_version"], "148")
        self.assertNotIn("browser_specific_settings", self.m)
        self.assertEqual(self.m["background"], {"service_worker": "worker.js"})

    def test_the_one_time_notice_says_the_same_in_page_and_popup(self):
        """Chrome's rule, a notice accepted before anything is
        collected; one wording on the notice page and in the popup."""
        page = (ROOT / "extension" / "chromium" / "consent" / "consent.html").read_text()
        script = (ROOT / "extension" / "chromium" / "consent" / "consent.js").read_text()
        popup = (ROOT / "extension" / "popup" / "popup.js").read_text()
        words = ("Haulbay looks at the requests of the pages you open to find videos and files. "
                 "For the ones you download, it gives their request headers and cookies only to "
                 "the Haulbay app on this computer. Nothing goes anywhere else.")
        flat = lambda t: " ".join(t.replace('" +', " ").replace('"', " ").split())
        self.assertIn(words, flat(page))
        self.assertIn(words, flat(popup))
        for label in ('id="allow"', 'id="later"', ">Allow<", ">Not now<"):
            self.assertIn(label, page)
        self.assertIn('<script src="consent.js"></script>', page)
        self.assertNotIn("http", script)
        self.assertNotRegex(page, r"<script>|src=\"https?:")
        self.assertIn('"sg:consent"', script)

    def test_the_chrome_family_listing_pack(self):
        """What the maintainer pastes into the Chrome, Edge and Opera
        forms: a reason per permission, the single purpose, remote code, the
        data use with Limited Use, the notice for the reviewer; no site names."""
        path = ROOT / "extension" / "STORE_chromium.md"
        if not path.exists():
            return      # the store pack is private: the public copy leaves it out
        store = path.read_text(encoding="utf-8")
        for heading in ("## Summary", "## Single purpose", "## Permissions", "## Remote code",
                        "## Data use", "## Privacy", "## Screenshots", "## Notes for the reviewer",
                        "## The add-on id"):
            self.assertIn(heading, store)
        for perm in self.m["permissions"] + self.m["host_permissions"]:
            self.assertRegex(store, rf"(?m)^- `{re.escape(perm)}`: \S", perm)
        self.assertIn("Limited Use", store)
        self.assertIn("Authentication information", store)
        self.assertIn("Web history", store)
        self.assertNotRegex(store, r"https?://")       # addresses are filled in at release
        self.assertIn("haulbay-privacy.pages.dev", store)  # the privacy page
        self.assertNotIn("Firefox", store.split("## Notes for the reviewer")[0])
        self.assertIn("the Download button is drawn on the page", store)   # review: content scripts
        self.assertIn("never goes into a zip you", store)                  # no key in an upload

    def test_the_privacy_page_is_public_and_covers_the_add_on(self):
        """The privacy page sits beside the README,
        never in a private folder, and says what the add-on passes on."""
        self.assertFalse((ROOT / "docs" / "PRIVACY.md").exists())
        page = (ROOT / "PRIVACY.md").read_text(encoding="utf-8")
        for words in ("request headers and cookies", "one-time notice", "Limited Use",
                      "only to the Haulbay app", "nothing on disk except", "tested on Chrome"):
            self.assertIn(words, page)
        self.assertIn("(PRIVACY.md)", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_one_place_for_the_chrome_family_ids(self):
        """The ids the stores give go into one tuple beside
        Firefox's id; each is 32 letters a-p; no store id is ever removed."""
        from app import ADDON_ID, CHROMIUM_ADDON_IDS
        self.assertIsInstance(CHROMIUM_ADDON_IDS, tuple)
        for i in CHROMIUM_ADDON_IDS:
            self.assertRegex(i, r"^[a-p]{32}$")
        self.assertNotIn(ADDON_ID, CHROMIUM_ADDON_IDS)

    def test_the_test_copy_s_key_gives_an_id_the_app_registers(self):
        """The unpacked test copy carries the local test key
        (extension/chromium/public_key.txt), so its id is fixed; the app must
        know that id, or the test copy cannot reach it. The store's id is
        added beside it at publish time."""
        import base64
        import hashlib
        from app import CHROMIUM_ADDON_IDS
        text = (ROOT / "extension" / "chromium" / "public_key.txt").read_text()
        self.assertNotIn("PRIVATE", text)
        der = base64.b64decode("".join(text.split()))
        test_id = "".join(chr(ord("a") + int(c, 16)) for c in hashlib.sha256(der).hexdigest()[:32])
        self.assertIn(test_id, CHROMIUM_ADDON_IDS)

    def test_same_add_on_as_firefox(self):
        for key in ("name", "version", "description", "content_scripts", "icons"):
            self.assertEqual(self.m[key], self.firefox[key], key)
        self.assertEqual(self.m["action"]["default_popup"],
                         self.firefox["browser_action"]["default_popup"])
        self.assertEqual(self.m["action"]["default_icon"],
                         self.firefox["browser_action"]["default_icon"])

    def test_stream_listeners_attach_when_the_script_loads(self):
        """A Chromium worker gets only the listeners added
        at its start; the call sits at the top level of streams.js."""
        src = (ROOT / "extension" / "js" / "streams.js").read_text()
        self.assertRegex(src, r"(?m)^registerStreamListeners\(\);$")
        self.assertNotIn("removeListener(streamListeners", src)

    def test_worker_loads_firefox_background_scripts_in_order(self):
        found = re.search(r"importScripts\(([^)]*)\)", self.worker, re.S)
        self.assertIsNotNone(found)
        listed = re.findall(r'"([^"]+)"', found.group(1))
        self.assertEqual(listed, self.firefox["background"]["scripts"])
        # the one Chromium difference the shared scripts need at load
        self.assertIn("browser.browserAction ??= browser.action", self.worker)
        self.assertLess(self.worker.index("browserAction"), found.start())


if __name__ == "__main__":
    unittest.main()
