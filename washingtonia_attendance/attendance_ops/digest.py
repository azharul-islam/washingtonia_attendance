"""The number a payroll-grade system needs every day: zero unexplained punches.

This is deliberately a report, not a table. It reads the append-only event log
and HRMS check-ins for one site-day and shows, per terminal, what arrived, what
became a check-in, and what is waiting for a human. Three grouped queries, not
four counts per terminal; everything a dashboard needs is derivable from the
same two sources.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_days, getdate, nowdate


def build(day: str | None = None, sites: list[str] | None = None) -> dict:
	day = str(getdate(day or nowdate()))
	start = f"{day} 00:00:00"
	end = f"{day} 23:59:59"

	terminal_filters = {"site": ("in", sites)} if sites else None
	terminals = frappe.get_all(
		"Attendance Terminal",
		filters=terminal_filters,
		fields=["name", "terminal_name", "site", "disabled"],
		order_by="site asc, unit asc",
	)
	serials = [row.name for row in terminals]
	if not serials:
		return {"day": day, "terminals": [], "ok": True, "totals": _zero_totals()}

	placeholders = ", ".join(["%s"] * len(serials))

	# "What arrived" is received_at; the punch's own time is effective_time. A
	# backlog uploaded today for yesterday is a today arrival, not yesterday's.
	events = frappe.db.sql(  # noqa: WA001, WA004 - grouped read; placeholders only
		f"""select terminal,
		           sum(kind = 'punch') as punches,
		           sum(kind = 'punch' and status = 'applied') as applied,
		           sum(kind = 'punch' and status = 'held') as held,
		           sum(status = 'unparsed') as unparsed
		    from `tabAttendance Event`
		    where received_at between %s and %s and terminal in ({placeholders})
		    group by terminal""",
		tuple([start, end, *serials]),
		as_dict=True,
	)
	checkins = frappe.db.sql(  # noqa: WA001, WA004 - grouped read; placeholders only
		f"""select device_id, count(*) as checkins
		    from `tabEmployee Checkin`
		    where time between %s and %s and device_id in ({placeholders})
		    group by device_id""",
		tuple([start, end, *serials]),
		as_dict=True,
	)
	event_map = {row.terminal: row for row in events}
	checkin_map = {row.device_id: row.checkins for row in checkins}

	rows = []
	for terminal in terminals:
		event = event_map.get(terminal.name)
		applied = int(getattr(event, "applied", 0) or 0)
		held = int(getattr(event, "held", 0) or 0)
		unparsed = int(getattr(event, "unparsed", 0) or 0)
		count = int(checkin_map.get(terminal.name, 0) or 0)
		rows.append(
			{
				"terminal": terminal.name,
				"label": terminal.terminal_name or terminal.name,
				"site": terminal.site,
				"disabled": bool(terminal.disabled),
				"punches": int(getattr(event, "punches", 0) or 0),
				"applied": applied,
				"held": held,
				"unparsed": unparsed,
				"checkins": count,
				# Positive: applied events that were already recorded (a replay).
				# Negative: a check-in whose punch arrived on an earlier day.
				"delta": applied - count,
				"ok": held == 0 and unparsed == 0,
			}
		)

	return {
		"day": day,
		"terminals": rows,
		"ok": all(row["ok"] for row in rows),
		"totals": {key: sum(row[key] for row in rows) for key in _zero_totals()},
	}


def _zero_totals() -> dict:
	return {"punches": 0, "applied": 0, "held": 0, "unparsed": 0, "checkins": 0}


def daily() -> None:
	"""Scheduled: one notice if yesterday left anything for a human."""
	day = add_days(nowdate(), -1)
	data = build(day)
	problems = [row for row in data["terminals"] if not row["ok"] or (row["punches"] and not row["checkins"])]
	if not problems:
		return

	from . import health

	lines = [
		f"{row['label']} ({row['site']}): {row['punches']} punch(es), "
		f"{row['checkins']} check-in(s), {row['held']} held, {row['unparsed']} unparsed"
		for row in problems
	]
	message = f"Attendance reconciliation {day}: " + "; ".join(lines)
	for user in health._recipients():
		frappe.get_doc(  # noqa: WA003 - a system notice
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"document_type": "Attendance Terminal",
				"document_name": problems[0]["terminal"],
				"subject": message,
				"email_content": message,
			}
		).insert(ignore_permissions=True)
