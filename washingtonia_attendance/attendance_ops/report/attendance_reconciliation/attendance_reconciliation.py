"""R-1: punches received vs check-ins created vs held, per terminal, for one day.

This is the number a payroll-grade installation watches. It is ``digest.build``
with the site scope applied; there is no second attendance table behind it.
"""

from washingtonia_attendance.attendance_ops import reporting


def execute(filters=None):
	result = reporting.reconciliation(filters or {})
	return result["columns"], result["data"], None, None, result["summary"]
