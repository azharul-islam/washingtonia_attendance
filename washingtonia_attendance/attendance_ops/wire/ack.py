"""The device contract, in one place.

Every string in this module is a response a ZKTeco terminal will act on. Two
rules took the longest to learn:

* the upload count is the number of records we *durably hold*, never a business
  result — answering with business success is how punches were acked and lost;
* the acknowledgement *shape* is a property of the request, not of the parsed
  body. ``tabledata&tablename=biodata`` echoes ``biodata=N``; a direct
  ``type=BIODATA`` reply, including an empty one, is a bare ``OK``. The old
  case ladder answered an empty reply with ``BIODATA=0`` and both units
  re-uploaded the same palm every five seconds.

``Envelope.form`` carries that decision once, so the ack writer and decoder
cannot disagree.
"""

from __future__ import annotations

from dataclasses import dataclass

from .envelope import AckForm, Envelope
from .ops import QUERY_OPS, Op
from .types import Batch

# The verb the terminal reports back in its ack. Used to match an ack to the
# line that produced it when a firmware omits the id.
DEVICE_ACKS = "OK"


@dataclass(frozen=True)
class HandshakeConfig:
	"""What the terminal is told to poll and send.

	Defaults match the pilot's observed steady state. ``timezone`` is absent on
	purpose: the firmware ignores it, and pretending otherwise hid a two-hour
	clock error behind two ``Return=0`` acknowledgements.
	"""

	attlog_stamp: str = "0"
	operlog_stamp: str = "0"
	error_delay: int = 30
	delay: int = 10
	trans_times: str = "00:00;14:05"
	trans_interval: int = 1
	# The named form is what this fleet's firmware accepted. It also enables the
	# EnrollUser/ChgUser/EnrollFP/ChgFP channels, which are the only channel that
	# delivers a locally-enrolled template. The numeric mask `111100000` is
	# accepted by the parser but its bit order is unverified — do not switch to it
	# without a live handshake and an enrolment test.
	trans_flag: str = "TransData AttLog OpLog AttPhoto EnrollUser ChgUser EnrollFP ChgFP UserPic"
	# Echoed from the terminal's own reported bitmap when known; FP-only default
	# otherwise. This is what makes hybrid firmware upload face/palm biodata.
	multibio: str = "0:1:0:0:0:0:0:0:0:0"
	realtime: int = 1


def handshake(serial: str, config: HandshakeConfig | None = None) -> str:
	cfg = config or HandshakeConfig()
	lines = [
		f"GET OPTION FROM: {serial}",
		f"ATTLOGStamp={cfg.attlog_stamp}",
		f"OPERLOGStamp={cfg.operlog_stamp}",
		"ATTPHOTOStamp=None",
		f"ErrorDelay={cfg.error_delay}",
		f"Delay={cfg.delay}",
		f"TransTimes={cfg.trans_times}",
		f"TransInterval={cfg.trans_interval}",
		f"TransFlag={cfg.trans_flag}",
		f"MultiBioDataSupport={cfg.multibio}",
		f"Realtime={cfg.realtime}",
		"Encrypt=None",
	]
	return "\n".join(lines) + "\n"


def grade(op: Op, code: int | None) -> str:
	"""Grade a return code by the verb that produced it.

	``-629``/``-11`` are facts about the terminal (verb or modality absent), not
	retryable failures. A positive return is a count only for a query; a
	mutating verb returning non-zero is a failure.
	"""
	if code == 0:
		return "acked"
	if code in (-629, -11):
		return "unsupported"
	if code is None:
		return "failed"
	if code > 0 and op in QUERY_OPS:
		return "acked"
	return "failed"


def upload_ack(source: Envelope | Batch, persisted: int) -> str:
	"""Answer an upload with what we now hold."""
	if isinstance(source, Envelope):
		if source.form is AckForm.TABLE_COUNT:
			return f"{source.table_raw}={persisted}"
		if source.form is AckForm.OK_COUNT:
			return f"OK: {persisted}"
		return DEVICE_ACKS

	# Legacy Batch fallback, kept for the fixture-driven pure tests and for any
	# caller that holds a parsed batch without its request envelope.
	if source.tablename:
		if source.table.value == "biodata" and source.tablename == "BIODATA":
			return DEVICE_ACKS
		return f"{source.tablename}={persisted}"
	if source.table.value in ("ATTLOG", "OPERLOG"):
		return f"OK: {persisted}"
	return DEVICE_ACKS


def registration_ack() -> str:
	return "RegistryCode=0"


def server_time(server_tz_offset: str) -> str:
	"""Reply to ``/iclock/rtdata?type=time``. Rarely used: this fleet never asks."""
	return f"DateTime={_pack_now()},ServerTZ={server_tz_offset}"


def _pack_now() -> str:
	from datetime import UTC, datetime

	from .clock import pack

	return pack(datetime.now(UTC))


def rejected(reason: str) -> str:
	return f"ERROR: {reason}"
