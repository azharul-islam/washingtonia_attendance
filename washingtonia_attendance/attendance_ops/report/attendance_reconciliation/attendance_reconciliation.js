// R-1: the daily reconciliation number. Defaults to today, one row per terminal.

frappe.query_reports["Attendance Reconciliation"] = {
	filters: [
		{
			fieldname: "day",
			label: __("Day"),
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
