import frappe
from frappe.model.document import Document


class TerminalUser(Document):
	def before_insert(self):
		if not self.record_key:
			self.record_key = f"{self.terminal}:{self.pin}"

	def validate(self):
		self.display_name = self.device_name or self.employee_name or self.pin
