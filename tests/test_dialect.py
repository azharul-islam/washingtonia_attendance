"""Dialect is a profile with independent axes, learned per axis.

The old model was one boolean that decided the user verb *and* the casing of a
face/palm template. Those are independent facts; the palm casing worked only
because both pilot units happened to be Classic. ``-629`` never learned at all
because it was graded ``unsupported`` before the learner ran.
"""

from __future__ import annotations

import unittest

from washingtonia_attendance.attendance_ops import wire


class TestAxes(unittest.TestCase):
	def test_user_and_template_axes_are_independent(self):
		dialect = wire.Dialect(user_verb=wire.UserVerb.NEW, template_form=wire.TemplateForm.CAMEL)
		self.assertIs(dialect.user(wire.UserVerb.CLASSIC), wire.UserVerb.NEW)
		self.assertIs(dialect.template(), wire.TemplateForm.CAMEL)

	def test_template_defaults_to_camel(self):
		# The only unified form proven on this fleet; lowercase is learned.
		self.assertIs(wire.Dialect().template(), wire.TemplateForm.CAMEL)

	def test_row_round_trip(self):
		dialect = wire.Dialect.from_row("New", "Lower")
		self.assertIs(dialect.user_verb, wire.UserVerb.NEW)
		self.assertIs(dialect.template_form, wire.TemplateForm.LOWER)
		self.assertEqual(dialect.row_values(), {"user_dialect": "New", "template_dialect": "Lower"})

	def test_blank_row_means_undecided(self):
		dialect = wire.Dialect.from_row("", "")
		self.assertIsNone(dialect.user_verb)
		self.assertIsNone(dialect.template_form)


class TestLearning(unittest.TestCase):
	def test_minus_629_flips_the_user_axis(self):
		# This is the branch the old code could never reach: -629 was graded
		# unsupported, so the learner (guarded on failed) never ran.
		learned = wire.learn(wire.Dialect(), wire.Op.UPSERT_USER, -629, wire.UserVerb.NEW)
		self.assertIs(learned.user_verb, wire.UserVerb.CLASSIC)

	def test_minus_1004_flips_the_user_axis(self):
		learned = wire.learn(wire.Dialect(), wire.Op.UPSERT_USER, -1004, wire.UserVerb.CLASSIC)
		self.assertIs(learned.user_verb, wire.UserVerb.NEW)

	def test_template_minus_1_flips_only_the_template_axis(self):
		learned = wire.learn(wire.Dialect(), wire.Op.PUT_TEMPLATE, -1, wire.TemplateForm.CAMEL)
		self.assertIs(learned.template_form, wire.TemplateForm.LOWER)
		self.assertIsNone(learned.user_verb)

	def test_an_explicit_axis_is_never_reflipped(self):
		dialect = wire.Dialect(user_verb=wire.UserVerb.CLASSIC)
		self.assertIsNone(wire.learn(dialect, wire.Op.UPSERT_USER, -629, wire.UserVerb.CLASSIC))

	def test_a_non_dialect_code_teaches_nothing(self):
		self.assertIsNone(wire.learn(wire.Dialect(), wire.Op.UPSERT_USER, -1, wire.UserVerb.NEW))
		self.assertIsNone(wire.learn(wire.Dialect(), wire.Op.REBOOT, -629, ""))


if __name__ == "__main__":
	unittest.main()
