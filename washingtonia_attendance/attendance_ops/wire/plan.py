"""The pure desired-versus-actual decision.

Kept in the wire package so it can be exercised without a bench. The old
``plan.py`` compared the desired roster against a *history of acks*; this one
compares against :class:`~.effects.DeviceState`, where an ack is a claim scoped
to a generation and a capture is an observation.

The ownership guards that used to live in the old diff are still here, because
they are decisions, not rendering:

* a terminal's own administrator is never rewritten, even when the roster is
  unobservable and the PIN looks new;
* a PIN whose privilege could not be read is left alone;
* nothing is ever deleted by a convergence pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable, Iterable, Mapping

from .command import Command, DesiredUser, Template, template_effect
from .effects import DeviceState, Presence
from .ops import Op
from .types import ADMIN_PRIVILEGES


def plan(
	desired: Mapping[str, DesiredUser],
	device: DeviceState,
	reserved: frozenset[str],
	templates_for: Callable[[str], Iterable[tuple[str, Template]]],
	reassert_days: int,
	now: datetime,
) -> tuple[list[Command], list[tuple[str, str]]]:
	"""Return the commands the device is missing, and the PINs left alone."""
	commands_out: list[Command] = []
	skipped: list[tuple[str, str]] = []

	for pin, want in desired.items():
		if pin in reserved:
			skipped.append((pin, "reserved for the terminal's own administrator"))
			continue
		seen = device.observed.get(pin)
		if seen is not None and want.privilege is None:
			if not seen.privilege_known:
				# Editing a record whose privilege we could not read is how the
				# pilot's super admin was demoted. Refuse rather than guess.
				skipped.append((pin, "privilege unreadable — left untouched"))
				continue
			if seen.privilege in ADMIN_PRIVILEGES:
				# Someone mapped the terminal's own admin PIN to an employee. The
				# punch will never be a check-in, and rewriting the record is how
				# the admin was demoted before.
				skipped.append((pin, "terminal administrator — left untouched"))
				continue
		presence = device.user(pin, want.name)
		# An explicit privilege is a deliberate human act (promote/demote), so it
		# must be sent even when the name already matches. Nothing else about the
		# device-owned fields is compared: they are not ours.
		privilege_change = want.privilege is not None and (
			seen is None or seen.privilege != want.privilege
		)
		if presence in (Presence.OBSERVED, Presence.CLAIMED) and not privilege_change:
			continue
		commands_out.append(
			Command(
				op=Op.UPSERT_USER,
				pin=pin,
				user=want,
				seen=seen,
				mode="create" if presence is Presence.MISSING else "update",
			)
		)

	for pin, want in desired.items():
		if pin in reserved:
			continue
		# Ordering is structural: a template for a PIN that is not on the
		# terminal is acked and discarded (proven on ZAM0000000001). Wait for
		# the profile claim, which the ack handler turns into a second pass.
		if device.user(pin, want.name) is Presence.MISSING:
			continue
		for checksum, template in templates_for(pin):
			if device.template(pin, template_effect(template, checksum), now, reassert_days) is not Presence.MISSING:
				continue
			commands_out.append(Command(op=Op.PUT_TEMPLATE, pin=pin, template=template, checksum=checksum))
	return commands_out, skipped


# ---------------------------------------------------------------------------
# Compatibility shape for the existing pure tests
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Action:
	kind: str
	pin: str
	user: DesiredUser | None = None


@dataclass(frozen=True)
class PlanResult:
	actions: tuple[Action, ...] = ()
	skipped: tuple[str, ...] = ()

	@property
	def empty(self) -> bool:
		return not self.actions


def plan_users(desired, observed, reserved=()) -> PlanResult:
	"""Diff against observations only. Kept for callers of the old pure API."""
	device = DeviceState(
		generation=1,
		observed=observed,
		observed_templates=frozenset(),
		claimed_users={},
		claimed_templates={},
	)
	commands, skipped = plan(
		desired,
		device,
		frozenset(str(pin) for pin in reserved),
		lambda pin: (),
		7,
		datetime.now(UTC),
	)
	return PlanResult(
		tuple(
			Action("Enroll User" if command.mode == "create" else "Update User", command.pin, command.user)
			for command in commands
		),
		tuple(reason for _, reason in skipped),
	)
