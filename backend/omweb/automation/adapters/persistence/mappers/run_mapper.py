# backend/omweb/automation/adapters/persistence/mappers/run_mapper.py

"""Domain <-> ORM translation for the Run entity.

Same canonical JSON policy as automation_mapper and workflow_mapper:
sort_keys=True, ensure_ascii=False, compact separators. All JSON
columns on ``RunModel`` round-trip byte-for-byte through this mapper.

Design notes
------------

1. **trigger_kind is a plain string.**

   The domain entity declares ``trigger_kind: str``, not an enum, so
   the mapper passes the value through unchanged. The four canonical
   kinds ("manual", "schedule", "event", "condition") are documented
   in the domain and enforced by the scheduler and trigger layer, not
   by this mapper. Adding a new kind therefore requires no mapper
   change -- only the code that produces it must be updated.

2. **RunStatus is an enum, serialised via .value.**

   ``RunStatus`` is a ``StrEnum``; the mapper writes ``status.value``
   and reconstructs via ``RunStatus(row.status)``. An unknown value
   in the DB raises ``ValueError`` at load time, which is the
   intended fail-fast behavior -- a corrupt status means someone
   bypassed the domain and wrote raw strings, and we want that
   surfaced immediately rather than silently mapped to a default.

3. **Null vs. empty dict for output_payload / error.**

   ``output_payload_json`` and ``error_json`` are nullable columns.
   When the domain's field is None, the mapper writes NULL; when it
   is a dict, the mapper writes the canonical JSON. On read, NULL
   becomes None, JSON becomes the parsed dict. The distinction
   matters: ``Run.output_payload = None`` means "not yet produced"
   while ``Run.output_payload = {}`` means "produced an empty
   result". Flattening both to {} would lose that signal.
"""

from __future__ import annotations

import json
from typing import Any, cast

from omweb.automation.adapters.persistence.models.execution import (
    RunModel,
)
from omweb.automation.domain.automation.status import RunStatus
from omweb.automation.domain.execution.run import Run


# ---------------------------------------------------------------------------
# JSON helpers (canonical form shared with other mappers)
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
# Run <-> RunModel
# ---------------------------------------------------------------------------


def run_to_orm(domain: Run) -> RunModel:
    """Convert a domain ``Run`` to its ORM row.

    The returned model is DETACHED -- the repository attaches it via
    ``session.add()``. All scalar fields are passed EXPLICITLY, even
    those with SQLAlchemy defaults, because the domain owns the
    authoritative value (see automation_mapper for the full
    rationale).
    """
    return RunModel(
        id=domain.id,
        automation_id=domain.automation_id,
        project_id=domain.project_id,
        workflow_version=domain.workflow_version,
        status=domain.status.value,
        trigger_kind=domain.trigger_kind,
        trigger_event_id=domain.trigger_event_id,
        scheduled_for=domain.scheduled_for,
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
        created_at=domain.created_at,
        updated_at=domain.updated_at,
    )


def run_to_domain(orm: RunModel) -> Run:
    """Convert an ORM row to a domain ``Run``.

    Every field is decoded explicitly. ``RunStatus(row.status)``
    raises ``ValueError`` on an unknown status -- see module
    docstring point 2.
    """
    return Run(
        id=orm.id,
        automation_id=orm.automation_id,
        workflow_version=orm.workflow_version,
        status=RunStatus(orm.status),
        trigger_kind=orm.trigger_kind,
        idempotency_key=orm.idempotency_key,
        project_id=orm.project_id,
        trigger_event_id=orm.trigger_event_id,
        scheduled_for=orm.scheduled_for,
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
        created_at=orm.created_at,
        updated_at=orm.updated_at,
    )
