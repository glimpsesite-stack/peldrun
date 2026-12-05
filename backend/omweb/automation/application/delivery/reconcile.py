# backend/omweb/automation/application/delivery/reconcile.py

"""Use case: reconcile deliveries whose outcome is unknown.

Plan v2.0 section 35 is explicit about the limit of the outbox:
"Exactly-once cannot be guaranteed for every external send. The
service may deliver the message and then lose the response." The
outbox models that honestly with the ``uncertain`` state, which is
terminal and never auto-retried. This module is the human path out
of that state.

Why the decision is human
-------------------------

Automatically retrying an ``uncertain`` item risks a duplicate
message to a real customer. Automatically marking it ``sent``
risks the opposite: a customer who never got an answer while the
case shows as handled. Neither guess is acceptable, so the plan
requires reconciliation "when available" -- i.e. an outbox item
becomes actionable only once an operator (or a future channel
receipt poller) can actually check the external system.

Three verdicts
--------------

``sent``   the message did arrive. Requires the channel message id
           so provenance is restored; the item moves to ``sent``.
``retry``  the message did not arrive. The item returns to
           ``pending`` with a fresh attempt budget so the worker
           retries it.
``dead``   the message will never be delivered (contact blocked the
           bot, address bounced). Requires a reason; the item stays
           terminal and the reason is written to the row so the
           audit trail explains the abandonment.

Every verdict is written to ``outbox.last_error_json`` under
``reconcile_*`` keys, preserving the worker's original error under
``previous_error``. Nothing is overwritten silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from omweb.automation.ports.delivery import DeliveryPort, OutboxItem
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.logging import get_logger


logger = get_logger(__name__)


#: Verdicts accepted by ``resolve_uncertain_delivery``.
ReconcileResolution = Literal["sent", "retry", "dead"]


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    """Outcome of ``resolve_uncertain_delivery``."""

    item: OutboxItem
    resolution: ReconcileResolution
    #: ``True`` when the item returned to ``pending`` and the
    #: outbox worker will pick it up on its next poll.
    requeued: bool


async def list_uncertain_deliveries(
    *,
    delivery_port: DeliveryPort,
    limit: int = 50,
) -> list[OutboxItem]:
    """Return deliveries awaiting an operator verdict, oldest first.

    Args:
        delivery_port: Bound ``DeliveryPort``.
        limit: Maximum rows to return (1..200).

    Raises:
        ValidationError: ``limit`` out of range.
    """
    if limit < 1 or limit > 200:
        raise ValidationError(
            "limit must be between 1 and 200.",
            extra={"limit": limit},
        )
    return await delivery_port.find_uncertain(limit=limit)


async def resolve_uncertain_delivery(
    *,
    item_id: str,
    resolution: ReconcileResolution,
    actor: str,
    now_iso: str,
    delivery_port: DeliveryPort,
    receipt_id: str | None = None,
    reason: str | None = None,
    available_at: str | None = None,
    reset_attempts: bool = True,
) -> ReconcileResult:
    """Record an operator's verdict on one uncertain delivery.

    Args:
        item_id: The outbox row to resolve.
        resolution: ``"sent"`` | ``"retry"`` | ``"dead"``.
        actor: Who made the call. Required -- an unexplained
            manual override of the delivery state machine is an
            audit gap (same rule as ``escalate_case``).
        now_iso: ISO 8601 UTC timestamp.
        delivery_port: Bound ``DeliveryPort``.
        receipt_id: Channel message id (required for ``sent``).
        reason: Operator note. Required for ``dead``; strongly
            recommended otherwise.
        available_at: When a ``retry`` becomes leaseable.
        reset_attempts: Give a retried item a fresh retry budget.

    Returns:
        ``ReconcileResult`` with the reloaded row.

    Raises:
        ValidationError: unknown resolution, empty actor, or a
            missing ``receipt_id`` / ``reason``.
        NotFoundError: no such item.
        ConcurrencyError / OutboxLeaseLostError: the item moved out
            of a reconcilable state.
    """
    if not actor or not actor.strip():
        raise ValidationError(
            "actor must be non-empty."
        )

    # The verdict is validated HERE, before the reason is composed.
    # ``_compose_reason`` always returns a non-empty string (it
    # prefixes the actor), so a repository-side "dead requires a
    # reason" check can never fire once the composed reason is what
    # gets stored -- the operator's note would be lost behind the
    # audit prefix and an unexplained abandonment would be accepted.
    if resolution not in ("sent", "retry", "dead"):
        raise ValidationError(
            f"Unknown resolution {resolution!r}.",
            extra={
                "resolution": resolution,
                "valid": ["dead", "retry", "sent"],
            },
        )
    if resolution == "sent" and not (
        receipt_id and receipt_id.strip()
    ):
        raise ValidationError(
            "resolution 'sent' requires a non-empty receipt_id.",
            extra={"item_id": item_id},
        )
    if resolution == "dead" and not (reason and reason.strip()):
        raise ValidationError(
            "resolution 'dead' requires a non-empty reason.",
            extra={"item_id": item_id},
        )

    # The actor is folded into the stored reason so the row itself
    # carries who decided -- the outbox has no separate decided_by
    # column, and adding one would be a schema change for a field
    # that the JSON audit blob already carries.
    composed_reason = _compose_reason(actor=actor, reason=reason)

    item = await delivery_port.resolve_uncertain(
        item_id=item_id,
        resolution=resolution,
        now_iso=now_iso,
        receipt_id=receipt_id,
        reason=composed_reason,
        available_at=available_at,
        reset_attempts=reset_attempts,
    )

    logger.info(
        "delivery.reconciled",
        extra={
            "item_id": item.id,
            "run_id": item.run_id,
            "resolution": resolution,
            "actor": actor.strip(),
            "new_status": item.status,
        },
    )

    return ReconcileResult(
        item=item,
        resolution=resolution,
        requeued=item.status == "pending",
    )


def _compose_reason(*, actor: str, reason: str | None) -> str:
    """Format the audit string written to ``last_error_json``."""
    note = (reason or "").strip()
    if not note:
        return f"reconciled by {actor.strip()}"
    return f"reconciled by {actor.strip()}: {note}"


__all__ = [
    "ReconcileResolution",
    "ReconcileResult",
    "list_uncertain_deliveries",
    "resolve_uncertain_delivery",
]
