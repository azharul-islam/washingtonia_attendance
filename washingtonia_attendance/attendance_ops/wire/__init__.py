"""Pure ZKTeco ADMS protocol.

Nothing in this package imports Frappe, reads configuration, or touches a
database. That is the point: the protocol can be exercised against recorded
payloads in milliseconds, which is how the ack, dialect and parser bugs that
cost this project a day each become regression tests instead of incidents.

The shape is deliberately typed:

* :mod:`.envelope` decides which table a request carries and how to ack it;
* :mod:`.dialect` is a per-device profile with independent axes;
* :mod:`.ops` is the closed command taxonomy;
* :mod:`.effects` is device state with provenance, not command history.
"""

from .ack import HandshakeConfig, grade, handshake, registration_ack, upload_ack
from .clock import at_site, drift_seconds, pack, parse_wire, unpack
from .command import (
	Command,
	CommandPlan,
	DesiredUser,
	ObservedUser,
	Template,
	check,
	delete_user,
	enroll_user,
	info,
	query_attlog,
	query_biodata,
	reboot,
	render,
	set_clock,
	template_line,
	unlock_door,
	update_user,
	wire_line,
)
from .dialect import Dialect, TemplateForm, UserVerb, learn, user_hint
from .effects import DeviceState, Presence
from .envelope import AckForm, Envelope, from_request
from .ops import DESTRUCTIVE_OPS, QUERY_OPS, USER_OPS, Op
from .parse import decode, kv, parse_ack, parse_capabilities, parse_upload, profile_from
from .plan import Action, PlanResult, plan_users
from .types import ADMIN_PRIVILEGES, AckLine, Batch, Event, Kind, Modality, Table, TerminalProfile

__all__ = [
	"ADMIN_PRIVILEGES",
	"AckForm",
	"AckLine",
	"Action",
	"Batch",
	"Command",
	"CommandPlan",
	"DESTRUCTIVE_OPS",
	"DesiredUser",
	"DeviceState",
	"Dialect",
	"Envelope",
	"Event",
	"HandshakeConfig",
	"Kind",
	"Modality",
	"ObservedUser",
	"Op",
	"PlanResult",
	"Presence",
	"QUERY_OPS",
	"Table",
	"Template",
	"TemplateForm",
	"TerminalProfile",
	"UserVerb",
	"USER_OPS",
	"at_site",
	"check",
	"decode",
	"delete_user",
	"drift_seconds",
	"enroll_user",
	"from_request",
	"grade",
	"handshake",
	"info",
	"kv",
	"learn",
	"pack",
	"parse_ack",
	"parse_capabilities",
	"parse_upload",
	"parse_wire",
	"plan_users",
	"profile_from",
	"query_attlog",
	"query_biodata",
	"reboot",
	"registration_ack",
	"render",
	"set_clock",
	"template_line",
	"unlock_door",
	"unpack",
	"update_user",
	"upload_ack",
	"user_hint",
	"wire_line",
]
