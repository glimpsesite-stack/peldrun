# backend/omweb/automation/ports/project_instructions.py

"""Re-export stub: project instructions read access.

Project instructions (the ``InstructionsResult`` returned by
``ProjectContextPort.get_instructions``) are declared on
``ProjectContextPort`` alongside the other project-scoped
sources. That port is what ``application/context/resolver.py``
accepts for ``instructions_port``.

See ``ports/knowledge_source.py`` for the full rationale --
this stub exists for the same reasons and re-exports nothing
that is not already available through ``project_context.py``.
"""

from __future__ import annotations

from omweb.automation.ports.project_context import (
    InstructionsResult,
    ProjectContextPort,
)


__all__ = ["InstructionsResult", "ProjectContextPort"]
