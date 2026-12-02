# backend/omweb/automation/ports/policy.py

"""Port for the Policy Broker.

The broker's job: given a request to perform an action, return
one of three decisions -- ``allow``, ``deny``, or
``require_approval`` -- with a stable reason code. Every call
appends an audit row to ``decisions`` regardless of the outcome.

Design notes
------------

1. **Decision is a DTO, not an enum alone.**

   ``allow`` / ``deny`` / ``require_approval`` are the three
   outcomes, but the caller needs to know WHY and, for
   require_approval, WHERE the approval is queued. The DTO
   carries:

     * ``decision`` -- one of the three values
     * ``reason_code`` -- stable string (``policy_matched``,
                          ``no_policy``, ``budget_exceeded``,
                          ``approval_pending``, ...)
     * ``reason_detail`` -- free-form dict with the specifics
     * ``decision_id`` -- the persisted ``decisions`` row
     * ``approval_id`` -- non-None only for require_approval

2. **The port does NOT execute the action.**

   ``authorize_action`` records the decision and, when approval
   is required, creates the pending approval row. Executing the
   action (calling a Connector, sending an email, etc.) is the
   caller's responsibility -- and happens in Phase 10, once
   Connectors exist. This keeps Phase 9 self-contained: the
   broker can be tested without a single external service.

3. **Re-authorization is idempotent on an approved action.**

   When the caller re-checks a previously-approved action
   (e.g., after a crash mid-execution), the broker returns
   ``allow`` with ``reason_code="approval_granted"`` without
   creating a new approval. This is what makes the executor's
   retry policy safe: an approval is consumed at most once.

4. **No external data influences the decision.**

   The broker reads: the policies table, the automation's
   permissions, the budget reservations, and (for
   re-authorization) the approvals table. It never reads
   user-provided content, model output, or email bodies. This
   is the plan's §41 rule enforced at the port boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionRequest:
    """One request to perform an action.

    Attributes:
        run_id: The run this action belongs to.
        automation_id: The automation that owns the run.
        project_id: Optional project id; used when the automation
            is project-scoped and a project-scoped policy applies.
        action_type: Stable action identifier (``"send_email"``,
            ``"create_task"``, ``"call_webhook"``, ...).
        action_ref: Optional opaque reference (the target of the
            action -- an email address, a task id, ...). Recorded
            in the audit row, never interpreted by the broker.
        payload: The action's input payload. Recorded in the
            approval request, never interpreted by the broker.
    """

    run_id: str
    automation_id: str
    project_id: str | None
    action_type: str
    action_ref: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Decision:
    """Outcome of ``authorize_action``.

    Attributes:
        decision: ``"allow"`` | ``"deny"`` |
            ``"require_approval"``.
        reason_code: Stable string for metric labels and UI
            filters. See the module docstring.
        reason_detail: Free-form dict with the specifics (policy
            id, budget numbers, approval id, ...).
        decision_id: The persisted ``decisions`` row id.
        approval_id: Non-None only when ``decision ==
            "require_approval"``.
    """

    decision: str
    reason_code: str
    reason_detail: dict[str, Any] = field(default_factory=dict)
    decision_id: str = ""
    approval_id: str | None = None

    @property
    def is_allow(self) -> bool:
        return self.decision == "allow"

    @property
    def is_deny(self) -> bool:
        return self.decision == "deny"

    @property
    def requires_approval(self) -> bool:
        return self.decision == "require_approval"


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class PolicyBrokerPort(Protocol):
    """Decision gatekeeper for external and internal actions."""

    async def authorize_action(
        self,
        request: ActionRequest,
        *,
        now_iso: str,
        approval_ttl_seconds: int = 3600,
    ) -> Decision:
        """Evaluate the request and return a Decision.

        Never raises for expected denial paths -- ``deny`` and
        ``require_approval`` are normal outcomes, not exceptions.
        Raises only for programmer errors (empty action_type) or
        infrastructure failures (DB unavailable).

        A ``decisions`` row is always written, regardless of the
        outcome. That row is the audit trail; downstream metrics
        count it.

        When the outcome is ``require_approval``, an
        ``approvals`` row is created with
        ``expires_at = now + approval_ttl_seconds``. A previous
        approved approval for the same (run, action_type,
        action_ref) is returned as ``allow`` with
        ``reason_code="approval_granted"`` and NO new approval
        row.
        """
        ...


__all__ = ["ActionRequest", "Decision", "PolicyBrokerPort"]
