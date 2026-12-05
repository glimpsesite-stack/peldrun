# backend/omweb/automation/ports/knowledge_source.py

"""Re-export stub: Knowledge Base read access.

The knowledge source's read operations (list files, read one
file) are declared on ``ProjectContextPort`` alongside the other
project-scoped sources -- see ``ports/project_context.py``.
That port is what ``application/context/resolver.py`` accepts
for ``knowledge_port``.

Why this module exists at all
-----------------------------

``ports/knowledge_source.py`` and ``ports/project_instructions.py``
were reserved in Phase 6's directory layout as future
specializations. In practice the resolver uses the unified
``ProjectContextPort`` for both, and the concrete adapters
(``adapters/project/knowledge_adapter.py``,
``instructions_adapter.py``) implement that port. Splitting the
port now would force every implementation to be split too,
without adding capability.

Keeping the file as a re-export preserves the import path for
any external code that learned it exists, and keeps the option
of a dedicated knowledge-specific port available without a
schema change. It exports nothing that is not already on
``project_context.py``.

If a future phase genuinely needs a narrower knowledge-only
interface (e.g. a knowledge system that is not a
``ProjectContextPort`` at all), this module is where that
would land -- not by widening ``project_context.py``, which is
deliberately the union of all read surfaces.
"""

from __future__ import annotations

from omweb.automation.ports.project_context import (
    KnowledgeFile,
    ProjectContextPort,
)


__all__ = ["KnowledgeFile", "ProjectContextPort"]
