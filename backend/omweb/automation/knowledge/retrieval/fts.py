# backend/omweb/automation/knowledge/retrieval/fts.py

"""FTS5-backed search over ``knowledge_fts``.

Thin adapter around the FTS5 virtual table. Phase 7 scope:
project-scoped search only, ranked by BM25, capped to a caller-
supplied limit.

Design notes
------------

1. **Query normalization is mandatory.**

   The stored content is Arabic-normalized at ingestion time.
   The query MUST be normalized the same way before MATCH,
   otherwise cross-script variants (``أ`` vs ``ا``) will miss
   matches that are semantically identical. The normalization
   step is imported from ``knowledge.normalize_ar`` -- the same
   module used at ingestion, so the two paths cannot drift.

2. **FTS5 MATCH injection safety.**

   FTS5's MATCH grammar treats ``"``, ``(``, ``)``, ``:``, ``*``,
   ``-``, and ``OR``/``AND``/``NOT`` as operators. A naive
   ``" " .join(words)`` would let a user break the query by
   pasting punctuation, and could even bypass the ``project_id``
   filter in exotic corner cases (though the filter is applied
   on the ``project_id`` UNINDEXED column, not inside MATCH, so
   injection into MATCH cannot escape the filter -- but it CAN
   still fail with a syntax error).

   The strategy: split the query into words, quote each word to
   escape operators, append ``*`` for prefix matching (Arabic
   prefixes change word forms, so ``"كتاب"*`` matches
   ``"كتابة"``, ``"مكتوب"``, etc.), and join with ``OR`` so that
   partial matches still return results. This is the standard
   ``"any word"`` strategy used by every production FTS5
   deployment.

3. **Empty query returns empty.**

   No content search is performed for an empty normalized query.
   The caller should check ``query.strip()`` before calling; the
   adapter returns ``[]`` defensively.

4. **Score is BM25, lower is better.**

   ``bm25(knowledge_fts)`` returns a negative value in SQLite
   (the FTS5 default is a NEGATIVE log-probability). Lower
   values are MORE relevant. The adapter exposes the raw value
   so the caller can decide whether to display it, threshold on
   it, or ignore it. Do NOT invert or normalize -- those are
   caller-level presentation concerns.

5. **No JOIN.**

   The FTS5 table carries denormalized ``project_id``,
   ``doc_id``, ``chunk_id``, and ``heading`` as UNINDEXED
   columns. A search hit therefore carries everything the
   caller needs without a second query. Callers that want
   ``file_path`` can look it up via
   ``knowledge_docs`` using the returned ``doc_id``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.knowledge.normalize_ar import (
    normalize_arabic,
)
from omweb.automation.shared.errors import ValidationError


logger = logging.getLogger(
    "omweb.automation.knowledge.retrieval.fts"
)


#: Hard cap on the number of hits a single query may return.
#: Callers can lower this; the adapter rejects anything above
#: this cap to prevent accidental full-table scans.
_MAX_LIMIT: int = 100


# ---------------------------------------------------------------------------
# DTO
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One ranked search hit.

    Attributes:
        chunk_id: ``knowledge_chunks.id`` for the matched chunk.
        doc_id: ``knowledge_docs.id`` of the containing document.
        source_id: ``knowledge_sources.id`` the document belongs
            to.
        heading: The chunk's heading, or ``None`` when the chunk
            predates any heading.
        content: The matched chunk's normalized text. This is
            what the model will see if the caller decides to
            inject the hit into a prompt.
        score: BM25 score. Lower is better.
    """

    chunk_id: str
    doc_id: str
    source_id: str
    heading: str | None
    content: str
    score: float


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class SqliteKnowledgeSearch:
    """FTS5-backed search adapter for ``knowledge_fts``."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def search(
        self,
        project_id: str,
        query: str,
        *,
        limit: int = 10,
    ) -> list[SearchHit]:
        """Search the project's knowledge index.

        Args:
            project_id: Non-empty project identifier.
            query: Raw user query. Normalized internally.
            limit: Max hits to return. Bounded to
                ``_MAX_LIMIT``.

        Returns:
            Ranked hits (best first). Empty list when the query
            normalizes to nothing or matches no chunk.

        Raises:
            ValidationError: empty ``project_id``, non-positive
                ``limit``, or ``limit`` beyond ``_MAX_LIMIT``.
        """
        if not isinstance(project_id, str) or not project_id.strip():
            raise ValidationError(
                "search requires a non-empty project_id.",
                extra={"project_id": project_id},
            )
        if limit <= 0:
            raise ValidationError(
                f"limit must be positive, got {limit!r}.",
                extra={"limit": limit},
            )
        if limit > _MAX_LIMIT:
            raise ValidationError(
                f"limit must be <= {_MAX_LIMIT}, got {limit!r}.",
                extra={"limit": limit, "max": _MAX_LIMIT},
            )

        normalized = normalize_arabic(query or "")
        if not normalized:
            return []

        match_expr = _build_fts_query(normalized)
        if not match_expr:
            return []

        # The query uses FTS5 MATCH syntax in the WHERE clause,
        # then filters on the denormalized ``project_id`` column
        # outside MATCH. That keeps the isolation guarantee
        # independent of FTS5 operator parsing.
        #
        # ORDER BY bm25(knowledge_fts) puts best matches first
        # (lower = more relevant). We SELECT the raw score so
        # the caller can decide how to display it.
        stmt = text(
            """
            SELECT
                chunk_id,
                doc_id,
                source_id,
                heading,
                content,
                bm25(knowledge_fts) AS score
            FROM knowledge_fts
            WHERE knowledge_fts MATCH :match_expr
              AND project_id = :project_id
            ORDER BY score
            LIMIT :limit
            """
        )

        try:
            result = await self._session.execute(
                stmt,
                {
                    "match_expr": match_expr,
                    "project_id": project_id,
                    "limit": limit,
                },
            )
        except Exception as exc:
            # FTS5 MATCH failures are usually query syntax errors
            # from a query that had unusual punctuation. Log and
            # return empty -- a search failure should not crash
            # the automation step.
            logger.warning(
                "knowledge.retrieval.fts.search_failed",
                extra={
                    "project_id": project_id,
                    "match_expr": match_expr,
                    "error": str(exc),
                },
            )
            return []

        hits: list[SearchHit] = []
        for row in result.all():
            chunk_id, doc_id, source_id, heading, content, score = row
            hits.append(
                SearchHit(
                    chunk_id=str(chunk_id),
                    doc_id=str(doc_id),
                    source_id=str(source_id),
                    heading=(
                        heading
                        if isinstance(heading, str) and heading
                        else None
                    ),
                    content=str(content or ""),
                    score=float(score) if score is not None else 0.0,
                )
            )
        return hits


# ---------------------------------------------------------------------------
# Query builder
# ---------------------------------------------------------------------------


def _build_fts_query(normalized_query: str) -> str:
    """Build a safe FTS5 MATCH expression.

    Splits into words, escapes each word with double quotes, adds
    a ``*`` suffix for prefix matching, joins with ``OR``.

    Returns ``""`` when the normalized query has no tokens --
    the caller treats that as "no search".
    """
    if not normalized_query:
        return ""

    words = [w for w in normalized_query.split() if w]
    if not words:
        return ""

    # Strip double quotes from each word (defensive) and wrap.
    # FTS5 treats ``"word"*`` as "match any token starting with
    # 'word'". Combining several such clauses with OR gives the
    # classic "any word" recall.
    safe_words = [w.replace('"', "") for w in words if w.replace('"', "")]
    if not safe_words:
        return ""

    clauses = [f'"{w}"*' for w in safe_words]
    return " OR ".join(clauses)


__all__ = ["SearchHit", "SqliteKnowledgeSearch"]
