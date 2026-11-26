// R-3: fleet health and uptime. Defaults to the last 7 days.

frappe.query_reports["Fleet Health"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -7),
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			reqd: 1,
			default: frappe.datetime.get_today(),
		},
		{
			fieldname: "site",
			label: __("Site"),
			fieldtype: "Link",
			options: "Attendance Site",
		},
	],
};
