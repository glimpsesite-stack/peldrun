# backend/omweb/automation/application/approvals/get.py

"""Use case: fetch one approval by ID."""

from __future__ import annotations

from omweb.automation.ports.approval import Approval, ApprovalPort
from omweb.automation.shared.errors import NotFoundError


async def get_approval(
    *,
    approval_port: ApprovalPort,
    approval_id: str,
) -> Approval:
    """Return the approval by ID or raise ``NotFoundError``.

    Uses ``NotFoundError`` (not ``ValidationError``) so the
    endpoint layer can return a 404 without string matching on
    the exception message. The error's ``status_code`` attribute
    is what drives the HTTP mapping in the router.

    Raises:
        NotFoundError: when ``approval_id`` is empty or the
            approval does not exist. Both cases look the same
            to a GET endpoint ("nothing to return"), matching
            REST convention.
    """
    if not approval_id or not approval_id.strip():
        raise NotFoundError(
            "approval_id must be non-empty.",
            extra={"approval_id": approval_id},
        )
    result = await approval_port.get(approval_id.strip())
    if result is None:
        raise NotFoundError(
            f"Approval {approval_id} not found.",
            extra={"approval_id": approval_id},
        )
    return result


__all__ = ["get_approval"]
