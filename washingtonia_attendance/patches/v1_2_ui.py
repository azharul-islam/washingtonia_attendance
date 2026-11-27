"""Rename the operations page and keep the workspace's label in step.

The page record is a standard document, so the title the Desk shows comes from
the database, not only from the JSON. Set it once here; the workspace itself is
created from its JSON on migrate.
"""

import frappe


def execute() -> None:
	if frappe.db.exists("Page", "attendance-ops"):
		frappe.db.set_value("Page", "attendance-ops", "title", "Attendance", update_modified=False)
