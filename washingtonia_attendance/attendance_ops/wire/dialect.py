"""A device's wire personality, one axis per fact.

The previous model had a single ``new_user_dialect`` boolean. It decided the
user verb *and* the casing of a face/palm template. Those are independent: a
unit can accept ``DATA UPDATE user`` and still want ``DATA UPDATE BIODATA`` (or
the reverse), and the pilot fleet has already produced both user dialects under
identical firmware strings. One axis cannot carry two facts without aliasing
one of them, so the palm casing was keyed off the user dialect and worked only
by coincidence.

Learning is per axis, and only while the axis is unset. A second rejection
after a flip is a real failure, not another flip — that is the
anti-oscillation rule the old code wanted but could not express.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from .ops import Op


class UserVerb(StrEnum):
	NEW = "user"
	CLASSIC = "USERINFO"


class TemplateForm(StrEnum):
	CAMEL = "BIODATA"
	LOWER = "biodata"


# The persisted Select options are human labels, not wire tokens.
USER_VERB_LABELS = {UserVerb.NEW: "New", UserVerb.CLASSIC: "Classic"}
TEMPLATE_FORM_LABELS = {TemplateForm.CAMEL: "Camel", TemplateForm.LOWER: "Lower"}

USER_VERB_FROM_LABEL = {label: verb for verb, label in USER_VERB_LABELS.items()}
TEMPLATE_FORM_FROM_LABEL = {label: form for form, label in TEMPLATE_FORM_LABELS.items()}


@dataclass(frozen=True)
class Dialect:
	user_verb: UserVerb | None = None
	template_form: TemplateForm | None = None

	def user(self, hint: UserVerb) -> UserVerb:
		return self.user_verb or hint

	def template(self) -> TemplateForm:
		# CamelCase is the only unified-template form proven on this fleet: both
		# A and B stored a pushed palm with it on 2026-11-26. Lowercase is learned
		# from a ``Return=-1`` rejection, never assumed from the user dialect.
		return self.template_form or TemplateForm.CAMEL

	@classmethod
	def from_row(cls, user_dialect: str = "", template_dialect: str = "") -> Dialect:
		return cls(
			user_verb=USER_VERB_FROM_LABEL.get((user_dialect or "").strip()),
			template_form=TEMPLATE_FORM_FROM_LABEL.get((template_dialect or "").strip()),
		)

	def row_values(self) -> dict[str, str]:
		"""Only the axes that are decided. Used when persisting a learned fact."""
		values: dict[str, str] = {}
		if self.user_verb is not None:
			values["user_dialect"] = USER_VERB_LABELS[self.user_verb]
		if self.template_form is not None:
			values["template_dialect"] = TEMPLATE_FORM_LABELS[self.template_form]
		return values


def user_hint(firmware: str = "", model: str = "") -> UserVerb:
	"""A first guess for a unit that has never answered a user verb.

	It is deliberately only a hint: the live cutover disproved the same rule
	when two units with identical firmware strings wanted opposite verbs.
	"""
	firmware = (firmware or "").upper()
	model = (model or "").upper()
	if firmware.startswith(("ZAM1", "ZAM2")) or "SPEEDFACE" in model or "SPEEDFACE" in firmware:
		return UserVerb.NEW
	return UserVerb.CLASSIC


def learn(dialect: Dialect, op: Op, code: int | None, sent: str) -> Dialect | None:
	"""Correct one axis from a rejection, or return ``None``.

	``sent`` is the value that was actually rendered (a ``UserVerb`` or
	``TemplateForm`` value), not a guess from the response body. This is what
	lets ``-629`` and ``-1004`` both teach the user axis: the old learner ran
	only after ``failed``, but ``_grade`` maps ``-629`` to ``unsupported``, so a
	``-629`` rejection could never reach it and the unit was re-queued wrong
	every night.
	"""
	if op in (Op.UPSERT_USER, Op.DELETE_USER) and code in (-629, -1004):
		if dialect.user_verb is not None:
			return None
		flipped = UserVerb.CLASSIC if sent == UserVerb.NEW else UserVerb.NEW
		return replace(dialect, user_verb=flipped)
	if op is Op.PUT_TEMPLATE and code == -1:
		if dialect.template_form is not None:
			return None
		flipped = TemplateForm.LOWER if sent == TemplateForm.CAMEL else TemplateForm.CAMEL
		return replace(dialect, template_form=flipped)
	return None
