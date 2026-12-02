# backend/omweb/automation/adapters/queue/__init__.py

"""Queue adapter implementations.

The concrete ``DurableQueue`` implementations live here. See
``ports/queue.py`` for the protocol they satisfy.
"""

from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)

__all__ = ["SqliteDurableQueue"]
