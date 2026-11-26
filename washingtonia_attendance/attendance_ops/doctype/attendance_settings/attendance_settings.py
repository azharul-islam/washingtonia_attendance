import frappe
from frappe.model.document import Document


class AttendanceSettings(Document):
	def validate(self):
		# Preflight instead of a silent trap: if any shift expects the device's
		# IN/OUT flag and we are not writing it, every punch would be rejected at
		# attendance time. Say so now, on the settings form, not at payroll.
		if (self.punch_state_policy or "Ignore") == "Record":
			return
		strict = frappe.get_all(
			"Shift Type",
			filters={"determine_check_in_and_check_out": "Strictly based on Log Type in Employee Checkin"},
			pluck="name",
			limit=5,
		)
		if strict:
			frappe.msgprint(
				"These Shift Types calculate hours from the log type, but Punch State is "
				f"set to Ignore: {', '.join(strict)}. Check-ins will arrive without IN/OUT "
				"and attendance will fail. Either set Punch State to Record or change the "
				"shift calculation.",
				title="Shift configuration does not match check-ins",
				indicator="orange",
			)
