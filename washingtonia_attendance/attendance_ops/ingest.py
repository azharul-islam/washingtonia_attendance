"""HTTP requests in, durable events out.

The contract this module implements is deliberately dull:

1. parse (pure),
2. insert every record we received,
3. advance the device's cursor in the same transaction,
4. acknowledge the count we hold,
5. ask a worker to project later.

Nothing here creates a check-in. That is what makes "the device was told OK and
the punch vanished" impossible: the only work between parse and ack is the
insert itself, and a failure there is an exception (so the device retries)
rather than a `False` that gets counted as success.

Secrets: a user record's `password` and a template's `tmp` are removed before the
event row is written. Passwords live only on `Terminal User` (an encrypted
Password field); templates live only in a private File.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime

import frappe
from frappe.utils import add_to_date, now_datetime
from frappe.utils.file_manager import save_file

from . import commands, wire
from .system import as_system_user
from .wire.ops import DESTRUCTIVE_OPS, USER_OPS, Op
from .wire.parse import scrub
from .wire.types import Kind, Table

SENTINEL_STAMPS = {"0", "9999"}
RESEND_AFTER_SECONDS = 60
ACK_WINDOW_SECONDS = 15 * 60
MAX_COMMAND_LINES = 20
MAX_COMMAND_BYTES = 256 * 1024
MAX_PAYLOAD_BYTES = 200 * 1024


class UnknownTerminal(Exception):
	"""Raised for an SN that is not a registered terminal (or whose site is off)."""


def settings():
	return frappe.get_cached_doc("Attendance Settings")


def terminal(serial: str):
	"""Return a fresh terminal doc, refusing unknown serials and disabled sites."""
	if not serial or not frappe.db.exists("Attendance Terminal", serial):
		raise UnknownTerminal(serial or "")
	doc = frappe.get_doc("Attendance Terminal", serial)
	if doc.get("disabled"):
		raise UnknownTerminal(serial)
	site = doc.get("site")
	if site and frappe.db.get_value("Attendance Site", site, "disabled"):
		raise UnknownTerminal(serial)
	return doc


def site_timezone(terminal_doc) -> str:
	site = terminal_doc.get("site")
	if site:
		timezone = frappe.db.get_value("Attendance Site", site, "timezone")
		if timezone:
			return timezone
	return frappe.utils.get_system_timezone() or "Asia/Qatar"


def handshake_body(terminal_doc) -> str:
	cfg = settings()
	if not terminal_doc.get("firmware_version"):
		# Without a profile the command dialect is unknown; the safe move is to ask
		# the terminal to identify itself before touching its user table.
		_queue_info_once(terminal_doc.name)
	defaults = wire.HandshakeConfig()
	# Cursors are the device's own upload stamps: echo the last one it gave us so
	# it only sends what is new. A wipe or an explicit recovery asks for one full
	# replay by pinning them to 0 for a single handshake.
	if terminal_doc.get("force_full_resync"):
		attlog_stamp = operlog_stamp = "0"
		frappe.db.set_value(
			"Attendance Terminal", terminal_doc.name, "force_full_resync", 0, update_modified=False
		)
	else:
		attlog_stamp = terminal_doc.get("attlog_stamp") or "0"
		operlog_stamp = terminal_doc.get("operlog_stamp") or "0"
	return wire.handshake(
		terminal_doc.name,
		wire.HandshakeConfig(
			attlog_stamp=attlog_stamp,
			operlog_stamp=operlog_stamp,
			error_delay=int(cfg.error_delay or 30),
			delay=int(cfg.poll_delay or 10),
			trans_times=cfg.trans_times or "00:00;14:05",
			trans_interval=int(cfg.trans_interval if cfg.trans_interval is not None else 1),
			trans_flag=cfg.trans_flag or defaults.trans_flag,
			# Echo the bitmap the device reported; the FP-only default bootstraps a
			# unit whose capabilities have not arrived yet.
			multibio=terminal_doc.get("multibio_support") or defaults.multibio,
			realtime=int(cfg.realtime if cfg.realtime is not None else 1),
		),
	)


def touch(terminal_doc, seen_at: datetime | None = None) -> None:
	"""Record contact at most once a minute, so 10-second polling is not 10-second writing."""
	seen_at = seen_at or now_datetime()
	last = terminal_doc.get("last_contact")
	if last and (seen_at - last).total_seconds() < 60:
		return
	frappe.db.set_value("Attendance Terminal", terminal_doc.name, "last_contact", seen_at, update_modified=False)
	terminal_doc.last_contact = seen_at


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------


def store_upload(
	serial: str,
	table: str | None = None,
	body: str = "",
	*,
	tablename: str = "",
	stamp: str | None = None,
	channel: str = "cdata",
	query: str = "",
) -> str:
	"""Persist an upload and return the acknowledgement the device expects.

	The envelope is built once from the request, and both the decoder and the
	ack writer consume it. That is what makes an empty ``type=BIODATA`` reply a
	bare ``OK`` instead of ``BIODATA=0`` (the five-second palm loop).
	"""
	terminal_doc = terminal(serial)
	now = now_datetime()
	env = wire.from_request(
		channel,
		serial,
		{"table": table or "", "tablename": tablename or "", "type": query or "", "stamp": stamp or ""},
		body,
	)
	batch = wire.decode(env)

	if batch.table is Table.OPTIONS:
		was_known = bool(terminal_doc.get("firmware_version"))
		_store_capabilities(terminal_doc, batch.capabilities)
		touch(terminal_doc, now)
		if batch.capabilities and not was_known:
			_queue_reconcile(terminal_doc.name)
		return wire.upload_ack(env, 0)

	persisted, drift = _store_events(terminal_doc, batch, now)
	if batch.table is Table.BIODATA:
		_confirm_pull(terminal_doc, batch, now)
	if drift is not None:
		frappe.db.set_value(
			"Attendance Terminal", terminal_doc.name, "drift_seconds", int(drift), update_modified=False
		)
	if batch.stampable:
		_advance_cursor(terminal_doc, batch)

	touch(terminal_doc, now)
	if any(event.kind is Kind.PUNCH for event in batch.events):
		frappe.db.set_value("Attendance Terminal", terminal_doc.name, "last_event_at", now, update_modified=False)

	_queue_projection(terminal_doc.name)
	return wire.upload_ack(env, persisted)


def _store_events(terminal_doc, batch: wire.Batch, now: datetime) -> tuple[int, float | None]:
	"""Insert every event, deduped by natural identity.

	Returns rows held and the worst clock drift seen in this batch. Drift is
	measured only from realtime punches: a buffered batch describes the backlog,
	not the clock as it is now.
	"""
	site_tz = site_timezone(terminal_doc)
	device_tz = terminal_doc.get("device_timezone") or site_tz
	tolerance = int(settings().drift_tolerance_minutes or 15)
	# Snapshot the payroll dimension once, not per event.
	site_company = (
		frappe.db.get_value("Attendance Site", terminal_doc.get("site"), "company")
		if terminal_doc.get("site")
		else None
	)

	keys = [hashlib.sha1(f"{terminal_doc.name}|{event.key}".encode()).hexdigest() for event in batch.events]
	existing = (
		set(frappe.get_all("Attendance Event", filters={"name": ("in", keys)}, pluck="name", limit=len(keys)))
		if keys
		else set()
	)
	# Dedupe is batch-local as well as durable. The old loop only checked the
	# database set it fetched before the insert, so two identical records in one
	# upload inserted the first, failed the second on the primary key twice, and
	# did not count it — the ack under-reported and the device re-sent.
	seen = set(existing)

	held = 0
	worst_drift: float | None = None
	received = datetime.now(UTC)

	for event, key in zip(batch.events, keys):
		if key in seen:
			if event.kind is Kind.TEMPLATE:
				_repair_template(key, event, terminal_doc)
			held += 1  # a resend of a record we already hold still counts as held
			continue

		effective = wire.at_site(event.device_time, device_tz=device_tz, site_tz=site_tz)
		# Secrets never reach the event log: `password` is dropped outright (we
		# never need to echo a credential back), and the template blob is moved to
		# a private file below.
		payload = wire.parse.redact(dict(event.payload))
		blob = payload.pop("tmp", "")
		# Save the bytes before the row exists, so `payload` is final at insert and
		# the append-only controller is true rather than bypassed. The File is
		# attached to the event key; a poison row can leave an orphan file, which
		# is preferable to rewriting a fact after the fact.
		if blob and event.kind is Kind.TEMPLATE:
			file_url = _save_template_file(key, payload, blob)
			if file_url:
				payload["file_url"] = file_url
			else:
				# Keep the fact that the bytes existed; the projection reports
				# "template file could not be saved" instead of "no payload".
				payload["save_error"] = 1

		clock_suspect = 0
		if event.kind is Kind.PUNCH and event.device_time and batch.table is Table.RTLOG:
			drift = wire.drift_seconds(event.device_time, received_at=received, device_tz=device_tz)
			clock_suspect = int(drift is not None and abs(drift) > tolerance * 60)
			if drift is not None and (worst_drift is None or abs(drift) > abs(worst_drift)):
				worst_drift = drift

		row = {
			"name": key,
			"event_key": key,
			"terminal": terminal_doc.name,
			# Snapshot the location at receipt. A terminal can be moved between
			# sites; history must keep the site the punch happened at.
			"site": terminal_doc.get("site"),
			"company": site_company,
			"kind": str(event.kind),
			"pin": (event.pin or "")[:140],
			"punch_state": event.state,
			"verify": event.verify,
			"device_time": event.device_time,
			"effective_time": effective,
			"received_at": now,
			"status": "unparsed" if event.kind is Kind.UNPARSED else "recorded",
			"reason": (payload.get("reason") or "")[:140],
			"clock_suspect": clock_suspect,
			"attempts": 0,
			"payload": _payload_json(payload, key),
			"raw": scrub(event.raw),
		}

		frappe.db.savepoint("attendance_ingest")
		try:
			doc = frappe.get_doc({"doctype": "Attendance Event", **row}).insert(  # noqa: WA003 - no session; scope is the serial
				ignore_permissions=True
			)
		except Exception:
			# One poison row (over-long field, unencodable payload) must not block
			# every later punch behind it. Keep the fact, drop the detail.
			frappe.db.rollback(save_point="attendance_ingest")
			fallback = {
				**row,
				"status": "unparsed",
				"reason": "row rejected by storage",
				"payload": json.dumps({"reason": "row rejected by storage"}),
				"raw": scrub(event.raw)[:2000],
			}
			try:
				doc = frappe.get_doc({"doctype": "Attendance Event", **fallback}).insert(  # noqa: WA003
					ignore_permissions=True
				)
			except Exception:
				frappe.db.rollback(save_point="attendance_ingest")
				frappe.log_error(title="Attendance: event could not be stored", message=f"key={key}")
				continue
		else:
			frappe.db.release_savepoint("attendance_ingest")

		# Only now is the row durable. A row that failed both inserts is not
		# counted, so the ack can never claim more than we hold.
		seen.add(key)
		held += 1

	return held, worst_drift


def _payload_json(payload: dict, key: str) -> str:
	encoded = json.dumps(payload, default=str)
	if len(encoded) > MAX_PAYLOAD_BYTES:
		# Keep the pointer to the private file: dropping it orphaned a template
		# that had already been written.
		return json.dumps(
			{
				"reason": "payload too large",
				"sha256": payload.get("sha256", ""),
				"file_url": payload.get("file_url", ""),
				"key": key,
			}
		)
	return encoded


def _repair_template(key: str, event, terminal_doc) -> None:
	"""Complete a capture whose bytes failed to save the first time.

	A template is identified by its bytes, so the device's answer to a re-pull is
	an exact duplicate of the event that failed to write its file. Dropping it as
	a resend makes the failure permanent: the original row says "the bytes
	existed but were not saved", and a new row can never share its identity.
	Save the file onto the existing event and let projection retry it.
	"""
	stored = frappe.db.get_value("Attendance Event", key, "payload")
	try:
		payload = json.loads(stored or "{}")
	except ValueError:  # noqa: WA005 - an unreadable payload cannot be repaired; the event stays held
		return
	if not payload.get("save_error"):
		return
	blob = (event.payload or {}).get("tmp") or ""
	if not blob:
		return
	file_url = _save_template_file(key, payload, blob)
	if not file_url:
		return
	payload.pop("save_error", None)
	payload["file_url"] = file_url
	frappe.db.set_value(
		"Attendance Event",
		key,
		{"payload": json.dumps(payload), "status": "recorded", "reason": "", "attempts": 0},
		update_modified=False,
	)
	# The projection is a separate job; the caller's commit covers this write.
	_queue_projection(terminal_doc.name)


def _save_template_file(key: str, payload: dict, blob: str) -> str:
	"""Write the template once, privately, and return its URL (or "").

	The File write needs a system identity: device requests are Guest, and
	``save_file`` is permission-checked, so under Guest every capture was held
	as "template file could not be saved". Scoped here rather than in the
	renderer so the caller's session is untouched.
	"""
	try:
		content = base64.b64decode(blob + "=" * (-len(blob) % 4))
		with as_system_user():
			saved = save_file(
				f"{key[:16]}-{payload.get('modality')}-{payload.get('slot')}-{payload.get('index')}.dat",
				content,
				"Attendance Event",
				key,
				is_private=True,
			)
		return saved.file_url
	except Exception:
		# Keep the traceback: the bare event key made a permission failure look
		# like a missing payload on 2026-11-27.
		frappe.log_error(
			title="Attendance: template file not saved",
			message=f"event={key}\n{frappe.get_traceback()}",
		)
		return ""


def _confirm_pull(terminal_doc, batch: wire.Batch, now: datetime) -> None:
	"""Close the Pull command that a template upload answers.

	A ``DATA QUERY`` is not acknowledged on ``/iclock/devicecmd``; the template
	arrives on ``/iclock/querydata`` instead. Leaving the command ``sent`` makes
	``next_commands`` resend it every minute, so the terminal uploads the same
	template again until the attempt cap. The upload itself is the ack.
	"""
	observed = {
		(str(event.pin or ""), str(event.payload.get("modality")))
		for event in batch.events
		if event.kind is Kind.TEMPLATE
	}
	if not observed:
		return
	rows = frappe.get_all(
		"Terminal Command",
		filters={"terminal": terminal_doc.name, "op": str(Op.QUERY_BIODATA), "state": "sent"},
		fields=["name", "pin", "effect_key"],
		limit=20,
	)
	for row in rows:
		if (str(row.pin or ""), str(row.effect_key or "")) in observed:
			frappe.db.set_value(
				"Terminal Command",
				row.name,
				{
					"state": "acked",
					"return_code": 0,
					"closed_on": now,
					"reason": "query answered by template upload",
				},
				update_modified=False,
			)


def _advance_cursor(terminal_doc, batch: wire.Batch) -> None:
	"""Move the upload cursor forward, only for a batch we have stored."""
	stamp = (batch.stamp or "").strip()
	if not stamp or stamp in SENTINEL_STAMPS:
		return
	field = "attlog_stamp" if batch.table is Table.ATTLOG else "operlog_stamp"
	current = (terminal_doc.get(field) or "").strip()
	if current.isdigit() and stamp.isdigit() and int(stamp) <= int(current):
		return
	frappe.db.set_value("Attendance Terminal", terminal_doc.name, field, stamp, update_modified=False)
	setattr(terminal_doc, field, stamp)


def _store_capabilities(terminal_doc, caps: dict) -> None:
	if not caps:
		return
	profile = wire.profile_from(caps)
	values = {
		"firmware_version": profile.firmware,
		"device_model": profile.model,
		"platform": profile.platform,
		"max_users": profile.max_users,
		"fp_major": profile.fp_major,
		"supported_biometrics": ", ".join(sorted(wire.Modality.LABELS.get(m, str(m)) for m in profile.modalities)),
		# The machine copy. ``supported_biometrics`` is a presentation string;
		# parsing it back into codes made a lossy label the logic input.
		"modality_codes": ",".join(str(m) for m in sorted(profile.modalities)),
		# The raw bitmap must survive: it is echoed in the next handshake so the
		# terminal keeps uploading the modalities it has.
		"multibio_support": profile.multibio,
	}
	if not frappe.db.has_column("Attendance Terminal", "modality_codes"):
		# A partially migrated site can still identify itself; the codes arrive
		# with the next migrate.
		values.pop("modality_codes")
	frappe.db.set_value(
		"Attendance Terminal",
		terminal_doc.name,
		{k: v for k, v in values.items() if v not in (None, "")},
		update_modified=False,
	)


def _queue_projection(serial: str) -> None:
	# Coalesce bursts: one worker drains everything that arrived in the window.
	from .throttle import once

	if not once(f"drain:{serial}", 5):
		return
	frappe.enqueue(
		"washingtonia_attendance.attendance_ops.project.drain_terminal",
		queue="short",
		terminal=serial,
		timeout=600,
		enqueue_after_commit=True,
	)


def _queue_info_once(serial: str) -> None:
	if frappe.db.exists(
		"Terminal Command", {"terminal": serial, "op": str(Op.INFO), "state": ("in", ["queued", "sent"])}
	):
		return
	commands.queue_lines(serial, Op.INFO, wire.info().lines, kind="Refresh Info")


def _queue_reconcile(serial: str) -> None:
	from . import reconcile

	reconcile.queue_serial(serial)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def next_commands(serial: str) -> str:
	"""Claim and return the lines this terminal should execute now (or ``OK``).

	Claiming is atomic (`FOR UPDATE SKIP LOCKED`), so two concurrent polls — a
	retrying proxy, two connections — cannot both send the same line.
	"""
	terminal_doc = terminal(serial)
	touch(terminal_doc)

	now = now_datetime()
	cutoff = add_to_date(now, seconds=-RESEND_AFTER_SECONDS)
	attempts_cap = int(settings().max_command_attempts or 5)

	rows = frappe.db.sql(  # noqa: WA001 - row locks are the claim mechanism
		"""select name, payload, attempts, kind, op from `tabTerminal Command`
		where terminal = %s
		  and (state = 'queued' or (state = 'sent' and sent_on < %s))
		order by creation, name
		limit %s
		for update skip locked""",
		(serial, cutoff, MAX_COMMAND_LINES),
		as_dict=True,
	)
	if not rows:
		return "OK"

	lines: list[str] = []
	size = 0
	for row in rows:
		attempts = row.attempts or 0
		if attempts >= attempts_cap:
			commands.close(row.name, "dead", None, "attempt limit reached")
			continue
		try:
			op = Op(row.op)
		except ValueError:
			op = None
		if op in DESTRUCTIVE_OPS and attempts >= 1:
			# Never auto-retry a reboot or a door unlock: the device may have acted
			# on it and the ack been lost.
			commands.close(row.name, "dead", None, "destructive command not retried")
			continue
		payload = row.payload or ""
		if len(payload) > MAX_COMMAND_BYTES:
			# A single line larger than the polling envelope would be selected
			# forever, never sent, and would suppress every later update for that
			# PIN through the open-command guard. Close it with a reason instead.
			commands.close(row.name, "dead", None, "line exceeds the polling envelope")
			continue
		if size + len(payload) > MAX_COMMAND_BYTES:
			break  # leave the rest queued for the next poll
		lines.append(payload)
		size += len(payload)
		frappe.db.set_value(
			"Terminal Command",
			row.name,
			{"state": "sent", "sent_on": now, "attempts": attempts + 1},
			update_modified=False,
		)
	return "\n".join(lines) or "OK"


def apply_acks(serial: str, body: str) -> None:
	"""Grade each acknowledgement against the typed line that produced it.

	Guards that matter: only a line this terminal was actually sent may change
	state, only once, and only within the ack window. A duplicate or spoofed ack
	cannot downgrade an `acked` line, and `wire_id` comes from ``secrets`` so it
	cannot be guessed.

	A rejection of a user or template verb is also a dialect fact. It is learned
	per axis from the value that was actually rendered, so ``-629`` and ``-1004``
	both teach the user axis (the old learner ran only for ``failed``, and
	``-629`` was graded ``unsupported``, so it could never fire).
	"""
	from .throttle import once

	now = now_datetime()
	for ack in wire.parse_ack(body):
		row = frappe.db.get_value(
			"Terminal Command",
			{"wire_id": ack.command_id, "terminal": serial},
			["name", "state", "op", "kind", "axis", "sent_on", "payload"],
			as_dict=True,
		)
		if not row:
			if once(f"ack-unknown:{serial}", 600):
				frappe.log_error(
					title="Attendance: ack for an unknown command",
					message=f"SN={serial} wire_id={ack.command_id} body={body!r}",
				)
			continue
		if row.state != "sent":
			continue  # terminal already decided; duplicates cannot rewrite it
		if row.sent_on and (now - row.sent_on).total_seconds() > ACK_WINDOW_SECONDS:
			continue

		# An INFO reply arrives as extra lines after the ack. It is the only
		# capability source on firmware whose registry/options body is empty.
		if ack.extra:
			_capture_info(serial, ack.extra)

		op = _op_of(row)
		state = wire.grade(op, ack.return_code)
		response = (ack.command or "") + (" " + ack.extra if ack.extra else "")
		commands.close(row.name, state, ack.return_code, response)

		learned = _learn_dialect(serial, op, ack.return_code, row.axis or "")
		if state == "acked" and op is Op.UPSERT_USER:
			# The profile exists now; templates go on the next pass. This is the
			# two-press fan-out without the operator's second press.
			_queue_converge(serial)
		elif learned is not None:
			_queue_reconcile(serial)


_LEGACY_OP = {
	"Update User": Op.UPSERT_USER,
	"Enroll User": Op.UPSERT_USER,
	"Delete User": Op.DELETE_USER,
	"Push Template": Op.PUT_TEMPLATE,
	"Pull Palm": Op.QUERY_BIODATA,
	"Pull Fingerprint": Op.QUERY_BIODATA,
	"Pull Face": Op.QUERY_BIODATA,
	"Pull From Device": Op.CHECK,
}


def _op_of(row) -> Op:
	try:
		return Op(row.op)
	except (ValueError, TypeError):  # noqa: WA005 - a historical row without a typed op
		# A row queued by the previous model has no op. It can only be an old
		# line that was already in flight at deploy time; grade it conservatively.
		return _LEGACY_OP.get(row.kind or "", Op.INFO)


def _learn_dialect(serial: str, op: Op, code: int | None, sent: str):
	"""Flip one dialect axis from a rejection, never both and never twice."""
	if op not in USER_OPS and op is not Op.PUT_TEMPLATE:
		return None
	current = frappe.db.get_value(
		"Attendance Terminal", serial, ["user_dialect", "template_dialect"], as_dict=True
	)
	if not current:
		return None
	dialect = wire.Dialect.from_row(current.user_dialect or "", current.template_dialect or "")
	learned = wire.learn(dialect, op, code, sent)
	if learned is None:
		return None
	values = learned.row_values()
	if values:
		frappe.db.set_value("Attendance Terminal", serial, values, update_modified=False)
	return learned


def _queue_converge(serial: str) -> None:
	from . import reconcile

	reconcile.after_effect_ack(serial)


def _capture_info(serial: str, extra: str) -> None:
	"""Parse an INFO reply block into the terminal profile.

	Some firmware answers the registry and ``table=options`` posts with an empty
	body and reports capabilities only in the INFO command's trailing lines. If
	that reply is discarded, convergence waits for a profile that never arrives.
	"""
	caps = wire.parse_capabilities(extra)
	if not caps:
		return
	if not any(key in caps for key in ("fwversion", "firmwareversion", "maxusercount", "multibiodatasupport")):
		return
	terminal_doc = terminal(serial)
	was_known = bool(terminal_doc.get("firmware_version"))
	_store_capabilities(terminal_doc, caps)
	if not was_known:
		_queue_reconcile(serial)
