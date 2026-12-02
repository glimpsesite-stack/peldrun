# backend/omweb/automation/domain/execution/run.py

"""Pure domain entity for a Run.

A Run is one attempt to execute a specific `WorkflowVersion` triggered
by an automation. Its lifecycle is defined by `state.py`; the entity
exposes `with_*` methods that return new instances (immutable pattern,
matching `Automation`).

Key invariants (plan §11.3):
  * A Run captures the exact `workflow_version` at start time. Later
    edits to the workflow do NOT affect this run.
  * `trigger_event_id` is nullable: manual runs and scheduled runs
    without an explicit event use their own idempotency key.
  * `scheduled_for` is only set for scheduled triggers, and is stored
    as the ORIGINAL scheduled time (not "now" at execution) — critical
    for misfire idempotency (plan §5.3).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.state import (
    assert_run_transition,
    is_run_terminal,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Entity
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Run:
    """Immutable snapshot of a Run attempt.

    Attributes:
        id: UUIDv7 identifier.
        automation_id: Owning automation.
        workflow_version: Exact version captured at start.
        status: Current lifecycle state.
        trigger_kind: "manual" | "schedule" | "event" | "condition".
        trigger_event_id: Set when this run was started by an event.
        scheduled_for: ISO 8601 UTC scheduled time (schedule triggers only).
        idempotency_key: Unique per-run; see `shared.idempotency`.
        input_payload: Normalized trigger payload (JSON-safe dict).
        output_payload: Final output when status == succeeded.
        error: Structured error when status == failed.
        project_id: Denormalized for authorization filters.
        created_at: ISO 8601 UTC.
        updated_at: ISO 8601 UTC.
        started_at: When the run transitioned to running.
        finished_at: When the run reached a terminal state.
    """

    id: str
    automation_id: str
    workflow_version: int
    status: RunStatus
    trigger_kind: str
    idempotency_key: str
    created_at: str
    updated_at: str
    project_id: str | None = None
    trigger_event_id: str | None = None
    scheduled_for: str | None = None
    input_payload: dict[str, Any] = field(default_factory=dict)
    output_payload: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    started_at: str | None = None
    finished_at: str | None = None

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("Run.id must be non-empty.")
        if not self.automation_id:
            raise ValidationError("Run.automation_id must be non-empty.")
        if self.workflow_version < 1:
            raise ValidationError("Run.workflow_version must be >= 1.")
        if not self.trigger_kind:
            raise ValidationError("Run.trigger_kind must be non-empty.")
        if not self.idempotency_key:
            raise ValidationError("Run.idempotency_key must be non-empty.")
        if self.scheduled_for is not None and self.trigger_kind != "schedule":
            raise ValidationError(
                "Run.scheduled_for is only valid with trigger_kind='schedule'."
            )

    # ------------------------------------------------------------------
    # Derived
    # ------------------------------------------------------------------

    @property
    def is_terminal(self) -> bool:
        return is_run_terminal(self.status)

    @property
    def is_scheduled(self) -> bool:
        return self.trigger_kind == "schedule"

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    def with_status(
        self,
        target: RunStatus,
        *,
        now_iso: str,
        output_payload: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> "Run":
        """Transition to a new status, applying timestamps defensively."""
        assert_run_transition(self.status, target)

        started_at = self.started_at
        finished_at = self.finished_at

        if target == RunStatus.RUNNING and started_at is None:
            started_at = now_iso
        if is_run_terminal(target) and finished_at is None:
            finished_at = now_iso

        return replace(
            self,
            status=target,
            started_at=started_at,
            finished_at=finished_at,
            output_payload=output_payload
            if output_payload is not None
            else self.output_payload,
            error=error if error is not None else self.error,
            updated_at=now_iso,
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def new_run(
    *,
    automation_id: str,
    workflow_version: int,
    trigger_kind: str,
    idempotency_key: str,
    now_iso: str,
    project_id: str | None = None,
    trigger_event_id: str | None = None,
    scheduled_for: str | None = None,
    input_payload: dict[str, Any] | None = None,
) -> Run:
    """Create a Run in `PENDING` state with a fresh UUIDv7."""
    return Run(
        id=new_id(),
        automation_id=automation_id,
        workflow_version=workflow_version,
        status=RunStatus.PENDING,
        trigger_kind=trigger_kind,
        idempotency_key=idempotency_key,
        created_at=now_iso,
        updated_at=now_iso,
        project_id=project_id,
        trigger_event_id=trigger_event_id,
        scheduled_for=scheduled_for,
        input_payload=input_payload or {},
    )
