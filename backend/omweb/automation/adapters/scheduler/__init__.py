# backend/omweb/automation/adapters/scheduler/__init__.py

"""Scheduler adapters for the ``Scheduler`` port.

Currently provides the SQLite-backed implementation. A future
Postgres or remote scheduler would live here as a sibling module;
application code depends only on
``omweb.automation.ports.scheduler.Scheduler``.
"""

from __future__ import annotations

from omweb.automation.adapters.scheduler.sqlite_scheduler import (
    SqliteScheduler,
)

__all__ = ["SqliteScheduler"]
