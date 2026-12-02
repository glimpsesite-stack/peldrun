# backend/omweb/automation/adapters/channels/fake.py

"""In-memory ``ChannelPort`` for tests and dry runs.

A channel that never touches the network. It records every
outbound send, replays a queue of pre-canned inbound messages,
and lets the test (or dry-run caller) configure failure modes.

Two consumers:

1. **Tests.** Every workflow, outbox, and delivery test can use
   ``FakeChannel`` instead of a real Telegram or Email adapter.
   Sent messages are asserted via ``sent`` and ``find_sent``;
   inbound messages are injected via ``enqueue_inbound``.

2. **Dry runs.** ``DryRunChannel`` (a subclass below) can be
   wired into the workflow engine to preview what the outbox
   *would* have sent, without any side effect. Not exposed to
   production yet -- kept here so the pattern is documented.

Design invariants:

1. **Every send produces a ``SendResult``**, never raises for
   transport-level conditions. The port contract requires this
   (see ``ports/channel.py``).

2. **Failure modes are opt-in.** A default ``FakeChannel`` always
   returns ``status="sent"`` with a synthetic external_message_id.
   To simulate a permanent failure, configure
   ``fail_with_code=...``. To simulate an uncertain send,
   configure ``uncertain_keys={...}``.

3. **Inbound delivery is FIFO.** ``fetch_inbound`` drains the
   internal queue up to ``limit``. Each message is returned
   exactly once -- the queue is consumed by read.

4. **No global state.** Each ``FakeChannel`` instance owns its
   own queue and send log. Two channels in the same test are
   fully independent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.ports.channel import (
    Attachment,
    ChannelKind,
    ConnectionTestResult,
    InboundMessage,
    SendRequest,
    SendResult,
)


# ---------------------------------------------------------------------------
# Channel
# ---------------------------------------------------------------------------


@dataclass
class FakeChannel:
    """In-memory ``ChannelPort`` implementation.

    Attributes:
        sent: Every ``SendRequest`` / ``SendResult`` pair recorded
            by this channel. Read-only for callers -- the channel
            appends internally.
        fail_with_code: When non-None, every ``send`` returns
            ``SendResult(status="sent", error_code=fail_with_code)``
            (a permanent failure signal per the port contract).
        fail_with_message: Human-readable companion to
            ``fail_with_code``.
        uncertain_keys: Set of ``idempotency_key`` values that
            should return ``status="uncertain"`` instead of
            ``sent``. Mutually exclusive with ``fail_with_code``
            for the same key (the ``uncertain_keys`` check wins).
        test_ok: What ``test_connection`` returns by default.
    """

    sent: list[tuple[SendRequest, SendResult]] = field(
        default_factory=list
    )
    fail_with_code: str | None = None
    fail_with_message: str | None = None
    uncertain_keys: set[str] = field(default_factory=set)
    test_ok: bool = True
    _inbound: list[InboundMessage] = field(
        default_factory=list, repr=False
    )
    _counter: int = 0

    # ------------------------------------------------------------------
    # Configuration (for tests)
    # ------------------------------------------------------------------

    def enqueue_inbound(
        self, message: InboundMessage
    ) -> None:
        """Append an inbound message to the internal queue."""
        self._inbound.append(message)

    def clear(self) -> None:
        """Reset all state. Useful between test cases."""
        self.sent.clear()
        self._inbound.clear()
        self._counter = 0
        self.fail_with_code = None
        self.fail_with_message = None
        self.uncertain_keys.clear()
        self.test_ok = True

    def find_sent(
        self,
        *,
        connection_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> list[tuple[SendRequest, SendResult]]:
        """Filter the sent log by connection and/or idempotency key."""
        result = []
        for request, response in self.sent:
            if (
                connection_id is not None
                and request.connection_id != connection_id
            ):
                continue
            if (
                idempotency_key is not None
                and request.idempotency_key
                != idempotency_key
            ):
                continue
            result.append((request, response))
        return result

    # ------------------------------------------------------------------
    # ChannelPort implementation
    # ------------------------------------------------------------------

    async def send(self, request: SendRequest) -> SendResult:
        if request.idempotency_key in self.uncertain_keys:
            result = SendResult(
                status="uncertain",
                error_message=(
                    "simulated uncertain send (fake channel)"
                ),
            )
            self.sent.append((request, result))
            return result

        if self.fail_with_code is not None:
            result = SendResult(
                status="sent",
                error_code=self.fail_with_code,
                error_message=(
                    self.fail_with_message
                    or "simulated permanent failure "
                    "(fake channel)"
                ),
            )
            self.sent.append((request, result))
            return result

        self._counter += 1
        result = SendResult(
            status="sent",
            external_message_id=(
                f"fake-{request.channel_kind}-{self._counter}"
            ),
        )
        self.sent.append((request, result))
        return result

    async def fetch_inbound(
        self, *, connection_id: str, limit: int = 100
    ) -> list[InboundMessage]:
        if limit <= 0:
            return []
        # FIFO drain -- filter by connection_id.
        taken: list[InboundMessage] = []
        remaining: list[InboundMessage] = []
        for message in self._inbound:
            if (
                message.connection_id == connection_id
                and len(taken) < limit
            ):
                taken.append(message)
            else:
                remaining.append(message)
        self._inbound = remaining
        return taken

    async def test_connection(
        self, *, connection_id: str
    ) -> ConnectionTestResult:
        if self.test_ok:
            return ConnectionTestResult(
                ok=True,
                details={"fake": True},
            )
        return ConnectionTestResult(
            ok=False,
            error_code="simulated_test_failure",
            error_message="test_connection configured to fail",
        )


# ---------------------------------------------------------------------------
# Dry-run variant
# ---------------------------------------------------------------------------


class DryRunChannel(FakeChannel):
    """``FakeChannel`` that must NOT be used for real sends.

    Behaves exactly like ``FakeChannel`` but raises if
    ``fail_with_code`` / ``uncertain_keys`` are configured --
    those modes are for failure-path tests, and a dry run is
    expected to always succeed so operators see the intended
    payloads without simulated errors.
    """

    async def send(self, request: SendRequest) -> SendResult:
        if (
            self.fail_with_code is not None
            or self.uncertain_keys
        ):
            raise RuntimeError(
                "DryRunChannel does not support simulated "
                "failures; use FakeChannel for that."
            )
        return await super().send(request)


# ---------------------------------------------------------------------------
# Helpers (for tests)
# ---------------------------------------------------------------------------


def make_inbound_message(
    *,
    connection_id: str,
    external_message_id: str,
    content: str,
    channel_kind: ChannelKind = "fake",
    sender_external_id: str = "sender-1",
    received_at: str = "2026-12-03T00:00:00Z",
    attachments: tuple[Attachment, ...] = (),
    reply_to_external_id: str | None = None,
    thread_key: str | None = None,
) -> InboundMessage:
    """Test helper to construct an ``InboundMessage`` with sane defaults."""
    return InboundMessage(
        external_message_id=external_message_id,
        connection_id=connection_id,
        channel_kind=channel_kind,
        sender_external_id=sender_external_id,
        sender_display_name=None,
        content=content,
        received_at=received_at,
        attachments=attachments,
        reply_to_external_id=reply_to_external_id,
        thread_key=thread_key,
        raw_payload={},
    )


__all__ = [
    "DryRunChannel",
    "FakeChannel",
    "make_inbound_message",
]
