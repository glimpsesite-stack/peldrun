# backend/omweb/automation/domain/automation/status.py

"""Status enums for the automation domain.

Every state machine in the domain is defined by exactly one enum here.
Enums are the single source of truth for legal values; transitions
between them are validated in dedicated transition tables (see
`domain/execution/state.py` for run/step transitions, and the
`ALLOWED_*` maps below for others).

Rules (plan §3.3):
  * All enums inherit from `str` so they serialize directly to JSON
    without a custom encoder.
  * Values are lowercase snake_case to match the DB columns and API
    contract.
  * Never add a new member without updating the corresponding
    transition map — the test suite enforces this via exhaustiveness
    checks in `tests/unit/test_state_machines.py`.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from enum import StrEnum


# ---------------------------------------------------------------------------
# Automation lifecycle
# ---------------------------------------------------------------------------


class AutomationStatus(StrEnum):
    """Lifecycle state of an Automation definition.

    Transitions:
        enabled <-> paused  (pause / resume)
        enabled -> disabled (disable; terminal)
        disabled -> enabled (re-enable is allowed by design — see below)
    """

    ENABLED = "enabled"
    PAUSED = "paused"
    DISABLED = "disabled"


ALLOWED_AUTOMATION_TRANSITIONS: dict[AutomationStatus, frozenset[AutomationStatus]] = {
    AutomationStatus.ENABLED: frozenset(
        {AutomationStatus.PAUSED, AutomationStatus.DISABLED}
    ),
    AutomationStatus.PAUSED: frozenset(
        {AutomationStatus.ENABLED, AutomationStatus.DISABLED}
    ),
    AutomationStatus.DISABLED: frozenset({AutomationStatus.ENABLED}),
}


# ---------------------------------------------------------------------------
# Scope
# ---------------------------------------------------------------------------


class ScopeType(StrEnum):
    """Whether the entity belongs to a project or is global."""

    GLOBAL = "global"
    PROJECT = "project"


# ---------------------------------------------------------------------------
# Run lifecycle (see plan §3.3)
# ---------------------------------------------------------------------------


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_DELAY = "waiting_delay"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


# ---------------------------------------------------------------------------
# StepRun lifecycle
# ---------------------------------------------------------------------------


class StepRunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


# ---------------------------------------------------------------------------
# Outbox / delivery
# ---------------------------------------------------------------------------


class OutboxStatus(StrEnum):
    """Delivery state machine for external actions (plan §11.7).

    `uncertain` is NOT retried automatically — it must be reconciled
    explicitly (see `application/delivery/reconcile.py`).
    """

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    UNCERTAIN = "uncertain"
    DEAD = "dead"


# ---------------------------------------------------------------------------
# Case (support app)
# ---------------------------------------------------------------------------


class CaseStatus(StrEnum):
    OPEN = "open"
    WAITING_CUSTOMER = "waiting_customer"
    WAITING_HUMAN = "waiting_human"
    WAITING_APPROVAL = "waiting_approval"
    RESOLVED = "resolved"
    CLOSED = "closed"


# ---------------------------------------------------------------------------
# Message direction (case_messages)
# ---------------------------------------------------------------------------


class MessageDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"
    DRAFT = "draft"
    INTERNAL_NOTE = "internal_note"
    SYSTEM_EVENT = "system_event"


# ---------------------------------------------------------------------------
# Connection status
# ---------------------------------------------------------------------------


class ConnectionStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"
    ERROR = "error"


# ---------------------------------------------------------------------------
# Generic policy decision
# ---------------------------------------------------------------------------


class DecisionOutcome(StrEnum):
    """Result of a Policy Broker evaluation (plan §12.1)."""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"
