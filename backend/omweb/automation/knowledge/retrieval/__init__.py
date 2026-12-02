# backend/omweb/automation/knowledge/retrieval/__init__.py

"""FTS5-backed retrieval over the derived knowledge index.

The Phase 7 search adapter. Callers pass a project id and a
query; the adapter normalizes the query (Arabic-aware), builds an
FTS5 MATCH expression, executes it against ``knowledge_fts``, and
returns ranked hits.

For Phase 7, only FTS5 is implemented. Hybrid (FTS + embedding)
search lands in Phase 8 once the embedding pipeline exists. The
adapter's public shape -- ``search(project_id, query, limit) ->
list[SearchHit]`` -- is stable across that upgrade: only the
implementation changes.
"""

from __future__ import annotations

from omweb.automation.knowledge.retrieval.fts import (
    SearchHit,
    SqliteKnowledgeSearch,
)

__all__ = ["SearchHit", "SqliteKnowledgeSearch"]
