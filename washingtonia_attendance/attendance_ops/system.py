"""Run a system job with the identity it actually needs.

Device requests are unauthenticated, so anything they enqueue runs as **Guest**
(`frappe.enqueue` captures `frappe.session.user`). Projection and reconciliation
write HR documents and must not depend on that. `Employee Checkin.time` is also
permlevel 1: a user without that level has the timestamp silently reset to
*now* on insert — a payroll bug, not a permission error.

The previous app solved this by calling `frappe.set_user("Administrator")` in
the HTTP renderer and never restoring it, which let a browser session escalate.
This context manager scopes the escalation to the job and always restores the
caller, so it is safe in a request too.
"""

from __future__ import annotations

from contextlib import contextmanager

import frappe

SYSTEM_USER = "Administrator"


@contextmanager
def as_system_user():
	previous = frappe.session.user
	if previous != SYSTEM_USER:
		frappe.set_user(SYSTEM_USER)
	try:
		yield
	finally:
		if previous != SYSTEM_USER:
			frappe.set_user(previous)
