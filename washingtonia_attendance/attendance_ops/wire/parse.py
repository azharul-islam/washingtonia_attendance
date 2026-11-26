"""Bytes to facts.

The previous adapter decoded inside the same function that wrote to the
database and built command strings, so a parse bug could only be found by
watching a terminal misbehave. Here parsing is total: every input produces a
:class:`Batch`, anything unreadable becomes an ``UNPARSED`` event (which is
persisted and visible), and nothing in this module can raise for a malformed
payload.

Wire shapes are taken from the recorded payloads under ``tests/fixtures/`` and
the ZKTeco ADMS push-protocol notes.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re

from .clock import parse_wire
from .types import Batch, Event, Kind, Modality, Table, TerminalProfile

# ``KEY=`` where KEY is a bare identifier. Values run to the next match for
# space-separated records, so a name with spaces survives.
_KV_HEAD = re.compile(r"(?<!\S)([A-Za-z][A-Za-z0-9_]*)=")
_TAB = "\t"

# Channels that are valid protocol traffic but not attendance. They are
# acknowledged and dropped, not stored: keeping biometric photos would be a
# privacy problem, and turning door status into `unparsed` would leave health
# permanently orange.
NOISY_TABLES = {"rtstate", "attphoto", "photo"}


def kv(text: str) -> dict[str, str]:
	"""Parse ``k=v`` pairs from a tab- or space-separated record.

	One tokenizer for both shapes: a value runs to the next ``KEY=`` token, so a
	name with spaces survives, and a record that mixes tabs and spaces (common on
	ZAM230) cannot mis-key a field. Keys are lowercased because ZAM230 reports
	``privilege`` where classic firmware reports ``Pri`` — the spelling
	difference that demoted a super admin.
	"""
	text = (text or "").strip().strip("\x00")
	if not text:
		return {}
	starts = [match.start() for match in _KV_HEAD.finditer(text)]
	if not starts:
		return {}
	chunks: list[str] = []
	if starts[0] > 0:
		chunks.append(text[: starts[0]])
	for index, start in enumerate(starts):
		end = starts[index + 1] if index + 1 < len(starts) else len(text)
		chunks.append(text[start:end])

	pairs: dict[str, str] = {}
	for chunk in chunks:
		key, sep, value = chunk.strip().partition("=")
		key = key.strip()
		if not sep or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", key):
			continue
		pairs[key.lower()] = value.strip()
	return pairs


def _lines(body: str) -> list[str]:
	return [line for line in (body or "").replace("\r\n", "\n").split("\n") if line.strip()]


# A raw line is kept for forensics, but never with secret material in it.
_SECRET_VALUE = re.compile(r"(?i)\b(password|passwd|tmp|template)=([^\t\s]*)")
MAX_RAW = 64 * 1024


def scrub(raw: str) -> str:
	"""Redact secret values and cap size before a line is persisted."""
	text = _SECRET_VALUE.sub(lambda match: f"{match.group(1)}=<redacted>", raw or "")
	if len(text) > MAX_RAW:
		return text[:MAX_RAW] + "…<truncated>"
	return text


def _unparsed(line: str, reason: str, pin: str = "") -> Event:
	return Event(kind=Kind.UNPARSED, raw=line, pin=pin, payload={"reason": reason})


def _first(data: dict[str, str], *keys: str) -> str | None:
	"""First key that is *present*, not first that is truthy.

	``no=0 index=8`` must read the slot the record actually names.
	"""
	for key in keys:
		if key in data:
			return data[key]
	return None


def _int(value: str | None) -> int | None:
	try:
		return int(str(value).strip())
	except (TypeError, ValueError):  # noqa: WA005 - None is "the device did not say"
		return None


# ---------------------------------------------------------------------------
# Attendance logs
# ---------------------------------------------------------------------------

_POSITIONAL_STATE = {"0": "IN", "1": "OUT"}
_WHITESPACE = re.compile(r"\s+")


def _attlog(body: str) -> list[Event]:
	"""Batch upload: ``PIN\tTIME\tSTATUS\tVERIFY\t...\tID``."""
	events: list[Event] = []
	for line in _lines(body):
		parts = line.split(_TAB) if _TAB in line else _WHITESPACE.split(line.strip())
		if len(parts) < 2:
			events.append(Event(kind=Kind.UNPARSED, raw=line, payload={"reason": "short ATTLOG line"}))
			continue
		pin = parts[0].strip()
		when = parse_wire(parts[1])
		status = parts[2].strip() if len(parts) > 2 else ""
		verify = parts[3].strip() if len(parts) > 3 else ""
		record_id = _int(parts[7]) if len(parts) > 7 else None
		if when is None or not pin:
			events.append(Event(kind=Kind.UNPARSED, raw=line, pin=pin, payload={"reason": "bad ATTLOG time"}))
			continue
		events.append(
			Event(
				kind=Kind.PUNCH,
				raw=line,
				pin=pin,
				device_time=when,
				# Only assert a state the device actually sent. Claiming IN for a
				# break/O.T. code is how a shift configured "by log type" starts
				# rejecting every punch.
				state=_POSITIONAL_STATE.get(status, ""),
				verify=verify,
				payload={"status": status, "record_id": record_id, "source": Table.ATTLOG},
			)
		)
	return events


def _rtlog(body: str) -> list[Event]:
	"""Realtime log: one ``k=v`` record per line, attendance and door mixed."""
	events: list[Event] = []
	for line in _lines(body):
		data = kv(line)
		if not data:
			events.append(Event(kind=Kind.UNPARSED, raw=line, payload={"reason": "no k=v pairs"}))
			continue
		pin = (data.get("pin") or data.get("pinno") or "").strip()
		when = parse_wire(data.get("time"))
		event_code = _int(data.get("event")) or 0
		verify = (data.get("verifytype") or data.get("verify") or "").strip()
		inout = (data.get("inoutstatus") or data.get("inout") or "").strip()

		# A door/duress record shares the channel. Classifying here, at parse
		# time, is what keeps it out of the check-in path and out of the inbox.
		door = event_code >= 100 or (_int(verify) or 0) >= 100 or pin in ("", "0")
		events.append(
			Event(
				kind=Kind.ACCESS if door else Kind.PUNCH,
				raw=line,
				pin=pin,
				device_time=when,
				state=_POSITIONAL_STATE.get(inout, ""),
				verify=verify,
				payload={
					"event": event_code,
					"inout": inout,
					"card": data.get("cardno", ""),
					"source": Table.RTLOG,
				},
			)
		)
	return events


def _operlog(body: str) -> list[Event]:
	"""Operation log: user/enrolment records pushed by the terminal.

	Shape varies by firmware (``USER PIN=1 Name=…`` today, positional on older
	units). A positional ``OPLOG`` line is an operation record, not a roster
	row: keeping it as ACCESS preserves it for forensics without counting it as
	an unparseable line on every report. Anything else without ``k=v`` pairs is
	still preserved as UNPARSED, because this is the only channel that carries
	device-side names.
	"""
	events: list[Event] = []
	for line in _lines(body):
		head = line.split(None, 1)
		record = head[0].upper()
		data = kv(line)
		if not data:
			if record == "OPLOG":
				events.append(_oplog(line))
			else:
				events.append(Event(kind=Kind.UNPARSED, raw=line, payload={"reason": "positional OPERLOG"}))
			continue
		pin = (data.get("pin") or data.get("uid") or "").strip()
		if record in ("USER", "ENROLL_USER"):
			events.append(_user_event(line, data, pin))
		elif record in ("FP", "FACE", "BIODATA"):
			modality = {"FP": 1, "FACE": 9}.get(record)
			events.extend(_template_event(line, data, pin, modality))
		else:
			events.append(Event(kind=Kind.UNPARSED, raw=line, pin=pin, payload={"record": record}))
	return events


_OPLOG_TIME = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")


def _oplog(line: str) -> Event:
	"""A positional operation record: ``OPLOG <op> <user> <time> ...``.

	It names an action the terminal performed — a door, a menu, an enrolment —
	not a person and not a punch. The timestamp is kept when the line carries
	one; the raw line remains the evidence.
	"""
	match = _OPLOG_TIME.search(line)
	when = parse_wire(match.group(0).replace("T", " ")) if match else None
	return Event(kind=Kind.ACCESS, raw=line, device_time=when, payload={"record": "OPLOG"})


# ---------------------------------------------------------------------------
# User and template tables
# ---------------------------------------------------------------------------


def _user_event(line: str, data: dict[str, str], pin: str) -> Event:
	privilege = _int(_first(data, "privilege", "pri"))
	name = _first(data, "name", "username") or ""
	password = _first(data, "password", "passwd") or ""
	card = _first(data, "cardno", "card") or ""
	return Event(
		kind=Kind.USER,
		raw=line,
		pin=pin,
		payload={
			"name": name,
			"privilege": privilege,
			# Presence is what the reconciler needs; the value is redacted by
			# ingest and stored on the terminal-user record, never in the event.
			"password": password,
			"password_present": bool(password),
			"card": card,
			"card_present": bool(card),
			# "Reported" and "non-empty" are different facts. A user table that
			# says ``cardno=`` means the card was removed; a line that omits the
			# key means the terminal did not say. Only the former may clear ours.
			"card_reported": "cardno" in data or "card" in data,
			"group": _first(data, "group", "grp") or "",
			"start": _first(data, "starttime", "start") or "",
			"end": _first(data, "endtime", "end") or "",
			"disable": _first(data, "disable") or "",
			"verify": _first(data, "verify") or "",
			"uid": _first(data, "uid") or "",
		},
	)


def _template_event(line: str, data: dict[str, str], pin: str, default_modality: int | None) -> list[Event]:
	modality = _int(_first(data, "type")) or default_modality
	if modality is None:
		return [Event(kind=Kind.UNPARSED, raw=line, pin=pin, payload={"reason": "no modality"})]
	blob = _first(data, "tmp", "template", "data") or ""
	# The device names two positions: ``No``/``FID`` is the finger or face slot,
	# ``Index`` is the template number within it. They are independent; a face
	# unit reuses ``No`` for several faces, and a finger can hold several
	# templates. Keep both.
	slot = _int(_first(data, "no", "fid")) or 0
	position = _int(_first(data, "index")) or 0
	decoded = _b64decode(blob)
	return [
		Event(
			kind=Kind.TEMPLATE,
			raw=line,
			pin=pin,
			payload={
				"modality": modality,
				"slot": slot,
				"index": position,
				"size": _int(_first(data, "size")) or len(decoded),
				"major": _int(_first(data, "majorver", "major")) or 0,
				"minor": _int(_first(data, "minorver", "minor")) or 0,
				# Absent flags are recorded as the device's default only because
				# every firmware observed so far sends them; the stored template
				# carries them through a re-push so a duress template stays duress.
				"format": _int(_first(data, "format")) or 0,
				"valid": _int(_first(data, "valid")) if "valid" in data else 1,
				"duress": _int(_first(data, "duress")) if "duress" in data else 0,
				"sha256": hashlib.sha256(decoded).hexdigest() if decoded else "",
				# base64 payload; ingest moves this to a private file and drops it
				"tmp": blob,
			},
		)
	]


def _b64decode(value: str) -> bytes:
	try:
		return base64.b64decode(value + "=" * (-len(value) % 4))
	except (ValueError, TypeError, binascii.Error):  # noqa: WA005 - empty means unusable
		return b""


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

# Values that must never reach the event log. Presence flags stay, because the
# reconciler needs to know whether the terminal holds a credential — it just
# does not need the credential itself in an append-only, 90-day-retained table.
SECRET_KEYS = ("password",)


def redact(payload: dict) -> dict:
	"""Drop secret values, keep the facts about them."""
	return {key: value for key, value in (payload or {}).items() if key not in SECRET_KEYS}


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------

_CAP_PAIR = re.compile(r"~?([A-Za-z][A-Za-z0-9_]*)=([^,\n]*)")


def parse_capabilities(text: str) -> dict:
	"""Normalise a registry/options/INFO reply into lowercase keys.

	Deliberately lossless and unopinionated: the terminal stores this dict, and
	:func:`profile_from` is the one place that interprets it.
	"""
	caps: dict[str, str] = {}
	for key, value in _CAP_PAIR.findall(text or ""):
		caps[key.lower()] = value.strip()
	return caps


def profile_from(caps: dict) -> TerminalProfile:
	"""Interpret observed capabilities.

	``modalities`` stays empty when the terminal did not say — and an empty set
	means "unknown", which withholds template pushes rather than guessing.
	"""
	modalities: set[int] = set()
	for key, modality in (("maxfingercount", 1), ("maxfingerprintcount", 1), ("maxfacecount", 9), ("maxpalmcount", 8)):
		if (_int(caps.get(key)) or 0) > 0:
			modalities.add(modality)
	# ``MultiBioDataSupport=0:1:0:…`` is a capability mask whose positions are
	# the same biometric type codes as ``biodata`` records (1 finger, 8 palm,
	# 9 face). Merge it even when count fields are present: on this fleet both
	# count fields are populated, so the old fallback-only rule silently hid
	# palm and then withheld palm templates as "not reported".
	mask = caps.get("multibiodatasupport", "")
	if mask:
		for slot, value in enumerate(mask.split(":")):
			if slot in (Modality.FINGERPRINT, Modality.PALM, Modality.FACE) and (_int(value) or 0) > 0:
				modalities.add(slot)
	return TerminalProfile(
		firmware=(caps.get("fwversion") or caps.get("firmwareversion") or "").strip(),
		model=(caps.get("devicemodel") or caps.get("model") or caps.get("devicename") or "").strip(),
		platform=(caps.get("platform") or "").strip(),
		max_users=_int(caps.get("maxusercount")),
		modalities=frozenset(modalities),
		fp_major=_int(caps.get("fingerprintversion") or caps.get("fpversion")),
		fp_minor=_int(caps.get("fpversionminor")),
		multibio=(caps.get("multibiodatasupport") or "").strip(),
	)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def decode(envelope) -> Batch:
	"""Decode one request envelope. Never raises; unknown shapes become UNPARSED.

	The envelope already resolved the table from the request (``table``,
	``tablename`` or ``type``), so this function never guesses from the body.
	That is what stopped a complete palm reply on ``?type=BIODATA`` from being
	stored as ``unhandled table BIODATA``.
	"""
	table = envelope.table
	stamp = envelope.stamp
	# Only a ``tabledata``-shaped request echoes its table name. Everything else
	# uses the envelope's ack form; carrying the raw name here would make the
	# legacy ack path echo ``ATTLOG=n`` or ``BIODATA=n`` and loop the unit.
	from .envelope import AckForm

	name = envelope.table_raw if envelope.form is AckForm.TABLE_COUNT else ""

	if table is Table.OPTIONS:
		return Batch(Table.OPTIONS, capabilities=parse_capabilities(envelope.body), stamp=stamp)
	if table is Table.ATTLOG:
		return Batch(Table.ATTLOG, tuple(_attlog(envelope.body)), tablename=name, stamp=stamp)
	if table is Table.RTLOG:
		return Batch(Table.RTLOG, tuple(_rtlog(envelope.body)), tablename=name, stamp=stamp)
	if table is Table.OPERLOG:
		return Batch(Table.OPERLOG, tuple(_operlog(envelope.body)), tablename=name, stamp=stamp)
	if table is Table.USER:
		events: list[Event] = []
		for line in _lines(envelope.body):
			data = kv(line)
			if not data:
				events.append(_unparsed(line, "no k=v pairs"))
				continue
			pin = (data.get("pin") or data.get("uid") or "").strip()
			events.append(_user_event(line, data, pin))
		return Batch(Table.USER, tuple(events), tablename=name, stamp=stamp)
	if table is Table.BIODATA:
		events = []
		for line in _lines(envelope.body):
			data = kv(line)
			events.extend(_template_event(line, data, (data.get("pin") or "").strip(), None))
		return Batch(Table.BIODATA, tuple(events), tablename=name, stamp=stamp)

	raw = (envelope.table_raw or "").strip()
	echo = raw if envelope.form is AckForm.TABLE_COUNT else ""
	if raw.lower() in NOISY_TABLES:
		# Door status and photo uploads share the cdata channel. They are not
		# attendance and they are not errors: acknowledge so the terminal
		# advances, and store nothing. Turning them into `unparsed` events would
		# retain biometric photos and keep health permanently orange.
		return Batch(Table.OTHER, (), tablename=echo, stamp=stamp, notes=(f"{raw.lower()} ignored",))
	if not (envelope.body or "").strip():
		return Batch(Table.OTHER, (), tablename=echo, stamp=stamp)
	events = tuple(_unparsed(line, f"unhandled table {raw.lower() or '?'}") for line in _lines(envelope.body))
	return Batch(Table.OTHER, events, tablename=echo, stamp=stamp)


def parse_upload(
	table: str | None,
	body: str,
	*,
	tablename: str = "",
	stamp: str | None = None,
) -> Batch:
	"""Fixture/compatibility shim: build the envelope a cdata POST would.

	New code path is :func:`decode` with an :class:`~.envelope.Envelope` built
	by :func:`~.envelope.from_request`.
	"""
	from .envelope import from_request

	if not (table or "").strip() and tablename:
		table = "tabledata"
	return decode(
		from_request(
			"cdata",
			"",
			{"table": table or "", "tablename": tablename or "", "stamp": stamp or ""},
			body,
		)
	)


def parse_ack(body: str) -> list:
	"""Parse ``/iclock/devicecmd`` acknowledgements.

	One line per command line: ``ID=942&Return=0&CMD=SET OPTIONS``. Some firmware
	omits ``CMD``; a trailing non-ID line belongs to the previous ack. Duplicate
	ids are preserved here — the caller decides whether a repeated ack may change
	state (it may not).
	"""
	from .types import AckLine

	acks: list[AckLine] = []
	for line in _lines(body):
		# ``ID=1&Return=0&CMD=SET OPTIONS``; ``CMD`` may contain a space, so only
		# ``&`` and tabs are separators.
		data = kv(line.replace("&", _TAB))
		cmd_id = (data.get("id") or "").strip()
		if not cmd_id:
			if acks:
				# An INFO reply is a block of lines after the ack line, not one
				# line. Keep all of it; capability parsing needs the whole block.
				extra = f"{acks[-1].extra}\n{line.strip()}".strip()
				acks[-1] = AckLine(acks[-1].command_id, acks[-1].return_code, acks[-1].command, extra)
			continue
		acks.append(
			AckLine(
				command_id=cmd_id,
				return_code=_int(data.get("return")),
				command=(data.get("cmd") or "").strip(),
				extra="",
			)
		)
	return acks
