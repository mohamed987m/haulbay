"""The pure view model (app/ui/view_model.py). Every action x
state with a visible reason when disabled; the status line derived from the
rows with notices that expire; the connection indicators
where a live connection always wins over the add-on file (also
with the real sample); sizes; right-to-left names; the legacy note never on
a finished row; store/links.can_continue."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import states  # noqa: E402
from app.ui import view_model as vm  # noqa: E402
from app.ui.connection_text import connection_text  # noqa: E402
from fixtures.fake_firefox import FakeFirefox  # noqa: E402

ALL = states.ALL

# (state) -> the actions that must be enabled for a live job with a link
# a running row is cancelled before Remove;
# a stopped row offers Continue, Re-detect and Remove; "Start over" lives in
# the Continue dialog only (actions_matrix.py is the full matrix)
ENABLED = {
    "queued": {"pause", "cancel", "move_to_queue"},
    "preparing": {"pause", "cancel", "move_to_queue"},
    "downloading": {"pause", "cancel", "move_to_queue"},
    "paused": {"resume", "cancel", "move_to_queue"},
    "merging": {"move_to_queue"},     # a save is never cancelled
    "needs_link": {"cancel", "move_to_queue"},
    "cancelling": set(),
    "cancelled": {"continue", "redetect", "remove", "move_to_queue"},
    "failed": {"continue", "redetect", "remove", "move_to_queue"},
    "done": {"open_file", "open_folder", "remove"},
}
# the rows above are in no queue, so
# Remove from queue is off; Move to queue is on except while stopping or saved


def facts(state, **kw):
    base = dict(job_id=1, state=state, name="My clip", page_title="Page",
                live=True, has_link=True, file_exists=True, connected=True,
                # a runner of this session works on the live states
                runner_alive=state in vm.states.RUNNING | {"paused", "cancelling"})
    base.update(kw)
    return vm.RowFacts(**base)


class ActionsTest(unittest.TestCase):
    def test_every_action_in_every_state(self):
        self.assertEqual(set(ENABLED), set(ALL))
        for state in ALL:
            acts = vm.actions_for(facts(state))
            self.assertEqual([a.name for a in acts], list(vm.ACTIONS))
            for a in acts:
                with self.subTest(state=state, action=a.name):
                    self.assertEqual(a.enabled, a.name in ENABLED[state])
                    # a disabled action always says why, in one plain line
                    self.assertTrue(a.reason.strip())
                    self.assertNotIn("\n", a.reason)
                    self.assertNotIn("_", a.reason)

    def test_merging_cannot_be_paused(self):
        self.assertEqual(vm.action(facts("merging"), "pause").reason,
                         "Merging cannot be paused.")

    def test_a_save_in_progress_cannot_be_cancelled(self):
        # stopping a save can destroy the downloaded file
        a = vm.action(facts("merging"), "cancel")
        self.assertFalse(a.enabled)
        self.assertEqual(a.reason, "Saving the file; it cannot be stopped now.")

    def test_a_refused_continue_says_still_stopping(self):
        a = vm.action(facts("cancelled", stopping=True), "continue")
        self.assertFalse(a.enabled)
        self.assertEqual(a.reason, "Still stopping, try again in a moment.")
        self.assertEqual(vm.status_sentence(facts("cancelled", stopping=True)),
                         "Still stopping, try again in a moment.")

    def test_a_converting_row_says_so_and_greys_out_convert(self):
        # Windows production test 3: Convert to MP4 pressed 3 times in 10 s
        f = facts("done", path="/v/clip.webm", converting=True)
        self.assertEqual(vm.status_sentence(f), "Converting to MP4...")
        a = vm.action(f, "convert")
        self.assertFalse(a.enabled)
        self.assertEqual(a.reason, "It is being converted already.")
        self.assertTrue(vm.action(facts("done", path="/v/clip.webm"), "convert").enabled)

    def test_legacy_rows_only_for_failed_or_cancelled_without_a_link(self):
        old = facts("cancelled", live=False, has_link=False)
        self.assertTrue(vm.is_legacy(old))
        self.assertFalse(vm.action(old, "continue").enabled)
        self.assertIn("older version", vm.action(old, "continue").reason)
        for state in ("done", "paused", "needs_link", "downloading"):
            self.assertFalse(vm.is_legacy(facts(state, live=False, has_link=False)), state)
        self.assertFalse(vm.is_legacy(facts("cancelled", live=False, has_link=True)))

    def test_redetect_is_offered_without_the_live_connection(self):
        # the row then waits ("needs link") and asks once connected
        self.assertTrue(vm.action(facts("failed", connected=False), "redetect").enabled)

    def test_a_missing_file_disables_open(self):
        a = vm.action(facts("done", file_exists=False), "open_file")
        self.assertEqual((a.enabled, a.reason), (False, "The file was moved or deleted."))

    def test_bottom_row_order_and_labels(self):
        # the bottom row's labels and order
        self.assertEqual([vm.LABELS[a] for a in vm.ACTIONS],
                         ["Pause", "Resume", "Start now", "Cancel", "Continue",
                          "Re-detect in browser", "Open file", "Show in folder",
                          "Convert to MP4",
                          "Move to queue...", "Remove from queue", "Remove"])

    def test_remove_from_queue_only_for_a_queue_member(self):
        self.assertFalse(vm.action(facts("cancelled"), "remove_from_queue").enabled)
        self.assertTrue(vm.action(facts("cancelled", queue="Main queue", queue_id=1),
                                  "remove_from_queue").enabled)


class SentenceTest(unittest.TestCase):
    def test_plain_sentences(self):
        self.assertTrue(vm.status_sentence(facts("queued")).startswith("Queued"))
        self.assertNotIn("waiting", vm.status_sentence(facts("queued")).lower())
        self.assertEqual(vm.status_sentence(facts("merging")), "Saving the file...")
        s = vm.status_sentence(facts("downloading", segments_done=37, segments_total=120,
                                     speed=2_100_000, eta=60))
        self.assertIn("37 of 120 parts", s)
        self.assertIn("left", s)

    def test_needs_link_shows_its_reason(self):
        f = facts("needs_link", reason="no_link", error="Open the video page in Firefox")
        self.assertEqual(vm.status_sentence(f), "Open the video page in Firefox")
        f = facts("needs_link", reason="link_expired", error="Link expired", waiting_left=95)
        self.assertEqual(vm.status_sentence(f), vm.NEEDS_LINK_TEXT + " (1:35 left)")

    def test_every_saved_video_that_is_not_an_mp4_is_marked(self):
        # a video saved with Convert to MP4 off gets the mark too
        self.assertEqual(vm.status_sentence(facts("done", path="/x/a.ts", size=2048)),
                         "Saved - 2.0 KiB (Not converted)")
        self.assertIn("(Not converted)", vm.status_sentence(facts("done", path="/x/a.mkv")))
        for path in ("/x/a.mp4", "/x/a.m4a", "/x/a.zip"):
            self.assertNotIn("Not converted", vm.status_sentence(facts("done", path=path)))
        failed = facts("done", path="/x/a.ts", note="Not converted: ffmpeg was not found")
        self.assertEqual(vm.status_sentence(failed).count("Not converted"), 1)

    def test_failed_shows_the_reason_not_a_tooltip(self):
        f = facts("failed", error="The site refused the old link.\nmore")
        self.assertEqual(vm.status_sentence(f), "The site refused the old link.")


class StatusLineTest(unittest.TestCase):
    def test_derived_from_the_rows(self):
        rows = [facts("downloading"), facts("needs_link"), facts("done")]
        text = vm.status_text(rows, [], 0.0)
        self.assertIn("1 download needs a fresh link", text)
        self.assertIn("3 downloads - 1 running", text)

    def test_no_waiting_text_without_a_waiting_row(self):
        text = vm.status_text([facts("downloading")], [], 0.0)
        self.assertNotIn("fresh link", text)
        self.assertNotIn("waiting", text.lower())

    def test_several_notices_stay_visible_newest_first(self):
        # two downloads at once never hide each other's message
        now = [100.0]
        notes = vm.Notices(clock=lambda: now[0])
        for text in ("first started", "second started", "third started", "fourth started"):
            notes.add(text)
        text = vm.status_text([], notes.live(), now[0])
        self.assertTrue(text.startswith("fourth started | third started | second started"), text)
        self.assertNotIn("first started", text)

    def test_a_running_queue_has_its_part(self):
        text = vm.status_text([facts("downloading")], [], 0.0,
                              [vm.queue_part("Main queue", 2, 1)])
        self.assertIn("Main queue: 2 running, 1 waiting", text)

    def test_notices_expire_with_the_injected_clock(self):
        now = [100.0]
        notes = vm.Notices(clock=lambda: now[0])
        notes.add("The extension did not answer")
        self.assertIn("did not answer", vm.status_text([], notes.live(), now[0]))
        now[0] += vm.NOTICE_SECONDS - 0.1
        self.assertIn("did not answer", vm.status_text([], notes.live(), now[0]))
        now[0] += 0.2
        self.assertEqual(notes.live(), [])
        self.assertNotIn("did not answer", vm.status_text([], notes.live(), now[0]))

    def test_empty(self):
        self.assertEqual(vm.status_text([], [], 0.0), "No downloads yet.")


class ConnectionTest(unittest.TestCase):
    FILES = ("enabled", "installed_inactive", "user_disabled", "app_disabled",
             "not found", "unknown")

    def test_live_wins_over_every_file_fact(self):
        for addon in self.FILES:
            for running in (True, False, None):
                with self.subTest(addon=addon, running=running):
                    c = connection_text({"connected": True, "version": "0.3.1"},
                                           {"firefox_running": running, "addon": addon})
                    # it said Firefox while the Chrome add-on was the
                    # one connected; the hello does not say which browser
                    self.assertEqual(c.extension, "Extension: browser add-on 0.3.1 connected")
                    self.assertEqual(c.browser, "Browser: open")
                    self.assertTrue(c.extension_ok)
                    self.assertEqual(c.explain, "")

    def test_files_only_explain_a_missing_connection(self):
        c = connection_text({"connected": False}, {"firefox_running": True,
                                                      "addon": "installed_inactive"})
        self.assertEqual(c.extension, "Extension: installed, not running")
        c = connection_text({"connected": False}, {"firefox_running": True,
                                                      "addon": "not found"})
        self.assertEqual(c.extension, "Extension: not found in the Firefox profile")
        c = connection_text({"connected": False}, {"firefox_running": False,
                                                      "addon": "enabled"})
        self.assertEqual(c.browser, "Browser: Firefox is not open")
        self.assertEqual(c.app, "App: running")


class RealSampleTest(unittest.TestCase):
    """The add-on state with the fixture of the real profile entry."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-vm-ff-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def files(self, *states_):
        fx = FakeFirefox(self.root)
        prof = fx.profile("abcd1234.default")
        for s in states_:
            fx.addon(prof, s)
        fx.running()
        return fx.browser_info().facts()

    def test_signed_entry_inactive_plus_live_is_connected(self):
        files = self.files("installed_inactive")
        self.assertEqual(files["addon"], "installed_inactive")
        c = connection_text({"connected": True, "version": "0.3.1"}, files)
        self.assertTrue(c.extension_ok)
        self.assertIn("0.3.1 connected", c.extension)

    def test_temporary_without_entry_plus_live_is_connected(self):
        files = self.files("temporary")
        self.assertEqual(files["addon"], "not found")
        c = connection_text({"connected": True, "version": "0.3.1"}, files)
        self.assertIn("0.3.1 connected", c.extension)

    def test_no_connection_and_signed_inactive_is_installed_not_running(self):
        c = connection_text({"connected": False}, self.files("installed_inactive"))
        self.assertEqual(c.extension, "Extension: installed, not running")
        self.assertFalse(c.extension_ok)


class RunnerTest(unittest.TestCase):
    def test_pause_resume_and_cancel_need_a_runner_of_this_session(self):
        # a row without a runner never shows a
        # usable Resume (or Pause / Cancel)
        for state in sorted((vm.states.RUNNING | {"paused"}) - {"queued"}):
            acts = {a.name: a for a in vm.actions_for(facts(state, runner_alive=False))}
            for name in (vm.PAUSE, vm.RESUME, vm.CANCEL):
                self.assertFalse(acts[name].enabled, (state, name))
        # queued without a runner is "waiting in line":
        # Cancel takes it out of line, Start now runs it, Pause is off
        acts = {a.name: a for a in vm.actions_for(facts("queued", runner_alive=False))}
        self.assertEqual([acts[n].enabled for n in (vm.PAUSE, vm.START_NOW, vm.CANCEL)],
                         [False, True, True])
        self.assertEqual(vm.action(facts("paused", runner_alive=False), vm.RESUME).reason,
                         vm.NO_RUNNER)
        self.assertTrue(vm.action(facts("paused"), vm.RESUME).enabled)
        # added paused by "Add to queue", no runner yet:
        # Resume starts it, Cancel takes it out of line
        added = facts("paused", runner_alive=False, reason="added_paused")
        self.assertTrue(vm.action(added, vm.RESUME).enabled)
        self.assertTrue(vm.action(added, vm.CANCEL).enabled)
        self.assertFalse(vm.action(facts("paused", runner_alive=False, reason="added_paused",
                                         live=False), vm.RESUME).enabled)
        # a needs-link row: Cancel stops THIS session's wait only
        self.assertTrue(vm.action(facts("needs_link"), vm.CANCEL).enabled)
        self.assertFalse(vm.action(facts("needs_link", live=False), vm.CANCEL).enabled)


class SizeAndNameTest(unittest.TestCase):
    def test_size_text(self):
        from app.util import human_size

        # the app's one size format (binary units, as everywhere else)
        # "~" marks an estimated total
        self.assertEqual(vm.size_text(facts("downloading", size_estimate=1_288_490_189)),
                         "~1.2 GiB")
        self.assertEqual(vm.size_text(facts("done", size=96_000_000, size_estimate=1)),
                         human_size(96_000_000))
        self.assertEqual(vm.size_text(facts("downloading", size_estimate=None)), "unknown")

    def test_names_are_rtl_aware_and_carry_the_page_title(self):
        arabic = "رحلة إلى البحر - الجزء الأول"
        name, rtl, tip = vm.display_name(facts("done", name=arabic, page_title="Page title"))
        self.assertEqual((name, rtl, tip), (arabic, True, "Page title"))
        self.assertFalse(vm.display_name(facts("done", name="Clip 1"))[1])
        self.assertTrue(vm.first_strong_rtl("12 " + arabic))

    def test_progress(self):
        self.assertEqual(vm.progress(facts("downloading", segments_done=1, segments_total=4)), 25)
        self.assertEqual(vm.progress(facts("done")), 100)


class CanContinueTest(unittest.TestCase):
    def test_link_file_and_state(self):
        from app.store.links import LinkStore

        root = Path(tempfile.mkdtemp(prefix="sg-links-"))
        self.addCleanup(shutil.rmtree, root, True)
        store = LinkStore(root)
        (root / "5.json").write_text("{}")
        self.assertTrue(store.can_continue(5, "failed"))
        self.assertTrue(store.can_continue(5, "cancelled"))
        self.assertFalse(store.can_continue(5, "done"))
        self.assertFalse(store.can_continue(6, "failed"))


if __name__ == "__main__":
    unittest.main()
