# backend/omweb/automation/adapters/channels/email.py

"""Email ``ChannelPort`` implementation.

Structurally identical to ``TelegramChannel``: it turns each
``SendRequest`` into one ``connector.send`` RPC and each
``fetch_inbound`` into one ``connector.fetch_inbound`` RPC. All
SMTP/IMAP mechanics live inside the bundled email connector
process -- the channel is a transport-agnostic adapter.

Design notes:

1. **Payload shape** for outbound email:

       {
         "to": ["alice@example.com"],
         "cc": ["bob@example.com"],       (optional)
         "bcc": [...],                    (optional)
         "subject": "...",
         "body": "...",
         "body_html": "...",              (optional)
         "reply_to": "..."                (optional)
       }

   ``to`` accepts a string or a list of strings; the channel
   normalizes to a list.

2. **Inbound loop protection.** Per plan §26, the email
   connector MUST filter out ``Auto-Submitted`` and ``no-reply@``
   messages. This filter lives in the connector, not the
   channel -- the channel trusts the connector's inbound
   stream. The channel's job is only to normalize whatever
   arrives into ``InboundMessage``.

3. **Same error mapping as Telegram.** ``ConnectorRpcError`` ->
   ``SendResult(status="sent", error_code=...)``; RPC timeout ->
   ``status="uncertain"``; connector-not-running propagates.
"""

from __future__ import annotations

import logging
from typing import Any

from omweb.automation.adapters.channels.telegram import (
    PackageResolver,
)
from omweb.automation.ports.channel import (
    ChannelKind,
    ConnectionTestResult,
    InboundMessage,
    SendRequest,
    SendResult,
)
from omweb.automation.ports.connector_runtime import (
    ConnectorNotRunningError,
    ConnectorRpcError,
    ConnectorRpcTimeoutError,
    ConnectorRuntimePort,
)


logger = logging.getLogger(
    "omweb.automation.adapters.channels.email"
)


class EmailChannel:
    """``ChannelPort`` that routes email messages via RPC."""

    channel_kind: ChannelKind = "email"

    _SEND_RPC_METHOD = "connector.send"
    _FETCH_RPC_METHOD = "connector.fetch_inbound"
    _HEALTH_RPC_METHOD = "health"

    _DEFAULT_RPC_TIMEOUT = 60  # SMTP can be slow

    def __init__(
        self,
        *,
        runtime: ConnectorRuntimePort,
        package_resolver: PackageResolver,
    ) -> None:
        self._runtime = runtime
        self._resolve = package_resolver

    async def send(self, request: SendRequest) -> SendResult:
        payload = dict(request.payload)
        to = payload.get("to")
        if isinstance(to, str):
            to = [to]
        if not isinstance(to, list) or not to:
            return SendResult(
                status="sent",
                error_code="invalid_payload",
                error_message=(
                    "email payload requires non-empty 'to'"
                ),
            )
        subject = payload.get("subject")
        body = payload.get("body")
        if not isinstance(subject, str) or not subject.strip():
            return SendResult(
                status="sent",
                error_code="invalid_payload",
                error_message=(
                    "email payload requires non-empty 'subject'"
                ),
            )
        if not isinstance(body, str) or not body.strip():
            return SendResult(
                status="sent",
                error_code="invalid_payload",
                error_message=(
                    "email payload requires non-empty 'body'"
                ),
            )

        try:
            package_key, version = await self._resolve(
                request.connection_id
            )
        except Exception as exc:
            logger.warning(
                "email.package_resolve_failed",
                extra={
                    "connection_id": request.connection_id,
                    "error": str(exc),
                },
            )
            return SendResult(
                status="sent",
                error_code="connection_not_found",
                error_message=str(exc),
            )

        try:
            response = await self._runtime.call(
                package_key=package_key,
                version=version,
                method=self._SEND_RPC_METHOD,
                params={
                    "connection_id": request.connection_id,
                    "idempotency_key": request.idempotency_key,
                    "payload": {**payload, "to": list(to)},
                    "reply_to_external_id": (
                        request.reply_to_external_id
                    ),
                },
                timeout_seconds=self._DEFAULT_RPC_TIMEOUT,
            )
        except ConnectorRpcError as exc:
            return SendResult(
                status="sent",
                error_code=exc.code,
                error_message=exc.message,
            )
        except ConnectorRpcTimeoutError as exc:
            return SendResult(
                status="uncertain",
                error_message=str(exc),
            )
        except ConnectorNotRunningError:
            raise

        result = response.result or {}
        external_id = result.get("external_message_id")
        error_code = result.get("error_code")
        error_message = result.get("error_message")

        if error_code:
            return SendResult(
                status="sent",
                error_code=str(error_code),
                error_message=(
                    str(error_message) if error_message else None
                ),
            )
        if isinstance(external_id, str) and external_id:
            return SendResult(
                status="sent",
                external_message_id=external_id,
            )
        return SendResult(
            status="uncertain",
            error_message=(
                "email connector returned no external_message_id"
            ),
        )

    async def fetch_inbound(
        self, *, connection_id: str, limit: int = 100
    ) -> list[InboundMessage]:
        if limit <= 0:
            return []
        try:
            package_key, version = await self._resolve(
                connection_id
            )
        except Exception as exc:
            logger.warning(
                "email.package_resolve_failed",
                extra={
                    "connection_id": connection_id,
                    "error": str(exc),
                },
            )
            return []
        try:
            response = await self._runtime.call(
                package_key=package_key,
                version=version,
                method=self._FETCH_RPC_METHOD,
                params={
                    "connection_id": connection_id,
                    "limit": limit,
                },
                timeout_seconds=self._DEFAULT_RPC_TIMEOUT,
            )
        except ConnectorNotRunningError:
            return []
        except ConnectorRpcTimeoutError:
            return []
        except ConnectorRpcError:
            return []

        raw_messages = (response.result or {}).get("messages", [])
        if not isinstance(raw_messages, list):
            return []
        out: list[InboundMessage] = []
        for raw in raw_messages:
            parsed = _parse_email_inbound(raw, connection_id)
            if parsed is not None:
                out.append(parsed)
        return out

    async def test_connection(
        self, *, connection_id: str
    ) -> ConnectionTestResult:
        try:
            package_key, version = await self._resolve(
                connection_id
            )
        except Exception as exc:
            return ConnectionTestResult(
                ok=False,
                error_code="connection_not_found",
                error_message=str(exc),
            )
        try:
            response = await self._runtime.call(
                package_key=package_key,
                version=version,
                method=self._HEALTH_RPC_METHOD,
                params={},
                timeout_seconds=15,
            )
        except ConnectorNotRunningError as exc:
            return ConnectionTestResult(
                ok=False,
                error_code="connector_not_running",
                error_message=str(exc),
            )
        except ConnectorRpcTimeoutError as exc:
            return ConnectionTestResult(
                ok=False,
                error_code="timeout",
                error_message=str(exc),
            )
        except ConnectorRpcError as exc:
            return ConnectionTestResult(
                ok=False,
                error_code=exc.code,
                error_message=exc.message,
            )
        ok = bool((response.result or {}).get("ok", False))
        return ConnectionTestResult(
            ok=ok, details=dict(response.result or {})
        )


# ---------------------------------------------------------------------------
# Inbound parser
# ---------------------------------------------------------------------------


def _parse_email_inbound(
    raw: Any, connection_id: str
) -> InboundMessage | None:
    """Parse one inbound email message from the connector.

    Expected shape from the connector:

        {
          "external_message_id": "<Message-ID>",
          "sender_external_id": "alice@example.com",
          "sender_display_name": "Alice" | null,
          "content": "plain text body",
          "received_at": "...",
          "reply_to_external_id": "<In-Reply-To>",
          "thread_key": "<References root>",
          "attachments": [...],
          "raw_payload": { "subject": "...", ... }
        }
    """
    if not isinstance(raw, dict):
        return None
    external_id = raw.get("external_message_id")
    sender_id = raw.get("sender_external_id")
    content = raw.get("content")
    received_at = raw.get("received_at")
    if not all(
        isinstance(v, str) and v
        for v in (external_id, sender_id, received_at)
    ):
        return None
    if not isinstance(content, str):
        return None

    from omweb.automation.ports.channel import Attachment

    raw_attachments = raw.get("attachments") or []
    attachments: list[Attachment] = []
    if isinstance(raw_attachments, list):
        for att in raw_attachments:
            if not isinstance(att, dict):
                continue
            try:
                attachments.append(
                    Attachment(
                        filename=str(att.get("filename", "file")),
                        mime_type=str(
                            att.get(
                                "mime_type",
                                "application/octet-stream",
                            )
                        ),
                        size_bytes=int(att.get("size_bytes", 0)),
                        storage_ref=(
                            str(att["storage_ref"])
                            if att.get("storage_ref")
                            else None
                        ),
                    )
                )
            except (TypeError, ValueError):
                continue

    reply_to = raw.get("reply_to_external_id")
    thread_key = raw.get("thread_key")
    return InboundMessage(
        external_message_id=external_id,
        connection_id=connection_id,
        channel_kind="email",
        sender_external_id=sender_id,
        sender_display_name=(
            str(raw["sender_display_name"])
            if isinstance(raw.get("sender_display_name"), str)
            else None
        ),
        content=content,
        received_at=received_at,
        attachments=tuple(attachments),
        reply_to_external_id=(
            str(reply_to) if isinstance(reply_to, str) else None
        ),
        thread_key=(
            str(thread_key) if isinstance(thread_key, str) else None
        ),
        raw_payload=(
            dict(raw["raw_payload"])
            if isinstance(raw.get("raw_payload"), dict)
            else {}
        ),
    )


__all__ = ["EmailChannel"]
