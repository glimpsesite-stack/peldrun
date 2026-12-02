# backend/omweb/automation/adapters/persistence/repositories/__init__.py

"""SQLAlchemy-backed repository implementations.

Each repository module implements exactly one port from
``omweb.automation.ports``. Repositories are the ONLY place allowed
to run queries against the automation database; the mappers
(``adapters/persistence/mappers/``) are pure functions that
translate between ORM rows and domain entities, and the repositories
call them at the boundary.

Design notes:

  * Every repository takes an ``AsyncSession`` in its constructor.
    The session is owned by the caller (usually a Unit of Work);
    repositories do NOT create or close sessions. This lets the
    caller compose multiple repository operations into one
    transaction when needed (Phase 2G+).

  * Repositories commit before returning from write methods. This
    matches the "self-contained methods" contract in the port
    docstrings and lets background workers call the repository
    without a request-scoped transaction wrapper.
"""

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.adapters.persistence.repositories.run_repo import (
    SqlRunRepository,
)
from omweb.automation.adapters.persistence.repositories.step_run_repo import (
    SqlStepRunRepository,
)

__all__ = [
    "SqlAutomationRepository",
    "SqlRunRepository",
    "SqlStepRunRepository",
]
