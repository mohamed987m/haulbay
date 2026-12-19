"""The FakeFirefox fixture proves itself, and today's code is
pinned against it where today's behaviour is right: add-on state from the
profile files, the running check from a fake /proc, and the app socket
speaking protocol v2 to a fake native port (incl. faults the app survives)."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from app.store import settings as cfg  # noqa: E402
from app.context import App  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from fixtures.fake_firefox import FakeFirefox, FakeNativePort  # noqa: E402


class FakeProfilesTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-fakefx-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.fx = FakeFirefox(self.root)

    def test_enabled_disabled_and_app_disabled(self):
        for state, want in (("enabled", "installed and enabled"),
                            ("user_disabled", "installed but disabled"),
                            ("app_disabled", "installed but disabled")):
            with self.subTest(state=state):
                fx = FakeFirefox(os.path.join(self.root, state))
                fx.addon(fx.profile(), state)
                self.assertEqual(fx.browser_info().addon_state(), want)

    def test_profiles_ini_sections(self):
        self.fx.profile("abc.default", install_section=True)
        self.fx.profile("other", relative=False, default=False)
        ini = (self.fx.home / ".mozilla" / "firefox" / "profiles.ini").read_text()
        self.assertIn("[Profile0]", ini)
        self.assertIn("[Profile1]", ini)
        self.assertIn("IsRelative=0", ini)
        self.assertIn("[Install", ini)

    def test_snap_profile_and_a_temporary_addon_writes_no_entry(self):
        # a real sample: a temporary add-on has NO entry
        prof = self.fx.profile("snap.default", snap=True)
        self.assertIsNone(self.fx.addon(prof, "temporary"))
        data = json.loads((prof / "extensions.json").read_text())
        self.assertEqual(data["addons"], [])
        self.assertIn("snap", str(prof))

    def test_the_signed_entry_has_the_real_shape_and_a_toggle(self):
        prof = self.fx.profile("abcd1234.default")
        entry = self.fx.addon(prof, "installed_inactive")
        for key in ("syncGUID", "signedState", "sourceURI", "path", "installDate"):
            self.assertIn(key, entry)
        self.assertEqual((entry["location"], entry["active"], entry["userDisabled"],
                          entry["appDisabled"], entry["signedState"]),
                         ("app-profile", False, False, False, 2))
        self.assertTrue(entry["path"].startswith(str(prof)))
        self.assertTrue(self.fx.addon(prof, "installed_inactive", active=True)["active"])
        raw = (Path(__file__).parent / "fixtures" / "addon_entries.json").read_text()
        self.assertNotIn("/home/", raw)

    def test_fake_proc_running_firefox(self):
        info = self.fx.browser_info()
        self.assertFalse(info.firefox_running())
        self.fx.running("firefox")
        self.assertTrue(self.fx.browser_info().firefox_running())

    def test_nothing_outside_the_root(self):
        self.fx.addon(self.fx.profile(), "enabled")
        self.fx.running()
        for path in Path(self.root).rglob("*"):
            self.assertTrue(str(path).startswith(self.root))


class FakeNativePortTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-fakeport-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        sandbox_paths(self, cache=os.path.join(self.root, "cache"), db=Path(self.root) / "h.db", settings=Path(self.root) / "s.json")
        self.app = App()
        self.sock = os.path.join(self.root, "a.sock")
        self.server = ExtensionServer(self.app, path=self.sock)
        self.server.start()
        self.addCleanup(self.server.stop)

    def port(self):
        p = FakeNativePort(self.sock).connect()
        self.addCleanup(p.close)
        return p

    def test_hello_welcome_for_0_3_0_and_0_3_1(self):
        for version in ("0.3.0", "0.3.1"):
            with self.subTest(version=version):
                reply = self.port().hello(version)
                self.assertEqual(reply["type"], "welcome")

    def test_ping_pong_carries_re(self):
        p = self.port()
        p.hello()
        reply = p.ping()
        self.assertEqual(reply["type"], "pong")
        self.assertEqual(reply["re"], "p2")

    def test_late_hello_still_welcomed(self):
        self.assertEqual(self.port().hello(delay=0.5)["type"], "welcome")

    def test_oversized_line_drops_only_that_connection(self):
        bad = self.port()
        bad.hello()
        bad.send_oversized()
        self.assertTrue(bad.closed_by_app())
        self.assertEqual(self.port().hello()["type"], "welcome")

    def test_not_json_is_survived(self):
        p = self.port()
        p.send_not_json()
        self.assertEqual(p.hello()["type"], "welcome")

    def test_drop_marks_the_extension_disconnected(self):
        from test_pipeline import wait_for

        p = self.port()
        p.hello()
        self.assertTrue(wait_for(self.server.has_clients, 5))
        p.drop()
        self.assertTrue(wait_for(lambda: not self.server.has_clients(), 5))


if __name__ == "__main__":
    unittest.main()
