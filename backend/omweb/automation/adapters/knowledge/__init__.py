# backend/omweb/automation/adapters/knowledge/__init__.py

"""Knowledge retrieval adapters.

Wraps the low-level FTS search in ``knowledge.retrieval.fts``
behind the ``KnowledgeSearchPort`` protocol so automation nodes
never touch SQLAlchemy sessions or SQL statements directly.
"""

from __future__ import annotations

from omweb.automation.adapters.knowledge.fts_knowledge_search_adapter import (
    FtsKnowledgeSearchAdapter,
)


__all__ = ["FtsKnowledgeSearchAdapter"]
