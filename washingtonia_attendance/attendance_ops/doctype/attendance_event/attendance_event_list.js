frappe.listview_settings["Attendance Event"] = {
	add_fields: ["status", "kind", "pin", "reason", "attempts", "terminal", "site"],
	get_indicator(doc) {
		const map = {
			held: ["Held", "orange", "status,=,held"],
			applied: ["Applied", "green", "status,=,applied"],
			ignored: ["Ignored", "grey", "status,=,ignored"],
			unparsed: ["Unparsed", "red", "status,=,unparsed"],
			recorded: ["Recorded", "blue", "status,=,recorded"],
		};
		return map[doc.status] || ["Recorded", "blue", ""];
	},
	onload(listview) {
		listview.page.add_action_item(__("Map PIN to Employee"), () => {
			const rows = listview.get_checked_items();
			const pins = [...new Set(rows.map((row) => row.pin).filter(Boolean))];
			if (pins.length !== 1) {
				frappe.msgprint(__("Select events for exactly one PIN."));
				return;
			}
			frappe.prompt(
				[
					{
						fieldname: "employee",
						fieldtype: "Link",
						options: "Employee",
						label: __("Employee"),
						reqd: 1,
						get_query: () => ({ filters: { status: "Active" } }),
					},
				],
				(values) =>
					frappe.call({
						method: "washingtonia_attendance.attendance_ops.api.map_pin",
						args: { pin: pins[0], employee: values.employee },
						freeze: true,
						callback: (r) => {
							frappe.show_alert({
								message: __("PIN {0} mapped; {1} waiting punch(es) replayed.", [pins[0], r.message.replayed]),
								indicator: "green",
							});
							listview.refresh();
						},
					}),
				__("Map PIN {0}", [pins[0]]),
				__("Map and replay")
			);
		});

		listview.page.add_action_item(__("Retire PIN"), () => {
			const rows = listview.get_checked_items();
			const pins = [...new Set(rows.map((row) => row.pin).filter(Boolean))];
			if (pins.length !== 1) {
				frappe.msgprint(__("Select events for exactly one PIN."));
				return;
			}
			frappe.prompt(
				[{ fieldname: "reason", fieldtype: "Data", label: __("Reason"), reqd: 1 }],
				(values) =>
					frappe.call({
						method: "washingtonia_attendance.attendance_ops.api.retire_pin",
						args: { terminal: rows[0].terminal, pin: pins[0], reason: values.reason },
						freeze: true,
						callback: (r) =>
							frappe.show_alert({
								message: __("PIN {0} queued for removal ({1})", [pins[0], r.message.batch]),
								indicator: "orange",
							}),
					}),
				__("Retire PIN {0}", [pins[0]]),
				__("Retire")
			);
		});

		listview.page.add_action_item(__("Retry Selected"), () => {
			const rows = listview.get_checked_items();
			rows.forEach((row) => {
				if (row.pin) {
					frappe.call({
						method: "washingtonia_attendance.attendance_ops.api.replay_pin",
						args: { pin: row.pin },
					});
				}
			});
			frappe.show_alert({ message: __("Replay requested."), indicator: "blue" });
		});
	},
};
