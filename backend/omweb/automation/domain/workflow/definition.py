# backend/omweb/automation/domain/workflow/definition.py

"""Pure domain models for workflow definitions and versions.

`WorkflowDefinition` is the logical container that ties an Automation
to a versioned workflow. `WorkflowVersion` is an immutable snapshot of
the steps at a specific version — Runs reference a specific version
number, so later edits never change a run that already started
(plan §4.4 rule 7).

Design rules:
  * Definition and version are separate entities (mirrors the pattern
    used by `Automation` / `AutomationVersion`).
  * The version holds the tuple of steps; step validation is delegated
    to `WorkflowStep.__post_init__` and the graph/validator layer.
  * No DB shape, no Pydantic — persistence is handled by ORM models.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.domain.workflow.step import WorkflowStep
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# WorkflowDefinition
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    """Logical workflow owned by an Automation.

    A definition is a stable container; the actual steps live in
    `WorkflowVersion` rows. Editing a workflow creates a new version,
    never mutates an existing one.

    Attributes:
        id: UUIDv7 identifier.
        automation_id: Owning automation.
        name: Human-readable name.
        current_version: Number of the latest version (>= 1).
        created_at: ISO 8601 UTC string.
        updated_at: ISO 8601 UTC string.
    """

    id: str
    automation_id: str
    name: str
    current_version: int
    created_at: str
    updated_at: str

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("WorkflowDefinition.id must be non-empty.")
        if not self.automation_id:
            raise ValidationError(
                "WorkflowDefinition.automation_id must be non-empty."
            )
        if not self.name or not self.name.strip():
            raise ValidationError(
                "WorkflowDefinition.name must be non-empty."
            )
        if self.current_version < 1:
            raise ValidationError(
                "WorkflowDefinition.current_version must be >= 1."
            )


# ---------------------------------------------------------------------------
# WorkflowVersion
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkflowVersion:
    """Immutable snapshot of a workflow at a specific version.

    The `steps` tuple is the authoritative execution graph. Runs hold
    the version number they started with, and the engine re-reads this
    exact version to resume — a later edit does NOT affect old runs.

    Attributes:
        id: UUIDv7 identifier.
        definition_id: FK to `WorkflowDefinition.id`.
        version: Monotonic version number (>= 1).
        steps: Immutable tuple of `WorkflowStep`.
        created_by: Opaque actor (user id or "system").
        created_at: ISO 8601 UTC string.
    """

    id: str
    definition_id: str
    version: int
    steps: tuple[WorkflowStep, ...]
    created_by: str
    created_at: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("WorkflowVersion.id must be non-empty.")
        if not self.definition_id:
            raise ValidationError(
                "WorkflowVersion.definition_id must be non-empty."
            )
        if self.version < 1:
            raise ValidationError("WorkflowVersion.version must be >= 1.")
        if not isinstance(self.steps, tuple) or not self.steps:
            raise ValidationError(
                "WorkflowVersion.steps must be a non-empty tuple."
            )
        if not self.created_by:
            raise ValidationError(
                "WorkflowVersion.created_by must be non-empty."
            )
        if not self.created_at:
            raise ValidationError(
                "WorkflowVersion.created_at must be non-empty."
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def step_by_id(self, step_id: str) -> WorkflowStep | None:
        """Return the step with the given ID, or None."""
        for step in self.steps:
            if step.id == step_id:
                return step
        return None

    @property
    def step_ids(self) -> frozenset[str]:
        return frozenset(s.id for s in self.steps)


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def new_workflow_definition(
    *,
    automation_id: str,
    name: str,
    now_iso: str,
) -> WorkflowDefinition:
    """Create a fresh workflow definition at version 1."""
    return WorkflowDefinition(
        id=new_id(),
        automation_id=automation_id,
        name=name,
        current_version=1,
        created_at=now_iso,
        updated_at=now_iso,
    )


def new_workflow_version(
    *,
    definition_id: str,
    version: int,
    steps: list[WorkflowStep],
    created_by: str,
    now_iso: str,
    metadata: dict[str, Any] | None = None,
) -> WorkflowVersion:
    """Build a new version snapshot from a list of steps."""
    return WorkflowVersion(
        id=new_id(),
        definition_id=definition_id,
        version=version,
        steps=tuple(steps),
        created_by=created_by,
        created_at=now_iso,
        metadata=metadata or {},
    )
