# backend/omweb/automation/adapters/persistence/mappers/step_run_mapper.py

"""Domain <-> ORM translation for the StepRun entity.

Same canonical JSON policy as the other mappers.

Design notes
------------

1. **context_references is a JSON array of objects.**

   ``StepRun.context_references`` is ``tuple[dict[str, Any], ...]``
   in the domain. The mapper serialises it as a JSON array in
   canonical form. Reading back reconstructs the tuple. When
   Phase 7 introduces the normalised ``run_context_refs`` table,
   this mapper will gain a second overload that accepts prefetched
   refs -- but the JSON form remains the source of truth until that
   migration runs.

2. **attempt is a plain int, not derived.**

   Each StepRun row corresponds to exactly one attempt. The caller
   supplies the attempt number; the mapper does NOT infer it from
   the run_id (that would require a query, breaking the "mappers
   are pure functions" rule). The repository orchestrates the
   attempt assignment.

3. **duration_ms is preserved on the ORM row as-is.**

   The domain computes ``duration_ms`` in ``with_status()`` when
   both endpoints are known. The mapper writes and reads it
   verbatim -- it does NOT recompute it from started_at /
   finished_at, because the domain may have been configured with a
   fake clock and its computed value is the authoritative one.
"""

from __future__ import annotations

import json
from typing import Any, cast

from omweb.automation.adapters.persistence.models.execution import (
    RunStepModel,
)
from omweb.automation.domain.automation.status import StepRunStatus
from omweb.automation.domain.execution.step_run import StepRun


# ---------------------------------------------------------------------------
# JSON helpers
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
# StepRun <-> RunStepModel
# ---------------------------------------------------------------------------


def step_run_to_orm(domain: StepRun) -> RunStepModel:
    """Convert a domain ``StepRun`` to its ORM row.

    The returned model is DETACHED -- the repository attaches it via
    ``session.add()``.
    """
    return RunStepModel(
        id=domain.id,
        run_id=domain.run_id,
        step_id=domain.step_id,
        attempt=domain.attempt,
        status=domain.status.value,
        idempotency_key=domain.idempotency_key,
        input_payload_json=_dump_json(domain.input_payload),
        output_payload_json=(
            _dump_json(domain.output_payload)
            if domain.output_payload is not None
            else None
        ),
        error_json=(
            _dump_json(domain.error)
            if domain.error is not None
            else None
        ),
        started_at=domain.started_at,
        finished_at=domain.finished_at,
        duration_ms=domain.duration_ms,
        token_usage_json=(
            _dump_json(domain.token_usage)
            if domain.token_usage is not None
            else None
        ),
        context_references_json=_dump_json(
            list(domain.context_references)
        ),
        created_at=domain.created_at,
        updated_at=domain.updated_at,
    )


def step_run_to_domain(orm: RunStepModel) -> StepRun:
    """Convert an ORM row to a domain ``StepRun``.

    ``StepRunStatus(row.status)`` raises ``ValueError`` on an
    unknown status, matching the fail-fast contract used by the
    other mappers.
    """
    context_refs_raw = cast(
        list[dict[str, Any]],
        _load_json(orm.context_references_json),
    )
    return StepRun(
        id=orm.id,
        run_id=orm.run_id,
        step_id=orm.step_id,
        attempt=orm.attempt,
        status=StepRunStatus(orm.status),
        idempotency_key=orm.idempotency_key,
        input_payload=cast(
            dict[str, Any], _load_json(orm.input_payload_json)
        ),
        output_payload=cast(
            "dict[str, Any] | None",
            _load_json_optional(orm.output_payload_json),
        ),
        error=cast(
            "dict[str, Any] | None",
            _load_json_optional(orm.error_json),
        ),
        started_at=orm.started_at,
        finished_at=orm.finished_at,
        duration_ms=orm.duration_ms,
        token_usage=cast(
            "dict[str, Any] | None",
            _load_json_optional(orm.token_usage_json),
        ),
        context_references=tuple(context_refs_raw),
        created_at=orm.created_at,
        updated_at=orm.updated_at,
    )
