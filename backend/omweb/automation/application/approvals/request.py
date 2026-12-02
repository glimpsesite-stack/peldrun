# backend/omweb/automation/application/approvals/request.py

"""Use case: request an approval explicitly.

The Policy Broker creates approvals automatically when its
decision is ``require_approval`` -- this use case is for the
Phase 15 API surface, where a human pre-authorizes an action
before the run reaches it (e.g., "I know step X will send an
email; approve it now so it doesn't stall").

Design notes
------------

1. **No policy evaluation.**

   This use case does NOT check whether the action would require
   approval under current policies. It creates the approval
   unconditionally. That is the correct contract for "I am
   proactively approving this action": the caller has already
   decided. The broker will still re-check on the actual run
   (policy evaluation is authoritative; the approval just
   short-circuits the ``require_approval`` branch).

2. **``expires_at`` is computed, not passed in.**

   Caller supplies ``ttl_seconds``; the use case computes
   ``expires_at = now + ttl_seconds``. This keeps the arithmetic
   in one place (matching ``broker._add_seconds``) so clock
   drift between the two paths is impossible.

3. **``decision_id`` can be a synthetic marker.**

   An approval created without a preceding broker decision has
   no real ``decisions`` row to reference. The migration's FK
   requires one, so callers must supply a valid ``decision_id``
   -- typically a broker-recorded decision from a previous run
   of the same automation, or an explicit placeholder created
   via ``record_decision``. Phase 15's API endpoint will handle
   this by either (a) requiring the caller to name the decision
   they're approving, or (b) recording a synthetic decision
   with ``reason_code="manual_preapproval"``. This use case
   stays neutral: it takes the decision_id as given.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from omweb.automation.ports.approval import Approval, ApprovalPort
from omweb.automation.shared.errors import ValidationError


def _add_seconds(iso: str, seconds: int) -> str:
    """Return ``iso + seconds`` as a canonical UTC ISO string."""
    base = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    try:
        dt = datetime.fromisoformat(base)
    except ValueError as exc:
        raise ValidationError(
            f"Invalid ISO 8601 timestamp: {iso!r}",
            extra={"iso": iso},
        ) from exc
    return (
        (dt + timedelta(seconds=int(seconds)))
        .astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


async def request_approval(
    *,
    approval_port: ApprovalPort,
    decision_id: str,
    run_id: str,
    automation_id: str,
    action_type: str,
    action_ref: str | None,
    payload: dict,
    now_iso: str,
    ttl_seconds: int = 3600,
) -> Approval:
    """Create a pending approval and return the DTO.

    Raises ``ValidationError`` for empty required fields or a
    non-positive ``ttl_seconds``.
    """
    if not decision_id or not decision_id.strip():
        raise ValidationError(
            "request_approval requires a non-empty decision_id.",
            extra={"decision_id": decision_id},
        )
    if not run_id or not run_id.strip():
        raise ValidationError(
            "request_approval requires a non-empty run_id.",
            extra={"run_id": run_id},
        )
    if not automation_id or not automation_id.strip():
        raise ValidationError(
            "request_approval requires a non-empty automation_id.",
            extra={"automation_id": automation_id},
        )
    if not isinstance(action_type, str) or not action_type.strip():
        raise ValidationError(
            "request_approval requires a non-empty action_type.",
            extra={"action_type": action_type},
        )
    if ttl_seconds <= 0:
        raise ValidationError(
            "ttl_seconds must be positive.",
            extra={"ttl_seconds": ttl_seconds},
        )
    if not isinstance(payload, dict):
        raise ValidationError(
            "payload must be a dict.",
            extra={"payload_type": type(payload).__name__},
        )

    expires_at = _add_seconds(now_iso, ttl_seconds)
    return await approval_port.create_pending(
        decision_id=decision_id,
        run_id=run_id,
        automation_id=automation_id,
        action_type=action_type.strip(),
        action_ref=action_ref,
        payload=payload,
        requested_at=now_iso,
        expires_at=expires_at,
    )


__all__ = ["request_approval"]
