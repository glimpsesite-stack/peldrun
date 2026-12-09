# backend/omweb/automation/ports/knowledge_source.py

"""Port for querying the project Knowledge Base index.

Two distinct read surfaces exist for project knowledge:

1. **Raw file access** -- listed and read via
   ``ProjectContextPort.list_knowledge_files`` /
   ``read_knowledge_file``. That port returns file *content* as
   plain text and is used when the caller knows which file it
   needs (e.g., assembling the system prompt from a curated
   knowledge folder).

2. **Indexed search** -- implemented HERE via
   ``KnowledgeSearchPort.search``. This port returns RANKED
   CHUNKS extracted from the ingested and indexed corpus, and is
   used when the caller has a natural-language query and wants
   the most relevant fragments (e.g., a ``knowledge.search``
   automation node answering a user question).

The two surfaces complement each other and are BOTH exposed on
``ExecutionServices`` (as ``project_context`` and
``knowledge_source`` respectively). Automation never imports the
concrete retrieval implementation -- the adapter in
``adapters/project/knowledge_search_adapter.py`` (added in
Phase 5) wraps ``knowledge.retrieval.fts`` / ``hybrid`` behind
this protocol.

Design notes
------------

* **Returns chunks, not documents.** A single 50KB markdown file
  would blow the token budget if returned whole. The port
  returns the pre-chunked, pre-ranked fragments the indexer
  produced at ingest time. Chunk-level ranking is what makes
  ``knowledge.search`` useful.

* **Score is opaque.** Implementations may return FTS5 bm25
  scores, cosine similarities, or any hybrid combination. The
  port exposes the number as ``float`` and leaves interpretation
  to the caller. The only invariant: higher score = more
  relevant, within a single response.

* **Empty result is not an error.** A query that matches no
  indexed chunk returns ``[]``. Callers treat an empty list as
  "no knowledge to ground this answer in" and proceed.

* **``project_id`` is REQUIRED.** There is no global knowledge
  index. Global-scope automations cannot use this port and MUST
  have ``services.knowledge_source is None``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KnowledgeChunk:
    """One ranked search result from the project knowledge index.

    Attributes:
        chunk_id: Stable identifier of the ingested chunk.
        file_id: Identifier of the source file the chunk came
            from. Multiple chunks can share the same ``file_id``.
        file_name: Human-readable file name (basename only).
            For display; never used for filesystem access.
        text: The chunk text, already extracted and normalized
            (Arabic normalization applied at ingest time).
        score: Relevance score. Higher is more relevant.
        start_offset: Byte offset of the chunk within the
            original file, when known. ``None`` when the chunker
            did not record it.
        end_offset: Byte offset of the end of the chunk. ``None``
            when unavailable.
    """

    chunk_id: str
    file_id: str
    file_name: str
    text: str
    score: float
    start_offset: int | None = None
    end_offset: int | None = None


# ---------------------------------------------------------------------------
# Port
# ---------------------------------------------------------------------------


@runtime_checkable
class KnowledgeSearchPort(Protocol):
    """Read-only search over the project knowledge index."""

    async def search(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 10,
    ) -> list[KnowledgeChunk]:
        """Return up to ``limit`` chunks ranked by relevance.

        Args:
            project_id: Non-empty project identifier. Required.
            query: Search query. Must be non-empty for this
                contract; implementations that support "list
                recent" should expose a separate method rather
                than relaxing this one (keeps the empty-query
                semantics unambiguous).
            limit: Upper bound on returned chunks. Must be
                positive. Typical values: 5-20.

        Returns:
            A list of ``KnowledgeChunk`` ordered by descending
            ``score``, possibly empty. Never ``None``.

        Raises:
            ValidationError: empty ``project_id``, empty
                ``query``, or non-positive ``limit``.
        """
        ...


__all__ = ["KnowledgeChunk", "KnowledgeSearchPort"]
