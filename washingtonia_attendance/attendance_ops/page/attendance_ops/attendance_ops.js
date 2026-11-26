// Bulk enrolment and roster status. The only place a person is created from a
// pasted list; preview is a server-side pure function, so nothing is written
// until Apply.

frappe.pages["attendance-ops"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Attendance Ops"),
		single_column: true,
	});

	const state = { terminals: [], rows: [] };

	$(wrapper).find(".page-content").html(`
		<div class="ao">
			<div class="row">
				<div class="col-md-5">
					<div class="ao-card">
						<h5>1 · Terminals</h5>
						<p class="text-muted small">Everyone below is created on every selected terminal.</p>
						<div class="ao-terminals"></div>
					</div>
					<div class="ao-card">
						<h5>2 · People</h5>
						<p class="text-muted small">
							One per line: <b>Name, PIN, Gender, DOB</b>. PIN optional (next free is used).
							Paste straight from a spreadsheet.
						</p>
						<textarea class="form-control ao-text" rows="9"
							placeholder="Ahmed Ali, , M, 1990-05-12&#10;Sara Khan, 21, F, 1994-11-03"></textarea>
						<div class="mt-2">
							<label class="small text-muted">Company</label>
							<select class="form-control ao-company"></select>
						</div>
						<div class="mt-3">
							<button class="btn btn-default btn-sm ao-preview">Preview</button>
							<button class="btn btn-primary btn-sm ao-apply" disabled>Provision</button>
						</div>
					</div>
				</div>
				<div class="col-md-7">
					<div class="ao-card">
						<h5>3 · Preview</h5>
						<div class="ao-preview-out text-muted small">Nothing previewed yet.</div>
					</div>
					<div class="ao-card">
						<h5>4 · Roster</h5>
						<div class="ao-roster-out text-muted small">Provision or refresh to see status.</div>
						<button class="btn btn-default btn-xs ao-roster mt-2">Refresh roster</button>
					</div>
				</div>
			</div>
		</div>
	`);

	const $w = $(wrapper);
	const cell = (value, tone) =>
		`<span class="indicator ${tone}">${frappe.utils.escape_html(String(value))}</span>`;

	function selected() {
		return $w.find(".ao-terminal:checked").map((_, el) => el.value).get();
	}

	frappe.call({ method: "washingtonia_attendance.attendance_ops.api.page_context" }).then((r) => {
		state.terminals = r.message.terminals || [];
		$w.find(".ao-terminals").html(
			state.terminals
				.map(
					(t) => `
				<label class="d-flex align-items-center small mb-1">
					<input type="checkbox" class="ao-terminal mr-2" value="${t.name}" checked>
					<b>${frappe.utils.escape_html(t.terminal_name || t.name)}</b>
					<span class="text-muted ml-2">${frappe.utils.escape_html(t.site || "")}</span>
					${cell(t.health_status || "Unknown", t.health_status === "Healthy" ? "green" : t.health_status === "Offline" ? "red" : "orange")}
				</label>`
				)
				.join("") || '<span class="text-muted small">No terminals registered yet.</span>'
		);
		const options = [];
		const company = r.message.default_company;
		options.push(`<option value="${company || ""}">${company || "—"}</option>`);
		$w.find(".ao-company").html(options.join(""));
	});

	$w.find(".ao-preview").on("click", () => {
		frappe
			.call({
				method: "washingtonia_attendance.attendance_ops.api.preview_rows",
				args: { text: $w.find(".ao-text").val(), terminals: selected() },
			})
			.then((r) => {
				state.rows = r.message.rows || [];
				const counts = state.rows.reduce((acc, row) => {
					acc[row.status] = (acc[row.status] || 0) + 1;
					return acc;
				}, {});
				$w.find(".ao-preview-out").html(
					`<p class="small">${Object.entries(counts)
						.map(([k, v]) => `${v} ${k}`)
						.join(" · ")}</p>` +
						`<table class="table table-sm">
							<thead><tr><th>Name</th><th>PIN</th><th>Action</th><th>Note</th></tr></thead>
							<tbody>${state.rows
								.map(
									(row) => `<tr>
								<td>${frappe.utils.escape_html(row.name)}</td>
								<td>${frappe.utils.escape_html(row.pin)}</td>
								<td>${cell(row.status, row.status === "conflict" ? "red" : row.status === "create" ? "blue" : "orange")}</td>
								<td class="small text-muted">${frappe.utils.escape_html(row.reason || "")}</td>
							</tr>`
								)
								.join("")}</tbody>
						</table>`
				);
				$w.find(".ao-apply").prop("disabled", !state.rows.length);
			});
	});

	$w.find(".ao-apply").on("click", () => {
		const blocked = state.rows.some((row) => row.status === "conflict");
		if (blocked && !confirm(__("Some rows have PIN conflicts and will be skipped. Continue?"))) {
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
				freeze_message: __("Creating employees and queuing terminals…"),
			})
			.then((r) => {
				const m = r.message;
				frappe.msgprint(
					__("{0} created, {1} linked. Terminals are queuing the users now.", [m.created, m.linked]) +
						(m.problems.length ? `<br><br>${m.problems.map(frappe.utils.escape_html).join("<br>")}` : "")
				);
				$w.find(".ao-roster").trigger("click");
			});
	});

	$w.find(".ao-roster").on("click", () => {
		frappe
			.call({
				method: "washingtonia_attendance.attendance_ops.api.roster",
				args: { terminals: selected() },
			})
			.then((r) => {
				const { terminals, rows } = r.message;
				if (!terminals.length) {
					$w.find(".ao-roster-out").text(__("Select at least one terminal."));
					return;
				}
				$w.find(".ao-roster-out").html(
					`<table class="table table-sm">
						<thead><tr><th>Employee</th><th>PIN</th>${terminals
							.map((t) => `<th>${frappe.utils.escape_html(t.label)}</th>`)
							.join("")}</tr></thead>
						<tbody>${rows
							.map(
								(row) => `<tr>
							<td>${frappe.utils.escape_html(row.employee_name)}</td>
							<td>${frappe.utils.escape_html(row.pin)}</td>
							${terminals
								.map((t) => {
									const c = row.terminals[t.name];
									const tone = c.failed ? "red" : c.present ? "green" : c.pending ? "orange" : "grey";
									const label = c.failed ? "failed" : c.present ? "present" : c.pending ? "queued" : "missing";
									return `<td>${cell(label, tone)}</td>`;
								})
								.join("")}
						</tr>`
							)
							.join("")}</tbody>
					</table>`
				);
			});
	});
};
