"""Read device state from what the terminal told us and what it acked.

This is the only place that builds :class:`~.wire.effects.DeviceState`. It is a
derivation, not a mirror: there is no ``Device User`` writable table to fall out
of sync, and no timestamp filter trying to decide which acks are still true.

Claims are scoped to ``Attendance Terminal.device_generation``. A wipe,
factory reset or device-type conversion bumps the generation, so every older
command is ignored at once. That replaces ``reprovisioned_on`` and the three
queries that filtered on it.
"""

from __future__ import annotations

import base64
from datetime import datetime

import frappe

from . import identity
from .wire import DesiredUser, ObservedUser, Template, TerminalProfile
from .wire.effects import DeviceState
from .wire.ops import Op


def profile_of(terminal_doc) -> TerminalProfile:
	"""The capabilities and dialect the terminal has reported."""
	return TerminalProfile(
		firmware=terminal_doc.get("firmware_version") or "",
		model=terminal_doc.get("device_model") or "",
		platform=terminal_doc.get("platform") or "",
		max_users=terminal_doc.get("max_users"),
		modalities=_modalities(terminal_doc),
		fp_major=terminal_doc.get("fp_major"),
		user_dialect=terminal_doc.get("user_dialect") or "",
		template_dialect=terminal_doc.get("template_dialect") or "",
	)


def _modalities(terminal_doc) -> frozenset[int]:
	"""Codes, not a human label.

	``supported_biometrics`` is a display string ("Fingerprint, Palm"). The old
	``profile_of`` parsed it back into codes, which made a lossy presentation
	field the logic input. ``modality_codes`` is the machine copy; the label is
	still parsed as a one-release fallback for rows that predate it.
	"""
	raw = (terminal_doc.get("modality_codes") or "").strip()
	if raw:
		return frozenset(int(part) for part in raw.split(",") if part.strip().isdigit())
	codes: set[int] = set()
	for label in (terminal_doc.get("supported_biometrics") or "").split(","):
		label = label.strip().lower()
		for code, name in identity.MODALITY_LABELS.items():
			if name.lower() == label:
				codes.add(code)
	return frozenset(codes)


def desired_users(terminal_doc) -> dict[str, object]:
	filters = {"status": "Active", "attendance_device_id": ("is", "set")}
	company = frappe.db.get_value("Attendance Site", terminal_doc.get("site") or "", "company")
	if company:
		filters["company"] = company
	rows = frappe.get_all(
		"Employee",
		filters=filters,
		fields=["name", "employee_name", "attendance_device_id"],
		limit=5000,
	)
	return {
		str(row.attendance_device_id).strip(): DesiredUser(
			pin=str(row.attendance_device_id).strip(),
			name=row.employee_name or row.name,
		)
		for row in rows
		if str(row.attendance_device_id or "").strip()
	}


def observed_users(terminal_doc) -> dict[str, ObservedUser]:
	rows = frappe.get_all(
		"Terminal User",
		filters={"terminal": terminal_doc.name, "active": 1},
		fields=[
			"pin",
			"device_name",
			"privilege_code",
			"credential_card",
			"device_group",
			"valid_from",
			"valid_to",
			"device_disabled",
			"verify_mode",
		],
		limit=5000,
	)
	observed: dict[str, ObservedUser] = {}
	for row in rows:
		code = str(row.privilege_code or "").strip()
		known = code.isdigit()
		observed[str(row.pin)] = ObservedUser(
			pin=str(row.pin),
			name=row.device_name or "",
			privilege=int(code) if known else None,
			privilege_known=known,
			# Never echoed: keeping the field absent is what preserves a keypad
			# password on the terminal.
			password=None,
			card=(row.credential_card or None),
			group=row.device_group or None,
			start=row.valid_from or None,
			end=row.valid_to or None,
			disable=row.device_disabled or None,
			verify=row.verify_mode or None,
		)
	return observed


def stored_templates(pin: str) -> list[tuple[str, Template]]:
	"""Stored templates with checksums, ready to render for any terminal."""
	employee = identity.by_pin(pin)
	if not employee:
		return []
	templates: list[tuple[str, Template]] = []
	for row in identity.templates_for(employee.name):
		tmp = _template_b64(row.template_file)
		if not tmp:
			continue
		templates.append(
			(
				row.checksum or "",
				Template(
					pin=pin,
					modality={v: k for k, v in identity.MODALITY_LABELS.items()}.get(row.modality, 1),
					slot=row.finger_index or 0,
					index=row.template_index or 0,
					major=row.algo_major or 0,
					minor=row.algo_minor or 0,
					format=row.format or 0,
					valid=row.valid if row.valid is not None else 1,
					duress=row.duress or 0,
					size=row.size or 0,
					tmp=tmp,
				),
			)
		)
	return templates


def _template_b64(file_url: str | None) -> str:
	if not file_url:
		return ""
	try:
		file = frappe.get_doc("File", {"file_url": file_url})
		content = file.get_content()
		if isinstance(content, str):
			content = content.encode()
		return base64.b64encode(content).decode()
	except Exception:
		frappe.log_error(title="Attendance: template unreadable", message=file_url or "")
		return ""


def load(terminal_doc, now: datetime | None = None) -> DeviceState:
	"""Derive what the device holds, in its current generation."""
	generation = int(terminal_doc.get("device_generation") or 1)
	observed = observed_users(terminal_doc)

	rows = (
		frappe.get_all(
			"Terminal Command",
			filters={
				"terminal": terminal_doc.name,
				"state": "acked",
				"generation": generation,
				"op": ("in", [str(Op.UPSERT_USER), str(Op.PUT_TEMPLATE), str(Op.DELETE_USER)]),
			},
			fields=["op", "pin", "effect_key", "closed_on"],
			order_by="closed_on asc",
			limit=20000,
		)
		if frappe.db.has_column("Terminal Command", "op")
		else []
	)
	claimed_users: dict[str, str] = {}
	claimed_templates: dict[tuple[str, str], datetime] = {}
	for row in rows:
		pin = str(row.pin or "")
		if not pin:
			continue
		if row.op == str(Op.DELETE_USER):
			# A successful delete invalidates every earlier user/template claim
			# for that PIN. Without this, a re-added PIN would look claimed and
			# convergence would never create it again.
			claimed_users.pop(pin, None)
			for key in [key for key in claimed_templates if key[0] == pin]:
				claimed_templates.pop(key, None)
			continue
		key = str(row.effect_key or "")
		if not key:
			continue
		if row.op == str(Op.UPSERT_USER):
			claimed_users[pin] = key
		elif row.op == str(Op.PUT_TEMPLATE):
			claimed_templates[(pin, key)] = row.closed_on

	captured = (
		frappe.get_all(
			"Employee Biometric Template",
			filters={
				"source_terminal": terminal_doc.name,
				"active": 1,
				"observed_generation": generation,
			},
			fields=["pin", "modality", "finger_index", "template_index", "checksum"],
			limit=20000,
		)
		if frappe.db.has_column("Employee Biometric Template", "observed_generation")
		else []
	)
	code_for = {label: code for code, label in identity.MODALITY_LABELS.items()}
	observed_templates = frozenset(
		(
			str(row.pin),
			f"{code_for.get(row.modality, 1)}:{row.finger_index or 0}:{row.template_index or 0}:{row.checksum}",
		)
		for row in captured
		if row.pin and row.checksum
	)

	return DeviceState(
		generation=generation,
		observed=observed,
		observed_templates=observed_templates,
		claimed_users=claimed_users,
		claimed_templates=claimed_templates,
	)
