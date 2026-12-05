# backend/omweb/automation/domain/triggers/condition.py

"""Condition trigger -- fires on schedule, but only when a condition holds.

Two-stage semantics:

    1. The schedule fires (cron / interval / one_time).
    2. The ``condition`` expression is evaluated against the
       run's input payload and any current project state.

If the condition evaluates to ``False``, the fire is logged but no
run is created. This is the "check every hour, notify only if
the site changed" pattern from the plan (§11.3). The condition
expression is an opaque string today -- the evaluator lands in a
future phase. Until then, this trigger serves as a validated
carrier for the (expression, schedule) pair so a UI can build
it and a future runtime can consume it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.domain.triggers.base import (
    TRIGGER_TYPE_CONDITION,
    BaseTrigger,
)
from omweb.automation.shared.errors import ValidationError


_MAX_EXPRESSION_LEN = 4000


@dataclass(frozen=True, slots=True)
class ConditionTrigger(BaseTrigger):
    """A trigger whose fire is gated by a boolean expression.

    Attributes:
        expression: The poll schedule (cron or interval string).
            Required -- a condition without a polling cadence
            would need to be evaluated on every event, which
            turns it into an event trigger instead.
        condition: The boolean expression. Evaluated at fire
            time; a falsy result skips the run.
        timezone: IANA timezone for the polling schedule.
    """

    type: str = TRIGGER_TYPE_CONDITION
    expression: str = ""
    condition: str = ""
    timezone: str = "UTC"

    def __post_init__(self) -> None:
        # See ``ManualTrigger.__post_init__`` for the
        # ``super()`` vs. explicit-base-call rationale.
        BaseTrigger.__post_init__(self)

        if not self.expression or not self.expression.strip():
            raise ValidationError(
                "Condition triggers require a non-empty "
                "'expression' (the polling cadence).",
            )
        if not self.condition or not self.condition.strip():
            raise ValidationError(
                "Condition triggers require a non-empty "
                "'condition'.",
            )
        if len(self.condition) > _MAX_EXPRESSION_LEN:
            raise ValidationError(
                f"condition exceeds {_MAX_EXPRESSION_LEN} "
                f"characters.",
                extra={"length": len(self.condition)},
            )
        if not self.timezone or not self.timezone.strip():
            raise ValidationError(
                "timezone must be non-empty.",
            )

    @classmethod
    def known_fields(cls) -> frozenset[str]:
        return frozenset({
            "type",
            "expression",
            "condition",
            "timezone",
        })

    def to_dict(self) -> dict[str, Any]:
        # See ``ScheduleTrigger.to_dict`` for the ``super()``
        # limitation note -- same rationale.
        payload = BaseTrigger.to_dict(self)
        payload["expression"] = self.expression
        payload["condition"] = self.condition
        payload["timezone"] = self.timezone
        return payload


__all__ = ["ConditionTrigger"]
