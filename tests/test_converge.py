"""The pure convergence decision.

These are the cases that used to be expressed as flags on the reconciler:
create, rename, claimed-but-not-observed, reserved admin, unreadable privilege,
profile-before-template, and generation invalidation.
"""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from washingtonia_attendance.attendance_ops import wire
from washingtonia_attendance.attendance_ops.wire.command import template_effect
from washingtonia_attendance.attendance_ops.wire.plan import plan


NOW = datetime.now(UTC)
DAY = timedelta(days=1)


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


def plan_for(desired, device, templates=(), reserved=(), days=7):
	return plan(desired, device, frozenset(reserved), lambda pin: list(templates), days, NOW)


def template(pin="2", index=0, checksum="abc") -> tuple[str, wire.Template]:
	return (
		checksum,
		wire.Template(pin=pin, modality=1, slot=8, index=index, major=10, tmp="AAECAw=="),
	)


class TestUserConvergence(unittest.TestCase):
	def test_missing_user_is_a_create(self):
		commands, _ = plan_for({"2": wire.DesiredUser("2", "A")}, state())
		self.assertEqual([c.op for c in commands], [wire.Op.UPSERT_USER])
		self.assertEqual(commands[0].mode, "create")

	def test_observed_same_name_is_silent(self):
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "A")},
			state(observed={"2": wire.ObservedUser("2", "A")}),
		)
		self.assertEqual(commands, [])

	def test_claimed_same_name_is_silent(self):
		commands, _ = plan_for({"2": wire.DesiredUser("2", "A")}, state(claimed_users={"2": "A"}))
		self.assertEqual(commands, [])

	def test_observed_rename_is_an_update(self):
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "New")},
			state(observed={"2": wire.ObservedUser("2", "Old")}),
		)
		self.assertEqual([c.mode for c in commands], ["update"])

	def test_claimed_rename_is_an_update_not_a_create(self):
		# The demotion class: a claim is never absence, so a second rename must
		# not send the create form (and its Privilege=0).
		commands, _ = plan_for({"2": wire.DesiredUser("2", "New")}, state(claimed_users={"2": "Old"}))
		self.assertEqual([c.mode for c in commands], ["update"])

	def test_generation_bump_makes_every_claim_missing(self):
		# The loader scopes claims by generation, so a bumped terminal loads an
		# empty claim map and the roster is re-created once.
		commands, _ = plan_for({"2": wire.DesiredUser("2", "A")}, state(generation=3))
		self.assertEqual([c.mode for c in commands], ["create"])

	def test_reserved_admin_pin_is_skipped(self):
		commands, skipped = plan_for({"1": wire.DesiredUser("1", "A")}, state(), reserved={"1"})
		self.assertEqual(commands, [])
		self.assertIn("reserved", skipped[0][1])

	def test_observed_admin_is_skipped(self):
		commands, skipped = plan_for(
			{"1": wire.DesiredUser("1", "A")},
			state(observed={"1": wire.ObservedUser("1", "Admin", privilege=14)}),
		)
		self.assertEqual(commands, [])
		self.assertIn("administrator", skipped[0][1])

	def test_unreadable_privilege_is_skipped(self):
		commands, skipped = plan_for(
			{"1": wire.DesiredUser("1", "A")},
			state(observed={"1": wire.ObservedUser("1", "A", privilege=None, privilege_known=False)}),
		)
		self.assertEqual(commands, [])
		self.assertIn("unreadable", skipped[0][1])

	def test_an_explicit_privilege_allows_a_deliberate_promotion(self):
		commands, _ = plan_for(
			{"1": wire.DesiredUser("1", "A", privilege=14)},
			state(observed={"1": wire.ObservedUser("1", "A", privilege=0)}),
		)
		self.assertEqual([c.mode for c in commands], ["update"])


class TestTemplateConvergence(unittest.TestCase):
	def test_a_template_is_not_sent_before_the_profile(self):
		commands, _ = plan_for({"2": wire.DesiredUser("2", "A")}, state(), templates=[template()])
		self.assertEqual([c.op for c in commands], [wire.Op.UPSERT_USER])

	def test_a_template_follows_a_claimed_profile(self):
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "A")},
			state(claimed_users={"2": "A"}),
			templates=[template()],
		)
		self.assertEqual([c.op for c in commands], [wire.Op.PUT_TEMPLATE])

	def test_a_captured_template_is_not_pushed_back(self):
		key = template_effect(template()[1], "abc")
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "A")},
			state(observed={"2": wire.ObservedUser("2", "A")}, observed_templates=frozenset({("2", key)})),
			templates=[template()],
		)
		self.assertEqual(commands, [])

	def test_a_fresh_claim_is_not_re_pushed(self):
		key = template_effect(template()[1], "abc")
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "A")},
			state(claimed_users={"2": "A"}, claimed_templates={("2", key): NOW - DAY}),
			templates=[template()],
		)
		self.assertEqual(commands, [])

	def test_a_stale_claim_is_re_asserted(self):
		key = template_effect(template()[1], "abc")
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "A")},
			state(claimed_users={"2": "A"}, claimed_templates={("2", key): NOW - 10 * DAY}),
			templates=[template()],
		)
		self.assertEqual([c.op for c in commands], [wire.Op.PUT_TEMPLATE])

	def test_two_templates_with_the_same_bytes_are_both_queued(self):
		commands, _ = plan_for(
			{"2": wire.DesiredUser("2", "A")},
			state(claimed_users={"2": "A"}),
			templates=[template(index=0), template(index=1)],
		)
		self.assertEqual(len(commands), 2)


if __name__ == "__main__":
	unittest.main()
