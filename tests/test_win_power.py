"""Shutting down and quitting on Windows, with the
Win32 door and subprocess faked: allowed only with the shutdown privilege;
`shutdown /s /t 0` from System32 without a window; a refusal is said in
plain words; the session end and the app's quit run the one Quit once."""

import unittest
from types import SimpleNamespace
from unittest import mock

from app.platform.windows import paths, power, quit as wquit, winapi as w


class WindowsPowerTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(paths, "is_sandboxed", return_value=False)
        p.start()
        self.addCleanup(p.stop)

    def test_a_test_or_sandbox_run_never_shuts_the_computer_down(self):
        """Stage A on Windows: a Linux test reached the real shutdown.exe and
        switched the computer off."""
        paths.is_sandboxed.return_value = True
        with mock.patch.object(power.subprocess, "run") as run:
            ok, text = power.power_off()
        run.assert_not_called()
        self.assertFalse(ok)
        self.assertIn("test", text)

    def test_allowed_only_with_the_shutdown_privilege(self):
        with mock.patch.object(w, "has_privilege", return_value=True) as has:
            ok, text = power.can_power_off()
        has.assert_called_once_with("SeShutdownPrivilege")
        self.assertTrue(ok)
        self.assertIn("lets Haulbay", text)
        for answer in (dict(return_value=False), dict(side_effect=OSError(5, "x"))):
            with mock.patch.object(w, "has_privilege", **answer):
                ok, text = power.can_power_off()
            self.assertFalse(ok)
            self.assertTrue(text.startswith("The system does not allow it"))

    def test_power_off_runs_shutdown_from_system32_without_a_window(self):
        with mock.patch.object(power.subprocess, "run",
                               return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(power.power_off(), (True, ""))
        cmd = run.call_args.args[0]
        self.assertTrue(cmd[0].endswith("shutdown.exe") and "System32" in cmd[0])
        self.assertEqual(cmd[1:], ["/s", "/t", "0", "/d", "p:0:0"])
        self.assertEqual(run.call_args.kwargs["creationflags"], w.CREATE_NO_WINDOW)

    def test_a_refused_shutdown_is_said_in_plain_words(self):
        for answer in (dict(return_value=SimpleNamespace(returncode=1190)),
                       dict(side_effect=OSError(2, "x"))):
            with mock.patch.object(power.subprocess, "run", **answer):
                ok, text = power.power_off()
            self.assertFalse(ok)
            self.assertEqual(text, "Haulbay could not shut down the computer: the system refused.")


class Signal:
    def __init__(self):
        self.slots = []

    def connect(self, fn):
        self.slots.append(fn)

    def emit(self, *args):
        for fn in self.slots:
            fn(*args)


class WindowsQuitTest(unittest.TestCase):
    def test_session_end_and_quit_run_the_one_quit_once(self):
        app = SimpleNamespace(commitDataRequest=Signal(), aboutToQuit=Signal())
        calls = []
        wquit.install(app, lambda: calls.append(1))
        app.commitDataRequest.emit(object())
        app.aboutToQuit.emit()
        self.assertEqual(calls, [1])


if __name__ == "__main__":
    unittest.main()
