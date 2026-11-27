"""On-shift classification for a punch.

The arithmetic lives apart from the lookup so it can be tested without a bench:
an overnight shift and a grace window are where this quietly goes wrong.

A punch is labelled *On shift* when it falls inside the employee's assigned
shift window (widened by the shift type's own check-in/check-out grace), *Off
shift* when there is a shift that day but the punch is outside it, and *No shift
assigned* when HR has not given the person one. The label describes the punch,
not the person: an out-punch inside the window is still on shift.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

ON = "On shift"
OFF = "Off shift"
NONE = "No shift assigned"


@dataclass(frozen=True)
class Window:
	start: datetime
	end: datetime
	shift: str = ""


def window(
	day: date,
	start: time,
	end: time,
	before_minutes: int = 0,
	after_minutes: int = 0,
	shift: str = "",
) -> Window:
	"""The usable interval for a shift on ``day``.

	``end`` at or before ``start`` means the shift runs past midnight; it ends on
	the following day. The grace minutes are the shift type's own settings, so a
	punch a little before or after the rostered time still counts.
	"""
	start_dt = datetime.combine(day, start) - timedelta(minutes=max(0, int(before_minutes or 0)))
	end_dt = datetime.combine(day, end) + timedelta(minutes=max(0, int(after_minutes or 0)))
	if end_dt <= datetime.combine(day, start):
		end_dt += timedelta(days=1)
	return Window(start_dt, end_dt, shift)


def classify(when: datetime, win: Window | None) -> str:
	if win is None:
		return NONE
	return ON if win.start <= when <= win.end else OFF
