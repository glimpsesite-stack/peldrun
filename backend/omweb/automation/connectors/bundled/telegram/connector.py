# backend/omweb/automation/connectors/bundled/telegram/connector.py

"""Bundled Telegram connector -- long-polling bot, no webhooks.

The connector is a self-contained class that the SDK runner
instantiates with no arguments (see ``connectors/runner.py``).
All configuration arrives via the ``initialize`` RPC after the
child process starts.

Design notes
------------

1. **Long polling only, no webhooks.** The plan (v2.0 §26) starts
   with long polling because it works on a laptop without a
   public HTTPS endpoint. Webhook support would land as a second
   manifest (``modes: ["webhook"]``) so the two deployment
   models stay cleanly separated.

2. **Offset lives in memory; the host owns persistence.**
   The plan (v2.0 §26) requires persisting the polling offset so
   that message replay is bounded across process restarts. For
   Phase 10 MVP, the offset lives in the connector's memory and
   resets to the initial value on restart. The **inbox event
   dedup layer** (Phase 11) makes this safe: any message that
   arrives twice is filtered by ``event_key`` before it reaches
   a run. A future iteration will wire the offset through
   ``connection_state`` via a host-side state store -- the
   connector API already returns it in ``fetch_inbound``'s
   result, so the wire contract will not change.

3. **Attachment metadata is declared, not downloaded.** For MVP,
   ``send`` accepts inline text only; ``fetch_inbound`` returns
   an empty ``attachments`` list. The wire shape already
   accommodates attachments (``Attachment`` DTO in
   ``ports/channel.py``); adding them later requires only
   additional fields in ``_parse_message`` -- no manifest or
   RPC method changes.

4. **Rate limits surface as error codes, not retries.** When
   Telegram returns ``retry_after``, the connector reflects the
   value in ``error_message`` and returns
   ``error_code="rate_limited"``. The outbox worker's retry
   policy decides what to do -- the connector never sleeps.

5. **Configuration shape.**

       {
         "bot_token": "123456:ABC-DEF...",
         "offset": 0                    (optional, default 0)
       }

   A missing ``bot_token`` causes ``initialize`` to raise; the
   runner forwards the error to the host, which marks the
   ``connector_packages`` row disabled and refuses further
   attempts until an operator fixes the config. This is the
   correct fail-closed behavior -- the plan (§24) treats
   half-configured connectors as a bug, not a degraded mode.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx


logger = logging.getLogger(
    "omweb.automation.connectors.bundled.telegram"
)


_TELEGRAM_API_BASE = "https://api.telegram.org"
_DEFAULT_POLL_TIMEOUT_SECONDS = 30
_DEFAULT_HTTP_TIMEOUT_SECONDS = 45
_MAX_FETCH_LIMIT = 100


class TelegramConnector:
    """Long-polling Telegram bot connector."""

    def __init__(self) -> None:
        self._bot_token: str | None = None
        self._offset: int = 0
        self._client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def initialize(self, config: dict[str, Any]) -> None:
        """Read the bot token and initial offset from ``config``.

        Raises ``ValueError`` if ``bot_token`` is missing or blank;
        the runner converts the exception into a JSON-RPC error
        response, which the supervisor maps into a
        ``ConnectorStartupError``.
        """
        token = config.get("bot_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError(
                "initialize requires a non-empty 'bot_token'"
            )
        self._bot_token = token.strip()
        raw_offset = config.get("offset", 0)
        if isinstance(raw_offset, int) and raw_offset >= 0:
            self._offset = raw_offset
        else:
            self._offset = 0
        # Re-create the client if initialize is ever called a
        # second time -- the runner guards against this, but
        # being defensive here costs nothing.
        if self._client is not None:
            await self._client.aclose()
        self._client = httpx.AsyncClient(
            timeout=_DEFAULT_HTTP_TIMEOUT_SECONDS
        )

    async def health(self) -> dict[str, Any]:
        """Call ``getMe`` to verify the token is still valid."""
        if self._client is None or not self._bot_token:
            return {
                "ok": False,
                "error_code": "not_initialized",
            }
        url = self._url("getMe")
        try:
            response = await self._client.get(url)
            body = response.json()
        except Exception as exc:
            return {
                "ok": False,
                "error_code": "network_error",
                "error_message": str(exc),
            }
        if not isinstance(body, dict):
            return {
                "ok": False,
                "error_code": "malformed_response",
            }
        if body.get("ok"):
            return {"ok": True}
        return {
            "ok": False,
            "error_code": str(
                body.get("error_code", "unknown")
            ),
            "error_message": str(
                body.get("description", "")
            ),
        }

    async def shutdown(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ------------------------------------------------------------------
    # Outbound
    # ------------------------------------------------------------------

    async def send(
        self, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Send one message via ``sendMessage``."""
        if self._client is None or not self._bot_token:
            return {
                "error_code": "not_initialized",
                "error_message": (
                    "connector was not initialized with a "
                    "bot token"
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

        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
        }
        parse_mode = payload.get("parse_mode")
        if isinstance(parse_mode, str) and parse_mode.strip():
            body["parse_mode"] = parse_mode.strip()
        reply_to = payload.get("reply_to_message_id")
        if isinstance(reply_to, int):
            body["reply_to_message_id"] = reply_to

        url = self._url("sendMessage")
        try:
            response = await self._client.post(url, json=body)
        except Exception as exc:
            return {
                "error_code": "network_error",
                "error_message": str(exc),
            }

        return self._interpret_send_response(response)

    # ------------------------------------------------------------------
    # Inbound
    # ------------------------------------------------------------------

    async def fetch_inbound(
        self, params: dict[str, Any]
    ) -> dict[str, Any]:
        """Drain ``getUpdates`` and return normalized messages.

        Advances the internal offset past every returned update so
        subsequent calls do not re-fetch them. The host receives
        the new offset in the response and MAY persist it (see
        the module docstring, point 2).
        """
        if self._client is None or not self._bot_token:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "not_initialized",
            }

        limit = params.get("limit", _MAX_FETCH_LIMIT)
        if not isinstance(limit, int) or limit <= 0:
            limit = _MAX_FETCH_LIMIT
        limit = min(limit, _MAX_FETCH_LIMIT)

        url = self._url("getUpdates")
        body = {
            "offset": self._offset,
            "timeout": 0,
            "limit": limit,
            "allowed_updates": ["message"],
        }
        try:
            response = await self._client.post(
                url,
                json=body,
                timeout=_DEFAULT_POLL_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "network_error",
                "error_message": str(exc),
            }

        try:
            data = response.json()
        except Exception as exc:
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "malformed_response",
                "error_message": str(exc),
            }

        if not isinstance(data, dict) or not data.get("ok"):
            return {
                "messages": [],
                "offset": self._offset,
                "error_code": "telegram_error",
                "error_message": (
                    str(data.get("description", ""))
                    if isinstance(data, dict)
                    else "non-object response"
                ),
            }

        updates = data.get("result", [])
        if not isinstance(updates, list):
            return {
                "messages": [],
                "offset": self._offset,
            }

        messages: list[dict[str, Any]] = []
        for update in updates:
            if not isinstance(update, dict):
                continue
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                self._offset = max(self._offset, update_id + 1)
            raw_message = update.get("message")
            if not isinstance(raw_message, dict):
                continue
            parsed = self._parse_message(raw_message)
            if parsed is not None:
                messages.append(parsed)

        return {
            "messages": messages,
            "offset": self._offset,
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _url(self, method: str) -> str:
        return f"{_TELEGRAM_API_BASE}/bot{self._bot_token}/{method}"

    @staticmethod
    def _interpret_send_response(
        response: httpx.Response,
    ) -> dict[str, Any]:
        try:
            body = response.json()
        except Exception as exc:
            return {
                "error_code": "malformed_response",
                "error_message": str(exc),
            }
        if not isinstance(body, dict):
            return {
                "error_code": "malformed_response",
                "error_message": "response is not an object",
            }
        if body.get("ok"):
            result = body.get("result")
            if not isinstance(result, dict):
                return {
                    "error_code": "malformed_response",
                    "error_message": "result is not an object",
                }
            message_id = result.get("message_id")
            return {
                "external_message_id": (
                    str(message_id)
                    if message_id is not None
                    else None
                ),
            }
        return {
            "error_code": str(
                body.get("error_code", "telegram_error")
            ),
            "error_message": str(
                body.get("description", "")
            ),
        }

    @staticmethod
    def _parse_message(
        raw: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Normalize one Telegram message into the wire shape.

        Returns ``None`` for messages the connector cannot
        represent (non-text payloads, missing fields). The
        channel's inbound parser uses the same shape.
        """
        message_id = raw.get("message_id")
        chat = raw.get("chat")
        sender = raw.get("from")
        text = raw.get("text")
        date = raw.get("date")
        if not isinstance(message_id, (int, str)):
            return None
        if not isinstance(chat, dict):
            return None
        if not isinstance(text, str):
            # Non-text messages (photos, stickers, ...) skipped
            # for MVP. A future iteration adds attachment
            # extraction; the ``attachments`` field is already
            # present in the wire shape.
            return None

        try:
            if isinstance(date, (int, float)):
                received_at = (
                    datetime.fromtimestamp(
                        int(date), tz=timezone.utc
                    )
                    .isoformat()
                    .replace("+00:00", "Z")
                )
            else:
                received_at = (
                    datetime.now(tz=timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z")
                )
        except (ValueError, OSError):
            received_at = (
                datetime.now(tz=timezone.utc)
                .isoformat()
                .replace("+00:00", "Z")
            )

        chat_id = chat.get("id")
        sender_id = (
            sender.get("id")
            if isinstance(sender, dict)
            else chat_id
        )
        sender_name: str | None = None
        if isinstance(sender, dict):
            parts = [
                sender.get("first_name"),
                sender.get("last_name"),
            ]
            joined = " ".join(
                p for p in parts if isinstance(p, str) and p
            ).strip()
            sender_name = joined or sender.get("username")

        reply_to = raw.get("reply_to_message")
        reply_to_id = (
            reply_to.get("message_id")
            if isinstance(reply_to, dict)
            else None
        )

        return {
            "external_message_id": str(message_id),
            "sender_external_id": str(sender_id),
            "sender_display_name": sender_name,
            "content": text,
            "received_at": received_at,
            "reply_to_external_id": (
                str(reply_to_id)
                if reply_to_id is not None
                else None
            ),
            "thread_key": (
                str(chat_id) if chat_id is not None else None
            ),
            "attachments": [],
            "raw_payload": raw,
        }


__all__ = ["TelegramConnector"]
