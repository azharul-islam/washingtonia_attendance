"""Who a PIN belongs to, and what the terminal says about it.

Two records, two jobs:

``Employee.attendance_device_id``
    the **only** writable mapping. One field, visible on the Employee form,
    written by one function (:func:`map_pin`) and by nothing else.

``Terminal User``
    a read-only projection of what each terminal reported (name, privilege,
    credentials present). It never feeds the mapping back; a rebuild from the
    event log recreates it byte for byte.

The previous app kept both writable and synchronised them in both directions
with hooks and a Redis cache. Every "which one wins?" question in that session
came from that cycle.
"""

from __future__ import annotations

import base64
import hashlib

import frappe

from .wire.types import ADMIN_PRIVILEGES  # noqa: F401 - re-exported for callers


class TemplateRejected(frappe.ValidationError):
	"""The observation cannot become a template, and the reason is worth showing.

	Raised instead of returning ``None`` so the projection records *why* a
	capture was held (unmapped PIN, missing bytes, unknown modality) rather than
	calling every failure an unmapped PIN.
	"""

PRIVILEGE_LABELS = {0: "Normal User", 2: "Enroller", 6: "Admin", 14: "Super Admin"}
PRIVILEGE_CODES = {label: code for code, label in PRIVILEGE_LABELS.items()}

MODALITY_LABELS = {1: "Fingerprint", 9: "Face", 8: "Palm"}


# ---------------------------------------------------------------------------
# Lookups
# ---------------------------------------------------------------------------


def by_pin(pin: str) -> dict | None:
	"""Employee for a device PIN. Indexed; no cache, because a cache is a
	second source of truth and the mapping changes rarely enough to query."""
	pin = str(pin or "").strip()
	if not pin:
		return None
	return frappe.db.get_value(
		"Employee",
		{"attendance_device_id": pin},
		["name", "employee_name"],
		as_dict=True,
	)


def reserved_pins(terminal) -> frozenset[str]:
	"""PINs this terminal uses for itself.

	One authority instead of three: the operator's comma list, the projection's
	``Admin``/``Super Admin`` label, and the raw privilege code. The old app
	split the same question across six call sites, and they could disagree.

	The list is data because this firmware cannot report a roster, so there is
	no observed privilege to protect an administrator account from a create.

	Callers pass either a document or a serial. A serial must still read the
	operator list from the database: projection calls ``is_admin_pin(serial,
	pin)``, and reading it only off the object silently dropped the list — a
	real admin punch was then held as an unmapped PIN on the unit whose roster
	did not happen to include the administrator.
	"""
	name = terminal.name if hasattr(terminal, "name") else str(terminal)
	listed = terminal.get("admin_pins") if hasattr(terminal, "get") else None
	if listed is None and frappe.db.exists("Attendance Terminal", name):
		listed = frappe.db.get_value("Attendance Terminal", name, "admin_pins")
	pins = {part.strip() for part in (listed or "").split(",") if part.strip()}
	if not frappe.db.exists("Attendance Terminal", name):
		return frozenset(pins)
	if not frappe.db.has_column("Terminal User", "privilege_code"):
		return frozenset(pins)
	for row in frappe.get_all(
		"Terminal User",
		filters={"terminal": name, "active": 1},
		fields=["pin", "privilege", "privilege_code"],
		limit=5000,
	):
		if row.privilege in ("Admin", "Super Admin") or str(row.privilege_code or "").strip() in ("6", "14"):
			pins.add(str(row.pin))
	return frozenset(pins)


def is_admin_pin(terminal: str, pin: str) -> bool:
	"""True when this PIN is the terminal's own account (listed or observed)."""
	return str(pin or "").strip() in reserved_pins(terminal)


# ---------------------------------------------------------------------------
# Observations (terminal -> ERPNext)
# ---------------------------------------------------------------------------


def observe_user(terminal: str, event) -> None:
	"""Upsert the terminal's reported roster row for one PIN."""
	pin = str(event.pin or "").strip()
	if not pin:
		return
	payload = event.payload or {}
	key = f"{terminal}:{pin}"
	employee = by_pin(pin)
	name = payload.get("name") or ""

	values = {
		"terminal": terminal,
		"pin": pin,
		"device_name": name,
		"display_name": name or (employee.employee_name if employee else "") or pin,
		# An unrecognised privilege stays empty: "unknown" must not become "Normal
		# User", or the next rename would send Privilege=0 and demote an admin.
		"privilege": PRIVILEGE_LABELS.get(payload.get("privilege"), ""),
		"privilege_code": str(payload.get("privilege", "")),
		"employee": employee.name if employee else None,
		"active": 1,
		"observed_on": event.received_at,
		"source": payload.get("source") or "push",
		"device_group": payload.get("group") or "",
		"valid_from": payload.get("start") or "",
		"valid_to": payload.get("end") or "",
		"device_disabled": payload.get("disable") or "",
		"verify_mode": payload.get("verify") or "",
	}

	if frappe.db.exists("Terminal User", key):
		doc = frappe.get_doc("Terminal User", key)
		for field, value in values.items():
			setattr(doc, field, value)
		# Credentials: the keypad password is never stored or echoed — omitting it
		# from an update is what preserves it. Only its presence is recorded. A
		# card number is not a secret and is echoed exactly as reported: when the
		# user table says ``cardno=``, the card was removed on the terminal, and
		# echoing the old value would re-add it.
		doc.has_password = 1 if payload.get("password_present") else 0
		if payload.get("card_reported"):
			doc.credential_card = payload.get("card") or None
		doc.save()
		return

	frappe.get_doc(
		{
			"doctype": "Terminal User",
			"record_key": key,
			**values,
			"credential_card": payload.get("card") if payload.get("card_reported") else None,
			"has_password": 1 if payload.get("password_present") else 0,
		}
	).insert()


def has_consent(employee: str) -> bool:
	"""Is there an active biometric consent for this employee?

	Enforcement is a setting so a demo site can run without the paperwork, but
	the mechanism exists before the first real enrolment: consent cannot be
	credibly backdated, and a template captured without it may have to be erased.
	"""
	if not frappe.db.get_single_value("Attendance Settings", "require_biometric_consent"):
		return True
	return bool(
		frappe.db.exists(
			"Biometric Consent",
			{"employee": employee, "withdrawn_on": ("is", "not set")},
		)
	)


def _template_bytes(payload: dict) -> bytes:
	"""The template bytes from the event, wherever ingest put them.

	Ingest moves the base64 blob out of the event into a private File before the
	row is stored, so the payload normally carries ``file_url`` and no ``tmp``.
	Reading the file is therefore the production path; ``tmp`` remains for
	callers that hold the parsed event directly.
	"""
	tmp = payload.get("tmp") or ""
	if tmp:
		try:
			return base64.b64decode(tmp + "=" * (-len(tmp) % 4))
		except (ValueError, TypeError):
			raise TemplateRejected("template payload is not base64") from None
	if payload.get("save_error"):
		raise TemplateRejected("template file could not be saved")
	file_url = payload.get("file_url") or ""
	if not file_url:
		raise TemplateRejected("no template payload")
	try:
		content = frappe.get_doc("File", {"file_url": file_url}).get_content()
	except Exception:
		raise TemplateRejected("template file is missing") from None
	return content.encode() if isinstance(content, str) else (content or b"")


def observe_template(terminal: str, event) -> str:
	"""Store a captured template and return its name.

	Raises :class:`TemplateRejected` with a human reason when the observation
	cannot be stored; the projection turns that into a ``held`` event, so a
	failed capture is visible instead of silently absent.
	"""
	payload = event.payload or {}
	pin = str(event.pin or "").strip()
	employee = by_pin(pin)
	if not employee:
		raise TemplateRejected("unmapped PIN")
	if not has_consent(employee.name):
		raise TemplateRejected("no biometric consent")

	content = _template_bytes(payload)
	if not content:
		raise TemplateRejected("empty template")

	modality = MODALITY_LABELS.get(payload.get("modality") or 0)
	if not modality:
		raise TemplateRejected(f"unknown modality {payload.get('modality')!r}")

	slot = int(payload.get("slot") or 0)
	index = int(payload.get("index") or 0)
	checksum = payload.get("sha256") or hashlib.sha256(content).hexdigest()
	generation = int(frappe.db.get_value("Attendance Terminal", terminal, "device_generation") or 1)

	existing = frappe.db.get_value(
		"Employee Biometric Template",
		{
			"employee": employee.name,
			"modality": modality,
			"finger_index": slot,
			"template_index": index,
			"active": 1,
		},
		["name", "checksum", "valid", "duress", "format", "algo_major", "algo_minor"],
		as_dict=True,
	)
	valid = payload.get("valid")
	valid = 1 if valid is None else int(valid)
	duress = int(payload.get("duress") or 0)
	flags = (valid, duress, payload.get("format") or 0, payload.get("major") or 0, payload.get("minor") or 0)
	if existing and existing.checksum == checksum:
		# The bytes are identical, but the device can change Valid/Duress (and
		# the algorithm stamps) without changing the template. Those flags are
		# part of the observation, so only an exact match is a resend.
		if (existing.valid, existing.duress, existing.format, existing.algo_major, existing.algo_minor) == flags:
			# The bytes are a resend, but the *observation* is current: a
			# re-enrolment after a wipe must renew the generation stamp.
			frappe.db.set_value(
				"Employee Biometric Template",
				existing.name,
				{"observed_generation": generation, "captured_on": event.received_at},
				update_modified=False,
			)
			return existing.name

	if existing:
		# A newer capture supersedes the old one; keep the old row for audit.
		frappe.db.set_value("Employee Biometric Template", existing.name, "active", 0, update_modified=False)

	doc = frappe.get_doc(
		{
			"doctype": "Employee Biometric Template",
			"employee": employee.name,
			"pin": pin,
			"modality": modality,
			"finger_index": slot,
			"template_index": index,
			"algo_major": payload.get("major") or 0,
			"algo_minor": payload.get("minor") or 0,
			"format": payload.get("format") or 0,
			"valid": valid,
			"duress": duress,
			"size": payload.get("size") or len(content),
			"checksum": checksum,
			"source_terminal": terminal,
			"observed_generation": generation,
			"captured_on": event.received_at,
			"active": 1,
		}
	).insert()

	# Ingest already wrote the bytes to a private file attached to the event;
	# link it rather than storing a second copy.
	file_url = payload.get("file_url") or ""
	if file_url:
		doc.db_set("template_file", file_url, update_modified=False)
	elif payload.get("tmp"):
		try:
			from frappe.utils.file_manager import save_file

			saved = save_file(
				f"{employee.name}-{modality.lower()}-{slot}-{index}.dat",
				content,
				"Employee Biometric Template",
				doc.name,
				is_private=True,
			)
			doc.db_set("template_file", saved.file_url, update_modified=False)
		except Exception:
			frappe.log_error(title="Attendance: template file not saved", message=frappe.get_traceback())
	return doc.name


def templates_for(employee: str) -> list:
	return frappe.get_all(
		"Employee Biometric Template",
		filters={"employee": employee, "active": 1},
		fields=[
			"pin",
			"modality",
			"finger_index",
			"template_index",
			"algo_major",
			"algo_minor",
			"format",
			"valid",
			"duress",
			"size",
			"checksum",
			"template_file",
		],
	)


# ---------------------------------------------------------------------------
# The single mapping write path
# ---------------------------------------------------------------------------


def assert_mapable(pin: str, employee: str | None = None) -> None:
	"""A PIN may belong to at most one employee, and never to a terminal's own
	administrator. Both are checked here because the mapping has one write path."""
	pin = str(pin or "").strip()
	other = frappe.db.get_value(
		"Employee",
		{"attendance_device_id": pin, "name": ("!=", employee or "")},
		"name",
	)
	if other:
		frappe.throw(f"PIN {pin} is already mapped to employee {other}.")
	reserved_on = [
		row.name
		for row in frappe.get_all("Attendance Terminal", fields=["name", "admin_pins"], limit=0)
		if pin in reserved_pins(row)
	]
	if reserved_on:
		frappe.throw(
			f"PIN {pin} is reserved as a terminal administrator PIN on "
			f"{', '.join(reserved_on)}. Administrators are not employees."
		)


def validate_employee(doc, method=None):
	"""There is no unique index on a standard field, so the constraint lives here."""
	pin = str(doc.get("attendance_device_id") or "").strip()
	if not pin:
		return
	assert_mapable(pin, doc.name)


def map_pin(pin: str, employee: str) -> dict:
	"""Assign a PIN to an employee, then replay anything waiting on it."""
	pin = str(pin or "").strip()
	if not pin:
		frappe.throw("A PIN is required.")
	if not frappe.db.exists("Employee", employee):
		frappe.throw(f"Employee {employee} does not exist.")

	assert_mapable(pin, employee)

	previous = frappe.db.get_value("Employee", employee, "attendance_device_id")
	frappe.db.set_value("Employee", employee, "attendance_device_id", pin)

	for row in frappe.get_all("Terminal User", filters={"pin": pin}, fields=["name"]):
		frappe.db.set_value("Terminal User", row.name, "employee", employee, update_modified=False)

	from .project import replay_pin

	replayed = replay_pin(pin)
	return {"employee": employee, "pin": pin, "previous": previous or "", "replayed": replayed}


def on_employee_update(doc, method=None):
	"""Reconcile when the mapping or status changes — and do nothing otherwise."""
	before = doc.get_doc_before_save()
	old_pin = (before.get("attendance_device_id") if before else None) or ""
	old_status = (before.get("status") if before else None) or ""
	if old_pin == (doc.get("attendance_device_id") or "") and old_status == (doc.get("status") or ""):
		return

	if old_pin and old_pin != (doc.get("attendance_device_id") or ""):
		for row in frappe.get_all("Terminal User", filters={"pin": old_pin}, fields=["name"]):
			frappe.db.set_value("Terminal User", row.name, "employee", None, update_modified=False)

	new_status = doc.get("status") or ""
	if old_status != new_status and new_status in ("Left", "Inactive", "Suspended"):
		# Do not delete automatically — an exit can be reversed, and a wrong
		# delete locks a person out. Make the residual enrolment visible instead.
		from .reconcile import notify_leaver

		notify_leaver(doc.name)

	from .reconcile import queue_employee

	queue_employee(doc.name)
