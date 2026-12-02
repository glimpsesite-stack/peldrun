# backend/omweb/automation/adapters/persistence/mappers/automation_mapper.py

"""Domain <-> ORM translation for the Automation entity.

Canonical JSON encoding
-----------------------

All JSON TEXT columns are written with:

    json.dumps(value, sort_keys=True, ensure_ascii=False,
               separators=(",", ":"))

Rationale:

  * ``sort_keys=True`` -- byte-stable output, so
    ``automation_versions.snapshot_json`` and equality checks against
    it are deterministic. Two definitions that differ only in dict
    insertion order produce identical bytes.
  * ``ensure_ascii=False`` -- Arabic and Russian content (project
    name, prompts) stay readable in SQLite CLI. The DB is UTF-8, so
    there is no storage cost for non-ASCII.
  * ``separators=(",", ":")`` -- compact form matches the default
    empty values used by the ORM columns (``"[]"``, ``"{}"``), so a
    round-trip of an empty field is idempotent at the byte level.

Order of operations in ``*_to_domain`` is load-bearing: FKs and JSON
are decoded FIRST, then the domain entity is constructed -- so any
invariant violation surfaces with the correct field name in the
error message, not a downstream NoneType crash.
"""

from __future__ import annotations

import json
from typing import Any, cast

from omweb.automation.adapters.persistence.models.automation import (
    AutomationModel,
)
from omweb.automation.domain.automation.entity import (
    Automation,
    AutomationScope,
    ModelSelection,
)
from omweb.automation.domain.automation.status import (
    AutomationStatus,
    ScopeType,
)


# ---------------------------------------------------------------------------
# JSON helpers
# ---------------------------------------------------------------------------


_JSON_SEPARATORS: tuple[str, str] = (",", ":")


def _dump_json(value: Any) -> str:
    """Serialise to canonical compact JSON (see module docstring)."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=_JSON_SEPARATORS,
    )


def _load_json(text: str | None) -> Any:
    """Deserialise JSON TEXT. None passes through for nullable columns."""
    if text is None:
        return None
    return json.loads(text)


# ---------------------------------------------------------------------------
# Automation <-> AutomationModel
# ---------------------------------------------------------------------------


def automation_to_orm(domain: Automation) -> AutomationModel:
    """Convert a domain ``Automation`` to its ORM row.

    The returned model is DETACHED (not yet attached to any session).
    The repository (Phase 2G) is responsible for ``session.add()`` /
    ``session.merge()`` and transaction boundaries. This separation
    keeps the mapper a pure function, which is what makes it testable
    without a database session.

    All scalar fields are passed EXPLICITLY, including those that have
    SQLAlchemy ``default=`` handlers (id, created_at, updated_at,
    revision). The defaults are for INSERTs where the caller does not
    supply a domain entity (rare; only used by Alembic backfills).
    When the caller supplies a domain entity, its identity and
    timestamps are authoritative and MUST be preserved byte-for-byte
    -- otherwise optimistic concurrency via ``revision`` breaks
    silently.
    """
    return AutomationModel(
        id=domain.id,
        name=domain.name,
        description=domain.description,
        scope_type=domain.scope.type.value,
        project_id=domain.scope.project_id,
        status=domain.status.value,
        workflow_version=domain.workflow_version,
        model_provider_id=domain.model.provider_id,
        model_model_id=domain.model.model_id,
        model_connection_id=domain.model.connection_id,
        triggers_json=_dump_json(list(domain.triggers)),
        context_json=_dump_json(domain.context_config),
        policies_json=_dump_json(domain.policies),
        budgets_json=_dump_json(domain.budgets),
        concurrency_json=_dump_json(domain.concurrency),
        failure_policy_json=_dump_json(domain.failure_policy),
        retention_policy_json=_dump_json(domain.retention_policy),
        revision=domain.revision,
        created_at=domain.created_at,
        updated_at=domain.updated_at,
        deleted_at=domain.deleted_at,
    )


def automation_to_domain(orm: AutomationModel) -> Automation:
    """Convert an ORM row to a domain ``Automation``.

    Every field is decoded explicitly. Any inconsistency in stored
    data (invalid enum value, scope invariant violation, missing
    required string) raises ``ValidationError`` via the domain
    entity's ``__post_init__``. That is the intended fail-fast
    contract: a corrupt row must never silently produce a
    half-valid entity that then propagates through application code.
    """
    # Decode JSON columns first so any JSON syntax error surfaces
    # before the entity is constructed -- the error message will then
    # be ``JSONDecodeError`` (with the column name implicit in the
    # traceback) rather than a confusing missing-field error.
    triggers_list = cast(list[dict[str, Any]], _load_json(orm.triggers_json))
    context_config = cast(dict[str, Any], _load_json(orm.context_json))
    policies = cast(dict[str, Any], _load_json(orm.policies_json))
    budgets = cast(dict[str, Any], _load_json(orm.budgets_json))
    concurrency = cast(dict[str, Any], _load_json(orm.concurrency_json))
    failure_policy = cast(
        dict[str, Any], _load_json(orm.failure_policy_json)
    )
    retention_policy = cast(
        dict[str, Any], _load_json(orm.retention_policy_json)
    )

    return Automation(
        id=orm.id,
        name=orm.name,
        description=orm.description,
        scope=AutomationScope(
            type=ScopeType(orm.scope_type),
            project_id=orm.project_id,
        ),
        status=AutomationStatus(orm.status),
        workflow_version=orm.workflow_version,
        model=ModelSelection(
            provider_id=orm.model_provider_id,
            model_id=orm.model_model_id,
            connection_id=orm.model_connection_id,
        ),
        triggers=tuple(triggers_list),
        context_config=context_config,
        policies=policies,
        budgets=budgets,
        concurrency=concurrency,
        failure_policy=failure_policy,
        retention_policy=retention_policy,
        revision=orm.revision,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        deleted_at=orm.deleted_at,
    )
