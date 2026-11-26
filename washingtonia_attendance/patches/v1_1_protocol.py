"""Move the ledger to typed ops and a device generation.

The new model ignores claims from an older generation. Setting every terminal
to generation 2 here is deliberate: the first convergence after deploy
re-asserts every user and template once, instead of trusting acknowledgements
produced by the old "an ack is the device state" model. On this fleet that is a
handful of idempotent lines — the cheapest end-to-end proof of the new path.

Historical command rows keep generation 1 and get a best-effort ``op``, so the
ledger stays readable without pretending those acks are current.
"""

from __future__ import annotations

import frappe

# The old free-string kind → typed op. Values are the Op enum's values; this
# patch cannot import the app module during an upgrade that may be mid-deploy,
# so the mapping is written out rather than derived.
KIND_OP = {
	"Update User": "upsert_user",
	"Enroll User": "upsert_user",
	"Create Admin": "upsert_user",
	"Update Admin": "upsert_user",
	"Delete User": "delete_user",
	"Push Template": "put_template",
	"Pull Palm": "query_biodata",
	"Pull Fingerprint": "query_biodata",
	"Pull Finger": "query_biodata",
	"Pull Face": "query_biodata",
	"Pull From Device": "check",
	"Refresh Info": "info",
	"Info": "info",
	"Check": "check",
	"Replay Backlog": "check",
	"Set Clock": "set_clock",
	"Restart": "reboot",
	"Reboot": "reboot",
	"Unlock Door": "unlock",
	"Unlock": "unlock",
}


def execute() -> None:
	if not frappe.db.has_column("Attendance Terminal", "device_generation"):
		return

	for kind, op in KIND_OP.items():
		frappe.db.sql(  # noqa: WA001 - set-based backfill of a display column
			"""update `tabTerminal Command` set op = %s
			   where (op is null or op = '') and kind = %s""",
			(op, kind),
		)

	# History belongs to the previous model. Do not let it claim anything.
	frappe.db.sql(  # noqa: WA001 - one set-based backfill
		"update `tabTerminal Command` set generation = 1 where generation is null or generation = 0"
	)

	# One re-assert of the whole fleet after the switch.
	frappe.db.sql(  # noqa: WA001 - one set-based backfill
		"update `tabAttendance Terminal` set device_generation = 2 where device_generation is null or device_generation < 2"
	)

	if frappe.db.exists("DocType", "Attendance Settings"):
		# A Single has no table of its own; has_column would raise TableMissing.
		if not frappe.db.get_single_value("Attendance Settings", "template_reassert_days"):
			frappe.db.set_single_value("Attendance Settings", "template_reassert_days", 7)
