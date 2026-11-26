import frappe
from frappe.model.document import Document


class EmployeeBiometricTemplate(Document):
	def validate(self):
		# One active template per employee/modality/slot/template; a re-capture
		# supersedes rather than overwrites, so history and retention survive.
		# The template index is part of the key: a finger or a face slot can hold
		# several templates, and omitting it deactivates the earlier ones.
		other = frappe.db.get_value(
			"Employee Biometric Template",
			{
				"employee": self.employee,
				"modality": self.modality,
				"finger_index": self.finger_index or 0,
				"template_index": self.template_index or 0,
				"active": 1,
				"name": ("!=", self.name),
			},
			"name",
		)
		if other:
			frappe.db.set_value("Employee Biometric Template", other, "active", 0, update_modified=False)
