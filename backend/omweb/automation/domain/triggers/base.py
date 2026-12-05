# backend/omweb/automation/domain/triggers/base.py

"""Base type for automation triggers.

An ``Automation.triggers`` field is a tuple of JSON-safe dicts, NOT
typed entities -- the DB stores them as JSON and the API returns
them as-is. This module provides a typed *overlay* so validation,
parsing, and CLI tooling can work with them safely:

    raw dict  --parse-->  typed Trigger entity
                            (validate invariants)

The overlay approach keeps persistence simple (a single JSON
column) without forcing every caller to re-implement the same
``is this a valid schedule?`` check.

Design rules:

  * **Frozen dataclasses** -- triggers are values; changing one
    means creating a new automation revision, not mutating a
    field in place.

  * **No I/O, no async** -- this package is pure.

  * **Every subclass knows its own ``type``** and validates its
    own required fields. Adding a new trigger kind is a matter
    of adding a subclass + registering it in ``registry.py``.

  * **Round-trip is lossless** -- ``parse_trigger(x).to_dict() == x``
    for any input that was accepted. Any unknown keys the caller
    supplied are preserved in ``extra`` so a future field does not
    silently drop data on a save cycle.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from omweb.automation.shared.errors import ValidationError


#: All trigger kinds the platform currently understands.
TRIGGER_TYPE_MANUAL: str = "manual"
TRIGGER_TYPE_SCHEDULE: str = "schedule"
TRIGGER_TYPE_EVENT: str = "event"
TRIGGER_TYPE_CONDITION: str = "condition"


@dataclass(frozen=True, slots=True)
class BaseTrigger:
    """Common base for every trigger kind.

    Attributes:
        type: The discriminator string. Set by subclasses via a
            ``ClassVar`` -- callers never pass it.
        extra: Any keys the caller supplied that this build does
            not recognize. Preserved so a round-trip through
            ``to_dict`` does not lose forward-compatible fields.
    """

    type: ClassVar[str] = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.type:
            raise ValidationError(
                "Trigger.type must be set on the subclass."
            )
        if not isinstance(self.extra, dict):
            raise ValidationError(
                "Trigger.extra must be a dict."
            )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-safe representation of this trigger.

        Merges ``extra`` with the type-specific fields. Values
        from ``extra`` do NOT overwrite known fields -- a caller
        cannot smuggle a conflicting ``type`` through ``extra``.
        """
        payload: dict[str, Any] = dict(self.extra)
        payload["type"] = self.type
        return payload

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @classmethod
    def known_fields(cls) -> frozenset[str]:
        """Field names the subclass recognizes.

        Used by ``parse_trigger`` to decide which keys are
        "extra" and which are handled. Subclasses override.
        """
        return frozenset({"type"})


__all__ = [
    "BaseTrigger",
    "TRIGGER_TYPE_CONDITION",
    "TRIGGER_TYPE_EVENT",
    "TRIGGER_TYPE_MANUAL",
    "TRIGGER_TYPE_SCHEDULE",
]
