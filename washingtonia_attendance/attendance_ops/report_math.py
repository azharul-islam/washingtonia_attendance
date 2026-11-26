"""Pure arithmetic for the reports.

No Frappe import, so the numbers that are easy to get subtly wrong — interval
clipping, an open interval, a window that starts after the terminal did — are
covered by the stdlib test suite rather than by eyeballing a report.
"""

from __future__ import annotations


def uptime(intervals, window_start, window_end) -> tuple[float, float, int]:
	"""Clip health intervals to a window.

	``intervals`` is ``(from_time, to_time, status)``; ``to_time=None`` is an
	open interval (the terminal is still in that state) and is clipped at
	``window_end``. Returns ``(covered_seconds, healthy_seconds, transitions)``.

	A transition is counted when the interval *begins* inside the window, so the
	number matches "how many times the light changed this week".
	"""
	covered = healthy = 0.0
	transitions = 0
	for start, end, status in intervals:
		if start >= window_end:
			continue
		clipped_start = max(start, window_start)
		clipped_end = min(end or window_end, window_end)
		seconds = max(0.0, (clipped_end - clipped_start).total_seconds())
		covered += seconds
		if status == "Healthy":
			healthy += seconds
		if start >= window_start:
			transitions += 1
	return covered, healthy, transitions
