"""Desired state versus derived device state.

The pure :func:`plan` is where the expensive mistakes used to live: the old
reconciler compared the desired roster against a *history of acknowledgements*,
so an acked-but-discarded template or a wiped terminal was invisible. Here the
comparison is against :class:`~.wire.effects.DeviceState`, whose claims are
already scoped to the current generation.

Two structural rules:

* a template is never queued for a PIN the device has not claimed or observed in
  this generation. The old two-press deferral becomes ordering: the user line
  acks, :func:`ingest.apply_acks` re-runs convergence, and the template goes on
  the next pass — with no operator press and no ``deferred`` flag.
* a create is only sent when the PIN is ``missing``. A claim is never treated as
  absence, so a rename after an ack is an ``update`` (name only), not a create
  that would send ``Privilege=0``.
"""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime

from . import commands, identity, state as device_state
from .system import as_system_user
from .wire import Command, Op, Presence
from .wire import command as wire_command
from .wire.plan import plan


def run(terminal: str | None = None, dry_run: bool = False) -> dict:
	with as_system_user():
		return _run(terminal, dry_run)


def _run(terminal: str | None = None, dry_run: bool = False) -> dict:
	serials = [terminal] if terminal else frappe.get_all("Attendance Terminal", pluck="name")
	summary = {"terminals": 0, "queued": 0, "skipped": [], "dry_run": dry_run}

	for serial in serials:
		# One terminal must not abort the nightly run for the rest.
		frappe.db.savepoint("attendance_reconcile")
		try:
			_terminal(serial, summary, dry_run)
		except Exception:
			frappe.db.rollback(save_point="attendance_reconcile")
			frappe.log_error(title=f"Attendance converge failed: {serial}", message=frappe.get_traceback())
	return summary


def _terminal(serial: str, summary: dict, dry_run: bool) -> None:
	doc = frappe.get_doc("Attendance Terminal", serial)
	if doc.get("disabled"):
		summary["skipped"].append(f"{serial}: terminal disabled")
		return
	if not doc.get("sync_users"):
		# Onboarding a terminal is deliberate; a test or door unit must not
		# receive the whole roster because it happens to share a site.
		summary["skipped"].append(f"{serial}: user sync not enabled")
		return

	profile = device_state.profile_of(doc)
	if not profile.firmware:
		# Without a profile the dialect is unknown; the handshake queues INFO and
		# convergence waits for the capabilities instead of collecting -629s.
		summary["skipped"].append(f"{serial}: capabilities unknown — INFO queued")
		return

	desired = device_state.desired_users(doc)
	device = device_state.load(doc)
	reserved = identity.reserved_pins(doc)
	reassert_days = _reassert_days()
	now = now_datetime()

	planned, skipped = plan(
		desired,
		device,
		reserved,
		lambda pin: device_state.stored_templates(pin),
		reassert_days,
		now,
	)
	if dry_run:
		summary["queued"] += len(planned) + len(skipped)
		return

	for pin, reason in skipped:
		commands.queue_skipped(serial, Op.UPSERT_USER, [reason], pin=pin)
		summary["skipped"].append(f"{serial} PIN {pin}: {reason}")

	for command in planned:
		_queue(serial, profile, command, summary)
	summary["terminals"] += 1


def _queue(serial: str, profile, command: Command, summary: dict) -> None:
	if commands.in_flight(serial, command.op, command.pin, command.effect[1]):
		summary["skipped"].append(f"{serial} PIN {command.pin or '-'}: {command.op} already in flight")
		return
	rendered = wire_command.render(command, profile.dialect, profile)
	if not rendered:
		for reason in rendered.skipped:
			commands.queue_skipped(serial, command.op, [reason], pin=command.pin, checksum=command.checksum)
		summary["queued"] += 0
		return
	kind = "Enroll User" if command.op is Op.UPSERT_USER and command.mode == "create" else None
	commands.queue_lines(
		serial,
		command.op,
		rendered.lines,
		pin=command.pin,
		checksum=command.checksum,
		axis=rendered.axis,
		effect_key=command.effect[1],
		kind=kind,
	)
	for reason in rendered.skipped:
		commands.queue_skipped(serial, command.op, [reason], pin=command.pin, checksum=command.checksum)
	summary["queued"] += 1


def push_templates(terminal: str, reassert: bool = False, pin: str | None = None) -> dict:
	"""Explicit, operator-triggered template fan-out.

	``reassert`` ignores a previous claim but never a capture: a template pulled
	from this unit is already there. A PIN with no profile is deferred and the
	profile is queued; its ack triggers the next convergence automatically, so
	the operator does not press twice.
	"""
	with as_system_user():
		return _push_templates(terminal, reassert, pin)


def _push_templates(terminal: str, reassert: bool, pin: str | None) -> dict:
	doc = frappe.get_cached_doc("Attendance Terminal", terminal)
	if doc.get("disabled"):
		frappe.throw("This terminal is disabled.")
	profile = device_state.profile_of(doc)
	desired = device_state.desired_users(doc)
	device = device_state.load(doc)
	reserved = identity.reserved_pins(doc)
	reassert_days = _reassert_days()
	now = now_datetime()
	queued = 0
	deferred = 0

	for current in [pin] if pin else list(desired):
		want = desired.get(current)
		if not want:
			continue
		if current in reserved:
			commands.queue_skipped(terminal, Op.PUT_TEMPLATE, ["reserved device administrator PIN"], pin=current)
			deferred += 1
			continue
		if device.user(current, want.name) is Presence.MISSING:
			# Queue the profile once. The template waits for its ack, which calls
			# convergence again; that is the two-press flow without the press.
			if not commands.in_flight(terminal, Op.UPSERT_USER, current, want.name):
				commands.queue_lines(
					terminal,
					Op.UPSERT_USER,
					wire_command.render(
						Command(
							op=Op.UPSERT_USER,
							pin=current,
							user=want,
							seen=device.observed.get(current),
							mode="create" if current not in device.observed else "update",
						),
						profile.dialect,
						profile,
					).lines,
					pin=current,
					effect_key=want.name,
					kind="Enroll User" if current not in device.observed else "Update User",
				)
			commands.queue_skipped(
				terminal,
				Op.PUT_TEMPLATE,
				["user profile not on the terminal yet — queued; templates follow its ack"],
				pin=current,
			)
			deferred += 1
			continue
		for checksum, template in device_state.stored_templates(current):
			effect_key = wire_command.template_effect(template, checksum)
			presence = device.template(current, effect_key, now, reassert_days)
			if presence is Presence.OBSERVED:
				continue
			if presence is Presence.CLAIMED and not reassert:
				continue
			if commands.in_flight(terminal, Op.PUT_TEMPLATE, current, effect_key):
				continue
			rendered = wire_command.render(
				Command(op=Op.PUT_TEMPLATE, pin=current, template=template, checksum=checksum),
				profile.dialect,
				profile,
			)
			if rendered:
				commands.queue_lines(
					terminal,
					Op.PUT_TEMPLATE,
					rendered.lines,
					pin=current,
					checksum=checksum,
					axis=rendered.axis,
					effect_key=effect_key,
				)
				queued += 1
			for reason in rendered.skipped:
				commands.queue_skipped(terminal, Op.PUT_TEMPLATE, [reason], pin=current, checksum=checksum)
	return {"terminal": terminal, "queued": queued, "deferred": deferred, "reassert": reassert}


def _reassert_days() -> int:
	value = frappe.db.get_single_value("Attendance Settings", "template_reassert_days")
	# 0 is meaningful: re-assert on every convergence. Only an absent row (None)
	# takes the default.
	return 7 if value is None else int(value)
