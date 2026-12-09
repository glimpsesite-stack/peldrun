# backend/omweb/automation/workers/connector_poller.py

"""Polls running connectors for inbound messages and feeds the inbox.

The connector process holds no scheduler of its own -- it exposes
``connector.fetch_inbound`` as a pull-based RPC. This worker is the
pull side: every ``poll_interval_seconds`` it walks the active
connections, calls ``fetch_inbound`` on each running connector, and
inserts any new messages into ``inbox_events``.

The insert path deduplicates on ``(connection_id, external_event_id)``
via a pre-check before the INSERT. The poller advances the
connector's in-memory offset on each successful ``fetch_inbound``
call, so subsequent polls only return NEW messages. The dedup is
belt-and-suspenders: it survives connector restarts (which reset
the offset) and any future re-scan.

Ordering
--------
Registered FIRST in ``WorkerSupervisor`` so it stops FIRST on
shutdown -- no new events get inserted while ``inbox_worker`` is
trying to drain. ``outbox_worker`` stops LAST so in-flight
deliveries complete.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    Connection,
    SqlConnectorRepository,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.workers.connector_poller"
)


def _utcnow_iso() -> str:
    return (
        datetime.now(tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


class ConnectorPoller:
    """Background task that pulls inbound messages from connectors."""

    def __init__(
        self,
        *,
        db_config: DatabaseConfig,
        runtime: Any,
        worker_id: str = "connector-poller",
        poll_interval_seconds: float = 5.0,
        max_messages_per_poll: int = 100,
        supervisor: Any | None = None,
        automation_data_dir: Any | None = None,
    ) -> None:
        self._db = db_config
        self._runtime = runtime
        self._worker_id = worker_id
        self._interval = poll_interval_seconds
        self._max_messages = max_messages_per_poll
        # Autostart dependencies. When both are provided, the
        # poller restarts every active + auto_start connection
        # BEFORE entering the polling loop. When either is None
        # (older wiring), autostart is skipped and the poller
        # behaves exactly as before — no breakage.
        self._supervisor = supervisor
        self._automation_data_dir = automation_data_dir

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def run(self, stop_event: asyncio.Event) -> None:
        """Loop until ``stop_event`` is set (WorkerSupervisor protocol).

        The supervisor passes a shared ``asyncio.Event`` to every
        worker and sets it during shutdown. This signature matches
        the other workers (``inbox_worker.run(stop_event)``, etc.) —
        a mismatch causes an immediate TypeError at startup.
        """
        logger.info(
            "connector_poller.started",
            extra={
                "worker_id": self._worker_id,
                "interval_seconds": self._interval,
            },
        )

        # Restart every active + auto_start connection BEFORE the
        # polling loop begins. Without this, a server restart
        # silently kills every running connector — the user has to
        # click Start on each one after every deploy. This step
        # restores the state the user last expressed by clicking
        # Start (auto_start=True) and skips anything they
        # explicitly stopped (auto_start=False).
        if (
            self._supervisor is not None
            and self._automation_data_dir is not None
        ):
            try:
                await self._autostart_connections()
            except Exception:
                logger.exception(
                    "connector_poller.autostart_unexpected_error"
                )

        while not stop_event.is_set():
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                logger.info("connector_poller.stopping")
                raise
            except Exception:
                logger.exception(
                    "connector_poller.loop_error",
                    extra={"worker_id": self._worker_id},
                )

            # Wait for either the interval to elapse OR shutdown to
            # begin. ``wait_for`` propagates the timeout as an
            # exception that we suppress; the loop condition
            # re-checks ``stop_event`` for the shutdown path.
            try:
                await asyncio.wait_for(
                    stop_event.wait(), timeout=self._interval
                )
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                logger.info("connector_poller.stopping")
                raise

        logger.info("connector_poller.stopped")

    # ------------------------------------------------------------------
    # Autostart (server-boot recovery)
    # ------------------------------------------------------------------

    async def _autostart_connections(self) -> None:
        """Restart every active + auto_start connection.

        Called exactly once, at the start of ``run()``. Idempotent
        per package: multiple connections backed by the same
        package share ONE process, so we skip any package that is
        already running.

        Failures are logged per-connection. One bad connection
        (e.g. missing secret) must not prevent the others from
        starting.
        """
        from omweb.automation.adapters.secrets.os_keyring import (
            build_default_secret_store,
        )
        from omweb.automation.application.connections.start import (
            start_connection as start_connection_usecase,
        )

        started = 0
        failed = 0
        skipped = 0

        async with self._db.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            connections = await repo.list_connections(
                status="active"
            )

        for conn in connections:
            if not getattr(conn, "auto_start", True):
                skipped += 1
                continue

            try:
                async with self._db.session_factory() as sess:
                    repo = SqlConnectorRepository(sess)
                    fresh = await repo.get_connection(
                        conn.connection_id
                    )
                    if fresh is None:
                        skipped += 1
                        continue

                    package = await repo.get_package(
                        fresh.package_id
                    )
                    if package is None or package.status != "active":
                        skipped += 1
                        continue

                    # Skip if the shared process is already
                    # running (e.g. two connections with the
                    # same package — only the first start
                    # actually spawns the process).
                    already_running = await self._runtime.is_running(
                        package_key=package.package_key,
                        version=package.version,
                    )
                    if already_running:
                        skipped += 1
                        continue

                    store = build_default_secret_store(
                        session=sess,
                        data_dir=self._automation_data_dir,
                    )
                    await start_connection_usecase(
                        session=sess,
                        supervisor=self._supervisor,
                        connection_id=fresh.connection_id,
                        secret_store=store,
                    )
                    await sess.commit()
                    started += 1
                    logger.info(
                        "connector_poller.autostart_started",
                        extra={
                            "connection_id": fresh.connection_id,
                            "package_key": package.package_key,
                        },
                    )
            except Exception as exc:
                failed += 1
                logger.warning(
                    "connector_poller.autostart_failed",
                    extra={
                        "connection_id": conn.connection_id,
                        "error": str(exc),
                    },
                )

        logger.info(
            "connector_poller.autostart_complete",
            extra={
                "started": started,
                "failed": failed,
                "skipped": skipped,
                "total": len(connections),
            },
        )

    # ------------------------------------------------------------------
    # One polling pass
    # ------------------------------------------------------------------

    async def _poll_once(self) -> None:
        # Active connections only. A disabled connection does not
        # receive -- the operator deliberately paused it.
        async with self._db.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            connections = await repo.list_connections(status="active")

        for conn in connections:
            try:
                await self._poll_connection(conn)
            except Exception:
                logger.exception(
                    "connector_poller.connection_error",
                    extra={"connection_id": conn.connection_id},
                )

    async def _poll_connection(self, conn: Connection) -> None:
        # Resolve the package (package_key, version) needed for the
        # RPC call. Skipped when the package is gone or disabled.
        async with self._db.session_factory() as sess:
            repo = SqlConnectorRepository(sess)
            package = await repo.get_package(conn.package_id)

        if package is None or package.status != "active":
            return

        # The connector process must be running for fetch_inbound to
        # succeed. ``is_running`` is a cheap dict lookup; a stopped
        # connector means the operator ran /stop -- skip.
        if not await self._runtime.is_running(
            package_key=package.package_key,
            version=package.version,
        ):
            return

        # One RPC round-trip. The connector advances its in-memory
        # offset past every returned message, so the next poll
        # naturally returns only new messages.
        try:
            response = await self._runtime.call(
                package_key=package.package_key,
                version=package.version,
                method="connector.fetch_inbound",
                params={"limit": self._max_messages},
                timeout_seconds=15,
            )
        except Exception as exc:
            logger.warning(
                "connector_poller.fetch_failed",
                extra={
                    "connection_id": conn.connection_id,
                    "package_key": package.package_key,
                    "error": str(exc),
                },
            )
            return

        messages = (
            response.result.get("messages", [])
            if isinstance(response.result, dict)
            else []
        )
        if not messages:
            return

        inserted, skipped = await self._insert_messages(
            connection_id=conn.connection_id,
            messages=messages,
        )

        if inserted > 0:
            logger.info(
                "connector_poller.inserted",
                extra={
                    "connection_id": conn.connection_id,
                    "package_key": package.package_key,
                    "inserted": inserted,
                    "skipped": skipped,
                },
            )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def _insert_messages(
        self,
        *,
        connection_id: str,
        messages: list[dict[str, Any]],
    ) -> tuple[int, int]:
        """Insert new messages into ``inbox_events``.

        Returns ``(inserted, skipped)``. A message is skipped when:
          * it has no ``external_message_id`` (defensive),
          * an event with the same ``(connection_id,
            external_message_id)`` already exists (dedup).
        """
        inserted = 0
        skipped = 0
        now_iso = _utcnow_iso()

        async with self._db.session_factory() as sess:
            for msg in messages:
                if not isinstance(msg, dict):
                    skipped += 1
                    continue

                ext_id = msg.get("external_message_id")
                if not ext_id:
                    skipped += 1
                    continue

                ext_id = str(ext_id)

                # Dedup pre-check. The platform may add a UNIQUE
                # constraint later, but the check here keeps the
                # code portable and gives us the exact count.
                existing = await sess.execute(
                    text(
                        "SELECT 1 FROM inbox_events "
                        "WHERE connection_id = :cid "
                        "AND external_event_id = :eid "
                        "LIMIT 1"
                    ),
                    {"cid": connection_id, "eid": ext_id},
                )
                if existing.scalar_one_or_none() is not None:
                    skipped += 1
                    continue

                # Insert with status=pending so inbox_worker picks
                # it up on its next scan.
                try:
                    await sess.execute(
                        text(
                            "INSERT INTO inbox_events "
                            "(id, connection_id, external_event_id, "
                            " event_type, status, attempt, max_attempts, "
                            " available_at, payload_json, created_at, updated_at) "
                            "VALUES "
                            "(:id, :cid, :eid, "
                            " 'message.received', 'pending', 0, 5, "
                            " :avail, :payload, :ca, :ua)"
                        ),
                        {
                            "id": new_id(),
                            "cid": connection_id,
                            "eid": ext_id,
                            "avail": now_iso,
                            "payload": json.dumps(msg, ensure_ascii=False),
                            "ca": now_iso,
                            "ua": now_iso,
                        },
                    )
                    inserted += 1
                except Exception as exc:
                    logger.warning(
                        "connector_poller.insert_failed",
                        extra={
                            "connection_id": connection_id,
                            "external_event_id": ext_id,
                            "error": str(exc),
                        },
                    )
                    skipped += 1

            await sess.commit()

        return inserted, skipped


__all__ = ["ConnectorPoller"]
