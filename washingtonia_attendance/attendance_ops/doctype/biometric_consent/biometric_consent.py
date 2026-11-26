import frappe
from frappe.model.document import Document


class BiometricConsent(Document):
	def validate(self):
		if self.withdrawn_on and self.consent_on and self.withdrawn_on < self.consent_on:
			frappe.throw("Withdrawal cannot predate consent.")
