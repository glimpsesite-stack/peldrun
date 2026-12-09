# backend/omweb/automation/connectors/bundled/max/connector.py

"""Bundled MAX (max.ru) connector — webhook or polling mode.

Instanitated by the SDK runner (``connectors/runner.py``) inside
its own subprocess, per the pattern set by
``connectors/bundled/telegram/connector.py``. Configuration
arrives via the ``initialize`` RPC after the process starts.

Two modes
---------

1. **``webhook`` (production)**

   On ``initialize``, the connector registers itself with MAX
   via ``POST /subscriptions``, passing ``webhook_url`` +
   ``webhook_secret``. MAX then POSTs updates directly to
   ``<webhook_url>/api/webhook/max`` (handled by
   ``routers/webhook_max.py`` on the FastAPI side).
   ``fetch_inbound`` returns an empty list — there is nothing
   to poll, and inserting the same events twice would violate
   the inbox dedup contract.

   Requires: public HTTPS endpoint, TLS certificate from a
   trusted CA, matching CN/SAN. See README for setup.

2. **``polling`` (development)**

   The connector calls ``GET /updates`` on each
   ``fetch_inbound``, advances an internal ``marker``, and
   returns the parsed messages. No public endpoint required.
   MAX documents this mode as development-only: 2 RPS limit,
   24h event TTL, and unreliable delivery on transient
   network hiccups.

Both modes feed ``inbox_events`` via the same code path:

  * webhook  → ``routers/webhook_max.py`` inserts directly
  * polling  → ``ConnectorPoller`` calls ``fetch_inbound``
               and inserts the returned messages

Configuration shape
-------------------

.. code-block:: python

    {
      "access_token": "…",              # required (from secret store)
      "mode": "polling" | "webhook",    # required
      "webhook_url": "https://…/api/webhook/max",  # webhook only
      "webhook_secret": "…16+ chars…",             # webhook only
      "polling_interval_seconds": 30,   # polling only, 5..30
      "offset_marker": 0,               # polling only, resume hint
    }

A missing ``access_token`` raises on ``initialize``, which the
runner converts to a JSON-RPC error → supervisor marks the
connection unhealthy → operator sees a clear failure.
"""

from __future__ import annotations

import logging
from typing import Any

from omweb.automation.connectors.bundled.max.max_api_client import (
    MaxApiClient,
    MaxApiError,
)


logger = logging.getLogger(
    "omweb.automation.connectors.bundled.max.connector"
)


_VALID_MODES = frozenset({"webhook", "polling"})
_MIN_WEBHOOK_SECRET_LEN = 16
_MAX_POLLING_LIMIT = 100


class MaxConnector:
    """MAX Bot connector supporting webhook and polling modes."""

    def __init__(self) -> None:
        self._access_token: str | None = None
        self._mode: str = "polling"
        self._webhook_url: str | None = None
        self._webhook_secret: str | None = None
        self._polling_interval_seconds: int = 30
        self._marker: int = 0
        self._client: MaxApiClient | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self, config: dict[str, Any]) -> None:
        """Validate config, build the API client, register webhook."""
        token = config.get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError(
                "initialize requires a non-empty 'access_token'"
            )
        self._access_token = token.strip()

        mode = str(config.get("mode") or "polling").strip().lower()
        if mode not in _VALID_MODES:
            raise ValueError(
                f"invalid mode {mode!r}; expected one of "
                f"{sorted(_VALID_MODES)}"
            )
        self._mode = mode

        if mode == "webhook":
            url = config.get("webhook_url")
            if not isinstance(url, str) or not url.startswith(
                "https://"
            ):
                raise ValueError(
                    "webhook mode requires an HTTPS "
                    "'webhook_url'"
                )
            self._webhook_url = url.strip()

            secret = config.get("webhook_secret")
            if (
                not isinstance(secret, str)
                or len(secret) < _MIN_WEBHOOK_SECRET_LEN
            ):
                raise ValueError(
                    "webhook mode requires a 'webhook_secret' "
                    f"of at least {_MIN_WEBHOOK_SECRET_LEN} "
                    "characters"
                )
            self._webhook_secret = secret.strip()

        if mode == "polling":
            raw_marker = config.get("offset_marker", 0)
            if isinstance(raw_marker, int) and raw_marker >= 0:
                self._marker = raw_marker
            else:
                self._marker = 0

            raw_interval = config.get(
                "polling_interval_seconds", 30
            )
            try:
                interval = int(raw_interval)
            except (TypeError, ValueError):
                interval = 30
            self._polling_interval_seconds = max(
                5, min(30, interval)
            )

        # Build the API client (owns its httpx.AsyncClient).
        #
        # CA bundle resolution:
        #   1. If the operator supplied ``ca_bundle_path`` in
        #      the connection config, use it verbatim.
        #   2. Otherwise, fall back to the auto-managed path
        #      that ``routers/max_cert.py`` writes to
        #      (<STORAGE_ROOT>/certs/russian_trusted_root_ca.crt).
        #   3. If neither exists, proceed without a custom CA.
        ca_path = config.get("ca_bundle_path")
        if not ca_path:
            try:
                from pathlib import Path
                from omweb.config import STORAGE_ROOT as _STORAGE_ROOT
                _default_cert = (
                    Path(_STORAGE_ROOT)
                    / "certs"
                    / "russian_trusted_root_ca.crt"
                )
                if _default_cert.is_file():
                    ca_path = str(_default_cert)
                    logger.info(
                        "max.connector.default_ca_detected path=%s",
                        ca_path,
                    )
            except Exception as exc:
                logger.debug(
                    "max.connector.default_ca_lookup_failed: %s", exc
                )

        self._client = MaxApiClient(
            access_token=self._access_token,
            ca_bundle_path=ca_path,
        )

        # Register webhook after the client is ready.
        if mode == "webhook":
            await self._subscribe_webhook()

    async def shutdown(self) -> None:
        """Deregister webhook (webhook mode) and close the client."""
        if self._mode == "webhook" and self._client is not None:
            if self._webhook_url is not None:
                try:
                    await self._client.unsubscribe(
                        webhook_url=self._webhook_url
                    )
                except Exception as exc:
                    logger.warning(
                        "max.unsubscribe_failed: %s", exc
                    )
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def health(self) -> dict[str, Any]:
        """Call ``GET /me`` to validate the token."""
        if self._client is None:
            return {
                "ok": False,
                "error_code": "not_initialized",
            }
        try:
            me = await self._client.get_me()
        except MaxApiError as exc:
            return {
                "ok": False,
                "error_code": exc.code or "health_failed",
                "error_message": str(exc),
            }
        if not isinstance(me, dict):
            return {
                "ok": False,
                "error_code": "malformed_response",
            }
        return {
            "ok": True,
            "bot_name": me.get("name"),
            "bot_user_id": me.get("user_id"),
            "mode": self._mode,
        }

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    async def send(
        self, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Send one text message via ``POST /messages``."""
        if self._client is None:
            return {
                "error_code": "not_initialized",
                "error_message": (
                    "connector was not initialized with an "
                    "access token"
                ),
            }
        payload = params.get("payload") or {}
        if not isinstance(payload, dict):
            return {
                "error_code": "invalid_payload",
                "error_message": "payload must be an object",
            }
        chat_id = payload.get("chat_id")
        text = payload.get("text")
        if not isinstance(chat_id, (str, int)):
            return {
                "error_code": "invalid_payload",
                "error_message": "chat_id is required",
            }
        if not isinstance(text, str) or not text.strip():
            return {
                "error_code": "invalid_payload",
                "error_message": "text is required",
            }

        parse_mode: str | None = None
        raw_mode = payload.get("parse_mode")
        if isinstance(raw_mode, str) and raw_mode.strip():
            parse_mode = raw_mode.strip()

        try:
            response = await self._client.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=parse_mode,
            )
        except MaxApiError as exc:
            return {
                "error_code": exc.code or "max_error",
                "error_message": str(exc),
            }

        # Response shapes vary: wrapped ``{"message": {"mid": …}}``
        # or flat ``{"message_id": …}``. Accept both.
        mid: Any = None
        if isinstance(response, dict):
            inner = response.get("message")
            if isinstance(inner, dict):
                mid = inner.get("mid") or inner.get("message_id")
            if mid is None:
                mid = response.get("message_id")
        return {
            "external_message_id": (
                str(mid) if mid is not None else None
            ),
        }

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    async def fetch_inbound(
        self, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Return new messages, or empty list in webhook mode."""
        if self._mode == "webhook":
            # Webhook mode: MAX delivers to the endpoint. Nothing
            # to poll — return empty so ConnectorPoller no-ops.
            return {
                "messages": [],
                "offset": self._marker,
                "mode": "webhook",
            }

        if self._client is None:
            return {
                "messages": [],
                "offset": self._marker,
                "error_code": "not_initialized",
            }

        limit = params.get("limit", _MAX_POLLING_LIMIT)
        if not isinstance(limit, int) or limit <= 0:
            limit = _MAX_POLLING_LIMIT
        limit = min(limit, _MAX_POLLING_LIMIT)

        try:
            # Short polling: return immediately with whatever is available.
            # We set timeout_seconds to 1 instead of 30 (long polling)
            # because the ConnectorPoller has its own loop interval
            # and RPC timeout. Blocking for 30s here causes the poller
            # to hit ConnectorRpcTimeoutError.
            response = await self._client.get_updates(
                marker=self._marker if self._marker > 0 else None,
                timeout_seconds=1,
                limit=limit,
            )
        except MaxApiError as exc:
            return {
                "messages": [],
                "offset": self._marker,
                "error_code": exc.code or "polling_failed",
                "error_message": str(exc),
            }

        new_marker = response.get("marker")
        if isinstance(new_marker, int) and new_marker > self._marker:
            self._marker = new_marker

        raw_updates = response.get("updates") or []
        if not isinstance(raw_updates, list):
            raw_updates = []

        messages: list[dict[str, Any]] = []
        for update in raw_updates:
            parsed = _parse_max_update(update)
            if parsed is not None:
                messages.append(parsed)

        return {
            "messages": messages,
            "offset": self._marker,
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _subscribe_webhook(self) -> None:
        """Register the webhook with MAX.

        Raises ``ValueError`` on subscription failure — the
        supervisor treats startup failures as configuration
        errors and marks the connection disabled, which is
        exactly the right behaviour (the operator must fix the
        URL/secret before the connector can accept traffic).
        """
        assert self._client is not None
        assert self._webhook_url is not None
        assert self._webhook_secret is not None
        try:
            await self._client.subscribe(
                webhook_url=self._webhook_url,
                secret=self._webhook_secret,
                update_types=[
                    "message_created",
                    "bot_started",
                ],
            )
        except MaxApiError as exc:
            raise ValueError(
                f"webhook subscription failed: {exc}"
            ) from exc
        logger.info(
            "max.webhook_subscribed url=%s",
            self._webhook_url,
        )


# ---------------------------------------------------------------------------
# Update parsing
# ---------------------------------------------------------------------------


def _parse_max_update(
    update: Any,
) -> dict[str, Any] | None:
    """Normalize one MAX ``Update`` into the inbox wire shape.

    Mirrors ``TelegramConnector._parse_message``. Returns ``None``
    for update types we do not handle (future event types,
    callbacks, etc.) so a single unknown update cannot abort
    the whole batch.
    """
    if not isinstance(update, dict):
        return None

    update_type = str(update.get("update_type") or "")
    if update_type == "message_created":
        msg = update.get("message")
        if not isinstance(msg, dict):
            return None
        body = msg.get("body") or {}
        sender = msg.get("sender") or {}
        recipient = msg.get("recipient") or {}

        if not isinstance(body, dict):
            return None
        if not isinstance(sender, dict):
            return None
        if not isinstance(recipient, dict):
            return None

        # FIX: MAX places the message ID inside `body.mid`,
        # not directly on the `message` object.
        mid = (
            body.get("mid")
            or body.get("message_id")
            or msg.get("mid")
            or msg.get("message_id")
        )
        if mid is None:
            return None

        # Skip messages sent by bots (including ourselves). This
        # prevents an infinite echo loop when the agent replies.
        if sender.get("is_bot") is True:
            return None

        text = body.get("text")
        if not isinstance(text, str):
            # Non-text messages skipped for MVP.
            return None

        sender_id = sender.get("user_id") or sender.get("id")
        if sender_id is None:
            return None

        chat_id = (
            recipient.get("chat_id")
            or recipient.get("user_id")
        )

        # Prefer the pre-formatted `name` field (full name from
        # MAX) when available; fall back to first + last.
        display_name = sender.get("name")
        if not isinstance(display_name, str) or not display_name.strip():
            first = str(sender.get("first_name") or "").strip()
            last = str(sender.get("last_name") or "").strip()
            display_name = (
                f"{first} {last}".strip() if (first or last) else None
            )

        received_at = _timestamp_to_iso(msg.get("timestamp"))

        return {
            "external_message_id": str(mid),
            "sender_external_id": str(sender_id),
            "sender_display_name": display_name,
            "content": text,
            "received_at": received_at,
            "reply_to_external_id": None,
            "thread_key": (
                str(chat_id) if chat_id is not None else None
            ),
            "attachments": [],
            "raw_payload": update,
        }

    if update_type == "bot_started":
        user = update.get("user") or {}
        if not isinstance(user, dict):
            return None
        user_id = user.get("user_id") or user.get("id")
        if user_id is None:
            return None
        chat_id = update.get("chat_id")

        first = str(user.get("first_name") or "").strip()
        last = str(user.get("last_name") or "").strip()
        display_name = (
            f"{first} {last}".strip() if (first or last) else None
        )

        return {
            "external_message_id": f"start:{user_id}",
            "sender_external_id": str(user_id),
            "sender_display_name": display_name,
            "content": "/start",
            "received_at": _timestamp_to_iso(
                update.get("timestamp")
            ),
            "reply_to_external_id": None,
            "thread_key": (
                str(chat_id) if chat_id is not None else None
            ),
            "attachments": [],
            "raw_payload": update,
        }

    # Unknown update type — safe no-op.
    return None


def _timestamp_to_iso(raw: Any) -> str:
    """Convert a MAX unix-milliseconds timestamp to ISO 8601 UTC."""
    from datetime import datetime, timezone

    if isinstance(raw, (int, float)) and raw > 0:
        try:
            seconds = float(raw) / 1000.0
            return (
                datetime.fromtimestamp(seconds, tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )
        except (OverflowError, OSError, ValueError):
            pass
    return (
        datetime.now(tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


__all__ = ["MaxConnector"]
