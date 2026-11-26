// R-6: who punched recently, per site, and who is assumed in.
// The window is part of the answer: a 12-hour window is not "on site".

frappe.query_reports["Site Presence"] = {
	filters: [
		{
			fieldname: "site",
			label: __("Site"),
			fieldtype: "Link",
			options: "Attendance Site",
		},
		{
			fieldname: "window_hours",
			label: __("Window (hours)"),
			fieldtype: "Int",
			default: 12,
			reqd: 1,
			description: __("Check-ins counted from this many hours ago until now."),
		},
	],
};
