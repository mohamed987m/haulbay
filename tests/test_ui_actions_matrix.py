"""The bottom action row and ONE action gate.

- the actions table follows view_model.actions_for
- the user's example: a cancelled row enables exactly Continue, Re-detect
  and Remove; nothing selected: every button grey;
- for EVERY state x EVERY action x EVERY entry point (bottom button click,
  context-menu item, shortcut, direct perform): an enabled action reaches
  the engine, a disabled one does nothing (no engine call, state unchanged,
  the reason shown);
- static: no UI module calls an engine action method except the window's
  `_run_action`, which only `MainWindow.perform` calls;
- the engine refuses (False + one log line) an action its state does not
  allow;
- a saved table layout that still has the dropped buttons column loads.
"""

import ast
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtCore import QEvent, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.ui import main_window as mw  # noqa: E402
from app.ui import queue_panel  # noqa: E402
from app.ui import view_model as vm  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# the engine (or facade) call each action makes; open_* go to the desktop
ENGINE_CALL = {"pause": "pause", "resume": "resume", "cancel": "cancel",
               "continue": "continue_job", "redetect": "begin_waiting",
               "remove": "remove_history"}   # one list, the row goes with its record
# the three queue actions go to the queue book, not the engine
QUEUE_CALL = {"start_now": "start_now", "move_to_queue": "move_to_queue",
              "remove_from_queue": "remove_from_queue"}
SHORTCUTS = {"pause": "pause", "remove": "remove", "open": "open"}

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class SpecificationTest(unittest.TestCase):
    def test_start_over_is_not_a_window_action(self):
        self.assertNotIn("start_over", vm.ACTIONS)


class WindowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-actmx-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.window = mw.MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.qt.processEvents()

    def job(self, jid, state, runner=True):
        out = Path(self.work, f"f{jid}.mp4")
        out.write_bytes(b"x")
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=f"Page {jid}", filename_base=f"name-{jid}", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = jid
        job.state = state
        job.path = str(out) if state == states.DONE else ""
        thread = None
        if runner and state in states.RUNNING | {states.PAUSED, states.CANCELLING}:
            # a live (idle) runner thread of this session, as the
            # engine has for these states
            release = threading.Event()
            self.addCleanup(release.set)
            thread = threading.Thread(target=release.wait, daemon=True)
            thread.start()
        self.app.engine.register(job, thread)
        self.app.history.insert(jid, self.app.engine.history_row(job))
        self.app.history.update(jid, state)
        self.app.signals.job_event.emit(job)
        self.qt.processEvents()
        return job

    def enabled_buttons(self):
        return {n for n, b in self.window.buttons.items() if b.isEnabled()}

    @staticmethod
    def click(button):
        pos = QPointF(button.rect().center())
        for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            QApplication.sendEvent(button, QMouseEvent(
                kind, pos, button.mapToGlobal(button.rect().center()),
                Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))


class BottomRowTest(WindowCase):
    def test_all_buttons_are_always_visible_and_grey_without_selection(self):
        self.assertEqual(list(self.window.buttons), list(vm.ACTIONS))
        for b in self.window.buttons.values():
            self.assertTrue(b.isVisible())
        self.assertEqual(self.enabled_buttons(), set())
        self.job(1, states.DOWNLOADING)
        self.window.table.clearSelection()
        self.qt.processEvents()
        self.assertEqual(self.enabled_buttons(), set())

    def test_users_example_a_cancelled_row_enables_continue_redetect_remove(self):
        self.job(2, states.CANCELLED)
        self.window.select_job(2)
        self.qt.processEvents()
        # Move to queue... too (the rows are in no queue)
        self.assertEqual(self.enabled_buttons(),
                         {"continue", "redetect", "remove", "move_to_queue"})
        self.job(3, states.FAILED)
        self.window.select_job(3)
        self.qt.processEvents()
        self.assertEqual(self.enabled_buttons(),
                         {"continue", "redetect", "remove", "move_to_queue"})
        self.assertEqual(self.window.buttons["pause"].toolTip(),
                         "Only a running download can be paused.")

    def test_running_and_finished_rows(self):
        self.job(4, states.DOWNLOADING)
        self.window.select_job(4)
        self.assertEqual(self.enabled_buttons(), {"pause", "cancel", "move_to_queue"})
        self.job(5, states.DONE)
        self.window.select_job(5)
        self.assertEqual(self.enabled_buttons(), {"open_file", "open_folder", "remove"})
        self.job(6, states.PAUSED)
        self.window.select_job(6)
        self.assertEqual(self.enabled_buttons(), {"resume", "cancel", "move_to_queue"})

    def test_a_row_without_a_runner_never_offers_pause_resume_or_cancel(self):
        # the dead Resume of a paused row after a
        # restart; no runner of this session -> off, with the reason
        # (queued without a runner is "waiting in line": its Cancel
        # is on, tests/test_view_model.py RunnerTest)
        for jid, state in ((7, states.PAUSED), (8, states.DOWNLOADING)):
            self.job(jid, state, runner=False)
            self.window.select_job(jid)
            self.qt.processEvents()
            self.assertEqual(self.enabled_buttons() & {"pause", "resume", "cancel"}, set(),
                             state)
            for name in ("pause", "resume", "cancel"):
                self.assertFalse(self.window.perform(name, jid))
            if state == states.PAUSED:
                self.assertEqual(self.window.button("resume").toolTip(), vm.NO_RUNNER)

    def test_buttons_flip_only_for_the_selected_job(self):
        from PySide6.QtCore import QObject

        class Watch(QObject):
            changes = 0

            def eventFilter(self, obj, event):
                if event.type() == QEvent.EnabledChange:
                    Watch.changes += 1
                return False

        watch = Watch()
        for b in self.window.buttons.values():
            b.installEventFilter(watch)
        selected = self.job(9, states.DOWNLOADING)
        other = self.job(10, states.DOWNLOADING)
        self.window.select_job(9)
        self.qt.processEvents()
        Watch.changes = 0
        for n in range(30):                   # progress of both jobs
            selected.segments_done = other.segments_done = n
            self.app.signals.job_event.emit(selected)
            self.app.signals.job_event.emit(other)
            self.qt.processEvents()
        other.state = states.CANCELLED        # an UNSELECTED job changes state
        self.app.signals.job_event.emit(other)
        self.qt.processEvents()
        self.assertEqual(Watch.changes, 0)
        selected.state = states.CANCELLED     # the SELECTED job changes state
        self.app.signals.job_event.emit(selected)
        self.qt.processEvents()
        self.assertGreater(Watch.changes, 0)
        for b in self.window.buttons.values():
            b.removeEventFilter(watch)

    def test_the_one_list_uses_its_one_selection(self):
        self.job(7, states.DOWNLOADING)
        self.job(8, states.DONE)
        self.window.select_job(7)
        self.window.select_job(8)
        self.assertEqual(self.enabled_buttons(), {"open_file", "open_folder", "remove"})


class EveryEntryPointTest(WindowCase):
    """state x action x entry point: enabled -> the engine call happens,
    disabled -> nothing happens and the reason is shown."""

    def spies(self):
        patches = {name: mock.patch.object(self.app.engine, call, return_value=True)
                   for name, call in ENGINE_CALL.items()}
        patches.update({name: mock.patch.object(self.app.queues, call)
                        for name, call in QUEUE_CALL.items()})
        # Move to queue... asks which queue: the first one offered
        patches["pick"] = mock.patch.object(
            queue_panel, "QInputDialog", **{"getItem.side_effect": lambda *a, **k: (a[3][0], True)})
        patches["stop_redetect"] = mock.patch.object(self.app, "stop_redetect")
        patches["open"] = mock.patch.object(mw.reveal, "open_file")     # never the real desktop
        patches["reveal"] = mock.patch.object(mw.reveal, "show_in_folder")   # never the real desktop
        patches["question"] = mock.patch.object(QMessageBox, "question",
                                                return_value=QMessageBox.Yes)
        return patches

    def run_entry(self, entry, action, jid):
        if entry == "button":
            self.click(self.window.button(action))
        elif entry == "menu":
            for act in self.window.context_menu(jid).actions():
                if act.data() == action:
                    act.trigger()
        elif entry == "perform":
            self.window.perform(action, jid)
        self.qt.processEvents()

    def check(self, entry, state, action, jid):
        job = self.app.engine.job(jid)
        want = self.window.action_state(jid, action)
        patches = self.spies()
        started = {k: p.start() for k, p in patches.items()}
        try:
            self.window.select_job(jid)
            self.run_entry(entry, action, jid)
        finally:
            for p in patches.values():
                p.stop()
        calls = {k: m.call_count for k, m in started.items() if k not in ("question", "pick")}
        if action == "cancel" and state == states.NEEDS_LINK:
            target = "stop_redetect"
        elif action == "open_file":
            target = "open"
        elif action == "open_folder":
            target = "reveal"          # the file manager selects the file
        else:
            target = action
        if want.enabled:
            self.assertEqual(calls[target], 1, f"{entry}: {action} on {state} did not run")
        else:
            self.assertEqual(sum(calls.values()), 0,
                             f"{entry}: disabled {action} on {state} reached {calls}")
            self.assertEqual(job.state, state)
            if entry == "button":
                # a disabled button cannot be clicked; it says why on hover
                self.assertEqual(self.window.button(action).toolTip(), want.reason)
            elif entry == "menu":
                # a disabled menu item cannot be triggered; it says why
                item = next(a for a in self.window.context_menu(jid).actions()
                            if a.data() == action)
                self.assertFalse(item.isEnabled())
                self.assertIn(want.reason, item.text())
            else:
                self.assertIn(want.reason, self.window.status_label.text())

    def test_every_state_action_and_entry_point(self):
        jid = 100
        for state in states.ALL:
            for action in vm.ACTIONS:
                for entry in ("button", "menu", "perform"):
                    jid += 1
                    self.job(jid, state)
                    with self.subTest(state=state, action=action, entry=entry):
                        self.check(entry, state, action, jid)
                    self.app.engine.unregister(jid)

    def test_every_state_and_shortcut(self):
        jid = 900
        for state in states.ALL:
            for shortcut in ("pause", "remove", "open"):
                jid += 1
                self.job(jid, state)
                if shortcut == "pause":
                    action = "resume" if state == states.PAUSED else "pause"
                elif shortcut == "open":
                    action = "open_file" if state == states.DONE else "continue"
                else:
                    action = "remove"
                want = self.window.action_state(jid, action)
                patches = self.spies()
                started = {k: p.start() for k, p in patches.items()}
                try:
                    self.window.select_job(jid)
                    self.window.shortcut(shortcut).activated.emit()
                    self.qt.processEvents()
                finally:
                    for p in patches.values():
                        p.stop()
                with self.subTest(state=state, shortcut=shortcut):
                    calls = {k: m.call_count for k, m in started.items() if k not in ("question", "pick")}
                    target = ("stop_redetect" if action == "cancel" and state == states.NEEDS_LINK
                              else "open" if action == "open_file" else action)
                    if want.enabled:
                        self.assertEqual(calls[target], 1)
                    else:
                        self.assertEqual(sum(calls.values()), 0, calls)
                        self.assertIn(want.reason, self.window.status_label.text())
                self.app.engine.unregister(jid)

    def test_space_on_a_finished_row_does_nothing_and_says_why(self):
        self.job(950, states.DONE)
        self.window.select_job(950)
        with mock.patch.object(self.app.engine, "pause") as pause:
            self.window.shortcut("pause").activated.emit()
        pause.assert_not_called()
        self.assertIn("Only a running download can be paused.", self.window.status_label.text())

    def test_perform_checks_the_current_state_not_the_button(self):
        job = self.job(951, states.DOWNLOADING)
        self.window.select_job(951)
        self.assertTrue(self.window.button("pause").isEnabled())
        job.state = states.MERGING           # changed after the buttons were set
        with mock.patch.object(self.app.engine, "pause") as pause:
            self.assertFalse(self.window.perform("pause", 951))
        pause.assert_not_called()


ENGINE_ACTIONS = {"pause", "resume", "cancel", "request_cancel", "continue_job",
                  "rebind", "remove", "retry", "start_over", "begin_waiting",
                  "stop_waiting", "dismiss", "remove_history"}


def engine_action_calls(path: Path) -> list[str]:
    """Calls of an engine action method `<x>.engine.<name>(...)` or
    `engine.<name>(...)` outside MainWindow._run_action."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef) or func.name == "_run_action":
            continue
        for node in ast.walk(func):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr not in ENGINE_ACTIONS:
                continue
            owner = node.func.value
            name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", "")
            if name == "engine":
                out.append(f"{path.name}:{node.lineno} {func.name} -> {node.func.attr}")
    return sorted(set(out))


class OneGateStaticTest(unittest.TestCase):
    def test_no_ui_module_calls_an_engine_action_outside_perform(self):
        found = []
        for path in sorted((ROOT / "app" / "ui").glob("*.py")):
            found += engine_action_calls(path)
        self.assertEqual(found, [])

    def test_run_action_is_only_called_by_perform(self):
        tree = ast.parse((ROOT / "app" / "ui" / "main_window.py").read_text())
        callers = set()
        for func in ast.walk(tree):
            if isinstance(func, ast.FunctionDef):
                for node in ast.walk(func):
                    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == "_run_action"):
                        callers.add(func.name)
        self.assertEqual(callers, {"perform"})

    def test_the_check_finds_a_direct_call(self):
        tmp = Path(tempfile.mkdtemp(prefix="sg-gate-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        f = tmp / "bad.py"
        f.write_text("def click(self):\n    self._app.engine.pause(1)\n"
                     "def _run_action(self):\n    self._app.engine.pause(1)\n")
        self.assertEqual(engine_action_calls(f), ["bad.py:2 click -> pause"])


class EngineRefusesTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-refuse-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.engine, _ = make_engine(self, self.work)
        self.lines = []
        handler = logging.Handler()
        handler.emit = lambda r: self.lines.append(r.getMessage())
        logger = logging.getLogger("haulbay")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)

    def job(self, jid, state):
        job = App.__new__(App).create_job(
            stream_url="http://127.0.0.1:1/v.m3u8", capture=Capture(
                headers={"Referer": "https://page.test/x"}, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="", title="T",
            filename_base="T", out_dir=self.work, page_url="https://page.test/x",
            is_master=False)
        job.id = jid
        job.state = state
        return self.engine.register(job)

    def test_disallowed_actions_return_false_with_one_log_line(self):
        cases = [("pause", states.DONE), ("pause", states.MERGING),
                 ("resume", states.DOWNLOADING), ("cancel", states.DONE),
                 ("continue_job", states.DOWNLOADING), ("continue_job", states.DONE),
                 ("begin_waiting", states.DOWNLOADING), ("stop_waiting", states.FAILED)]
        for n, (method, state) in enumerate(cases, 1):
            with self.subTest(method=method, state=state):
                job = self.job(n, state)
                self.lines.clear()
                self.assertIs(getattr(self.engine, method)(n), False)
                self.assertEqual(job.state, state)
                refused = [x for x in self.lines if "refused" in x]
                self.assertEqual(len(refused), 1, self.lines)
                self.assertNotIn("example", refused[0])
        self.lines.clear()
        self.assertIs(self.engine.dismiss(999), False)
        self.assertEqual(len([x for x in self.lines if "refused" in x]), 1)


class OldLayoutTest(WindowCase):
    def test_a_saved_layout_with_the_dropped_buttons_column_loads(self):
        path = Path(self.work) / "s.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        data["column_widths"] = {"jobs": [230, 190, 120, 100, 80, 70, 280, 110, 130],
                                 "history": [230, 120, 280, 110, 80, 130, 190]}
        data["column_order"] = {"jobs": [0, 8, 1, 2, 3, 4, 5, 6, 7],
                                "history": [0, 6, 1, 2, 3, 4, 5]}
        path.write_text(json.dumps(data))
        app = App()
        self.addCleanup(app.history.close)
        server = ExtensionServer(app, path=Path(self.work) / "t.sock")
        window = mw.MainWindow(app, server)
        self.addCleanup(window.deleteLater)
        header = window.table.horizontalHeader()
        n = len(window.jobs_model.COLUMNS)      # the Queue column made it 10
        self.assertEqual(header.count(), n)
        self.assertEqual([header.logicalIndex(i) for i in range(n)], list(range(n)))


if __name__ == "__main__":
    unittest.main()
