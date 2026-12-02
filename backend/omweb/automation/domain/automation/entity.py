# backend/omweb/automation/domain/automation/entity.py

"""Pure domain entity for an Automation.

This module contains NO SQLAlchemy, NO async, NO I/O. It is the
authoritative business representation of an Automation used by use
cases and invariants. Persistence is handled by a separate ORM model
in `adapters/persistence/models/automation.py` and a mapper in
`adapters/persistence/mappers/automation_mapper.py`.

Rules (plan §4.1):
  * Every Automation has a stable identity (`id`) and a monotonic
    `revision` for optimistic concurrency.
  * Definition edits increment `revision` and never mutate a published
    version — earlier Runs keep referring to their original version.
  * The entity validates invariants in `__post_init__` so no invalid
    object can exist in memory.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from omweb.automation.domain.automation.status import (
    ALLOWED_AUTOMATION_TRANSITIONS,
    AutomationStatus,
    ScopeType,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AutomationScope:
    """Scope of an Automation (global or project-bound).

    `GLOBAL` carries no `project_id`; `PROJECT` requires one. This
    replaces the misleading `project_id=""` placeholder called out in
    the plan (§13.5).
    """

    type: ScopeType
    project_id: str | None = None

    def __post_init__(self) -> None:
        if self.type == ScopeType.PROJECT:
            if not self.project_id:
                raise ValidationError(
                    "PROJECT scope requires a non-empty project_id."
                )
        elif self.type == ScopeType.GLOBAL:
            if self.project_id is not None:
                raise ValidationError(
                    "GLOBAL scope must not carry a project_id."
                )


@dataclass(frozen=True, slots=True)
class ModelSelection:
    """Which model an Automation uses by default."""

    provider_id: str
    model_id: str
    connection_id: str | None = None

    def __post_init__(self) -> None:
        if not self.provider_id or not self.model_id:
            raise ValidationError(
                "ModelSelection requires provider_id and model_id."
            )


# ---------------------------------------------------------------------------
# Entity
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Automation:
    """Immutable domain snapshot of an Automation definition.

    Immutability is enforced (`frozen=True`) because every state change
    MUST produce a new instance via `with_*()` methods. This makes it
    impossible for a use case to accidentally mutate shared state.

    Attributes:
        id: UUIDv7 identifier.
        name: Human-readable name.
        description: Optional free-form description.
        scope: Global or project-scoped.
        status: Lifecycle status.
        workflow_version: Currently active workflow version number.
        model: Default model selection.
        triggers: Serialized trigger definitions (JSON-safe dicts).
        context_config: Serialized context-sources configuration.
        policies: Serialized policy rules.
        budgets: Serialized budget limits.
        concurrency: Serialized overlap/misfire policy.
        failure_policy: Serialized retry configuration.
        retention_policy: Serialized retention config.
        revision: Optimistic-concurrency revision counter (>=1).
        created_at: ISO 8601 UTC string.
        updated_at: ISO 8601 UTC string.
        deleted_at: Soft-delete marker (None = live).
    """

    id: str
    name: str
    scope: AutomationScope
    status: AutomationStatus
    workflow_version: int
    model: ModelSelection
    triggers: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    description: str | None = None
    context_config: dict[str, Any] = field(default_factory=dict)
    policies: dict[str, Any] = field(default_factory=dict)
    budgets: dict[str, Any] = field(default_factory=dict)
    concurrency: dict[str, Any] = field(default_factory=dict)
    failure_policy: dict[str, Any] = field(default_factory=dict)
    retention_policy: dict[str, Any] = field(default_factory=dict)
    revision: int = 1
    created_at: str = ""
    updated_at: str = ""
    deleted_at: str | None = None

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("Automation.id must be non-empty.")
        if not self.name or not self.name.strip():
            raise ValidationError("Automation.name must be non-empty.")
        if self.workflow_version < 1:
            raise ValidationError("workflow_version must be >= 1.")
        if self.revision < 1:
            raise ValidationError("revision must be >= 1.")

    # ------------------------------------------------------------------
    # Derived properties
    # ------------------------------------------------------------------

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @property
    def project_id(self) -> str | None:
        return self.scope.project_id

    @property
    def is_global(self) -> bool:
        return self.scope.type == ScopeType.GLOBAL

    # ------------------------------------------------------------------
    # State transitions (return new instances)
    # ------------------------------------------------------------------

    def _assert_transition(self, target: AutomationStatus) -> None:
        allowed = ALLOWED_AUTOMATION_TRANSITIONS.get(self.status, frozenset())
        if target not in allowed:
            raise ValidationError(
                f"Invalid automation status transition: "
                f"{self.status.value} -> {target.value}"
            )

    def with_status(
        self,
        target: AutomationStatus,
        *,
        now_iso: str,
    ) -> "Automation":
        """Transition to a new lifecycle status (validated)."""
        self._assert_transition(target)
        return replace(
            self,
            status=target,
            revision=self.revision + 1,
            updated_at=now_iso,
        )

    def with_workflow_version(
        self,
        new_version: int,
        *,
        now_iso: str,
    ) -> "Automation":
        """Bump the active workflow version."""
        if new_version < 1:
            raise ValidationError("workflow_version must be >= 1.")
        return replace(
            self,
            workflow_version=new_version,
            revision=self.revision + 1,
            updated_at=now_iso,
        )

    def with_soft_delete(self, *, now_iso: str) -> "Automation":
        """Mark the automation as soft-deleted."""
        return replace(
            self,
            deleted_at=now_iso,
            revision=self.revision + 1,
            updated_at=now_iso,
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def new_automation(
    *,
    name: str,
    scope: AutomationScope,
    workflow_version: int,
    model: ModelSelection,
    triggers: tuple[dict[str, Any], ...] = (),
    description: str | None = None,
    context_config: dict[str, Any] | None = None,
    policies: dict[str, Any] | None = None,
    budgets: dict[str, Any] | None = None,
    concurrency: dict[str, Any] | None = None,
    failure_policy: dict[str, Any] | None = None,
    retention_policy: dict[str, Any] | None = None,
    now_iso: str,
) -> Automation:
    """Build a fresh Automation in `ENABLED` status with revision 1."""
    return Automation(
        id=new_id(),
        name=name,
        scope=scope,
        status=AutomationStatus.ENABLED,
        workflow_version=workflow_version,
        model=model,
        triggers=triggers,
        description=description,
        context_config=context_config or {},
        policies=policies or {},
        budgets=budgets or {},
        concurrency=concurrency or {},
        failure_policy=failure_policy or {},
        retention_policy=retention_policy or {},
        revision=1,
        created_at=now_iso,
        updated_at=now_iso,
        deleted_at=None,
    )
