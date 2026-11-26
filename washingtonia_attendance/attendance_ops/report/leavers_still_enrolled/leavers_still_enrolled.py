"""R-7: leavers whose PIN is still mapped.

``api.leavers`` needs ``Terminal User``, which this firmware cannot report a
roster for. This report does not depend on that: an employee who has left and
still has ``attendance_device_id`` is a credential that should be retired, and
the terminal columns are filled only where a roster was actually observed.
"""

from washingtonia_attendance.attendance_ops import reporting


def execute(filters=None):
	result = reporting.leavers(filters or {})
	return result["columns"], result["data"], None, None, result["summary"]
