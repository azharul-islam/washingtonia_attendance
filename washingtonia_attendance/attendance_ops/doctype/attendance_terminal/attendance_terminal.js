// Attendance Terminal form actions.
//
// One script, one fan-out endpoint. The previous build had two form scripts
// registering two buttons with the same label and different endpoints
// (push_missing vs push_templates), so the same click did different things
// depending on which script won. Everything here goes through api.py.

frappe.ui.form.on("Attendance Terminal", {
	refresh(frm) {
		if (frm.is_new()) return;

		if (frm.doc.disabled) {
			frm.dashboard.set_headline(
				__("This terminal is disabled: uploads are rejected and convergence is skipped."),
				"red"
			);
		} else if (!frm.doc.sync_users) {
			frm.dashboard.set_headline(
				__("User sync is off. Convergence will not push the employee roster to this terminal."),
				"orange"
			);
			frm.add_custom_button(__("Enable User Sync"), () => {
				frm.set_value("sync_users", 1);
				frm.save();
			});
		}

		const call = (action) =>
			frappe.call({
				method: "washingtonia_attendance.attendance_ops.api.terminal_action",
				args: { terminal: frm.doc.name, action },
				freeze: true,
				callback: (r) =>
					frappe.show_alert({
						message: __("{0}: {1} line(s) queued", [action, r.message.lines]),
						indicator: "green",
					}),
			});

		frm.add_custom_button(__("Reconcile Users"), () =>
			frappe.call({
				method: "washingtonia_attendance.attendance_ops.api.reconcile_now",
				args: { terminal: frm.doc.name },
				freeze: true,
				callback: (r) =>
					frappe.msgprint(
						__("{0} action(s) queued. {1}", [r.message.queued, (r.message.skipped || []).join("; ")])
					),
			})
		);

		frm.add_custom_button(__("Push Missing Templates"), () => push(frm, 0), __("Templates"));
		frm.add_custom_button(__("Force Re-push Templates"), () => push(frm, 1), __("Templates"));
		frm.add_custom_button(
			__("Pull Template…"),
			() =>
				frappe.prompt(
					[
						{ fieldname: "pin", fieldtype: "Data", label: __("PIN"), reqd: 1 },
						{
							fieldname: "modality",
							fieldtype: "Select",
							label: __("Biometric"),
							options: "Palm\nFingerprint\nFace",
							default: "Palm",
							reqd: 1,
						},
					],
					(values) => {
						const modality = { Palm: 8, Fingerprint: 1, Face: 9 }[values.modality] || 8;
						frappe.call({
							method: "washingtonia_attendance.attendance_ops.api.pull_template",
							args: { terminal: frm.doc.name, pin: values.pin, modality: modality },
							freeze: true,
							callback: (r) => {
								const out = r.message || {};
								frappe.show_alert({
									message: __("{0} template pull queued for PIN {1}", [out.modality || "", out.pin || ""]),
									indicator: "blue",
								});
							},
						});
					},
					__("Pull Template"),
					__("Queue")
				),
			__("Templates")
		);

		frm.add_custom_button(
			__("Re-provision Terminal"),
			() => {
				frappe.confirm(
					__(
						"Re-create every user on this terminal? Use only after a wipe or factory reset. " +
							"The observed roster is cleared, the device generation is bumped, and a full resync is requested. " +
							"Templates follow each profile's ack automatically."
					),
					() => {
						frappe.call({
							method: "washingtonia_attendance.attendance_ops.api.reprovision",
							args: { terminal: frm.doc.name },
							freeze: true,
							callback: (r) => {
								const out = r.message || {};
								frappe.show_alert({
									message: __("{0} user profile(s) queued; generation {1}", [out.queued || 0, out.generation]),
									indicator: "orange",
								});
							},
						});
					}
				);
			},
			__("Recovery")
		);

		frm.add_custom_button(__("Set Clock"), () => call("set_clock"), __("Device"));
		frm.add_custom_button(__("Refresh Info"), () => call("info"), __("Device"));
		frm.add_custom_button(__("Replay Backlog"), () => call("check"), __("Device"));
		frm.add_custom_button(__("Restart"), () => call("reboot"), __("Device"));
	},
});

function push(frm, force) {
	const question = force
		? __(
				"Re-send every stored template even if a previous line was acknowledged? " +
					"Use this only when the device lost its templates."
		  )
		: __("Queue the templates this terminal has not claimed or captured yet?");
	frappe.confirm(question, () => {
		frappe.call({
			method: "washingtonia_attendance.attendance_ops.api.push_templates",
			args: { terminal: frm.doc.name, force: force },
			freeze: true,
			callback: (r) => {
				const out = r.message || {};
				frappe.show_alert({
					message: __("{0} template(s) queued, {1} deferred", [out.queued || 0, out.deferred || 0]),
					indicator: out.deferred ? "orange" : "green",
				});
			},
		});
	});
}
