# backend/omweb/automation/domain/execution/state.py

"""State machine for Run and StepRun lifecycles.

Centralizes the transition tables so that:
  * every layer (application, adapters, API) enforces the same rules,
  * new states can be added without hunting for `if status == ...`
    scattered across the codebase,
  * tests can assert exhaustiveness (every enum member appears as a
    key in the transition map).

Rules (plan §3.3):
  * `Run` states: pending → running → succeeded | failed | cancelled,
    with two waiting states for approval and delay, and re-entry from
    waiting states back to running.
  * `StepRun` states: pending → running → succeeded | failed | skipped,
    with a `waiting` state for async external actions. `failed` may
    transition back to `running` under a retry policy.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from omweb.automation.domain.automation.status import (
    RunStatus,
    StepRunStatus,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Run transitions (plan §3.3)
# ---------------------------------------------------------------------------


ALLOWED_RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.PENDING: frozenset(
        {RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED}
    ),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.WAITING_APPROVAL,
            RunStatus.WAITING_DELAY,
            RunStatus.SUCCEEDED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {RunStatus.RUNNING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.WAITING_DELAY: frozenset(
        {RunStatus.RUNNING, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.SUCCEEDED: frozenset(),  # terminal
    RunStatus.FAILED: frozenset(),     # terminal
    RunStatus.CANCELLED: frozenset(),  # terminal
}


#: Run statuses from which no further transitions are allowed.
RUN_TERMINAL_STATES: frozenset[RunStatus] = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    }
)


# ---------------------------------------------------------------------------
# StepRun transitions (plan §3.3)
# ---------------------------------------------------------------------------


ALLOWED_STEP_TRANSITIONS: dict[StepRunStatus, frozenset[StepRunStatus]] = {
    StepRunStatus.PENDING: frozenset(
        {StepRunStatus.RUNNING, StepRunStatus.SKIPPED, StepRunStatus.FAILED}
    ),
    StepRunStatus.RUNNING: frozenset(
        {
            StepRunStatus.SUCCEEDED,
            StepRunStatus.FAILED,
            StepRunStatus.WAITING,
            StepRunStatus.SKIPPED,
        }
    ),
    StepRunStatus.WAITING: frozenset(
        {StepRunStatus.RUNNING, StepRunStatus.FAILED, StepRunStatus.SKIPPED}
    ),
    StepRunStatus.FAILED: frozenset(
        {StepRunStatus.RUNNING}  # retry path
    ),
    StepRunStatus.SUCCEEDED: frozenset(),  # terminal
    StepRunStatus.SKIPPED: frozenset(),    # terminal
}


#: StepRun statuses from which no further transitions are allowed.
STEP_TERMINAL_STATES: frozenset[StepRunStatus] = frozenset(
    {
        StepRunStatus.SUCCEEDED,
        StepRunStatus.SKIPPED,
    }
)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------


def assert_run_transition(
    current: RunStatus,
    target: RunStatus,
) -> None:
    """Raise `ValidationError` if the run transition is not allowed."""
    allowed = ALLOWED_RUN_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise ValidationError(
            f"Invalid run status transition: {current.value} -> {target.value}"
        )


def assert_step_transition(
    current: StepRunStatus,
    target: StepRunStatus,
) -> None:
    """Raise `ValidationError` if the step transition is not allowed."""
    allowed = ALLOWED_STEP_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise ValidationError(
            f"Invalid step status transition: {current.value} -> {target.value}"
        )


def is_run_terminal(status: RunStatus) -> bool:
    return status in RUN_TERMINAL_STATES


def is_step_terminal(status: StepRunStatus) -> bool:
    return status in STEP_TERMINAL_STATES
