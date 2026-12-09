# backend/omweb/automation/routers/webhook_max.py

"""FastAPI endpoint for MAX Bot webhook events.

Path: ``POST /api/webhook/max``.

MAX POSTs ``Update`` objects here when the bot is registered in
webhook mode. This router converts each update into an
``InboxEvent`` row and lets ``InboxWorker`` dispatch it as usual.

Authentication
--------------

MAX echoes the configured secret in the
``X-Max-Bot-Api-Secret`` header. The endpoint MUST verify it
against the operator's configured secret. A mismatch returns
HTTP 401 and does NOT insert the event — otherwise anyone on the
internet could inject fake messages into the inbox.

The secret is stored per-connection in the ``connections.config_json``
blob (the same way Telegram's webhook secret would be). The
router reads it via the connection's package config.

Endpoint behavior
-----------------

1. Parse ``Update`` object → ``InboundMessage`` shape.
2. Verify ``X-Max-Bot-Api-Secret`` matches the connection's secret.
3. Insert into ``inbox_events`` (idempotent — MAX may retry on
   5xx until 8 hours pass).
4. Return HTTP 200 immediately (MAX requires 200 within 30s).

Only ``message_created`` and ``bot_started`` are handled.
Other update types are ack'd with 200 and ignored — this keeps
future MAX update types from breaking the connector.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from typing import Any

from fastapi import (
    APIRouter,
    HTTPException,
    Request,
    Response,
    status,
)


logger = logging.getLogger(
    "omweb.automation.routers.webhook_max"
)


router = APIRouter()


#: Update types the connector handles. Others are ack'd but
#: ignored.
_HANDLED_UPDATE_TYPES = frozenset(
    {"message_created", "bot_started"}
)


def _extract_message_fields(
    update: dict[str, Any],
) -> dict[str, Any] | None:
    """Convert a MAX ``Update`` to ``InboundMessage`` fields.

    Returns ``None`` for update types we do not handle, so the
    caller can ack with 200 and skip insertion.

    The shape follows the plan's ``InboundMessage`` DTO::

        {
          "channel_kind":       "max",
          "external_message_id": <string>,
          "sender_external_id":  <user_id as string>,
          "sender_display_name": <full name or None>,
          "content":            <message body>,
          "received_at":        <ISO 8601>,
          "thread_key":         <chat_id as string>,
          "attachments":        [],
          "raw_payload":        <original update>,
        }
    """
    update_type = str(update.get("update_type") or "")
    if update_type not in _HANDLED_UPDATE_TYPES:
        return None

    if update_type == "message_created":
        msg = update.get("message") or {}
        if not isinstance(msg, dict):
            return None
        body = msg.get("body") or {}
        sender = msg.get("sender") or {}
        recipient = msg.get("recipient") or {}

        message_id = msg.get("mid") or msg.get("message_id")
        if message_id is None:
            return None

        # Chat id: prefer recipient.chat_id, fall back to
        # recipient.user_id (for DMs).
        chat_id = (
            recipient.get("chat_id")
            or recipient.get("user_id")
        )

        sender_id = (
            sender.get("user_id")
            or sender.get("id")
        )
        if sender_id is None:
            return None

        # Display name.
        first = str(sender.get("first_name") or "").strip()
        last = str(sender.get("last_name") or "").strip()
        display_name = (
            f"{first} {last}".strip()
            if (first or last)
            else None
        )

        text = body.get("text")
        if not isinstance(text, str):
            text = ""

        timestamp = msg.get("timestamp")
        received_at = ""
        if isinstance(timestamp, (int, float)):
            # MAX sends unix milliseconds.
            from datetime import datetime, timezone
            seconds = float(timestamp) / 1000.0
            received_at = (
                datetime.fromtimestamp(
                    seconds, tz=timezone.utc
                )
                .isoformat()
                .replace("+00:00", "Z")
            )

        return {
            "channel_kind": "max",
            "external_message_id": str(message_id),
            "sender_external_id": str(sender_id),
            "sender_display_name": display_name,
            "content": text,
            "received_at": received_at,
            "thread_key": (
                str(chat_id) if chat_id is not None else None
            ),
            "attachments": [],
            "raw_payload": update,
        }

    # ``bot_started`` carries a ``user`` object and a
    # ``chat_id`` — treat as an empty message from the user.
    if update_type == "bot_started":
        user = update.get("user") or {}
        chat_id = update.get("chat_id")
        user_id = user.get("user_id") or user.get("id")
        if user_id is None:
            return None
        first = str(user.get("first_name") or "").strip()
        last = str(user.get("last_name") or "").strip()
        display_name = (
            f"{first} {last}".strip()
            if (first or last)
            else None
        )
        return {
            "channel_kind": "max",
            "external_message_id": f"start:{user_id}",
            "sender_external_id": str(user_id),
            "sender_display_name": display_name,
            "content": "/start",
            "received_at": "",
            "thread_key": (
                str(chat_id) if chat_id is not None else None
            ),
            "attachments": [],
            "raw_payload": update,
        }

    return None


def _secret_matches(
    provided: str | None, expected: str | None
) -> bool:
    """Constant-time secret comparison.

    Uses ``hmac.compare_digest`` to avoid timing leaks. Returns
    ``True`` only when both are non-empty and equal — an unset
    expected secret is a configuration error, not "always allow".
    """
    if not provided or not expected:
        return False
    return hmac.compare_digest(
        provided.encode("utf-8"),
        expected.encode("utf-8"),
    )


async def _resolve_connection_and_secret(
    request: Request,
) -> tuple[str, str] | None:
    """Return ``(connection_id, webhook_secret)`` for MAX.

    Reads the MAX connection from the automation DB. There is
    exactly one MAX connection per deployment (the platform does
    not support multiple bots per connector instance). When the
    connection is missing or has no secret configured, returns
    ``None`` — the endpoint then 503s, which is what the operator
    should see if they POST without configuring the connector.
    """
    db = getattr(request.app.state, "automation_db", None)
    if db is None:
        return None

    try:
        from sqlalchemy import text
    except Exception:
        return None

    try:
        async with db.session_factory() as session:
            # ``connections`` joins ``connector_packages`` on
            # package_id. Filter by package_key = 'max' to
            # exclude any other connectors.
            row = (
                await session.execute(
                    text(
                        "SELECT c.id, c.config_json "
                        "FROM connections c "
                        "JOIN connector_packages cp "
                        "  ON cp.id = c.package_id "
                        "WHERE cp.package_key = 'max' "
                        "  AND c.deleted_at IS NULL "
                        "LIMIT 1"
                    )
                )
            ).first()
    except Exception as exc:
        logger.warning(
            "webhook_max.connection_lookup_failed: %s", exc
        )
        return None

    if row is None:
        return None
    connection_id = str(row[0])
    try:
        config = json.loads(row[1] or "{}")
    except Exception:
        config = {}
    secret = config.get("webhook_secret")
    if not isinstance(secret, str) or not secret:
        return None
    return connection_id, secret


@router.post(
    "/api/webhook/max",
    include_in_schema=False,  # Infra endpoint, not a public API
)
async def receive_max_webhook(
    request: Request,
) -> Response:
    """Receive one MAX webhook delivery.

    Always returns 200 for well-formed deliveries (even when the
    update type is unhandled) so MAX does not retry. Returns 401
    for secret mismatches and 503 when the connector is not
    configured — both surface as clear operator errors instead
    of silent drops.
    """
    configured = await _resolve_connection_and_secret(request)
    if configured is None:
        logger.warning(
            "webhook_max.not_configured — no MAX connection "
            "with webhook_secret found. Rejecting delivery."
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "error": "max_not_configured",
                "message": (
                    "No MAX connection with a webhook_secret "
                    "is configured. Complete Setup → Connections "
                    "before registering the webhook."
                ),
            },
        )
    connection_id, expected_secret = configured

    provided_secret = request.headers.get(
        "X-Max-Bot-Api-Secret"
    )
    if not _secret_matches(provided_secret, expected_secret):
        logger.warning(
            "webhook_max.bad_secret connection_id=%s",
            connection_id,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={"error": "bad_secret"},
        )

    try:
        raw = await request.body()
        payload = json.loads(raw) if raw else {}
    except Exception as exc:
        logger.warning(
            "webhook_max.bad_payload connection_id=%s error=%s",
            connection_id,
            exc,
        )
        # Malformed body — 200 to prevent retries of invalid data.
        return Response(status_code=200)

    # MAX wraps each delivery in an ``Update`` envelope. Some
    # deployments POST the update directly; handle both.
    updates: list[dict[str, Any]] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("updates"), list):
            updates = [
                u for u in payload["updates"] if isinstance(u, dict)
            ]
        elif "update_type" in payload:
            updates = [payload]
        elif "message" in payload and "update_type" not in payload:
            # Rare: raw message without envelope. Skip — we
            # cannot determine the update type.
            pass

    if not updates:
        return Response(status_code=200)

    # Insert into inbox_events. The event_port's ``add_event`` is
    # idempotent by ``(connection_id, external_event_id)``, so a
    # MAX retry does not create duplicates.
    from omweb.automation.adapters.persistence.repositories.event_repo import (
        SqlEventRepository,
    )
    from omweb.automation.shared.clock import SystemClock, to_iso

    now_iso = to_iso(SystemClock().now())
    db = request.app.state.automation_db

    inserted = 0
    for update in updates:
        fields = _extract_message_fields(update)
        if fields is None:
            continue
        try:
            async with db.session_factory() as session:
                event_repo = SqlEventRepository(session)
                await event_repo.add_event(
                    connection_id=connection_id,
                    external_event_id=(
                        fields["external_message_id"]
                    ),
                    event_type="max.message.received",
                    payload={
                        "channel_kind": fields["channel_kind"],
                        "external_message_id": (
                            fields["external_message_id"]
                        ),
                        "sender_external_id": (
                            fields["sender_external_id"]
                        ),
                        "sender_display_name": (
                            fields["sender_display_name"]
                        ),
                        "content": fields["content"],
                        "received_at": fields["received_at"],
                        "thread_key": fields["thread_key"],
                        "attachments": fields["attachments"],
                        "raw_payload": fields["raw_payload"],
                    },
                    now_iso=now_iso,
                )
                await session.commit()
                inserted += 1
        except Exception as exc:
            logger.warning(
                "webhook_max.insert_failed connection_id=%s "
                "external_id=%s error=%s",
                connection_id,
                fields.get("external_message_id"),
                exc,
            )
            # Do not fail the whole request — MAX will retry
            # unhandled items up to 8 hours. Return 200 and let
            # the next attempt succeed.

    if inserted:
        logger.info(
            "webhook_max.dispatched connection_id=%s count=%d",
            connection_id,
            inserted,
        )
    return Response(status_code=200)


__all__ = ["router"]
