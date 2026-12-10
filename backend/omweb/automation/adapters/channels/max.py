# backend/omweb/automation/adapters/channels/max.py

"""MAX (max.ru) ``ChannelPort`` implementation.

Mirrors ``TelegramChannel`` — one ``runtime.call`` per operation,
``ConnectorNotRunningError`` propagates to the outbox worker so
it can retry, malformed payloads return a permanent
``SendResult`` with ``error_code`` set.

The wire methods (``connector.send``, ``connector.fetch_inbound``,
``health``) are the same as Telegram because both connectors are
dispatched by the same runner. Only the ``channel_kind`` and the
inbound parser differ — MAX messages carry ``channel_kind="max"``
so the case engine and the ``contacts.contact_identities``
``(kind, value)`` UNIQUE index treat MAX identities as a
distinct channel.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable

from omweb.automation.ports.channel import (
    Attachment,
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
    "omweb.automation.adapters.channels.max"
)


PackageResolver = Callable[[str], Awaitable[tuple[str, str]]]


class MaxChannel:
    """``ChannelPort`` that routes MAX messages via RPC."""

    channel_kind: ChannelKind = "max"

    _SEND_RPC_METHOD = "connector.send"
    _FETCH_RPC_METHOD = "connector.fetch_inbound"
    _HEALTH_RPC_METHOD = "health"

    # MAX API can take substantially longer than Telegram
    # (larger media upload, slower regional endpoints). 90s
    # eliminates most of the false-negative "uncertain" cases
    # where the send actually succeeded but the RPC timed out
    # before the connector's response arrived.
    _DEFAULT_RPC_TIMEOUT = 90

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
                    "max payload requires non-empty 'chat_id'"
                ),
            )
        if not isinstance(text, str) or not text.strip():
            return SendResult(
                status="sent",
                error_code="invalid_payload",
                error_message=(
                    "max payload requires non-empty 'text'"
                ),
            )

        try:
            package_key, version = await self._resolve(
                request.connection_id
            )
        except Exception as exc:
            logger.warning(
                "max.package_resolve_failed",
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

        # No external_message_id BUT no error_code either: the
        # connector's ``client.send_message()`` returned without
        # raising, so the HTTP POST to MAX succeeded and the
        # message reached the customer. Only the API's ``mid``
        # was missing from the response body (MAX sometimes
        # returns 2xx without it, or with a shape we do not yet
        # parse). Treating this as ``uncertain`` forced the
        # operator to manually reconcile messages that clearly
        # went out. Use the idempotency key as a fallback
        # receipt and mark as sent.
        if request.idempotency_key:
            logger.info(
                "max.sent_without_external_id",
                extra={
                    "connection_id": request.connection_id,
                    "idempotency_key": request.idempotency_key,
                },
            )
            return SendResult(
                status="sent",
                external_message_id=(
                    f"max-idem-{request.idempotency_key}"
                ),
            )

        # Last resort: no idempotency key, no external id.
        return SendResult(
            status="uncertain",
            error_message=(
                "max connector returned no external_message_id "
                "and the request had no idempotency_key"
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
                "max.package_resolve_failed",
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

        raw_messages = (response.result or {}).get(
            "messages", []
        )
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

        result = response.result or {}
        ok = bool(result.get("ok", False))
        return ConnectionTestResult(
            ok=ok,
            details=dict(result),
        )


# ---------------------------------------------------------------------------
# Inbound parser
# ---------------------------------------------------------------------------


def _parse_inbound(
    raw: Any, connection_id: str
) -> InboundMessage | None:
    """Parse one inbound message from the connector.

    Same wire shape as ``TelegramChannel._parse_inbound``; the
    only difference is ``channel_kind="max"``. The connector
    already normalized MAX's native shape into this form (see
    ``_parse_max_update``).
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

    raw_attachments = raw.get("attachments") or []
    attachments: list[Attachment] = []
    if isinstance(raw_attachments, list):
        for att in raw_attachments:
            if not isinstance(att, dict):
                continue
            try:
                attachments.append(
                    Attachment(
                        filename=str(
                            att.get("filename", "file")
                        ),
                        mime_type=str(
                            att.get(
                                "mime_type",
                                "application/octet-stream",
                            )
                        ),
                        size_bytes=int(
                            att.get("size_bytes", 0)
                        ),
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
        channel_kind="max",
        sender_external_id=sender_id,
        sender_display_name=(
            str(raw["sender_display_name"])
            if isinstance(
                raw.get("sender_display_name"), str
            )
            else None
        ),
        content=content,
        received_at=received_at,
        attachments=tuple(attachments),
        reply_to_external_id=(
            str(reply_to)
            if isinstance(reply_to, str)
            else None
        ),
        thread_key=(
            str(thread_key)
            if isinstance(thread_key, str)
            else None
        ),
        raw_payload=(
            dict(raw["raw_payload"])
            if isinstance(raw.get("raw_payload"), dict)
            else {}
        ),
    )


__all__ = ["MaxChannel", "PackageResolver"]
