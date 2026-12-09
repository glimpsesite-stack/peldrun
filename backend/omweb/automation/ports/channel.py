# backend/omweb/automation/ports/channel.py

"""Port: channel-agnostic messaging surface.

A *Channel* is a high-level abstraction over a specific messaging
medium (Telegram, Email, and -- later -- WhatsApp, Webhook, ...).
Channel adapters translate the uniform request/response shapes
defined here into connector RPC calls against the corresponding
package's running process.

This separation keeps the Workflow Engine and the Outbox worker
free of channel-specific branching: they enqueue a
``SendRequest`` and consume a ``SendResult`` regardless of
whether the payload will eventually be an SMTP message or a
Telegram ``sendMessage``.

The three primitives every channel must expose:

1. ``send``            -- transmit an outbound message.
2. ``fetch_inbound``   -- drain pending inbound messages.
3. ``test_connection`` -- run a channel-defined health check.

Design invariants:

* **Idempotency is a caller concern, not a channel concern.**
  ``SendRequest.idempotency_key`` is provided so the channel
  can pass it to the underlying service when that service
  supports it (Telegram ignores unknown fields; SMTP has no
  equivalent). The outbox worker is the primary idempotency
  layer -- the channel is the executor.

* **``SendResult.status`` is ``sent`` or ``uncertain``.** Only
  two values. ``failed`` is signalled via ``error_code != None``
  with ``external_message_id = None`` and ``status = "sent"``
  -- no, wait, that is wrong. See the status table below.

  | status      | external_id | error_code | meaning                          |
  |-------------|-------------|------------|----------------------------------|
  | ``sent``    | set         | None       | success                          |
  | ``sent``    | None        | set        | permanent failure (no retry)     |
  | ``uncertain`` | any       | any        | may or may not have succeeded    |

  "Uncertain" is the critical state -- the send *might* have
  succeeded; the outbox item must not be retried blindly
  (plan §38). It is produced when the transport reported a
  failure AFTER possibly transmitting (timeout after send,
  connection reset during ack).

* **``fetch_inbound`` is pull-based.** Long-polling, IMAP
  fetch, and webhook drain all look the same to the caller:
  "give me whatever arrived since I last asked." The channel
  adapter owns the offset / UID tracking via
  ``connection_state``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


ChannelKind = Literal[
    "telegram",
    "email",
    "webhook",
    "max",
    "fake",
]


@dataclass(frozen=True)
class SendRequest:
    """A single outbound message to deliver via a channel."""

    connection_id: str
    channel_kind: ChannelKind
    idempotency_key: str
    payload: dict[str, Any]
    reply_to_external_id: str | None = None


@dataclass(frozen=True)
class SendResult:
    """Outcome of a single ``send`` call.

    See the module docstring for the status / external_id /
    error_code combinations and their meanings.
    """

    status: Literal["sent", "uncertain"]
    external_message_id: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class Attachment:
    """Attachment metadata for an inbound or outbound message.

    ``storage_ref`` points into the attachment store (see plan
    §46). ``None`` means the attachment was declared by the
    channel but has not yet been downloaded and persisted --
    a rare case, surfaced so the caller can decide whether to
    fetch on demand.
    """

    filename: str
    mime_type: str
    size_bytes: int
    storage_ref: str | None = None


@dataclass(frozen=True)
class InboundMessage:
    """Normalized representation of a message received from a channel.

    Channel adapters translate their native payloads into this
    shape. ``raw_payload`` preserves the original for audit and
    future re-processing; ``attachments`` are metadata only --
    binaries live in the attachment store, addressed by
    ``storage_ref``.

    ``thread_key`` is the channel-specific conversation grouping
    key (Telegram ``chat_id``, Email ``Message-ID`` chain root).
    It is used by the Case engine (Phase 12+) to correlate
    replies; Phase 10 stores it but does not interpret it.
    """

    external_message_id: str
    connection_id: str
    channel_kind: ChannelKind
    sender_external_id: str
    sender_display_name: str | None
    content: str
    received_at: str
    attachments: tuple[Attachment, ...] = field(default_factory=tuple)
    reply_to_external_id: str | None = None
    thread_key: str | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConnectionTestResult:
    """Outcome of ``test_connection`` for a single connection."""

    ok: bool
    error_code: str | None = None
    error_message: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class ChannelPort(Protocol):
    """Uniform messaging interface implemented per channel kind."""

    async def send(self, request: SendRequest) -> SendResult:
        """Transmit a single outbound message.

        Implementations MUST NOT raise on transport failures --
        every outcome is expressed via ``SendResult``. They MAY
        raise on programming errors (unknown ``connection_id``,
        missing secret, malformed payload for the channel).

        The ``uncertain`` status is reserved for failures where
        the connector cannot determine whether delivery
        succeeded. Such items are never auto-retried -- the
        outbox worker marks them terminal and logs the anomaly
        for operator review.
        """
        ...

    async def fetch_inbound(
        self, *, connection_id: str, limit: int = 100
    ) -> list[InboundMessage]:
        """Drain up to ``limit`` new inbound messages.

        Returns an empty list when nothing is pending. Implementations
        MUST advance their offset / UID cursor ONLY after the
        messages have been returned to the caller -- the outbox /
        inbox worker persists them before re-fetching, so a crash
        between fetch and persist must not lose messages. The
        adapter achieves this by persisting the offset in
        ``connection_state`` inside the same transaction as the
        message insert, or by re-fetching with an overlap window.
        """
        ...

    async def test_connection(
        self, *, connection_id: str
    ) -> ConnectionTestResult:
        """Run the channel's connectivity probe."""
        ...
