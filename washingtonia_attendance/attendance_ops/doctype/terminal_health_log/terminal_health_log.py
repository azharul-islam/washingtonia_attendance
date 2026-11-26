import frappe
from frappe.model.document import Document


class TerminalHealthLog(Document):
	"""One row per health transition, not per sample.

	A five-minute check would write 288 rows per terminal per day; a transition
	ledger answers "how long was it down?" with a handful of rows.
	"""
