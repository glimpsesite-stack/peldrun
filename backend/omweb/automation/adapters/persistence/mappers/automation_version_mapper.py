# backend/omweb/automation/adapters/persistence/mappers/automation_version_mapper.py

"""Domain <-> ORM translation for the AutomationVersion entity.

Design notes
------------

1. **Why `updated_at` mirrors `created_at`.**

   The domain entity ``AutomationVersion`` has no ``updated_at``
   field -- versions are append-only by contract. The ORM model,
   however, inherits ``TimestampMixin`` which contributes an
   ``updated_at`` column (NOT NULL, no server default). We populate
   it with ``created_at`` at INSERT time so the NOT NULL constraint
   is satisfied without inventing a second semantic timestamp. A
   future migration that removes ``updated_at`` from
   ``automation_versions`` is safe to run because nothing reads it
   -- ``*_to_domain`` never touches the column.

2. **Why ``snapshot`` is JSON-roundtripped, not column-mapped.**

   ``AutomationVersion.snapshot`` is a free-form dict whose shape
   mirrors the full Automation definition. Storing it as JSON TEXT
   keeps the schema stable across definition-shape changes; the
   mapper is the only place that (de)serialises it. The canonical
   encoding (sort_keys=True, compact separators) matches the
   ``automation_mapper`` so a snapshot written by either mapper is
   byte-comparable -- useful for the diff view in the UI.

3. **Why no fail-fast re-validation on read.**

   ``AutomationVersion.__post_init__`` already validates
   ``snapshot`` is a ``dict`` and required strings are non-empty.
   Constructing the domain entity from the mapper triggers that
   validation, so corrupt rows raise ``ValidationError`` at read
   time. No extra guard is needed here.
"""

from __future__ import annotations

import json
from typing import Any, cast

from omweb.automation.adapters.persistence.models.automation import (
    AutomationVersionModel,
)
from omweb.automation.domain.automation.version import AutomationVersion


# ---------------------------------------------------------------------------
# JSON helpers (shared shape with automation_mapper)
# ---------------------------------------------------------------------------


def _dump_json(value: Any) -> str:
    """Serialise to canonical compact JSON (see module docstring)."""
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _load_json(text: str) -> Any:
    """Deserialise JSON TEXT."""
    return json.loads(text)


# ---------------------------------------------------------------------------
# AutomationVersion <-> AutomationVersionModel
# ---------------------------------------------------------------------------


def automation_version_to_orm(
    domain: AutomationVersion,
) -> AutomationVersionModel:
    """Convert a domain ``AutomationVersion`` to its ORM row.

    The returned model is DETACHED -- the repository attaches it via
    ``session.add()``. ``updated_at`` is set to ``created_at``
    because version rows are append-only (see module docstring
    point 1).
    """
    return AutomationVersionModel(
        id=domain.id,
        automation_id=domain.automation_id,
        version=domain.version,
        snapshot_json=_dump_json(domain.snapshot),
        created_by=domain.created_by,
        created_at=domain.created_at,
        updated_at=domain.created_at,
    )


def automation_version_to_domain(
    orm: AutomationVersionModel,
) -> AutomationVersion:
    """Convert an ORM row to a domain ``AutomationVersion``.

    The ``updated_at`` column is deliberately ignored -- see module
    docstring point 1.
    """
    return AutomationVersion(
        id=orm.id,
        automation_id=orm.automation_id,
        version=orm.version,
        snapshot=cast(dict[str, Any], _load_json(orm.snapshot_json)),
        created_by=orm.created_by,
        created_at=orm.created_at,
    )
