app_name = "washingtonia_attendance"
app_title = "Attendance Gateway"
app_publisher = "Washingtonia Nursery"
app_description = "ZKTeco push-protocol attendance, with an append-only event log"
app_email = ""  # contact through the repository issues
app_license = "MIT"

# Fail install fast if the HR doctypes this app writes are absent.
required_apps = ["frappe/erpnext", "frappe/hrms"]

# The device endpoint is served in-app at /iclock/* (and the legacy
# /wa-iclock/* alias). No nginx rewrite, location or rate-limit zone is
# required; the app owns the whole prefix.
page_renderer = ["washingtonia_attendance.attendance_ops.render.IClockRenderer"]

add_to_apps_screen = [
	{
		"name": "washingtonia_attendance",
		"title": "Attendance",
		"route": "/desk/attendance-terminal",
	}
]

after_install = "washingtonia_attendance.attendance_ops.setup.after_install"
after_migrate = "washingtonia_attendance.attendance_ops.setup.after_migrate"

scheduler_events = {
	"cron": {
		# Projection is normally enqueued by ingest itself; this is the safety
		# net that makes a failed background job self-heal without a human.
		"*/5 * * * *": [
			"washingtonia_attendance.attendance_ops.project.drain",
			"washingtonia_attendance.attendance_ops.health.check",
		],
	},
	"hourly": [
		"washingtonia_attendance.attendance_ops.project.retry_held",
	],
	"daily": [
		"washingtonia_attendance.attendance_ops.project.purge_applied",
		"washingtonia_attendance.attendance_ops.project.purge_commands",
		"washingtonia_attendance.attendance_ops.reconcile.nightly",
		"washingtonia_attendance.attendance_ops.digest.daily",
	],
}

# Terminal form buttons live in the doctype's own JS. There is no second
# `doctype_js` copy: two scripts registered the same "Push Missing Templates"
# label against two different endpoints.

# One writable identity store: Employee.attendance_device_id. Editing it is the
# only way a PIN changes hands, so there is no second field to fall out of sync.
doc_events = {
	"Employee": {
		"validate": "washingtonia_attendance.attendance_ops.identity.validate_employee",
		"on_update": "washingtonia_attendance.attendance_ops.identity.on_employee_update",
	}
}

# No `fixtures`. The four Custom Fields on Employee Checkin are created and
# updated by attendance_ops.setup.ensure_schema() on install and on every
# migrate. A fixture file is a second, silently divergent copy of the same
# schema: on 2026-11-26 a hand-written record without a `doctype` key aborted
# `bench install-app` at sync_fixtures, after `after_install` had already done
# the real work. One source of truth, no import step.
