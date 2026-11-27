"""Find the shift an employee was rostered on for a punch.

HRMS owns this: a ``Shift Assignment`` covers a date range and points at a
``Shift Type``; the type's own begin/end grace decides how far outside the
rostered time a punch still counts. When HR has assigned nothing, the employee's
default shift is used, and when there is neither the answer is "no shift" —
which is a setup gap worth showing, not a reason to guess.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import frappe
from frappe.utils import getdate

from .shifts import NONE, Window, classify, window


def _as_time(value) -> time:
	"""MariaDB returns a TIME column as ``timedelta`` through raw SQL."""
	if isinstance(value, timedelta):
		seconds = int(value.total_seconds()) % (24 * 3600)
		return time(seconds // 3600, (seconds % 3600) // 60, seconds % 60)
	if isinstance(value, time):
		return value
	if isinstance(value, str):
		hours, minutes, seconds = (int(part) for part in value.split(":")[:3])
		return time(hours, minutes, seconds)
	raise TypeError(f"not a time: {value!r}")


def _shift_type(name: str | None) -> dict | None:
	if not name:
		return None
	return frappe.db.get_value(
		"Shift Type",
		name,
		[
			"start_time",
			"end_time",
			"begin_check_in_before_shift_start_time",
			"allow_check_out_after_shift_end_time",
		],
		as_dict=True,
	)


def _window(day: date, shift_type: dict, name: str) -> Window:
	return window(
		day,
		_as_time(shift_type.start_time),
		_as_time(shift_type.end_time),
		shift_type.begin_check_in_before_shift_start_time,
		shift_type.allow_check_out_after_shift_end_time,
		name,
	)


def for_employee(employee: str, when: datetime, cache: dict | None = None) -> dict:
	"""The shift label for one punch.

	``cache`` is per-request so a dashboard of 200 punches does not repeat the
	same two queries for every row.
	"""
	day = getdate(when)
	key = (employee, day)
	if cache is not None and key in cache:
		return cache[key]

	assignment = frappe.db.sql(
		"""select sa.shift_type
		   from `tabShift Assignment` sa
		   where sa.employee = %s and sa.docstatus = 1 and sa.status = 'Active'
		     and sa.start_date <= %s and (sa.end_date is null or sa.end_date >= %s)
		   order by sa.start_date desc
		   limit 1""",
		(employee, day, day),
		as_dict=True,
	)
	name = assignment[0].shift_type if assignment else None
	if not name and frappe.db.has_column("Employee", "default_shift"):
		name = frappe.db.get_value("Employee", employee, "default_shift")

	shift_type = _shift_type(name)
	result = {
		"status": classify(when, _window(day, shift_type, name) if shift_type else None),
		"shift": name or "",
		"start": str(_as_time(shift_type.start_time))[:5] if shift_type else "",
		"end": str(_as_time(shift_type.end_time))[:5] if shift_type else "",
	}
	if cache is not None:
		cache[key] = result
	return result
