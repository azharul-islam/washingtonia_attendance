"""Assumed presence, computed from check-ins.

There is no presence table: the question "who is on site now" is a query over
the check-in log, and the honest answer depends on the window. An odd number of
punches since the window start means "assumed in" under the alternating rule; a
missed punch flips it, which is why the window is always returned with the
counts and the label is "assumed", not "on site".

The site snapshot lives on the check-in, so moving a terminal does not rewrite
history. A split day (an employee who punched at two sites in the window) counts
at each site — the segment is the unit, not the person.
"""

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, now, now_datetime


def site_presence(site: str | None = None, window_hours: int = 12, permitted=None) -> dict:
	"""Per-site presence buckets. ``permitted`` is a site allowlist or None.

	Callers own the permission decision; this function only applies the filter,
	so the API and the report share exactly one query.
	"""
	window_hours = max(1, int(window_hours or 12))
	start = add_to_date(now_datetime(), hours=-window_hours)
	args: list = [start]
	clause = ""
	if site:
		clause = "and c.custom_attendance_site = %s"
		args.append(site)
	elif permitted:
		clause = "and c.custom_attendance_site in (" + ", ".join(["%s"] * len(permitted)) + ")"
		args.extend(permitted)

	rows = frappe.db.sql(  # noqa: WA001, WA004 - grouped read; only the static clause is interpolated
		f"""select c.custom_attendance_site as site, c.employee,
		           e.employee_name, count(*) as punches, max(c.time) as last_punch
		    from `tabEmployee Checkin` c
		    left join `tabEmployee` e on e.name = c.employee
		    where c.time >= %s
		      and c.custom_attendance_site is not null {clause}
		    group by c.custom_attendance_site, c.employee, e.employee_name
		    order by c.custom_attendance_site, e.employee_name
		    limit 5000""",
		tuple(args),
		as_dict=True,
	)

	sites: dict[str, dict] = {}
	for row in rows:
		bucket = sites.setdefault(
			row.site,
			{"site": row.site, "assumed_on_site": 0, "punched_recently": 0, "employees": [], "terminals": []},
		)
		inside = bool(row.punches % 2)
		bucket["assumed_on_site"] += int(inside)
		bucket["punched_recently"] += 1
		bucket["employees"].append(
			{
				"employee": row.employee,
				"employee_name": row.employee_name,
				"pos": "in" if inside else "out",
				"punches": row.punches,
				"last_punch": row.last_punch,
			}
		)

	# A site with a terminal and no punches must still appear: silence is the
	# thing an operator needs to see. The terminal filter follows the same scope
	# as the punches — a `site` argument narrows it, a User Permission bounds it.
	if site:
		terminal_filters = {"site": site}
	elif permitted:
		terminal_filters = {"site": ("in", permitted)}
	else:
		terminal_filters = None
	for terminal in frappe.get_all(
		"Attendance Terminal",
		filters=terminal_filters,
		fields=["name", "terminal_name", "site", "health_status", "last_contact"],
	):
		bucket = sites.setdefault(
			terminal.site,
			{"site": terminal.site, "assumed_on_site": 0, "punched_recently": 0, "employees": [], "terminals": []},
		)
		bucket["terminals"].append(
			{
				"terminal": terminal.name,
				"label": terminal.terminal_name or terminal.name,
				"health": terminal.health_status,
				"last_contact": terminal.last_contact,
			}
		)

	return {"as_of": now(), "window_hours": window_hours, "sites": list(sites.values())}
