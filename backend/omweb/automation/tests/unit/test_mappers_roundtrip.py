# backend/omweb/automation/tests/unit/test_mappers_roundtrip.py

"""Round-trip tests for the persistence mappers.

Every mapper must be a structural bijection: ``domain -> orm ->
domain`` MUST reproduce the original domain entity field-for-field.
These tests are the guardrail against the class of bug where a
mapper writes a field that the ORM model does not declare -- which
fails at RUNTIME with ``AttributeError`` and is invisible to
``import``-level smoke tests.

The tests do NOT touch a database session. SQLAlchemy models are
plain Python objects until they are attached to a session, so
in-memory round-trips exercise the full mapper logic without any
SQLite dependency.

Coverage:
  * automation_mapper          -- Automation <-> AutomationModel
  * automation_version_mapper  -- AutomationVersion <-> AutomationVersionModel
"""

from __future__ import annotations

import pytest

from omweb.automation.adapters.persistence.mappers.automation_mapper import (
    automation_to_domain,
    automation_to_orm,
)
from omweb.automation.adapters.persistence.mappers.automation_version_mapper import (
    automation_version_to_domain,
    automation_version_to_orm,
)
from omweb.automation.domain.automation.entity import (
    AutomationScope,
    ModelSelection,
    new_automation,
)
from omweb.automation.domain.automation.status import ScopeType
from omweb.automation.domain.automation.version import AutomationVersion


# ---------------------------------------------------------------------------
# Automation round-trip
# ---------------------------------------------------------------------------


class TestAutomationMapper:
    def _make_automation(self) -> "object":
        return new_automation(
            name="daily-news",
            description="Fetch and summarise AI headlines.",
            scope=AutomationScope(type=ScopeType.GLOBAL),
            workflow_version=2,
            model=ModelSelection(
                provider_id="deepseek",
                model_id="deepseek-chat",
                connection_id="conn-1",
            ),
            triggers=(
                {"type": "schedule", "expression": "0 9 * * *"},
            ),
            context_config={"max_context_tokens": 5000},
            policies={"require_approval_for": ["send_email"]},
            budgets={"max_run_tokens": 8000},
            concurrency={"mode": "forbid_overlap"},
            failure_policy={"on_error": "retry"},
            retention_policy={"days": 30},
            now_iso="2025-01-01T10:00:00Z",
        )

    def test_roundtrip_preserves_all_fields(self) -> None:
        original = self._make_automation()
        orm = automation_to_orm(original)
        recovered = automation_to_domain(orm)

        assert recovered.id == original.id
        assert recovered.name == original.name
        assert recovered.description == original.description
        assert recovered.scope == original.scope
        assert recovered.status == original.status
        assert recovered.workflow_version == original.workflow_version
        assert recovered.model == original.model
        assert recovered.triggers == original.triggers
        assert recovered.context_config == original.context_config
        assert recovered.policies == original.policies
        assert recovered.budgets == original.budgets
        assert recovered.concurrency == original.concurrency
        assert recovered.failure_policy == original.failure_policy
        assert recovered.retention_policy == original.retention_policy
        assert recovered.revision == original.revision
        assert recovered.created_at == original.created_at
        assert recovered.updated_at == original.updated_at
        assert recovered.deleted_at == original.deleted_at

    def test_orm_has_description_column(self) -> None:
        # Explicit guard against the exact bug that motivated this
        # test file: AutomationModel was missing `description` while
        # the mapper referenced `orm.description`.
        original = self._make_automation()
        orm = automation_to_orm(original)
        assert hasattr(orm, "description")
        assert orm.description == "Fetch and summarise AI headlines."

    def test_roundtrip_null_description(self) -> None:
        original = new_automation(
            name="no-desc",
            scope=AutomationScope(type=ScopeType.GLOBAL),
            workflow_version=1,
            model=ModelSelection(provider_id="p", model_id="m"),
            now_iso="2025-01-01T10:00:00Z",
        )
        orm = automation_to_orm(original)
        recovered = automation_to_domain(orm)
        assert recovered.description is None

    def test_roundtrip_project_scope(self) -> None:
        original = new_automation(
            name="proj-auto",
            scope=AutomationScope(
                type=ScopeType.PROJECT, project_id="proj-42"
            ),
            workflow_version=1,
            model=ModelSelection(provider_id="p", model_id="m"),
            now_iso="2025-01-01T10:00:00Z",
        )
        orm = automation_to_orm(original)
        recovered = automation_to_domain(orm)
        assert recovered.scope.type is ScopeType.PROJECT
        assert recovered.scope.project_id == "proj-42"

    def test_roundtrip_soft_deleted(self) -> None:
        original = self._make_automation().with_soft_delete(
            now_iso="2025-01-02T00:00:00Z"
        )
        orm = automation_to_orm(original)
        recovered = automation_to_domain(orm)
        assert recovered.deleted_at == "2025-01-02T00:00:00Z"
        assert recovered.is_deleted is True

    def test_orm_json_columns_are_canonical(self) -> None:
        # sort_keys + compact separators means two dicts with the
        # same content but different insertion order serialise
        # identically. This is what makes snapshot_json byte-stable
        # for the diff view.
        original = self._make_automation()
        orm = automation_to_orm(original)
        assert orm.policies_json == '{"require_approval_for":["send_email"]}'
        assert orm.budgets_json == '{"max_run_tokens":8000}'


# ---------------------------------------------------------------------------
# AutomationVersion round-trip
# ---------------------------------------------------------------------------


class TestAutomationVersionMapper:
    def _make_version(self) -> AutomationVersion:
        return AutomationVersion(
            id="av-01",
            automation_id="auto-42",
            version=3,
            snapshot={
                "name": "daily-news",
                "status": "enabled",
                "nested": {"a": 1, "b": [2, 3]},
            },
            created_by="user-1",
            created_at="2025-01-01T10:00:00Z",
        )

    def test_roundtrip_preserves_all_fields(self) -> None:
        original = self._make_version()
        orm = automation_version_to_orm(original)
        recovered = automation_version_to_domain(orm)

        assert recovered.id == original.id
        assert recovered.automation_id == original.automation_id
        assert recovered.version == original.version
        assert recovered.snapshot == original.snapshot
        assert recovered.created_by == original.created_by
        assert recovered.created_at == original.created_at

    def test_updated_at_mirrors_created_at(self) -> None:
        # Version rows are append-only; updated_at must equal
        # created_at to satisfy the NOT NULL column without
        # inventing a second semantic timestamp.
        original = self._make_version()
        orm = automation_version_to_orm(original)
        assert orm.updated_at == original.created_at

    def test_snapshot_serialised_canonically(self) -> None:
        original = self._make_version()
        orm = automation_version_to_orm(original)
        # sort_keys=True puts "name" < "nested" < "status"
        assert '"name"' in orm.snapshot_json
        # Compact separators -- no space after ':' or ','
        assert ": " not in orm.snapshot_json
        assert ", " not in orm.snapshot_json

    def test_snapshot_must_be_dict_in_domain(self) -> None:
        # Guard: the domain entity rejects non-dict snapshots. The
        # mapper's roundtrip must therefore only ever load dicts.
        with pytest.raises(Exception):  # ValidationError
            AutomationVersion(
                id="x",
                automation_id="a",
                version=1,
                snapshot=[],  # type: ignore[arg-type]
                created_by="u",
                created_at="2025-01-01T10:00:00Z",
            )
