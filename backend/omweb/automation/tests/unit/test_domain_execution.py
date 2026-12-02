# backend/omweb/automation/tests/unit/test_domain_execution.py

"""Unit tests for Run and StepRun domain entities and the state machine.

These tests lock the behaviour of the pure domain layer BEFORE the ORM
layer is written (Phase 2E). If a test in this file breaks, the schema
design in Phase 2E/2F/2G must be re-examined -- the domain is the
source of truth, the ORM is a projection of it.

No database, no async, no fixtures beyond plain pytest.
"""

from __future__ import annotations

import pytest

from omweb.automation.domain.automation.status import (
    RunStatus,
    StepRunStatus,
)
from omweb.automation.domain.execution.run import Run, new_run
from omweb.automation.domain.execution.state import (
    ALLOWED_RUN_TRANSITIONS,
    ALLOWED_STEP_TRANSITIONS,
    RUN_TERMINAL_STATES,
    STEP_TERMINAL_STATES,
    assert_run_transition,
    assert_step_transition,
    is_run_terminal,
    is_step_terminal,
)
from omweb.automation.domain.execution.step_run import (
    StepRun,
    new_step_run,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_run(**overrides) -> Run:
    base = dict(
        automation_id="auto-1",
        workflow_version=3,
        trigger_kind="manual",
        idempotency_key="run-idem-1",
        now_iso="2025-01-01T10:00:00Z",
    )
    base.update(overrides)
    return new_run(**base)


def _make_step_run(**overrides) -> StepRun:
    base = dict(
        run_id="run-1",
        step_id="classify",
        attempt=1,
        idempotency_key="step-idem-1",
        now_iso="2025-01-01T10:00:00Z",
    )
    base.update(overrides)
    return new_step_run(**base)


# ---------------------------------------------------------------------------
# Run construction
# ---------------------------------------------------------------------------


class TestRunConstruction:
    def test_new_run_starts_pending(self) -> None:
        r = _make_run()
        assert r.status is RunStatus.PENDING
        assert r.id
        assert r.created_at == r.updated_at == "2025-01-01T10:00:00Z"
        assert r.started_at is None
        assert r.finished_at is None
        assert r.output_payload is None
        assert r.error is None

    def test_new_run_requires_automation_id(self) -> None:
        with pytest.raises(ValidationError, match="automation_id"):
            _make_run(automation_id="")

    def test_new_run_requires_positive_workflow_version(self) -> None:
        with pytest.raises(ValidationError, match="workflow_version"):
            _make_run(workflow_version=0)

    def test_new_run_requires_trigger_kind(self) -> None:
        with pytest.raises(ValidationError, match="trigger_kind"):
            _make_run(trigger_kind="")

    def test_new_run_requires_idempotency_key(self) -> None:
        with pytest.raises(ValidationError, match="idempotency_key"):
            _make_run(idempotency_key="")

    def test_scheduled_for_requires_schedule_trigger(self) -> None:
        with pytest.raises(ValidationError, match="scheduled_for"):
            _make_run(
                trigger_kind="manual",
                scheduled_for="2025-01-01T09:00:00Z",
            )

    def test_scheduled_for_accepted_with_schedule_trigger(self) -> None:
        r = _make_run(
            trigger_kind="schedule",
            scheduled_for="2025-01-01T09:00:00Z",
        )
        assert r.scheduled_for == "2025-01-01T09:00:00Z"
        assert r.is_scheduled is True


# ---------------------------------------------------------------------------
# Run transitions
# ---------------------------------------------------------------------------


class TestRunTransitions:
    def test_pending_to_running_sets_started_at(self) -> None:
        r = _make_run()
        r2 = r.with_status(
            RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        assert r2.status is RunStatus.RUNNING
        assert r2.started_at == "2025-01-01T10:00:05Z"
        assert r2.finished_at is None
        assert r2.updated_at == "2025-01-01T10:00:05Z"

    def test_running_to_succeeded_sets_finished_at(self) -> None:
        r = _make_run().with_status(
            RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        r2 = r.with_status(
            RunStatus.SUCCEEDED, now_iso="2025-01-01T10:00:10Z"
        )
        assert r2.finished_at == "2025-01-01T10:00:10Z"
        assert r2.is_terminal is True

    def test_running_to_waiting_approval(self) -> None:
        r = _make_run().with_status(
            RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        r2 = r.with_status(
            RunStatus.WAITING_APPROVAL, now_iso="2025-01-01T10:00:06Z"
        )
        assert r2.status is RunStatus.WAITING_APPROVAL
        assert r2.is_terminal is False

    def test_waiting_to_running_preserves_started_at(self) -> None:
        r = (
            _make_run()
            .with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
            )
            .with_status(
                RunStatus.WAITING_APPROVAL,
                now_iso="2025-01-01T10:00:06Z",
            )
            .with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:20Z"
            )
        )
        assert r.started_at == "2025-01-01T10:00:05Z"

    def test_pending_directly_to_succeeded_is_rejected(self) -> None:
        r = _make_run()
        with pytest.raises(ValidationError, match="transition"):
            r.with_status(
                RunStatus.SUCCEEDED, now_iso="2025-01-01T10:00:05Z"
            )

    def test_terminal_state_rejects_further_transition(self) -> None:
        r = (
            _make_run()
            .with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
            )
            .with_status(
                RunStatus.SUCCEEDED, now_iso="2025-01-01T10:00:10Z"
            )
        )
        with pytest.raises(ValidationError, match="transition"):
            r.with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:15Z"
            )

    def test_original_unchanged_after_transition(self) -> None:
        r = _make_run()
        _ = r.with_status(
            RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        # Original is a frozen dataclass; every field must be intact.
        assert r.status is RunStatus.PENDING
        assert r.updated_at == "2025-01-01T10:00:00Z"
        assert r.started_at is None

    def test_output_payload_carried_on_succeeded(self) -> None:
        r = (
            _make_run()
            .with_status(
                RunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
            )
            .with_status(
                RunStatus.SUCCEEDED,
                now_iso="2025-01-01T10:00:10Z",
                output_payload={"answer": "42"},
            )
        )
        assert r.output_payload == {"answer": "42"}

    def test_error_payload_carried_on_failed(self) -> None:
        r = (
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
        assert r.error == {"code": "provider_unavailable"}


# ---------------------------------------------------------------------------
# StepRun construction + transitions
# ---------------------------------------------------------------------------


class TestStepRun:
    def test_new_step_run_pending(self) -> None:
        s = _make_step_run()
        assert s.status is StepRunStatus.PENDING
        assert s.attempt == 1
        assert s.started_at is None
        assert s.finished_at is None
        assert s.duration_ms is None
        assert s.token_usage is None

    def test_step_run_attempt_must_be_positive(self) -> None:
        with pytest.raises(ValidationError, match="attempt"):
            _make_step_run(attempt=0)

    def test_step_run_requires_run_id(self) -> None:
        with pytest.raises(ValidationError, match="run_id"):
            _make_step_run(run_id="")

    def test_step_run_requires_step_id(self) -> None:
        with pytest.raises(ValidationError, match="step_id"):
            _make_step_run(step_id="")

    def test_step_run_running_to_succeeded_computes_duration(self) -> None:
        s = _make_step_run().with_status(
            StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:00Z"
        )
        s2 = s.with_status(
            StepRunStatus.SUCCEEDED,
            now_iso="2025-01-01T10:00:01.500Z",
        )
        assert s2.duration_ms == 1500
        assert s2.finished_at == "2025-01-01T10:00:01.500Z"

    def test_step_run_no_duration_without_started_at(self) -> None:
        # PENDING -> SKIPPED is allowed; started_at is never set, so
        # duration_ms must remain None (the caller may surface that
        # ambiguity; the entity does not invent a zero).
        s = _make_step_run()
        s2 = s.with_status(
            StepRunStatus.SKIPPED, now_iso="2025-01-01T10:00:01Z"
        )
        assert s2.duration_ms is None

    def test_step_run_failed_can_retry(self) -> None:
        s = _make_step_run().with_status(
            StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:00Z"
        )
        s2 = s.with_status(
            StepRunStatus.FAILED, now_iso="2025-01-01T10:00:01Z"
        )
        # FAILED is not terminal for steps (retry path back to RUNNING).
        assert s2.is_terminal is False
        s3 = s2.with_status(
            StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:05Z"
        )
        assert s3.status is StepRunStatus.RUNNING

    def test_step_run_terminal_rejects_further(self) -> None:
        s = (
            _make_step_run()
            .with_status(
                StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:00Z"
            )
            .with_status(
                StepRunStatus.SUCCEEDED, now_iso="2025-01-01T10:00:01Z"
            )
        )
        with pytest.raises(ValidationError, match="transition"):
            s.with_status(
                StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:02Z"
            )

    def test_step_run_token_usage_attached(self) -> None:
        s = (
            _make_step_run()
            .with_status(
                StepRunStatus.RUNNING, now_iso="2025-01-01T10:00:00Z"
            )
            .with_status(
                StepRunStatus.SUCCEEDED,
                now_iso="2025-01-01T10:00:01Z",
                output_payload={"result": "ok"},
                token_usage={"input": 120, "output": 40},
            )
        )
        assert s.token_usage == {"input": 120, "output": 40}


# ---------------------------------------------------------------------------
# State machine tables (exhaustiveness)
# ---------------------------------------------------------------------------


class TestStateTables:
    def test_every_run_status_appears_in_transition_map(self) -> None:
        for status in RunStatus:
            assert status in ALLOWED_RUN_TRANSITIONS, (
                f"RunStatus.{status.name} missing from "
                f"ALLOWED_RUN_TRANSITIONS"
            )

    def test_every_step_status_appears_in_transition_map(self) -> None:
        for status in StepRunStatus:
            assert status in ALLOWED_STEP_TRANSITIONS, (
                f"StepRunStatus.{status.name} missing from "
                f"ALLOWED_STEP_TRANSITIONS"
            )

    def test_run_terminal_states_have_no_outgoing_transitions(self) -> None:
        for status in RUN_TERMINAL_STATES:
            assert ALLOWED_RUN_TRANSITIONS[status] == frozenset()

    def test_step_terminal_states_have_no_outgoing_transitions(self) -> None:
        for status in STEP_TERMINAL_STATES:
            assert ALLOWED_STEP_TRANSITIONS[status] == frozenset()

    def test_is_run_terminal(self) -> None:
        assert is_run_terminal(RunStatus.SUCCEEDED)
        assert is_run_terminal(RunStatus.FAILED)
        assert is_run_terminal(RunStatus.CANCELLED)
        assert not is_run_terminal(RunStatus.RUNNING)
        assert not is_run_terminal(RunStatus.WAITING_APPROVAL)
        assert not is_run_terminal(RunStatus.WAITING_DELAY)
        assert not is_run_terminal(RunStatus.PENDING)

    def test_is_step_terminal(self) -> None:
        assert is_step_terminal(StepRunStatus.SUCCEEDED)
        assert is_step_terminal(StepRunStatus.SKIPPED)
        assert not is_step_terminal(StepRunStatus.FAILED)
        assert not is_step_terminal(StepRunStatus.RUNNING)
        assert not is_step_terminal(StepRunStatus.WAITING)
        assert not is_step_terminal(StepRunStatus.PENDING)

    def test_assert_run_transition_raises_on_invalid(self) -> None:
        with pytest.raises(ValidationError):
            assert_run_transition(RunStatus.PENDING, RunStatus.SUCCEEDED)

    def test_assert_run_transition_accepts_valid(self) -> None:
        # No exception expected.
        assert_run_transition(RunStatus.PENDING, RunStatus.RUNNING)
        assert_run_transition(RunStatus.RUNNING, RunStatus.SUCCEEDED)

    def test_assert_step_transition_raises_on_invalid(self) -> None:
        with pytest.raises(ValidationError):
            assert_step_transition(
                StepRunStatus.SUCCEEDED, StepRunStatus.RUNNING
            )

    def test_assert_step_transition_accepts_valid(self) -> None:
        assert_step_transition(StepRunStatus.PENDING, StepRunStatus.RUNNING)
        assert_step_transition(
            StepRunStatus.RUNNING, StepRunStatus.WAITING
        )
        assert_step_transition(StepRunStatus.FAILED, StepRunStatus.RUNNING)
