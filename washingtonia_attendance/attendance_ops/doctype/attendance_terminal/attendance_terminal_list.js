frappe.listview_settings["Attendance Terminal"] = {
	add_fields: ["health_status", "last_contact", "held_events", "pending_commands"],
	get_indicator(doc) {
		const map = {
			Healthy: ["Healthy", "green", "health_status,=,Healthy"],
			Warning: ["Warning", "orange", "health_status,=,Warning"],
			Offline: ["Offline", "red", "health_status,=,Offline"],
		};
		return map[doc.health_status] || ["Unknown", "grey", "health_status,=,Unknown"];
	},
};
