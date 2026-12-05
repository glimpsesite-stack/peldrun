# backend/omweb/automation/application/approvals/list.py

"""Use case: list approvals with optional filters."""

from __future__ import annotations

from omweb.automation.ports.approval import Approval, ApprovalPort


async def list_approvals(
    *,
    approval_port: ApprovalPort,
    status: str | None = None,
    run_id: str | None = None,
    automation_id: str | None = None,
    limit: int = 50,
) -> list[Approval]:
    """Return approvals matching the supplied filters.

    Read-only. Ordering is ``requested_at DESC`` (newest first);
    ``limit`` is capped at 200 by the port implementation to
    prevent accidental full-table scans.

    Filters:

        status: One of ``pending``, ``approved``, ``denied``,
            ``expired``. ``None`` returns all statuses.

        run_id: Restrict to approvals for one run. Use this from
            the run-detail UI to show "this run's approval
            history".

        automation_id: Restrict to approvals for one automation.
            Use this from the automation-detail UI to show
            "pending approvals for this automation".

    Status naming note: the DB stores ``denied`` for denied
    approvals (see ``approval_repo.decide_approval`` -- it uses
    ``"denied"`` not ``"rejected"``). The ``ApprovalStatus``
    enum in ``domain/automation/status.py`` declares
    ``REJECTED = "rejected"``, which is NOT what the repo
    writes. Phase 12 will reconcile the two; callers should use
    ``denied`` today.
    """
    return await approval_port.list_approvals(
        status=status,
        run_id=run_id,
        automation_id=automation_id,
        limit=limit,
    )


__all__ = ["list_approvals"]
