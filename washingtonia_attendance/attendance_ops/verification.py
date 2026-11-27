"""End-to-end verification on a sandbox bench.

Not imported by the app and not scheduled. Run it after any change to the wire
layer, ingest or projection:

    bench --site sandbox.localhost execute \
      washingtonia_attendance.attendance_ops.verification.run

Every step asserts a property that a past incident violated. It exits by
raising, so a broken build cannot look green.
"""

from __future__ import annotations

import frappe
from frappe.utils import now_datetime

from . import identity, ingest, project, provisioning, reconcile, wire

SERIAL = "TEST-ADMS-0001"
SERIAL_B = "TEST-ADMS-0002"
PIN_EMPLOYEE = "501"
PIN_ADMIN = "1"
PIN_UNMAPPED = "502"
PIN_RESERVED = "99"


def _sandbox_only() -> None:
	"""Refuse a site that has a live terminal.

	The verifier creates employees, and the Employee hook converges the fleet —
	so on a production site it pushes test PINs to real devices. That is not a
	hypothetical: it happened on 2026-11-26 and had to be retired by hand.
	"""
	live = frappe.get_all(
		"Attendance Terminal",
		filters={"name": ("not like", "TEST-%")},
		pluck="name",
		limit=1,
	)
	if live:
		frappe.throw(
			f"verification.run is a sandbox tool: terminal {live[0]} is live and its "
			"Employee hooks would push test PINs to it. Run this on the sandbox bench."
		)


def run() -> dict:
	_sandbox_only()
	_reset()
	terminal = _terminal()
	out: dict[str, object] = {}

	# A real terminal identifies itself on first contact; without this the dialect
	# is unknown and reconcile correctly refuses to touch the user table.
	ingest.store_upload(
		SERIAL,
		"options",
		"~OK,FWVersion=ZAM230-NF50VA-Ver1.3.7,~Platform=ZAM230_TFT,"
		"~MaxUserCount=100,MaxFingerCount=100\n",
	)
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary

	# 1. Handshake advertises polling and no timezone (it would be ignored).
	out["handshake_first_line"] = ingest.handshake_body(terminal).splitlines()[0]
	assert out["handshake_first_line"] == f"GET OPTION FROM: {SERIAL}"

	# 2. A user table from the terminal is acknowledged with its own table name.
	users = (
		f"user uid=1\tcardno=\tpin={PIN_ADMIN}\tpassword=483920\tgroup=1\tstarttime=0\tendtime=0"
		"\tname=Terminal Admin\tprivilege=14\tdisable=0\tverify=0\n"
	)
	out["user_ack"] = ingest.store_upload(SERIAL, "tabledata", users, tablename="user")
	assert out["user_ack"] == "user=1"
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	project.drain_terminal(SERIAL)
	assert frappe.db.get_value("Terminal User", f"{SERIAL}:{PIN_ADMIN}", "privilege") == "Super Admin"

	# 3. An employee punch becomes exactly one check-in, attributed to the site.
	employee = _employee(PIN_EMPLOYEE, "Test Punch Employee")
	# A device retry re-sends the *same* record; use one timestamp for both.
	stamp = now_datetime().strftime("%Y-%m-%d %H:%M:%S")
	out["punch_ack"] = ingest.store_upload(SERIAL, "rtlog", _punch(PIN_EMPLOYEE, stamp))
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	project.drain_terminal(SERIAL)
	checkins = frappe.get_all("Employee Checkin", filters={"employee": employee}, fields=["name", "time", "device_id"])
	assert len(checkins) == 1, checkins
	out["checkin"] = checkins[0].name
	assert checkins[0].device_id == SERIAL

	# 4. Re-sending the same punch must not produce a second check-in.
	ingest.store_upload(SERIAL, "rtlog", _punch(PIN_EMPLOYEE, stamp))
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	project.drain_terminal(SERIAL)
	assert frappe.db.count("Employee Checkin", {"employee": employee}) == 1

	# 5. The terminal's own administrator is not a person.
	ingest.store_upload(SERIAL, "rtlog", _punch(PIN_ADMIN))
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	project.drain_terminal(SERIAL)
	admin_event = frappe.get_all(
		"Attendance Event", filters={"terminal": SERIAL, "pin": PIN_ADMIN, "kind": "punch"}, fields=["status"]
	)
	assert admin_event and admin_event[0].status == "ignored", admin_event
	assert frappe.db.count("Employee Checkin", {"device_id": SERIAL, "employee": employee}) == 1

	# 5b. The operator's reserved list protects an administrator the roster never
	#     described. Projection calls `is_admin_pin(serial, pin)`, so the list has
	#     to come from the database, not from whichever object was passed in:
	#     reading it off the serial held a real admin punch as an unmapped PIN.
	ingest.store_upload(SERIAL, "rtlog", _punch(PIN_RESERVED))
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	project.drain_terminal(SERIAL)
	reserved_event = frappe.get_all(
		"Attendance Event",
		filters={"terminal": SERIAL, "pin": PIN_RESERVED, "kind": "punch"},
		fields=["status"],
	)
	assert reserved_event and reserved_event[0].status == "ignored", reserved_event

	# 6. An unmapped PIN is held, then replayed by the single mapping path.
	ingest.store_upload(SERIAL, "rtlog", _punch(PIN_UNMAPPED))
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	project.drain_terminal(SERIAL)
	held = frappe.get_all(
		"Attendance Event", filters={"terminal": SERIAL, "pin": PIN_UNMAPPED}, fields=["status"]
	)
	assert held and held[0].status == "held", held
	target = _employee("", "Test Unmapped Employee")
	identity.map_pin(PIN_UNMAPPED, target)
	mapped = frappe.db.count("Employee Checkin", {"employee": target})
	assert mapped == 1, mapped
	out["replayed"] = mapped

	# 7. Reconciliation queues the employee, never the administrator.
	summary = reconcile.run(SERIAL)
	out["reconcile"] = summary
	admin_cmds = frappe.db.count("Terminal Command", {"terminal": SERIAL, "pin": PIN_ADMIN})
	assert admin_cmds == 0, "administrator PIN must never be written"

	payload = ingest.next_commands(SERIAL)
	out["command_lines"] = len(payload.splitlines())
	assert payload.startswith("C:"), payload
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary

	# 8. Acks are graded per line, deterministically: 0 acked, -11/-629 unsupported.
	graded = {}
	for code in (0, -11, -629):
		row = frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
			{
				"doctype": "Terminal Command",
				"terminal": SERIAL,
				"kind": "Update User",
				"op": str(wire.Op.UPSERT_USER),
				"pin": f"77{code}",
				"state": "sent",
				"sent_on": now_datetime(),
				"payload": f"C:1:DATA UPDATE user Pin=77{code}",
				"wire_id": str(900000000 + code),
			}
		).insert(ignore_permissions=True)  # noqa: WA003
		graded[row.wire_id] = row.name
	ingest.apply_acks(
		SERIAL,
		"\n".join(f"ID={wire_id}&Return={code}&CMD=DATA UPDATE" for wire_id, code in
		          zip(graded.keys(), (0, -11, -629))),
	)
	frappe.db.commit()  # noqa: WA008
	states = {
		code: frappe.db.get_value("Terminal Command", graded[str(900000000 + code)], "state")
		for code in (0, -11, -629)
	}
	assert states[0] == "acked", states
	assert states[-11] == "unsupported", states
	assert states[-629] == "unsupported", states
	out["states"] = states

	# 9. Ack must count what we hold, including a re-sent record.
	batch = wire.parse_upload("tabledata", users, tablename="user")
	out["resend_ack"] = ingest.store_upload(SERIAL, "tabledata", users, tablename="user")
	assert out["resend_ack"] == "user=1"
	assert wire.upload_ack(batch, batch.count) == "user=1"

	out["http"] = _http_checks()
	out["review"] = _review_checks(employee)
	out["workflow"] = _workflow_checks(employee)

	print("\nVERIFICATION PASSED")
	for key, value in out.items():
		print(f"  {key}: {value}")
	return out


# ---------------------------------------------------------------------------


def _http_checks() -> dict:
	"""Exercise the real renderer, not just the service calls.

	This is the check the 90-minute outage lacked: it proves the module imports,
	the route matches, the body is read, and the response is the string the
	firmware expects.
	"""
	from werkzeug.test import EnvironBuilder
	from werkzeug.wrappers import Request

	from .render import IClockRenderer

	def call(method: str, path: str, query: dict, body: str = ""):
		env = EnvironBuilder(path=path, method=method, query_string=query, data=body).get_environ()
		frappe.local.request = Request(env)
		return IClockRenderer(path.lstrip("/")).render()

	handshake = call("GET", "/wa-iclock/cdata", {"SN": SERIAL, "options": "all"})
	assert handshake.status_code == 200, handshake.status_code
	assert handshake.get_data(as_text=True).startswith(f"GET OPTION FROM: {SERIAL}")

	unregistered = call("GET", "/wa-iclock/cdata", {"SN": "UNREGISTERED-1"})
	assert unregistered.status_code == 400, unregistered.status_code

	user_body = f"user uid=9\tcardno=\tpin={PIN_UNMAPPED}\tgroup=1\tname=Http Name\tprivilege=0\n"
	ack = call(
		"POST",
		"/wa-iclock/cdata",
		{"SN": SERIAL, "table": "tabledata", "tablename": "user"},
		user_body,
	)
	assert ack.get_data(as_text=True) == "user=1", ack.get_data(as_text=True)

	blocked = call(
		"POST",
		"/wa-iclock/cdata",
		{"SN": "UNREGISTERED-1", "table": "rtlog"},
		_punch(PIN_EMPLOYEE),
	)
	assert blocked.status_code == 403, blocked.status_code

	poll = call("GET", "/wa-iclock/getrequest", {"SN": SERIAL})
	assert poll.status_code == 200

	# An empty query reply is still a bare OK. The old branch answered
	# ``BIODATA=0`` and both units re-uploaded the same palm every five seconds.
	empty = call("POST", "/wa-iclock/querydata", {"SN": SERIAL, "type": "BIODATA"}, "")
	assert empty.get_data(as_text=True) == "OK", empty.get_data(as_text=True)

	# A newly registered terminal's first handshake is a Guest request. Queueing
	# INFO used to insert a Terminal Command without permissions and return 500.
	probe = "TEST-GUEST-0001"
	frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
		{
			"doctype": "Attendance Terminal",
			"serial": probe,
			"terminal_name": "Guest Probe",
			"site": _site(),
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	previous = frappe.session.user
	frappe.set_user("Guest")
	try:
		guest = call("GET", "/wa-iclock/cdata", {"SN": probe, "options": "all"})
	finally:
		frappe.set_user(previous)
	assert guest.status_code == 200, guest.status_code
	assert frappe.db.exists("Terminal Command", {"terminal": probe, "op": str(wire.Op.INFO)})
	frappe.db.delete("Terminal Command", {"terminal": probe})
	frappe.db.delete("Attendance Terminal", {"name": probe})

	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary
	return {
		"handshake": 200,
		"unregistered_handshake": 400,
		"user_ack": "user=1",
		"unregistered_upload": 403,
		"empty_query_ack": "OK",
		"guest_handshake": 200,
		"poll": poll.get_data(as_text=True)[:20],
	}


def _review_checks(employee: str) -> dict:
	"""One assertion per finding from the adversarial review."""
	out: dict = {}
	users = (
		"user uid=8\tcardno=\tpin=888\tpassword=483920\tgroup=2\tstarttime=864500000"
		"\tendtime=864600000\tname=Secret Holder\tprivilege=0\tdisable=1\tverify=3\n"
	)
	biodata = "biodata pin=3\ttype=1\tno=8\tindex=8\tvalid=1\tduress=0\tsize=4\tmajorver=10\ttmp=AAECAw==\n"

	# 1. The gateway must not rewrite the caller's session.
	original = frappe.session.user
	frappe.set_user("Guest")
	try:
		call = _http_call("GET", "/iclock/health")
		assert call.get_data(as_text=True) == "OK"
		out["session"] = frappe.session.user
		assert frappe.session.user == "Guest", "gateway switched the caller's identity"
	finally:
		frappe.set_user(original)

	# 2. No secret material survives anywhere in the event log — and the capture
	#    is made by a Guest request, which is how a device actually uploads it.
	#    Saving the template file needs a system identity; running this as the
	#    bench user hid that failure until a live pull held every capture.
	ingest.store_upload(SERIAL, "tabledata", users, tablename="user")
	original = frappe.session.user
	frappe.set_user("Guest")
	try:
		response = _http_call(
			"POST",
			"/iclock/cdata",
			{"SN": SERIAL, "table": "tabledata", "tablename": "biodata"},
			biodata,
		)
		assert response.get_data(as_text=True) == "biodata=1", response.get_data(as_text=True)
	finally:
		frappe.set_user(original)
	frappe.db.commit()  # noqa: WA008
	rows = frappe.get_all("Attendance Event", filters={"terminal": SERIAL}, fields=["raw", "payload"], limit=200)
	stored = " ".join((row.raw or "") + (row.payload or "") for row in rows)
	assert "483920" not in stored, "keypad password persisted in the event log"
	assert "AAECAw" not in stored, "template blob persisted in the event log"
	assert any("file_url" in (row.payload or "") for row in rows), "template was not written to a file"
	out["secrets"] = "redacted"

	# 3. An unhandled table is stored, not acknowledged away.
	ack = ingest.store_upload(SERIAL, "tabledata", "record-one\n", tablename="fingerprint")
	assert ack == "fingerprint=1", ack
	assert frappe.db.count("Attendance Event", {"terminal": SERIAL, "status": "unparsed"}) >= 1
	out["unknown_table"] = ack

	# 4. A realtime record with no timestamp must not become "now".
	before = frappe.db.count("Employee Checkin", {"employee": employee})
	ingest.store_upload(SERIAL, "rtlog", "pin=777\tevent=3\tverifytype=1\n")
	frappe.db.commit()  # noqa: WA008
	project.drain_terminal(SERIAL)
	assert frappe.db.count("Employee Checkin", {"employee": employee}) == before
	out["missing_time"] = "not a check-in"

	# 5. Claiming is exclusive: a second worker gets nothing.
	ingest.store_upload(SERIAL, "rtlog", _punch("778"))
	frappe.db.commit()  # noqa: WA008
	first = project._claim(SERIAL, 50)
	second = project._claim(SERIAL, 50)
	assert first and not set(first) & set(second), (first, second)
	for name in first:
		frappe.db.set_value("Attendance Event", name, "status", "recorded", update_modified=False)
	frappe.db.commit()  # noqa: WA008
	out["claim"] = "exclusive"

	# 6. A duplicate ack cannot downgrade an acked line.
	batch = reconcile.queue_lines(
		SERIAL,
		wire.Op.UPSERT_USER,
		["DATA UPDATE user Pin=888\tName=Secret Holder"],
		pin="888",
		kind="Update User",
	)
	row = frappe.get_all("Terminal Command", filters={"batch": batch}, fields=["name", "wire_id"], limit=1)[0]
	ingest.next_commands(SERIAL)
	ingest.apply_acks(SERIAL, f"ID={row.wire_id}&Return=0&CMD=DATA UPDATE")
	frappe.db.commit()  # noqa: WA008
	ingest.apply_acks(SERIAL, f"ID={row.wire_id}&Return=-11&CMD=DATA UPDATE")
	assert frappe.db.get_value("Terminal Command", row.name, "state") == "acked"
	out["duplicate_ack"] = "acked"

	# 7. Attempts are bounded; a destructive verb is never retried.
	exhausted = frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
		{
			"doctype": "Terminal Command",
			"terminal": SERIAL,
			"kind": "Reboot",
			"op": str(wire.Op.REBOOT),
			"state": "queued",
			"attempts": 1,
			"payload": "C:123456789:REBOOT",
			"wire_id": "123456789",
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	ingest.next_commands(SERIAL)
	frappe.db.commit()  # noqa: WA008
	assert frappe.db.get_value("Terminal Command", exhausted.name, "state") == "dead"
	out["attempt_cap"] = "dead"

	# 8. Preview allocates distinct PINs and never self-conflicts.
	plan = provisioning.preview(provisioning.parse_rows("Alpha One\nBeta Two\nGamma Three"), [SERIAL])
	pins = [row["pin"] for row in plan["rows"]]
	assert len(set(pins)) == 3, pins
	assert all(row["status"] != "conflict" for row in plan["rows"]), plan["rows"]
	out["preview"] = pins

	# 9. Reconcile is idempotent: a second pass queues nothing new.
	reconcile.run(SERIAL)
	again = reconcile.run(SERIAL)
	assert again["queued"] == 0, again
	out["reconcile_idempotent"] = again["queued"]

	# 10. An enrolment that is not mapped in ERPNext is never deleted.
	frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
		{
			"doctype": "Terminal User",
			"record_key": f"{SERIAL}:999",
			"terminal": SERIAL,
			"pin": "999",
			"device_name": "Not Yet Mapped",
			"privilege": "Normal User",
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	reconcile.run(SERIAL)
	assert frappe.db.exists("Terminal User", f"{SERIAL}:999")
	assert (
		frappe.db.count("Terminal Command", {"terminal": SERIAL, "op": str(wire.Op.DELETE_USER)}) == 0
	)
	out["unmapped_survives"] = True

	# 11. A -629 rejection teaches the user dialect. The old learner ran only for
	# ``failed``, so this code (graded ``unsupported``) could never reach it.
	probe = "TEST-DIALECT-0001"
	frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
		{
			"doctype": "Attendance Terminal",
			"serial": probe,
			"terminal_name": "Dialect Probe",
			"site": _site(),
			"firmware_version": "ZAM230-NF50VA-Ver1.3.7",
			"device_model": "SpeedFace V5L",
			"sync_users": 1,
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	reconcile.queue_lines(
		probe,
		wire.Op.UPSERT_USER,
		["DATA UPDATE user\tPin=9\tName=Probe"],
		pin="9",
		axis=str(wire.UserVerb.NEW),
		kind="Update User",
	)
	ingest.next_commands(probe)
	command = frappe.get_all(
		"Terminal Command",
		filters={"terminal": probe, "op": str(wire.Op.UPSERT_USER), "state": "sent"},
		fields=["wire_id"],
		limit=1,
	)[0]
	ingest.apply_acks(probe, f"ID={command.wire_id}&Return=-629&CMD=DATA UPDATE")
	frappe.db.commit()  # noqa: WA008 - standalone script
	assert frappe.db.get_value("Attendance Terminal", probe, "user_dialect") == "Classic"
	out["dialect_629"] = "Classic"

	# 12. Two identical records in one upload are both counted. The old loop
	# checked only the pre-fetched database set, so the second failed on the
	# primary key twice and the ack under-reported.
	duplicate = "777\t2026-11-26 09:17:00\t255\t1\t\t\t\t99"
	ack = ingest.store_upload(SERIAL, "ATTLOG", duplicate + "\n" + duplicate)
	assert ack == "OK: 2", ack
	out["batch_duplicate"] = ack

	return out


def _workflow_checks(employee: str) -> dict:
	"""Workflows, through the same paths production uses.

	The earlier checks assert properties. These assert end states after a
	sequence: mapped enrolment → template stored → push queued; a second rename
	after an ack; a Guest-triggered projection; an existing employee with no PIN;
	a card removed on the device; INFO-only capability discovery; and the site
	master deriving its Shift Location.
	"""
	out: dict = {}
	S = SERIAL

	def drain():
		frappe.db.commit()  # noqa: WA008 - standalone script
		project.drain_terminal(S)
		frappe.db.commit()  # noqa: WA008 - standalone script

	# 1. Schema the app depends on, and a check-in that carries the site.
	assert frappe.db.has_column("Employee Checkin", "custom_attendance_site"), (
		"Employee Checkin.custom_attendance_site is missing; run bench migrate"
	)
	checkin = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee},
		fields=[
			"name",
			"time",
			"device_id",
			"custom_attendance_site",
			"custom_company",
			"biometric_method",
		],
		order_by="creation desc",
		limit=1,
	)[0]
	assert checkin.custom_attendance_site == _site(), checkin
	assert checkin.custom_company == _company(), checkin
	assert checkin.biometric_method == "Fingerprint", checkin
	out["checkin_site"] = checkin.custom_attendance_site

	# 2. Enrolment: a mapped PIN's template is stored, twice in one slot.
	template_body = (
		"biodata pin={pin}\ttype=1\tno=8\tindex={index}\tvalid=1\tduress=0"
		"\tsize=4\tmajorver=10\tminorver=0\tformat=0\ttmp=AAECAw==\n"
	)
	for index in (0, 1):
		ingest.store_upload(S, "tabledata", template_body.format(pin=PIN_EMPLOYEE, index=index), tablename="biodata")
		drain()
	rows = frappe.get_all(
		"Employee Biometric Template",
		filters={"employee": employee, "active": 1},
		fields=["name", "modality", "finger_index", "template_index", "template_file"],
		order_by="template_index asc",
	)
	assert len(rows) == 2, rows
	assert [row.template_index for row in rows] == [0, 1], rows
	assert all(row.finger_index == 8 and row.template_file for row in rows), rows
	out["templates"] = [row.name for row in rows]

	# 3. Ordering is structural: a BIODATA line for a PIN the terminal does not
	# have is acked and discarded (proven on B, 2026-11-26), so convergence sends
	# the profile to a *second* terminal first and defers the templates. The
	# profile's ack re-runs convergence, which sends the two captured templates —
	# no operator second press, and no redundant push back to the capture unit.
	_mirror_terminal()
	reconcile.run(SERIAL_B)
	ingest.next_commands(SERIAL_B)
	profile_lines = frappe.get_all(
		"Terminal Command",
		filters={
			"terminal": SERIAL_B,
			"pin": PIN_EMPLOYEE,
			"op": str(wire.Op.UPSERT_USER),
			"state": "sent",
		},
		fields=["wire_id"],
	)
	assert profile_lines, "convergence did not queue the profile"
	ingest.apply_acks(
		SERIAL_B, "\n".join(f"ID={row.wire_id}&Return=0&CMD=DATA UPDATE" for row in profile_lines)
	)
	frappe.db.commit()  # noqa: WA008 - standalone script
	reconcile.run(SERIAL_B)
	lines = frappe.get_all(
		"Terminal Command",
		filters={
			"terminal": SERIAL_B,
			"pin": PIN_EMPLOYEE,
			"op": str(wire.Op.PUT_TEMPLATE),
			"state": ("in", ["queued", "sent"]),
		},
		fields=["name", "payload"],
	)
	assert len(lines) >= 2, lines
	assert all("DATA UPDATE BIODATA" in row.payload for row in lines), lines
	out["push_missing"] = len(lines)

	# 4. A rename after an acked update must queue again.
	frappe.db.set_value(
		"Employee", employee, "employee_name", "Workflow First Rename", update_modified=False
	)
	identity.observe_user(
		S,
		frappe._dict(
			pin=PIN_EMPLOYEE,
			payload={"name": "Workflow Old Name", "privilege": 0, "card_reported": False},
			received_at=now_datetime(),
		),
	)
	first = reconcile.run(S)
	ingest.next_commands(S)
	sent = frappe.get_all(
		"Terminal Command",
		filters={
			"terminal": S,
			"pin": PIN_EMPLOYEE,
			"op": str(wire.Op.UPSERT_USER),
			"state": "sent",
		},
		fields=["wire_id"],
	)
	assert sent, first
	ingest.apply_acks(S, "\n".join(f"ID={row.wire_id}&Return=0&CMD=DATA UPDATE" for row in sent))
	frappe.db.commit()  # noqa: WA008 - standalone script

	frappe.db.set_value(
		"Employee", employee, "employee_name", "Workflow Second Rename", update_modified=False
	)
	reconcile.run(S)
	open_updates = frappe.db.count(
		"Terminal Command",
		{
			"terminal": S,
			"pin": PIN_EMPLOYEE,
			"op": str(wire.Op.UPSERT_USER),
			"state": ("in", ["queued", "sent"]),
		},
	)
	assert open_updates >= 1, "a second rename was suppressed by the acked guard"
	out["rename_after_ack"] = open_updates

	# 5. A device-triggered drain runs as Guest but must still project.
	# Insert the event directly: an upload would enqueue a projection, which on a
	# sandbox with an unreachable Redis queue executes synchronously as the
	# current (Administrator) user and hides the identity bug.
	when = now_datetime()
	key = frappe.generate_hash(f"guest|{S}|{when}".encode(), 20)
	frappe.get_doc(  # noqa: WA003 - test driver
		{
			"doctype": "Attendance Event",
			"name": key,
			"event_key": key,
			"terminal": S,
			"site": _site(),
			"company": _company(),
			"kind": "punch",
			"pin": PIN_EMPLOYEE,
			"punch_state": "IN",
			"verify": "1",
			"device_time": when,
			"effective_time": when,
			"received_at": when,
			"status": "recorded",
			"attempts": 0,
			"payload": "{}",
			"raw": "",
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	frappe.db.commit()  # noqa: WA008 - standalone script
	previous = frappe.session.user
	frappe.set_user("Guest")
	try:
		assert project.drain_terminal(S) >= 1, "Guest-triggered projection applied nothing"
	finally:
		frappe.set_user(previous)
	out["guest_projection"] = "applied"

	# 6. An existing employee with no PIN: the previewed PIN is written.
	no_pin = _employee("", "Workflow NoPin")
	preview = provisioning.preview(provisioning.parse_rows("Workflow NoPin"), [S])["rows"][0]
	assert preview["status"] == "assign_pin", preview
	provisioning.apply(provisioning.parse_rows("Workflow NoPin"), [S])
	frappe.db.commit()  # noqa: WA008 - standalone script
	assert frappe.db.get_value("Employee", no_pin, "attendance_device_id"), "previewed PIN was not applied"
	out["assign_pin"] = frappe.db.get_value("Employee", no_pin, "attendance_device_id")

	# 7. A card removed on the terminal is cleared, not echoed back.
	identity.observe_user(
		S,
		frappe._dict(
			pin="503",
			payload={"name": "Card Holder", "privilege": 0, "card": "777", "card_reported": True},
			received_at=now_datetime(),
		),
	)
	assert frappe.db.get_value("Terminal User", f"{S}:503", "credential_card") == "777"
	identity.observe_user(
		S,
		frappe._dict(
			pin="503",
			payload={"name": "Card Holder", "privilege": 0, "card": "", "card_reported": True},
			received_at=now_datetime(),
		),
	)
	assert not frappe.db.get_value("Terminal User", f"{S}:503", "credential_card"), "removed card survived"
	out["card_clear"] = "cleared"

	# 8. Photos and door state are acknowledged, not retained.
	before = frappe.db.count("Attendance Event", {"terminal": S})
	ack = ingest.store_upload(S, "tabledata", "door-state", tablename="rtstate")
	assert ack == "rtstate=0", ack
	assert frappe.db.count("Attendance Event", {"terminal": S}) == before, "door state was stored"
	out["rtstate"] = ack

	# 9. INFO is a capability source when registry/options is empty.
	info_serial = "TEST-INFO-0001"
	if not frappe.db.exists("Attendance Terminal", info_serial):
		frappe.get_doc(  # noqa: WA003 - test driver
			{
				"doctype": "Attendance Terminal",
				"serial": info_serial,
				"terminal_name": "Info Probe",
				"site": _site(),
				"sync_users": 0,
			}
		).insert(ignore_permissions=True)
	frappe.get_doc(  # noqa: WA003 - test driver
		{
			"doctype": "Terminal Command",
			"terminal": info_serial,
			"kind": "Refresh Info",
			"op": str(wire.Op.INFO),
			"state": "sent",
			"sent_on": now_datetime(),
			"payload": "C:999000111:INFO",
			"wire_id": "999000111",
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	ingest.apply_acks(
		info_serial,
		"ID=999000111&Return=0&CMD=INFO\n~OK,FWVersion=ZAM230-INFO,~MaxUserCount=50,MultiBioDataSupport=0:1:0:0:0:0:0:0:0:0",
	)
	frappe.db.commit()  # noqa: WA008 - standalone script
	assert frappe.db.get_value("Attendance Terminal", info_serial, "firmware_version") == "ZAM230-INFO"
	assert frappe.db.get_value("Attendance Terminal", info_serial, "multibio_support").startswith("0:1")
	out["info_profile"] = "captured"

	# 10. A positive return from a mutating verb is a failure, not success.
	row = frappe.get_doc(  # noqa: WA003 - test driver
		{
			"doctype": "Terminal Command",
			"terminal": S,
			"kind": "Update User",
			"op": str(wire.Op.UPSERT_USER),
			"pin": "777",
			"state": "sent",
			"sent_on": now_datetime(),
			"payload": "C:999000222:DATA UPDATE user Pin=777",
			"wire_id": "999000222",
		}
	).insert(ignore_permissions=True)  # noqa: WA003
	ingest.apply_acks(S, "ID=999000222&Return=5&CMD=DATA UPDATE")
	frappe.db.commit()  # noqa: WA008 - standalone script
	assert frappe.db.get_value("Terminal Command", row.name, "state") == "failed"
	out["positive_ack"] = "failed"

	# 11. One site master (D1/D2): supervisors, map pin, derived Shift Location.
	site_name = "Workflow Site Geo"
	if not frappe.db.exists("Attendance Site", site_name):
		frappe.get_doc(  # noqa: WA003 - test driver
			{
				"doctype": "Attendance Site",
				"site_name": site_name,
				"company": _company(),
				"timezone": "Asia/Qatar",
				"latitude": 25.2854,
				"longitude": 51.531,
				"geofence_radius_m": 200,
				"supervisors": [{"user": "Administrator", "primary": 1}],
			}
		).insert(ignore_permissions=True)
	site = frappe.get_doc("Attendance Site", site_name)
	assert site.shift_location, "a map pin did not derive a Shift Location"
	location = frappe.get_doc("Shift Location", site.shift_location)
	assert location.location_name == site_name, location
	assert abs(location.latitude - 25.2854) < 1e-6, location
	assert location.checkin_radius == 200, location

	site.append("supervisors", {"user": "Administrator", "primary": 0})
	try:
		site.save(ignore_permissions=True)  # noqa: WA003 - test driver
	except frappe.ValidationError:  # noqa: WA005 - the rejection is the assertion
		pass
	else:
		raise AssertionError("a duplicate supervisor was accepted")

	unplaced = "Workflow Site NoPin"
	try:
		frappe.get_doc(  # noqa: WA003 - test driver
			{
				"doctype": "Attendance Site",
				"site_name": unplaced,
				"company": _company(),
				"timezone": "Asia/Qatar",
				"enforce_geofence": 1,
			}
		).insert(ignore_permissions=True)  # noqa: WA003
	except frappe.ValidationError:  # noqa: WA005 - the rejection is the assertion
		pass
	else:
		raise AssertionError("a geofence was enforced without a map pin")
	out["site_model"] = {"shift_location": location.name, "supervisors": 1}

	return out


def _http_call(method: str, path: str, query: dict | None = None, body: str = ""):
	from werkzeug.test import EnvironBuilder
	from werkzeug.wrappers import Request

	from .render import IClockRenderer

	env = EnvironBuilder(path=path, method=method, query_string=query or {}, data=body).get_environ()
	frappe.local.request = Request(env)
	return IClockRenderer(path.lstrip("/")).render()


def _reset() -> None:
	info_serial = "TEST-INFO-0001"
	for serial in (SERIAL, SERIAL_B, info_serial, "TEST-GUEST-0001", "TEST-DIALECT-0001"):
		frappe.db.delete("Terminal Command", {"terminal": serial})
		frappe.db.delete("Attendance Event", {"terminal": serial})
		frappe.db.delete("Terminal User", {"terminal": serial})
		frappe.db.delete("Attendance Terminal", {"name": serial})
	frappe.db.delete("Employee Checkin", {"device_id": ("in", [SERIAL, SERIAL_B])})
	# Names can be changed by an earlier run (the rename workflow), so match the
	# test PINs as well. Otherwise a renamed employee keeps the PIN and the next
	# run cannot create its fixture.
	names = frappe.get_all(
		"Employee",
		or_filters=[
			["employee_name", "like", "Test %"],
			["employee_name", "like", "Workflow %"],
			["attendance_device_id", "in", [PIN_EMPLOYEE, PIN_UNMAPPED]],
		],
		pluck="name",
	)
	if names:
		frappe.db.delete("Employee Biometric Template", {"employee": ("in", names)})
		frappe.db.delete("Biometric Consent", {"employee": ("in", names)})
	for name in names:
		frappe.delete_doc("Employee", name, force=True, ignore_permissions=True)  # noqa: WA003 - test driver runs as Administrator
	frappe.db.commit()  # noqa: WA008 - standalone script, no request boundary


def _mirror_terminal() -> None:
	"""A second, empty unit: the destination for the template-transfer proof."""
	if frappe.db.exists("Attendance Terminal", SERIAL_B):
		return
	frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
		{
			"doctype": "Attendance Terminal",
			"serial": SERIAL_B,
			"terminal_name": "Mirror",
			"site": _site(),
			"sync_users": 1,
			"firmware_version": "ZAM230-NF50VA-Ver1.3.7",
			"device_model": "SpeedFace V5L",
			"user_dialect": "Classic",
			"template_dialect": "Camel",
			"modality_codes": "1,9",
			"device_generation": 1,
		}
	).insert(ignore_permissions=True)  # noqa: WA003


def _company() -> str:
	name = frappe.db.get_single_value("Global Defaults", "default_company")
	if name:
		return name
	existing = frappe.get_all("Company", limit=1, pluck="name")
	if existing:
		return existing[0]
	doc = frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
		{
			"doctype": "Company",
			"company_name": "Test Attendance Co",
			"abbr": "TAC",
			"country": "Qatar",
			"default_currency": "QAR",
		}
	).insert(ignore_permissions=True)  # noqa: WA003 - test driver runs as Administrator
	frappe.db.set_single_value("Global Defaults", "default_company", doc.name)
	return doc.name


def _site() -> str:
	name = "Test Attendance Site"
	if not frappe.db.exists("Attendance Site", name):
		frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
			{
				"doctype": "Attendance Site",
				"site_name": name,
				"company": _company(),
				"timezone": "Asia/Qatar",
			}
		).insert(ignore_permissions=True)  # noqa: WA003 - test driver runs as Administrator
	return name


def _terminal():
	if not frappe.db.exists("Attendance Terminal", SERIAL):
		frappe.get_doc(  # noqa: WA003 - test driver runs as Administrator
			{
				"doctype": "Attendance Terminal",
				"serial": SERIAL,
				"terminal_name": "Test Terminal A",
				"site": _site(),
				"unit": "A",
				"device_timezone": "Asia/Qatar",
				# Onboarding is explicit: reconcile only pushes to a terminal that
				# has been marked in service.
				"sync_users": 1,
				# 99 is never described by a roster push, so step 5b proves the
				# operator list by itself protects an administrator.
				"admin_pins": "1,99",
			}
		).insert(ignore_permissions=True)  # noqa: WA003 - test driver runs as Administrator
	return frappe.get_doc("Attendance Terminal", SERIAL)


def _employee(pin: str, name: str) -> str:
	existing = frappe.db.get_value("Employee", {"employee_name": name}, "name")
	if existing:
		return existing
	if not frappe.db.exists("Gender", "Other"):
		frappe.get_doc({"doctype": "Gender", "gender": "Other"}).insert(ignore_permissions=True)  # noqa: WA003 - test driver runs as Administrator
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": name,
			"employee_name": name,
			"company": _company(),
			"status": "Active",
			"gender": "Other",
			"date_of_birth": "1990-01-01",
			"date_of_joining": now_datetime().date(),
		}
	)
	if pin:
		doc.attendance_device_id = pin
	doc.insert(ignore_permissions=True)  # noqa: WA003 - test driver runs as Administrator
	return doc.name


def _punch(pin: str, when: str | None = None) -> str:
	when = when or now_datetime().strftime("%Y-%m-%d %H:%M:%S")
	return f"time={when}\tpin={pin}\tcardno=\tevent=3\tinoutstatus=0\tverifytype=1\n"
