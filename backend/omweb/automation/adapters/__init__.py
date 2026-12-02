# backend/omweb/automation/adapters/persistence/__init__.py

"""Persistence adapters for the automation platform.

Subpackages:
  * ``models/``       -- SQLAlchemy ORM models (one module per context)
  * ``mappers/``      -- explicit domain <-> ORM translation functions
                         (Phase 2E second batch)
  * ``repositories/`` -- async repositories over the ORM models
                         (Phase 2G)

The persistence layer is the ONLY layer allowed to import from
SQLAlchemy. Domain modules and application use cases interact with
the persistence layer exclusively through ``ports/`` protocols.
"""

__all__: list[str] = []
