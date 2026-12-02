# backend/omweb/automation/application/context/__init__.py

"""Context assembly for automation runs.

The resolver aggregates results from the project-side adapters
(Instructions, Knowledge, Tasks, Memory) into a single
``ResolvedContext`` that the WorkflowExecutor can hand to an
AI step.

Token budgeting and provenance tracking are Phase 7 work; Phase 6
ships the plumbing that makes the resolver callable.
"""

from __future__ import annotations

from omweb.automation.application.context.resolver import (
    ContextConfig,
    ResolvedContext,
    resolve_context,
)

__all__ = ["ContextConfig", "ResolvedContext", "resolve_context"]
