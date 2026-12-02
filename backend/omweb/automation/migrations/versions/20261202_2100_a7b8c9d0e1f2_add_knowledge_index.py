# backend/omweb/automation/migrations/versions/20261202_2100_a7b8c9d0e1f2_add_knowledge_index.py

"""add knowledge index tables (sources, docs, chunks, FTS5)

Revision ID: a7b8c9d0e1f2
Revises: e5f6a1b2c3d4
Create Date: 2026-12-02 21:00:00.000000

Introduces the Automation-side derived knowledge index. This is
NOT a second Knowledge Base -- the canonical files live in
``.peldrun/knowledge/`` under each project's workspace. This
index is derived from those files and rebuilt on demand.

Tables:
  * ``knowledge_sources`` -- one per (project, source_kind). Tracks
    which knowledge sources belong to a project and when each was
    last synced.
  * ``knowledge_docs``    -- one per file. Tracks file path,
    sha256 hash, size, and mtime so that re-syncs only touch files
    whose hash changed.
  * ``knowledge_chunks``  -- one per chunk within a doc. Stores the
    normalized Arabic-aware content plus its heading and 0-based
    index. UNIQUE(doc_id, chunk_index) so re-ingestion replaces
    chunks by (doc, index) rather than duplicating.
  * ``knowledge_fts``     -- FTS5 virtual table over the chunk
    content. Mirrors ``knowledge_chunks`` rows (same ``chunk_id``).
    Uses UNINDEXED denormalized columns (``doc_id``, ``source_id``,
    ``project_id``, ``heading``) so search results carry everything
    the caller needs WITHOUT a JOIN back to ``knowledge_chunks``.

Design notes:

1. Why not external-content FTS5?

   External content requires an INTEGER ``content_rowid`` on the
   content table. The project's ``IdMixin`` gives every row a TEXT
   primary key (UUIDv7). Adding an INTEGER autoincrement column
   alongside would break the convention and confuse the ORM mapper.
   The alternative -- duplicate content storage in FTS5 -- costs
   2x disk for chunk text, which is negligible (a typical project
   has < 5 MB of knowledge files total). Simplicity wins.

2. Why normalized text is stored twice (chunks + FTS5)?

   ``knowledge_chunks.content`` carries the original (but Arabic-
   normalized) chunk so the pipeline can rebuild the FTS5 index
   from scratch when needed. ``knowledge_fts.content`` carries the
   same normalized text for search. When we add embedding-based
   hybrid search (Phase 8), the chunks table becomes the source
   of truth for vector re-embedding without touching FTS5.

3. Why UNIQUE(doc_id, chunk_index) instead of UNIQUE(chunk_id)?

   ``chunk_id`` is a UUID and unique by construction. But
   ``(doc_id, chunk_index)`` expresses the INVARIANT that a doc
   has at most one chunk at position N -- which is what makes
   "replace chunks for this doc" a simple DELETE + INSERT
   without conflict. A duplicate ``(doc_id, chunk_index)`` is
   almost always a bug in the pipeline, and the UNIQUE
   constraint catches it.
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, Sequence[str], None] = "e5f6a1b2c3d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_fts5_available(conn) -> None:
    """Fail fast if the current SQLite build lacks FTS5.

    Every modern SQLite bundle supports FTS5, but a hand-compiled
    or legacy build might not. Failing here with a clear message
    beats failing much later during the first indexing run.
    """
    try:
        conn.execute(
            sa.text(
                "CREATE VIRTUAL TABLE _fts5_probe USING fts5(x)"
            )
        )
        conn.execute(sa.text("DROP TABLE _fts5_probe"))
    except Exception as exc:
        raise RuntimeError(
            "This SQLite build does not support FTS5. "
            "Phase 7 knowledge indexing requires FTS5. "
            "Install a Python build with FTS5-enabled SQLite "
            "(python.org wheels and most distros ship one)."
        ) from exc


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_fts5_available(bind)

    # ------------------------------------------------------------------
    # knowledge_sources
    # ------------------------------------------------------------------
    op.create_table(
        "knowledge_sources",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("project_id", sa.String(120), nullable=False),
        sa.Column(
            "source_kind",
            sa.String(40),
            nullable=False,
            server_default="project_knowledge",
        ),
        sa.Column("last_synced_at", sa.String(30), nullable=True),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "project_id",
            "source_kind",
            name="uq_knowledge_sources_project_kind",
        ),
    )
    op.create_index(
        "ix_knowledge_sources_project_id",
        "knowledge_sources",
        ["project_id"],
    )

    # ------------------------------------------------------------------
    # knowledge_docs
    # ------------------------------------------------------------------
    op.create_table(
        "knowledge_docs",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            sa.String(36),
            sa.ForeignKey(
                "knowledge_sources.id", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("file_path", sa.String(500), nullable=False),
        sa.Column("file_hash", sa.String(64), nullable=False),
        sa.Column("file_size", sa.Integer(), nullable=False),
        sa.Column("modified_at", sa.String(30), nullable=False),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "source_id",
            "file_path",
            name="uq_knowledge_docs_source_path",
        ),
    )
    op.create_index(
        "ix_knowledge_docs_source_id",
        "knowledge_docs",
        ["source_id"],
    )
    op.create_index(
        "ix_knowledge_docs_file_hash",
        "knowledge_docs",
        ["file_hash"],
    )

    # ------------------------------------------------------------------
    # knowledge_chunks
    # ------------------------------------------------------------------
    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column(
            "doc_id",
            sa.String(36),
            sa.ForeignKey(
                "knowledge_docs.id", ondelete="CASCADE"
            ),
            nullable=False,
        ),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("heading", sa.String(500), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(30), nullable=False),
        sa.Column("updated_at", sa.String(30), nullable=False),
        sa.UniqueConstraint(
            "doc_id",
            "chunk_index",
            name="uq_knowledge_chunks_doc_chunk",
        ),
    )
    op.create_index(
        "ix_knowledge_chunks_doc_id",
        "knowledge_chunks",
        ["doc_id"],
    )

    # ------------------------------------------------------------------
    # knowledge_fts -- FTS5 virtual table
    # ------------------------------------------------------------------
    #
    # Regular (not external-content) FTS5. See module docstring
    # design note 1 for why. ``unicode61 remove_diacritics 2`` is
    # the baseline tokenizer; Arabic normalization is applied
    # BEFORE insertion (see ``knowledge/normalize_ar.py``), so
    # the tokenizer only sees pre-normalized text.
    #
    # ``bm25(knowledge_fts)`` orders by relevance (lower = better).
    # SQLite computes it on demand for each query.
    op.execute(
        """
        CREATE VIRTUAL TABLE knowledge_fts USING fts5(
            chunk_id UNINDEXED,
            doc_id UNINDEXED,
            source_id UNINDEXED,
            project_id UNINDEXED,
            heading UNINDEXED,
            content,
            tokenize='unicode61 remove_diacritics 2'
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS knowledge_fts")
    op.drop_index(
        "ix_knowledge_chunks_doc_id", table_name="knowledge_chunks"
    )
    op.drop_table("knowledge_chunks")
    op.drop_index(
        "ix_knowledge_docs_file_hash", table_name="knowledge_docs"
    )
    op.drop_index(
        "ix_knowledge_docs_source_id", table_name="knowledge_docs"
    )
    op.drop_table("knowledge_docs")
    op.drop_index(
        "ix_knowledge_sources_project_id",
        table_name="knowledge_sources",
    )
    op.drop_table("knowledge_sources")
