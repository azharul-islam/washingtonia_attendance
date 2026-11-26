"""Read-only report builds for the Desk reports.

Each function returns ``columns``, ``data`` and ``summary``. The report wrapper
turns that into the tuple a Script Report returns, so the SQL-ish logic lives in
one testable place and the report folder stays three thin files.

Site scoping is the same mechanism as the API: a Frappe User Permission on
Attendance Site bounds every row. Nothing here writes, and nothing here is a
second source of truth — the reconciliation report *is* ``digest.build`` and the
health report *is* the transition ledger.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, get_datetime, getdate, now_datetime, nowdate

from . import api, digest, presence
from .report_math import uptime

LEAVER_STATUSES = ("Left", "Inactive", "Suspended")
HEALTHY = "Healthy"
OFFLINE = "Offline"


def _sites(site: str | None) -> list[str] | None:
	permitted = api._permitted_sites()
	if site:
		if permitted and site not in permitted:
			frappe.throw(_("Not permitted for this site"), frappe.PermissionError)
		return [site]
	return permitted


def _terminals(site: str | None = None, terminal: str | None = None) -> list[str]:
	"""Terminals in scope. Empty means "nothing to show", not "everything"."""
	if terminal:
		api._assert_terminals_permitted([terminal])
		if site and frappe.db.get_value("Attendance Terminal", terminal, "site") != site:
			return []
		return [terminal]
	sites = _sites(site)
	if sites:
		return frappe.get_all(
			"Attendance Terminal", filters={"site": ("in", sites)}, pluck="name", limit=0
		)
	permitted = api._permitted_terminals()
	if permitted is not None:
		return permitted
	return frappe.get_all("Attendance Terminal", pluck="name", limit=0)


def _date_range(filters: dict, default_days: int = 7) -> tuple:
	from_date = getdate(filters.get("from_date") or add_days(nowdate(), -default_days))
	to_date = getdate(filters.get("to_date") or nowdate())
	if from_date > to_date:
		frappe.throw(_("From Date cannot be after To Date"))
	return from_date, to_date


# ---------------------------------------------------------------------------
# R-1 Punch reconciliation
# ---------------------------------------------------------------------------


def reconciliation(filters: dict) -> dict:
	day = str(getdate(filters.get("day") or nowdate()))
	result = digest.build(day, sites=_sites(filters.get("site")))
	terminal = filters.get("terminal")
	rows = [row for row in result["terminals"] if not terminal or row["terminal"] == terminal]

	columns = [
		{"label": _("Terminal"), "fieldtype": "Link", "options": "Attendance Terminal", "fieldname": "terminal", "width": 150},
		{"label": _("Name"), "fieldtype": "Data", "fieldname": "label", "width": 160},
		{"label": _("Site"), "fieldtype": "Link", "options": "Attendance Site", "fieldname": "site", "width": 120},
		{"label": _("Disabled"), "fieldtype": "Check", "fieldname": "disabled", "width": 80},
		{"label": _("Punches"), "fieldtype": "Int", "fieldname": "punches", "width": 80},
		{"label": _("Applied"), "fieldtype": "Int", "fieldname": "applied", "width": 80},
		{"label": _("Held"), "fieldtype": "Int", "fieldname": "held", "width": 70},
		{"label": _("Unparsed"), "fieldtype": "Int", "fieldname": "unparsed", "width": 80},
		{"label": _("Check-ins"), "fieldtype": "Int", "fieldname": "checkins", "width": 90},
		{"label": _("Delta"), "fieldtype": "Int", "fieldname": "delta", "width": 70},
		{"label": _("OK"), "fieldtype": "Check", "fieldname": "ok", "width": 50},
	]
	totals = {key: sum(row[key] for row in rows) for key in ("punches", "applied", "held", "unparsed", "checkins")}
	summary = [
		{"label": _("Punches"), "value": totals["punches"], "datatype": "Int"},
		{"label": _("Applied"), "value": totals["applied"], "datatype": "Int", "indicator": "Green"},
		{"label": _("Check-ins"), "value": totals["checkins"], "datatype": "Int", "indicator": "Green"},
		{
			"label": _("Held"),
			"value": totals["held"],
			"datatype": "Int",
			"indicator": "Red" if totals["held"] else "Green",
		},
		{
			"label": _("Unparsed"),
			"value": totals["unparsed"],
			"datatype": "Int",
			"indicator": "Red" if totals["unparsed"] else "Green",
		},
	]
	return {"columns": columns, "data": rows, "summary": summary}


# ---------------------------------------------------------------------------
# R-3 Fleet health and uptime
# ---------------------------------------------------------------------------


def fleet_health(filters: dict) -> dict:
	from_date, to_date = _date_range(filters)
	window_start = get_datetime(f"{from_date} 00:00:00")
	window_end = min(get_datetime(f"{to_date} 23:59:59"), now_datetime())
	sites = _sites(filters.get("site"))

	terminal_filters = {"site": ("in", sites)} if sites else None
	terminals = frappe.get_all(
		"Attendance Terminal",
		filters=terminal_filters,
		fields=[
			"name", "terminal_name", "site", "disabled", "health_status", "health_since",
			"health_note", "last_contact", "drift_seconds", "held_events", "pending_commands",
		],
		order_by="site asc, unit asc",
		limit=0,
	)
	serials = [row.name for row in terminals]
	logs = (
		frappe.get_all(
			"Terminal Health Log",
			filters={"terminal": ("in", serials), "from_time": ("<=", window_end)},
			fields=["terminal", "from_time", "to_time", "status"],
			limit=0,
		)
		if serials
		else []
	)

	by_terminal: dict[str, list] = {}
	for log in logs:
		by_terminal.setdefault(log.terminal, []).append(log)

	data = []
	for terminal in terminals:
		covered, healthy, transitions = uptime(
			[
				(log.from_time, log.to_time, log.status)
				for log in by_terminal.get(terminal.name, [])
			],
			window_start,
			window_end,
		)
		data.append(
			{
				"terminal": terminal.name,
				"terminal_name": terminal.terminal_name,
				"site": terminal.site,
				"status": terminal.health_status,
				"last_contact": terminal.last_contact,
				"drift_seconds": terminal.drift_seconds,
				"pending_commands": terminal.pending_commands,
				"held_events": terminal.held_events,
				"uptime_pct": round(100.0 * healthy / covered, 1) if covered else None,
				"covered_hours": round(covered / 3600.0, 1),
				"transitions": transitions,
				"down_since": terminal.health_since if terminal.health_status == OFFLINE else None,
				"note": terminal.health_note,
			}
		)

	columns = [
		{"label": _("Terminal"), "fieldtype": "Link", "options": "Attendance Terminal", "fieldname": "terminal", "width": 150},
		{"label": _("Name"), "fieldtype": "Data", "fieldname": "terminal_name", "width": 160},
		{"label": _("Site"), "fieldtype": "Link", "options": "Attendance Site", "fieldname": "site", "width": 120},
		{"label": _("Status"), "fieldtype": "Data", "fieldname": "status", "width": 90},
		{"label": _("Last Contact"), "fieldtype": "Datetime", "fieldname": "last_contact", "width": 150},
		{"label": _("Drift (s)"), "fieldtype": "Int", "fieldname": "drift_seconds", "width": 80},
		{"label": _("Pending"), "fieldtype": "Int", "fieldname": "pending_commands", "width": 80},
		{"label": _("Held"), "fieldtype": "Int", "fieldname": "held_events", "width": 70},
		{"label": _("Uptime %"), "fieldtype": "Float", "fieldname": "uptime_pct", "precision": 1, "width": 90},
		{"label": _("Covered (h)"), "fieldtype": "Float", "fieldname": "covered_hours", "precision": 1, "width": 90},
		{"label": _("Transitions"), "fieldtype": "Int", "fieldname": "transitions", "width": 90},
		{"label": _("Down Since"), "fieldtype": "Datetime", "fieldname": "down_since", "width": 150},
		{"label": _("Note"), "fieldtype": "Data", "fieldname": "note", "width": 240},
	]
	summary = [
		{
			"label": _("Healthy"),
			"value": sum(1 for row in data if row["status"] == HEALTHY),
			"datatype": "Int",
			"indicator": "Green",
		},
		{
			"label": _("Warning"),
			"value": sum(1 for row in data if row["status"] == "Warning"),
			"datatype": "Int",
			"indicator": "Orange",
		},
		{
			"label": _("Offline"),
			"value": sum(1 for row in data if row["status"] == OFFLINE),
			"datatype": "Int",
			"indicator": "Red",
		},
	]
	return {"columns": columns, "data": data, "summary": summary}


# ---------------------------------------------------------------------------
# R-6 Assumed presence (the honest "who is on site now")
# ---------------------------------------------------------------------------


def site_presence(filters: dict) -> dict:
	"""Per-site counts of who punched recently and who is assumed in.

	Two numbers, both labelled as assumptions: "punched recently" (any check-in
	in the window) and "assumed on site" (an odd number of punches under the
	alternating rule). A site with no terminals and no punches does not exist; a
	site with a terminal and no punches does, because silence is the signal.
	"""
	site = filters.get("site") or None
	_sites(site)  # permission check; the query applies the same permission list
	window_hours = max(1, int(filters.get("window_hours") or 12))
	state = presence.site_presence(
		site=site, window_hours=window_hours, permitted=api._permitted_sites()
	)

	data = []
	for bucket in sorted(state["sites"], key=lambda row: row["site"] or ""):
		last_punch = max(
			(row["last_punch"] for row in bucket["employees"] if row["last_punch"]),
			default=None,
		)
		data.append(
			{
				"site": bucket["site"],
				"punched_recently": bucket["punched_recently"],
				"assumed_on_site": bucket["assumed_on_site"],
				"last_punch": last_punch,
				"terminals": len(bucket["terminals"]),
				"offline": sum(1 for row in bucket["terminals"] if row["health"] == OFFLINE),
			}
		)

	columns = [
		{"label": _("Site"), "fieldtype": "Link", "options": "Attendance Site", "fieldname": "site", "width": 160},
		{"label": _("Punched Recently"), "fieldtype": "Int", "fieldname": "punched_recently", "width": 130},
		{"label": _("Assumed On Site"), "fieldtype": "Int", "fieldname": "assumed_on_site", "width": 130},
		{"label": _("Last Punch"), "fieldtype": "Datetime", "fieldname": "last_punch", "width": 150},
		{"label": _("Terminals"), "fieldtype": "Int", "fieldname": "terminals", "width": 90},
		{"label": _("Offline"), "fieldtype": "Int", "fieldname": "offline", "width": 80},
	]
	summary = [
		{
			"label": _("Punched Recently"),
			"value": sum(row["punched_recently"] for row in data),
			"datatype": "Int",
		},
		{
			"label": _("Assumed On Site"),
			"value": sum(row["assumed_on_site"] for row in data),
			"datatype": "Int",
			"indicator": "Green",
		},
		{
			"label": _("Offline Terminals"),
			"value": sum(row["offline"] for row in data),
			"datatype": "Int",
			"indicator": "Red",
		},
	]
	message = _(
		"Window: last {0} h, as of {1}. “Assumed on site” uses the alternating "
		"punch rule, not a shift state; a split day counts at each site."
	).format(window_hours, state["as_of"])
	return {"columns": columns, "data": data, "summary": summary, "message": message}


# ---------------------------------------------------------------------------
# R-5 Gateway exceptions (the daily work queue)
# ---------------------------------------------------------------------------

EXCEPTION_COLUMNS = [
	{"label": _("Type"), "fieldtype": "Data", "fieldname": "type", "width": 130},
	{"label": _("When"), "fieldtype": "Datetime", "fieldname": "when", "width": 150},
	{"label": _("Site"), "fieldtype": "Link", "options": "Attendance Site", "fieldname": "site", "width": 120},
	{"label": _("Terminal"), "fieldtype": "Link", "options": "Attendance Terminal", "fieldname": "terminal", "width": 150},
	{"label": _("PIN"), "fieldtype": "Data", "fieldname": "pin", "width": 70},
	{"label": _("Employee"), "fieldtype": "Link", "options": "Employee", "fieldname": "employee", "width": 120},
	{"label": _("Detail"), "fieldtype": "Data", "fieldname": "detail", "width": 320},
	{"label": _("Reference"), "fieldtype": "Data", "fieldname": "reference", "width": 160},
]


def exceptions(filters: dict) -> dict:
	from_date, to_date = _date_range(filters)
	start = f"{from_date} 00:00:00"
	end = f"{to_date} 23:59:59"
	serials = _terminals(filters.get("site"), filters.get("terminal"))
	if not serials:
		return {"columns": EXCEPTION_COLUMNS, "data": [], "summary": []}

	employees = {
		str(row.attendance_device_id): row
		for row in frappe.get_all(
			"Employee",
			filters={"attendance_device_id": ("is", "set")},
			fields=["name", "employee_name", "attendance_device_id"],
			limit=0,
		)
	}

	data: list[dict] = []
	events = frappe.get_all(
		"Attendance Event",
		filters={
			"terminal": ("in", serials),
			"status": ("in", ["held", "unparsed"]),
			"received_at": ("between", [start, end]),
		},
		fields=["name", "terminal", "site", "kind", "pin", "received_at", "reason", "status"],
		order_by="received_at desc",
		limit=500,
	)
	for event in events:
		employee = employees.get(str(event.pin or ""))
		held = event.status == "held"
		data.append(
			{
				"type": (f"Held {event.kind}" if event.kind else "Held") if held else "Unparsed",
				"when": event.received_at,
				"site": event.site,
				"terminal": event.terminal,
				"pin": event.pin,
				"employee": employee.name if employee else None,
				"detail": event.reason or ("waiting for a mapping or retry" if held else "not understood"),
				"reference": event.name,
			}
		)

	suspects = frappe.get_all(
		"Employee Checkin",
		filters={
			"device_id": ("in", serials),
			"custom_clock_suspect": 1,
			"time": ("between", [start, end]),
		},
		fields=["name", "employee", "time", "custom_attendance_site", "device_id"],
		order_by="time desc",
		limit=500,
	)
	for checkin in suspects:
		data.append(
			{
				"type": "Clock suspect",
				"when": checkin.time,
				"site": checkin.custom_attendance_site,
				"terminal": checkin.device_id,
				"pin": frappe.db.get_value("Employee", checkin.employee, "attendance_device_id"),
				"employee": checkin.employee,
				"detail": "device clock and server clock disagree",
				"reference": checkin.name,
			}
		)

	if frappe.db.get_single_value("Attendance Settings", "require_biometric_consent"):
		for row in api.consent_missing():
			data.append(
				{
					"type": "No consent",
					"when": None,
					"site": None,
					"terminal": None,
					"pin": row.attendance_device_id,
					"employee": row.name,
					"detail": "active employee with a PIN and no active biometric consent",
					"reference": row.name,
				}
			)

	data.sort(key=lambda row: (row["when"] is not None, row["when"]), reverse=True)
	summary = [
		{"label": _("Held"), "value": sum(1 for r in data if r["type"].startswith("Held")), "datatype": "Int", "indicator": "Red"},
		{"label": _("Unparsed"), "value": sum(1 for r in data if r["type"] == "Unparsed"), "datatype": "Int", "indicator": "Red"},
		{"label": _("Clock suspect"), "value": sum(1 for r in data if r["type"] == "Clock suspect"), "datatype": "Int", "indicator": "Orange"},
		{"label": _("No consent"), "value": sum(1 for r in data if r["type"] == "No consent"), "datatype": "Int", "indicator": "Orange"},
	]
	return {"columns": EXCEPTION_COLUMNS, "data": data, "summary": summary}


# ---------------------------------------------------------------------------
# R-7 Leavers still credentialed
# ---------------------------------------------------------------------------


def leavers(filters: dict) -> dict:
	employees = frappe.get_all(
		"Employee",
		filters={
			"status": ("in", list(LEAVER_STATUSES)),
			"attendance_device_id": ("is", "set"),
		},
		fields=["name", "employee_name", "status", "attendance_device_id"],
		order_by="employee_name asc",
		limit=0,
	)
	pins = [str(row.attendance_device_id) for row in employees]
	pin_employee = {str(row.attendance_device_id): row.name for row in employees}

	observed = (
		frappe.get_all(
			"Terminal User",
			filters={"pin": ("in", pins)},
			fields=["employee", "terminal", "pin", "observed_on"],
			limit=0,
		)
		if pins
		else []
	)
	permitted = api._permitted_terminals()
	if permitted is not None:
		allowed = set(permitted)
		observed = [row for row in observed if row.terminal in allowed]
	terminal_sites = {
		row.name: row.site
		for row in frappe.get_all("Attendance Terminal", fields=["name", "site"], limit=0)
	}

	by_employee: dict[str, list] = {}
	for row in observed:
		employee = row.employee or pin_employee.get(str(row.pin))
		if employee:
			by_employee.setdefault(employee, []).append(row)

	data = []
	for employee in employees:
		seen = by_employee.get(employee.name, [])
		data.append(
			{
				"employee": employee.name,
				"employee_name": employee.employee_name,
				"status": employee.status,
				"pin": employee.attendance_device_id,
				"terminals": ", ".join(sorted({row.terminal for row in seen})),
				"sites": ", ".join(sorted({terminal_sites.get(row.terminal) or "" for row in seen} - {""})),
				"last_observed": max((row.observed_on for row in seen), default=None),
				"detail": (
					f"listed on {len(seen)} terminal(s)"
					if seen
					else "PIN still mapped; no terminal roster observed"
				),
			}
		)

	columns = [
		{"label": _("Employee"), "fieldtype": "Link", "options": "Employee", "fieldname": "employee", "width": 120},
		{"label": _("Name"), "fieldtype": "Data", "fieldname": "employee_name", "width": 180},
		{"label": _("Status"), "fieldtype": "Data", "fieldname": "status", "width": 100},
		{"label": _("PIN"), "fieldtype": "Data", "fieldname": "pin", "width": 70},
		{"label": _("Terminals"), "fieldtype": "Data", "fieldname": "terminals", "width": 220},
		{"label": _("Sites"), "fieldtype": "Data", "fieldname": "sites", "width": 150},
		{"label": _("Last Observed"), "fieldtype": "Datetime", "fieldname": "last_observed", "width": 150},
		{"label": _("Detail"), "fieldtype": "Data", "fieldname": "detail", "width": 280},
	]
	summary = [
		{"label": _("Leavers with a PIN"), "value": len(data), "datatype": "Int", "indicator": "Red" if data else "Green"},
		{"label": _("Observed on a terminal"), "value": sum(1 for row in data if row["terminals"]), "datatype": "Int", "indicator": "Orange"},
	]
	return {"columns": columns, "data": data, "summary": summary}
