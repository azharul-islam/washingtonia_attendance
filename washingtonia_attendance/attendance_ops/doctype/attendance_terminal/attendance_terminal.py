import frappe
from frappe.model.document import Document


class AttendanceTerminal(Document):
	def after_insert(self):
		self._schedule_reconcile()

	def on_update(self):
		if self.has_value_changed("site"):
			self._schedule_reconcile()

	def on_trash(self):
		# Events and commands are history; deleting the terminal would orphan
		# them and break the punch → check-in → payroll audit chain. Disable it.
		linked = (
			frappe.db.exists("Attendance Event", {"terminal": self.name})
			or frappe.db.exists("Terminal Command", {"terminal": self.name})
			or frappe.db.exists("Terminal Health Log", {"terminal": self.name})
		)
		if linked:
			frappe.throw(
				"Disable this terminal instead of deleting it: its events and commands "
				"are part of the attendance audit trail."
			)

	def _schedule_reconcile(self):
		# After commit, so the worker sees this row.
		frappe.enqueue(
			"washingtonia_attendance.attendance_ops.reconcile.run",
			queue="long",
			terminal=self.name,
			enqueue_after_commit=True,
			timeout=1800,
		)
