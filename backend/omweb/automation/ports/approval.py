# backend/omweb/automation/ports/approval.py

"""Port for the Approvals subsystem.

The approvals subsystem manages human-in-the-loop requests:
the broker creates a pending approval when a policy demands it,
and a user later decides it (approve / deny). The port exposes
the primitive operations the API layer (Phase 15) and the
broker itself (Phase 9) need.

Design notes
------------

1. **Approvals are immutable once decided.**

   ``decide_approval`` transitions ``pending -> approved |
   denied``. A second call on the same approval raises
   ``ValidationError``. This is the plan's §41 guarantee that a
   human's decision cannot be silently overridden.

2. **Expiry is a state, not a delete.**

   An expired approval stays in the DB with
   ``status="expired"``. The broker's
   re-authorization check treats expired approvals as "no
   approval present" (i.e., re-requests). This preserves the
   audit trail even after expiry.

3. **Reads by (run_id, action_type, action_ref) drive
   re-authorization.**

   ``find_approved`` looks for a previously approved row for
   the same triple. The broker calls this on each
   ``authorize_action`` before creating a new approval. This
   makes retries idempotent: an APPROVED action approved once
   remains allowed across attempts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Approval:
    """A persisted approval request."""

    approval_id: str
    decision_id: str
    run_id: str
    automation_id: str
    action_type: str
    action_ref: str | None
    payload: dict
    status: str
    requested_at: str
    expires_at: str
    decided_at: str | None
    decided_by: str | None
    reason: str | None


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class ApprovalPort(Protocol):
    """Approval request lifecycle."""

    async def create_pending(
        self,
        *,
        decision_id: str,
        run_id: str,
        automation_id: str,
        action_type: str,
        action_ref: str | None,
        payload: dict,
        requested_at: str,
        expires_at: str,
    ) -> Approval:
        """Insert a pending approval row and return it.

        Caller (the broker) has already decided that approval is
        required; this method does not re-check policies.
        """
        ...

    async def decide_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str,
        reason: str | None,
        now_iso: str,
    ) -> Approval:
        """Transition a pending approval to approved or denied.

        Raises:
            ValidationError: if the approval is not in
                ``pending`` state (already decided or expired).
        """
        ...

    async def find_approved(
        self,
        *,
        run_id: str,
        action_type: str,
        action_ref: str | None,
    ) -> Approval | None:
        """Return the most recent approved approval for this
        (run, action_type, action_ref), or ``None``.

        Used by the broker for re-authorization.
        """
        ...

    async def expire_stale(
        self,
        *,
        now_iso: str,
    ) -> int:
        """Transition expired pending approvals to ``expired``.

        Returns the number of rows transitioned. Called by the
        broker on every ``authorize_action`` (cheap; indexed on
        ``status, expires_at``).
        """
        ...


__all__ = ["Approval", "ApprovalPort"]
