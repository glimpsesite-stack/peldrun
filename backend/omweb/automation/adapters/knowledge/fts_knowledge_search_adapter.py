# backend/omweb/automation/adapters/knowledge/fts_knowledge_search_adapter.py

"""Adapter from ``SqliteKnowledgeSearch`` to ``KnowledgeSearchPort``.

Bridges the low-level FTS5 adapter (``knowledge.retrieval.fts``)
to the port the automation layer consumes. Three responsibilities:

  1. **Delegate the search** to ``SqliteKnowledgeSearch`` — the
     same code path the future ``knowledge.search`` HTTP endpoint
     will use, so ranking, Arabic normalization, and FTS5 query
     construction are identical.

  2. **Resolve the file name** for each hit. ``SqliteKnowledgeSearch``
     returns ``doc_id`` but not ``file_path`` — the docs comment
     explicitly says the caller can look it up via
     ``knowledge_docs``. We do that in a single batched query (one
     round-trip per search, not per hit), so 50 hits cost one query
     instead of 50.

  3. **Translate the DTO shape**: ``SearchHit`` has
     ``chunk_id/doc_id/source_id/heading/content/score``;
     ``KnowledgeChunk`` has
     ``chunk_id/file_id/file_name/text/score/start_offset/end_offset``.
     This is a straight rename plus a fallback:
       * ``file_id``      ← ``doc_id``
       * ``file_name``    ← basename(file_path), or ``heading`` if
                            the file lookup failed, or the doc_id
                            as last resort
       * ``text``         ← ``content``
       * offsets          ← ``None`` (SqliteKnowledgeSearch does
                            not track byte offsets today).

Design notes
------------

* **Uses the caller's session.**

  ``FtsKnowledgeSearchAdapter`` receives an open ``AsyncSession``
  from the composition root (``_build_services_for_run``). This
  is the SAME session the graph executor is running in, so
  ``knowledge.search`` reads see the current transaction's view
  (a file uploaded milliseconds ago and indexed by
  ``KnowledgeWorker`` is visible immediately). No second
  connection, no isolation surprise.

* **Reads only. No commits.**

  The adapter never commits. Reads happen on the caller's
  transaction; the graph executor owns the boundary.

* **Defensive on empty results.**

  Returns ``[]`` when the query normalizes to nothing, matches
  no chunk, or the FTS layer raises (see ``fts.py``). The
  caller sees "no chunks" rather than an exception — the node
  can then return a clean "no results" output.

* **Never leaks cross-project data.**

  ``SqliteKnowledgeSearch.search`` already filters on the
  denormalized ``project_id`` column in the FTS table. We do
  not weaken that filter: no method in this adapter accepts
  more than one project, and the ``project_id`` argument is
  passed through verbatim.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.knowledge.retrieval.fts import (
    SearchHit,
    SqliteKnowledgeSearch,
)
from omweb.automation.ports.knowledge_source import (
    KnowledgeChunk,
)


logger = logging.getLogger(
    "omweb.automation.adapters.knowledge.fts_adapter"
)


class FtsKnowledgeSearchAdapter:
    """``KnowledgeSearchPort`` implementation backed by FTS5."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._inner = SqliteKnowledgeSearch(session)

    async def search(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 10,
    ) -> list[KnowledgeChunk]:
        """Return up to ``limit`` chunks ranked by BM25.

        See ``KnowledgeSearchPort.search`` for the contract.
        """
        # Delegate the whole search (normalization + FTS5 query +
        # BM25 ranking) to the shared adapter. Failures inside
        # are already logged and converted to ``[]`` there.
        hits: list[SearchHit] = await self._inner.search(
            project_id, query, limit=limit
        )
        if not hits:
            return []

        # Resolve file paths for every distinct doc_id in ONE
        # query. Without this batch, a 50-hit result set would
        # trigger 50 separate SELECTs.
        doc_paths = await self._resolve_doc_paths(
            [h.doc_id for h in hits]
        )

        out: list[KnowledgeChunk] = []
        for hit in hits:
            file_path = doc_paths.get(hit.doc_id, "")
            if file_path:
                file_name = Path(file_path).name
            elif hit.heading:
                # Heading is a decent fallback — it is what the
                # user sees in the editor as the chunk's title.
                file_name = hit.heading
            else:
                # Last resort: doc_id. Rare (unpopulated
                # ``knowledge_docs.file_path``).
                file_name = hit.doc_id

            out.append(
                KnowledgeChunk(
                    chunk_id=hit.chunk_id,
                    file_id=hit.doc_id,
                    file_name=file_name,
                    text=hit.content,
                    score=hit.score,
                    start_offset=None,
                    end_offset=None,
                )
            )
        return out

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _resolve_doc_paths(
        self, doc_ids: list[str]
    ) -> dict[str, str]:
        """Batch-resolve ``knowledge_docs.file_path`` for ``doc_ids``.

        Returns ``{doc_id: file_path}``. Missing rows are omitted
        silently — the caller falls back to ``heading`` or
        ``doc_id`` for the display name.

        Any DB error (table missing, permission denied) is
        logged at WARNING and treated as "no paths available".
        The user still sees chunks; only the ``file_name`` field
        degrades to ``heading`` or ``doc_id``.
        """
        unique_ids = list(dict.fromkeys(doc_ids))
        if not unique_ids:
            return {}

        # Build a parameterised IN clause — one placeholder per
        # id, all bound. Using bound parameters (not f-string
        # interpolation) protects against SQL injection if a
        # future ingestion path ever accepts untrusted doc ids.
        placeholders = ", ".join(
            f":id_{i}" for i in range(len(unique_ids))
        )
        params = {
            f"id_{i}": did for i, did in enumerate(unique_ids)
        }
        stmt = text(
            f"SELECT id, file_path FROM knowledge_docs "
            f"WHERE id IN ({placeholders})"
        )
        try:
            rows = (await self._session.execute(stmt, params)).all()
        except Exception as exc:
            logger.warning(
                "fts_knowledge_search_adapter.doc_paths_failed",
                extra={
                    "doc_count": len(unique_ids),
                    "error": str(exc),
                },
            )
            return {}

        result: dict[str, str] = {}
        for row in rows:
            doc_id = str(row[0])
            file_path = row[1]
            if isinstance(file_path, str) and file_path:
                result[doc_id] = file_path
        return result


__all__ = ["FtsKnowledgeSearchAdapter"]
