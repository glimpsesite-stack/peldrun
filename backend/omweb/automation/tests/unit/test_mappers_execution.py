# backend/omweb/automation/tests/unit/test_mappers_execution.py

"""Round-trip tests for the Run and StepRun mappers.

Follows the same pattern established in test_mappers_roundtrip.py and
test_mappers_workflow.py: every mapper must be a structural bijection
on domain -> orm -> domain, and every field the mapper writes must
exist as an ORM column (hasattr checks catch model <-> mapper drift
before it reaches production -- see docs/incidents/phase2e.md).

No database, no async, no fixtures beyond plain pytest.
"""

from __future__ import annotations

import pytest

from omweb.automation.adapters.persistence.mappers.run_mapper import (
    run_to_domain,
    run_to_orm,
)
from omweb.automation.adapters.persistence.mappers.step_run_mapper import (
    step_run_to_domain,
    step_run_to_orm,
)
from omweb.automation.domain.automation.status import (
    RunStatus,
    StepRunStatus,
)
from omweb.automation.domain.execution.run import Run, new_run
from omweb.automation.domain.execution.step_run import (
    StepRun,
    new_step_run,
)


_NOW = "2025-01-01T10:00:00Z"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_run(**overrides) -> Run:
    base: dict = dict(
        automation_id="auto-1",
        workflow_version=3,
        trigger_kind="manual",
        idempotency_key="run-key-" + "a" * 56,
        now_iso=_NOW,
    )
    base.update(overrides)
    return new_run(**base)


def _make_step_run(**overrides) -> StepRun:
    base: dict = dict(
        run_id="run-1",
        step_id="classify",
        attempt=1,
        idempotency_key="step-key-" + "b" * 55,
        now_iso=_NOW,
    )
    base.update(overrides)
    return new_step_run(**base)


# ---------------------------------------------------------------------------
# Run mapper
# ---------------------------------------------------------------------------


class TestRunMapper:
    def test_roundtrip_pending_manual(self) -> None:
        original = _make_run()
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)

        assert recovered.id == original.id
        assert recovered.automation_id == original.automation_id
        assert recovered.workflow_version == original.workflow_version
        assert recovered.status is RunStatus.PENDING
        assert recovered.trigger_kind == "manual"
        assert recovered.idempotency_key == original.idempotency_key
        assert recovered.input_payload == {}
        assert recovered.output_payload is None
        assert recovered.error is None
        assert recovered.started_at is None
        assert recovered.finished_at is None

    def test_roundtrip_running_with_started_at(self) -> None:
        original = _make_run().with_status(
            RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)
        assert recovered.status is RunStatus.RUNNING
        assert recovered.started_at == "2025-01-01T10:00:05Z"

    def test_roundtrip_succeeded_with_output(self) -> None:
        original = (
            _make_run()
            .with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
            )
            .with_status(
                RunStatus.SUCCEEDED,
                now_iso="2025-01-01T10:00:10Z",
                output_payload={"answer": 42},
            )
        )
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)
        assert recovered.status is RunStatus.SUCCEEDED
        assert recovered.output_payload == {"answer": 42}
        assert recovered.finished_at == "2025-01-01T10:00:10Z"

    def test_roundtrip_failed_with_error(self) -> None:
        original = (
            _make_run()
            .with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
            )
            .with_status(
                RunStatus.FAILED,
                now_iso="2025-01-01T10:00:10Z",
                error={"code": "provider_unavailable"},
            )
        )
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)
        assert recovered.status is RunStatus.FAILED
        assert recovered.error == {"code": "provider_unavailable"}

    def test_roundtrip_scheduled(self) -> None:
        original = _make_run(
            trigger_kind="schedule",
            scheduled_for="2025-01-01T09:00:00Z",
        )
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)
        assert recovered.trigger_kind == "schedule"
        assert recovered.scheduled_for == "2025-01-01T09:00:00Z"
        assert recovered.is_scheduled is True

    def test_roundtrip_event_triggered(self) -> None:
        original = _make_run(
            trigger_kind="event",
            trigger_event_id="event-42",
        )
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)
        assert recovered.trigger_kind == "event"
        assert recovered.trigger_event_id == "event-42"

    def test_roundtrip_project_scoped(self) -> None:
        original = _make_run(project_id="proj-42")
        orm = run_to_orm(original)
        recovered = run_to_domain(orm)
        assert recovered.project_id == "proj-42"

    def test_orm_has_all_expected_columns(self) -> None:
        """Guard against model <-> mapper drift."""
        original = _make_run(project_id="proj-42")
        orm = run_to_orm(original)
        expected_attrs = [
            "id",
            "automation_id",
            "project_id",
            "workflow_version",
            "status",
            "trigger_kind",
            "trigger_event_id",
            "scheduled_for",
            "idempotency_key",
            "input_payload_json",
            "output_payload_json",
            "error_json",
            "started_at",
            "finished_at",
            "created_at",
            "updated_at",
        ]
        for attr in expected_attrs:
            assert hasattr(orm, attr), (
                f"RunModel missing column '{attr}' "
                f"referenced by run_mapper"
            )


# ---------------------------------------------------------------------------
# StepRun mapper
# ---------------------------------------------------------------------------


class TestStepRunMapper:
    def test_roundtrip_pending(self) -> None:
        original = _make_step_run()
        orm = step_run_to_orm(original)
        recovered = step_run_to_domain(orm)

        assert recovered.id == original.id
        assert recovered.run_id == "run-1"
        assert recovered.step_id == "classify"
        assert recovered.attempt == 1
        assert recovered.status is StepRunStatus.PENDING
        assert recovered.duration_ms is None
        assert recovered.token_usage is None
        assert recovered.context_references == ()

    def test_roundtrip_running(self) -> None:
        original = _make_step_run().with_status(
            StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        orm = step_run_to_orm(original)
        recovered = step_run_to_domain(orm)
        assert recovered.status is StepRunStatus.RUNNING
        assert recovered.started_at == "2025-01-01T10:00:05Z"

    def test_roundtrip_succeeded_with_token_usage(self) -> None:
        original = (
            _make_step_run()
            .with_status(
                StepRunStatus.RUNNING,
                now_iso="2025-01-01T10:00:00Z",
            )
            .with_status(
                StepRunStatus.SUCCEEDED,
                now_iso="2025-01-01T10:00:01.500Z",
                output_payload={"result": "ok"},
                token_usage={"input": 120, "output": 40},
            )
        )
        orm = step_run_to_orm(original)
        recovered = step_run_to_domain(orm)
        assert recovered.status is StepRunStatus.SUCCEEDED
        assert recovered.output_payload == {"result": "ok"}
        assert recovered.token_usage == {"input": 120, "output": 40}
        assert recovered.duration_ms == 1500

    def test_roundtrip_failed_with_error(self) -> None:
        original = (
            _make_step_run()
            .with_status(
                StepRunStatus.RUNNING,
                now_iso="2025-01-01T10:00:00Z",
            )
            .with_status(
                StepRunStatus.FAILED,
                now_iso="2025-01-01T10:00:05Z",
                error={"code": "timeout"},
            )
        )
        orm = step_run_to_orm(original)
        recovered = step_run_to_domain(orm)
        assert recovered.status is StepRunStatus.FAILED
        assert recovered.error == {"code": "timeout"}

    def test_roundtrip_with_context_references(self) -> None:
        original = _make_step_run(
            input_payload={"query": "how do I return an item?"},
        ).with_status(
            StepRunStatus.RUNNING,
            now_iso="2025-01-01T10:00:00Z",
            context_references=(
                {
                    "source_type": "project_knowledge",
                    "source_id": "doc-1",
                    "chunk_id": "chunk-3",
                },
                {
                    "source_type": "notebook",
                    "source_id": "nb-2",
                    "chunk_id": None,
                },
            ),
        )
        orm = step_run_to_orm(original)
        recovered = step_run_to_domain(orm)
        assert recovered.context_references == (
            {
                "source_type": "project_knowledge",
                "source_id": "doc-1",
                "chunk_id": "chunk-3",
            },
            {
                "source_type": "notebook",
                "source_id": "nb-2",
                "chunk_id": None,
            },
        )

    def test_attempt_distinct_roundtrip(self) -> None:
        """Attempts 1, 2, 3 produce distinct ORM rows."""
        attempts = [
            _make_step_run(
                attempt=n,
                idempotency_key=f"step-key-attempt-{n}",
            )
            for n in (1, 2, 3)
        ]
        orms = [step_run_to_orm(s) for s in attempts]
        assert len({o.attempt for o in orms}) == 3
        assert len({o.idempotency_key for o in orms}) == 3
        for orm, attempt in zip(orms, attempts):
            recovered = step_run_to_domain(orm)
            assert recovered.attempt == attempt.attempt

    def test_orm_has_all_expected_columns(self) -> None:
        """Guard against model <-> mapper drift."""
        original = _make_step_run()
        orm = step_run_to_orm(original)
        expected_attrs = [
            "id",
            "run_id",
            "step_id",
            "attempt",
            "status",
            "idempotency_key",
            "input_payload_json",
            "output_payload_json",
            "error_json",
            "started_at",
            "finished_at",
            "duration_ms",
            "token_usage_json",
            "context_references_json",
            "created_at",
            "updated_at",
        ]
        for attr in expected_attrs:
            assert hasattr(orm, attr), (
                f"RunStepModel missing column '{attr}' "
                f"referenced by step_run_mapper"
            )

    def test_canonical_json_deterministic(self) -> None:
        """Two runs with same payloads must serialise identically."""
        run_a = _make_run(input_payload={"b": 2, "a": 1})
        run_b = _make_run(input_payload={"a": 1, "b": 2})
        orm_a = run_to_orm(run_a)
        orm_b = run_to_orm(run_b)
        assert orm_a.input_payload_json == orm_b.input_payload_json
