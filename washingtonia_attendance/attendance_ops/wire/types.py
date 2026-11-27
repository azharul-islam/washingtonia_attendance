"""Typed protocol values.

Two rules govern this module, and both exist because the previous
implementation broke them:

1. A value that came from a terminal is a *fact*, including its absence.
   Nothing here carries a default that could later be written back to a
   device. ``None``/``""`` means "the terminal did not tell us", which the
   command builder treats as "do not write".
2. An event is identified by what the device said, not by when we received it,
   so a re-sent line dedupes and a genuinely repeated punch does not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from .dialect import Dialect

# Privilege codes as reported by ZKTeco (``privilege=14`` on the pilot's
# super admin). Anything at or above ADMIN is the terminal's own account:
# never an employee, never deleted or rewritten by us.
ADMIN_PRIVILEGES = frozenset({6, 14})
SUPER_ADMIN = 14


class Kind(StrEnum):
	PUNCH = "punch"
	ACCESS = "access"
	USER = "user"
	TEMPLATE = "template"
	UNPARSED = "unparsed"


class Table(StrEnum):
	ATTLOG = "ATTLOG"
	RTLOG = "rtlog"
	OPERLOG = "OPERLOG"
	USER = "user"
	BIODATA = "biodata"
	OPTIONS = "options"
	OTHER = "other"


class Modality:
	"""Biometric types as they appear in ``biodata``/``FINGERTMP`` records."""

	FINGERPRINT = 1
	FACE = 9
	PALM = 8

	LABELS = {FINGERPRINT: "fingerprint", FACE: "face", PALM: "palm", 2: "card", 3: "password"}

	# ``verifytype`` on a punch record. It is a different table from the
	# template modality above: the same fleet reports a palm punch as 25 while
	# the template is type 8, which is why the two maps are separate. Evidence:
	# on 2026-11-27 a palm punch recorded verifytype=25 and the same person's
	# fingerprint recorded 1.
	PUNCH_METHODS = {
		1: "Fingerprint",
		2: "Fingerprint",
		3: "Password",
		4: "Card",
		8: "Palm",
		9: "Face",
		15: "Face",
		25: "Palm",
	}


@dataclass(frozen=True)
class Event:
	kind: Kind
	raw: str = ""
	pin: str = ""
	device_time: datetime | None = None
	# Only what the device asserted: "IN", "OUT", or "" when it sent no state.
	state: str = ""
	verify: str = ""
	payload: dict = field(default_factory=dict)

	@property
	def key(self) -> str:
		"""Stable identity for dedupe.

		A terminal resends a record after a lost ack, so identical lines must
		collapse. A second punch at a different time is a different record even
		if everything else matches.

		``record_id=0`` is a real id (an RTLOG normal punch uses ``event=0``), so
		presence is tested, not truthiness. Template identity includes the flags
		the device can change without changing the bytes: a re-enrolment that
		only flips ``duress`` must not be deduped as a resend.
		"""
		when = self.device_time.isoformat() if self.device_time else ""
		if self.kind is Kind.PUNCH:
			# The device's own record id/status distinguishes two records at the
			# same second that both map to an empty IN/OUT state.
			record = self.payload.get("record_id")
			if record is None:
				record = self.payload.get("event", "")
			return f"punch|{self.pin}|{when}|{self.state}|{self.verify}|{record}"
		if self.kind is Kind.USER:
			# Every field that can change a user is part of the identity, so a
			# credential or validity-window change is a new observation. Otherwise
			# a password/card change would be silently deduped away.
			fields = (
				self.pin,
				self.payload.get("name", ""),
				self.payload.get("privilege"),
				self.payload.get("group", ""),
				self.payload.get("start", ""),
				self.payload.get("end", ""),
				self.payload.get("disable", ""),
				self.payload.get("verify", ""),
				self.payload.get("password_present", ""),
				self.payload.get("card_present", ""),
			)
			return "user|" + "|".join(str(part) for part in fields)
		if self.kind is Kind.TEMPLATE:
			# The device names two positions: ``No`` (finger/face slot) and
			# ``Index`` (template within that slot). Both are part of identity;
			# collapsing them made two face templates overwrite each other. The
			# checksum is what makes a *re-enrolment in the same slot* a new record
			# instead of a resend (the raw line has its template redacted).
			return (
				f"tpl|{self.pin}|{self.payload.get('modality')}|"
				f"{self.payload.get('slot')}|{self.payload.get('index')}|"
				f"{self.payload.get('sha256', '')}|"
				f"{self.payload.get('major')}|{self.payload.get('minor')}|"
				f"{self.payload.get('format')}|{self.payload.get('valid')}|"
				f"{self.payload.get('duress')}"
			)
		return f"{self.kind}|{self.pin}|{when}|{self.raw}"


@dataclass(frozen=True)
class Batch:
	"""One upload, parsed. ``count`` is what we hold, not what was sent."""

	table: Table
	events: tuple[Event, ...] = ()
	tablename: str = ""
	stamp: str | None = None
	capabilities: dict = field(default_factory=dict)
	# Non-fatal notes (a line we could not parse, a duplicate table name...).
	notes: tuple[str, ...] = ()

	@property
	def count(self) -> int:
		return len(self.events)

	@property
	def stampable(self) -> bool:
		"""Only tables whose cursor the firmware advances may store a stamp."""
		return self.table in (Table.ATTLOG, Table.OPERLOG)


@dataclass(frozen=True)
class TerminalProfile:
	"""What a terminal has told us about itself.

	Every field is optional. ``modalities`` empty means "unknown", and unknown
	never authorises a template push.

	``multibio`` is the raw ``MultiBioDataSupport`` bitmap the terminal reported.
	It is echoed verbatim in the handshake: newer firmware only uploads a
	locally-enrolled template when the server advertises the matching slot.
	"""

	firmware: str = ""
	model: str = ""
	platform: str = ""
	max_users: int | None = None
	modalities: frozenset[int] = frozenset()
	fp_major: int | None = None
	fp_minor: int | None = None
	multibio: str = ""
	# Persisted labels from ``Attendance Terminal``. Empty means the axis is not
	# decided yet; the renderer uses a hint and learns from a rejection. The two
	# axes are independent on purpose: see :mod:`.dialect`.
	user_dialect: str = ""
	template_dialect: str = ""

	@property
	def dialect(self) -> Dialect:
		return Dialect.from_row(self.user_dialect, self.template_dialect)


@dataclass(frozen=True)
class AckLine:
	"""One device acknowledgement, as parsed from ``/iclock/devicecmd``."""

	command_id: str
	return_code: int | None
	command: str = ""
	extra: str = ""
