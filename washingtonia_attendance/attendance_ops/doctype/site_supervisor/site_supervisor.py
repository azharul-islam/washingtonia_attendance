from frappe.model.document import Document


class SiteSupervisor(Document):
	# Row-level validation lives on Attendance Site: uniqueness and the single
	# primary are properties of the table, not of one row.
	pass
