"""Runs every extension script under quickjs with the stubs and assertions
from tests_js/.

Each file tests_js/<name>.test.js is paired with extension/<name>.js: one test
method is generated per pair, so a new .test.js file is picked up automatically
and a file whose script is missing fails loudly.

- background.test.js covers issues 2, 3 and 7 (header capture for every
  candidate request, tab-only page identity, per-request id replies).
- content.test.js covers issue 8 (overlay button interval cleanup).

Skipped when quickjs is missing: pip install quickjs. verify.sh treats that
as a FAIL, not a skip.
"""

import glob
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = "/* ===================== ASSERTIONS ===================== */"

try:
    import quickjs
except ImportError:  # pragma: no cover
    quickjs = None

HAVE_QUICKJS = quickjs is not None


def discover_suites() -> list[tuple[str, str, str]]:
    """[(name, extension script, test js)] for every tests_js/*.test.js."""
    suites = []
    for js in sorted(glob.glob(os.path.join(ROOT, "tests_js", "*.test.js"))):
        name = os.path.basename(js)[: -len(".test.js")]
        candidates = [os.path.join(ROOT, "extension", name + ".js"),
                      os.path.join(ROOT, "extension", name, name + ".js"),
                      os.path.join(ROOT, "extension", "js", "main.js")]
        script = next((p for p in candidates if os.path.isfile(p)), candidates[0])
        if not os.path.isfile(script):
            raise FileNotFoundError(
                f"{js} has no matching script ({candidates[0]} or {candidates[1]}); "
                "name them the same")
        suites.append((name, script, js))
    return suites


SUITES = discover_suites()


@unittest.skipUnless(HAVE_QUICKJS, "quickjs not installed (pip install quickjs)")
class ExtensionScriptsTest(unittest.TestCase):
    def _run_suite(self, script_rel, test_rel, as_chromium=False):
        with open(test_rel) as f:
            test_src = f.read()
        if MARKER not in test_src:
            self.fail(f"{test_rel} is missing the '{MARKER}' separator")
        stub = test_src.split(MARKER)[0]
        if script_rel.endswith(os.path.join("js", "main.js")):
            manifest = json.loads(
                Path(ROOT, "extension", "manifest.json").read_text())
            parts = []
            for rel in manifest.get("background", {}).get("scripts", []):
                parts.append(Path(ROOT, "extension", rel).read_text())
            src = "\n".join(parts)
        else:
            with open(script_rel) as f:
                src = f.read()
        ctx = quickjs.Context()
        # stubs first, then the real script (its top-level const bindings stay
        # visible in this realm), then the assertions are kicked off
        ctx.eval(stub)
        if as_chromium:
            ctx.eval(CHROMIUM_SHIM)
        ctx.eval(src)
        # Promise.resolve() handles both async and plain __run() functions
        ctx.eval(
            "Promise.resolve(globalThis.__run())"
            ".then(r => { globalThis.__results = r; },"
            " e => { globalThis.__error = String(e && e.stack || e); })")
        for _ in range(5000):
            ran = ctx.execute_pending_job()
            ctx.eval("globalThis.__runTimers && globalThis.__runTimers(1)")
            err = ctx.eval("globalThis.__error && String(globalThis.__error)")
            if err:
                self.fail(f"{script_rel}: test script raised: {err}")
            if ctx.eval("globalThis.__results") is not None:
                break
            if not ran:
                break
        raw = ctx.eval("JSON.stringify(globalThis.__results)")
        return json.loads(raw) if raw else []

    def _assert_results(self, name, results):
        self.assertTrue(results, f"{name}: no assertions were produced")
        for r in results:
            self.assertTrue(r["ok"], f"{name}: {r['name']} failed: {r['detail']}")


# the background suites run a second time as the Chrome
# family sees them (Manifest V3, extraHeaders, no getFrameId, no blocking,
# the one-time notice already allowed). A check that is Firefox's alone says
# so with `if (!globalThis.__asChromium)`.
CHROMIUM_SHIM = r"""
(function () {
  const b = globalThis.browser;
  globalThis.__asChromium = true;
  if (b.webRequest) {
    b.webRequest.OnBeforeSendHeadersOptions = { REQUEST_HEADERS: "requestHeaders",
                                                EXTRA_HEADERS: "extraHeaders" };
  }
  const own = b.runtime.getManifest;
  b.runtime.getManifest = () => Object.assign({}, own ? own() : {}, {
    manifest_version: 3,
    permissions: ["webRequest", "nativeMessaging", "tabs", "contextMenus", "downloads",
                  "cookies", "webNavigation", "storage"] });
  b.runtime.id = b.runtime.id || "addon-id";
  b.runtime.getURL = b.runtime.getURL || ((p) => "chrome-extension://addon-id/" + (p || ""));
  b.storage = b.storage || { local: { get: () => Promise.resolve({ consent: true }),
                                      set: () => Promise.resolve() } };
  delete b.runtime.getFrameId;
  b.action = b.action || b.browserAction;     // Chromium has action only;
  delete b.browserAction;
  b.browserAction ??= b.action;              // extension/chromium/worker.js maps it back
})();
"""


def _is_background(script):
    return script.endswith(os.path.join("js", "main.js"))


def _twin(name, script):
    # the chromium* suites are Chromium-shaped already: no second run
    return _is_background(script) and not name.startswith("chromium")


# one test method per tests_js/<name>.test.js (and, for the background
# suites, a second one as the Chrome family)
def _make_test(name, script, test_js, as_chromium=False):
    def test(self):
        self._assert_results(name, self._run_suite(script, test_js, as_chromium))

    test.__name__ = f"test_{name}" + ("_as_chromium" if as_chromium else "")
    return test


for _name, _script, _test_js in SUITES:
    setattr(ExtensionScriptsTest, f"test_{_name}",
            _make_test(_name, _script, _test_js))
    if _twin(_name, _script):
        setattr(ExtensionScriptsTest, f"test_{_name}_as_chromium",
                _make_test(_name, _script, _test_js, as_chromium=True))


class PopupMarkupTest(unittest.TestCase):
    def test_popup_has_collapsed_diagnostics_without_addresses(self):
        import re
        html = Path(os.path.join(ROOT, "extension", "popup", "popup.html")).read_text()
        self.assertRegex(html, r"<details[^>]*>\s*<summary>Diagnostics</summary>")
        self.assertNotRegex(html, r"<details[^>]*\bopen\b")
        self.assertIsNone(re.search(r"https?://", html))


class SuitesDiscoveryTest(unittest.TestCase):
    """Every tests_js/*.test.js must have its extension script and must run."""

    def test_every_test_js_file_is_paired(self):
        js_files = sorted(glob.glob(os.path.join(ROOT, "tests_js", "*.test.js")))
        self.assertGreaterEqual(len(js_files), 2,
                                 "background.test.js and content.test.js must exist")
        names = {os.path.basename(p) for _, _, p in SUITES}
        self.assertEqual(names, {os.path.basename(p) for p in js_files},
                         "a tests_js/*.test.js file is not being run")
        for name, script, js in SUITES:
            self.assertTrue(os.path.isfile(script), f"{js} has no script {script}")
            with open(js) as f:
                self.assertIn(MARKER, f.read(), f"{js} lost its separator marker")

    def test_runner_generates_one_test_per_suite(self):
        methods = [m for m in dir(ExtensionScriptsTest) if m.startswith("test_")]
        want = [f"test_{n}" for n, _, _ in SUITES]
        want += [f"test_{n}_as_chromium" for n, script, _ in SUITES if _twin(n, script)]
        self.assertEqual(sorted(methods), sorted(want))


if __name__ == "__main__":
    unittest.main()
