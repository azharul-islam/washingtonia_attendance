"""Shift-window arithmetic: the part that can be tested without a bench."""

import unittest
from datetime import date, datetime, time

from washingtonia_attendance.attendance_ops import shifts


DAY = date(2026, 11, 27)


class TestShiftWindow(unittest.TestCase):
	def test_a_day_shift_covers_its_own_day(self):
		win = shifts.window(DAY, time(8, 0), time(17, 0), shift="Day")
		self.assertEqual(win.start, datetime(2026, 11, 27, 8, 0))
		self.assertEqual(win.end, datetime(2026, 11, 27, 17, 0))
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 9, 0), win), shifts.ON)
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 18, 0), win), shifts.OFF)

	def test_grace_minutes_widen_the_window(self):
		win = shifts.window(DAY, time(8, 0), time(17, 0), before_minutes=60, after_minutes=30)
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 7, 15), win), shifts.ON)
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 17, 20), win), shifts.ON)
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 6, 59), win), shifts.OFF)

	def test_an_overnight_shift_ends_the_next_day(self):
		win = shifts.window(DAY, time(22, 0), time(6, 0), shift="Night")
		self.assertEqual(win.end, datetime(2026, 11, 28, 6, 0))
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 23, 30), win), shifts.ON)
		self.assertEqual(shifts.classify(datetime(2026, 11, 28, 2, 0), win), shifts.ON)
		self.assertEqual(shifts.classify(datetime(2026, 11, 28, 7, 0), win), shifts.OFF)

	def test_no_assigned_shift_is_its_own_answer(self):
		self.assertEqual(shifts.classify(datetime(2026, 11, 27, 9, 0), None), shifts.NONE)


if __name__ == "__main__":
	unittest.main()
