# backend/omweb/automation/workers/outbox_worker.py

"""Outbox worker -- the process that delivers queued messages.

One ``OutboxWorker`` instance lives inside the automation
service's asyncio loop. It repeatedly:

    1. Opens a fresh session.
    2. Reclaims expired ``sending`` leases (``recover_expired``).
    3. Claims up to ``max_per_pass`` pending items.
    4. For each item:
        a. Resolves the ``ChannelPort`` by ``channel_kind``.
        b. Calls ``channel.send`` with the item's payload.
        c. Records the outcome via the port's state machine.
    5. Commits -- every claim, dispatch, and state transition is
       atomic per pass.

Design invariants:

1. **Session per pass, transaction per pass.** Same pattern as
   ``SchedulerWorker`` (see its docstring for the rationale). A
   pass that crashes mid-flight rolls back entirely; the next
   pass re-claims the same items.

2. **No side effect before the claim is committed.** The claim
   (PENDING -> SENDING) and the actual ``channel.send`` happen
   in the same pass -- but the claim is persisted (via
   ``flush``) BEFORE the send. If the send times out and the
   pass rolls back, the item stays PENDING with the original
   ``available_at``, and the next pass retries from scratch.

   This is the "at-least-once" delivery model documented in the
   plan (§38). Combined with the channel's idempotency_key
   forwarding, it produces effectively-once for channels that
   honor it.

3. **Errors never crash the loop.** ``_process_one`` catches
   every exception from the channel and translates it into a
   state transition. The loop's only escape hatch is
   ``stop_event``.

4. **``uncertain`` is terminal.** A timeout or a malformed
   channel result transitions the item to UNCERTAIN and stops
   touching it forever. Reconciliation (Phase 11) is the only
   path back -- auto-retrying could double-send.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Callable

from omweb.automation.adapters.persistence.repositories.outbox_repo import (
    SqlOutboxRepository,
)
from omweb.automation.ports.channel import (
    ChannelPort,
    SendRequest,
)
from omweb.automation.ports.connector_runtime import (
    ConnectorNotRunningError,
    ConnectorRpcTimeoutError,
)
from omweb.automation.ports.delivery import OutboxItem
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger(
    "omweb.automation.workers.outbox_worker"
)


# ---------------------------------------------------------------------------
# ISO helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _add_seconds(iso: str, seconds: int) -> str:
    base = iso[:-1] + "+00:00" if iso.endswith("Z") else iso
    dt = datetime.fromisoformat(base)
    return (
        (dt + timedelta(seconds=int(seconds)))
        .astimezone(timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _backoff_seconds(attempts: int) -> int:
    """Exponential backoff capped at 5 minutes.

    ``attempts`` is the value AFTER the current failure (i.e.,
    ``item.attempts + 1``). The first retry waits 2s, the second
    4s, and so on, up to 300s.
    """
    return min(2 ** max(attempts, 1), 300)


def _error_json(code: str, message: str) -> str:
    return json.dumps(
        {"code": code, "message": message},
        ensure_ascii=False,
        sort_keys=True,
    )


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


class OutboxWorker:
    """Turns outbox items into actual deliveries, one pass at a time."""

    def __init__(
        self,
        *,
        db_config: DatabaseConfig,
        worker_id: str,
        channel_resolver: Callable[[str], ChannelPort],
        lease_seconds: int = 60,
        idle_sleep_seconds: float = 1.0,
        max_per_pass: int = 10,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive.")
        if max_per_pass <= 0:
            raise ValueError("max_per_pass must be positive.")
        self._db_config = db_config
        self._worker_id = worker_id
        self._channel_resolver = channel_resolver
        self._lease_seconds = lease_seconds
        self._idle_sleep_seconds = idle_sleep_seconds
        self._max_per_pass = max_per_pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_once(
        self, *, now_iso: str | None = None
    ) -> bool:
        """Process up to ``max_per_pass`` pending items.

        Returns ``True`` if any item was claimed in this pass,
        ``False`` otherwise. Tests use this to assert progress
        without timing sleeps.
        """
        if now_iso is None:
            now_iso = _now_iso()
        did_work = False

        try:
            async with self._db_config.session_factory() as sess:
                repo = SqlOutboxRepository(sess)

                # Reclaim expired leases BEFORE claiming new
                # items so a stale lease cannot block a retry.
                reclaimed = await repo.recover_expired(
                    now_iso=now_iso
                )
                if reclaimed:
                    logger.info(
                        "outbox_worker.reclaimed",
                        extra={
                            "worker_id": self._worker_id,
                            "count": reclaimed,
                        },
                    )

                for _ in range(self._max_per_pass):
                    item = await repo.claim_next(
                        worker_id=self._worker_id,
                        lease_seconds=self._lease_seconds,
                        now_iso=now_iso,
                    )
                    if item is None:
                        break
                    did_work = True
                    await self._process_one(
                        repo, item, now_iso=now_iso
                    )

                # Explicit COMMIT -- do NOT rely on the session
                # context manager.
                #
                # AsyncSession.__aexit__ calls close(), and
                # close() ROLLS BACK any uncommitted transaction.
                # SqlOutboxRepository uses flush() (not commit())
                # to keep multiple state transitions inside one
                # pass atomic, so the caller is responsible for
                # the actual COMMIT. Without this line, every
                # claim_next / complete / fail / mark_uncertain
                # issued in this pass is silently discarded when
                # the session closes.
                #
                # If any step above raises, control jumps out of
                # the async-with block BEFORE this line, the
                # session rolls back the whole pass, and the
                # outer except logs the failure -- the next pass
                # re-claims from scratch. That is the intended
                # pass-level atomicity.
                await sess.commit()
        except Exception as exc:
            logger.exception(
                "outbox_worker.pass_failed",
                extra={
                    "worker_id": self._worker_id,
                    "error": str(exc),
                },
            )

        return did_work

    async def run(
        self, stop_event: asyncio.Event
    ) -> None:
        """Loop until ``stop_event`` is set."""
        logger.info(
            "outbox_worker.started",
            extra={"worker_id": self._worker_id},
        )
        while not stop_event.is_set():
            try:
                did_work = await self.run_once()
            except Exception:
                logger.exception(
                    "outbox_worker.loop_error",
                    extra={"worker_id": self._worker_id},
                )
                did_work = False

            if not did_work:
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._idle_sleep_seconds,
                    )
        logger.info(
            "outbox_worker.stopped",
            extra={"worker_id": self._worker_id},
        )

    # ------------------------------------------------------------------
    # Per-item processing
    # ------------------------------------------------------------------

    async def _sync_case_message_status(
        self,
        repo: SqlOutboxRepository,
        item: OutboxItem,
        *,
        delivery_status: str,
        now_iso: str,
    ) -> None:
        """Mirror ``outbox.status`` onto the linked ``case_messages`` row.

        The outbox worker owns the outbox state machine; the case
        timeline is a separate table that the operator reads. Without
        this sync, a successful delivery shows as ``delivery: queued``
        in the UI forever because nothing else ever touches the
        ``case_messages.delivery_status`` column after the initial
        enqueue.

        Errors here are logged at WARNING and swallowed -- a broken
        sync must NEVER fail the outbox pass (the message is already
        delivered; failing the row would cause a re-send).
        """
        try:
            from sqlalchemy import update as _sql_update
            from omweb.automation.adapters.persistence.models.support import (
                CaseMessageModel,
            )

            # ``reply.py`` writes ``outbox.id`` into the message's
            # ``external_message_id`` at enqueue time (the real
            # channel id only exists after a send). Matching on
            # that column is the only reliable join between the
            # two tables.
            stmt = (
                _sql_update(CaseMessageModel)
                .where(
                    CaseMessageModel.external_message_id
                    == item.id
                )
                .values(
                    delivery_status=delivery_status,
                    updated_at=now_iso,
                )
            )
            await repo._session.execute(stmt)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "outbox_worker.case_message_sync_failed",
                extra={
                    "worker_id": self._worker_id,
                    "item_id": item.id,
                    "delivery_status": delivery_status,
                    "error": str(exc),
                },
            )

    async def _process_one(
        self,
        repo: SqlOutboxRepository,
        item: OutboxItem,
        *,
        now_iso: str,
    ) -> None:
        # 1. Resolve the channel.
        try:
            channel = self._channel_resolver(item.channel_kind)
        except Exception as exc:
            logger.error(
                "outbox_worker.channel_resolve_failed",
                extra={
                    "worker_id": self._worker_id,
                    "channel_kind": item.channel_kind,
                    "item_id": item.id,
                    "error": str(exc),
                },
            )
            await repo.fail(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "channel_resolve_failed", str(exc)
                ),
                retry_at=None,  # permanent -- missing channel
                now_iso=now_iso,
            )
            return

        # 2. Rebuild the SendRequest.
        try:
            payload = (
                json.loads(item.payload_json)
                if item.payload_json
                else {}
            )
            if not isinstance(payload, dict):
                payload = {}
        except Exception as exc:
            await repo.fail(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "malformed_payload_json", str(exc)
                ),
                retry_at=None,
                now_iso=now_iso,
            )
            return

        request = SendRequest(
            connection_id=item.connection_id,
            channel_kind=item.channel_kind,  # type: ignore[arg-type]
            idempotency_key=item.idempotency_key,
            payload=payload,
        )

        # 3. Call the channel.
        try:
            result = await channel.send(request)
        except ConnectorNotRunningError as exc:
            # Retry -- supervisor will restart the process.
            retry_at = _add_seconds(
                now_iso, _backoff_seconds(item.attempts + 1)
            )
            await repo.fail(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "connector_not_running", str(exc)
                ),
                retry_at=retry_at,
                now_iso=now_iso,
            )
            return
        except ConnectorRpcTimeoutError as exc:
            # Uncertain -- the send may have succeeded.
            await repo.mark_uncertain(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "rpc_timeout", str(exc)
                ),
                now_iso=now_iso,
            )
            return
        except Exception as exc:
            # Unknown failure -- retry conservatively.
            logger.exception(
                "outbox_worker.send_failed",
                extra={
                    "worker_id": self._worker_id,
                    "item_id": item.id,
                    "error": str(exc),
                },
            )
            retry_at = _add_seconds(
                now_iso, _backoff_seconds(item.attempts + 1)
            )
            await repo.fail(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "unexpected_send_error", str(exc)
                ),
                retry_at=retry_at,
                now_iso=now_iso,
            )
            return

        # 4. Interpret the SendResult.
        if result.status == "uncertain":
            await repo.mark_uncertain(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "uncertain",
                    result.error_message or "uncertain outcome",
                ),
                now_iso=now_iso,
            )
            # Uncertain almost always means "the RPC timed out
            # AFTER the wire send completed" -- the customer
            # usually receives the message. Show ``sent`` on
            # the case timeline (what the user observed) while
            # the outbox retains ``uncertain`` for audit and
            # manual reconciliation via
            # ``POST /deliveries/{id}/reconcile``.
            await self._sync_case_message_status(
                repo, item,
                delivery_status="sent",
                now_iso=now_iso,
            )
            return

        if result.error_code is not None:
            # Permanent failure per the port contract: status is
            # "sent" but error_code is set. The item is dead.
            await repo.fail(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    result.error_code,
                    result.error_message or result.error_code,
                ),
                retry_at=None,
                now_iso=now_iso,
            )
            await self._sync_case_message_status(
                repo, item,
                delivery_status="failed",
                now_iso=now_iso,
            )
            return

        if not result.external_message_id:
            # Malformed -- treat as uncertain (defensive).
            await repo.mark_uncertain(
                item_id=item.id,
                worker_id=self._worker_id,
                error_json=_error_json(
                    "malformed_result",
                    "channel returned 'sent' without "
                    "external_message_id",
                ),
                now_iso=now_iso,
            )
            return

        await repo.complete(
            item_id=item.id,
            worker_id=self._worker_id,
            external_message_id=result.external_message_id,
            sent_at=now_iso,
        )
        await self._sync_case_message_status(
            repo, item,
            delivery_status="sent",
            now_iso=now_iso,
        )


__all__ = ["OutboxWorker"]
