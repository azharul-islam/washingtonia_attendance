"""What the device has, as opposed to what we asked it to do.

A command's return code proves the terminal parsed a line. It does not prove
the line changed the device: a BIODATA write for a PIN that does not exist is
acked and discarded (proven on ZAM0000000001, 2026-11-26). So device contents
are a derived value with four provenances, scoped to a generation:

``observed``
	the terminal told us (roster push, capture, read-back)
``claimed``
	a line we sent was acked in the current generation
``drift``
	the device is known to hold this PIN, but not the value we want
``missing``
	neither

A generation bump (wipe, factory reset, device-type conversion) invalidates
every claim at once. That replaces ``reprovisioned_on``, which was a timestamp
filter on three separate queries trying to approximate the same fact.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Mapping

from .command import ObservedUser


class Presence(StrEnum):
	OBSERVED = "observed"
	CLAIMED = "claimed"
	DRIFT = "drift"
	MISSING = "missing"


@dataclass(frozen=True)
class DeviceState:
	generation: int
	observed: Mapping[str, ObservedUser]
	observed_templates: frozenset[tuple[str, str]]
	claimed_users: Mapping[str, str]
	claimed_templates: Mapping[tuple[str, str], datetime]

	def user(self, pin: str, name: str) -> Presence:
		seen = self.observed.get(pin)
		if seen is not None and seen.name == name:
			return Presence.OBSERVED
		if self.claimed_users.get(pin) == name:
			return Presence.CLAIMED
		if seen is not None or pin in self.claimed_users:
			return Presence.DRIFT
		return Presence.MISSING

	def template(self, pin: str, checksum: str, now: datetime, reassert_days: int) -> Presence:
		if (pin, checksum) in self.observed_templates:
			return Presence.OBSERVED
		at = self.claimed_templates.get((pin, checksum))
		if at is not None and (now - at).days < reassert_days:
			return Presence.CLAIMED
		return Presence.MISSING
