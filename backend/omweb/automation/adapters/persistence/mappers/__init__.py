# backend/omweb/automation/adapters/persistence/mappers/__init__.py

"""Explicit domain <-> ORM translation layer.

Why explicit mappers and not SQLAlchemy automap or hybrid properties:

  * **Domain purity.** The domain modules know nothing about
    SQLAlchemy. A mapper is the ONE place where the two worlds meet,
    so the domain can be tested with zero dependencies on the ORM
    stack and the ORM can evolve (column renames, denormalisation,
    partitioning) without touching domain invariants.

  * **Predictable JSON handling.** Nested structures (triggers,
    branches, retry) are stored as JSON TEXT. Doing the (de)serialise
    at the mapper boundary means every reader/writer uses the same
    canonical compact form (``sort_keys=True``), which makes
    ``automation_versions.snapshot_json`` byte-stable across
    producers.

  * **Fail-fast on corrupt rows.** ``*_to_domain`` re-validates
    through the entity's ``__post_init__``. A row that violates an
    invariant (e.g. scope_type='PROJECT' with NULL project_id) raises
    ValidationError at read time, not silently at use time.

Current mappers (Phase 2E):

  * ``automation_mapper`` -- Automation <-> AutomationModel

Planned (Phase 2E remaining batches):

  * ``automation_version_mapper`` -- AutomationVersion <-> AutomationVersionModel
  * ``workflow_mapper``          -- WorkflowDefinition / Version / Step
  * ``run_mapper``               -- Run <-> RunModel
  * ``step_run_mapper``          -- StepRun <-> StepRunModel
  * ``event_mapper``             -- (later batch)
  * ...
"""

from omweb.automation.adapters.persistence.mappers.automation_mapper import (
    automation_to_domain,
    automation_to_orm,
)
from omweb.automation.adapters.persistence.mappers.automation_version_mapper import (
    automation_version_to_domain,
    automation_version_to_orm,
)

__all__ = [
    "automation_to_domain",
    "automation_to_orm",
    "automation_version_to_domain",
    "automation_version_to_orm",
]
