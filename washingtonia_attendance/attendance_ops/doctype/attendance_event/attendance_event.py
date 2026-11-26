import frappe
from frappe.model.document import Document

# What the terminal said. These never change after insert; status/reason are
# bookkeeping and may.
FACT_FIELDS = (
	"terminal",
	"site",
	"kind",
	"pin",
	"punch_state",
	"verify",
	"device_time",
	"payload",
	"raw",
)


class AttendanceEvent(Document):
	"""Append-only record of one observation.

	Immutability is enforced here rather than by convention: if a later decision
	needs to differ, it is a new event or a status change, never a rewrite of
	what the device reported.
	"""

	def validate(self):
		if self.is_new():
			return
		before = self.get_doc_before_save()
		if not before:
			return
		changed = [field for field in FACT_FIELDS if before.get(field) != self.get(field)]
		if changed:
			frappe.throw(f"Attendance Event is append-only; cannot change {', '.join(changed)}.")
