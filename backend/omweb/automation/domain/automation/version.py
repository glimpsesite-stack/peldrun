# backend/omweb/automation/domain/automation/version.py

"""Immutable snapshot of an Automation definition at a specific revision.

Design rationale (plan §4.1):
  * Every edit produces a NEW version row; old rows are never mutated.
  * Runs reference a specific version number, so a later edit does not
    invalidate a run that started before it.
  * The `snapshot` field stores the full serialized definition so
    historical Runs remain reproducible even if the live `automations`
    row drifts.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from omweb.automation.shared.errors import ValidationError


@dataclass(frozen=True, slots=True)
class AutomationVersion:
    """A frozen snapshot of an Automation at a point in time.

    Attributes:
        id: UUIDv7 identifier.
        automation_id: Foreign key to `automations.id`.
        version: Monotonically increasing version number (>= 1).
        snapshot: Full serialized definition captured at this version.
        created_by: Opaque actor identifier (user id, "system", etc.).
        created_at: ISO 8601 UTC string.
    """

    id: str
    automation_id: str
    version: int
    snapshot: dict[str, Any]
    created_by: str
    created_at: str

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("AutomationVersion.id must be non-empty.")
        if not self.automation_id:
            raise ValidationError(
                "AutomationVersion.automation_id must be non-empty."
            )
        if self.version < 1:
            raise ValidationError(
                "AutomationVersion.version must be >= 1."
            )
        if not isinstance(self.snapshot, dict):
            raise ValidationError(
                "AutomationVersion.snapshot must be a dict."
            )
        if not self.created_by:
            raise ValidationError(
                "AutomationVersion.created_by must be non-empty."
            )
        if not self.created_at:
            raise ValidationError(
                "AutomationVersion.created_at must be non-empty."
            )
