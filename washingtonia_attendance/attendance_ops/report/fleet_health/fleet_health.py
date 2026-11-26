"""R-3: fleet health, uptime and transitions over a window.

Uptime is computed from ``Terminal Health Log`` intervals clipped to the window,
and ``Covered (h)`` is shown next to it: a unit whose history starts mid-window
has a smaller denominator, and saying so is more honest than reporting 100%.
"""

from washingtonia_attendance.attendance_ops import reporting


def execute(filters=None):
	result = reporting.fleet_health(filters or {})
	return result["columns"], result["data"], None, None, result["summary"]
