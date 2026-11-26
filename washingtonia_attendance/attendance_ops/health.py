"""Is the fleet actually working, and does anyone find out when it isn't?

Health is a derived judgement, recomputed on a schedule, with an alert only on a
transition. The previous version of this feature worked and was worth keeping;
this is the same shape, smaller, with one addition that matters: held events are
part of health, so an unmapped PIN shows up as a site-level problem instead of
waiting for a payroll query.

Detection window: silence is measured from ``last_contact`` but evaluated on the
scheduler slot, so an outage is noticed after ``offline_after_minutes`` and up to
one slot later — 20 to 25 minutes with a 5-minute cron.
"""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime, time_diff_in_seconds

from . import state as device_state
from .wire import Presence

HEALTHY = "Healthy"
WARNING = "Warning"
OFFLINE = "Offline"
UNKNOWN = "Unknown"


def check() -> None:
	cfg = frappe.get_cached_doc("Attendance Settings")
	offline_after = int(cfg.offline_after_minutes or 20) * 60
	drift_limit = int(cfg.drift_tolerance_minutes or 15)

	for row in frappe.get_all(
		"Attendance Terminal",
		fields=["name", "last_contact", "health_status", "drift_seconds", "offline_alerted_on"],
	):
		frappe.db.savepoint("attendance_health")
		try:
			state, note = _assess(row, offline_after, drift_limit)
			_persist(row, state, note)
		except Exception:
			# One terminal must not discard the health writes of the others in
			# the same run; a full rollback did exactly that.
			frappe.db.rollback(save_point="attendance_health")
			frappe.log_error(title=f"Attendance health failed: {row.name}", message=frappe.get_traceback())


def _assess(row, offline_after: int, drift_limit_minutes: int) -> tuple[str, str]:
	if not row.last_contact:
		return UNKNOWN, "No contact yet"

	silent = time_diff_in_seconds(now_datetime(), row.last_contact)
	if silent > offline_after:
		return OFFLINE, f"Silent for {int(silent // 60)} min"

	warnings = []
	drift = row.drift_seconds or 0
	if abs(drift) > drift_limit_minutes * 60:
		warnings.append(f"clock {drift:+d}s off")

	held = frappe.db.count("Attendance Event", {"terminal": row.name, "status": "held"})
	if held:
		warnings.append(f"{held} held event(s)")

	since = frappe.utils.add_days(now_datetime(), -1)
	unparsed = frappe.db.count(
		"Attendance Event", {"terminal": row.name, "status": "unparsed", "received_at": (">", since)}
	)
	if unparsed:
		warnings.append(f"{unparsed} unparsed upload(s) in 24h")

	# Health is convergence, not a count of attempts. A failed dialect probe that
	# was followed by an acked line leaves no warning; a missing user with an
	# exhausted command does. This replaces the "no later ack" SQL, which was a
	# second, narrower definition of the same state.
	doc = frappe.get_doc("Attendance Terminal", row.name)
	device = device_state.load(doc)
	desired = device_state.desired_users(doc)
	missing = [
		pin for pin, want in desired.items() if device.user(pin, want.name) is Presence.MISSING
	]
	exhausted = frappe.db.count(
		"Terminal Command",
		{
			"terminal": row.name,
			"state": ("in", ["dead", "unsupported"]),
			"generation": device.generation,
		},
	)
	if missing and exhausted:
		warnings.append(f"{len(missing)} user(s) not converged; {exhausted} command(s) stopped")

	if warnings:
		return WARNING, "; ".join(warnings)
	return HEALTHY, ""


def _persist(row, state: str, note: str) -> None:
	previous = row.health_status or UNKNOWN
	now = now_datetime()
	# The sample time is separate from the transition time: a dead scheduler
	# otherwise looks exactly like a healthy fleet.
	values = {"health_status": state, "health_note": note, "health_checked_on": now}
	if state != previous:
		values["health_since"] = now
		_record_transition(row.name, state, row.drift_seconds, note, now)
	frappe.db.set_value("Attendance Terminal", row.name, values, update_modified=False)

	if state == OFFLINE and previous != OFFLINE:
		frappe.db.set_value(
			"Attendance Terminal", row.name, "offline_alerted_on", now_datetime(), update_modified=False
		)
		_notify(row.name, f"Terminal {row.name} is offline: {note}")
	elif state != OFFLINE and row.offline_alerted_on:
		frappe.db.set_value("Attendance Terminal", row.name, "offline_alerted_on", None, update_modified=False)
		_notify(row.name, f"Terminal {row.name} is back online ({state})")


def _record_transition(terminal: str, state: str, drift, note: str, now) -> None:
	"""Close the open interval and open a new one, on transition only.

	This is the history a fleet dashboard needs: uptime, MTBF, "down since".
	A mutable status field alone cannot answer any of them.
	"""
	open_rows = frappe.get_all(
		"Terminal Health Log",
		filters={"terminal": terminal, "to_time": ("is", "not set")},
		pluck="name",
		order_by="from_time desc",
		limit=1,
	)
	for name in open_rows:
		frappe.db.set_value("Terminal Health Log", name, "to_time", now, update_modified=False)
	frappe.get_doc(  # noqa: WA003 - a scheduled system ledger
		{
			"doctype": "Terminal Health Log",
			"terminal": terminal,
			"from_time": now,
			"status": state,
			"drift_seconds": int(drift or 0),
			"note": (note or "")[:140],
		}
	).insert(ignore_permissions=True)


def _notify(terminal: str, message: str) -> None:
	"""One notice per transition, to the people who can act on it."""
	for user in _recipients():
		frappe.get_doc(  # noqa: WA003 - the notice is addressed to another user
			{
				"doctype": "Notification Log",
				"for_user": user,
				"type": "Alert",
				"document_type": "Attendance Terminal",
				"document_name": terminal,
				"subject": message,
				"email_content": message,
			}
		).insert(ignore_permissions=True)


def _recipients() -> list[str]:
	users = frappe.get_all(
		"Has Role",
		filters={"role": ("in", ["System Manager", "HR Manager"]), "parenttype": "User"},
		pluck="parent",
		limit=20,
	)
	return sorted({u for u in users if frappe.db.get_value("User", u, "enabled")})
