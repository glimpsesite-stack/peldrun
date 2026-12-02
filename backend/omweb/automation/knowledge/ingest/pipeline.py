# backend/omweb/automation/knowledge/ingest/pipeline.py

"""Single-document ingestion into the knowledge index.

Reads one file's text, computes its SHA-256, and either skips
(hash unchanged) or re-chunks + re-indexes the doc atomically
within the caller's transaction.

Design notes
------------

1. **Hash compares RAW content, not normalized.**

   ``file_hash`` records the raw-bytes digest so any change to
   the file on disk triggers re-ingestion. A future change to
   ``normalize_ar`` (rare) requires a manual reindex pass --
   that's an explicit operator action, not a silent rebuild
   on every sync.

2. **Delete-then-insert within the same transaction.**

   When a doc's content changed, its old chunks and FTS rows
   are deleted BEFORE the new chunks are inserted. Both
   operations happen inside the caller's transaction, so a
   crash mid-ingest leaves the DB unchanged (the previous
   state survives the rollback).

3. **FTS5 gets UNINDEXED metadata per row.**

   ``project_id``, ``doc_id``, ``source_id``, and ``heading``
   are carried into ``knowledge_fts`` alongside the content.
   This makes retrieval JOIN-free -- the search adapter reads
   everything it needs from the FTS row.

4. **Empty content is indexed, not rejected.**

   A file that normalizes to empty (e.g. a file containing
   only whitespace) produces a doc with zero chunks. That is
   correct: the doc exists on disk, the index records the
   fact, and search simply won't return it. Filtering empty
   files upstream would hide legitimate file-presence
   information.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.knowledge import (
    KnowledgeChunkModel,
    KnowledgeDocModel,
)
from omweb.automation.knowledge.chunking import (
    DEFAULT_TARGET_CHARS,
    chunk_markdown,
)
from omweb.automation.knowledge.normalize_ar import (
    normalize_arabic,
)
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.knowledge.ingest.pipeline"
)


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Outcome of ingesting one document.

    Attributes:
        doc_id: The ``knowledge_docs.id`` row touched.
        chunks_inserted: Number of new chunk rows created.
            Zero when ``skipped`` is True.
        skipped: True when the doc's hash matched what was
            already on record and nothing was re-indexed.
    """

    doc_id: str
    chunks_inserted: int
    skipped: bool


async def ingest_document(
    session: AsyncSession,
    *,
    source_id: str,
    project_id: str,
    file_path: str,
    content: str,
    modified_at: str,
    now_iso: str,
    target_chars: int = DEFAULT_TARGET_CHARS,
) -> IngestResult:
    """Ingest one document into the knowledge index.

    The caller owns the transaction -- this function does NOT
    commit. It is designed to be composed with ``sync.py``'s
    pass over all files of a project.
    """
    raw_bytes = content.encode("utf-8")
    file_hash = hashlib.sha256(raw_bytes).hexdigest()
    file_size = len(raw_bytes)

    # ---- Look up existing doc -----------------------------------
    stmt = select(KnowledgeDocModel).where(
        KnowledgeDocModel.source_id == source_id,
        KnowledgeDocModel.file_path == file_path,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()

    if existing is not None and existing.file_hash == file_hash:
        return IngestResult(
            doc_id=existing.id,
            chunks_inserted=0,
            skipped=True,
        )

    # ---- Normalize + chunk (in memory, before touching DB) -----
    normalized = normalize_arabic(content)
    chunks = chunk_markdown(normalized, target_chars=target_chars)

    # ---- Upsert the doc row -------------------------------------
    if existing is not None:
        doc = existing
        doc.file_hash = file_hash
        doc.file_size = file_size
        doc.modified_at = modified_at
        doc.updated_at = now_iso
    else:
        doc = KnowledgeDocModel(
            id=new_id(),
            source_id=source_id,
            file_path=file_path,
            file_hash=file_hash,
            file_size=file_size,
            modified_at=modified_at,
            created_at=now_iso,
            updated_at=now_iso,
        )
        session.add(doc)
        # Flush so ``doc.id`` is stable for child FKs and FTS rows.
        await session.flush()

    # ---- Delete old chunks and FTS rows for this doc -----------
    await session.execute(
        delete(KnowledgeChunkModel).where(
            KnowledgeChunkModel.doc_id == doc.id
        )
    )
    await session.execute(
        text(
            "DELETE FROM knowledge_fts WHERE doc_id = :doc_id"
        ),
        {"doc_id": doc.id},
    )

    # ---- Insert new chunks + matching FTS rows -----------------
    chunks_inserted = 0
    for chunk in chunks:
        chunk_id = new_id()
        session.add(
            KnowledgeChunkModel(
                id=chunk_id,
                doc_id=doc.id,
                chunk_index=chunk.index,
                heading=chunk.heading,
                content=chunk.content,
                char_count=chunk.char_count,
                created_at=now_iso,
                updated_at=now_iso,
            )
        )
        await session.execute(
            text(
                "INSERT INTO knowledge_fts "
                "(chunk_id, doc_id, source_id, project_id, "
                "heading, content) "
                "VALUES "
                "(:chunk_id, :doc_id, :source_id, :project_id, "
                ":heading, :content)"
            ),
            {
                "chunk_id": chunk_id,
                "doc_id": doc.id,
                "source_id": source_id,
                "project_id": project_id,
                "heading": chunk.heading or "",
                "content": chunk.content,
            },
        )
        chunks_inserted += 1

    return IngestResult(
        doc_id=doc.id,
        chunks_inserted=chunks_inserted,
        skipped=False,
    )


__all__ = ["IngestResult", "ingest_document"]
