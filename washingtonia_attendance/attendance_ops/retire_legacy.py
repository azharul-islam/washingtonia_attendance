"""One-off tools for retiring the legacy biometric app.

Run before `bench uninstall-app biometric_integration`:

    bench --site <site> execute \
      "frappe.get_attr('washingtonia_attendance.attendance_ops.retire_legacy.run')()"

`run()` removes the fork's `Employee Checkin.device_id` Property Setters (they
point at a table the uninstall drops) and exports its doctypes to
private/files/legacy-biometric-<ts>/, one JSON file per doctype plus a manifest.

`import_templates()` carries the fork's captured templates into
`Employee Biometric Template`; run it after the terminals exist and before the
uninstall. It is separate from `run()` because the import needs a registered
`Attendance Terminal` for `source_terminal`.

The export is a convenience, not the safety net — the pre-uninstall
`bench backup --with-files` is. Rollback is: reinstall the pinned fork
(`reference/upstream/biometric_integration@e497665`), restore the backup, then
re-import these files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import frappe

LEGACY_DOCTYPES = (
	"Attendance Device",
	"Attendance Device User",
	"Attendance Device Command",
	"Attendance Punch",
	"Attendance Device Log",
)
LEGACY_SINGLES = ("Attendance Integration Settings",)

# The fork wrote one JSON blob per user to a private file:
#   {"version": 2, "biometrics": [{no, index, type, majorver, minorver,
#                                  format, valid, duress, tmp}]}
# `tmp` is the base64 template exactly as the terminal reported it, so it can be
# carried into Employee Biometric Template without touching the device.
LEGACY_ENROL_FIELD = "zkteco_enroll_data"

# The fork made Employee Checkin.device_id a Link to Attendance Device through
# Property Setters whose `module` is NULL, so uninstall does not remove them.
# Left behind, they point at a dropped table and every check-in insert fails.
CHECKIN_DEVICE_PROPERTY_SETTERS = (
	"Employee Checkin-device_id-fieldtype",
	"Employee Checkin-device_id-options",
)


def cleanup_checkin_device_link() -> None:
	"""Restore the standard Data field before the old app is uninstalled."""
	for name in CHECKIN_DEVICE_PROPERTY_SETTERS:
		if frappe.db.exists("Property Setter", name):
			frappe.delete_doc("Property Setter", name, ignore_permissions=True, force=True)  # noqa: WA003 - cutover tool
	frappe.clear_cache(doctype="Employee Checkin")


def import_templates() -> dict:
	"""Carry the legacy app's captured templates into Employee Biometric Template.

	The fork stored one JSON per user in a private file. That file is the only
	copy of a finger once the app (and its table) is gone, and a terminal that is
	wiped loses the device-side copy too, so read it before the uninstall.

	The import goes through `identity.observe_template`, so checksum, private
	File, modality and the active/superseded rule are the same as a live capture.
	"""
	from . import identity

	if not frappe.db.exists("DocType", "Attendance Device User"):
		return {"imported": 0, "skipped": 0, "reason": "legacy app is not installed"}

	terminals = frappe.get_all("Attendance Terminal", pluck="name")
	imported = skipped = 0
	for row in frappe.get_all(
		"Attendance Device User",
		fields=["name", "user_id", "employee", LEGACY_ENROL_FIELD],
	):
		path = (row.get(LEGACY_ENROL_FIELD) or "").strip()
		if not path or not row.employee:
			continue
		try:
			payload = json.loads(_read_private_file(path).decode())
		except (OSError, ValueError, UnicodeDecodeError):
			skipped += 1
			continue
		terminal = _serial_in_path(path, terminals)
		received_at = frappe.utils.now_datetime()
		for bio in payload.get("biometrics") or ():
			event = frappe._dict(
				pin=str(row.user_id),
				received_at=received_at,
				payload={
					"modality": int(bio.get("type") or 1),
					"slot": int(bio.get("no") or 0),
					"index": int(bio.get("index") or 0),
					"major": int(bio.get("majorver") or 0),
					"minor": int(bio.get("minorver") or 0),
					"format": int(bio.get("format") or 0),
					"valid": int(bio["valid"]) if bio.get("valid") is not None else 1,
					"duress": int(bio.get("duress") or 0),
					"tmp": bio.get("tmp") or "",
				},
			)
			try:
				identity.observe_template(terminal, event)
			except identity.TemplateRejected as exc:
				frappe.log_error(
					title="Attendance: legacy template not imported",
					message=f"PIN {row.user_id}: {exc}",
				)
				skipped += 1
			else:
				imported += 1
	frappe.db.commit()  # noqa: WA008 - standalone cutover script
	return {"imported": imported, "skipped": skipped}


def _read_private_file(url: str) -> bytes:
	"""Resolve a stored `/private/files/...` URL to its bytes."""
	return Path(frappe.get_site_path("private", "files", os.path.basename(url))).read_bytes()


def _serial_in_path(url: str, terminals: list[str]) -> str | None:
	"""The device serial appears in the legacy filename: `..._<serial><hash>.bin`."""
	base = os.path.basename(url)
	for serial in sorted(terminals, key=len, reverse=True):
		if serial in base:
			return serial
	return None


def run() -> dict:
	cleanup_checkin_device_link()
	timestamp = (frappe.utils.now_datetime()).strftime("%Y%m%d-%H%M%S")
	directory = Path(frappe.get_site_path("private", "files")) / f"legacy-biometric-{timestamp}"
	directory.mkdir(parents=True, exist_ok=True)

	counts: dict[str, int] = {}
	for doctype in LEGACY_DOCTYPES:
		if not frappe.db.exists("DocType", doctype):
			continue
		rows = frappe.get_all(doctype, fields=["*"], limit=0)
		(directory / f"{frappe.scrub(doctype)}.json").write_text(
			json.dumps(rows, indent=1, default=str) + "\n"
		)
		counts[doctype] = len(rows)

	for doctype in LEGACY_SINGLES:
		if not frappe.db.exists("DocType", doctype):
			continue
		doc = frappe.get_doc(doctype)
		(directory / f"{frappe.scrub(doctype)}.json").write_text(
			json.dumps(doc.as_dict(), indent=1, default=str) + "\n"
		)
		counts[doctype] = 1

	manifest = {
		"exported_on": frappe.utils.now(),
		"site": frappe.local.site,
		"counts": counts,
		"rollback": (
			"Reinstall biometric_integration at e497665 from "
			"reference/upstream/biometric_integration@e497665, restore the backup taken "
			"immediately before uninstall, then re-import these files."
		),
	}
	(directory / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
	print(json.dumps({"path": str(directory), **manifest}, indent=1))
	return {"path": str(directory), "counts": counts}
