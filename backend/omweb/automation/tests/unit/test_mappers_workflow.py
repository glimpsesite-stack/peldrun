# backend/omweb/automation/tests/unit/test_mappers_workflow.py

"""Round-trip tests for the workflow mapper.

Coverage:
  * WorkflowDefinition     <-> WorkflowDefinitionModel
  * WorkflowStep (all V1 types, retry policy variations)
  * WorkflowVersion aggregate (version row + child step rows)

Every domain entity is round-tripped through its ORM form and back,
asserting field-by-field equality. This is the same pattern that
caught the two mapper bugs in Phase 2E (see
``docs/incidents/phase2e.md``), applied here BEFORE the workflow
repository is written.
"""

from __future__ import annotations

import pytest

from omweb.automation.adapters.persistence.mappers.workflow_mapper import (
    retry_policy_from_json,
    retry_policy_to_json,
    workflow_definition_to_domain,
    workflow_definition_to_orm,
    workflow_step_to_domain,
    workflow_step_to_orm,
    workflow_version_to_domain,
    workflow_version_to_orm_parts,
)
from omweb.automation.domain.workflow.definition import (
    new_workflow_definition,
    new_workflow_version,
)
from omweb.automation.domain.workflow.step import (
    RetryPolicy,
    StepType,
    WorkflowStep,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _trigger_step(step_id: str = "start") -> WorkflowStep:
    return WorkflowStep(
        id=step_id,
        type=StepType.TRIGGER,
        next_on_success="classify",
    )


def _ai_step(step_id: str = "classify") -> WorkflowStep:
    return WorkflowStep(
        id=step_id,
        type=StepType.AI_TASK,
        inputs={"prompt": "Classify the request."},
        settings={"model": "deepseek-chat"},
        output_schema={
            "type": "object",
            "properties": {"category": {"type": "string"}},
        },
        next_on_success="done",
        retry=RetryPolicy(
            max_attempts=3,
            initial_backoff_seconds=2.5,
            backoff_multiplier=1.5,
            max_backoff_seconds=30.0,
        ),
        timeout_seconds=120,
    )


def _condition_step(step_id: str = "branch") -> WorkflowStep:
    return WorkflowStep(
        id=step_id,
        type=StepType.CONDITION,
        branches={"yes": "done", "no": "escalate"},
        next_on_success="done",
    )


def _action_step(step_id: str = "send") -> WorkflowStep:
    return WorkflowStep(
        id=step_id,
        type=StepType.ACTION,
        permission="email.send",
        next_on_success="done",
    )


def _end_step(step_id: str = "done") -> WorkflowStep:
    return WorkflowStep(id=step_id, type=StepType.END)


def _make_definition():
    return new_workflow_definition(
        automation_id="auto-1",
        name="daily-news",
        now_iso="2025-01-01T10:00:00Z",
    )


def _make_version(definition_id: str):
    return new_workflow_version(
        definition_id=definition_id,
        version=1,
        steps=[
            _trigger_step(),
            _ai_step(),
            _condition_step(),
            _action_step(),
            _end_step(),
        ],
        created_by="user-1",
        now_iso="2025-01-01T10:05:00Z",
        metadata={"note": "initial version"},
    )


# ---------------------------------------------------------------------------
# RetryPolicy round-trip
# ---------------------------------------------------------------------------


class TestRetryPolicyRoundTrip:
    def test_defaults(self) -> None:
        p = RetryPolicy()
        restored = retry_policy_from_json(retry_policy_to_json(p))
        assert restored == p

    def test_custom_values(self) -> None:
        p = RetryPolicy(
            max_attempts=5,
            initial_backoff_seconds=0.5,
            backoff_multiplier=3.0,
            max_backoff_seconds=120.0,
        )
        restored = retry_policy_from_json(retry_policy_to_json(p))
        assert restored == p

    def test_canonical_json_is_deterministic(self) -> None:
        p = RetryPolicy(max_attempts=2)
        a = retry_policy_to_json(p)
        b = retry_policy_to_json(p)
        assert a == b
        # Compact separators -- no space after ':' or ','
        assert ": " not in a
        assert ", " not in a


# ---------------------------------------------------------------------------
# WorkflowDefinition round-trip
# ---------------------------------------------------------------------------


class TestWorkflowDefinitionMapper:
    def test_roundtrip(self) -> None:
        original = _make_definition()
        orm = workflow_definition_to_orm(original)
        recovered = workflow_definition_to_domain(orm)

        assert recovered.id == original.id
        assert recovered.automation_id == original.automation_id
        assert recovered.name == original.name
        assert recovered.current_version == original.current_version
        assert recovered.created_at == original.created_at
        assert recovered.updated_at == original.updated_at


# ---------------------------------------------------------------------------
# WorkflowStep round-trip (one per V1 type)
# ---------------------------------------------------------------------------


class TestWorkflowStepMapper:
    def _roundtrip(self, step: WorkflowStep) -> WorkflowStep:
        orm = workflow_step_to_orm(
            step, workflow_version_id="v-1", order_index=0
        )
        return workflow_step_to_domain(orm)

    def test_trigger(self) -> None:
        original = _trigger_step()
        recovered = self._roundtrip(original)
        assert recovered == original

    def test_ai_task_with_schema_and_retry(self) -> None:
        original = _ai_step()
        recovered = self._roundtrip(original)
        assert recovered == original
        assert recovered.retry == original.retry
        assert recovered.output_schema == original.output_schema

    def test_condition_with_branches(self) -> None:
        original = _condition_step()
        recovered = self._roundtrip(original)
        assert recovered == original
        assert recovered.branches == {"yes": "done", "no": "escalate"}

    def test_action_with_permission(self) -> None:
        original = _action_step()
        recovered = self._roundtrip(original)
        assert recovered == original
        assert recovered.permission == "email.send"

    def test_end(self) -> None:
        original = _end_step()
        recovered = self._roundtrip(original)
        assert recovered == original
        assert recovered.is_terminal is True

    def test_orm_columns_have_correct_types(self) -> None:
        # Explicit assertions on the ORM row so a future column
        # rename surfaces here, not at query time.
        original = _ai_step()
        orm = workflow_step_to_orm(
            original, workflow_version_id="v-1", order_index=2
        )
        assert orm.workflow_version_id == "v-1"
        assert orm.step_id == "classify"
        assert orm.order_index == 2
        assert orm.type == "ai_task"
        assert orm.timeout_seconds == 120


# ---------------------------------------------------------------------------
# WorkflowVersion aggregate round-trip
# ---------------------------------------------------------------------------


class TestWorkflowVersionMapper:
    def test_roundtrip_preserves_step_order(self) -> None:
        definition = _make_definition()
        original = _make_version(definition.id)

        version_row, step_rows = workflow_version_to_orm_parts(original)
        recovered = workflow_version_to_domain(version_row, step_rows)

        assert recovered.id == original.id
        assert recovered.definition_id == original.definition_id
        assert recovered.version == original.version
        assert recovered.created_by == original.created_by
        assert recovered.created_at == original.created_at
        assert recovered.metadata == original.metadata

        # Step order MUST match the original tuple order.
        assert [s.id for s in recovered.steps] == [
            "start",
            "classify",
            "branch",
            "send",
            "done",
        ]

    def test_order_index_assigned_from_position(self) -> None:
        definition = _make_definition()
        original = _make_version(definition.id)
        _, step_rows = workflow_version_to_orm_parts(original)
        assert [r.order_index for r in step_rows] == [0, 1, 2, 3, 4]

    def test_step_rows_reference_version_id(self) -> None:
        definition = _make_definition()
        original = _make_version(definition.id)
        version_row, step_rows = workflow_version_to_orm_parts(original)
        for row in step_rows:
            assert row.workflow_version_id == version_row.id

    def test_version_row_metadata_serialised(self) -> None:
        definition = _make_definition()
        original = _make_version(definition.id)
        version_row, _ = workflow_version_to_orm_parts(original)
        assert '"note":"initial version"' in version_row.metadata_json

    def test_empty_metadata(self) -> None:
        # Test intent: metadata defaults to {} and round-trips
        # without error. The WorkflowVersion domain entity rejects
        # empty step tuples (WorkflowVersion.__post_init__), so we
        # MUST pass at least one step both in the version AND in
        # the step row list -- the earlier version of this test
        # passed `[]` and triggered the domain validation, which is
        # exactly the correct behavior the entity is designed to
        # enforce.
        definition = _make_definition()
        original = new_workflow_version(
            definition_id=definition.id,
            version=2,
            steps=[_end_step()],
            created_by="system",
            now_iso="2025-01-02T00:00:00Z",
        )
        version_row, step_rows = workflow_version_to_orm_parts(original)
        recovered = workflow_version_to_domain(version_row, step_rows)
        assert recovered.metadata == {}
        assert len(recovered.steps) == 1
