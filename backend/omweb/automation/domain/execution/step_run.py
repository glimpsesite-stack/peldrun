# backend/omweb/automation/domain/execution/step_run.py

"""Pure domain entity for a StepRun.

One StepRun row exists per (Run, Step, Attempt). Durable execution
(plan §11.3) stores per-step state so that after a crash the engine
resumes from the last safe step without repeating succeeded work.

Attempts are explicit: a retried step produces multiple StepRun rows
(attempt=1, attempt=2, ...) so the full execution history is auditable
and the idempotency key for each attempt is stable.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from omweb.automation.domain.automation.status import StepRunStatus
from omweb.automation.domain.execution.state import (
    assert_step_transition,
    is_step_terminal,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Entity
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StepRun:
    """Immutable snapshot of a single step attempt.

    Attributes:
        id: UUIDv7 identifier.
        run_id: Owning run.
        step_id: Step identifier within the workflow version.
        attempt: 1-indexed attempt number (retries increment this).
        status: Current state.
        input_payload: The resolved inputs handed to the step.
        output_payload: The resolved output (set on success).
        error: Structured error (set on failure).
        started_at: ISO 8601 UTC.
        finished_at: ISO 8601 UTC.
        duration_ms: Wall-clock duration in milliseconds (post-hoc).
        token_usage: Optional token accounting for AI steps.
        idempotency_key: Stable per (run, step, attempt).
        context_references: Provenance refs used by this step.
    """

    id: str
    run_id: str
    step_id: str
    attempt: int
    status: StepRunStatus
    idempotency_key: str
    created_at: str
    updated_at: str
    input_payload: dict[str, Any] = field(default_factory=dict)
    output_payload: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: int | None = None
    token_usage: dict[str, Any] | None = None
    context_references: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("StepRun.id must be non-empty.")
        if not self.run_id:
            raise ValidationError("StepRun.run_id must be non-empty.")
        if not self.step_id:
            raise ValidationError("StepRun.step_id must be non-empty.")
        if self.attempt < 1:
            raise ValidationError("StepRun.attempt must be >= 1.")
        if not self.idempotency_key:
            raise ValidationError(
                "StepRun.idempotency_key must be non-empty."
            )

    # ------------------------------------------------------------------
    # Derived
    # ------------------------------------------------------------------

    @property
    def is_terminal(self) -> bool:
        return is_step_terminal(self.status)

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    def with_status(
        self,
        target: StepRunStatus,
        *,
        now_iso: str,
        output_payload: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        token_usage: dict[str, Any] | None = None,
        context_references: tuple[dict[str, Any], ...] | None = None,
    ) -> "StepRun":
        """Transition to a new status and apply terminal timestamps."""
        assert_step_transition(self.status, target)

        started_at = self.started_at
        finished_at = self.finished_at
        duration_ms = self.duration_ms

        if target == StepRunStatus.RUNNING and started_at is None:
            started_at = now_iso
        if is_step_terminal(target) and finished_at is None:
            finished_at = now_iso
            # Duration is computed here only when both endpoints are
            # known. If started_at was never set, we leave duration_ms
            # as None — the caller can decide to surface this.
            if started_at is not None:
                duration_ms = _duration_ms(started_at, finished_at)

        return replace(
            self,
            status=target,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            output_payload=output_payload
            if output_payload is not None
            else self.output_payload,
            error=error if error is not None else self.error,
            token_usage=token_usage
            if token_usage is not None
            else self.token_usage,
            context_references=context_references
            if context_references is not None
            else self.context_references,
            updated_at=now_iso,
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def new_step_run(
    *,
    run_id: str,
    step_id: str,
    attempt: int,
    idempotency_key: str,
    now_iso: str,
    input_payload: dict[str, Any] | None = None,
) -> StepRun:
    """Create a StepRun in `PENDING` state."""
    return StepRun(
        id=new_id(),
        run_id=run_id,
        step_id=step_id,
        attempt=attempt,
        status=StepRunStatus.PENDING,
        idempotency_key=idempotency_key,
        created_at=now_iso,
        updated_at=now_iso,
        input_payload=input_payload or {},
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _duration_ms(start_iso: str, end_iso: str) -> int | None:
    """Compute duration between two ISO 8601 UTC strings, in ms."""
    from datetime import datetime

    try:
        start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0, int((end - start).total_seconds() * 1000))
