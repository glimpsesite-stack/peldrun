# backend/omweb/automation/tests/unit/test_domain_automation.py

"""Unit tests for the Automation domain entity, scope, and status.

Every assertion here must hold in the ORM layer too. The mapper
(Phase 2E batch 5) is required to reject rows that would produce an
entity raising ValidationError -- these tests are the specification
for that mapper.
"""

from __future__ import annotations

import pytest

from omweb.automation.domain.automation.entity import (
    Automation,
    AutomationScope,
    ModelSelection,
    new_automation,
)
from omweb.automation.domain.automation.status import (
    ALLOWED_AUTOMATION_TRANSITIONS,
    AutomationStatus,
    ScopeType,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _scope_global() -> AutomationScope:
    return AutomationScope(type=ScopeType.GLOBAL)


def _scope_project(project_id: str = "proj-1") -> AutomationScope:
    return AutomationScope(type=ScopeType.PROJECT, project_id=project_id)


def _model() -> ModelSelection:
    return ModelSelection(provider_id="deepseek", model_id="deepseek-chat")


def _make_automation(**overrides) -> Automation:
    base = dict(
        name="daily-news",
        scope=_scope_global(),
        workflow_version=1,
        model=_model(),
        now_iso="2025-01-01T10:00:00Z",
    )
    base.update(overrides)
    return new_automation(**base)


def _first_allowed_transition(
    status: AutomationStatus,
) -> AutomationStatus | None:
    """Return any allowed outgoing transition, or None if terminal."""
    for target in ALLOWED_AUTOMATION_TRANSITIONS.get(status, frozenset()):
        return target
    return None


# ---------------------------------------------------------------------------
# AutomationScope
# ---------------------------------------------------------------------------


class TestAutomationScope:
    def test_global_scope_has_no_project_id(self) -> None:
        s = _scope_global()
        assert s.type is ScopeType.GLOBAL
        assert s.project_id is None

    def test_project_scope_requires_project_id(self) -> None:
        with pytest.raises(ValidationError, match="project_id"):
            AutomationScope(type=ScopeType.PROJECT, project_id=None)

    def test_project_scope_rejects_empty_project_id(self) -> None:
        with pytest.raises(ValidationError, match="project_id"):
            AutomationScope(type=ScopeType.PROJECT, project_id="")

    def test_global_scope_rejects_project_id(self) -> None:
        with pytest.raises(ValidationError, match="project_id"):
            AutomationScope(type=ScopeType.GLOBAL, project_id="proj-1")

    def test_project_scope_valid(self) -> None:
        s = _scope_project("proj-x")
        assert s.project_id == "proj-x"


# ---------------------------------------------------------------------------
# ModelSelection
# ---------------------------------------------------------------------------


class TestModelSelection:
    def test_requires_provider_id(self) -> None:
        with pytest.raises(ValidationError, match="provider_id"):
            ModelSelection(provider_id="", model_id="m")

    def test_requires_model_id(self) -> None:
        with pytest.raises(ValidationError, match="model_id"):
            ModelSelection(provider_id="p", model_id="")

    def test_connection_id_optional(self) -> None:
        m = ModelSelection(provider_id="p", model_id="m")
        assert m.connection_id is None

    def test_full_selection_valid(self) -> None:
        m = ModelSelection(
            provider_id="deepseek",
            model_id="deepseek-chat",
            connection_id="conn-1",
        )
        assert m.connection_id == "conn-1"


# ---------------------------------------------------------------------------
# Automation construction
# ---------------------------------------------------------------------------


class TestAutomationConstruction:
    def test_new_automation_enabled(self) -> None:
        a = _make_automation()
        assert a.status is AutomationStatus.ENABLED
        assert a.revision == 1
        assert a.deleted_at is None
        assert a.is_deleted is False
        assert a.id

    def test_name_required(self) -> None:
        with pytest.raises(ValidationError, match="name"):
            _make_automation(name="")

    def test_name_whitespace_rejected(self) -> None:
        with pytest.raises(ValidationError, match="name"):
            _make_automation(name="   ")

    def test_workflow_version_positive(self) -> None:
        with pytest.raises(ValidationError, match="workflow_version"):
            _make_automation(workflow_version=0)

    def test_revision_positive(self) -> None:
        # Direct construction (not via factory) with revision=0 must fail.
        with pytest.raises(ValidationError, match="revision"):
            Automation(
                id="a1",
                name="x",
                scope=_scope_global(),
                status=AutomationStatus.ENABLED,
                workflow_version=1,
                model=_model(),
                revision=0,
                created_at="2025-01-01T10:00:00Z",
                updated_at="2025-01-01T10:00:00Z",
            )

    def test_project_id_property_global(self) -> None:
        a = _make_automation(scope=_scope_global())
        assert a.project_id is None
        assert a.is_global is True

    def test_project_id_property_project(self) -> None:
        a = _make_automation(scope=_scope_project("p-1"))
        assert a.project_id == "p-1"
        assert a.is_global is False


# ---------------------------------------------------------------------------
# Automation transitions
# ---------------------------------------------------------------------------


class TestAutomationTransitions:
    def test_with_status_returns_new_instance(self) -> None:
        a = _make_automation()
        target = _first_allowed_transition(a.status)
        if target is None:
            pytest.skip("No allowed transition from initial status")
        a2 = a.with_status(target, now_iso="2025-01-01T11:00:00Z")
        assert a2 is not a
        assert a2.status is target

    def test_with_status_original_unchanged(self) -> None:
        a = _make_automation()
        target = _first_allowed_transition(a.status)
        if target is None:
            pytest.skip("No allowed transition from initial status")
        _ = a.with_status(target, now_iso="2025-01-01T11:00:00Z")
        assert a.status is AutomationStatus.ENABLED
        assert a.revision == 1
        assert a.updated_at == "2025-01-01T10:00:00Z"

    def test_with_status_bumps_revision(self) -> None:
        a = _make_automation()
        target = _first_allowed_transition(a.status)
        if target is None:
            pytest.skip("No allowed transition from initial status")
        a2 = a.with_status(target, now_iso="2025-01-01T11:00:00Z")
        assert a2.revision == a.revision + 1
        assert a2.updated_at == "2025-01-01T11:00:00Z"

    def test_invalid_transition_rejected(self) -> None:
        # Find a target NOT in the allowed set.
        a = _make_automation()
        allowed = ALLOWED_AUTOMATION_TRANSITIONS.get(
            a.status, frozenset()
        )
        forbidden = next(
            (s for s in AutomationStatus if s not in allowed), None
        )
        if forbidden is None:
            pytest.skip("Every status is reachable from initial")
        with pytest.raises(ValidationError, match="transition"):
            a.with_status(forbidden, now_iso="2025-01-01T11:00:00Z")

    def test_with_workflow_version_bumps_revision(self) -> None:
        a = _make_automation()
        a2 = a.with_workflow_version(
            2, now_iso="2025-01-01T11:00:00Z"
        )
        assert a2.workflow_version == 2
        assert a2.revision == a.revision + 1
        assert a.workflow_version == 1  # original unchanged

    def test_with_workflow_version_rejects_zero(self) -> None:
        a = _make_automation()
        with pytest.raises(ValidationError, match="workflow_version"):
            a.with_workflow_version(0, now_iso="2025-01-01T11:00:00Z")

    def test_with_soft_delete(self) -> None:
        a = _make_automation()
        a2 = a.with_soft_delete(now_iso="2025-01-01T11:00:00Z")
        assert a2.deleted_at == "2025-01-01T11:00:00Z"
        assert a2.is_deleted is True
        assert a2.revision == a.revision + 1
        assert a.is_deleted is False
