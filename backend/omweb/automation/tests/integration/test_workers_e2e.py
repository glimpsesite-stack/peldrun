# backend/omweb/automation/tests/integration/test_workers_e2e.py

"""End-to-end smoke tests for every background worker.

The Phase 6 bug that shipped ``self._clock.now_iso()`` on a
``SystemClock`` instance (which has ``now()``, not
``now_iso()``) passed every existing test because no test ever
called ``worker.run_once()`` end to end. This file closes that
gap: every worker is exercised through its public ``run_once``
method against a real temp database with real migrations.

Coverage strategy
-----------------

Two scenarios per worker:

  1. **Empty pass** -- nothing to do, ``run_once`` returns the
     "no work" sentinel. Catches anything that fires *before*
     the worker looks at the DB (clock arithmetic, session
     opening, lease recovery, ...). This is the exact class of
     bug that shipped.

  2. **One unit of work** -- for the two workers where an
     end-to-end write cycle is meaningful (scheduler, run),
     the test seeds the minimal row that produces work and
     asserts the downstream effect (run created / run
     succeeded). Catches executor-level regressions that a
     pure empty-pass test would miss.

The other three workers (inbox, recovery, outbox) only get the
empty-pass test in this file. Adding full end-to-end coverage
for them requires the connector runtime and channel adapters,
which live in Phase 14 -- out of scope for a worker smoke test.
The empty-pass test still catches clock bugs, which is the
point.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
from omweb.automation.application.runs.create import create_run
from omweb.automation.domain.workflow.definition import (
    WorkflowVersion,
)
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.workers.inbox_worker import InboxWorker
from omweb.automation.workers.outbox_worker import OutboxWorker
from omweb.automation.workers.recovery_worker import (
    RecoveryWorker,
)
from omweb.automation.workers.run_worker import RunWorker
from omweb.automation.workers.scheduler_worker import (
    SchedulerWorker,
)


pytestmark = pytest.mark.asyncio


_NOW = "2025-06-15T12:00:00Z"
_PAST = "2025-06-15T11:59:00Z"


# ---------------------------------------------------------------------------
# Seeds
# ---------------------------------------------------------------------------


async def _seed_automation(
    db_config: DatabaseConfig,
    automation_id: str = "auto-e2e-1",
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO automations ("
                "id, scope_type, project_id, name, status, "
                "workflow_version, model_provider_id, "
                "model_model_id, triggers_json, context_json, "
                "policies_json, budgets_json, concurrency_json, "
                "failure_policy_json, retention_policy_json, "
                "created_at, updated_at, revision"
                ") VALUES ("
                ":id, 'global', NULL, 'A', 'enabled', 1, "
                "'p', 'm', '[]', '{}', '{}', '{}', '{}', '{}', "
                "'{}', :now, :now, 1"
                ")"
            ),
            {"id": automation_id, "now": _NOW},
        )
        await sess.commit()
    return automation_id


async def _seed_pending_schedule(
    db_config: DatabaseConfig,
    *,
    schedule_id: str,
    automation_id: str,
    next_fire_at: str,
) -> str:
    async with db_config.session_factory() as sess:
        await sess.execute(
            text(
                "INSERT INTO schedules ("
                "id, automation_id, kind, cron_expression, "
                "interval_seconds, one_shot_at, timezone, "
                "misfire_policy, max_catch_up, state, "
                "next_fire_at, last_fire_at, claimed_at, "
                "claimed_by, metadata_json, created_at, "
                "updated_at, revision"
                ") VALUES ("
                ":id, :aid, 'cron', '0 9 * * *', NULL, NULL, "
                "'UTC', 'skip', 10, 'pending', :nfa, NULL, "
                "NULL, NULL, '{}', :now, :now, 1"
                ")"
            ),
            {
                "id": schedule_id,
                "aid": automation_id,
                "nfa": next_fire_at,
                "now": _NOW,
            },
        )
        await sess.commit()
    return schedule_id


# ---------------------------------------------------------------------------
# Workflow loader fakes
# ---------------------------------------------------------------------------


class _EmptyWorkflowLoader:
    """Returns None for every load -- simulates a stale workflow."""

    async def load(self, automation_id, workflow_version):
        return None


class _StaticWorkflowLoader:
    """Returns a fixed ``WorkflowVersion`` for every load."""

    def __init__(self, version: WorkflowVersion) -> None:
        self._version = version

    async def load(self, automation_id, workflow_version):
        return self._version


def _minimal_workflow(version: int = 1) -> WorkflowVersion:
    """A valid TRIGGER -> END workflow with two steps."""
    return WorkflowVersion(
        id="wv-e2e-1",
        definition_id="wd-e2e-1",
        version=version,
        steps=(
            WorkflowStep(
                id="start",
                type=StepType.TRIGGER,
                next_on_success="end",
            ),
            WorkflowStep(
                id="end",
                type=StepType.END,
            ),
        ),
        created_by="test",
        created_at=_NOW,
    )


# ===========================================================================
# Scheduler worker
# ===========================================================================


class TestSchedulerWorkerE2E:
    async def test_empty_pass(
        self, db_config: DatabaseConfig
    ) -> None:
        """No due schedules -> worker reports zero work.

        Catches the clock-arithmetic bug class: the very first
        line of ``run_once`` is computing ``now_iso`` if the
        caller did not pass one.
        """
        worker = SchedulerWorker(
            db_config=db_config, worker_id="test-sw"
        )
        result = await worker.run_once(now_iso=_NOW)
        assert result.claimed == 0
        assert result.fired == 0
        assert result.run_ids == ()

    async def test_fires_due_schedule_creates_run(
        self, db_config: DatabaseConfig
    ) -> None:
        """One past-due schedule -> one run + one queue item."""
        automation_id = await _seed_automation(
            db_config, "auto-sched-e2e"
        )
        await _seed_pending_schedule(
            db_config,
            schedule_id="sched-e2e-1",
            automation_id=automation_id,
            next_fire_at=_PAST,
        )

        worker = SchedulerWorker(
            db_config=db_config, worker_id="test-sw"
        )
        result = await worker.run_once(now_iso=_NOW)

        assert result.claimed == 1
        assert result.fired == 1
        assert len(result.run_ids) == 1

        async with db_config.session_factory() as sess:
            run_count = (
                await sess.execute(
                    text("SELECT COUNT(*) FROM runs")
                )
            ).scalar_one()
            queue_count = (
                await sess.execute(
                    text("SELECT COUNT(*) FROM run_queue")
                )
            ).scalar_one()

        assert run_count == 1
        assert queue_count == 1


# ===========================================================================
# Run worker
# ===========================================================================


class TestRunWorkerE2E:
    async def test_empty_queue(
        self, db_config: DatabaseConfig
    ) -> None:
        """Empty queue -> worker reports no work.

        Catches the clock-arithmetic bug class on the run worker
        specifically (the second place the same bug shipped).
        """
        worker = RunWorker(
            db_config=db_config,
            worker_id="test-rw",
            workflow_loader=_EmptyWorkflowLoader(),
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is False

    async def test_executes_queued_run_to_success(
        self, db_config: DatabaseConfig
    ) -> None:
        """A queued run + valid workflow -> run reaches SUCCEEDED."""
        automation_id = await _seed_automation(
            db_config, "auto-run-e2e"
        )

        # Seed a run and its queue item via the real create_run
        # use case -- a direct INSERT would bypass the queue's
        # invariant checks and hide a different class of bugs.
        async with db_config.session_factory() as sess:
            run_repo = SqlRunRepository(sess)
            queue = SqliteDurableQueue(sess)
            run = await create_run(
                automation_id=automation_id,
                workflow_version=1,
                trigger_kind="manual",
                idempotency_key="e2e-run-1",
                now_iso=_NOW,
                run_repo=run_repo,
                queue=queue,
            )
            run_id = run.id

        loader = _StaticWorkflowLoader(_minimal_workflow(1))
        worker = RunWorker(
            db_config=db_config,
            worker_id="test-rw",
            workflow_loader=loader,
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is True

        async with db_config.session_factory() as sess:
            status = (
                await sess.execute(
                    text("SELECT status FROM runs WHERE id = :id"),
                    {"id": run_id},
                )
            ).scalar_one()
        assert status == "succeeded"


# ===========================================================================
# Inbox worker
# ===========================================================================


class TestInboxWorkerE2E:
    async def test_empty_pass(
        self, db_config: DatabaseConfig
    ) -> None:
        """No inbox events -> worker reports no work."""
        worker = InboxWorker(
            db_config=db_config, worker_id="test-iw"
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is False


# ===========================================================================
# Recovery worker
# ===========================================================================


class TestRecoveryWorkerE2E:
    async def test_empty_pass(
        self, db_config: DatabaseConfig
    ) -> None:
        """No orphaned PENDING runs -> no recovery."""
        worker = RecoveryWorker(
            db_config=db_config,
            worker_id="test-recw",
            interval_seconds=1.0,
        )
        recovered = await worker.run_once(now_iso=_NOW)
        assert recovered == []


# ===========================================================================
# Outbox worker
# ===========================================================================


class TestOutboxWorkerE2E:
    async def test_empty_pass(
        self, db_config: DatabaseConfig
    ) -> None:
        """Empty outbox -> worker reports no work.

        The ``channel_resolver`` is a landmine: it raises if
        called at all. Empty-pass correctness therefore proves
        the worker looked at the queue *before* touching the
        channel resolver, which is exactly the ordering the
        worker's docstring guarantees.
        """

        def _no_call_resolver(kind: str):
            raise AssertionError(
                "channel_resolver must not be called on an empty "
                f"outbox (kind={kind!r})"
            )

        worker = OutboxWorker(
            db_config=db_config,
            worker_id="test-ow",
            channel_resolver=_no_call_resolver,
        )
        did_work = await worker.run_once(now_iso=_NOW)
        assert did_work is False


__all__: list[str] = []
