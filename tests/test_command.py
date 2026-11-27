"""Ownership and diffing: the two rules that stop the old bugs recurring.

Every test here corresponds to an incident: a demoted super admin, an erased
keypad password, a wiped card, an `-11` graded as success, a face template sent
to a fingerprint-only terminal.
"""

from __future__ import annotations

import unittest

from washingtonia_attendance.attendance_ops import wire
from washingtonia_attendance.attendance_ops.wire import plan_users

NEW = wire.TerminalProfile(firmware="ZAM230-NF50VA-Ver1.3.7", model="SpeedFace V5L")
# Classic firmware predates the unified `user` table. ZAM1xx/ZAM2xx are the
# *new* dialect, so this stands in for an older K-series unit.
CLASSIC = wire.TerminalProfile(firmware="Ver 6.60.14", model="K40")
FP_ONLY = wire.TerminalProfile(firmware="ZAM230", modalities=frozenset({1}))
UNKNOWN = wire.TerminalProfile()


def line(plan: wire.CommandPlan) -> str:
	assert len(plan.lines) == 1, plan.lines
	return plan.lines[0]


class TestUserUpdateOwnership(unittest.TestCase):
	def test_unknown_privilege_is_omitted_not_defaulted(self):
		# The demotion bug: writing a local default onto a user the terminal has
		# already described. A create is different and does send Privilege=0.
		seen = wire.ObservedUser("3", "Test User", privilege=None, privilege_known=True)
		plan = wire.update_user(wire.DesiredUser("3", "Test User"), seen, NEW)
		self.assertIn("Name=Test User", line(plan))
		self.assertNotIn("Privilege=", line(plan))

	def test_observed_privilege_is_echoed_so_it_cannot_drop(self):
		seen = wire.ObservedUser("1", "Terminal Admin", privilege=14)
		plan = wire.update_user(wire.DesiredUser("1", "Terminal Admin"), seen, NEW)
		self.assertIn("Privilege=14", line(plan))

	def test_an_explicit_privilege_is_a_deliberate_promotion(self):
		plan = wire.update_user(wire.DesiredUser("9", "New Admin", privilege=14), None, NEW)
		self.assertIn("Privilege=14", line(plan))

	def test_absent_password_is_never_sent_as_empty(self):
		# An empty Password= is a *set*, which is how the admin password vanished.
		plan = wire.update_user(wire.DesiredUser("1", "Admin"), None, NEW)
		self.assertNotIn("Password=", line(plan))

	def test_observed_password_is_echoed_verbatim(self):
		seen = wire.ObservedUser("1", "Admin", privilege=14, password="483920")
		plan = wire.update_user(wire.DesiredUser("1", "Admin"), seen, NEW)
		self.assertIn("Password=483920", line(plan))

	def test_device_owned_fields_are_absent_when_the_terminal_did_not_report_them(self):
		# An update echoes what the terminal said, and nothing it did not say.
		# (A create is the exception; see test_creation_sends_the_documented_form.)
		seen = wire.ObservedUser("3", "Test User", privilege=0)
		out = line(wire.update_user(wire.DesiredUser("3", "Test User"), seen, NEW))
		for field in ("CardNo=", "Group=", "StartTime=", "EndTime=", "Disable=", "Verify="):
			self.assertNotIn(field, out)

	def test_device_owned_fields_are_echoed_when_observed(self):
		seen = wire.ObservedUser(
			"3", "Test User", privilege=0, group="2", start="864500000",
			end="864600000", disable="1", verify="3",
		)
		out = line(wire.update_user(wire.DesiredUser("3", "Test User"), seen, NEW))
		self.assertIn("Group=2", out)
		self.assertIn("StartTime=864500000", out)
		self.assertIn("EndTime=864600000", out)
		self.assertIn("Disable=1", out)  # a disabled user stays disabled
		self.assertIn("Verify=3", out)

	def test_unknown_privilege_withholds_the_update(self):
		seen = wire.ObservedUser("1", "Admin", privilege=None, privilege_known=False)
		plan = wire.update_user(wire.DesiredUser("1", "Renamed"), seen, NEW)
		self.assertEqual(plan.lines, ())
		self.assertIn("privilege unreadable", " ".join(plan.skipped))

	def test_control_characters_are_refused(self):
		with self.assertRaises(ValueError):
			wire.update_user(wire.DesiredUser("3", "Bad\tName"), None, NEW)

	def test_creation_sends_the_documented_form(self):
		# The ZAM230 fleet rejects the minimal line with -1004; a create must send
		# CardNo first and the device defaults explicitly (verified on production).
		out = line(wire.update_user(wire.DesiredUser("2", "Alex Morgan"), None, NEW))
		self.assertTrue(out.startswith("DATA UPDATE user CardNo=\tPin=2"), out)
		for fragment in (
			"Group=1", "StartTime=0", "EndTime=0", "Privilege=0", "Disable=0", "Verify=0"
		):
			self.assertIn(fragment, out)

	def test_observed_card_is_preserved(self):
		seen = wire.ObservedUser("2", "Alex Morgan", card="1001")
		plan = wire.update_user(wire.DesiredUser("2", "Alex Morgan"), seen, NEW)
		self.assertIn("CardNo=1001", line(plan))

	def test_explicit_user_dialect_beats_the_firmware_heuristic(self):
		self.assertIs(
			wire.TerminalProfile(firmware="ZAM230", user_dialect="Classic").dialect.user(wire.user_hint("ZAM230", "")),
			wire.UserVerb.CLASSIC,
		)
		self.assertIs(
			wire.TerminalProfile(firmware="OLD", user_dialect="New").dialect.user(wire.user_hint("OLD", "")),
			wire.UserVerb.NEW,
		)
		self.assertIs(wire.Dialect().user(wire.user_hint("ZAM230", "")), wire.UserVerb.NEW)

	def test_new_dialect_uses_lowercase_user_table(self):
		self.assertIn("DATA UPDATE user ", line(wire.update_user(wire.DesiredUser("1", "A"), None, NEW)))

	def test_classic_dialect_uses_userinfo_and_pri(self):
		out = line(wire.update_user(wire.DesiredUser("1", "A"), None, CLASSIC))
		self.assertIn("DATA UPDATE USERINFO PIN=1", out)
		self.assertIn("Name=A", out)
		self.assertNotIn("Privilege=", out)

	def test_delete_uses_the_matching_dialect(self):
		self.assertIn("DATA DELETE user", line(wire.delete_user("3", NEW)))
		self.assertIn("DATA DELETE USERINFO", line(wire.delete_user("3", CLASSIC)))


class TestTemplatePlanning(unittest.TestCase):
	def unified(self, **kwargs) -> wire.Template:
		base = dict(
			pin="3", modality=1, slot=8, index=0, major=10, minor=0, size=4, tmp="AAECAw=="
		)
		base.update(kwargs)
		return wire.Template(**base)

	def test_unified_fingerprint_uses_the_only_verb_that_stores_it(self):
		plan = wire.template_line(self.unified(), NEW)
		self.assertIn("DATA UPDATE BIODATA", line(plan))
		self.assertIn("MajorVer=10", line(plan))
		self.assertIn("No=8", line(plan))
		self.assertIn("Index=0", line(plan))
		self.assertNotIn("FINGERTMP", line(plan))

	def test_a_second_template_in_the_same_slot_is_a_different_index(self):
		out = line(wire.template_line(self.unified(index=1), NEW))
		self.assertIn("No=8", out)
		self.assertIn("Index=1", out)

	def test_legacy_fingerprint_uses_size_in_bytes(self):
		plan = wire.template_line(self.unified(major=9), NEW)
		out = line(plan)
		self.assertIn("DATA UPDATE FINGERTMP", out)
		self.assertIn("FID=8", out)
		self.assertIn("Size=4", out)

	def test_face_is_withheld_from_a_fingerprint_only_terminal(self):
		plan = wire.template_line(self.unified(modality=9, major=0), FP_ONLY)
		self.assertEqual(plan.lines, ())
		self.assertIn("face", " ".join(plan.skipped))

	def test_face_uses_the_camelcase_form_by_default(self):
		# CamelCase is the only unified form proven on this fleet. Lowercase is
		# learned from a -1 rejection, never assumed from the user dialect.
		profile = wire.TerminalProfile(firmware="ZAM230", modalities=frozenset({1, 9}))
		out = line(wire.template_line(self.unified(modality=9, major=0), profile))
		self.assertIn("DATA UPDATE BIODATA", out)
		self.assertIn("Type=9", out)

	def test_face_uses_the_lowercase_form_when_that_axis_is_learned(self):
		profile = wire.TerminalProfile(
			firmware="ZAM230", modalities=frozenset({1, 9}), template_dialect="Lower"
		)
		out = line(wire.template_line(self.unified(modality=9, major=0), profile))
		self.assertIn("DATA UPDATE biodata", out)
		self.assertIn("type=9", out)
		self.assertNotIn("Type=", out)

	def test_palm_uses_the_camelcase_form_by_default(self):
		profile = wire.TerminalProfile(firmware="ZAM230", modalities=frozenset({1, 8, 9}))
		out = line(wire.template_line(self.unified(modality=8, major=20, minor=1), profile))
		self.assertIn("DATA UPDATE BIODATA", out)
		self.assertIn("Type=8", out)
		self.assertIn("MajorVer=20", out)
		self.assertIn("MinorVer=1", out)

	def test_palm_uses_the_lowercase_form_when_that_axis_is_learned(self):
		profile = wire.TerminalProfile(
			firmware="ZAM230", modalities=frozenset({1, 8, 9}), template_dialect="Lower"
		)
		out = line(wire.template_line(self.unified(modality=8, major=20, minor=1), profile))
		self.assertIn("DATA UPDATE biodata", out)
		self.assertIn("type=8", out)
		self.assertIn("majorver=20", out)

	def test_user_and_template_axes_are_independent(self):
		# A unit can take the new user verb and still need CamelCase templates.
		profile = wire.TerminalProfile(
			firmware="ZAM230",
			modalities=frozenset({1, 8}),
			user_dialect="New",
			template_dialect="Camel",
		)
		user = line(wire.update_user(wire.DesiredUser("2", "A"), None, profile))
		template = line(wire.template_line(self.unified(modality=8, major=20), profile))
		self.assertIn("DATA UPDATE user ", user)
		self.assertIn("DATA UPDATE BIODATA", template)

	def test_palm_is_withheld_from_a_fingerprint_only_terminal(self):
		plan = wire.template_line(self.unified(modality=8, major=20), FP_ONLY)
		self.assertEqual(plan.lines, ())
		self.assertIn("palm", " ".join(plan.skipped))

	def test_unknown_capabilities_allow_only_fingerprint(self):
		self.assertTrue(wire.template_line(self.unified(), UNKNOWN).lines)
		self.assertFalse(wire.template_line(self.unified(modality=9), UNKNOWN).lines)

	def test_algorithm_mismatch_is_skipped_with_a_reason(self):
		profile = wire.TerminalProfile(firmware="ZAM230", modalities=frozenset({1}), fp_major=9)
		plan = wire.template_line(self.unified(major=10), profile)
		self.assertEqual(plan.lines, ())
		self.assertIn("v10", " ".join(plan.skipped))

	def test_empty_template_payload_is_refused(self):
		self.assertFalse(wire.template_line(self.unified(tmp=""), NEW).lines)

	def test_enroll_is_profile_then_templates_and_each_is_its_own_ack(self):
		plan = wire.enroll_user(
			wire.DesiredUser("3", "Test User"),
			None,
			(self.unified(), self.unified(modality=9, major=0)),
			NEW,
		)
		self.assertEqual(len(plan.lines), 2)  # profile + unified fingerprint only
		self.assertEqual(len(plan.skipped), 1)  # face withheld (unknown/absent modality)
		self.assertTrue(all(l.startswith("DATA UPDATE") for l in plan.lines))


class TestClockCommand(unittest.TestCase):
	def test_only_datetime_is_sent(self):
		from datetime import datetime

		out = line(wire.set_clock(datetime(2026, 11, 25, 12, 59, 31)))
		self.assertEqual(out, "SET OPTIONS DateTime=864565171")
		self.assertNotIn("TimeZone", out)


class TestTemplateQuery(unittest.TestCase):
	def test_palm_query_is_the_form_the_fleet_answered(self):
		# This exact line (with a different wire id) made ZAM0000000001 upload a
		# Type=8/MajorVer=20 template on 2026-11-26.
		self.assertEqual(
			line(wire.query_biodata("2", 8)),
			"DATA QUERY BIODATA Type=8\tPIN=2",
		)

	def test_query_rejects_control_characters_in_the_pin(self):
		with self.assertRaises(ValueError):
			wire.query_biodata("2\tPIN=3", 8)

	def test_fingerprint_query_uses_biodata_type_one(self):
		# Recorded 2026-11-27: the terminal returned a stored fingerprint as
		# ``BIODATA Pin=2 No=7 Type=1`` in answer to exactly this line.
		self.assertEqual(
			line(wire.query_biodata("2", 1)),
			"DATA QUERY BIODATA Type=1\tPIN=2",
		)


class TestUserPlan(unittest.TestCase):
	def test_missing_user_is_enrolled(self):
		result = plan_users({"3": wire.DesiredUser("3", "Test User")}, {})
		self.assertEqual([a.kind for a in result.actions], ["Enroll User"])

	def test_unchanged_user_produces_no_action(self):
		result = plan_users(
			{"3": wire.DesiredUser("3", "Test User")},
			{"3": wire.ObservedUser("3", "Test User", privilege=0)},
		)
		self.assertTrue(result.empty)

	def test_rename_is_an_update(self):
		result = plan_users(
			{"3": wire.DesiredUser("3", "Pilot Renamed")},
			{"3": wire.ObservedUser("3", "Test User", privilege=0)},
		)
		self.assertEqual([a.kind for a in result.actions], ["Update User"])

	def test_admin_pins_are_never_rewritten(self):
		observed = {"1": wire.ObservedUser("1", "Terminal Admin", privilege=14)}
		result = plan_users({"1": wire.DesiredUser("1", "Alex Morgan")}, observed)
		self.assertTrue(result.empty)
		self.assertIn("administrator", " ".join(result.skipped))

	def test_reserved_admin_pin_is_skipped_without_a_roster(self):
		# The dangerous case: this firmware cannot report a roster, so `observed`
		# is empty and a mapped admin PIN would look like a new user. The reserved
		# list is the only guard against a create demoting it with Privilege=0.
		result = plan_users(
			{"1": wire.DesiredUser("1", "Alex Morgan"), "2": wire.DesiredUser("2", "Test User")},
			{},
			reserved={"1"},
		)
		self.assertEqual([a.pin for a in result.actions], ["2"])
		self.assertIn("reserved", " ".join(result.skipped))

	def test_reserved_list_is_not_required(self):
		result = plan_users({"3": wire.DesiredUser("3", "Test User")}, {})
		self.assertEqual([a.kind for a in result.actions], ["Enroll User"])

	def test_unreadable_privilege_is_left_alone(self):
		observed = {"1": wire.ObservedUser("1", "Someone", privilege=None, privilege_known=False)}
		result = plan_users({"1": wire.DesiredUser("1", "Renamed")}, observed)
		self.assertTrue(result.empty)
		self.assertIn("unreadable", " ".join(result.skipped))

	def test_an_unmapped_enrolment_is_never_deleted(self):
		# Someone enrolled on the terminal but not yet mapped in ERPNext must
		# survive every reconcile pass: there is no delete action at all.
		result = plan_users({}, {"3": wire.ObservedUser("3", "New Hire", privilege=0)})
		self.assertTrue(result.empty)
		self.assertNotIn("Delete", " ".join(a.kind for a in result.actions))


if __name__ == "__main__":
	unittest.main()
