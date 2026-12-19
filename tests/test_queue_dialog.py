"""The queue's settings
window, the real class offscreen. Each value has a checkbox: ticked, the
queue's own value; not ticked, the main setting (shown greyed). The
schedule works only with "Schedule on"; start and stop each have a
checkbox with a date and a time; Repeat and Remember; When finished."""

import os
import sys
import unittest
from datetime import datetime, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QDateTime  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.core.queues import MAIN, Queue  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.ui.queue_dialog import QueueDialog  # noqa: E402

LATER = datetime.now().replace(second=0, microsecond=0) + timedelta(days=3)


def qdt(at: datetime) -> QDateTime:
    return QDateTime.fromString(at.strftime("%Y-%m-%dT%H:%M"), "yyyy-MM-ddTHH:mm")


class QueueDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def dialog(self, **kw):
        settings = cfg.Settings(max_running=3, concurrency=4)
        d = QueueDialog(Queue(2, "Night", **kw), settings, cfg.CONCURRENCY_CHOICES)
        self.addCleanup(d.deleteLater)
        return d

    def test_unticked_values_show_the_main_settings_greyed(self):
        d = self.dialog()
        self.assertFalse(d.running_check.isChecked())
        self.assertFalse(d.running_spin.isEnabled())
        self.assertEqual(d.running_spin.value(), 3)
        self.assertFalse(d.connections_combo.isEnabled())
        self.assertEqual(d.connections_combo.currentText(), "4")
        d.accept()
        q = d.result_queue()
        self.assertEqual((q.max_running, q.connections), (None, None))

    def test_ticked_values_are_the_queues_own(self):
        d = self.dialog(max_running=5, connections=8)
        self.assertTrue(d.running_check.isChecked())
        self.assertEqual(d.running_spin.value(), 5)
        d.running_spin.setValue(6)
        d.connections_check.setChecked(False)
        d.accept()
        q = d.result_queue()
        self.assertEqual((q.max_running, q.connections), (6, None))

    def test_retries_follow_the_main_setting_unless_ticked(self):
        # "Retries before giving up" like the other two
        d = self.dialog()
        self.assertFalse(d.retries_check.isChecked())
        self.assertFalse(d.retries_spin.isEnabled())
        self.assertEqual(d.retries_spin.value(), 3)
        d.accept()
        self.assertIsNone(d.result_queue().retries)
        d = self.dialog(retries=0)
        self.assertTrue(d.retries_check.isChecked())
        self.assertEqual(d.retries_spin.value(), 0, "0 is the queue's own value")
        d.accept()
        self.assertEqual(d.result_queue().retries, 0)

    def test_the_speed_limits_follow_the_main_setting_unless_ticked(self):
        # the queue's own limits apply only to this queue
        d = self.dialog()
        for check, spin in ((d.limit_all_check, d.limit_all_spin),
                            (d.limit_each_check, d.limit_each_spin)):
            self.assertFalse(check.isChecked())
            self.assertFalse(spin.isEnabled())
        d.limit_each_check.setChecked(True)
        d.limit_each_spin.setValue(512)
        d.accept()
        q = d.result_queue()
        self.assertEqual((q.limit_all, q.limit_each), (None, 512))
        d = self.dialog(limit_all=2048)
        self.assertTrue(d.limit_all_check.isChecked())
        self.assertEqual(d.limit_all_spin.value(), 2048)

    def test_convert_to_mp4_follows_the_main_setting_unless_ticked(self):
        # the queue's own value applies only to this queue
        d = self.dialog()
        self.assertFalse(d.convert_check.isChecked())
        self.assertFalse(d.convert_box.isEnabled())
        d.accept()
        self.assertIsNone(d.result_queue().convert_mp4)
        d = self.dialog(convert_mp4=True)
        self.assertTrue(d.convert_check.isChecked())
        self.assertTrue(d.convert_box.isChecked())
        d.convert_box.setChecked(False)
        d.accept()
        self.assertIs(d.result_queue().convert_mp4, False)

    def test_a_schedule_with_start_stop_repeat_remember_and_after(self):
        d = self.dialog()
        self.assertFalse(d.start_edit.isEnabled())       # Schedule on not ticked
        d.schedule_check.setChecked(True)
        d.start_check.setChecked(True)
        d.start_edit.setDateTime(qdt(LATER))
        d.stop_check.setChecked(True)
        d.stop_edit.setDateTime(qdt(LATER + timedelta(hours=4)))
        d.remember_check.setChecked(True)
        d.after_combo.setCurrentIndex(d.after_combo.findData("quit"))
        d.accept()
        self.assertEqual(d.result(), QDialog.Accepted)
        q = d.result_queue()
        self.assertEqual((q.enabled, q.start_at, q.stop_at, q.repeat, q.remember, q.after),
                         (True, LATER.strftime("%Y-%m-%dT%H:%M"),
                          (LATER + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M"),
                          False, True, "quit"))

    def test_schedule_on_needs_a_start_or_a_stop(self):
        d = self.dialog()
        d.schedule_check.setChecked(True)
        d.accept()
        self.assertNotEqual(d.result(), QDialog.Accepted)
        self.assertIn("start time, a stop time or both", d.problem_label.text())

    def test_a_one_time_start_in_the_past_is_refused_a_repeating_one_is_not(self):
        d = self.dialog()
        d.schedule_check.setChecked(True)
        d.start_check.setChecked(True)
        d.start_edit.setDateTime(qdt(datetime.now() - timedelta(hours=1)))
        d.accept()
        self.assertNotEqual(d.result(), QDialog.Accepted)
        self.assertIn("has passed", d.problem_label.text())
        d.repeat_check.setChecked(True)
        d.accept()
        self.assertEqual(d.result(), QDialog.Accepted)

    def test_an_unchanged_start_that_already_fired_does_not_block_ok(self):
        # renaming a queue whose one-time start fired, stop ahead
        past = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        d = self.dialog(start_at=past, stop_at=LATER.strftime("%Y-%m-%dT%H:%M"), enabled=True)
        d.name_edit.setText("Night owl")
        d.accept()
        self.assertEqual(d.result(), QDialog.Accepted)

    def test_a_one_time_stop_before_its_start_is_refused(self):
        d = self.dialog()
        d.schedule_check.setChecked(True)
        d.start_check.setChecked(True)
        d.start_edit.setDateTime(qdt(LATER))
        d.stop_check.setChecked(True)
        d.stop_edit.setDateTime(qdt(LATER - timedelta(hours=1)))
        d.accept()
        self.assertNotEqual(d.result(), QDialog.Accepted)
        self.assertIn("stop time must come after the start", d.problem_label.text())

    def test_a_switched_off_schedule_keeps_its_times(self):
        d = self.dialog(start_at=LATER.strftime("%Y-%m-%dT%H:%M"), enabled=True)
        self.assertTrue(d.start_check.isChecked())
        d.schedule_check.setChecked(False)
        d.accept()
        q = d.result_queue()
        self.assertEqual((q.enabled, q.start_at), (False, LATER.strftime("%Y-%m-%dT%H:%M")))

    def test_choosing_shut_down_asks_the_system_and_shows_the_answer(self):
        # Q6 (ARCHITECTURE section 6, step 1): asked at once, answer in plain words
        asked = []

        def can():
            asked.append(1)
            return False, "The system does not allow it: it would ask for a password."
        d = QueueDialog(Queue(2, "Night"), cfg.Settings(), cfg.CONCURRENCY_CHOICES,
                        can_power_off=can)
        self.addCleanup(d.deleteLater)
        self.assertEqual((asked, d.after_note.text()), ([], ""))
        d.after_combo.setCurrentIndex(d.after_combo.findData("shutdown"))
        self.assertEqual(len(asked), 1)
        self.assertIn("ask for a password", d.after_note.text())
        d.after_combo.setCurrentIndex(d.after_combo.findData("notify"))
        self.assertEqual(d.after_note.text(), "")

    def test_a_queue_saved_as_shut_down_shows_the_answer_on_open(self):
        d = QueueDialog(Queue(2, "Night", after="shutdown"), cfg.Settings(),
                        cfg.CONCURRENCY_CHOICES,
                        can_power_off=lambda: (True, "This computer lets Haulbay shut it down."))
        self.addCleanup(d.deleteLater)
        self.assertIn("lets Haulbay", d.after_note.text())

    def test_the_main_queue_keeps_its_name(self):
        settings = cfg.Settings()
        d = QueueDialog(Queue(MAIN, "Main queue"), settings, cfg.CONCURRENCY_CHOICES)
        self.addCleanup(d.deleteLater)
        self.assertFalse(d.name_edit.isEnabled())
        d2 = self.dialog()
        d2.name_edit.setText("  ")
        d2.accept()
        self.assertEqual(d2.result_queue().name, "Night")     # an empty name keeps the old one


if __name__ == "__main__":
    unittest.main()
