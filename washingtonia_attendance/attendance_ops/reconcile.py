"""Public reconciliation surface.

The actual diff lives in :mod:`.converge`, and the only device-state reader is
:mod:`.state`. This module keeps the operator actions (re-provision, pull,
retire) and the scheduler entry points.

Nothing here decides *what* the state should be. Employees own the PIN and the
name; the terminal owns everything else. This module only schedules the
convergence and records the explicit human intents.
"""

from __future__ import annotations

import frappe

from . import commands, converge, identity, state as device_state
from .system import as_system_user
from .wire import Op, Template
from .wire import command as wire_command

# Kept as a symbol so existing callers and the verification driver do not need
# to know that the queue moved into its own module.
queue_lines = commands.queue_lines


# ---------------------------------------------------------------------------
# Compatibility read helpers
# ---------------------------------------------------------------------------


def profile_of(terminal_doc):
	return device_state.profile_of(terminal_doc)


def desired_users(terminal_doc):
	return device_state.desired_users(terminal_doc)


def templates_for(employee: str, pin: str) -> list[tuple[str, Template]]:
	if not employee:
		return []
	return device_state.stored_templates(pin)


# ---------------------------------------------------------------------------
# Convergence
# ---------------------------------------------------------------------------


def run(terminal: str | None = None, dry_run: bool = False) -> dict:
	return converge.run(terminal, dry_run)


def push_templates(terminal: str, reassert: bool = False, pin: str | None = None) -> dict:
	return converge.push_templates(terminal, reassert=reassert, pin=pin)


def push_missing(terminal: str, force: bool = False, pin: str | None = None) -> dict:
	"""Backward-compatible name for the fan-out."""
	return converge.push_templates(terminal, reassert=force, pin=pin)


def queue_serial(serial: str) -> None:
	"""Reconcile one terminal after its capabilities arrive."""
	from .throttle import once

	if not once(f"washingtonia_attendance:converge:{serial}", 60):
		return
	frappe.enqueue(
		"washingtonia_attendance.attendance_ops.converge.run",
		queue="long",
		terminal=serial,
		enqueue_after_commit=True,
		timeout=1800,
	)


def queue_employee(employee: str) -> None:
	"""Converge after an Employee edit, debounced so 18 creations are one run."""
	key = "washingtonia_attendance:converge_pending"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=180)
	frappe.enqueue(
		"washingtonia_attendance.attendance_ops.converge.run",
		queue="long",
		enqueue_after_commit=True,
		timeout=1800,
	)


def nightly() -> None:
	run()


def after_effect_ack(serial: str) -> None:
	"""A user line was acked: its templates can go on the next pass.

	This is the structural replacement for the operator's second press. The
	debounce collapses 18 profile acks into one convergence run.
	"""
	from .throttle import once

	if not once(f"washingtonia_attendance:converge_ack:{serial}", 30):
		return
	frappe.enqueue(
		"washingtonia_attendance.attendance_ops.converge.run",
		queue="short",
		terminal=serial,
		enqueue_after_commit=True,
		timeout=600,
	)


# ---------------------------------------------------------------------------
# Operator actions
# ---------------------------------------------------------------------------


def reprovision(terminal: str) -> dict:
	"""Re-create the roster on a terminal that was wiped or factory-reset.

	A wipe leaves no trace on the server. The generation is the trace: bumping
	it makes every previous ack describe a device that no longer exists, so the
	ordinary convergence sees ``missing`` and re-creates the roster once.

	Templates are deliberately not queued here. They follow each profile's ack,
	because a template for a PIN that does not exist is acked and discarded.
	"""
	with as_system_user():
		return _reprovision(terminal)


def _reprovision(terminal: str) -> dict:
	doc = frappe.get_cached_doc("Attendance Terminal", terminal)
	generation = int(doc.get("device_generation") or 1) + 1

	for row in frappe.get_all("Terminal User", filters={"terminal": terminal, "active": 1}, pluck="name"):
		frappe.db.set_value("Terminal User", row, "active", 0, update_modified=False)

	values = {"attlog_stamp": None, "operlog_stamp": None, "device_generation": generation}
	if frappe.db.has_column("Attendance Terminal", "force_full_resync"):
		values["force_full_resync"] = 1
	frappe.db.set_value("Attendance Terminal", terminal, values, update_modified=False)

	summary = converge.run(terminal)
	return {
		"terminal": terminal,
		"generation": generation,
		"queued": summary.get("queued", 0),
		"skipped": summary.get("skipped", []),
	}


PULLABLE = {1: "Fingerprint", 8: "Palm", 9: "Face"}


def pull_template(terminal: str, pin: str, modality: int) -> dict:
	"""Ask a terminal to upload one stored template so it can be cloned.

	The reply arrives asynchronously on ``/iclock/querydata?type=BIODATA`` and is
	stored as an ``Employee Biometric Template``; ``push_templates`` then carries
	it to another unit. Pulling is the other half of moving a palm.
	"""
	with as_system_user():
		return _pull_template(terminal, pin, modality)


def _pull_template(terminal: str, pin: str, modality: int) -> dict:
	doc = frappe.get_cached_doc("Attendance Terminal", terminal)
	pin = str(pin or "").strip()
	if not pin:
		frappe.throw("A PIN is required to pull a template.")
	try:
		modality = int(modality)
	except (TypeError, ValueError):
		frappe.throw("Unknown biometric modality.")
	if modality not in PULLABLE:
		frappe.throw("Only fingerprint, palm and face templates can be pulled.")
	if identity.is_admin_pin(terminal, pin):
		frappe.throw("Refusing to pull a terminal administrator's template.")
	employee = identity.by_pin(pin)
	if employee and not identity.has_consent(employee.name):
		# Capturing is the act the consent gate exists for; pulling is capture.
		frappe.throw(f"{employee.name} has no active biometric consent.")

	plan = wire_command.query_biodata(pin, modality)
	batch = commands.queue_lines(terminal, Op.QUERY_BIODATA, plan.lines, pin=pin, effect_key=str(modality))
	return {"terminal": terminal, "pin": pin, "modality": PULLABLE[modality], "batch": batch}


def retire_pin(terminal: str, pin: str, reason: str) -> dict:
	"""The only deletion path: explicit, terminal-scoped, and recorded."""
	pin = str(pin or "").strip()
	reason = (reason or "").strip()
	if not pin:
		frappe.throw("A PIN is required.")
	if not reason:
		frappe.throw("A reason is required to retire a PIN.")
	if identity.is_admin_pin(terminal, pin):
		frappe.throw(f"PIN {pin} is a terminal administrator and cannot be retired.")

	doc = frappe.get_doc("Attendance Terminal", terminal)
	plan = wire_command.delete_user(pin, device_state.profile_of(doc))
	batch = commands.queue_lines(terminal, Op.DELETE_USER, plan.lines, pin=pin, note=reason)
	row = frappe.db.exists("Terminal User", {"terminal": terminal, "pin": pin})
	if row:
		frappe.db.set_value(
			"Terminal User",
			row,
			{"active": 0, "retired_on": frappe.utils.now_datetime(), "retired_reason": reason[:140]},
			update_modified=False,
		)
	return {"terminal": terminal, "pin": pin, "batch": batch, "reason": reason}


def retire_employee(employee: str, reason: str) -> dict:
	"""Remove a leaver from every terminal that still holds their PIN."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw("A reason is required to retire an employee.")
	rows = frappe.get_all(
		"Terminal User",
		filters={"employee": employee, "active": 1},
		fields=["terminal", "pin"],
	)
	if not rows:
		frappe.throw(f"{employee} is not enrolled on any terminal.")
	retired = []
	for row in rows:
		if identity.is_admin_pin(row.terminal, row.pin):
			continue
		retired.append(retire_pin(row.terminal, row.pin, reason))
	return {"employee": employee, "retired": len(retired), "terminals": [r["terminal"] for r in retired]}


def notify_leaver(employee: str) -> None:
	"""Tell HR that a departed employee is still credentialed somewhere."""
	rows = frappe.get_all(
		"Terminal User",
		filters={"employee": employee, "active": 1},
		fields=["terminal", "pin"],
	)
	if not rows:
		return
	from . import health

	message = (
		f"{employee} is no longer active but is still enrolled on "
		f"{len(rows)} terminal(s): {', '.join(r.terminal for r in rows)}. "
		"Use Attendance Ops → Retire Employee when the exit is confirmed."
	)
	for user in health._recipients():
		frappe.get_doc(  # noqa: WA003 - the notice is addressed to another user
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"document_type": "Employee",
				"document_name": employee,
				"subject": message,
				"email_content": message,
			}
		).insert(ignore_permissions=True)  # noqa: WA003 - the notice is addressed to another user
