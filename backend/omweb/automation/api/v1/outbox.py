# backend/omweb/automation/api/v1/outbox.py

"""HTTP endpoints for the full outbox view (operational monitoring).

Complementary to ``/deliveries`` (which exposes ONLY ``uncertain``
items for reconciliation). This endpoint exposes the complete
outbox history with filters — the Frontend uses it to show "what
happened to every message that was queued".

Auto-registered by ``api/v1/router.py`` under
``/api/automation/v1/outbox``.

Security: payloads contain message text and recipient identifiers,
never credentials (those live in ``connection_secrets``). Safe to
expose to operators.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import and_, desc, func, select

from omweb.automation.adapters.persistence.models.delivery import (
    OutboxModel,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.shared.db.session import DatabaseConfig


router = APIRouter()


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class OutboxEntryResponse(BaseModel):
    id: str
    run_id: str | None
    case_id: str | None = None
    connection_id: str
    channel_kind: str
    status: str
    attempts: int
    max_attempts: int
    idempotency_key: str
    external_message_id: str | None
    sent_at: str | None
    last_error: dict | None
    payload: dict
    created_at: str
    updated_at: str


class OutboxListResponse(BaseModel):
    items: list[OutboxEntryResponse]
    count: int
    total: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _json_or_default(raw: str | None, default):
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
    except Exception:
        return {"unparseable": raw[:300]}
    return parsed if isinstance(parsed, dict) else {"raw": parsed}


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=OutboxListResponse,
    summary="List all outbox entries with filters",
)
async def list_outbox_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    status_filter: Annotated[
        Literal["all", "pending", "sending", "sent", "dead", "uncertain"],
        Query(alias="status"),
    ] = "all",
    run_id: str | None = Query(default=None),
    channel_kind: str | None = Query(default=None),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> OutboxListResponse:
    """Return outbox entries ordered newest-first.

    Filters:
      * ``status``       — ``all`` (default), ``pending``, ``sending``,
                            ``sent``, ``dead``, ``uncertain``
      * ``run_id``       — restrict to a single workflow run
      * ``channel_kind`` — ``telegram`` or ``email``
      * ``limit``        — 1..200 (default 50)

    The response distinguishes ``count`` (rows returned in this page)
    from ``total`` (rows matching the filters before ``limit``), so
    the UI can paginate without a second query.
    """
    async with db.session_factory() as sess:
        conditions: list = []
        if status_filter != "all":
            conditions.append(OutboxModel.status == status_filter)
        if run_id:
            conditions.append(OutboxModel.run_id == run_id)
        if channel_kind:
            conditions.append(OutboxModel.channel_kind == channel_kind)

        # Total matching rows (before pagination).
        count_stmt = select(func.count()).select_from(OutboxModel)
        if conditions:
            count_stmt = count_stmt.where(and_(*conditions))
        total = (await sess.execute(count_stmt)).scalar() or 0

        # Paginated rows (newest first).
        stmt = (
            select(OutboxModel)
            .order_by(desc(OutboxModel.created_at))
            .limit(limit)
        )
        if conditions:
            stmt = stmt.where(and_(*conditions))
        rows = (await sess.execute(stmt)).scalars().all()

    items = [
        OutboxEntryResponse(
            id=row.id,
            run_id=row.run_id,
            case_id=getattr(row, "case_id", None),
            connection_id=row.connection_id,
            channel_kind=row.channel_kind,
            status=row.status,
            attempts=row.attempts,
            max_attempts=row.max_attempts,
            idempotency_key=row.idempotency_key,
            external_message_id=row.external_message_id,
            sent_at=row.sent_at,
            last_error=_json_or_default(row.last_error_json, None),
            payload=_json_or_default(row.payload_json, {}) or {},
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in rows
    ]

    return OutboxListResponse(
        items=items,
        count=len(items),
        total=total,
    )


__all__ = ["router"]
