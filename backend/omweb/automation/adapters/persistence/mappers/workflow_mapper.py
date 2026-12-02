# backend/omweb/automation/adapters/persistence/mappers/workflow_mapper.py

"""Domain <-> ORM translation for the Workflow context.

Three entities are mapped:

  * ``WorkflowDefinition``  <-> ``WorkflowDefinitionModel``
  * ``WorkflowVersion``     <-> ``WorkflowVersionModel`` (+ child steps)
  * ``WorkflowStep``        <-> ``WorkflowStepModel``

Design notes:

1. **Version is an aggregate root.**

   ``WorkflowVersion`` carries its steps as a tuple. Persisting it
   therefore needs to write BOTH the version row AND all child step
   rows. The mapper exposes a composite function
   ``workflow_version_to_orm_parts`` that returns both, so the
   repository can add them in one unit of work. Loading mirrors this:
   ``workflow_version_to_domain`` accepts the version row AND the
   already-fetched child step rows (ordered by ``order_index``).

2. **Steps are position-indexed.**

   ``WorkflowVersion.steps`` is an ordered tuple; ``WorkflowStepModel``
   stores ``order_index``. The mapper assigns ``order_index`` from
   tuple position, and the loader sorts by ``order_index`` to
   reconstruct the tuple exactly.

3. **RetryPolicy is a value object.**

   The domain represents retry as ``RetryPolicy`` (frozen dataclass).
   The ORM stores it as a JSON TEXT blob of four fields. The mapper
   owns the (de)serialisation so both sides agree on field names and
   types. The wire format is stable because ``RetryPolicy`` is the
   canonical definition of a retry policy -- adding a field is a
   coordinated change across both sides, which the round-trip test
   will catch.

4. **StepType is stored as its string value.**

   ``StepType`` is a ``StrEnum``; ``StepType("ai_task")`` reconstructs
   it from the stored string. This avoids a SQLAlchemy Enum column
   (which would require a migration to widen the enum) at the cost
   of validating the value at load time -- the domain's
   ``WorkflowStep.__post_init__`` guards against unknown types
   implicitly because ``StepType(value)`` raises ``ValueError`` first.

5. **No transition FK validation at the mapper.**

   ``next_on_success``, ``next_on_failure`` and ``branches_json``
   store step IDs as strings, not FKs. Referential integrity of
   transitions is the workflow validator's job
   (``domain/workflow/validator.py``), not the DB's. The mapper
   trusts the domain's already-validated graph.
"""

from __future__ import annotations

import json
from typing import Any, cast

from omweb.automation.adapters.persistence.models.workflow import (
    WorkflowDefinitionModel,
    WorkflowStepModel,
    WorkflowVersionModel,
)
from omweb.automation.domain.workflow.definition import (
    WorkflowDefinition,
    WorkflowVersion,
)
from omweb.automation.domain.workflow.step import (
    RetryPolicy,
    StepType,
    WorkflowStep,
)


# ---------------------------------------------------------------------------
# JSON helpers (canonical form shared with automation_mapper)
# ---------------------------------------------------------------------------


_JSON_SEPARATORS: tuple[str, str] = (",", ":")


def _dump_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=_JSON_SEPARATORS,
    )


def _load_json(text: str) -> Any:
    return json.loads(text)


def _load_json_optional(text: str | None) -> Any | None:
    if text is None:
        return None
    return json.loads(text)


# ---------------------------------------------------------------------------
# RetryPolicy <-> JSON
# ---------------------------------------------------------------------------


def retry_policy_to_json(policy: RetryPolicy) -> str:
    """Serialise a RetryPolicy to its canonical JSON form."""
    return _dump_json(
        {
            "max_attempts": policy.max_attempts,
            "initial_backoff_seconds": policy.initial_backoff_seconds,
            "backoff_multiplier": policy.backoff_multiplier,
            "max_backoff_seconds": policy.max_backoff_seconds,
        }
    )


def retry_policy_from_json(text: str) -> RetryPolicy:
    """Deserialise a RetryPolicy from its canonical JSON form.

    Unknown keys are rejected by ``RetryPolicy(**data)`` (dataclass
    has no ``**kwargs`` catch), so a schema drift surfaces as a
    ``TypeError`` with a clear message rather than silently ignoring
    the extra field.
    """
    data = _load_json(text)
    return RetryPolicy(**data)


# ---------------------------------------------------------------------------
# WorkflowDefinition
# ---------------------------------------------------------------------------


def workflow_definition_to_orm(
    domain: WorkflowDefinition,
) -> WorkflowDefinitionModel:
    """Convert a domain WorkflowDefinition to its ORM row."""
    return WorkflowDefinitionModel(
        id=domain.id,
        automation_id=domain.automation_id,
        name=domain.name,
        current_version=domain.current_version,
        created_at=domain.created_at,
        updated_at=domain.updated_at,
    )


def workflow_definition_to_domain(
    orm: WorkflowDefinitionModel,
) -> WorkflowDefinition:
    """Convert an ORM row to a domain WorkflowDefinition."""
    return WorkflowDefinition(
        id=orm.id,
        automation_id=orm.automation_id,
        name=orm.name,
        current_version=orm.current_version,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
    )


# ---------------------------------------------------------------------------
# WorkflowStep
# ---------------------------------------------------------------------------


def workflow_step_to_orm(
    domain: WorkflowStep,
    *,
    workflow_version_id: str,
    order_index: int,
) -> WorkflowStepModel:
    """Convert a domain WorkflowStep to its ORM row.

    ``workflow_version_id`` and ``order_index`` are supplied by the
    caller (the version aggregate mapper or a migration backfill)
    because a step on its own cannot know either value.
    """
    return WorkflowStepModel(
        workflow_version_id=workflow_version_id,
        step_id=domain.id,
        order_index=order_index,
        type=domain.type.value,
        inputs_json=_dump_json(domain.inputs),
        settings_json=_dump_json(domain.settings),
        output_schema_json=(
            _dump_json(domain.output_schema)
            if domain.output_schema is not None
            else None
        ),
        next_on_success=domain.next_on_success,
        next_on_failure=domain.next_on_failure,
        branches_json=_dump_json(domain.branches),
        retry_json=retry_policy_to_json(domain.retry),
        timeout_seconds=domain.timeout_seconds,
        permission=domain.permission,
    )


def workflow_step_to_domain(orm: WorkflowStepModel) -> WorkflowStep:
    """Convert an ORM row to a domain WorkflowStep."""
    return WorkflowStep(
        id=orm.step_id,
        type=StepType(orm.type),
        inputs=cast(dict[str, Any], _load_json(orm.inputs_json)),
        settings=cast(dict[str, Any], _load_json(orm.settings_json)),
        output_schema=cast(
            "dict[str, Any] | None",
            _load_json_optional(orm.output_schema_json),
        ),
        next_on_success=orm.next_on_success,
        next_on_failure=orm.next_on_failure,
        branches=cast(dict[str, str], _load_json(orm.branches_json)),
        retry=retry_policy_from_json(orm.retry_json),
        timeout_seconds=orm.timeout_seconds,
        permission=orm.permission,
    )


# ---------------------------------------------------------------------------
# WorkflowVersion (aggregate root)
# ---------------------------------------------------------------------------


def workflow_version_to_orm_parts(
    domain: WorkflowVersion,
) -> tuple[WorkflowVersionModel, list[WorkflowStepModel]]:
    """Convert a WorkflowVersion aggregate to its ORM parts.

    Returns:
        A tuple ``(version_row, [step_row, ...])`` where:
          * ``version_row`` has the version's own columns.
          * ``step_rows`` is the list of child rows in ``order_index``
            order, with ``workflow_version_id`` set to
            ``version_row.id`` (the version's row PK, distinct from
            its domain ID -- see the model docstring).

    The caller (repository) is responsible for ``session.add()`` on
    each row. This split keeps the mapper pure and lets the
    repository choose the transaction boundary.
    """
    version_row = WorkflowVersionModel(
        id=domain.id,
        definition_id=domain.definition_id,
        version=domain.version,
        created_by=domain.created_by,
        created_at=domain.created_at,
        metadata_json=_dump_json(domain.metadata),
    )
    step_rows = [
        workflow_step_to_orm(
            step,
            workflow_version_id=domain.id,
            order_index=idx,
        )
        for idx, step in enumerate(domain.steps)
    ]
    return version_row, step_rows


def workflow_version_to_domain(
    version_orm: WorkflowVersionModel,
    step_orms: list[WorkflowStepModel],
) -> WorkflowVersion:
    """Reconstruct a WorkflowVersion aggregate from its ORM parts.

    Args:
        version_orm: The row loaded from ``workflow_versions``.
        step_orms: The child step rows for this version, already
            ordered by ``order_index`` ascending. The repository
            MUST order them; passing unordered rows would silently
            corrupt the step tuple.

    Returns:
        The reconstructed ``WorkflowVersion``.
    """
    steps = tuple(workflow_step_to_domain(row) for row in step_orms)
    return WorkflowVersion(
        id=version_orm.id,
        definition_id=version_orm.definition_id,
        version=version_orm.version,
        steps=steps,
        created_by=version_orm.created_by,
        created_at=version_orm.created_at,
        metadata=cast(
            dict[str, Any], _load_json(version_orm.metadata_json)
        ),
    )
