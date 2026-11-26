// R-5: everything waiting for a human, newest first. Defaults to the last 7 days.

frappe.query_reports["Attendance Exceptions"] = {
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
		{
			fieldname: "terminal",
			label: __("Terminal"),
			fieldtype: "Link",
			options: "Attendance Terminal",
			get_query: () => {
				const site = frappe.query_report.get_filter_value("site");
				return site ? { filters: { site } } : {};
			},
		},
	],
};
