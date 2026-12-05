# backend/omweb/automation/adapters/persistence/repositories/approval_repo.py

"""SQLAlchemy implementation of ``ApprovalPort``.

Also implements ``record_decision`` -- the method the broker
calls to append a ``decisions`` audit row.

Design notes
------------

1. **``action_ref`` is folded into ``action_payload_json``.**

   The Phase 9 migration did not add a dedicated ``action_ref``
   column to ``approvals``. Rather than ship a second migration
   in the same phase, the repository stores ``action_ref`` under
   the reserved key ``_action_ref`` inside the payload JSON and
   extracts it back on read. Callers see a first-class
   ``action_ref`` field on the ``Approval`` DTO; the storage
   detail is transparent.

2. **``find_approved`` fetches a small window and filters in
   Python.**

   SQLite's JSON1 extension could do a single-query filter
   (``json_extract(action_payload_json, '$._action_ref') = ?``),
   but it is not enabled on every Python build. Fetching the
   last 10 approvals for the same ``(run_id, action_type)`` and
   filtering in Python is simpler, portable, and correct. The
   list is bounded by ``LIMIT 10`` so it never becomes a
   full-table scan.

3. **``decide_approval`` is guarded by ``status = 'pending'``.**

   A second call on the same approval raises
   ``ValidationError``. This is the plan's §41 guarantee that a
   human's decision cannot be silently overridden.

4. **``expire_stale`` is a single UPDATE.**

   Called by the broker on every ``authorize_action``. Cheap
   thanks to the ``(status, expires_at)`` index. The broker
   does not need a separate recovery worker.
"""

from __future__ import annotations

import json
import logging

from sqlalchemy import select, update

from omweb.automation.adapters.persistence.models.policy import (
    ApprovalModel,
    DecisionModel,
)
from omweb.automation.ports.approval import Approval
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.adapters.persistence.repositories.approval"
)


_ACTION_REF_JSON_KEY = "_action_ref"


class SqlApprovalRepository:
    """SQLAlchemy-backed ``ApprovalPort``."""

    def __init__(self, session) -> None:
        self._session = session

    # ------------------------------------------------------------------
    # Decisions (audit trail)
    # ------------------------------------------------------------------

    async def record_decision(
        self,
        *,
        decision_id: str,
        run_id: str,
        automation_id: str,
        action_type: str,
        action_ref: str | None,
        decision: str,
        reason_code: str,
        reason_detail: dict,
        policy_id: str | None,
        created_at: str,
    ) -> None:
        """Insert a ``decisions`` row."""
        self._session.add(
            DecisionModel(
                id=decision_id,
                run_id=run_id,
                automation_id=automation_id,
                action_type=action_type,
                action_ref=action_ref,
                decision=decision,
                reason_code=reason_code,
                reason_detail_json=json.dumps(
                    reason_detail or {},
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                policy_id=policy_id,
                created_at=created_at,
            )
        )
        await self._session.flush()

    # ------------------------------------------------------------------
    # Approvals
    # ------------------------------------------------------------------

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
        """Insert a pending approval row."""
        merged_payload = dict(payload or {})
        if action_ref is not None:
            merged_payload[_ACTION_REF_JSON_KEY] = action_ref

        approval_id = new_id()
        row = ApprovalModel(
            id=approval_id,
            decision_id=decision_id,
            run_id=run_id,
            automation_id=automation_id,
            action_type=action_type,
            action_payload_json=json.dumps(
                merged_payload,
                ensure_ascii=False,
                sort_keys=True,
            ),
            status="pending",
            requested_at=requested_at,
            expires_at=expires_at,
            decided_at=None,
            decided_by=None,
            reason=None,
        )
        self._session.add(row)
        await self._session.flush()
        return self._to_dto(row)

    async def decide_approval(
        self,
        approval_id: str,
        *,
        approved: bool,
        decided_by: str,
        reason: str | None,
        now_iso: str,
    ) -> Approval:
        """Transition a pending approval to approved or denied."""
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

        new_status = "approved" if approved else "denied"
        result = await self._session.execute(
            update(ApprovalModel)
            .where(
                ApprovalModel.id == approval_id,
                ApprovalModel.status == "pending",
            )
            .values(
                status=new_status,
                decided_at=now_iso,
                decided_by=decided_by.strip(),
                reason=reason,
            )
        )
        if result.rowcount == 0:
            raise ValidationError(
                f"Approval {approval_id!r} is not pending or not "
                "found. It may have been decided or expired.",
                extra={"approval_id": approval_id},
            )

        stmt = select(ApprovalModel).where(
            ApprovalModel.id == approval_id
        )
        row = (await self._session.execute(stmt)).scalar_one()
        return self._to_dto(row)

    async def find_approved(
        self,
        *,
        run_id: str,
        action_type: str,
        action_ref: str | None,
    ) -> Approval | None:
        """Return the most recent approved approval for this triple."""
        stmt = (
            select(ApprovalModel)
            .where(
                ApprovalModel.run_id == run_id,
                ApprovalModel.action_type == action_type,
                ApprovalModel.status == "approved",
            )
            .order_by(ApprovalModel.requested_at.desc())
            .limit(10)
        )
        rows = (
            (await self._session.execute(stmt)).scalars().all()
        )
        for row in rows:
            dto = self._to_dto(row)
            if dto.action_ref == action_ref:
                return dto
        return None

    async def expire_stale(
        self,
        *,
        now_iso: str,
    ) -> int:
        """Transition expired pending approvals to ``expired``."""
        result = await self._session.execute(
            update(ApprovalModel)
            .where(
                ApprovalModel.status == "pending",
                ApprovalModel.expires_at < now_iso,
            )
            .values(
                status="expired",
                decided_at=now_iso,
            )
        )
        return int(result.rowcount or 0)

    # ------------------------------------------------------------------
    # Reads (Phase 11.2)
    # ------------------------------------------------------------------

    async def get(
        self, approval_id: str
    ) -> Approval | None:
        """Return the approval by ID, or ``None`` if absent.

        Uses ``populate_existing=True`` per ADR-001 / HANDOFF §7.2
        so a read right after a ``decide_approval`` call sees the
        fresh ``status`` instead of the cached row.
        """
        if not approval_id:
            raise ValueError("approval_id must be non-empty.")

        stmt = (
            select(ApprovalModel)
            .where(ApprovalModel.id == approval_id)
            .execution_options(populate_existing=True)
        )
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return self._to_dto(row) if row else None

    async def list_approvals(
        self,
        *,
        status: str | None = None,
        run_id: str | None = None,
        automation_id: str | None = None,
        limit: int = 50,
    ) -> list[Approval]:
        """Return approvals matching the supplied filters."""
        effective_limit = min(int(limit), 200)
        stmt = (
            select(ApprovalModel)
            .order_by(ApprovalModel.requested_at.desc())
            .limit(effective_limit)
            .execution_options(populate_existing=True)
        )
        if status is not None:
            stmt = stmt.where(ApprovalModel.status == status)
        if run_id is not None:
            stmt = stmt.where(ApprovalModel.run_id == run_id)
        if automation_id is not None:
            stmt = stmt.where(
                ApprovalModel.automation_id == automation_id
            )
        rows = (
            (await self._session.execute(stmt)).scalars().all()
        )
        return [self._to_dto(r) for r in rows]

    # ------------------------------------------------------------------
    # Mapping
    # ------------------------------------------------------------------

    @staticmethod
    def _to_dto(row: ApprovalModel) -> Approval:
        try:
            payload = json.loads(row.action_payload_json)
        except Exception as exc:
            logger.warning(
                "approval.payload_parse_failed",
                extra={"approval_id": row.id, "error": str(exc)},
            )
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        action_ref = payload.pop(_ACTION_REF_JSON_KEY, None)
        if not isinstance(action_ref, str):
            action_ref = None
        return Approval(
            approval_id=row.id,
            decision_id=row.decision_id,
            run_id=row.run_id,
            automation_id=row.automation_id,
            action_type=row.action_type,
            action_ref=action_ref,
            payload=payload,
            status=row.status,
            requested_at=row.requested_at,
            expires_at=row.expires_at,
            decided_at=row.decided_at,
            decided_by=row.decided_by,
            reason=row.reason,
        )


__all__ = ["SqlApprovalRepository"]
