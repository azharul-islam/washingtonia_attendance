"""Device time, and nothing else.

The pilot's clock was two hours wrong in total (a base clock two hours off, then
a +4 display zone*), and every plausible-looking number was believed. So:

* device time is stored exactly as reported, naive, with its terminal;
* the site-local reading is *derived* from the terminal's zone;
* an offset is never applied to make a number look right. A wrong device is
  flagged in ``drift_seconds`` and fixed at the device.

(*Qatar is UTC+3; the terminal's menu was on Dubai's +4.)
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

DEVICE_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_MIN_YEAR = 2000


def pack(value: datetime) -> str:
	"""ZKTeco's packed datetime, as used by ``SET OPTIONS DateTime=``.

	Verified against the pilot: 864565171 decodes to 2026-11-25 12:59:31.
	"""
	naive = value.replace(tzinfo=None)
	packed = (
		(
			(
				(naive.year - _MIN_YEAR) * 12 + (naive.month - 1)
			) * 31
			+ (naive.day - 1)
		)
		* 24
		+ naive.hour
	) * 60 + naive.minute
	return str(packed * 60 + naive.second)


def unpack(value: str | int) -> datetime | None:
	"""Inverse of :func:`pack`; ``None`` for anything that is not a real time."""
	try:
		total = int(str(value).strip())
	except (TypeError, ValueError):  # noqa: WA005 - None is the contract here
		return None
	if total < 0:
		return None
	second = total % 60
	total //= 60
	minute = total % 60
	total //= 60
	hour = total % 24
	total //= 24
	day = total % 31 + 1
	total //= 31
	month = total % 12 + 1
	year = total // 12 + _MIN_YEAR
	try:
		return datetime(year, month, day, hour, minute, second)
	except ValueError:  # noqa: WA005 - an impossible date is simply not a time
		return None


def parse_wire(text: str | None) -> datetime | None:
	if not text:
		return None
	try:
		return datetime.strptime(text.strip(), DEVICE_TIME_FORMAT)
	except ValueError:  # noqa: WA005 - an unparseable time is not a time
		return None


def _zone(name: str | None) -> ZoneInfo | None:
	if not name:
		return None
	try:
		return ZoneInfo(name)
	except (KeyError, ValueError, OSError):  # noqa: WA005 - unknown zone means unset
		return None


def at_site(
	device_time: datetime | None,
	*,
	device_tz: str | None,
	site_tz: str | None,
) -> datetime | None:
	"""Interpret a naive device reading in the terminal's zone, return site time.

	Returns a naive datetime because that is what Frappe stores. Falls back to
	the site zone when the terminal's zone is unknown or invalid, which keeps a
	bad config from shifting a punch by the difference.
	"""
	if device_time is None:
		return None
	device_zone = _zone(device_tz) or _zone(site_tz)
	if device_zone is None:
		return device_time
	local = device_time.replace(tzinfo=device_zone)
	site_zone = _zone(site_tz) or device_zone
	return local.astimezone(site_zone).replace(tzinfo=None)


def drift_seconds(
	device_time: datetime | None,
	*,
	received_at: datetime,
	device_tz: str | None,
) -> float | None:
	"""How far ahead the terminal's clock is, positive meaning ahead.

	Only meaningful for realtime events: a buffered batch says nothing about
	the clock now, only about the backlog.
	"""
	if device_time is None:
		return None
	zone = _zone(device_tz)
	if zone is None:
		return None
	if received_at.tzinfo is None:
		received_at = received_at.replace(tzinfo=UTC)
	return (device_time.replace(tzinfo=zone) - received_at).total_seconds()
