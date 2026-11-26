"""The only HTTP entry point.

Two rules:

1. **Never switch identity.** The previous version called
   ``frappe.set_user("Administrator")``. ``frappe.session`` is the session
   object's data and is written back to ``tabSessions`` after the response, so a
   logged-in browser hitting this path could have its own session rewritten as
   Administrator. The gateway needs no identity — its writes are inserts with
   ``ignore_permissions``, scoped to the calling serial.
2. **Never acknowledge what was not stored.** Unknown paths, unknown tables and
   empty bodies get a non-200, and a body we cannot interpret is still persisted
   as UNPARSED events (see :mod:`.wire.parse`).
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe.website.page_renderers.base_renderer import BaseRenderer
from werkzeug.wrappers import Response

from . import ingest, wire
from .throttle import once

PREFIXES = ("wa-iclock", "iclock")
GATEWAY = "washingtonia_attendance"
MAX_BODY_BYTES = 20 * 1024 * 1024
# querydata is where a DATA QUERY response arrives on some firmware; exchange,
# edata and file are encryption/photo channels we acknowledge but do not use.
# Rejecting them makes the terminal retry a request it believes is valid.
HANDLED = {
	"cdata",
	"getrequest",
	"devicecmd",
	"registry",
	"push",
	"rtdata",
	"ping",
	"health",
	"querydata",
	"exchange",
	"edata",
	"file",
	"rtstate",
}


def _text(body: str, status: int = 200) -> Response:
	response = Response(body, mimetype="text/plain", status=status)
	response.headers["X-Attendance-Gateway"] = GATEWAY
	response.headers["Connection"] = "close"
	return response


class IClockRenderer(BaseRenderer):
	"""Serves ``/iclock/*`` (and the legacy ``/wa-iclock/*`` alias)."""

	def can_render(self):
		# self.path is stripped of the leading slash by BaseRenderer.
		return any(self.path == prefix or self.path.startswith(prefix + "/") for prefix in PREFIXES)

	def render(self):
		try:
			response = _dispatch(frappe.local.request)
			# A page_renderer has no framework commit boundary: `sync_database()`
			# rolls back safe methods (GET), so `/getrequest` marking commands sent
			# would be undone. Commit before the device is told anything.
			frappe.db.commit()  # noqa: WA008 - page_renderer has no commit boundary
			return response
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title="Attendance gateway error", message=frappe.get_traceback())
			return _text("Internal Server Error", 500)


def _dispatch(request) -> Response:
	parts = (request.path or "").strip("/").split("/")
	prefix = parts[0] if parts else ""
	tail = parts[1] if len(parts) > 1 else ""

	if prefix not in PREFIXES:
		return _text("Not found", 404)
	if tail == "health":
		# Liveness only: no DB writes, safe to poll from a deploy script.
		return _text("OK")
	if not tail:
		# Some firmware probes the bare path before the handshake. Treat it as a
		# handshake (registered serial) or a plain liveness OK; a 400 here makes a
		# healthy unit look broken.
		if request.method == "GET" and (request.args.get("SN") or request.args.get("sn")):
			return _text(ingest.handshake_body(ingest.terminal(request.args.get("SN") or request.args.get("sn"))))
		return _text(wire.ack.DEVICE_ACKS)
	if tail not in HANDLED:
		return _text(wire.ack.rejected(f"Unknown endpoint {tail}"), 400)

	serial = request.args.get("SN") or request.args.get("sn") or ""
	length = int(request.headers.get("Content-Length") or 0)
	if length > MAX_BODY_BYTES:
		return _text(wire.ack.rejected("Body too large"), 413)

	try:
		if tail == "cdata":
			if request.method == "GET":
				return _text(ingest.handshake_body(ingest.terminal(serial)))
			return _upload(request, serial)
		if tail == "getrequest":
			return _text(ingest.next_commands(serial))
		if tail == "devicecmd":
			ingest.terminal(serial)
			ingest.apply_acks(serial, request.get_data(as_text=True) or "")
			return _text(wire.ack.DEVICE_ACKS)
		if tail == "querydata":
			# A DATA QUERY response (ATTLOG, user list, biodata). The request
			# names the table with ``type=`` on this firmware and with
			# ``tablename=`` on others; the envelope resolves either once, so
			# the decoder and the ack cannot disagree. The old ad-hoc mapping
			# here filed a complete palm as "unhandled table BIODATA".
			terminal = ingest.terminal(serial)
			body = request.get_data(as_text=True) or ""
			query = (
				request.args.get("type") or request.args.get("tablename") or request.args.get("table") or ""
			).strip()
			return _text(ingest.store_upload(terminal.name, "", body, channel="querydata", query=query))
		if tail in ("exchange", "edata", "file", "rtstate"):
			# Encryption/file/photo/door-status channels: acknowledge so the unit
			# does not retry, but do not create events for data we do not use.
			ingest.terminal(serial)
			return _text(wire.ack.DEVICE_ACKS)
		if tail == "registry":
			terminal = ingest.terminal(serial)
			body = request.get_data(as_text=True) or ""
			if body.strip():
				ingest.store_upload(terminal.name, "options", body)
			return _text(wire.registration_ack())
		if tail == "push":
			return _text(ingest.handshake_body(ingest.terminal(serial)))
		if tail == "rtdata":
			ingest.terminal(serial)
			return _text(wire.ack.server_time(_server_offset(serial)))
		return _text(wire.ack.DEVICE_ACKS)
	except ingest.UnknownTerminal:
		# Handshake must be non-200 so the firmware keeps retrying until the
		# serial is registered; an upload must be non-200 so it does not treat
		# the batch as accepted and move past a buffer we never stored.
		status = 400 if tail in ("cdata", "getrequest", "push", "registry") and request.method == "GET" else 403
		if once(f"unknown:{serial}", 600):
			frappe.log_error(
				title="Attendance: unknown terminal",
				message=f"SN={serial!r} path={request.path} method={request.method} "
				f"(further attempts from this serial are not logged for 10 minutes)",
			)
		return _text(wire.ack.rejected("Device not registered."), status)


def _upload(request, serial: str) -> Response:
	table = request.args.get("table") or request.args.get("tablename") or ""
	tablename = request.args.get("tablename") or ""
	stamp = request.args.get("Stamp") or request.args.get("stamp")
	body = request.get_data(as_text=True) or ""
	declared = int(request.headers.get("Content-Length") or 0)
	if declared > 0 and not body.strip():
		return _text(wire.ack.rejected("Empty body"), 400)
	return _text(ingest.store_upload(serial, table, body, tablename=tablename, stamp=stamp))


def _server_offset(serial: str) -> str:
	"""The site's current UTC offset, e.g. ``+0300``."""
	try:
		timezone = ingest.site_timezone(ingest.terminal(serial))
		offset = datetime.now(ZoneInfo(timezone)).utcoffset()
	except Exception:  # noqa: WA005 - an advisory header must never fail a poll
		return "+0000"
	total = int((offset or datetime.now().astimezone().utcoffset()).total_seconds())
	sign = "+" if total >= 0 else "-"
	total = abs(total)
	return f"{sign}{total // 3600:02d}{(total % 3600) // 60:02d}"
