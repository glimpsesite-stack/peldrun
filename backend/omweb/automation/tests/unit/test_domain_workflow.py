# backend/omweb/automation/tests/unit/test_domain_workflow.py

"""Unit tests for WorkflowStep / WorkflowDefinition / WorkflowVersion.

Locks the validation contract BEFORE the ORM tables exist. Every
invariant asserted here becomes a NOT NULL / UNIQUE / CHECK
constraint (or an explicit mapper-level guard) in Phase 2E batch 2,
so a regression in either layer surfaces immediately.

No async, no DB, no fixtures beyond plain pytest.
"""

from __future__ import annotations

import pytest

from omweb.automation.domain.workflow.definition import (
    WorkflowDefinition,
    WorkflowVersion,
    new_workflow_definition,
    new_workflow_version,
)
from omweb.automation.domain.workflow.step import (
    RetryPolicy,
    StepType,
    V1_STEP_TYPES,
    WorkflowStep,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_step(**overrides) -> WorkflowStep:
    base: dict = dict(
        id="classify",
        type=StepType.AI_TASK,
        output_schema={"type": "object"},
    )
    base.update(overrides)
    return WorkflowStep(**base)


def _end_step(step_id: str = "done") -> WorkflowStep:
    return WorkflowStep(id=step_id, type=StepType.END)


def _make_definition() -> WorkflowDefinition:
    return new_workflow_definition(
        automation_id="auto-1",
        name="daily-news",
        now_iso="2025-01-01T10:00:00Z",
    )


# ---------------------------------------------------------------------------
# RetryPolicy validation
# ---------------------------------------------------------------------------


class TestRetryPolicy:
    def test_defaults(self) -> None:
        p = RetryPolicy()
        assert p.max_attempts == 1
        assert p.initial_backoff_seconds == 1.0
        assert p.backoff_multiplier == 2.0
        assert p.max_backoff_seconds == 60.0

    def test_max_attempts_must_be_positive(self) -> None:
        with pytest.raises(ValidationError, match="max_attempts"):
            RetryPolicy(max_attempts=0)

    def test_initial_backoff_must_be_non_negative(self) -> None:
        with pytest.raises(
            ValidationError, match="initial_backoff_seconds"
        ):
            RetryPolicy(initial_backoff_seconds=-1.0)

    def test_backoff_multiplier_must_be_at_least_one(self) -> None:
        with pytest.raises(ValidationError, match="backoff_multiplier"):
            RetryPolicy(backoff_multiplier=0.5)

    def test_max_backoff_must_cover_initial(self) -> None:
        with pytest.raises(ValidationError, match="max_backoff_seconds"):
            RetryPolicy(
                initial_backoff_seconds=10.0,
                max_backoff_seconds=5.0,
            )


# ---------------------------------------------------------------------------
# WorkflowStep validation
# ---------------------------------------------------------------------------


class TestWorkflowStep:
    def test_ai_task_requires_output_schema(self) -> None:
        with pytest.raises(ValidationError, match="output_schema"):
            WorkflowStep(id="ai", type=StepType.AI_TASK)

    def test_action_requires_permission(self) -> None:
        with pytest.raises(ValidationError, match="permission"):
            WorkflowStep(id="act", type=StepType.ACTION)

    def test_condition_requires_branches(self) -> None:
        with pytest.raises(ValidationError, match="branches"):
            WorkflowStep(id="cond", type=StepType.CONDITION)

    def test_end_must_not_declare_transitions(self) -> None:
        with pytest.raises(ValidationError, match="transitions"):
            WorkflowStep(
                id="done",
                type=StepType.END,
                next_on_success="other",
            )

    def test_end_must_not_declare_branches(self) -> None:
        with pytest.raises(ValidationError, match="transitions"):
            WorkflowStep(
                id="done",
                type=StepType.END,
                branches={"x": "y"},
            )

    def test_id_required(self) -> None:
        with pytest.raises(ValidationError, match="id"):
            WorkflowStep(id="", type=StepType.TRIGGER)

    def test_timeout_must_be_positive(self) -> None:
        with pytest.raises(ValidationError, match="timeout_seconds"):
            _make_step(timeout_seconds=0)

    def test_is_terminal_true_only_for_end(self) -> None:
        assert _end_step().is_terminal is True
        assert _make_step().is_terminal is False
        assert WorkflowStep(
            id="t", type=StepType.TRIGGER
        ).is_terminal is False

    def test_outgoing_targets_includes_all_transitions(self) -> None:
        step = WorkflowStep(
            id="cond",
            type=StepType.CONDITION,
            branches={"yes": "send", "no": "skip"},
            next_on_success="done",
            next_on_failure="error",
        )
        targets = step.outgoing_targets()
        assert targets == {"send", "skip", "done", "error"}

    def test_outgoing_targets_empty_for_end(self) -> None:
        assert _end_step().outgoing_targets() == set()

    def test_v1_step_types_contains_eight_core_types(self) -> None:
        # Lock the V1 set: growing it is a deliberate act, not an
        # accident during refactor.
        assert V1_STEP_TYPES == frozenset(
            {
                StepType.TRIGGER,
                StepType.AI_TASK,
                StepType.ACTION,
                StepType.CONDITION,
                StepType.TRANSFORM,
                StepType.DELAY,
                StepType.APPROVAL,
                StepType.END,
            }
        )


# ---------------------------------------------------------------------------
# WorkflowDefinition
# ---------------------------------------------------------------------------


class TestWorkflowDefinition:
    def test_new_definition_starts_version_1(self) -> None:
        d = _make_definition()
        assert d.current_version == 1
        assert d.created_at == d.updated_at == "2025-01-01T10:00:00Z"
        assert d.id

    def test_name_required(self) -> None:
        with pytest.raises(ValidationError, match="name"):
            new_workflow_definition(
                automation_id="a1", name="", now_iso="2025-01-01T10:00:00Z"
            )

    def test_name_whitespace_only_rejected(self) -> None:
        with pytest.raises(ValidationError, match="name"):
            new_workflow_definition(
                automation_id="a1",
                name="   ",
                now_iso="2025-01-01T10:00:00Z",
            )

    def test_current_version_must_be_positive(self) -> None:
        with pytest.raises(ValidationError, match="current_version"):
            WorkflowDefinition(
                id="wf-1",
                automation_id="a1",
                name="x",
                current_version=0,
                created_at="2025-01-01T10:00:00Z",
                updated_at="2025-01-01T10:00:00Z",
            )


# ---------------------------------------------------------------------------
# WorkflowVersion
# ---------------------------------------------------------------------------


class TestWorkflowVersion:
    def test_new_version_converts_list_to_tuple(self) -> None:
        d = _make_definition()
        v = new_workflow_version(
            definition_id=d.id,
            version=1,
            steps=[_make_step(), _end_step()],
            created_by="user-1",
            now_iso="2025-01-01T10:00:00Z",
        )
        assert isinstance(v.steps, tuple)
        assert len(v.steps) == 2
        assert v.metadata == {}

    def test_steps_must_be_non_empty(self) -> None:
        with pytest.raises(ValidationError, match="steps"):
            new_workflow_version(
                definition_id="d1",
                version=1,
                steps=[],
                created_by="u",
                now_iso="2025-01-01T10:00:00Z",
            )

    def test_version_number_positive(self) -> None:
        with pytest.raises(ValidationError, match="version"):
            new_workflow_version(
                definition_id="d1",
                version=0,
                steps=[_end_step()],
                created_by="u",
                now_iso="2025-01-01T10:00:00Z",
            )

    def test_created_by_required(self) -> None:
        with pytest.raises(ValidationError, match="created_by"):
            new_workflow_version(
                definition_id="d1",
                version=1,
                steps=[_end_step()],
                created_by="",
                now_iso="2025-01-01T10:00:00Z",
            )

    def test_step_by_id_returns_match(self) -> None:
        s1 = _make_step(id="classify")
        s2 = _end_step("done")
        v = new_workflow_version(
            definition_id="d1",
            version=1,
            steps=[s1, s2],
            created_by="u",
            now_iso="2025-01-01T10:00:00Z",
        )
        assert v.step_by_id("classify") is s1
        assert v.step_by_id("done") is s2
        assert v.step_by_id("missing") is None

    def test_step_ids_is_frozenset(self) -> None:
        v = new_workflow_version(
            definition_id="d1",
            version=1,
            steps=[
                _make_step(id="a"),
                _make_step(id="b"),
                _end_step("c"),
            ],
            created_by="u",
            now_iso="2025-01-01T10:00:00Z",
        )
        assert v.step_ids == frozenset({"a", "b", "c"})
