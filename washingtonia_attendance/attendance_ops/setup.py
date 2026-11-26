"""Schema guarantees that must hold on every install and every migrate.

Two lessons from the fork are encoded here:

* the app's Custom Fields are created from code, and an existing field is
  updated when the code changes. (A fixtures JSON was tried and removed on
  2026-11-26: it is a second, silently divergent copy, and a malformed record
  aborted `bench install-app` at `sync_fixtures` after `after_install` had
  already done the real work.)
* an index that was "added by a patch" was absent on production once already,
  so indexes are re-asserted on every migrate instead of trusted.

Everything is idempotent: safe to run on a fresh site, an upgrade, or twice in a
row.
"""

from __future__ import annotations

import frappe

CUSTOM_FIELDS = (
	{
		"dt": "Employee Checkin",
		"fieldname": "biometric_method",
		"label": "Biometric Method",
		"fieldtype": "Select",
		"options": "\nFingerprint\nFace\nPalm\nCard\nPassword",
		"insert_after": "device_id",
		"read_only": 1,
		"module": "Attendance Ops",
	},
	{
		"dt": "Employee Checkin",
		"fieldname": "custom_attendance_site",
		"label": "Site",
		"fieldtype": "Link",
		"options": "Attendance Site",
		"insert_after": "biometric_method",
		"in_standard_filter": 1,
		"in_list_view": 1,
		"search_index": 1,
		"module": "Attendance Ops",
	},
	{
		"dt": "Employee Checkin",
		"fieldname": "custom_company",
		"label": "Attendance Company",
		"fieldtype": "Link",
		"options": "Company",
		"insert_after": "custom_attendance_site",
		"in_standard_filter": 1,
		"search_index": 1,
		"read_only": 1,
		"module": "Attendance Ops",
	},
	{
		"dt": "Employee Checkin",
		"fieldname": "custom_clock_suspect",
		"label": "Clock Suspect",
		"fieldtype": "Check",
		"insert_after": "custom_company",
		"read_only": 1,
		"module": "Attendance Ops",
	},
)

# (doctype, fields, index name). Composite indexes cannot be declared in a v16
# DocType JSON; the framework creates only single-column `search_index` ones.
INDEXES = (
	("Attendance Event", ["terminal", "status", "received_at"], "att_event_terminal_status_time"),
	("Attendance Event", ["kind", "status", "received_at"], "att_event_kind_status_time"),
	("Attendance Event", ["pin", "status"], "att_event_pin_status"),
	("Terminal Command", ["terminal", "state", "creation"], "tcmd_terminal_state_creation"),
	("Terminal Command", ["terminal", "generation", "state"], "tcmd_terminal_generation_state"),
	("Terminal User", ["terminal", "pin"], "tuser_terminal_pin"),
	("Terminal User", ["pin"], "tuser_pin"),
	("Terminal Health Log", ["terminal", "from_time"], "thl_terminal_from"),
	("Employee Biometric Template", ["employee", "modality", "active"], "ebt_employee_modality_active"),
)

# Indexes on HRMS tables that include our Custom Fields. They are created only
# after the field exists, so a fresh install cannot fail on a missing column.
CHECKIN_INDEXES = (
	("Employee Checkin", ["custom_attendance_site", "time"], "ec_site_time"),
	("Employee Checkin", ["custom_company", "time"], "ec_company_time"),
	("Employee Checkin", ["time", "employee", "custom_attendance_site"], "ec_time_employee_site"),
	("Employee Checkin", ["device_id", "time"], "ec_device_time"),
)


def after_install() -> None:
	ensure_schema()


def after_migrate() -> None:
	ensure_schema()


def ensure_schema() -> None:
	ensure_custom_fields()
	ensure_indexes()
	ensure_modality_codes()


def ensure_custom_fields() -> None:
	for spec in CUSTOM_FIELDS:
		name = f"{spec['dt']}-{spec['fieldname']}"
		if frappe.db.exists("Custom Field", name):
			# The code is the source of truth for the fields this app owns: a
			# label or option changed here must reach sites that already have the
			# field, otherwise a "fixture" only ever works on a fresh install.
			_sync_custom_field(name, spec)
			continue
		doc = frappe.get_doc({"doctype": "Custom Field", **spec})
		doc.insert(ignore_permissions=True)  # noqa: WA003 - install-time schema


def _sync_custom_field(name: str, spec: dict) -> None:
	field = frappe.db.get_value(
		"Custom Field", name, ("label", "options", "insert_after"), as_dict=True
	)
	if not field:
		return
	changed = {
		key: spec[key]
		for key in ("label", "options", "insert_after")
		if key in spec and field.get(key) != spec[key]
	}
	if changed:
		frappe.db.set_value("Custom Field", name, changed)  # noqa: WA003 - install-time schema


def ensure_indexes() -> None:
	for doctype, fields, name in INDEXES:
		_add_index(doctype, fields, name)
	for doctype, fields, name in CHECKIN_INDEXES:
		# A field-backed index can only exist after the Custom Field created the
		# column. Skip the pair if the column is not there yet.
		if all(frappe.db.has_column(doctype, field) for field in fields):
			_add_index(doctype, fields, name)


def ensure_modality_codes() -> None:
	"""Backfill the machine-readable modality codes once.

	``supported_biometrics`` is a display string. The old ``profile_of`` parsed
	it back into codes, which made a lossy presentation field the capability
	input; this column is that fact in its native form.
	"""
	if not frappe.db.has_column("Attendance Terminal", "modality_codes"):
		return
	rows = frappe.get_all(
		"Attendance Terminal",
		fields=["name", "modality_codes", "multibio_support", "supported_biometrics"],
		limit=0,
	)
	for row in rows:
		if (row.modality_codes or "").strip():
			continue
		codes = {
			index
			for index, value in enumerate((row.multibio_support or "").split(":"))
			if index in (1, 8, 9) and (value or "").strip() not in ("", "0")
		}
		if not codes:
			labels = (row.supported_biometrics or "").lower()
			codes = {code for code, name in ((1, "fingerprint"), (8, "palm"), (9, "face")) if name in labels}
		if not codes:
			# Every device in this fleet has a fingerprint reader.
			codes = {1}
		frappe.db.set_value(
			"Attendance Terminal",
			row.name,
			"modality_codes",
			",".join(str(code) for code in sorted(codes)),
			update_modified=False,
		)


def _add_index(doctype: str, fields: list[str], name: str) -> None:
	try:
		frappe.db.add_index(doctype, fields, name)
	except Exception:
		# A missing table during a partial install is not fatal; the next migrate
		# re-asserts the index.
		frappe.log_error(
			title="Attendance: index not created",
			message=f"{doctype} {fields} ({name})\n{frappe.get_traceback()}",
		)
