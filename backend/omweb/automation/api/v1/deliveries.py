# backend/omweb/automation/api/v1/deliveries.py

"""HTTP endpoints for outbox reconciliation (Phase 12 close-out).

Two endpoints, auto-registered by ``api/v1/router.py`` under
``/api/automation/v1/deliveries``:

    GET    /                        list deliveries awaiting a verdict
    POST   /{item_id}/reconcile     record the verdict

Scope note: this API deliberately exposes ONLY the uncertain queue.
The full outbox is an internal implementation detail of the
delivery worker; the operator-facing question is always "which
sends are in limbo, and what should happen to them?". A generic
``GET /deliveries?status=...`` would invite the frontend to build
retry buttons that bypass the idempotency contract in
``application/delivery/enqueue.py``.

Why there is no "send now" endpoint: a ``pending`` item is already
owned by the worker. Forcing an immediate send would race the
worker's lease. The ``retry`` verdict is the supported way to make
an item leaseable again, and it sets ``available_at`` to now.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.delivery.reconcile import (
    ReconcileResolution,
    list_uncertain_deliveries,
    resolve_uncertain_delivery,
)
from omweb.automation.ports.delivery import OutboxItem
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import (
    AutomationError,
    ValidationError,
)


router = APIRouter(tags=["deliveries"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class DeliveryResponse(BaseModel):
    """Read-side view of one outbox row.

    ``payload`` is included because an operator must see what was
    going to be sent before deciding whether it already went out.
    Secrets are not a concern here: outbox payloads carry message
    text and recipient identifiers, never connection credentials
    (those live in ``connection_secrets`` and never enter a
    payload).
    """

    item_id: str
    run_id: str
    connection_id: str
    channel_kind: str
    status: str
    attempts: int
    max_attempts: int
    available_at: str
    lease_owner: str | None
    lease_expires_at: str | None
    idempotency_key: str
    external_message_id: str | None
    sent_at: str | None
    last_error: dict | None
    payload: dict
    created_at: str
    updated_at: str


class DeliveryListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[DeliveryResponse]
    count: int


class ReconcileRequest(BaseModel):
    """Body for ``POST /{item_id}/reconcile``."""

    model_config = ConfigDict(extra="forbid")

    resolution: Literal["sent", "retry", "dead"]
    actor: str = Field(..., min_length=1, max_length=200)
    #: Required for ``sent``: the channel's message id.
    receipt_id: str | None = Field(default=None, max_length=200)
    #: Required for ``dead``: why the delivery is abandoned.
    reason: str | None = Field(default=None, max_length=2000)
    #: ``retry`` only: give the item a fresh retry budget.
    reset_attempts: bool = True


class ReconcileResponse(BaseModel):
    """Body for ``POST /{item_id}/reconcile``."""

    item: DeliveryResponse
    resolution: str
    requeued: bool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _json_or_error(raw: str | None, fallback: dict | None) -> dict | None:
    """Decode a JSON text column, tolerating legacy malformed rows."""
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
    except Exception:
        return {"unparseable": raw[:500]}
    return parsed if isinstance(parsed, dict) else {"raw": parsed}


def _to_delivery_response(item: OutboxItem) -> DeliveryResponse:
    return DeliveryResponse(
        item_id=item.id,
        run_id=item.run_id,
        connection_id=item.connection_id,
        channel_kind=item.channel_kind,
        status=item.status,
        attempts=item.attempts,
        max_attempts=item.max_attempts,
        available_at=item.available_at,
        lease_owner=item.lease_owner,
        lease_expires_at=item.lease_expires_at,
        idempotency_key=item.idempotency_key,
        external_message_id=item.external_message_id,
        sent_at=item.sent_at,
        last_error=_json_or_error(item.last_error_json, None),
        payload=_json_or_error(item.payload_json, {}) or {},
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _http_from_error(exc: Exception) -> HTTPException:
    """Translate an ``AutomationError`` into an HTTP error."""
    if isinstance(exc, AutomationError):
        return HTTPException(
            status_code=exc.status_code,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={"error": "internal_error", "message": str(exc)},
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=DeliveryListResponse,
    summary="List uncertain deliveries",
)
async def list_uncertain_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DeliveryListResponse:
    """Return deliveries whose outcome could not be determined.

    These rows are terminal until a human decides; the outbox worker
    will never touch them again. Oldest first, so the longest-waiting
    customer is handled first.
    """
    async with db.session_factory() as sess:
        try:
            items = await list_uncertain_deliveries(
                delivery_port=SqlOutboxRepository(sess),
                limit=limit,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return DeliveryListResponse(
        items=[_to_delivery_response(i) for i in items],
        count=len(items),
    )


@router.post(
    "/{item_id}/reconcile",
    response_model=ReconcileResponse,
    summary="Resolve an uncertain delivery",
)
async def reconcile_endpoint(
    item_id: str,
    payload: ReconcileRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> ReconcileResponse:
    """Apply an operator verdict to one uncertain delivery.

    Errors:

      * 400 -- unknown resolution, empty actor, or a missing
        ``receipt_id`` (``sent``) / ``reason`` (``dead``).
      * 404 -- no such item.
      * 409 -- the item is not in a reconcilable state (a worker
        reclaimed it, or it was already resolved).
    """
    now_iso = to_iso(SystemClock().now())
    resolution: ReconcileResolution = payload.resolution

    async with db.session_factory() as sess:
        try:
            repo = SqlOutboxRepository(sess)
            result = await resolve_uncertain_delivery(
                item_id=item_id,
                resolution=resolution,
                actor=payload.actor,
                now_iso=now_iso,
                delivery_port=repo,
                receipt_id=payload.receipt_id,
                reason=payload.reason,
                available_at=now_iso
                if resolution == "retry"
                else None,
                reset_attempts=payload.reset_attempts,
            )
            await sess.commit()
        except HTTPException:
            raise
        except ValidationError as exc:
            raise _http_from_error(exc) from exc
        except Exception as exc:
            # ``OutboxNotFoundError`` -> 404 and
            # ``OutboxLeaseLostError`` -> 409 are mapped here
            # rather than in the repo, keeping the adapter free of
            # HTTP concerns.
            raise _http_from_outbox_error(exc) from exc

    return ReconcileResponse(
        item=_to_delivery_response(result.item),
        resolution=result.resolution,
        requeued=result.requeued,
    )


def _http_from_outbox_error(exc: Exception) -> HTTPException:
    """Map outbox-specific exceptions onto HTTP status codes."""
    from omweb.automation.ports.delivery import (
        OutboxDuplicateError,
        OutboxLeaseLostError,
        OutboxNotFoundError,
    )

    if isinstance(exc, OutboxNotFoundError):
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "not_found", "message": str(exc)},
        )
    if isinstance(exc, OutboxLeaseLostError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "error": "not_reconcilable",
                "message": str(exc),
            },
        )
    if isinstance(exc, OutboxDuplicateError):
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"error": "duplicate", "message": str(exc)},
        )
    return _http_from_error(exc)


__all__ = ["router"]
