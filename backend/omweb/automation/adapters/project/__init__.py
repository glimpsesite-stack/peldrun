# backend/omweb/automation/adapters/project/__init__.py

"""Adapters that read from PELDRUN project subsystems.

Each adapter wraps one subsystem (Tasks, Instructions, Knowledge,
Memory, Notebooks) behind a slice of ``ProjectContextPort``,
``MemorySourcePort``, or ``NotebookSourcePort``. Phase 6 shipped
Tasks/Knowledge/Instructions/Memory. Phase 7 adds Notebooks.

Design notes
------------

* **No subprocess, no HTTP.** The adapters call the subsystem's
  Python API or read files on disk directly. Mirrors the v3.0
  report's explicit decision: Automation integrates directly
  with services, not via a Backend Bridge.

* **Dependency injection for path resolution / config / services.**
  The composition root provides the workspace resolver, config
  loader, memory service, and ready TaskManager. Tests substitute
  fakes without filesystem access.

* **Read-only by contract.** No adapter mutates state. Write
  operations are Phase 9 work, gated by the Policy Broker.
"""

from __future__ import annotations

from omweb.automation.adapters.project.instructions_adapter import (
    InstructionsAdapter,
)
from omweb.automation.adapters.project.knowledge_adapter import (
    KnowledgeAdapter,
)
from omweb.automation.adapters.project.memory_adapter import (
    MemoryAdapter,
)
from omweb.automation.adapters.project.notebook_adapter import (
    NotebookAdapter,
)
from omweb.automation.adapters.project.tasks_adapter import (
    TasksAdapter,
)

__all__ = [
    "InstructionsAdapter",
    "KnowledgeAdapter",
    "MemoryAdapter",
    "NotebookAdapter",
    "TasksAdapter",
]
