# backend/omweb/automation/workers/knowledge_worker.py

"""Periodic worker: re-sync the knowledge index from disk.

Every ``interval_seconds`` (default: 30 minutes), the worker:

    1. Asks the injected ``project_provider`` for the current
       list of project IDs.
    2. For each project, opens a fresh session and calls
       ``sync_project_knowledge``.
    3. Logs a per-project summary and continues.

Design notes
------------

1. **One transaction per project, not one per pass.**
   A malformed file in project A must not roll back the sync
   for projects B and C. Each project gets its own session and
   its own commit. A crash mid-sync loses the current
   project's progress; the next pass retries from that
   project's last good hash state.

2. **Project list is injected, not discovered.**
   The automation module does not enumerate PELDRUN projects
   itself -- the composition root (``main.py``) provides a
   ``project_provider`` callable that returns the current list
   from the canonical source. This keeps the worker free of
   ``omweb.projects`` imports and makes it testable with a
   fake provider.

3. **Workspace path is injected.**
   ``sync_project_knowledge`` needs a workspace directory to
   read from. The same ``workspace_resolver`` used by
   ``KnowledgeAdapter`` is passed here, so both see the same
   filesystem for a given project.

4. **Failure is soft.**
   Any exception from one project's sync is logged and the
   pass continues with the next project. A completely broken
   provider (raising every call) logs once per pass, which is
   visible in operations without spamming per second.

5. **Interval is a hint, not a hard schedule.**
   ``run`` waits up to ``interval_seconds`` between passes,
   but a ``stop_event`` set immediately aborts the wait. This
   matches the pattern of the scheduler and recovery workers.

6. **First pass runs immediately on start.**
   Unlike a pure timer, the worker does not wait
   ``interval_seconds`` before the first sync. A freshly
   deployed automation sees its knowledge indexed within the
   first second instead of half an hour later. This is what
   the operator expects from "reindex every 30 minutes" --
   there is always a sync within 30 minutes of process start.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from omweb.automation.knowledge.sync import (
    SyncResult,
    sync_project_knowledge,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger(
    "omweb.automation.workers.knowledge_worker"
)


#: How long between sync passes.
DEFAULT_INTERVAL_SECONDS: float = 1800.0  # 30 minutes


#: Signature of the injected project-list provider.
ProjectProvider = Callable[[], Awaitable[list[str]]]

#: Signature of the injected workspace resolver.
WorkspaceResolver = Callable[[str], Path]


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PassResult:
    """Summary of one worker pass.

    Attributes:
        projects_seen: Number of project IDs returned by the
            provider.
        projects_synced: Number of projects whose sync completed
            without raising.
        projects_failed: Number of projects whose sync raised.
        total_files_seen: Sum of ``SyncResult.files_seen`` across
            successful syncs.
        total_ingested: Sum of ``SyncResult.ingested``.
        total_skipped: Sum of ``SyncResult.skipped``.
        total_deleted: Sum of ``SyncResult.deleted``.
        errors: One ``(project_id, message)`` tuple per failed
            project.
    """

    projects_seen: int
    projects_synced: int
    projects_failed: int
    total_files_seen: int = 0
    total_ingested: int = 0
    total_skipped: int = 0
    total_deleted: int = 0
    errors: tuple[tuple[str, str], ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


class KnowledgeWorker:
    """Re-syncs the knowledge index on a fixed interval."""

    def __init__(
        self,
        *,
        db_config: DatabaseConfig,
        worker_id: str,
        project_provider: ProjectProvider,
        workspace_resolver: WorkspaceResolver,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    ) -> None:
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be non-empty.")
        if interval_seconds <= 0:
            raise ValueError(
                "interval_seconds must be positive, got "
                f"{interval_seconds!r}"
            )
        self._db_config = db_config
        self._worker_id = worker_id
        self._project_provider = project_provider
        self._workspace_resolver = workspace_resolver
        self._interval_seconds = interval_seconds
        self._clock = SystemClock()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_once(
        self, *, now_iso: str | None = None
    ) -> PassResult:
        """Perform one sync pass across every project.

        Returns a ``PassResult`` describing the pass. Never
        raises -- a fully broken provider surfaces as
        ``projects_seen=0`` with an error entry in the log, and
        every other failure mode is caught per project.
        """
        if now_iso is None:
            now_iso = to_iso(self._clock.now())

        try:
            project_ids = await self._project_provider()
        except Exception as exc:
            logger.exception(
                "knowledge_worker.provider_failed",
                extra={"worker_id": self._worker_id},
            )
            return PassResult(
                projects_seen=0,
                projects_synced=0,
                projects_failed=0,
                errors=(("<provider>", str(exc)),),
            )

        if not project_ids:
            logger.debug(
                "knowledge_worker.no_projects",
                extra={"worker_id": self._worker_id},
            )
            return PassResult(
                projects_seen=0,
                projects_synced=0,
                projects_failed=0,
            )

        synced = 0
        failed = 0
        total_seen = 0
        total_ingested = 0
        total_skipped = 0
        total_deleted = 0
        errors: list[tuple[str, str]] = []

        for project_id in project_ids:
            try:
                result = await self._sync_one(
                    project_id, now_iso=now_iso
                )
            except Exception as exc:
                failed += 1
                errors.append((project_id, str(exc)))
                logger.exception(
                    "knowledge_worker.project_failed",
                    extra={
                        "worker_id": self._worker_id,
                        "project_id": project_id,
                    },
                )
                continue

            synced += 1
            total_seen += result.files_seen
            total_ingested += result.ingested
            total_skipped += result.skipped
            total_deleted += result.deleted

        logger.info(
            "knowledge_worker.pass_completed",
            extra={
                "worker_id": self._worker_id,
                "projects_seen": len(project_ids),
                "projects_synced": synced,
                "projects_failed": failed,
                "files_seen": total_seen,
                "ingested": total_ingested,
                "skipped": total_skipped,
                "deleted": total_deleted,
            },
        )

        return PassResult(
            projects_seen=len(project_ids),
            projects_synced=synced,
            projects_failed=failed,
            total_files_seen=total_seen,
            total_ingested=total_ingested,
            total_skipped=total_skipped,
            total_deleted=total_deleted,
            errors=tuple(errors),
        )

    async def run(self, stop_event: asyncio.Event) -> None:
        """Loop until ``stop_event`` is set.

        First pass runs immediately; subsequent passes are
        spaced by ``interval_seconds``.
        """
        logger.info(
            "knowledge_worker.started",
            extra={
                "worker_id": self._worker_id,
                "interval_seconds": self._interval_seconds,
            },
        )
        while not stop_event.is_set():
            try:
                await self.run_once()
            except Exception:
                # run_once is already defensive; this guard is
                # belt-and-suspenders so the loop cannot die.
                logger.exception(
                    "knowledge_worker.loop_error",
                    extra={"worker_id": self._worker_id},
                )

            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._interval_seconds,
                )
        logger.info(
            "knowledge_worker.stopped",
            extra={"worker_id": self._worker_id},
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _sync_one(
        self, project_id: str, *, now_iso: str
    ) -> SyncResult:
        """Sync one project inside its own session.

        A commit here is intentional: the caller's loop must
        not lose the successful syncs of previous projects
        when a later project raises.
        """
        workspace = self._workspace_resolver(project_id)
        async with self._db_config.session_factory() as sess:
            result = await sync_project_knowledge(
                sess,
                project_id=project_id,
                workspace_path=workspace,
                now_iso=now_iso,
            )
            await sess.commit()
            return result


__all__ = [
    "DEFAULT_INTERVAL_SECONDS",
    "KnowledgeWorker",
    "PassResult",
    "ProjectProvider",
    "WorkspaceResolver",
]
