"""Events to attendance.

Projection is a *derivation*, so it can run late, twice, or on a replay without
changing the answer:

* a PIN with no employee stays ``held`` — never dropped, never a check-in with
  an empty employee;
* a terminal administrator's punch is ``ignored`` — it is not a person;
* the check-in is deduped on ``(employee, time)``, which is what HRMS itself
  considers a duplicate;
* a validation failure marks the event ``held`` with the reason, so the punch is
  visible and retryable instead of being acknowledged and forgotten.

Nothing here commits per record. The old path committed per punch inside the
HTTP request, which is why a device's outage buffer could blow its timeout.
"""

from __future__ import annotations

import json
from datetime import datetime

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime

from . import identity
from .system import as_system_user

VERIFY_LABELS = {
	"1": "Fingerprint",
	"2": "Fingerprint",
	"3": "Password",
	"4": "Card",
	"9": "Face",
	"15": "Face",
	"25": "Face",
	"8": "Palm",
}

EVENT_FIELDS = [
	"name",
	"kind",
	"pin",
	"punch_state",
	"verify",
	"device_time",
	"effective_time",
	"received_at",
	"status",
	"clock_suspect",
	# Site and company are snapshotted at receipt. Projection must use the
	# snapshot, not the terminal's current site: a unit moved between the punch
	# and the worker running would otherwise be attributed to the new location.
	"site",
	"company",
	"payload",
	"raw",
]


# ---------------------------------------------------------------------------
# Scheduler entry points
# ---------------------------------------------------------------------------


def drain(terminal: str | None = None) -> None:
	"""Project everything waiting, across the fleet or one terminal."""
	serials = [terminal] if terminal else frappe.get_all("Attendance Terminal", pluck="name")
	for serial in serials:
		frappe.db.savepoint("attendance_terminal")
		try:
			drain_terminal(serial)
		except Exception:
			# One terminal's failure must not discard another terminal's work.
			frappe.db.rollback(save_point="attendance_terminal")
			frappe.log_error(title=f"Attendance projection failed: {serial}", message=frappe.get_traceback())
		else:
			# Commit per terminal: a long fleet drain that times out halfway must
			# not roll back the terminals that already succeeded.
			frappe.db.commit()  # noqa: WA008 - per-terminal job boundary


def drain_terminal(terminal: str, limit: int = 500) -> int:
	# Device-triggered jobs are enqueued as Guest; projection writes HR documents
	# and needs a system identity (and permlevel-1 write for Checkin.time).
	with as_system_user():
		return _drain_terminal(terminal, limit)


def _drain_terminal(terminal: str, limit: int = 500) -> int:
	_reclaim_stale(terminal)
	names = _claim(terminal, limit)
	if not names:
		return 0
	rows = frappe.get_all(
		"Attendance Event",
		filters={"name": ("in", names)},
		fields=EVENT_FIELDS,
		order_by="received_at asc",
		limit=limit,
	)

	terminal_doc = frappe.get_doc("Attendance Terminal", terminal)
	applied = 0
	for row in rows:
		# One event cannot poison the batch: a failure rolls back to the
		# savepoint, marks that event held, and lets the rest project.
		frappe.db.savepoint("attendance_projection")
		try:
			if _project(row, terminal_doc):
				applied += 1
		except Exception as exc:
			frappe.db.rollback(save_point="attendance_projection")
			_mark(row.name, "held", f"projection error: {exc}"[:120])
	_refresh_counts(terminal)
	return applied


def _claim(terminal: str, limit: int) -> list[str]:
	"""Take exclusive ownership of a batch of events for this terminal.

	Row locks held until the job/request commits, so two drains, a replay and the
	scheduler cannot project the same event twice — which is what produced
	duplicate check-ins when the pre-check raced.

	``held`` events are retried only up to ``max_event_attempts``; beyond that they
	stay visible in the inbox but stop consuming an hourly retry. An explicit
	``replay_pin`` still processes them (a mapping may have arrived late).
	"""
	cap = int(frappe.db.get_single_value("Attendance Settings", "max_event_attempts") or 10)
	rows = frappe.db.sql(  # noqa: WA001 - row locks are the claim mechanism
		"""select name from `tabAttendance Event`
		where terminal = %s
		  and (status = 'recorded' or (status = 'held' and coalesce(attempts, 0) < %s))
		order by received_at, name
		limit %s
		for update skip locked""",
		(terminal, cap, limit),
		as_dict=True,
	)
	names = [row.name for row in rows]
	for name in names:
		frappe.db.set_value(
			"Attendance Event", name, {"status": "processing", "last_attempt": now_datetime()}, update_modified=False
		)
	return names


def _reclaim_stale(terminal: str) -> None:
	"""Return events from a crashed worker to the queue."""
	frappe.db.sql(  # noqa: WA001 - a bulk status reclaim has no ORM equivalent
		"""update `tabAttendance Event` set status = 'recorded'
		where terminal = %s and status = 'processing'
		  and (last_attempt is null or last_attempt < %s)""",
		(terminal, add_to_date(now_datetime(), minutes=-15)),
	)


def retry_held() -> None:
	"""Hourly retry for held events (unmapped PIN, transient validation error)."""
	drain()


def purge_applied() -> None:
	"""Retention for the non-punch event log. Held and unparsed events are kept.

	Punch events are never purged: they are the only record of the device's
	verify code, clock drift and suspect flag behind a payroll check-in, and the
	audit chain (Attendance → Checkin → Event) must survive the payroll year.
	User/template/access/capability events are high-volume bookkeeping and are
	deleted in bounded chunks. Files are not deleted here — a template row links
	the same private file, so removing it would empty the template.
	"""
	days = int(frappe.db.get_single_value("Attendance Settings", "keep_events_days") or 90)
	cutoff = frappe.utils.add_days(now_datetime(), -days)
	while True:
		names = frappe.get_all(
			"Attendance Event",
			filters={
				"status": ("in", ["applied", "ignored"]),
				"kind": ("!=", "punch"),
				"received_at": ("<", cutoff),
			},
			pluck="name",
			limit=5000,
		)
		if not names:
			break
		frappe.db.delete("Attendance Event", {"name": ("in", names)})
		frappe.db.commit()  # noqa: WA008 - chunked retention


def purge_commands() -> None:
	"""Retention for the command log. Open lines are never purged."""
	days = int(frappe.db.get_single_value("Attendance Settings", "keep_commands_days") or 90)
	cutoff = frappe.utils.add_days(now_datetime(), -days)
	closed = ("acked", "unsupported", "failed", "skipped", "cancelled", "dead")
	while True:
		names = frappe.get_all(
			"Terminal Command",
			filters={"state": ("in", closed), "creation": ("<", cutoff)},
			pluck="name",
			limit=5000,
		)
		if not names:
			break
		frappe.db.delete("Terminal Command", {"name": ("in", names)})
		frappe.db.commit()  # noqa: WA008 - chunked retention


def replay_pin(pin: str) -> int:
	"""Re-project every held event for a PIN after it is mapped."""
	with as_system_user():
		return _replay_pin(pin)


def _replay_pin(pin: str) -> int:
	rows = frappe.get_all(
		"Attendance Event",
		filters={"pin": str(pin), "status": "held"},
		fields=EVENT_FIELDS + ["terminal"],
		order_by="received_at asc",
		limit=2000,
	)
	applied = 0
	terminals: set[str] = set()
	for row in rows:
		terminal_doc = frappe.get_cached_doc("Attendance Terminal", row.terminal)
		terminals.add(row.terminal)
		frappe.db.savepoint("attendance_projection")
		try:
			if _project(row, terminal_doc):
				applied += 1
		except Exception as exc:
			frappe.db.rollback(save_point="attendance_projection")
			_mark(row.name, "held", f"replay error: {exc}"[:120])
	for serial in terminals:
		_refresh_counts(serial)
	return applied


# ---------------------------------------------------------------------------
# The projection itself
# ---------------------------------------------------------------------------


def _project(row, terminal_doc) -> bool:
	kind = row.get("kind")
	name = row.get("name")

	if kind == "unparsed":
		return False
	if kind == "access":
		# Door/duress records arrive on the same channel. They are kept for
		# forensics and never become attendance.
		_mark(name, "ignored", "access event")
		return False

	observation = _observation(row)

	if kind == "user":
		identity.observe_user(terminal_doc.name, observation)
		_link_employee_if_known(observation.pin)
		_mark(name, "applied", "")
		return True

	if kind == "template":
		# The reason matters: "unmapped PIN", "missing bytes" and "unknown
		# modality" need different fixes. Do not collapse them into one default.
		# A device administrator's own biometrics are device-local by design; a
		# full resync replays them, and holding each one would be permanent noise.
		reserved = {
			part.strip()
			for part in (terminal_doc.get("admin_pins") or "").split(",")
			if part.strip()
		}
		if observation.pin in reserved or identity.is_admin_pin(terminal_doc.name, observation.pin):
			_mark(name, "ignored", "terminal administrator template")
			return False
		try:
			template = identity.observe_template(terminal_doc.name, observation)
		except identity.TemplateRejected as exc:
			_mark(name, "held", str(exc)[:120])
			return False
		employee = identity.by_pin(observation.pin)
		_mark(name, "applied", "", employee=employee.name if employee else None, template=template)
		return True

	if kind != "punch":
		return False

	return _project_punch(row, terminal_doc, observation)


def _project_punch(row, terminal_doc, observation) -> bool:
	pin = observation.pin
	if identity.is_admin_pin(terminal_doc.name, pin):
		# A terminal's own admin verifies constantly. It is not an employee and
		# must not train people to ignore the exception list.
		_mark(row.name, "ignored", "terminal administrator")
		return False

	employee = identity.by_pin(pin)
	if not employee:
		_mark(row.name, "held", "unmapped PIN")
		return False

	# get_datetime(None) returns *now*, so test the raw value first — otherwise a
	# malformed device time silently becomes a check-in at receipt time.
	raw_when = row.get("effective_time") or row.get("device_time")
	if not raw_when:
		_mark(row.name, "held", "no usable timestamp", employee=employee.name)
		return False
	when = get_datetime(raw_when)

	log_type = (observation.state or "") if _record_state() else ""
	duplicate_filters = {"employee": employee.name, "time": when}
	if log_type:
		duplicate_filters["log_type"] = log_type
	existing = frappe.db.get_value("Employee Checkin", duplicate_filters, "name")
	if existing:
		_mark(row.name, "applied", "already recorded", employee=employee.name, checkin=existing)
		return True

	# The snapshot taken at receipt. Falling back to the terminal's *current*
	# site is the exact thing the snapshot exists to prevent: a unit moved
	# between the punch and the worker running would be attributed to the new
	# location. An event without a snapshot is held, not guessed.
	site = row.get("site")
	if not site:
		_mark(row.name, "held", "no site snapshot", employee=employee.name)
		return False
	company = row.get("company") or frappe.db.get_value("Attendance Site", site, "company")

	doc = frappe.get_doc(
		{
			"doctype": "Employee Checkin",
			"employee": employee.name,
			"time": when,
			# HRMS documents device_id as a free string; we keep it that way so
			# mobile/import writers are not forced through a Link validation.
			"device_id": terminal_doc.name,
			"biometric_method": VERIFY_LABELS.get(str(observation.verify or "")),
			"custom_attendance_site": site,
			"custom_company": company,
			"custom_clock_suspect": 1 if row.get("clock_suspect") else 0,
		}
	)
	if log_type:
		doc.log_type = log_type
	try:
		doc.insert()
	except frappe.exceptions.ValidationError as exc:
		message = str(exc)
		if "already has a log with the same timestamp" in message:
			# HRMS considers it a duplicate: that is success, not a retry loop.
			_mark(row.name, "applied", "already recorded", employee=employee.name)
			return True
		# A shift rule, a disabled employee, something else HRMS objected to:
		# keep the punch and say why.
		frappe.db.rollback(save_point="attendance_projection")
		_mark(row.name, "held", message[:120], employee=employee.name)
		return False

	reason = "clock suspect" if row.get("clock_suspect") else ""
	_mark(row.name, "applied", reason, employee=employee.name, checkin=doc.name)
	return True


def _record_state() -> bool:
	return (frappe.db.get_single_value("Attendance Settings", "punch_state_policy") or "Ignore") == "Record"


def _observation(row):
	pin = str(row.get("pin") or "")
	payload = row.get("payload")
	if isinstance(payload, str):
		try:
			payload = json.loads(payload or "{}")
		except ValueError:
			payload = {}
	return frappe._dict(
		pin=pin,
		payload=payload or {},
		received_at=get_datetime(row.get("received_at")),
		verify=str(row.get("verify") or ""),
		state=str(row.get("punch_state") or ""),
	)


def _link_employee_if_known(pin: str) -> None:
	employee = identity.by_pin(pin)
	if not employee:
		return
	for row in frappe.get_all("Terminal User", filters={"pin": str(pin)}, fields=["name"]):
		frappe.db.set_value("Terminal User", row.name, "employee", employee.name, update_modified=False)


# ---------------------------------------------------------------------------
# Bookkeeping
# ---------------------------------------------------------------------------


def _mark(
	name: str,
	status: str,
	reason: str = "",
	*,
	employee: str | None = None,
	checkin: str | None = None,
	template: str | None = None,
):
	values = {"status": status, "reason": (reason or "")[:140], "last_attempt": now_datetime()}
	if employee:
		values["employee"] = employee
	if checkin:
		values["employee_checkin"] = checkin
	if template:
		values["biometric_template"] = template
	if status == "held":
		values["attempts"] = (frappe.db.get_value("Attendance Event", name, "attempts") or 0) + 1
	frappe.db.set_value("Attendance Event", name, values, update_modified=False)


def _refresh_counts(serial: str) -> None:
	held = frappe.db.count("Attendance Event", {"terminal": serial, "status": "held"})
	pending = frappe.db.count("Terminal Command", {"terminal": serial, "state": ("in", ["queued", "sent"])})
	frappe.db.set_value(
		"Attendance Terminal",
		serial,
		{"held_events": held, "pending_commands": pending},
		update_modified=False,
	)
