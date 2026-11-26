import frappe
from frappe.model.document import Document


class TerminalCommand(Document):
	"""One wire line. State is graded from the device's own acknowledgement.

	A batch is complete when every line is terminal (acked/unsupported/skipped/
	failed). There is no batch-level "Success": that abstraction is what hid a
	rejected palm template inside a two-device clone.
	"""
