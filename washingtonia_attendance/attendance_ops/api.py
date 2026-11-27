"""Desk endpoints. Small, explicit, and every write goes through one service."""

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, now_datetime, nowdate

from . import digest, identity, presence, provisioning, reconcile, shift_lookup, wire

OPERATOR_ROLES = {"System Manager", "HR Manager"}


def _guard() -> None:
	if not OPERATOR_ROLES.intersection(frappe.get_roles()):
		frappe.throw("Not permitted", frappe.PermissionError)


def _terminals(value) -> list[str]:
	if not value:
		return []
	if isinstance(value, str):
		value = frappe.parse_json(value)
	names = [str(v) for v in value]
	_assert_terminals_permitted(names)
	return names


def _permitted_sites() -> list[str] | None:
	"""Sites this user may see, from Frappe User Permissions. None means all.

	The native mechanism: a site supervisor gets a User Permission on Attendance
	Site, and every gateway read surface is filtered by it. HRMS reports are not
	scoped (they have no site dimension); this only bounds the gateway surfaces.
	"""
	perms = frappe.defaults.get_user_permissions(frappe.session.user)
	rows = perms.get("Attendance Site") or []
	sites = sorted({row.get("doc") for row in rows if row.get("doc")})
	return sites or None


def _assert_terminals_permitted(terminals: list[str]) -> None:
	permitted = _permitted_sites()
	if not permitted or not terminals:
		return
	outside = frappe.get_all(
		"Attendance Terminal",
		filters={"name": ("in", terminals), "site": ("not in", permitted)},
		pluck="name",
	)
	if outside:
		frappe.throw(f"Not permitted for terminal(s): {', '.join(outside)}", frappe.PermissionError)


def _permitted_terminals() -> list[str] | None:
	permitted = _permitted_sites()
	if not permitted:
		return None
	return frappe.get_all(
		"Attendance Terminal", filters={"site": ("in", permitted)}, pluck="name", limit=1000
	)


def _terminal_rows(permitted: list[str] | None) -> list[dict]:
	"""Every terminal in scope, with what a device card needs."""
	filters = {"site": ("in", permitted)} if permitted else {}
	return frappe.get_all(
		"Attendance Terminal",
		filters=filters,
		fields=[
			"name",
			"terminal_name",
			"site",
			"unit",
			"health_status",
			"health_note",
			"last_contact",
			"drift_seconds",
			"held_events",
			"pending_commands",
		],
		order_by="site asc, unit asc",
		limit=200,
	)


@frappe.whitelist()
def page_context() -> dict:
	_guard()
	permitted = _permitted_sites()
	return {
		"terminals": _terminal_rows(permitted),
		"default_company": frappe.defaults.get_user_default("Company")
		or frappe.db.get_single_value("Global Defaults", "default_company"),
		"next_pin": provisioning.next_free_pin(),
	}


@frappe.whitelist()
def dashboard(site: str | None = None, terminal: str | None = None, hours=12, search: str | None = None) -> dict:
	"""Recent punches, with their site and shift, for the landing view.

	One query and one call: the page's first question is "who punched just now",
	and it must not require understanding the event log to answer.
	"""
	_guard()
	hours = min(max(int(hours or 12), 1), 24 * 14)
	permitted = _permitted_sites()
	if site and permitted and site not in permitted:
		frappe.throw("Not permitted for this site", frappe.PermissionError)
	if terminal:
		_assert_terminals_permitted([terminal])

	clauses = ["c.time >= %(start)s"]
	values: dict = {"start": add_to_date(now_datetime(), hours=-hours), "limit": 300}
	if site:
		clauses.append("c.custom_attendance_site = %(site)s")
		values["site"] = site
	elif permitted:
		clauses.append("c.custom_attendance_site in %(sites)s")
		values["sites"] = tuple(permitted)
	if terminal:
		clauses.append("c.device_id = %(terminal)s")
		values["terminal"] = terminal
	if search:
		clauses.append("(e.employee_name like %(q)s or c.employee like %(q)s)")
		values["q"] = f"%{search}%"

	rows = frappe.db.sql(  # noqa: WA001, WA004 - only static clauses are interpolated
		f"""select c.name, c.employee, e.employee_name, c.time,
		           c.custom_attendance_site as site, c.device_id,
		           c.biometric_method, c.custom_clock_suspect, c.log_type
		    from `tabEmployee Checkin` c
		    left join `tabEmployee` e on e.name = c.employee
		    where {" and ".join(clauses)}
		    order by c.time desc, c.name desc
		    limit %(limit)s""",
		values,
		as_dict=True,
	)
	labels = {
		row.name: row.terminal_name or row.name
		for row in frappe.get_all("Attendance Terminal", fields=["name", "terminal_name"], limit=0)
	}
	cache: dict = {}
	for row in rows:
		row["terminal"] = labels.get(row.device_id, row.device_id or "")
		row["shift"] = shift_lookup.for_employee(row.employee, row.time, cache)

	return {
		"punches": rows,
		"sites": frappe.get_all(
			"Attendance Site",
			filters={"name": ("in", permitted)} if permitted else None,
			pluck="name",
			order_by="name",
			limit=200,
		),
		"terminals": _terminal_rows(permitted),
		"window_hours": hours,
		"generated_at": str(now_datetime()),
	}


@frappe.whitelist()
def preview_rows(text: str, terminals=None) -> dict:
	_guard()
	return provisioning.preview(provisioning.parse_rows(text), _terminals(terminals))


@frappe.whitelist()
def provision(text: str, terminals=None, company: str | None = None) -> dict:
	_guard()
	rows = provisioning.parse_rows(text)
	if not rows:
		frappe.throw("Paste at least one person.")
	return provisioning.apply(rows, _terminals(terminals), company)


@frappe.whitelist()
def roster(terminals=None) -> dict:
	_guard()
	return provisioning.roster(_terminals(terminals))


@frappe.whitelist()
def reconcile_now(terminal: str | None = None, dry_run: int = 0) -> dict:
	_guard()
	return reconcile.run(terminal or None, dry_run=bool(int(dry_run)))


@frappe.whitelist()
def push_templates(terminal: str, force: int = 0, pin: str | None = None) -> dict:
	"""Queue stored templates for one terminal.

	``force`` re-asserts a template whose line was acked. It is not the normal
	path: a claim is trusted for ``template_reassert_days`` and then re-pushed
	automatically. A PIN with no profile is deferred; its ack triggers the next
	convergence, which sends the templates without a second press.
	"""
	_guard()
	_assert_terminals_permitted([terminal])
	return reconcile.push_templates(terminal, reassert=bool(int(force)), pin=pin or None)


@frappe.whitelist()
def pull_template(terminal: str, pin: str, modality: int = 1) -> dict:
	"""Ask a terminal to upload one stored template (1 finger, 8 palm, 9 face).

	The reply arrives asynchronously on the querydata channel and is stored as
	an Employee Biometric Template. Push it to other units with
	``push_templates`` / ``push_missing``.
	"""
	_guard()
	_assert_terminals_permitted([terminal])
	return reconcile.pull_template(terminal, pin, modality)


@frappe.whitelist()
def reprovision(terminal: str) -> dict:
	"""Re-create the roster on a wiped terminal. Profiles first, templates after.

	A wipe leaves no server-side trace, so the ordinary diff is fooled by its own
	acked history. This deactivates the stale roster, clears the cursors, requests
	one full resync and queues every desired non-reserved user again.
	"""
	_guard()
	_assert_terminals_permitted([terminal])
	return reconcile.reprovision(terminal)


@frappe.whitelist()
def map_pin(pin: str, employee: str) -> dict:
	_guard()
	return identity.map_pin(pin, employee)


@frappe.whitelist()
def replay_pin(pin: str) -> dict:
	_guard()
	from .project import replay_pin as _replay

	return {"replayed": _replay(pin)}


@frappe.whitelist()
def retire_pin(terminal: str, pin: str, reason: str) -> dict:
	_guard()
	return reconcile.retire_pin(terminal, pin, reason)


@frappe.whitelist()
def push_missing(terminal: str) -> dict:
	_guard()
	_assert_terminals_permitted([terminal])
	return reconcile.push_templates(terminal)


@frappe.whitelist()
def terminal_action(terminal: str, action: str) -> dict:
	_guard()
	_assert_terminals_permitted([terminal])
	plans = {
		"set_clock": (wire.Op.SET_CLOCK, wire.set_clock()),
		"info": (wire.Op.INFO, wire.info()),
		"check": (wire.Op.CHECK, wire.check()),
		"reboot": (wire.Op.REBOOT, wire.reboot()),
		"unlock": (wire.Op.UNLOCK, wire.unlock_door()),
	}
	if action not in plans:
		frappe.throw(f"Unknown action {action}")
	op, plan = plans[action]
	batch = reconcile.queue_lines(terminal, op, plan.lines, skipped=plan.skipped)
	return {"batch": batch, "lines": len(plan.lines)}


@frappe.whitelist()
def reconcile_report(day: str | None = None) -> dict:
	"""Punches received vs check-ins created vs held, per terminal, for one day.

	This is the daily number a payroll-grade installation watches. It is a read
	over the event log and HRMS, not a second attendance table.
	"""
	_guard()
	return digest.build(day, sites=_permitted_sites())


@frappe.whitelist()
def site_presence(site: str | None = None, window_hours: int = 12) -> dict:
	"""Who has punched recently, per site, and the assumed IN/OUT state.

	Until shifts are assigned and ``punch_state_policy = Record``, the honest
	label is "punched within the window", not "on site". ``assumed_on_site``
	uses the alternating rule (an odd number of punches since the window start);
	a missed punch flips it, which is why both counts are returned and the window
	is explicit.

	The site snapshot is on the check-in, so moving a terminal does not rewrite
	history.
	"""
	_guard()
	if not frappe.db.has_column("Employee Checkin", "custom_attendance_site"):
		frappe.throw("The attendance-site field is missing; run bench migrate.")

	permitted = _permitted_sites()
	if site and permitted and site not in permitted:
		frappe.throw("Not permitted for this site", frappe.PermissionError)

	return presence.site_presence(site=site, window_hours=window_hours, permitted=permitted)


@frappe.whitelist()
def fleet_history(terminal: str | None = None, days: int = 7) -> list[dict]:
	"""Health transitions for the fleet (or one terminal) over a window.

	Enough for an uptime tile, a "down since" line, and an MTBF figure without a
	second monitoring system.
	"""
	_guard()
	if terminal:
		_assert_terminals_permitted([terminal])
	filters = {"from_time": (">=", frappe.utils.add_days(frappe.utils.now_datetime(), -max(1, int(days))))}
	if terminal:
		filters["terminal"] = terminal
	else:
		permitted = _permitted_terminals()
		if permitted is not None:
			filters["terminal"] = ("in", permitted)
	return frappe.get_all(
		"Terminal Health Log",
		filters=filters,
		fields=["terminal", "from_time", "to_time", "status", "drift_seconds", "note"],
		order_by="from_time desc",
		limit=5000,
	)


@frappe.whitelist()
def leavers() -> list[dict]:
	"""Departed or suspended employees still enrolled on a terminal."""
	_guard()
	rows = frappe.get_all(
		"Terminal User",
		filters={"active": 1, "employee": ("is", "set")},
		fields=["employee", "terminal", "pin", "device_name"],
		limit=5000,
	)
	permitted = _permitted_terminals()
	if permitted is not None:
		allowed = set(permitted)
		rows = [row for row in rows if row.terminal in allowed]
	if not rows:
		return []
	statuses = {
		row.name: row.status
		for row in frappe.get_all(
			"Employee",
			filters={"name": ("in", list({r.employee for r in rows}))},
			fields=["name", "status"],
			limit=5000,
		)
	}
	return [
		{**row, "status": statuses.get(row.employee, "")}
		for row in rows
		if statuses.get(row.employee) in ("Left", "Inactive", "Suspended")
	]


@frappe.whitelist()
def retire_employee(employee: str, reason: str) -> dict:
	_guard()
	return reconcile.retire_employee(employee, reason)


@frappe.whitelist()
def record_consent(employee: str, consent_on: str, version: str | None = None, document: str | None = None) -> dict:
	"""Record a signed biometric-consent form. A human act, never automatic."""
	_guard()
	doc = frappe.get_doc(
		{
			"doctype": "Biometric Consent",
			"employee": employee,
			"consent_on": consent_on,
			"version": version,
			"document": document,
		}
	).insert()
	return {"name": doc.name, "employee": employee, "consent_on": str(doc.consent_on)}


@frappe.whitelist()
def consent_missing() -> list[dict]:
	"""Active employees with a PIN but no active biometric consent."""
	_guard()
	employees = frappe.get_all(
		"Employee",
		filters={"status": "Active", "attendance_device_id": ("is", "set")},
		fields=["name", "employee_name", "attendance_device_id"],
		limit=5000,
	)
	with_consent = {
		row.employee
		for row in frappe.get_all(
			"Biometric Consent",
			filters={"withdrawn_on": ("is", "not set")},
			fields=["employee"],
			limit=5000,
		)
	}
	return [row for row in employees if row.name not in with_consent]


@frappe.whitelist()
def held_events(terminal: str | None = None) -> list[dict]:
	"""Everything that needs a human: unmapped punches AND unreadable uploads.

	Unparsed events used to be invisible here, so a terminal sending nonsense
	looked healthy.
	"""
	_guard()
	filters = {"status": ("in", ["held", "unparsed"])}
	if terminal:
		_assert_terminals_permitted([terminal])
		filters["terminal"] = terminal
	else:
		permitted = _permitted_terminals()
		if permitted is not None:
			filters["terminal"] = ("in", permitted)
	rows = frappe.get_all(
		"Attendance Event",
		filters=filters,
		fields=["name", "terminal", "site", "kind", "pin", "effective_time", "reason", "attempts"],
		order_by="received_at asc",
		limit=200,
	)
	for row in rows:
		employee = identity.by_pin(row.pin)
		row["employee"] = employee.name if employee else ""
	return rows
