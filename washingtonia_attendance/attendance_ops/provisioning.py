"""Bulk enrolment: paste a roster, preview it, then apply that same plan.

The shape is deliberately four steps — parse, preview, apply, push — because the
18-person day is the first real test of this app, and a mistake there is 18 wrong
PINs on two devices.

Two rules learned from the adversarial review:

* preview and apply are the **same computation**, so what the operator approves
  is what happens (the previous Apply reparsed the raw text and disagreed with
  the preview);
* an existing employee's PIN is never changed implicitly. A blank PIN on a known
  person means "keep theirs".
"""

from __future__ import annotations

import frappe
from frappe.utils import getdate, nowdate

from . import identity, reconcile

NAME, PIN, GENDER, DOB = "name", "pin", "gender", "dob"
GENDER_ALIASES = {"m": "Male", "male": "Male", "f": "Female", "female": "Female"}


def parse_rows(text: str) -> list[dict]:
	rows: list[dict] = []
	for line in (text or "").splitlines():
		line = line.strip()
		if not line or line.startswith("#"):
			continue
		parts = [part.strip() for part in (line.split("\t") if "\t" in line else line.split(","))]
		if not parts or not parts[0]:
			continue
		rows.append(
			{
				NAME: _clean(parts[0]),
				PIN: _clean(parts[1]) if len(parts) > 1 and parts[1] else "",
				GENDER: _clean(parts[2]) if len(parts) > 2 else "",
				DOB: _clean(parts[3]) if len(parts) > 3 else "",
			}
		)
	return rows


def _clean(value: str) -> str:
	"""A pasted cell can contain a control character; a wire line cannot."""
	return str(value or "").replace("\t", " ").replace("\n", " ").replace("\r", " ").strip()


def next_free_pin() -> str:
	"""First numeric PIN not used by an employee and not seen on a terminal."""
	used = _used_pins()
	candidate = 1
	while candidate in used:
		candidate += 1
	return str(candidate)


def _used_pins() -> set[int]:
	used: set[int] = set()
	for table, field in (("Employee", "attendance_device_id"), ("Terminal User", "pin")):
		for value in frappe.get_all(table, pluck=field, limit=10000):
			text = str(value or "").strip()
			if text.isdigit():
				used.add(int(text))
	if frappe.db.has_column("Attendance Terminal", "admin_pins"):
		for value in frappe.get_all("Attendance Terminal", pluck="admin_pins", limit=1000):
			for part in str(value or "").split(","):
				text = part.strip()
				if text.isdigit():
					used.add(int(text))
	return used


def preview(rows: list[dict], terminals: list[str]) -> dict:
	"""Classify every row without writing anything.

	``create`` / ``link`` / ``change_pin`` / ``conflict`` are the only outcomes;
	each carries the PIN that Apply will use.
	"""
	employee_pins = {
		str(row.attendance_device_id).strip(): row
		for row in frappe.get_all(
			"Employee",
			filters={"attendance_device_id": ("is", "set")},
			fields=["name", "employee_name", "attendance_device_id"],
			limit=10000,
		)
	}
	admin_pins = {
		str(pin).strip()
		for pin in frappe.get_all(
			"Terminal User",
			filters={"privilege": ("in", ["Admin", "Super Admin"]), "pin": ("is", "set")},
			pluck="pin",
			limit=10000,
		)
	}
	used = _used_pins()
	next_pin = int(next_free_pin())
	result = []

	for row in rows:
		name = row[NAME]
		matches = frappe.get_all(
			"Employee",
			filters={"employee_name": name},
			fields=["name", "employee_name", "attendance_device_id"],
			limit=2,
		)
		existing = matches[0] if len(matches) == 1 else None
		requested = row[PIN]

		if len(matches) > 1:
			# Two people with the same name is not rare in a nursery roster, and
			# linking the wrong one moves someone else's PIN. Refuse to guess.
			pin = requested or _allocate(next_pin, used)
			status = "conflict"
			reason = f"{len(matches)} employees are named {name}; use a unique name or map the PIN directly"
		elif existing and not requested:
			pin = str(existing.attendance_device_id or "").strip()
			if pin:
				status = "link"
			else:
				pin = _allocate(next_pin, used)
				next_pin = int(pin) + 1
				used.add(int(pin))
				status = "assign_pin"
		elif requested:
			pin = requested
			if existing and str(existing.attendance_device_id or "").strip() != pin:
				status = "change_pin"
			else:
				status = "link" if existing else "create"
		else:
			pin = _allocate(next_pin, used)
			next_pin = int(pin) + 1
			used.add(int(pin))
			status = "create"

		if len(matches) <= 1:
			reason = ""
			if not pin.isdigit():
				status, reason = "conflict", "PIN must be numeric"
			elif pin in admin_pins:
				status, reason = "conflict", f"PIN {pin} is a terminal administrator"
			elif pin in employee_pins and (not existing or employee_pins[pin].name != existing.name):
				status, reason = "conflict", f"PIN {pin} already belongs to {employee_pins[pin].employee_name}"
			elif status == "change_pin":
				reason = f"changes {existing.employee_name} from PIN {existing.attendance_device_id} to {pin}"
			elif status == "assign_pin":
				reason = f"assigns PIN {pin} to existing employee {existing.employee_name}"

		result.append(
			{
				"name": name,
				"pin": pin,
				"status": status,
				"reason": reason,
				"employee": existing.name if existing else "",
				"gender": row[GENDER],
				"date_of_birth": row[DOB],
				"missing": _missing_fields(row),
			}
		)
	return {"rows": result, "terminals": _terminal_labels(terminals)}


def _allocate(next_pin: int, used: set[int]) -> str:
	while next_pin in used:
		next_pin += 1
	return str(next_pin)


def _missing_fields(row: dict) -> list[str]:
	missing = []
	gender = GENDER_ALIASES.get((row[GENDER] or "").lower(), row[GENDER] or "")
	if not gender or not frappe.db.exists("Gender", gender):
		missing.append("gender")
	if not row[DOB]:
		missing.append("date_of_birth")
	return missing


def apply(rows: list[dict], terminals: list[str], company: str | None = None) -> dict:
	"""Create or link employees exactly as previewed, then reconcile terminals."""
	plan = preview(rows, terminals)["rows"]
	created, linked, skipped, problems = [], [], [], []

	for row in plan:
		if row["status"] == "conflict":
			skipped.append(f"{row['name']}: {row['reason']}")
			continue
		frappe.db.savepoint("attendance_provision")
		try:
			employee = _apply_row(row, company)
		except Exception as exc:
			# Roll back only this person; the rest of the morning continues.
			frappe.db.rollback(save_point="attendance_provision")
			problems.append(f"{row['name']}: {exc}")
			continue
		(created if not row["employee"] else linked).append(employee)

	for terminal in terminals:
		try:
			# Selecting a terminal in the provisioning UI is the operator saying
			# "this unit is in service": enable roster sync before reconciling.
			if not frappe.db.get_value("Attendance Terminal", terminal, "sync_users"):
				frappe.db.set_value("Attendance Terminal", terminal, "sync_users", 1, update_modified=False)
			reconcile.run(terminal)
		except Exception as exc:
			problems.append(f"{terminal}: reconcile failed: {exc}")

	return {
		"created": len(created),
		"linked": len(linked),
		"skipped": skipped,
		"problems": problems,
		"employees": created + linked,
	}


def _apply_row(row: dict, company: str | None) -> str:
	name = row["name"]
	pin = row["pin"]

	if row["employee"]:
		# ``assign_pin`` is an existing employee with no PIN: preview allocated
		# one, and apply must write it. Returning early here is what made the
		# preview a lie.
		if row["status"] in ("change_pin", "assign_pin"):
			identity.map_pin(pin, row["employee"])
		return row["employee"]

	parts = name.split(None, 1)
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": parts[0],
			"last_name": parts[1] if len(parts) > 1 else "",
			"employee_name": name,
			"company": company or _default_company(),
			"status": "Active",
			"attendance_device_id": pin,
			"date_of_joining": nowdate(),
		}
	)
	incomplete = False
	gender = GENDER_ALIASES.get(str(row.get("gender") or "").lower(), str(row.get("gender") or ""))
	if gender and frappe.db.exists("Gender", gender):
		doc.gender = gender
	else:
		incomplete = True
	if row.get("date_of_birth"):
		try:
			doc.date_of_birth = getdate(row["date_of_birth"])
		except (TypeError, ValueError):  # noqa: WA005 - blank DOB is acceptable
			incomplete = True
	else:
		incomplete = True
	# HR Settings may mandate gender/DOB. Enrolment must not stop for that; the
	# gap is reported so HR can complete the record before payroll.
	doc.insert(ignore_mandatory=incomplete)
	return doc.name


def _default_company() -> str | None:
	return (
		frappe.defaults.get_user_default("Company")
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or (frappe.get_all("Company", limit=1, pluck="name") or [None])[0]
	)


def roster(terminals: list[str]) -> dict:
	"""Per person × terminal: is the profile there, and did the credentials land?"""
	rows = []
	employees = frappe.get_all(
		"Employee",
		filters={"status": "Active", "attendance_device_id": ("is", "set")},
		fields=["name", "employee_name", "attendance_device_id"],
		order_by="employee_name asc",
		limit=5000,
	)
	for employee in employees:
		pin = str(employee.attendance_device_id).strip()
		cells = {}
		for terminal in terminals:
			user = frappe.db.get_value(
				"Terminal User", {"terminal": terminal, "pin": pin}, ["name", "device_name"], as_dict=True
			)
			pending = frappe.db.count(
				"Terminal Command",
				{"terminal": terminal, "pin": pin, "state": ("in", ["queued", "sent"])},
			)
			failed = frappe.db.count(
				"Terminal Command",
				{"terminal": terminal, "pin": pin, "state": ("in", ["failed", "dead", "unsupported"])},
			)
			cells[terminal] = {
				"present": bool(user),
				"name": (user.device_name if user else "") or "",
				"pending": pending,
				"failed": failed,
			}
		rows.append(
			{
				"employee": employee.name,
				"employee_name": employee.employee_name,
				"pin": pin,
				"terminals": cells,
			}
		)
	return {"terminals": _terminal_labels(terminals), "rows": rows}


def _terminal_labels(terminals: list[str]) -> list[dict]:
	if not terminals:
		return []
	return [
		{"name": row.name, "label": row.terminal_name or row.name}
		for row in frappe.get_all(
			"Attendance Terminal", filters={"name": ("in", terminals)}, fields=["name", "terminal_name"]
		)
	]
