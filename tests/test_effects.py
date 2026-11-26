"""Device state has provenance, and a claim is not an observation.

``claimed`` means a line was acked in the current generation; ``observed`` means
the terminal told us. A template acked for a PIN that does not exist is claimed
and discarded — the exact B failure. Keeping those as different values is what
lets convergence re-assert without treating every ack as proof.
"""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from washingtonia_attendance.attendance_ops import wire
from washingtonia_attendance.attendance_ops.wire.command import template_effect


def state(**kwargs) -> wire.DeviceState:
	base = dict(
		generation=2,
		observed={},
		observed_templates=frozenset(),
		claimed_users={},
		claimed_templates={},
	)
	base.update(kwargs)
	return wire.DeviceState(**base)


class TestUserPresence(unittest.TestCase):
	def test_observation_wins(self):
		s = state(observed={"2": wire.ObservedUser("2", "Alex")})
		self.assertIs(s.user("2", "Alex"), wire.Presence.OBSERVED)

	def test_claim_without_observation_is_claimed(self):
		# The profile was acked, but the terminal never sent a roster.
		s = state(claimed_users={"2": "Alex"})
		self.assertIs(s.user("2", "Alex"), wire.Presence.CLAIMED)

	def test_observed_different_name_is_drift(self):
		s = state(observed={"2": wire.ObservedUser("2", "Old Name")})
		self.assertIs(s.user("2", "New Name"), wire.Presence.DRIFT)

	def test_claim_different_name_is_drift_not_a_create(self):
		# A claim is never absence. A second rename must be an update, not a
		# create that sends Privilege=0.
		s = state(claimed_users={"2": "Old Name"})
		self.assertIs(s.user("2", "New Name"), wire.Presence.DRIFT)

	def test_neither_is_missing(self):
		self.assertIs(state().user("2", "Alex"), wire.Presence.MISSING)


class TestTemplatePresence(unittest.TestCase):
	def setUp(self):
		self.now = datetime.now(UTC)
		self.template = wire.Template(pin="2", modality=1, slot=8, index=0, major=10)
		self.key = template_effect(self.template, "abc")

	def test_observation_is_permanent_on_the_capture_unit(self):
		s = state(observed_templates=frozenset({("2", self.key)}))
		self.assertIs(s.template("2", self.key, self.now, 7), wire.Presence.OBSERVED)

	def test_a_claim_expires(self):
		s = state(claimed_templates={("2", self.key): self.now - timedelta(days=3)})
		self.assertIs(s.template("2", self.key, self.now, 7), wire.Presence.CLAIMED)
		old = state(claimed_templates={("2", self.key): self.now - timedelta(days=10)})
		self.assertIs(old.template("2", self.key, self.now, 7), wire.Presence.MISSING)

	def test_identical_bytes_in_different_slots_are_different_templates(self):
		# Two fingerprints can share bytes but live at different indexes. Keying
		# the effect on the checksum alone made the second look like a resend.
		other = wire.Template(pin="2", modality=1, slot=8, index=1, major=10)
		self.assertNotEqual(self.key, template_effect(other, "abc"))
		s = state(claimed_templates={("2", self.key): self.now})
		self.assertIs(s.template("2", template_effect(other, "abc"), self.now, 7), wire.Presence.MISSING)

	def test_a_different_checksum_in_the_same_slot_is_missing(self):
		s = state(claimed_templates={("2", self.key): self.now})
		re_enrolled = template_effect(self.template, "def")
		self.assertIs(s.template("2", re_enrolled, self.now, 7), wire.Presence.MISSING)


if __name__ == "__main__":
	unittest.main()
