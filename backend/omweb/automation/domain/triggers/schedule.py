# backend/omweb/automation/domain/triggers/schedule.py

"""Schedule trigger -- fires on a timer.

Three schedule kinds share this trigger's discriminator (see
``adapters/persistence/models/schedule.py`` for the DB side):

  * **cron**       -- ``expression`` is a 5-field cron in ``timezone``
  * **interval**   -- fires every ``interval_seconds``
  * **one_time**   -- fires exactly once at ``one_shot_at``

The trigger dict stored on ``automation.triggers`` reflects ONE of
these shapes. This module's job is to validate the shape without
duplicating the scheduler's cron parser -- the parser runs at
schedule-creation time (Phase 6c), not here. A malformed
expression is caught when the schedule row is created; this
trigger accepts any non-empty string and leaves the parse to the
scheduler.

Rationale for the split: trigger validation runs on every
automation save (including a dry edit of an unrelated field),
which must be fast. Parsing cron on every save is wasted work
when 99% of saves leave the trigger unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from omweb.automation.domain.triggers.base import (
    TRIGGER_TYPE_SCHEDULE,
    BaseTrigger,
)
from omweb.automation.shared.errors import ValidationError


_VALID_MISFIRE_POLICIES = frozenset(
    {"skip", "run_once", "catch_up"}
)
_VALID_SCHEDULE_KINDS = frozenset(
    {"cron", "interval", "one_time"}
)


@dataclass(frozen=True, slots=True)
class ScheduleTrigger(BaseTrigger):
    """A time-based trigger.

    Attributes:
        kind: ``"cron"``, ``"interval"``, or ``"one_time"``.
            Defaults to ``"cron"`` when the caller omits it --
            the most common shape in the UI.
        expression: Cron expression (cron kind only).
        timezone: IANA timezone name. Defaults to UTC.
        interval_seconds: Interval length (interval kind only).
        one_shot_at: ISO 8601 UTC fire time (one_time kind only).
        misfire_policy: What to do about missed slots. See
            ``scheduler.py``.
        max_catch_up: Backfill cap for ``catch_up``.
    """

    type: str = TRIGGER_TYPE_SCHEDULE
    kind: str = "cron"
    expression: str | None = None
    timezone: str = "UTC"
    interval_seconds: int | None = None
    one_shot_at: str | None = None
    misfire_policy: str = "skip"
    max_catch_up: int = 10

    def __post_init__(self) -> None:
        # See ``ManualTrigger.__post_init__`` for why this is a
        # direct base-class call rather than ``super()`` -- it is
        # the ``@dataclass(slots=True)`` + inheritance interaction.
        BaseTrigger.__post_init__(self)

        if self.kind not in _VALID_SCHEDULE_KINDS:
            raise ValidationError(
                f"Invalid schedule kind {self.kind!r}. "
                f"Allowed: {sorted(_VALID_SCHEDULE_KINDS)}.",
                extra={"kind": self.kind},
            )

        if self.misfire_policy not in _VALID_MISFIRE_POLICIES:
            raise ValidationError(
                f"Invalid misfire_policy {self.misfire_policy!r}. "
                f"Allowed: {sorted(_VALID_MISFIRE_POLICIES)}.",
                extra={"misfire_policy": self.misfire_policy},
            )

        if self.max_catch_up < 1:
            raise ValidationError(
                "max_catch_up must be >= 1.",
                extra={"max_catch_up": self.max_catch_up},
            )

        # Per-kind shape checks. The parser is intentionally
        # shallow: it verifies that the field exists and has
        # the right primitive type. Semantic validation (cron
        # parse, timezone resolution) happens at schedule-create
        # time where the scheduler adapter can report a
        # user-readable error.
        if self.kind == "cron":
            if not self.expression or not self.expression.strip():
                raise ValidationError(
                    "Cron schedules require a non-empty "
                    "'expression'.",
                    extra={"kind": self.kind},
                )
        elif self.kind == "interval":
            if (
                self.interval_seconds is None
                or self.interval_seconds <= 0
            ):
                raise ValidationError(
                    "Interval schedules require 'interval_seconds' "
                    "> 0.",
                    extra={"kind": self.kind},
                )
        elif self.kind == "one_time":
            if not self.one_shot_at or not self.one_shot_at.strip():
                raise ValidationError(
                    "One-time schedules require 'one_shot_at'.",
                    extra={"kind": self.kind},
                )

        if not self.timezone or not self.timezone.strip():
            raise ValidationError(
                "timezone must be non-empty.",
            )

    @classmethod
    def known_fields(cls) -> frozenset[str]:
        return frozenset({
            "type",
            "kind",
            "expression",
            "timezone",
            "interval_seconds",
            "one_shot_at",
            "misfire_policy",
            "max_catch_up",
        })

    def to_dict(self) -> dict[str, Any]:
        # Same ``super()`` limitation as ``__post_init__`` --
        # ``@dataclass(slots=True)`` replaces the class object.
        payload = BaseTrigger.to_dict(self)
        payload["kind"] = self.kind
        payload["timezone"] = self.timezone
        payload["misfire_policy"] = self.misfire_policy
        payload["max_catch_up"] = self.max_catch_up
        if self.kind == "cron" and self.expression is not None:
            payload["expression"] = self.expression
        elif self.kind == "interval" and self.interval_seconds is not None:
            payload["interval_seconds"] = self.interval_seconds
        elif self.kind == "one_time" and self.one_shot_at is not None:
            payload["one_shot_at"] = self.one_shot_at
        return payload


__all__ = ["ScheduleTrigger"]
