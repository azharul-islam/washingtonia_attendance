import frappe
from frappe import _
from frappe.model.document import Document

SHIFT_LOCATION = "Shift Location"


class AttendanceSite(Document):
	"""The single site master: every terminal, punch and roster row points here.

	`Attendance Site` is deliberately promoted rather than shadowed by a second
	`Project Site` doctype. `project` is an optional link, because a workplace
	(the nursery, the head office) exists without a project.

	Geo lives here and only here. The native HRMS `Shift Location` is derived
	from the map pin so `Shift Assignment` and the roster API have a location to
	point at; nothing writes coordinates into two places.
	"""

	def validate(self):
		self.validate_lifecycle()
		self.validate_supervisors()
		self.sync_shift_location()

	def validate_lifecycle(self):
		if self.active_from and self.active_to and self.active_from > self.active_to:
			frappe.throw(_("Active From cannot be after Active To."))
		if self.enforce_geofence and (self.latitude is None or self.longitude is None):
			frappe.throw(_("Set the map pin before enforcing the geofence."))

	def validate_supervisors(self):
		seen = set()
		primary = 0
		for row in self.supervisors:
			if not row.user:
				continue
			if row.user in seen:
				frappe.throw(_("Supervisor {0} appears twice.").format(row.user))
			seen.add(row.user)
			if row.from_date and row.to_date and row.from_date > row.to_date:
				frappe.throw(
					_("Supervisor {0}: From Date cannot be after To Date.").format(row.user)
				)
			primary += 1 if row.primary else 0
		if primary > 1:
			frappe.throw(_("Only one supervisor can be primary."))

	def sync_shift_location(self):
		"""Create or align the HRMS `Shift Location` named after this site.

		The site name is the location name. A rename leaves the old location in
		place because historical `Shift Assignment` rows point at it; the site
		gets a new one for future assignments.
		"""
		if self.latitude is None or self.longitude is None:
			return
		values = {
			"location_name": self.site_name,
			"latitude": self.latitude,
			"longitude": self.longitude,
			"checkin_radius": self.geofence_radius_m or 150,
		}
		if frappe.db.exists(SHIFT_LOCATION, self.site_name):
			location = frappe.get_doc(SHIFT_LOCATION, self.site_name)
			location.update(values)
			location.save(ignore_permissions=True)  # noqa: WA003 - derived record
		else:
			location = frappe.get_doc({"doctype": SHIFT_LOCATION, **values})
			location.insert(ignore_permissions=True)  # noqa: WA003 - derived record
		self.shift_location = location.name
