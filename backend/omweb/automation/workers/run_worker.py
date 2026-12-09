# backend/omweb/automation/workers/run_worker.py

"""Run worker -- executes leased runs via V1 or V2 runtime.

The worker supports TWO execution modes, chosen at construction time
by which keyword arguments are supplied:

    * V2 mode (preferred for new deployments):
        RunWorker(db_config, worker_id, catalog=NodeCatalog(...))

      Loads the pinned workflow as a V2 ``WorkflowGraph``,
      compiles it against the Node Catalog, and executes it via
      ``GraphExecutor`` with a durable checkpoint + lease heartbeat.

    * V1 mode (kept for backward compatibility with existing
      automations and their integration/e2e tests):
        RunWorker(
            db_config, worker_id,
            workflow_loader=...,
            dispatcher=... (or dispatcher_factory=...),
        )

      Loads the pinned workflow as a V1 ``WorkflowVersion`` and
      executes it via ``WorkflowExecutor`` with a per-run
      ``StepDispatcher``.

The two modes are mutually exclusive: supplying both raises at
construction time. This is the ADR-010 legacy-compatibility bridge
that lets V1 workflows continue to execute unchanged while V2
workflows are authored and published.

Design notes
------------

1. **Port-based scheduler (both modes).**

   The worker depends on ``ExecutionSchedulerPort``, not on
   ``SqliteDurableQueue``. This lets us swap the queue adapter
   without touching the worker. See ADR-009.

2. **NodeCatalog OR StepDispatcher, never both.**

   V2 mode resolves executors per-NODE via the catalog (global,
   stateless). V1 mode resolves per-RUN via the dispatcher factory
   (embeds automation-specific context). Mixing them would let a
   run see the wrong automation's model/policies.

3. **Fresh ``now_iso`` per transition.**

   Captured per DB write rather than once per run. This fixes
   audit item RW-006 (duration_ms = 0 for every step).

4. **Exponential backoff on infrastructure failures.**

   Backoff from ``compute_backoff_seconds`` (audit item SQ-004)
   prevents hot loops when a run fails fast (missing credentials,
   bad config). Terminal graph failures do NOT retry — the graph
   already exhausted its routing.

5. **Lease-lost abandonment.**

   On ``LeaseLostError`` (heartbeat detects preemption), the worker
   MUST NOT call complete/fail — another worker owns the item now.
   Logs and moves on.

6. **Expired-lease recovery sweep.**

   Periodic ``recover_expired_leases()`` reclaims items abandoned
   by a crashed worker. Runs on a configurable interval.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any, Awaitable, Callable

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.graph_repository import (
    SqlGraphRepository,
)
from omweb.automation.adapters.persistence.repositories.run_graph_state_repo import (
    SqlGraphStateStore,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.step_run_repo import (
    SqlStepRunRepository,
)
from omweb.automation.adapters.persistence.repositories.workflow_repo import (
    SqlWorkflowRepository,
)
from omweb.automation.adapters.queue.scheduler_adapter import (
    make_scheduler,
)
from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.workflows.execute import (
    WorkflowExecutor,
    WorkflowLoader,
)
from omweb.automation.application.workflows.graph_compile import (
    compile_graph,
)
from omweb.automation.application.workflows.graph_executor import (
    GraphExecutor,
    GraphStateStore,
)
from omweb.automation.application.workflows.heartbeat import (
    LeaseLostError,
)
from omweb.automation.application.workflows.step_dispatcher import (
    StepDispatcher,
)
from omweb.automation.domain.automation.entity import Automation
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.graph_run_state import (
    GraphRunState,
    RunLifecycle,
)
from omweb.automation.domain.execution.retry import (
    compute_backoff_seconds,
)
from omweb.automation.domain.execution.run import Run
from omweb.automation.domain.workflow.step import RetryPolicy
from omweb.automation.ports.execution_scheduler import (
    ExecutionSchedulerPort,
    LeasedItem,
)
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import ConcurrencyError
from omweb.automation.shared.signals import RunPausedForApproval


logger = logging.getLogger("omweb.automation.run_worker")


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


CredentialResolver = Callable[
    [tuple[str, ...], "str | None"], Awaitable[dict[str, str]]
]
"""Async resolver for per-node credentials.

Alias of ``graph_executor.CredentialResolver`` — re-exported
here so the ``RunWorker`` constructor and the composition root
share a single type without importing the executor module.
"""


DispatcherFactory = Callable[[Run, Automation, AsyncSession], StepDispatcher]
"""V1-only: builds a per-run ``StepDispatcher`` scoped to ``automation``."""


ServiceFactory = Callable[
    [Run, Automation, AsyncSession],
    Awaitable[Any],
]
"""V2-only: builds a per-run ``ExecutionServices`` for a graph run.

Called after the run and its parent automation have been loaded.
The factory receives the worker's current ``AsyncSession`` and
MUST NOT commit or close it — the worker owns the transaction
boundary.

When no factory is provided, V2 runs execute WITHOUT services.
Core-only workflows work; integration nodes that require
services (telegram, email, ai) raise a clear ``ExecutionError``.
"""


_DEFAULT_RETRY = RetryPolicy(
    max_attempts=3,
    initial_backoff_seconds=1.0,
    backoff_multiplier=2.0,
    max_backoff_seconds=60.0,
)
"""Default retry policy for infrastructure failures (both modes)."""


_TERMINAL_RUN_STATUSES = frozenset(
    {
        RunStatus.SUCCEEDED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
    }
)


# ---------------------------------------------------------------------------
# V2 committing state store wrapper
# ---------------------------------------------------------------------------


class _CommittingStateStore(GraphStateStore):
    """Wrap a ``GraphStateStore`` and commit after every save.

    The base ``SqlGraphStateStore`` flushes but does not commit
    (caller owns the transaction). The graph executor saves state
    after every node; durability requires a commit per save so a
    crash does not lose checkpoints.
    """

    def __init__(
        self,
        inner: GraphStateStore,
        session: AsyncSession,
    ) -> None:
        self._inner = inner
        self._session = session

    async def load(self, run_id: str) -> GraphRunState | None:
        return await self._inner.load(run_id)

    async def save(self, state: GraphRunState) -> None:
        await self._inner.save(state)
        await self._session.commit()


# ---------------------------------------------------------------------------
# Worker
# ---------------------------------------------------------------------------


class RunWorker:
    """Executes leased runs. Supports V1 (dispatcher) and V2 (catalog)."""

    def __init__(
        self,
        db_config: DatabaseConfig,
        worker_id: str,
        *,
        # --- V2 runtime (new) ---
        catalog: NodeCatalog | None = None,
        service_factory: ServiceFactory | None = None,
        credential_resolver: CredentialResolver | None = None,
        # --- V1 runtime (legacy, kept for backward compat) ---
        workflow_loader: WorkflowLoader | None = None,
        dispatcher: StepDispatcher | None = None,
        dispatcher_factory: DispatcherFactory | None = None,
        # --- Common ---
        clock: object | None = None,
        lease_duration_seconds: int = 60,
        idle_sleep_seconds: float = 0.5,
        recover_interval_seconds: int = 30,
    ) -> None:
        if not worker_id:
            raise ValueError("worker_id must be non-empty.")
        if lease_duration_seconds < 1:
            raise ValueError("lease_duration_seconds must be >= 1.")
        if idle_sleep_seconds < 0:
            raise ValueError("idle_sleep_seconds must be >= 0.")
        if recover_interval_seconds < 1:
            raise ValueError(
                "recover_interval_seconds must be >= 1."
            )

        # Mode detection.
        has_legacy_params = (
            workflow_loader is not None
            or dispatcher is not None
            or dispatcher_factory is not None
        )
        has_v2_params = catalog is not None

        if has_legacy_params and has_v2_params:
            raise ValueError(
                "RunWorker accepts EITHER 'catalog' (V2 graph runtime) "
                "OR legacy 'workflow_loader' + dispatcher/factory "
                "(V1 step runtime). Providing both is ambiguous."
            )
        if not has_legacy_params and not has_v2_params:
            raise ValueError(
                "RunWorker requires a runtime configuration: either "
                "'catalog=NodeCatalog(...)' (V2) or legacy "
                "'workflow_loader=...' + dispatcher/factory (V1)."
            )
        if dispatcher is not None and dispatcher_factory is not None:
            raise ValueError(
                "V1 mode accepts EITHER 'dispatcher' (a fixed, "
                "pre-built dispatcher -- use for tests) OR "
                "'dispatcher_factory' (a per-run builder -- use for "
                "production). Providing both is ambiguous."
            )

        self._db_config = db_config
        self._worker_id = worker_id
        self._clock = clock or SystemClock()
        self._lease_duration_seconds = lease_duration_seconds
        self._idle_sleep_seconds = idle_sleep_seconds
        self._recover_interval_seconds = recover_interval_seconds

        # Runtime-specific attributes.
        self._mode = "v2" if has_v2_params else "v1"
        self._catalog = catalog
        self._service_factory = service_factory
        self._credential_resolver = credential_resolver
        self._workflow_loader = workflow_loader
        self._dispatcher = dispatcher
        self._dispatcher_factory = dispatcher_factory

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_once(self, *, now_iso: str | None = None) -> bool:
        """Process at most one queue item. Returns True if work was done.

        Never raises. All failure modes are logged and translated
        into a queue report.
        """
        if now_iso is None:
            now_iso = to_iso(self._clock.now())

        async with self._db_config.session_factory() as sess:
            scheduler = make_scheduler(sess)
            leased = await scheduler.lease_one(
                self._worker_id,
                now_iso=now_iso,
                lease_duration_seconds=self._lease_duration_seconds,
            )
            if leased is None:
                return False

            try:
                if self._mode == "v2":
                    await self._execute_leased_item_v2(
                        sess=sess,
                        scheduler=scheduler,
                        leased=leased,
                    )
                else:
                    await self._execute_leased_item_v1(
                        sess=sess,
                        scheduler=scheduler,
                        leased=leased,
                        now_iso=now_iso,
                    )
            except (LeaseLostError, ConcurrencyError) as exc:
                logger.warning(
                    "run_worker.lease_lost_abandon",
                    extra={
                        "run_id": leased.run_id,
                        "queue_item_id": leased.queue_item_id,
                        "worker_id": self._worker_id,
                        "error": str(exc),
                    },
                )
            except Exception as exc:
                logger.exception(
                    "run_worker.execution_error",
                    extra={
                        "run_id": leased.run_id,
                        "queue_item_id": leased.queue_item_id,
                        "worker_id": self._worker_id,
                    },
                )
                await self._report_failure(
                    scheduler=scheduler,
                    leased=leased,
                    error={
                        "code": "worker_execution_error",
                        "message": str(exc)
                        or "Worker raised unexpectedly.",
                    },
                )

            return True

    async def run(self, stop_event: asyncio.Event) -> None:
        """Loop until ``stop_event`` is set."""
        logger.info(
            "run_worker.started",
            extra={
                "worker_id": self._worker_id,
                "mode": self._mode,
                "lease_duration_seconds": (
                    self._lease_duration_seconds
                ),
                "recover_interval_seconds": (
                    self._recover_interval_seconds
                ),
            },
        )
        last_recovery = asyncio.get_event_loop().time()

        while not stop_event.is_set():
            now_monotonic = asyncio.get_event_loop().time()
            if (
                now_monotonic - last_recovery
                >= self._recover_interval_seconds
            ):
                await self._recover_expired_leases()
                last_recovery = now_monotonic

            try:
                did_work = await self.run_once()
            except Exception:
                logger.exception(
                    "run_worker.loop_error",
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
            "run_worker.stopped",
            extra={"worker_id": self._worker_id},
        )

    # ------------------------------------------------------------------
    # V2 execution
    # ------------------------------------------------------------------

    async def _execute_leased_item_v2(
        self,
        *,
        sess: AsyncSession,
        scheduler: ExecutionSchedulerPort,
        leased: LeasedItem,
    ) -> None:
        """Execute via the V2 GraphExecutor."""
        run_repo = SqlRunRepository(sess)
        workflow_repo = SqlWorkflowRepository(sess)
        graph_repo = SqlGraphRepository(sess)
        state_store = SqlGraphStateStore(sess)

        run = await run_repo.get(leased.run_id)
        if run is None:
            logger.warning(
                "run_worker.stale_run",
                extra={"run_id": leased.run_id},
            )
            await scheduler.complete(
                leased.queue_item_id,
                worker_id=self._worker_id,
                now_iso=to_iso(self._clock.now()),
            )
            return

        if run.status in _TERMINAL_RUN_STATUSES:
            logger.info(
                "run_worker.terminal_run_already_complete",
                extra={
                    "run_id": run.id,
                    "status": run.status.value,
                },
            )
            await scheduler.complete(
                leased.queue_item_id,
                worker_id=self._worker_id,
                now_iso=to_iso(self._clock.now()),
            )
            return

        if run.status is RunStatus.PENDING:
            running = run.with_status(
                RunStatus.RUNNING,
                now_iso=to_iso(self._clock.now()),
            )
            await run_repo.update_status(
                running, expected_status=RunStatus.PENDING
            )
            run = running
        elif run.status is RunStatus.WAITING_APPROVAL:
            # P1-1: the run is paused awaiting approval. We do
            # NOT execute — no work is ready until the approval
            # is decided. We also do NOT fail — the approval
            # flow (resume_run_after_approval) will transition
            # the run to RUNNING and enqueue a FRESH queue item
            # once a decision is made.
            #
            # The current queue item is COMPLETED (not failed)
            # so it does not block the queue. It will be
            # replaced by resume_run_after_approval's enqueue.
            #
            # Corrupted-state caveat: this branch is reachable
            # only if a queue item exists for a run that is
            # already WAITING_APPROVAL. Under normal operation,
            # resume_run_after_approval transitions the run to
            # RUNNING BEFORE enqueueing, so this branch is
            # never hit — but completing the item is safe either
            # way.
            logger.info(
                "run_worker.skip_waiting_approval",
                extra={
                    "run_id": run.id,
                    "automation_id": run.automation_id,
                },
            )
            await scheduler.complete(
                leased.queue_item_id,
                worker_id=self._worker_id,
                now_iso=to_iso(self._clock.now()),
            )
            return
        elif run.status is not RunStatus.RUNNING:
            await self._fail_run_and_queue(
                run_repo=run_repo,
                run=run,
                scheduler=scheduler,
                leased=leased,
                error={
                    "code": "unsupported_run_status",
                    "message": (
                        f"Run {run.id!r} has unsupported status "
                        f"{run.status.value!r}."
                    ),
                },
            )
            return

        definition = await workflow_repo.get_definition_by_automation(
            run.automation_id
        )
        if definition is None:
            await self._fail_run_and_queue(
                run_repo=run_repo,
                run=run,
                scheduler=scheduler,
                leased=leased,
                error={
                    "code": "workflow_not_found",
                    "message": (
                        f"No workflow definition for automation "
                        f"{run.automation_id!r}."
                    ),
                },
            )
            return

        try:
            graph = await graph_repo.load_graph(
                definition.id, run.workflow_version
            )
        except Exception as exc:
            await self._fail_run_and_queue(
                run_repo=run_repo,
                run=run,
                scheduler=scheduler,
                leased=leased,
                error={
                    "code": "graph_load_failed",
                    "message": str(exc),
                },
            )
            return

        if graph is None:
            await self._fail_run_and_queue(
                run_repo=run_repo,
                run=run,
                scheduler=scheduler,
                leased=leased,
                error={
                    "code": "workflow_version_missing",
                    "message": (
                        f"Workflow version "
                        f"{definition.id}@{run.workflow_version} "
                        f"not found."
                    ),
                },
            )
            return

        try:
            compiled = compile_graph(graph, self._catalog)
        except Exception as exc:
            await self._fail_run_and_queue(
                run_repo=run_repo,
                run=run,
                scheduler=scheduler,
                leased=leased,
                error={
                    "code": "graph_compilation_failed",
                    "message": str(exc),
                },
            )
            return

        committing_store = _CommittingStateStore(
            inner=state_store, session=sess
        )
        executor = GraphExecutor(
            catalog=self._catalog,
            state_store=committing_store,
            scheduler=scheduler,
            credential_resolver=self._credential_resolver,
        )

        # Build ExecutionServices for this run (integration nodes
        # need it; core-only workflows ignore it).
        services = None
        if self._service_factory is not None:
            automation = await self._get_automation(
                sess=sess, automation_id=run.automation_id
            )
            if automation is not None:
                try:
                    services = await self._service_factory(
                        run, automation, sess
                    )
                except Exception:
                    logger.exception(
                        "run_worker.service_factory_error",
                        extra={
                            "run_id": run.id,
                            "automation_id": run.automation_id,
                        },
                    )
                    await self._fail_run_and_queue(
                        run_repo=run_repo,
                        run=run,
                        scheduler=scheduler,
                        leased=leased,
                        error={
                            "code": "service_factory_failed",
                            "message": (
                                "Could not build ExecutionServices "
                                "for this run."
                            ),
                        },
                    )
                    return
            else:
                logger.warning(
                    "run_worker.automation_missing",
                    extra={
                        "run_id": run.id,
                        "automation_id": run.automation_id,
                    },
                )

        try:
            state = await executor.execute(
                graph=compiled,
                run_id=run.id,
                initial_data=dict(run.input_payload or {}),
                queue_item_id=leased.queue_item_id,
                worker_id=self._worker_id,
                now_fn=lambda: to_iso(self._clock.now()),
                services=services,
            )
        except RunPausedForApproval as pause_exc:
            # P1-1: a node paused for approval. The
            # GraphExecutor already persisted the state (via
            # mark_run_waiting_approval + save) BEFORE re-
            # raising. Our job here is only to mirror the pause
            # onto the Run row so:
            #
            #   * The approvals API can list it under the
            #     operator's queue.
            #   * resume_run_after_approval can read
            #     run.error.approval_id to decide the approval.
            #   * A subsequent lease skips the run (see the
            #     WAITING_APPROVAL branch above).
            logger.info(
                "run_worker.run_paused_for_approval",
                extra={
                    "run_id": run.id,
                    "approval_id": pause_exc.approval_id,
                    "action_type": pause_exc.action_type,
                    "step_id": pause_exc.step_id,
                },
            )
            paused = run.with_status(
                RunStatus.WAITING_APPROVAL,
                now_iso=to_iso(self._clock.now()),
                error={
                    "code": "waiting_approval",
                    "approval_id": pause_exc.approval_id,
                    "action_type": pause_exc.action_type,
                    "step_id": pause_exc.step_id,
                },
            )
            try:
                await run_repo.update_status(
                    paused, expected_status=RunStatus.RUNNING
                )
            except ConcurrencyError:
                # Another worker transitioned the run
                # concurrently (rare with max_concurrency=1).
                # Recovery: the state is already WAITING_APPROVAL,
                # so the next lease will hit the skip branch.
                logger.warning(
                    "run_worker.pause_concurrency_conflict",
                    extra={"run_id": run.id},
                )

            # Complete the queue item — resume_run_after_approval
            # will enqueue a FRESH one once the approval is
            # decided.
            await scheduler.complete(
                leased.queue_item_id,
                worker_id=self._worker_id,
                now_iso=to_iso(self._clock.now()),
            )
            return

        await self._apply_lifecycle_to_run(
            run_repo=run_repo, run=run, state=state
        )

        if state.lifecycle is RunLifecycle.SUCCEEDED:
            await scheduler.complete(
                leased.queue_item_id,
                worker_id=self._worker_id,
                now_iso=to_iso(self._clock.now()),
            )
        elif state.lifecycle in {
            RunLifecycle.FAILED,
            RunLifecycle.STALLED,
            RunLifecycle.CANCELLED,
        }:
            await scheduler.fail(
                leased.queue_item_id,
                worker_id=self._worker_id,
                error={
                    "code": "graph_terminal_failure",
                    "lifecycle": state.lifecycle.value,
                    "message": (
                        (state.failure_reason or {}).get(
                            "message",
                            "Graph execution terminated.",
                        )
                    ),
                    "failure_reason": state.failure_reason,
                },
                now_iso=to_iso(self._clock.now()),
                retry_after_seconds=0,
            )

    async def _apply_lifecycle_to_run(
        self,
        *,
        run_repo: SqlRunRepository,
        run: Run,
        state: GraphRunState,
    ) -> None:
        """Map ``RunLifecycle`` to ``RunStatus`` and persist."""
        now = to_iso(self._clock.now())
        if run.status is not RunStatus.RUNNING:
            return

        if state.lifecycle is RunLifecycle.SUCCEEDED:
            succeeded = run.with_status(
                RunStatus.SUCCEEDED, now_iso=now
            )
            await run_repo.update_status(
                succeeded, expected_status=RunStatus.RUNNING
            )
        elif state.lifecycle is RunLifecycle.WAITING_APPROVAL:
            # Deprecated path: normally the caller catches
            # RunPausedForApproval and transitions the run
            # itself. This branch only fires if a buggy
            # executor set the state without raising — keep
            # defensively so the run does not get stuck in
            # RUNNING.
            approval_id = (
                (state.failure_reason or {}).get("approval_id")
                or ""
            )
            waiting = run.with_status(
                RunStatus.WAITING_APPROVAL,
                now_iso=now,
                error={
                    "code": "waiting_approval",
                    "approval_id": approval_id,
                },
            )
            await run_repo.update_status(
                waiting, expected_status=RunStatus.RUNNING
            )
        elif state.lifecycle in {
            RunLifecycle.FAILED,
            RunLifecycle.STALLED,
            RunLifecycle.CANCELLED,
        }:
            failed = run.with_status(
                RunStatus.FAILED,
                now_iso=now,
                error=state.failure_reason
                or {
                    "code": state.lifecycle.value,
                    "message": "Graph execution terminated.",
                },
            )
            await run_repo.update_status(
                failed, expected_status=RunStatus.RUNNING
            )

    # ------------------------------------------------------------------
    # V1 execution (legacy, kept for backward compat)
    # ------------------------------------------------------------------

    async def _execute_leased_item_v1(
        self,
        *,
        sess: AsyncSession,
        scheduler: ExecutionSchedulerPort,
        leased: LeasedItem,
        now_iso: str,
    ) -> None:
        """Execute via the V1 WorkflowExecutor + StepDispatcher.

        ``now_iso`` is threaded through from ``run_once()`` so tests
        using a fixed timestamp see consistent values across the run,
        its step-runs, and the queue-item completion timestamp. This
        matches the pre-refactor V1 worker behavior and preserves the
        invariant that a single ``run_once(now_iso=...)`` invocation
        stamps every write with the same instant.
        """
        run_repo = SqlRunRepository(sess)
        step_repo = SqlStepRunRepository(sess)

        execution_failed = False
        failure_reason: dict | None = None
        try:
            dispatcher = await self._resolve_dispatcher_v1(
                run_repo=run_repo,
                sess=sess,
                run_id=leased.run_id,
            )
            executor = WorkflowExecutor(
                run_repo=run_repo,
                step_run_repo=step_repo,
                workflow_loader=self._workflow_loader,
                dispatcher=dispatcher,
            )
            await executor.execute(
                leased.run_id,
                now_iso=now_iso,
            )
        except (LeaseLostError, ConcurrencyError):
            # Preserve lease-loss semantics for the caller.
            raise
        except Exception as exc:
            execution_failed = True
            failure_reason = {
                "code": "worker_execution_error",
                "message": str(exc)
                or "V1 executor raised unexpectedly.",
            }
            logger.exception(
                "run_worker.v1_execution_error",
                extra={
                    "run_id": leased.run_id,
                    "queue_item_id": leased.queue_item_id,
                },
            )

        if execution_failed:
            await self._report_failure(
                scheduler=scheduler,
                leased=leased,
                error=failure_reason
                or {
                    "code": "worker_execution_error",
                    "message": "Unknown execution failure.",
                },
                now_iso=now_iso,
            )
        else:
            await scheduler.complete(
                leased.queue_item_id,
                worker_id=self._worker_id,
                now_iso=now_iso,
            )

    async def _resolve_dispatcher_v1(
        self,
        *,
        run_repo: SqlRunRepository,
        sess: AsyncSession,
        run_id: str,
    ) -> StepDispatcher | None:
        """V1: resolve a StepDispatcher for ``run_id``."""
        if self._dispatcher is not None:
            return self._dispatcher

        if self._dispatcher_factory is None:
            return None

        run = await run_repo.get(run_id)
        if run is None:
            raise RuntimeError(
                f"Run {run_id!r} was leased but not found in the "
                f"runs table."
            )

        from omweb.automation.adapters.persistence.repositories.automation_repo import (
            SqlAutomationRepository,
        )

        automation_repo = SqlAutomationRepository(sess)
        automation = await automation_repo.get(run.automation_id)
        if automation is None:
            raise RuntimeError(
                f"Automation {run.automation_id!r} for run "
                f"{run_id!r} was not found (or is soft-deleted)."
            )

        return self._dispatcher_factory(run, automation, sess)

    # ------------------------------------------------------------------
    # Shared failure helpers
    # ------------------------------------------------------------------

    async def _fail_run_and_queue(
        self,
        *,
        run_repo: SqlRunRepository,
        run: Run,
        scheduler: ExecutionSchedulerPort,
        leased: LeasedItem,
        error: dict,
    ) -> None:
        """Fail a run and its queue item — terminal, no retry."""
        now = to_iso(self._clock.now())

        try:
            if run.status is RunStatus.RUNNING:
                failed = run.with_status(
                    RunStatus.FAILED, now_iso=now, error=error
                )
                await run_repo.update_status(
                    failed, expected_status=RunStatus.RUNNING
                )
            elif run.status is RunStatus.PENDING:
                running = run.with_status(
                    RunStatus.RUNNING, now_iso=now
                )
                await run_repo.update_status(
                    running, expected_status=RunStatus.PENDING
                )
                failed = running.with_status(
                    RunStatus.FAILED, now_iso=now, error=error
                )
                await run_repo.update_status(
                    failed, expected_status=RunStatus.RUNNING
                )
        except (ConcurrencyError, SQLAlchemyError):
            logger.exception(
                "run_worker.fail_run_update_error",
                extra={"run_id": run.id},
            )

        try:
            await scheduler.fail(
                leased.queue_item_id,
                worker_id=self._worker_id,
                error=error,
                now_iso=now,
                retry_after_seconds=0,
            )
        except (ConcurrencyError, SQLAlchemyError):
            logger.exception(
                "run_worker.fail_queue_update_error",
                extra={
                    "queue_item_id": leased.queue_item_id,
                    "worker_id": self._worker_id,
                },
            )

    async def _report_failure(
        self,
        *,
        scheduler: ExecutionSchedulerPort,
        leased: LeasedItem,
        error: dict,
        now_iso: str | None = None,
    ) -> None:
        """Report an unexpected failure with exponential backoff.

        ``leased.attempt`` is the queue's view of how many times
        this item has been leased; ``compute_backoff_seconds`` maps
        that to a delay. When ``attempt`` reaches the retry policy's
        max, the queue dead-letters the item.

        ``now_iso`` is optional. When supplied by the caller (e.g.
        ``_execute_leased_item_v1`` threading the run's fixed
        timestamp through), it is used for the queue write. When
        omitted (the V2 path, or unexpected exceptions in
        ``run_once`` itself), the worker's clock is consulted.
        """
        backoff = compute_backoff_seconds(
            _DEFAULT_RETRY, attempt=max(1, leased.attempt)
        )
        if now_iso is None:
            now_iso = to_iso(self._clock.now())
        try:
            await scheduler.fail(
                leased.queue_item_id,
                worker_id=self._worker_id,
                error=error,
                now_iso=now_iso,
                retry_after_seconds=int(backoff),
            )
        except (ConcurrencyError, SQLAlchemyError):
            # The lease is gone or the DB is unavailable. Nothing
            # we can do — log and move on. Recovery will pick up
            # the item when the lease expires.
            logger.exception(
                "run_worker.fail_report_error",
                extra={
                    "queue_item_id": leased.queue_item_id,
                    "worker_id": self._worker_id,
                    "backoff_seconds": backoff,
                },
            )

    async def _recover_expired_leases(self) -> None:
        """Sweep expired leases: dead-letter exhausted items,
        requeue the rest.
        """
        try:
            async with self._db_config.session_factory() as sess:
                scheduler = make_scheduler(sess)
                count = await scheduler.recover_expired_leases(
                    now_iso=to_iso(self._clock.now())
                )
                if count > 0:
                    logger.info(
                        "run_worker.recovered_expired_leases",
                        extra={
                            "worker_id": self._worker_id,
                            "count": count,
                        },
                    )
        except Exception:
            logger.exception(
                "run_worker.recovery_failed",
                extra={"worker_id": self._worker_id},
            )

    # ------------------------------------------------------------------
    # Automation lookup (V2 services)
    # ------------------------------------------------------------------

    async def _get_automation(
        self,
        *,
        sess: AsyncSession,
        automation_id: str,
    ) -> Automation | None:
        """Load the automation row for a run. Returns None if gone."""
        from omweb.automation.adapters.persistence.repositories.automation_repo import (
            SqlAutomationRepository,
        )
        automation_repo = SqlAutomationRepository(sess)
        return await automation_repo.get(automation_id)


__all__ = [
    "CredentialResolver",
    "DispatcherFactory",
    "RunWorker",
    "ServiceFactory",
]
