# backend/omweb/automation/adapters/persistence/models/knowledge.py

"""SQLAlchemy models for the derived knowledge index.

Three regular tables (sources, docs, chunks) plus one FTS5 virtual
table created in the migration (``knowledge_fts``). No ORM model
exists for ``knowledge_fts`` -- FTS5 virtual tables are managed
via raw SQL through the ``knowledge.retrieval.fts`` adapter.

Design notes
------------

1. **No ``RevisionMixin``.**

   Every row here is derived data, rebuilt from the canonical
   ``.peldrun/knowledge/`` files on each sync. Optimistic
   concurrency protection is neither needed nor helpful: if a
   sync partially fails, the pipeline will retry and re-derive
   the affected rows. Including ``revision`` would just add
   ceremony without adding safety.

2. **UUID text primary keys.**

   Consistent with the rest of the schema. ``knowledge_fts``
   carries the same UUIDs (``chunk_id`` etc.) as UNINDEXED
   columns so search results can be joined back if needed.

3. **``file_hash`` is the sync skip key.**

   The ingestion pipeline (§16) compares ``file_hash`` against
   the last-recorded hash for each path. Only files whose hash
   changed get re-chunked and re-indexed. This is why
   ``file_hash`` gets its own index -- the sync query filters
   on it in the "which docs are stale?" pass.

4. **No ``relationship()`` declarations.**

   Per ADR-005. Joins are explicit through repository queries.
   The chunks table references docs, which references sources;
   the FTS5 table references chunks by the same UUID. Every
   load path is deliberate.
"""

from __future__ import annotations

from sqlalchemy import (
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from omweb.automation.shared.db.base import (
    Base,
    IdMixin,
    ISO_TS,
    TimestampMixin,
    UUID_STR,
)


# ---------------------------------------------------------------------------
# knowledge_sources
# ---------------------------------------------------------------------------


class KnowledgeSourceModel(Base, IdMixin, TimestampMixin):
    """One row per knowledge source owned by a project.

    ``source_kind`` distinguishes the project's own ``.peldrun/
    knowledge/`` folder (``project_knowledge``) from any future
    automation-uploaded files (``automation_upload``, Phase 8+).
    The UNIQUE constraint on ``(project_id, source_kind)`` ensures
    there is exactly one of each per project.
    """

    __tablename__ = "knowledge_sources"

    project_id: Mapped[str] = mapped_column(
        String(120), nullable=False
    )
    source_kind: Mapped[str] = mapped_column(
        String(40), nullable=False, default="project_knowledge"
    )
    last_synced_at: Mapped[str | None] = mapped_column(
        ISO_TS, nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "source_kind",
            name="uq_knowledge_sources_project_kind",
        ),
        Index(
            "ix_knowledge_sources_project_id", "project_id"
        ),
    )


# ---------------------------------------------------------------------------
# knowledge_docs
# ---------------------------------------------------------------------------


class KnowledgeDocModel(Base, IdMixin, TimestampMixin):
    """One row per knowledge file."""

    __tablename__ = "knowledge_docs"

    source_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey(
            "knowledge_sources.id", ondelete="CASCADE"
        ),
        nullable=False,
    )
    file_path: Mapped[str] = mapped_column(
        String(500), nullable=False
    )
    file_hash: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    file_size: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    modified_at: Mapped[str] = mapped_column(
        ISO_TS, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "source_id",
            "file_path",
            name="uq_knowledge_docs_source_path",
        ),
        Index(
            "ix_knowledge_docs_source_id", "source_id"
        ),
        Index(
            "ix_knowledge_docs_file_hash", "file_hash"
        ),
    )


# ---------------------------------------------------------------------------
# knowledge_chunks
# ---------------------------------------------------------------------------


class KnowledgeChunkModel(Base, IdMixin, TimestampMixin):
    """One row per chunk within a knowledge doc.

    ``content`` is Arabic-normalized before insertion (see
    ``knowledge/normalize_ar.py``). The FTS5 index stores the
    same normalized text -- keeping ``content`` here lets the
    pipeline rebuild FTS5 from chunks and (Phase 8) feed the
    same text to an embedding model without re-reading the
    source file.
    """

    __tablename__ = "knowledge_chunks"

    doc_id: Mapped[str] = mapped_column(
        UUID_STR,
        ForeignKey("knowledge_docs.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(
        Integer, nullable=False
    )
    heading: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    content: Mapped[str] = mapped_column(
        Text, nullable=False
    )
    char_count: Mapped[int] = mapped_column(
        Integer, nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "doc_id",
            "chunk_index",
            name="uq_knowledge_chunks_doc_chunk",
        ),
        Index(
            "ix_knowledge_chunks_doc_id", "doc_id"
        ),
    )
