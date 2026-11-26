import unittest
from datetime import datetime, timedelta

from washingtonia_attendance.attendance_ops.report_math import uptime

START = datetime(2026, 11, 20, 0, 0, 0)
END = datetime(2026, 11, 27, 0, 0, 0)


class TestUptime(unittest.TestCase):
	def test_open_interval_is_clipped_at_the_window_end(self):
		covered, healthy, transitions = uptime(
			[(datetime(2026, 11, 26, 0, 0, 0), None, "Healthy")], START, END
		)
		self.assertEqual(covered, 86400.0)
		self.assertEqual(healthy, 86400.0)
		self.assertEqual(transitions, 1)

	def test_interval_starting_before_the_window_is_counted_from_the_start(self):
		covered, healthy, transitions = uptime(
			[(datetime(2026, 11, 1, 0, 0, 0), datetime(2026, 11, 21, 0, 0, 0), "Healthy")],
			START,
			END,
		)
		self.assertEqual(covered, 86400.0)
		self.assertEqual(healthy, 86400.0)
		self.assertEqual(transitions, 0)

	def test_interval_after_the_window_is_ignored(self):
		covered, healthy, transitions = uptime(
			[(datetime(2026, 11, 28, 0, 0, 0), None, "Healthy")], START, END
		)
		self.assertEqual((covered, healthy, transitions), (0.0, 0.0, 0))

	def test_warning_time_is_not_healthy(self):
		covered, healthy, _ = uptime(
			[
				(datetime(2026, 11, 25, 0, 0, 0), datetime(2026, 11, 25, 12, 0, 0), "Healthy"),
				(datetime(2026, 11, 25, 12, 0, 0), datetime(2026, 11, 26, 0, 0, 0), "Warning"),
			],
			START,
			END,
		)
		self.assertEqual(covered, 86400.0)
		self.assertEqual(healthy, 43200.0)

	def test_zero_length_interval_is_zero(self):
		when = datetime(2026, 11, 25, 0, 0, 0)
		self.assertEqual(uptime([(when, when, "Healthy")], START, END)[:2], (0.0, 0.0))
