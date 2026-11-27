"""Intent to bytes.

This module is where ownership is enforced, not merely documented:

* ERPNext owns a user's **PIN and name** (and nothing else).
* The terminal owns **privilege, access group, validity window, disabled flag,
  verify mode, keypad password, card number, templates and clock**.

So :func:`render` of an ``UPSERT_USER`` has no way to express "send privilege 0"
or "clear the validity window" for a PIN the terminal has already reported. A
device-owned field is either omitted, or echoed from the last snapshot the
terminal itself reported. The previous implementation sent ``Group=1``,
``StartTime=0``, ``EndTime=0``, ``Disable=0`` and ``Verify=0`` on every rename —
which re-enabled deliberately disabled users and cleared access windows. That is
the class this file exists to make unrepresentable.

The one exception is a **create**: a PIN the terminal has never reported has no
state to preserve, and the ZAM230 fleet rejects a minimal line with Return=-1004
(verified on production, 2026-11-26). A create therefore sends the documented
creation form explicitly, including an empty ``CardNo=`` and the device defaults.

Dialect is not a boolean here. The user verb and the unified-template form are
independent axes (:mod:`.dialect`); each renderer is selected by its own axis.
The three near-identical biodata builders that drifted apart are now one loop
over a single ``(lower, Camel)`` field table.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from .clock import pack
from .dialect import Dialect, TemplateForm, UserVerb, user_hint
from .ops import Op
from .types import ADMIN_PRIVILEGES, Modality, TerminalProfile

# Fields we may write because the value originates in ERPNext.
OWNED_FIELDS = ("Pin", "Name")
# Fields the terminal owns. They are only ever echoed from observation.
DEVICE_FIELDS = ("CardNo", "Password", "Group", "StartTime", "EndTime", "Disable", "Verify")


@dataclass(frozen=True)
class DesiredUser:
	"""What ERPNext wants on the terminal. Only owned fields appear here."""

	pin: str
	name: str
	# Set only when a human deliberately makes someone an admin/enroller.
	privilege: int | None = None

	@property
	def is_admin(self) -> bool:
		return self.privilege is not None and self.privilege in ADMIN_PRIVILEGES


@dataclass(frozen=True)
class ObservedUser:
	"""What the terminal last reported.

	``None`` means "the terminal did not say", which the builder treats as "do not
	write". A default here is how a super admin was demoted and a keypad password
	erased.
	"""

	pin: str
	name: str = ""
	privilege: int | None = None
	privilege_known: bool = True
	password: str | None = None
	card: str | None = None
	group: str | None = None
	start: str | None = None
	end: str | None = None
	disable: str | None = None
	verify: str | None = None


@dataclass(frozen=True)
class Template:
	"""One biometric template, with the device's two independent positions.

	``slot`` is the finger/face slot the device reports as ``No``/``FID``;
	``index`` is the template number within that slot (``Index``). A finger can
	hold several templates, and face units reuse the same ``No`` for different
	faces — keying on one number loses one of them.
	"""

	pin: str
	modality: int = Modality.FINGERPRINT
	slot: int = 0
	index: int = 0
	major: int = 0
	minor: int = 0
	format: int = 0
	valid: int = 1
	duress: int = 0
	size: int = 0
	tmp: str = ""


@dataclass(frozen=True)
class Command:
	"""A typed intent. The op decides grading, retry policy and dialect axis."""

	op: Op
	pin: str = ""
	# "create" or "update"; empty derives from ``seen`` for the two wrappers.
	mode: str = ""
	user: DesiredUser | None = None
	seen: ObservedUser | None = None
	template: Template | None = None
	checksum: str = ""

	@property
	def effect(self) -> tuple[str, str]:
		"""The fact this command asserts, for the effect ledger.

		A user effect is keyed by the desired name so a rename is a new claim; a
		template effect by its *position and content*, not content alone: two
		templates can share bytes while living in different slots, and keying on
		the checksum alone made the second one look like a resend.
		"""
		if self.op is Op.UPSERT_USER and self.user is not None:
			return ("user", self.user.name)
		if self.op is Op.PUT_TEMPLATE and self.template is not None and self.checksum:
			return ("template", template_effect(self.template, self.checksum))
		return ("", "")


def template_effect(template: Template, checksum: str) -> str:
	"""Stable identity of one template on one device."""
	return f"{template.modality}:{template.slot}:{template.index}:{checksum}"


@dataclass(frozen=True)
class CommandPlan:
	lines: tuple[str, ...] = ()
	# Why a template or field was withheld. Surfaced in the UI and on the
	# command row, so "successful" never hides a credential that did not go.
	skipped: tuple[str, ...] = ()
	# The dialect value actually rendered, so a rejection can flip the right axis.
	axis: str = ""

	def __bool__(self) -> bool:
		return bool(self.lines)


def wire_line(wire_id: str | int, text: str) -> str:
	"""Attach the command id the terminal will echo back in ``ID=``."""
	return f"C:{wire_id}:{text}"


def _safe(value: str, field: str) -> str:
	"""Reject control characters that would inject extra wire fields or lines."""
	text = str(value or "")
	if any(char in text for char in ("\t", "\n", "\r")):
		raise ValueError(f"{field} contains a control character")
	return text


def _privilege(want: DesiredUser, seen: ObservedUser | None) -> int | None:
	if want.privilege is not None:
		return want.privilege
	return seen.privilege if seen else None


# ---------------------------------------------------------------------------
# User verbs
# ---------------------------------------------------------------------------


def _user_new(command: Command, profile: TerminalProfile) -> CommandPlan:
	want, seen = command.user, command.seen
	if seen is not None and not seen.privilege_known and want.privilege is None:
		# We cannot tell whether this is an administrator. Editing it is how the
		# demotion happened, so refuse rather than guess.
		return CommandPlan((), (f"PIN {want.pin}: privilege unreadable — update withheld",))

	creating = command.mode == "create" if command.mode else seen is None
	privilege = _privilege(want, seen)
	password = seen.password if seen else None
	card = seen.card if seen else None
	fields: list[str] = []
	# CardNo comes first in this dialect, and an empty one must be explicit for
	# a create. There are no card credentials on the attendance fleet, and an
	# observed card is echoed exactly.
	if creating or card:
		fields.append(f"CardNo={_safe(card or '', 'card')}")
	fields.append(f"Pin={_safe(want.pin, 'pin')}")
	if password:
		fields.append(f"Password={_safe(password, 'password')}")
	for field, value, default in (
		("Group", seen.group if seen else None, "1"),
		("StartTime", seen.start if seen else None, "0"),
		("EndTime", seen.end if seen else None, "0"),
	):
		value = value if value not in (None, "") else (default if creating else None)
		if value is not None:
			fields.append(f"{field}={_safe(value, field)}")
	fields.append(f"Name={_safe(want.name, 'name')}")
	if privilege is not None:
		fields.append(f"Privilege={privilege}")
	elif creating:
		fields.append("Privilege=0")
	for field, value, default in (
		("Disable", seen.disable if seen else None, "0"),
		("Verify", seen.verify if seen else None, "0"),
	):
		value = value if value not in (None, "") else (default if creating else None)
		if value is not None:
			fields.append(f"{field}={_safe(value, field)}")
	# The verb is followed by a space in this dialect; fields are tab-joined.
	return CommandPlan(("DATA UPDATE user " + "\t".join(fields),))


def _user_classic(command: Command, profile: TerminalProfile) -> CommandPlan:
	want, seen = command.user, command.seen
	privilege = _privilege(want, seen)
	parts = [f"DATA UPDATE USERINFO PIN={_safe(want.pin, 'pin')}", f"Name={_safe(want.name, 'name')}"]
	if privilege is not None:
		parts.append(f"Pri={privilege}")
	if seen and seen.password:
		parts.append(f"Passwd={_safe(seen.password, 'password')}")
	if seen and seen.card:
		parts.append(f"Card={_safe(seen.card, 'card')}")
	return CommandPlan(("\t".join(parts),))


_USER_RENDER = {UserVerb.NEW: _user_new, UserVerb.CLASSIC: _user_classic}


def _delete_new(command: Command, profile: TerminalProfile) -> CommandPlan:
	return CommandPlan((f"DATA DELETE user\tPin={_safe(command.pin, 'pin')}",))


def _delete_classic(command: Command, profile: TerminalProfile) -> CommandPlan:
	return CommandPlan((f"DATA DELETE USERINFO PIN={_safe(command.pin, 'pin')}",))


_DELETE_RENDER = {UserVerb.NEW: _delete_new, UserVerb.CLASSIC: _delete_classic}


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

# One semantic field list, two spellings. Adding ``Duress`` here adds it to both
# forms; the previous code had three copies that could drift.
_BIODATA_FIELDS = (
	("pin", "Pin"),
	("no", "No"),
	("index", "Index"),
	("valid", "Valid"),
	("duress", "Duress"),
	("type", "Type"),
	("majorver", "MajorVer"),
	("minorver", "MinorVer"),
	("format", "Format"),
	("tmp", "Tmp"),
)


def _supports(profile: TerminalProfile, modality: int) -> bool:
	"""Capability gate.

	An empty modality set means the terminal never told us; in that case only
	fingerprint is assumed, because every device in this fleet has it. Face and
	palm are withheld until the terminal reports them — a face template written
	to a fingerprint-only unit is either rejected or stored unusable.
	"""
	if profile.modalities:
		return modality in profile.modalities
	return modality == Modality.FINGERPRINT


def _biodata(template: Template, camel: bool) -> CommandPlan:
	values = {
		"pin": _safe(template.pin, "pin"),
		"no": template.slot,
		"index": template.index,
		"valid": template.valid,
		"duress": template.duress,
		"type": template.modality,
		"majorver": template.major,
		"minorver": template.minor,
		"format": template.format,
		"tmp": template.tmp,
	}
	fields = []
	for lower, upper in _BIODATA_FIELDS:
		key = upper if camel else lower
		fields.append(f"\t{key}={values[lower]}")
	verb = "BIODATA" if camel else "biodata"
	return CommandPlan(("DATA UPDATE " + verb + "".join(fields),))


def _fingertmp(template: Template) -> CommandPlan:
	return CommandPlan(
		(
			"DATA UPDATE FINGERTMP"
			f"\tPIN={_safe(template.pin, 'pin')}"
			f"\tFID={template.slot}"
			f"\tSize={template.size}"
			f"\tValid={template.valid}"
			f"\tTMP={template.tmp}",
		)
	)


def _template(command: Command, profile: TerminalProfile, dialect: Dialect) -> CommandPlan:
	template = command.template
	modality = template.modality
	if not _supports(profile, modality):
		return CommandPlan((), (f"{Modality.LABELS.get(modality, modality)} not reported by this terminal",))
	if not template.tmp:
		return CommandPlan((), ("empty template payload",))

	if modality == Modality.FINGERPRINT:
		if profile.fp_major and template.major and template.major != profile.fp_major:
			return CommandPlan(
				(),
				(f"fingerprint v{template.major} does not match terminal v{profile.fp_major}",),
			)
		if template.major < 10:
			# Legacy fingerprints. ``FINGERTMP`` answers Return=0 and stores it;
			# the unified BIODATA form is the one that silently stores nothing.
			return replace(_fingertmp(template), axis="FINGERTMP")

	# Unified templates: fingerprint >= 10, and face/palm on every firmware.
	# The casing follows the template axis, never the user axis.
	form = dialect.template()
	return replace(_biodata(template, camel=form is TemplateForm.CAMEL), axis=str(form))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def render(command: Command, dialect: Dialect, profile: TerminalProfile) -> CommandPlan:
	"""Render one typed command. This is the only wire-text entry point."""
	if command.op is Op.UPSERT_USER:
		verb = dialect.user(user_hint(profile.firmware, profile.model))
		return replace(_USER_RENDER[verb](command, profile), axis=str(verb))
	if command.op is Op.DELETE_USER:
		verb = dialect.user(user_hint(profile.firmware, profile.model))
		return replace(_DELETE_RENDER[verb](command, profile), axis=str(verb))
	if command.op is Op.PUT_TEMPLATE:
		return _template(command, profile, dialect)
	raise ValueError(f"{command.op} has no user/template renderer")


# ---------------------------------------------------------------------------
# Compatibility wrappers (one command each, no logic)
# ---------------------------------------------------------------------------


def update_user(want: DesiredUser, seen: ObservedUser | None, profile: TerminalProfile) -> CommandPlan:
	return render(
		Command(op=Op.UPSERT_USER, pin=want.pin, user=want, seen=seen, mode="create" if seen is None else "update"),
		profile.dialect,
		profile,
	)


def delete_user(pin: str, profile: TerminalProfile) -> CommandPlan:
	return render(Command(op=Op.DELETE_USER, pin=pin), profile.dialect, profile)


def template_line(template: Template, profile: TerminalProfile) -> CommandPlan:
	return render(
		Command(op=Op.PUT_TEMPLATE, pin=template.pin, template=template),
		profile.dialect,
		profile,
	)


def enroll_user(
	want: DesiredUser,
	seen: ObservedUser | None,
	templates: tuple[Template, ...],
	profile: TerminalProfile,
) -> CommandPlan:
	"""Profile first, then each template, each as its own ack-able line."""
	lines: list[str] = []
	skipped: list[str] = []
	profile_plan = update_user(want, seen, profile)
	lines.extend(profile_plan.lines)
	skipped.extend(profile_plan.skipped)
	for template in templates:
		plan = template_line(template, profile)
		lines.extend(plan.lines)
		skipped.extend(plan.skipped)
	return CommandPlan(tuple(lines), tuple(skipped))


# ---------------------------------------------------------------------------
# Device operations (no dialect, no identity payload)
# ---------------------------------------------------------------------------


def set_clock(now: datetime | None = None) -> CommandPlan:
	"""Set the base clock.

	The value is GMT, verified against the pilot. ``TimeZone=`` is deliberately
	not sent: the firmware acknowledges it with Return=0 and ignores it, and a
	command that lies succeeds is worse than no command. The display zone is
	device-menu only.
	"""
	now = now or datetime.now(UTC)
	return CommandPlan((f"SET OPTIONS DateTime={pack(now)}",))


def query_attlog(start: datetime, end: datetime) -> CommandPlan:
	return CommandPlan((f"DATA QUERY ATTLOG StartTime={pack(start)}\tEndTime={pack(end)}",))


def query_biodata(pin: str, modality: int) -> CommandPlan:
	"""Ask one terminal for one person's stored template.

	``DATA QUERY BIODATA`` is the only form that returned a template on this
	fleet — including a fingerprint, which arrives as ``BIODATA Type=1`` even
	though the device also has a ``FINGERTMP`` table. The reply is asynchronous:
	it comes to ``/iclock/querydata?type=BIODATA``, not ``/cdata``. A command ack
	only proves the query was accepted, not that a template was returned.
	"""
	return CommandPlan((f"DATA QUERY BIODATA Type={int(modality)}\tPIN={_safe(pin, 'pin')}",))


def check() -> CommandPlan:
	return CommandPlan(("CHECK",))


def info() -> CommandPlan:
	return CommandPlan(("INFO",))


def reboot() -> CommandPlan:
	return CommandPlan(("REBOOT",))


def unlock_door() -> CommandPlan:
	return CommandPlan(("CONTROL DEVICE 1",))
