// The operator's view: who punched just now, adding people, and device health.
// The raw records (event log, command ledger, consent forms) live under
// Advanced, for the people who debug the gateway, not for daily work.

frappe.pages["attendance-ops"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Attendance"),
		single_column: true,
	});

	const state = {
		tab: "punches",
		terminals: [],
		sites: [],
		company: "",
		rows: [],
		timer: null,
	};

	const esc = (value) => frappe.utils.escape_html(String(value == null ? "" : value));
	const pill = (text, tone) => `<span class="indicator ${tone}">${esc(text)}</span>`;

	$(wrapper).find(".page-content").html(`
		<div class="ao-wrap">
			<div class="ao-tabs">
				<button class="ao-tab is-active" data-tab="punches">${__("Punches")}</button>
				<button class="ao-tab" data-tab="people">${__("Add people")}</button>
				<button class="ao-tab" data-tab="devices">${__("Devices")}</button>
				<button class="ao-tab ao-tab-admin" data-tab="advanced">${__("Advanced")}</button>
			</div>

			<section class="ao-panel" data-panel="punches">
				<div class="ao-toolbar">
					<select class="form-control ao-site"><option value="">${__("All sites")}</option></select>
					<select class="form-control ao-hours">
						<option value="1">${__("Last hour")}</option>
						<option value="4">${__("Last 4 hours")}</option>
						<option value="12" selected>${__("Last 12 hours")}</option>
						<option value="24">${__("Last 24 hours")}</option>
					</select>
					<input class="form-control ao-search" placeholder="${__("Search a name or employee")}">
					<button class="btn btn-default btn-sm ao-refresh">${__("Refresh")}</button>
					<span class="ao-updated text-muted small"></span>
				</div>
				<div class="ao-punch-out"></div>
			</section>

			<section class="ao-panel" data-panel="people" hidden>
				<div class="ao-card">
					<h5>${__("Add people to the devices")}</h5>
					<p class="text-muted small">
						${__("Paste one person per line as Name, PIN, Gender, Date of birth. The PIN is optional — the next free one is used. A person who already exists keeps their PIN.")}
					</p>
					<textarea class="form-control ao-text" rows="8"
						placeholder="Ahmed Ali, , M, 1990-05-12&#10;Sara Khan, 21, F, 1994-11-03"></textarea>
					<div class="ao-row">
						<span class="small text-muted">${__("Send to")}</span>
						<span class="ao-target-list"></span>
					</div>
					<div class="ao-row">
						<label class="small text-muted">${__("Company")}</label>
						<select class="form-control ao-company"></select>
						<button class="btn btn-default btn-sm ao-preview">${__("Check the list")}</button>
						<button class="btn btn-primary btn-sm ao-apply" disabled>${__("Add to devices")}</button>
					</div>
					<p class="text-muted ao-hint">
						${__("New people are created as Employees with a device PIN and sent to the selected devices. The device picks them up on its next check-in, usually under a minute.")}
					</p>
					<div class="ao-preview-out text-muted small">${__("Nothing checked yet.")}</div>
				</div>
			</section>

			<section class="ao-panel" data-panel="devices" hidden>
				<p class="text-muted small ao-device-note">
					${__("A device is Online when it has checked in recently. \"Punches on hold\" are records we kept but could not turn into attendance — open Attendance Exceptions for the reason.")}
				</p>
				<div class="ao-devices"></div>
				<div class="ao-card">
					<h5>${__("Who is on the devices")}</h5>
					<p class="text-muted small">${__("This is the last roster each device reported. It updates when the device reconnects; it is not a live read.")}</p>
					<div class="ao-roster-out text-muted small">${__("Loading…")}</div>
				</div>
			</section>

			<section class="ao-panel" data-panel="advanced" hidden>
				<div class="ao-card">
					<h5>${__("Raw records")}</h5>
					<p class="text-muted small">${__("Daily work does not need these. They are the evidence behind every punch and every message to a device.")}</p>
					<ul class="ao-links">
						<li><a href="/app/attendance-event">${__("Punch log")}</a> — ${__("every record a device sent, including ones we ignored")}</li>
						<li><a href="/app/terminal-command">${__("Device messages")}</a> — ${__("what we sent to a device, and what it answered")}</li>
						<li><a href="/app/terminal-user">${__("People seen on devices")}</a> — ${__("the last roster each device reported")}</li>
						<li><a href="/app/employee-biometric-template">${__("Stored fingerprints and palms")}</a></li>
						<li><a href="/app/biometric-consent">${__("Biometric consent forms")}</a></li>
						<li><a href="/app/terminal-health-log">${__("Connection history")}</a></li>
						<li><a href="/app/attendance-settings">${__("Attendance settings")}</a></li>
					</ul>
				</div>
			</section>
		</div>
	`);

	// ------------------------------------------------------------------ styles

	if (!$("#ao-style").length) {
		$(`<style id="ao-style">
			.ao-wrap { padding: 8px 24px 40px; max-width: 1400px; }
			.ao-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border-color); margin-bottom: 16px; }
			.ao-tab { background: none; border: 0; border-bottom: 2px solid transparent; padding: 10px 14px;
				color: var(--text-muted); font-weight: 500; }
			.ao-tab.is-active { color: var(--text-color); border-bottom-color: var(--primary); }
			.ao-toolbar { display: flex; gap: 8px; align-items: center; margin-bottom: 12px; flex-wrap: wrap; }
			.ao-toolbar .ao-site { width: 180px; }
			.ao-toolbar .ao-hours { width: 150px; }
			.ao-toolbar .ao-search { width: 240px; }
			.ao-card { background: var(--card-bg); border: 1px solid var(--border-color);
				border-radius: 8px; padding: 16px 18px; margin-bottom: 16px; }
			.ao-card h5 { margin: 0 0 4px; }
			.ao-row { display: flex; gap: 8px; align-items: center; margin-top: 12px; flex-wrap: wrap; }
			.ao-row .ao-company { width: 220px; }
			.ao-hint { margin-top: 10px; }
			.ao-punch-out table, .ao-preview-out table { margin-bottom: 0; }
			.ao-punch-out td, .ao-punch-out th { vertical-align: middle; }
			.ao-devices { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }
			.ao-device { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 8px; padding: 14px 16px; }
			.ao-device-title { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
			.ao-device-meta { color: var(--text-muted); font-size: 12px; line-height: 1.7; }
			.ao-device-actions { margin-top: 10px; }
			.ao-links { padding-left: 18px; line-height: 2; }
			.ao-empty { padding: 28px; text-align: center; color: var(--text-muted); }
			@media (max-width: 768px) {
				.ao-wrap { padding: 8px 12px 32px; }
				.ao-toolbar .ao-site, .ao-toolbar .ao-hours, .ao-toolbar .ao-search { width: 100%; }
			}
		</style>`).appendTo(document.head);
	}

	// ------------------------------------------------------------- navigation

	function showTab(name) {
		state.tab = name;
		$w.find(".ao-tab").removeClass("is-active").filter(`[data-tab="${name}"]`).addClass("is-active");
		$w.find(".ao-panel").each(function () {
			$(this).prop("hidden", $(this).data("panel") !== name);
		});
		if (name === "punches") loadPunches();
		if (name === "devices") loadDevices();
	}

	const $w = $(wrapper);
	$w.find(".ao-tab").on("click", function () {
		showTab($(this).data("tab"));
	});
	if (!frappe.user.has_role("System Manager")) {
		$w.find(".ao-tab-admin").hide();
	}

	// ---------------------------------------------------------------- punches

	function shiftPill(shift) {
		const status = (shift && shift.status) || "No shift assigned";
		const tone = status === "On shift" ? "green" : status === "Off shift" ? "orange" : "grey";
		const title = shift && shift.shift ? `${shift.shift} · ${shift.start}–${shift.end}` : "";
		return `<span title="${esc(title)}">${pill(status, tone)}</span>`;
	}

	function loadPunches() {
		frappe
			.call({
				method: "washingtonia_attendance.attendance_ops.api.dashboard",
				args: {
					site: $w.find(".ao-site").val(),
					hours: $w.find(".ao-hours").val(),
					search: $w.find(".ao-search").val(),
				},
			})
			.then((r) => {
				const data = r.message;
				state.rows = data.punches || [];
				state.sites = data.sites || [];
				state.terminals = data.terminals || [];

				if ($w.find(".ao-site option").length !== state.sites.length + 1) {
					const current = $w.find(".ao-site").val();
					$w.find(".ao-site").html(
						`<option value="">${__("All sites")}</option>` +
							state.sites.map((s) => `<option value="${esc(s)}">${esc(s)}</option>`).join("")
					);
					$w.find(".ao-site").val(current || "");
				}

				$w.find(".ao-updated").text(
					__("Updated {0}", [frappe.datetime.str_to_user(data.generated_at).split(" ").pop()])
				);
				renderPunches();
			});
	}

	function renderPunches() {
		if (!state.rows.length) {
			$w.find(".ao-punch-out").html(
				`<div class="ao-empty">${__("No punches in this window.")}</div>`
			);
			return;
		}
		$w.find(".ao-punch-out").html(`
			<table class="table table-sm">
				<thead><tr>
					<th>${__("Time")}</th><th>${__("Employee")}</th><th>${__("Site")}</th>
					<th>${__("Device")}</th><th>${__("Method")}</th><th>${__("Shift")}</th>
				</tr></thead>
				<tbody>${state.rows
					.map(
						(row) => `<tr>
							<td>${esc(frappe.datetime.str_to_user(row.time))}</td>
							<td><a href="/app/employee/${encodeURIComponent(row.employee)}">${esc(
								row.employee_name || row.employee
							)}</a></td>
							<td>${esc(row.site || "—")}</td>
							<td>${esc(row.terminal || "—")}</td>
							<td>${esc(row.biometric_method || "—")}${
								row.custom_clock_suspect ? " " + pill(__("clock suspect"), "orange") : ""
							}</td>
							<td>${shiftPill(row.shift)}</td>
						</tr>`
					)
					.join("")}</tbody>
			</table>
		`);
	}

	$w.find(".ao-refresh, .ao-hours, .ao-site").on("change click", loadPunches);
	$w.find(".ao-search").on("keydown", (event) => {
		if (event.key === "Enter") loadPunches();
	});

	// ---------------------------------------------------------------- devices

	function deviceTone(status) {
		if (status === "Healthy") return { label: __("Online"), tone: "green" };
		if (status === "Offline") return { label: __("Offline"), tone: "red" };
		return { label: __("Needs attention"), tone: "orange" };
	}

	function loadDevices() {
		frappe
			.call({ method: "washingtonia_attendance.attendance_ops.api.page_context" })
			.then((r) => {
				state.terminals = r.message.terminals || [];
				state.company = r.message.default_company || "";
				renderDevices();
				loadRoster();
			});
	}

	function loadRoster() {
		if (!state.terminals.length) return;
		frappe
			.call({
				method: "washingtonia_attendance.attendance_ops.api.roster",
				args: { terminals: state.terminals.map((t) => t.name) },
			})
			.then((r) => {
				const { terminals, rows } = r.message;
				if (!rows.length) {
					$w.find(".ao-roster-out").text(__("Nobody has been reported on these devices yet."));
					return;
				}
				$w.find(".ao-roster-out").html(`
					<table class="table table-sm">
						<thead><tr><th>${__("Employee")}</th><th>${__("PIN")}</th>${terminals
							.map((t) => `<th>${esc(t.label)}</th>`)
							.join("")}</tr></thead>
						<tbody>${rows
							.map(
								(row) => `<tr>
									<td>${esc(row.employee_name)}</td>
									<td>${esc(row.pin)}</td>
									${terminals
										.map((t) => {
											const c = row.terminals[t.name] || {};
											const label = c.failed
												? { text: __("Problem"), tone: "red" }
												: c.present
													? { text: __("On device"), tone: "green" }
													: c.pending
														? { text: __("Sending"), tone: "orange" }
														: { text: __("Not yet"), tone: "grey" };
											return `<td>${pill(label.text, label.tone)}</td>`;
										})
										.join("")}
								</tr>`
							)
							.join("")}</tbody>
					</table>
				`);
			});
	}

	function renderDevices() {
		if (!state.terminals.length) {
			$w.find(".ao-devices").html(
				`<div class="ao-card">${__("No devices yet. Add one under <a href=\"/app/attendance-terminal\">Attendance Terminal</a>.")}</div>`
			);
			return;
		}
		$w.find(".ao-devices").html(
			state.terminals
				.map((t) => {
					const status = deviceTone(t.health_status);
					const seen = t.last_contact
						? __("Last seen {0}", [frappe.datetime.comment_when(t.last_contact)])
						: __("Never connected");
					return `<div class="ao-device">
						<div class="ao-device-title">
							<div><b>${esc(t.terminal_name || t.name)}</b>
								<div class="text-muted small">${esc(t.site || "")}</div></div>
							${pill(status.label, status.tone)}
						</div>
						<div class="ao-device-meta">
							${esc(seen)}<br>
							${__("Punches on hold")}: ${t.held_events || 0} ·
							${__("Changes waiting")}: ${t.pending_commands || 0}
							${t.drift_seconds ? `<br>${__("Clock offset")}: ${t.drift_seconds}s` : ""}
						</div>
						<div class="ao-device-actions">
							<button class="btn btn-default btn-xs ao-sync" data-terminal="${esc(t.name)}">
								${__("Send missing people")}
							</button>
						</div>
					</div>`;
				})
				.join("")
		);

		$w.find(".ao-sync").on("click", function () {
			const terminal = $(this).data("terminal");
			$(this).prop("disabled", true);
			frappe
				.call({
					method: "washingtonia_attendance.attendance_ops.api.reconcile_now",
					args: { terminal },
				})
				.then((r) => {
					const summary = r.message || {};
					frappe.show_alert({
						message: summary.queued
							? __("{0} change(s) sent to the device", [summary.queued])
							: __("The device already has everyone."),
						indicator: "green",
					});
					loadDevices();
				})
				.always(() => $(this).prop("disabled", false));
		});
	}

	// ----------------------------------------------------------------- people

	function selected() {
		return $w
			.find(".ao-target:checked")
			.map((_, el) => el.value)
			.get();
	}

	function renderTargets() {
		$w.find(".ao-target-list").html(
			state.terminals.length
				? state.terminals
						.map(
							(t) => `<label class="ao-target-item small">
								<input type="checkbox" class="ao-target" value="${esc(t.name)}" checked>
								${esc(t.terminal_name || t.name)}
								<span class="text-muted">${esc(t.site || "")}</span>
							</label>`
						)
						.join("")
				: `<span class="small text-muted">${__("No devices yet")}</span>`
		);
	}

	function statusLabel(status) {
		switch (status) {
			case "create":
				return { label: __("Will be added"), tone: "blue" };
			case "link":
				return { label: __("Will be updated"), tone: "orange" };
			case "change_pin":
				return { label: __("PIN will change"), tone: "orange" };
			case "conflict":
				return { label: __("Needs attention"), tone: "red" };
			default:
				return { label: status, tone: "grey" };
		}
	}

	$w.find(".ao-preview").on("click", () => {
		frappe
			.call({
				method: "washingtonia_attendance.attendance_ops.api.preview_rows",
				args: { text: $w.find(".ao-text").val(), terminals: selected() },
			})
			.then((r) => {
				state.rows = r.message.rows || [];
				const counts = state.rows.reduce((acc, row) => {
					const label = statusLabel(row.status).label;
					acc[label] = (acc[label] || 0) + 1;
					return acc;
				}, {});
				$w.find(".ao-preview-out").html(
					`<p class="small">${Object.entries(counts)
						.map(([label, count]) => `${count} ${esc(label).toLowerCase()}`)
						.join(" · ")}</p>` +
						`<table class="table table-sm">
							<thead><tr><th>${__("Name")}</th><th>${__("PIN")}</th><th>${__("What will happen")}</th><th>${__("Note")}</th></tr></thead>
							<tbody>${state.rows
								.map((row) => {
									const status = statusLabel(row.status);
									return `<tr>
										<td>${esc(row.name)}</td>
										<td>${esc(row.pin)}</td>
										<td>${pill(status.label, status.tone)}</td>
										<td class="small text-muted">${esc(row.reason || "")}</td>
									</tr>`;
								})
								.join("")}</tbody>
						</table>`
				);
				$w.find(".ao-apply").prop("disabled", !state.rows.length);
			});
	});

	$w.find(".ao-apply").on("click", () => {
		if (!selected().length) {
			frappe.msgprint(__("Choose at least one device under \"Send to\"."));
			return;
		}
		const blocked = state.rows.some((row) => row.status === "conflict");
		if (blocked && !confirm(__("Some rows need attention and will be skipped. Continue?"))) {
			return;
		}
		frappe
			.call({
				method: "washingtonia_attendance.attendance_ops.api.provision",
				args: {
					text: $w.find(".ao-text").val(),
					terminals: selected(),
					company: $w.find(".ao-company").val(),
				},
				freeze: true,
				freeze_message: __("Creating employees and sending them to the devices…"),
			})
			.then((r) => {
				const m = r.message;
				frappe.msgprint(
					__("{0} added, {1} updated. The devices pick them up on their next check-in.", [
						m.created,
						m.linked,
					]) + (m.problems.length ? `<br><br>${m.problems.map(esc).join("<br>")}` : "")
				);
				$w.find(".ao-text").val("");
				$w.find(".ao-preview-out").text(__("Nothing checked yet."));
				$w.find(".ao-apply").prop("disabled", true);
				loadDevices();
			});
	});

	// ------------------------------------------------------------------ start

	frappe.call({ method: "washingtonia_attendance.attendance_ops.api.page_context" }).then((r) => {
		state.terminals = r.message.terminals || [];
		state.company = r.message.default_company || "";
		renderTargets();
		$w.find(".ao-company").html(
			`<option value="${esc(state.company)}">${esc(state.company || "—")}</option>`
		);
		// The People tab adds to every terminal in scope; a terminal filter there
		// would be a second way to get a half-synced roster.
		renderDevices();
	});

	loadPunches();
	state.timer = setInterval(() => {
		if (state.tab === "punches" && !document.hidden) loadPunches();
	}, 30000);
	$(wrapper).on("remove", () => clearInterval(state.timer));
};
