"""The Windows hooks of the shared registration
(app/platform/windows/register.py), with a fake registry and fake tasks:
the manifest (the add-on id, the absolute host path) in the state folder,
the HKCU key pointing at it, the start task; reading back which host is
registered; removal of the key (also a stale one), the manifest, the start
task and Task Manager's login note, but never a key of another add-on; a
sandboxed run writes its own manifest and touches nothing of the account."""

import json
import unittest
from pathlib import Path
from unittest import mock

from app import ADDON_ID
from app.platform.windows import autostart, paths, register, start_timer, winapi
from tests.helpers import sandbox_paths
from tests.win_fakes import FakeWinreg

KEY = r"Software\Mozilla\NativeMessagingHosts\haulbay"
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
HOST = Path(r"D:\Programs\Haulbay\haulbay-host.exe")


class WindowsRegisterTest(unittest.TestCase):
    def setUp(self):
        self.where = sandbox_paths(self)
        self.reg = FakeWinreg()
        self.tasks = set()
        patches = [
            mock.patch.object(winapi, "winreg", return_value=self.reg),
            mock.patch.object(paths, "is_sandboxed", return_value=False),
            mock.patch.object(start_timer, "create",
                              side_effect=lambda name, *a, **k: self.tasks.add(name) or True),
            mock.patch.object(start_timer, "delete",
                              side_effect=lambda name: self.tasks.discard(name) or True),
            mock.patch.object(start_timer, "exists", side_effect=lambda name: name in self.tasks)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_write_host_writes_the_manifest_and_points_the_key_at_it(self):
        path = register.write_host(HOST)
        self.assertEqual(path, self.where["state"] / "haulbay.json")
        self.assertEqual(register.user_manifest_path(), path)
        self.assertEqual(self.reg.value(KEY), str(path))
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((data["name"], data["path"], data["type"]),
                         ("haulbay", str(HOST), "stdio"))
        self.assertEqual(data["allowed_extensions"], [ADDON_ID])
        self.assertEqual(self.tasks, {"Haulbay start"})
        self.assertEqual(register.registered_host(), str(HOST))
        self.assertEqual(register.write_host(HOST), path, "writing twice is harmless")
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["haulbay.json"],
                         "no temp file left")

    def test_remove_host_removes_key_manifest_task_and_the_login_note(self):
        path = register.write_host(HOST)
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, APPROVED) as key:
            self.reg.SetValueEx(key, autostart.VALUE, 0, 3, b"\x03")
        self.assertTrue(register.remove_host())
        self.assertIsNone(self.reg.value(KEY))
        self.assertFalse(path.exists())
        self.assertEqual(self.tasks, set())
        self.assertIsNone(self.reg.value(APPROVED, autostart.VALUE))
        self.assertIsNone(register.registered_host())
        self.assertFalse(register.remove_host(), "nothing left to remove")

    def test_a_key_whose_manifest_is_gone_is_still_removed(self):
        register.write_host(HOST).unlink()
        self.assertIsNone(register.registered_host())
        self.assertTrue(register.remove_host())
        self.assertIsNone(self.reg.value(KEY))

    def test_a_key_of_another_add_on_is_never_touched(self):
        other = self.where["state"] / "other.json"
        other.write_text(json.dumps({"name": "haulbay", "path": "x",
                                     "allowed_extensions": ["someone@else"]}))
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, KEY) as key:
            self.reg.SetValueEx(key, "", 0, 1, str(other))
        self.assertIsNone(register.registered_host())
        self.assertFalse(register.remove_host())
        self.assertEqual(self.reg.value(KEY), str(other))
        self.assertTrue(other.exists())

    def test_a_sandboxed_run_writes_its_own_manifest_and_nothing_of_the_account(self):
        paths.is_sandboxed.return_value = True
        path = register.write_host(HOST)
        self.assertTrue(path.exists())
        self.assertEqual(self.reg.keys, {})
        self.assertEqual(self.tasks, set())
        self.assertFalse(register.remove_host())

    # ---- installed for every user (the installer's HKLM key, T21) ----------

    def _machine(self, host_entry="haulbay-host.exe", view=64, addon=ADDON_ID):
        folder = self.where["state"].parent / "Program Files" / "Haulbay"
        folder.mkdir(parents=True)
        manifest = folder / "haulbay.json"
        manifest.write_text(json.dumps({"name": "haulbay", "path": host_entry, "type": "stdio",
                                        "allowed_extensions": [addon]}), encoding="utf-8")
        self.reg.set_machine(KEY, str(manifest), view)
        return folder, manifest

    def test_the_installers_entry_is_read_with_its_relative_host(self):
        folder, _manifest = self._machine()
        self.assertEqual(register.registered_host(), str(folder / "haulbay-host.exe"))

    def test_either_hklm_view_is_read(self):
        folder, _manifest = self._machine(view=32)
        self.assertEqual(register.registered_host(), str(folder / "haulbay-host.exe"))

    def test_a_users_own_key_wins_over_the_installers_as_in_firefox(self):
        self._machine()
        register.write_host(HOST)           # no HKLM entry for HOST: the per-user path
        self.assertEqual(register.registered_host(), str(HOST))

    def test_registering_the_installed_program_makes_only_the_users_task(self):
        folder, manifest = self._machine()
        stale = self.where["state"] / "haulbay.json"
        stale.write_text(json.dumps({"name": "haulbay", "path": r"D:\old\haulbay-host.exe",
                                     "allowed_extensions": [ADDON_ID]}), encoding="utf-8")
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, KEY) as key:
            self.reg.SetValueEx(key, "", 0, 1, str(stale))   # an older per-user install
        host = folder / "haulbay-host.exe"
        self.assertEqual(register.write_host(host), manifest)
        self.assertIsNone(self.reg.value(KEY), "our stale per-user key would hide HKLM")
        self.assertFalse(stale.exists())
        self.assertEqual(self.tasks, {"Haulbay start"})
        self.assertEqual(register.registered_host(), str(host))

    def test_unregistering_the_installed_program_removes_the_users_task(self):
        folder, manifest = self._machine()
        register.write_host(folder / "haulbay-host.exe")
        self.assertTrue(register.remove_host())
        self.assertEqual(self.tasks, set())
        self.assertTrue(manifest.exists(), "the program's own files are the uninstaller's")
        self.assertEqual(list(self.reg.machine.values()), [{"": str(manifest)}],
                         "HKLM is the uninstaller's")

    def test_each_account_gets_its_start_task_at_its_first_start(self):
        # the seam's ensure() with the Windows hooks: another account than
        # the one that installed has the HKLM entry but no task yet
        from app.platform import register as seam
        folder, _manifest = self._machine()
        host = folder / "haulbay-host.exe"
        host.write_bytes(b"")
        made = []
        real_create = start_timer.create.side_effect
        start_timer.create.side_effect = lambda name, *a, **k: made.append(name) or real_create(name)
        with mock.patch.object(seam, "_registered_host", register.ensure_view), \
                mock.patch.object(seam, "_write_host", register.write_host), \
                mock.patch.object(seam.spawn, "frozen", return_value=True), \
                mock.patch.object(seam, "host_path", return_value=host):
            self.assertTrue(seam.ensure(), "the first start makes this user's task")
            self.assertFalse(seam.ensure(), "and the next start changes nothing")
        self.assertEqual(made, ["Haulbay start"])
        self.assertIsNone(self.reg.value(KEY), "no per-user key: HKLM serves every user")

    def test_the_same_program_spelled_otherwise_is_registered(self):
        from app.platform import register as seam
        self.assertTrue(seam.same_path("D:/Programs/Haulbay/x.exe", "D:/Programs/./Haulbay/x.exe"))
        self.assertFalse(seam.same_path(None, "x"))

    def test_the_32_bit_view_is_read_first_as_in_firefox(self):
        folder, _manifest = self._machine(view=32)
        other = folder.parent / "Other"
        other.mkdir()
        (other / "haulbay.json").write_text(json.dumps(
            {"name": "haulbay", "path": "haulbay-host.exe", "allowed_extensions": [ADDON_ID]}),
            encoding="utf-8")
        self.reg.set_machine(KEY, str(other / "haulbay.json"), 64)
        self.assertEqual(register.registered_host(), str(folder / "haulbay-host.exe"))

    def test_a_sandboxed_run_never_acts_on_the_installers_entry(self):
        folder, _manifest = self._machine()
        paths.is_sandboxed.return_value = True
        register.write_host(folder / "haulbay-host.exe")
        self.assertEqual(self.tasks, set())
        self.assertFalse(register.remove_host())

    def test_another_add_ons_user_key_is_kept_even_when_hklm_is_ours(self):
        folder, manifest = self._machine()
        other = self.where["state"] / "other.json"
        other.write_text(json.dumps({"name": "haulbay", "path": "x",
                                     "allowed_extensions": ["someone@else"]}))
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, KEY) as key:
            self.reg.SetValueEx(key, "", 0, 1, str(other))
        self.assertEqual(register.write_host(folder / "haulbay-host.exe"), manifest)
        self.assertEqual(self.reg.value(KEY), str(other), "never another add-on's key")
        self.assertTrue(other.exists())

    def test_an_hklm_entry_of_another_add_on_is_not_ours(self):
        self._machine(addon="someone@else")
        self.assertIsNone(register.registered_host())
        self.assertFalse(register.remove_host())

    def test_the_seam_names_are_the_public_functions(self):
        # ensure() sees an installed program as registered for this user
        # only once this user's start task exists
        self.assertIs(getattr(register, "_registered_host"), register.ensure_view)
        self.assertIs(getattr(register, "_write_host"), register.write_host)
        self.assertIs(getattr(register, "_remove_host"), register.remove_host)



TEST_ID = "abcdefghijklmnopabcdefghijklmnop"     # 32 letters a-p, a test id only
CHROME_KEYS = [rf"Software\{b}\NativeMessagingHosts\haulbay"
               for b in (r"Google\Chrome", "Chromium", r"Microsoft\Edge", r"BraveSoftware\Brave-Browser")]


class WindowsChromiumRegisterTest(unittest.TestCase):
    """The Chrome family's per-user keys on Windows, beside
    Firefox's, written and removed through the same seam."""

    setUp = WindowsRegisterTest.setUp

    def ids(self, ids=(TEST_ID,)):
        from app.platform import register as seam
        p = mock.patch.object(seam, "CHROMIUM_ADDON_IDS", ids)
        p.start()
        self.addCleanup(p.stop)

    def test_the_four_keys_point_at_one_file_naming_the_add_on(self):
        self.ids()
        register.write_chromium(HOST)
        path = self.where["state"] / "haulbay-chromium.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((data["name"], data["path"], data["type"], data["allowed_origins"]),
                         ("haulbay", str(HOST), "stdio", [f"chrome-extension://{TEST_ID}/"]))
        for key in CHROME_KEYS:
            self.assertEqual(self.reg.value(key), str(path), key)
        self.assertIsNone(self.reg.value(KEY), "Firefox's key is not this one's business")
        self.assertEqual(register.chromium_manifest_paths(), [path])

    def test_no_id_nothing(self):
        self.ids(())
        self.assertEqual(register.write_chromium(HOST), [])
        self.assertEqual(self.reg.keys, {})

    def test_another_add_ons_key_is_never_touched_and_ours_go(self):
        self.ids()
        other = self.where["state"] / "other.json"
        other.write_text(json.dumps({"name": "haulbay", "path": "x",
                                     "allowed_origins": ["chrome-extension://otheraddon/"]}))
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, CHROME_KEYS[0]) as key:
            self.reg.SetValueEx(key, "", 0, 1, str(other))
        register.write_chromium(HOST)
        self.assertEqual(self.reg.value(CHROME_KEYS[0]), str(other))
        self.assertTrue(register.remove_chromium())
        self.assertEqual(self.reg.value(CHROME_KEYS[0]), str(other))
        for key in CHROME_KEYS[1:]:
            self.assertIsNone(self.reg.value(key))
        self.assertFalse((self.where["state"] / "haulbay-chromium.json").exists())
        self.assertTrue(other.exists())

    def test_a_sandboxed_run_touches_no_key(self):
        self.ids()
        paths.is_sandboxed.return_value = True
        register.write_chromium(HOST)
        self.assertEqual(self.reg.keys, {})
        self.assertTrue((self.where["state"] / "haulbay-chromium.json").exists())

    def test_a_key_whose_file_is_gone_is_repaired_and_removed(self):
        # review: the state folder moved or the file was deleted
        self.ids()
        gone = self.where["state"] / "old" / "haulbay-chromium.json"
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, CHROME_KEYS[1]) as key:
            self.reg.SetValueEx(key, "", 0, 1, str(gone))
        register.write_chromium(HOST)
        self.assertEqual(self.reg.value(CHROME_KEYS[1]),
                         str(self.where["state"] / "haulbay-chromium.json"))
        with self.reg.CreateKey(self.reg.HKEY_CURRENT_USER, CHROME_KEYS[2]) as key:
            self.reg.SetValueEx(key, "", 0, 1, str(gone))
        self.assertTrue(register.remove_chromium())
        self.assertIsNone(self.reg.value(CHROME_KEYS[2]))

    def test_the_seam_takes_the_windows_chrome_family_hooks(self):
        from app.platform import register as seam
        src = Path(seam.__file__).read_text(encoding="utf-8")
        for name in ("write_chromium", "remove_chromium", "chromium_manifest_paths"):
            self.assertIn(f'"{name}"', src.split("windows_overrides(globals()")[1])
            self.assertTrue(callable(getattr(register, name)))


if __name__ == "__main__":
    unittest.main()
