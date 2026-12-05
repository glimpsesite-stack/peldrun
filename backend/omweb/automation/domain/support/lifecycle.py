# backend/omweb/automation/domain/support/lifecycle.py

"""Case lifecycle state machine.

Centralizes the allowed transitions for `CaseStatus` so every layer
enforces the same rules (plan §10.3). The state machine models a
support case that may bounce between "waiting_*" states before reaching
a terminal "resolved" or "closed" state.

Design notes:
  * `WAITING_*` states are not terminal — the case resumes when the
    awaited party replies or the approval is decided.
  * `RESOLVED` and `CLOSED` are terminal; no transition out of them.
  * Invalid transitions raise `ValidationError` — they are treated as
    bugs, not as user errors.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from omweb.automation.domain.automation.status import CaseStatus
from omweb.automation.shared.errors import ValidationError


ALLOWED_CASE_TRANSITIONS: dict[CaseStatus, frozenset[CaseStatus]] = {
    CaseStatus.OPEN: frozenset(
        {
            CaseStatus.WAITING_CUSTOMER,
            CaseStatus.WAITING_HUMAN,
            CaseStatus.WAITING_APPROVAL,
            CaseStatus.RESOLVED,
            CaseStatus.CLOSED,
        }
    ),
    CaseStatus.WAITING_CUSTOMER: frozenset(
        {
            CaseStatus.OPEN,
            CaseStatus.WAITING_HUMAN,
            CaseStatus.WAITING_APPROVAL,
            CaseStatus.RESOLVED,
            CaseStatus.CLOSED,
        }
    ),
    CaseStatus.WAITING_HUMAN: frozenset(
        {
            CaseStatus.OPEN,
            CaseStatus.WAITING_CUSTOMER,
            CaseStatus.WAITING_APPROVAL,
            CaseStatus.RESOLVED,
            CaseStatus.CLOSED,
        }
    ),
    CaseStatus.WAITING_APPROVAL: frozenset(
        {
            CaseStatus.OPEN,
            CaseStatus.WAITING_CUSTOMER,
            CaseStatus.WAITING_HUMAN,
            CaseStatus.RESOLVED,
            CaseStatus.CLOSED,
        }
    ),
    CaseStatus.RESOLVED: frozenset({CaseStatus.CLOSED}),
    CaseStatus.CLOSED: frozenset(),  # terminal
}


CASE_TERMINAL_STATES: frozenset[CaseStatus] = frozenset(
    {CaseStatus.CLOSED}
)


def can_transition(
    current: CaseStatus,
    target: CaseStatus,
) -> bool:
    """Return True when the state machine allows `current -> target`.

    Single source of truth for callers that need a boolean verdict
    without catching exceptions (e.g. use cases deciding whether to
    apply a best-effort status update). Callers that MUST fail on
    an invalid transition should call ``assert_case_transition``
    instead.
    """
    return target in ALLOWED_CASE_TRANSITIONS.get(
        current, frozenset()
    )


def assert_case_transition(
    current: CaseStatus,
    target: CaseStatus,
) -> None:
    """Raise `ValidationError` if the case transition is not allowed."""
    if not can_transition(current, target):
        raise ValidationError(
            f"Invalid case status transition: "
            f"{current.value} -> {target.value}"
        )


def is_case_terminal(status: CaseStatus) -> bool:
    return status in CASE_TERMINAL_STATES
