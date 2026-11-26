"""Command identity.

Every decision about a command — may it be retried, is a positive return
success, which dialect axis does its rejection teach — used to be made by
comparing free strings in six modules. Two of those sets were already wrong in
production: ``DESTRUCTIVE`` did not contain the ``Reboot`` kind the API
emitted, and ``QUERY_KINDS`` did not contain the ``Pull Palm`` kind the query
path emitted. A closed enum makes those mismatches impossible to express.
"""

from __future__ import annotations

from enum import StrEnum


class Op(StrEnum):
	UPSERT_USER = "upsert_user"
	DELETE_USER = "delete_user"
	PUT_TEMPLATE = "put_template"
	QUERY_BIODATA = "query_biodata"
	QUERY_ATTLOG = "query_attlog"
	CHECK = "check"
	INFO = "info"
	SET_CLOCK = "set_clock"
	REBOOT = "reboot"
	UNLOCK = "unlock"


# Verbs that answer with a record count; a positive return is success.
QUERY_OPS = frozenset({Op.QUERY_BIODATA, Op.QUERY_ATTLOG, Op.CHECK, Op.INFO})

# Verbs that change device state and must never be retried after a lost ack:
# the device may have acted, and a second REBOOT is not idempotent.
DESTRUCTIVE_OPS = frozenset({Op.REBOOT, Op.UNLOCK})

# Verbs whose rejection is a statement about the user-table dialect.
USER_OPS = frozenset({Op.UPSERT_USER, Op.DELETE_USER})

# The human labels stored on the command row. Display only; no logic reads them.
LABELS = {
	Op.UPSERT_USER: "Update User",
	Op.DELETE_USER: "Delete User",
	Op.PUT_TEMPLATE: "Push Template",
	Op.QUERY_BIODATA: "Pull Template",
	Op.QUERY_ATTLOG: "Pull Attendance",
	Op.CHECK: "Check",
	Op.INFO: "Info",
	Op.SET_CLOCK: "Set Clock",
	Op.REBOOT: "Reboot",
	Op.UNLOCK: "Unlock Door",
}
