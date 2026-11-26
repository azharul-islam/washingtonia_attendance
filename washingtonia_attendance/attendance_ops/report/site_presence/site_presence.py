"""R-6: assumed presence per site.

Not a dashboard page and not a presence table. It is the same query the API
serves, shown as a report so it can be exported and so each number travels with
the window and the rule that produced it.
"""

from washingtonia_attendance.attendance_ops import reporting


def execute(filters=None):
	result = reporting.site_presence(filters or {})
	return result["columns"], result["data"], result.get("message"), None, result["summary"]
