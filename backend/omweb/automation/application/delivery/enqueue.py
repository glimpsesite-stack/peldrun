# backend/omweb/automation/application/delivery/enqueue.py

"""Use case: enqueue a delivery into the outbox.

Idempotent by construction: given the same ``idempotency_key``,
the function returns the same ``OutboxItem`` regardless of how
many times it is called. The underlying repository enforces
uniqueness on the key column; this use case additionally checks
for an existing item first so the caller never sees the race
between a ``SELECT`` and an ``INSERT``.

This is the ONLY write path into the outbox. Callers must not
touch ``DeliveryPort.add`` directly -- the use case encapsulates
the idempotency contract so it cannot be forgotten at a call
site.

Design invariants:

1. **Caller owns the ``idempotency_key``.** The use case does
   NOT derive a key from payload contents -- the caller knows
   which business event triggered the enqueue and is the only
   party that can compute a stable, collision-resistant key.
   Convention: ``f"{run_id}:{step_id}:{attempt}"`` for step
   deliveries, ``f"{run_id}:{action_id}"`` for action
   deliveries.

2. **``available_at`` defaults to ``now_iso``.** The caller may
   defer an item by passing a future timestamp; the worker's
   claim query only sees items whose ``available_at`` is in the
   past.

3. **Payload is serialized with ``sort_keys=True``.** Same
   canonical-JSON convention as the rest of the project -- a
   future caller diffing two outbox rows sees byte-identical
   output for semantically-equal payloads.
"""

from __future__ import annotations

import json
from typing import Any

from omweb.automation.ports.delivery import (
    DeliveryPort,
    OutboxDuplicateError,
    OutboxItem,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


async def enqueue_delivery(
    *,
    run_id: str | None = None,
    case_id: str | None = None,
    connection_id: str,
    channel_kind: str,
    payload: dict[str, Any],
    idempotency_key: str,
    delivery_port: DeliveryPort,
    now_iso: str,
    max_attempts: int = 3,
    available_at: str | None = None,
) -> OutboxItem:
    """Enqueue one outbox item, returning the persisted item.

    Idempotent: if ``idempotency_key`` already exists, the
    existing item is returned and no new row is created.

    Ownership (Phase 13): exactly ONE of ``run_id`` / ``case_id``
    must be supplied.

      * ``run_id`` -- the delivery belongs to a workflow run (an
        ACTION step, an AI step's outbound message).
      * ``case_id`` -- the delivery is a manual operator reply on a
        support case, which has no run behind it.

    Both at once is rejected because it makes provenance ambiguous;
    neither is rejected because an outbox row with no owner cannot
    be traced, retried, or cascaded on delete.

    Raises:
        ValidationError: on empty required fields, both/neither
            owner supplied, or invalid ``max_attempts``.
    """
    # ---- Structural validation --------------------------------
    has_run = bool(run_id and run_id.strip())
    has_case = bool(case_id and case_id.strip())
    if has_run == has_case:
        raise ValidationError(
            "Supply exactly one of run_id or case_id.",
            extra={
                "run_id": run_id,
                "case_id": case_id,
            },
        )
    if not connection_id or not connection_id.strip():
        raise ValidationError(
            "connection_id must be non-empty."
        )
    if not channel_kind or not channel_kind.strip():
        raise ValidationError(
            "channel_kind must be non-empty."
        )
    if not idempotency_key or not idempotency_key.strip():
        raise ValidationError(
            "idempotency_key must be non-empty."
        )
    if not isinstance(payload, dict):
        raise ValidationError(
            "payload must be a dict.",
            extra={"type": type(payload).__name__},
        )
    if max_attempts <= 0:
        raise ValidationError(
            "max_attempts must be positive.",
            extra={"max_attempts": max_attempts},
        )

    # ---- Idempotency check -----------------------------------
    existing = await delivery_port.find_by_idempotency_key(
        idempotency_key
    )
    if existing is not None:
        return existing

    # ---- Build item ------------------------------------------
    item = OutboxItem(
        id=new_id(),
        run_id=run_id.strip() if has_run else None,
        connection_id=connection_id,
        channel_kind=channel_kind,
        payload_json=json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
        idempotency_key=idempotency_key,
        status="pending",
        available_at=available_at or now_iso,
        attempts=0,
        max_attempts=max_attempts,
        created_at=now_iso,
        updated_at=now_iso,
        case_id=case_id.strip() if has_case else None,
    )

    # ---- Insert (race-safe) ----------------------------------
    try:
        await delivery_port.add(item)
    except OutboxDuplicateError:
        existing = await delivery_port.find_by_idempotency_key(
            idempotency_key
        )
        if existing is None:
            # The duplicate error fired but the SELECT after it
            # did not find the row. This can happen if another
            # transaction rolled back between the two operations.
            # Re-raise -- the caller sees an error rather than a
            # silent no-op.
            raise
        return existing

    return item


__all__ = ["enqueue_delivery"]
