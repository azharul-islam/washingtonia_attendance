"""R-5: the daily work queue — held, unparsed, clock suspect, missing consent.

Consent rows appear only when the consent gate is on; with the gate off an
employee with no consent is not blocking anything, and listing everyone would
turn the queue into noise.
"""

from washingtonia_attendance.attendance_ops import reporting


def execute(filters=None):
	result = reporting.exceptions(filters or {})
	return result["columns"], result["data"], None, None, result["summary"]
