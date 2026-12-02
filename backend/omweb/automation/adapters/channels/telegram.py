# backend/omweb/automation/adapters/channels/telegram.py

"""Telegram ``ChannelPort`` implementation.

Thin adapter over ``ConnectorRuntimePort``. Every ``send`` becomes
one ``connector.send`` RPC to the running bundled-telegram process;
every ``fetch_inbound`` becomes one ``connector.fetch_inbound`` RPC.

Design invariants:

1. **The channel does NOT manage the process.** Ensuring the
   bundled-telegram process is running is the supervisor's or the
   outbox worker's job. When the process is not running, the
   channel propagates ``ConnectorNotRunningError`` so the worker
   can retry -- silently returning "sent" would silently drop the
   message.

2. **The channel knows the payload shape.** Telegram messages are
   ``{chat_id, text, parse_mode?, reply_to_message_id?}``. The
   channel refuses a payload that is missing ``chat_id`` or
   ``text`` with a permanent failure ``SendResult`` (per the port
   contract: "malformed payload for the channel" is a programming
   error the channel MAY raise, but the worker treats it as a
   permanent failure).

   For MVP, we choose to return ``SendResult(status="sent",
   error_code="invalid_payload", ...)`` rather than raise, so the
   outbox worker marks the item ``dead`` without ever needing to
   distinguish programming errors from delivery errors.

3. **The channel is stateless.** No Telegram state is held here --
   the polling offset, rate-limit tracking, and message dedup all
   live inside the connector's process (see
   ``connection_state``).

4. **Package resolution is a caller concern.** The channel does
   not know which package version to talk to. A
   ``PackageResolver`` callable maps ``connection_id`` to
   ``(package_key, version)``; the wiring layer builds this
   closure from ``SqlConnectorRepository``.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from omweb.automation.ports.channel import (
    ChannelKind,
    ChannelPort,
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
    "omweb.automation.adapters.channels.telegram"
)


# Callable that returns (package_key, version) for a connection.
PackageResolver = Callable[[str], Awaitable[tuple[str, str]]]


class TelegramChannel:
    """``ChannelPort`` that routes Telegram messages via RPC."""

    channel_kind: ChannelKind = "telegram"

    _SEND_RPC_METHOD = "connector.send"
    _FETCH_RPC_METHOD = "connector.fetch_inbound"
    _HEALTH_RPC_METHOD = "health"

    _DEFAULT_RPC_TIMEOUT = 30

    def __init__(
        self,
        *,
        runtime: ConnectorRuntimePort,
        package_resolver: PackageResolver,
    ) -> None:
        self._runtime = runtime
        self._resolve = package_resolver

    # ------------------------------------------------------------------
    # ChannelPort
    # ------------------------------------------------------------------

    async def send(self, request: SendRequest) -> SendResult:
        # Validate payload before touching the wire.
        payload = dict(request.payload)
        chat_id = payload.get("chat_id")
        text = payload.get("text")
        if not isinstance(chat_id, (str, int)) or (
            isinstance(chat_id, str) and not chat_id.strip()
        ):
            return SendResult(
                status="sent",
                error_code="invalid_payload",
                error_message=(
                    "telegram payload requires non-empty "
                    "'chat_id'"
                ),
            )
        if not isinstance(text, str) or not text.strip():
            return SendResult(
                status="sent",
                error_code="invalid_payload",
                error_message=(
                    "telegram payload requires non-empty 'text'"
                ),
            )

        try:
            package_key, version = await self._resolve(
                request.connection_id
            )
        except Exception as exc:
            logger.warning(
                "telegram.package_resolve_failed",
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
                    "payload": payload,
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
            # Propagate -- the worker will retry (supervisor
            # restarts the process).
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
        # Malformed result -- treat as uncertain.
        return SendResult(
            status="uncertain",
            error_message=(
                "telegram connector returned no "
                "external_message_id"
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
                "telegram.package_resolve_failed",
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
            parsed = _parse_inbound(raw, connection_id)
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
                timeout_seconds=10,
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
            ok=ok,
            details=dict(response.result or {}),
        )


# ---------------------------------------------------------------------------
# Inbound parser
# ---------------------------------------------------------------------------


def _parse_inbound(
    raw: Any, connection_id: str
) -> InboundMessage | None:
    """Parse one inbound message from the connector.

    Shape expected from the connector (v1 contract):

        {
          "external_message_id": "...",
          "sender_external_id": "1234",
          "sender_display_name": "Alice" | null,
          "content": "hello",
          "received_at": "2026-12-03T10:00:00Z",
          "reply_to_external_id": "..." | null,
          "thread_key": "..." | null,
          "attachments": [ {"filename": ..., "mime_type": ...,
                            "size_bytes": ..., "storage_ref": ...} ],
          "raw_payload": {...}
        }

    Returns ``None`` for a malformed entry (logged, dropped) so a
    single bad message does not abort the entire batch.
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
        channel_kind="telegram",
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


__all__ = ["PackageResolver", "TelegramChannel"]
