# backend/omweb/automation/application/approvals/decide.py

"""Use case: decide a pending approval.

Thin wrapper around ``ApprovalPort.decide_approval``. Exists as
a named use case so the API layer (Phase 15) depends on
``application.approvals.decide`` rather than reaching directly
into the repository -- keeps the hexagonal boundary intact.

Design notes
------------

1. **Idempotency is not guaranteed.**

   A second decision on the same approval raises
   ``ValidationError`` (from the repository). That is
   deliberate: the plan (§41) requires that a human's decision
   cannot be silently overridden, and a double-decide is
   almost always a UI race or a rogue caller. Surfacing it
   loudly is the correct contract.

2. **No broker interaction.**

   Deciding an approval does NOT re-run policy evaluation. The
   broker re-checks on the next ``authorize_action`` call --
   that is where the approval is consumed. This use case is
   purely the state transition.
"""

from __future__ import annotations

from omweb.automation.ports.approval import Approval, ApprovalPort
from omweb.automation.shared.errors import ValidationError


async def decide_approval(
    *,
    approval_port: ApprovalPort,
    approval_id: str,
    approved: bool,
    decided_by: str,
    reason: str | None,
    now_iso: str,
) -> Approval:
    """Approve or deny a pending approval.

    Raises ``ValidationError`` for empty identifiers or when the
    approval is not in ``pending`` state.
    """
    if not approval_id or not approval_id.strip():
        raise ValidationError(
            "decide_approval requires a non-empty approval_id.",
            extra={"approval_id": approval_id},
        )
    if not decided_by or not decided_by.strip():
        raise ValidationError(
            "decide_approval requires a non-empty decided_by.",
            extra={"decided_by": decided_by},
        )
    if reason is not None and not isinstance(reason, str):
        raise ValidationError(
            "reason must be a string or None.",
            extra={"reason_type": type(reason).__name__},
        )

    return await approval_port.decide_approval(
        approval_id.strip(),
        approved=approved,
        decided_by=decided_by.strip(),
        reason=reason,
        now_iso=now_iso,
    )


__all__ = ["decide_approval"]
