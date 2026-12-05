# backend/omweb/automation/domain/triggers/event.py

"""Event trigger -- fires on inbound events.

The event_type string is a dotted, namespaced identifier:

    telegram.message.received
    email.message.received
    webhook.issue.created
    task.updated

The first segment is the source (channel kind, or a system
namespace like ``task`` or ``case``). The platform matches
inbound events to triggers by exact string equality on
``event_type``. Wildcards are not supported in this version --
add a new event type rather than trying to pattern-match one.

Optional ``connection_id`` narrows the trigger to events
arriving through one connection. When omitted, any matching
event fires the automation regardless of which connection
delivered it. This is the right default for the "one bot, one
automation" case; the narrowing exists for multi-connection
setups where the same event_type arrives via several channels.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from omweb.automation.domain.triggers.base import (
    TRIGGER_TYPE_EVENT,
    BaseTrigger,
)
from omweb.automation.shared.errors import ValidationError


#: Minimal shape check for event_type strings. Intentionally
#: permissive -- the platform registers new event types every
#: phase, and any segment-based namespace is valid.
_MAX_EVENT_TYPE_LEN = 200


@dataclass(frozen=True, slots=True)
class EventTrigger(BaseTrigger):
    """A trigger that fires when an inbound event matches."""

    type: str = TRIGGER_TYPE_EVENT
    event_type: str = ""
    connection_id: str | None = None

    def __post_init__(self) -> None:
        # See ``ManualTrigger.__post_init__`` for the
        # ``super()`` vs. explicit-base-call rationale.
        BaseTrigger.__post_init__(self)

        if not self.event_type or not self.event_type.strip():
            raise ValidationError(
                "Event triggers require a non-empty 'event_type'.",
            )
        if len(self.event_type) > _MAX_EVENT_TYPE_LEN:
            raise ValidationError(
                f"event_type exceeds {_MAX_EVENT_TYPE_LEN} "
                f"characters.",
                extra={"length": len(self.event_type)},
            )
        # At least one dot -- "telegram.message.received" passes,
        # bare "message" does not. This is a sanity check, not a
        # strict grammar; the exact segments are up to the
        # emitting channel.
        if "." not in self.event_type:
            raise ValidationError(
                "event_type must be a dotted, namespaced string "
                "(e.g. 'telegram.message.received').",
                extra={"event_type": self.event_type},
            )

        if self.connection_id is not None:
            if not isinstance(self.connection_id, str):
                raise ValidationError(
                    "connection_id must be a string or None.",
                    extra={
                        "type": type(self.connection_id).__name__
                    },
                )
            if not self.connection_id.strip():
                raise ValidationError(
                    "connection_id, when supplied, must be "
                    "non-empty.",
                )

    @classmethod
    def known_fields(cls) -> frozenset[str]:
        return frozenset({
            "type",
            "event_type",
            "connection_id",
        })

    def to_dict(self) -> dict[str, Any]:
        # See ``ScheduleTrigger.to_dict`` for the ``super()``
        # limitation note -- same rationale.
        payload = BaseTrigger.to_dict(self)
        payload["event_type"] = self.event_type
        if self.connection_id is not None:
            payload["connection_id"] = self.connection_id
        return payload


__all__ = ["EventTrigger"]
