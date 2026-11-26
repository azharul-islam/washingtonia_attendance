"""The request, not the body, decides what a payload is.

One fact — which table did this request carry? — had four sources in the old
code: ``table``, ``tablename``, ``type`` and the first token of each line. A
query reply on ``/querydata?type=BIODATA`` therefore arrived at the parser as
``tablename="BIODATA"`` and was stored as ``unhandled table BIODATA``, losing a
complete palm template. The same ambiguity chose the acknowledgement shape:
``BIODATA=1`` to a direct ``type=BIODATA`` post made both units re-upload the
same palm every five seconds, and an empty reply took a different branch again.

An envelope resolves once: ``(channel, args) -> (table, ack form)``. The
decoder and the ack writer both consume that answer, so they cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Mapping

from .types import Table


class AckForm(StrEnum):
	BARE_OK = "bare_ok"
	TABLE_COUNT = "table_count"
	OK_COUNT = "ok_count"


_TABLES = {
	"attlog": Table.ATTLOG,
	"operlog": Table.OPERLOG,
	"rtlog": Table.RTLOG,
	"user": Table.USER,
	"biodata": Table.BIODATA,
	"options": Table.OPTIONS,
}


def canonical(name: str) -> Table:
	return _TABLES.get((name or "").strip().lower(), Table.OTHER)


@dataclass(frozen=True)
class Envelope:
	channel: str
	serial: str
	table: Table
	# The token exactly as the terminal named it. The ack must echo this case:
	# ``biodata=2`` for ``tablename=biodata``, and a bare OK for ``BIODATA``.
	table_raw: str
	body: str
	stamp: str | None = None
	form: AckForm = AckForm.BARE_OK


def from_request(channel: str, serial: str, args: Mapping[str, str], body: str) -> Envelope:
	stamp = args.get("Stamp") or args.get("stamp")
	if channel == "querydata":
		raw = (args.get("type") or args.get("tablename") or args.get("table") or "").strip()
		table = canonical(raw)
		# A query reply is delivered on the same channel for every table. The
		# only form this fleet matched without re-sending was a bare OK for
		# biodata; a user list echoes its table; attendance replies are counts.
		if table is Table.BIODATA:
			form = AckForm.BARE_OK
		elif table is Table.USER:
			form = AckForm.TABLE_COUNT
		else:
			form = AckForm.OK_COUNT
		return Envelope(channel, serial, table, raw, body, stamp, form)

	raw = (args.get("table") or "").strip()
	if raw.lower() == "tabledata":
		name = (args.get("tablename") or "").strip()
		return Envelope(channel, serial, canonical(name), name, body, stamp, AckForm.TABLE_COUNT)

	table = canonical(raw)
	form = AckForm.OK_COUNT if table in (Table.ATTLOG, Table.OPERLOG) else AckForm.BARE_OK
	return Envelope(channel, serial, table, raw, body, stamp, form)
