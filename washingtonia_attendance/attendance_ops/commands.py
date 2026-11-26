"""The command ledger: one row per wire line, typed.

The old ledger stored a free-string ``kind`` and reverse-engineered it later by
searching the payload for ``Name=`` or ``USERINFO``. That is why two
classifications were already wrong in production (a ``Reboot`` was retried and a
``Pull Palm`` was graded failed). Here the op and the effect key are columns
written at queue time; no reader inspects the payload.

The row is inserted once, already ``queued``. The old two-step
``planned`` → ``queued`` left rows that no query could claim or purge if a
request died between the writes.
"""

from __future__ import annotations

import secrets
import uuid

import frappe

from .wire import wire_line
from .wire.ops import LABELS, Op


def new_wire_id(terminal: str) -> str:
	"""A random id the device echoes in ``ID=``.

	``secrets`` rather than ``random``: the ack path is unauthenticated, so a
	guessable id would let a caller acknowledge a line it never received.
	"""
	for _ in range(20):
		candidate = str(100_000_000 + secrets.randbelow(900_000_000))
		if not frappe.db.exists("Terminal Command", {"terminal": terminal, "wire_id": candidate}):
			return candidate
	raise frappe.ValidationError("Could not allocate a command id")


def queue_lines(
	terminal: str,
	op: Op,
	lines,
	*,
	pin: str = "",
	checksum: str = "",
	note: str = "",
	axis: str = "",
	effect_key: str = "",
	kind: str | None = None,
	skipped=(),
) -> str:
	"""Insert one queued row per line, plus one skipped row per withheld reason.

	Runs with ``ignore_permissions`` because this is an internal system ledger:
	the first handshake for a newly registered terminal is a Guest request, and
	the old path raised ``PermissionError`` there before it could queue INFO.
	"""
	batch = uuid.uuid4().hex[:10]
	generation = (
		int(frappe.db.get_value("Attendance Terminal", terminal, "device_generation") or 1)
		if frappe.db.has_column("Attendance Terminal", "device_generation")
		else 1
	)
	label = kind or LABELS.get(op, str(op))

	for index, text in enumerate(lines):
		wire_id = new_wire_id(terminal)
		frappe.get_doc(  # noqa: WA003 - internal ledger; device path is Guest
			{
				"doctype": "Terminal Command",
				"batch": batch,
				"terminal": terminal,
				"wire_id": wire_id,
				"line_no": index,
				"kind": label,
				"op": str(op),
				"pin": pin,
				"checksum": checksum,
				"effect_key": effect_key[:140],
				"generation": generation,
				"axis": axis,
				"state": "queued",
				"payload": wire_line(wire_id, text),
				"reason": note[:140],
			}
		).insert(ignore_permissions=True)  # noqa: WA003 - internal ledger; device path is Guest

	for reason in skipped:
		_insert_skipped(terminal, op, batch, label, pin, checksum, generation, axis, reason)
	return batch


def queue_skipped(
	terminal: str,
	op: Op,
	reasons,
	*,
	pin: str = "",
	checksum: str = "",
	axis: str = "",
	kind: str | None = None,
) -> str:
	batch = uuid.uuid4().hex[:10]
	generation = (
		int(frappe.db.get_value("Attendance Terminal", terminal, "device_generation") or 1)
		if frappe.db.has_column("Attendance Terminal", "device_generation")
		else 1
	)
	label = kind or LABELS.get(op, str(op))
	for reason in reasons:
		_insert_skipped(terminal, op, batch, label, pin, checksum, generation, axis, reason)
	return batch


def _insert_skipped(terminal, op, batch, label, pin, checksum, generation, axis, reason) -> None:
	frappe.get_doc(  # noqa: WA003 - internal ledger; device path is Guest
		{
			"doctype": "Terminal Command",
			"batch": batch,
			"terminal": terminal,
			"kind": label,
			"op": str(op),
			"pin": pin,
			"checksum": checksum,
			"generation": generation,
			"axis": axis,
			"state": "skipped",
			"reason": str(reason)[:140],
		}
	).insert(ignore_permissions=True)  # noqa: WA003 - internal ledger; device path is Guest


def in_flight(terminal: str, op: Op, pin: str = "", effect_key: str = "") -> bool:
	"""Is this exact intent already queued or sent?

	Only in-flight work is deduped. An *acked* line is a claim in
	:class:`~.wire.effects.DeviceState`, not a reason to suppress a future
	convergence; conflating the two is what made a second rename impossible.
	"""
	if not frappe.db.has_column("Terminal Command", "op"):
		return False
	filters = {
		"terminal": terminal,
		"op": str(op),
		"state": ("in", ["queued", "sent"]),
	}
	if pin:
		filters["pin"] = pin
	if effect_key:
		filters["effect_key"] = effect_key
	return bool(frappe.db.exists("Terminal Command", filters))


def close(name: str, state: str, code: int | None, response: str = "") -> None:
	values = {
		"state": state,
		"closed_on": frappe.utils.now_datetime(),
		"device_response": (response or "")[:140],
	}
	if code is not None:
		values["return_code"] = code
	frappe.db.set_value("Terminal Command", name, values, update_modified=False)
