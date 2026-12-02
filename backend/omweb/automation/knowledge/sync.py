# backend/omweb/automation/knowledge/sync.py

"""Reindex a project's knowledge folder into the derived index.

Reads every visible file under ``<workspace>/.peldrun/knowledge/``,
compares its hash against ``knowledge_docs``, and re-ingests only
files whose content changed. Files that no longer exist on disk
have their docs (and chunks, and FTS rows) removed.

Design notes
------------

1. **Single transaction per sync.**

   The whole pass runs inside the caller's transaction. A crash
   mid-sync rolls back EVERYTHING -- the index remains at its
   previous state, and the next sync call retries cleanly.

2. **The disk is the source of truth.**

   ``knowledge_sources`` is created lazily on first sync. Its
   ``last_synced_at`` is only updated after a successful pass.
   The sync does NOT touch ``.peldrun/knowledge/`` -- that
   folder belongs to the user.

3. **Files that fail to read are logged, not fatal.**

   A single unreadable file must not abort the whole sync. The
   function records the error in ``SyncResult.errors`` and
   continues. The next sync retries the file automatically
   (its hash simply won't match if it eventually becomes
   readable).

4. **Deletion uses the recorded file_path, not the filesystem.**

   Deleted files are identified by "present in DB but absent
   from disk", not by scanning the filesystem for missing
   paths. This is intentional: the DB is the record of what we
   indexed, and only the DB can tell us what needs to be
   removed from the FTS index.

5. **No commit. No error swallowing of DB errors.**

   Disk errors are logged and skipped (defensive). DB errors
   propagate so the caller can decide to retry, alert, or fail
   the automation step. This is the same boundary the
   repositories follow.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.knowledge import (
    KnowledgeChunkModel,
    KnowledgeDocModel,
    KnowledgeSourceModel,
)
from omweb.automation.knowledge.chunking import DEFAULT_TARGET_CHARS
from omweb.automation.knowledge.ingest.pipeline import (
    IngestResult,
    ingest_document,
)
from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


logger = logging.getLogger(
    "omweb.automation.knowledge.sync"
)


_SOURCE_KIND_PROJECT_KNOWLEDGE = "project_knowledge"


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Summary of one sync pass.

    Attributes:
        source_id: ``knowledge_sources.id`` used for this project.
        files_seen: Number of files discovered on disk.
        ingested: Number of docs re-indexed (new or changed).
        skipped: Number of docs whose hash was unchanged.
        deleted: Number of docs removed from the index.
        errors: One tuple entry per file that failed to read
            (path + message). Does NOT include DB errors -- those
            propagate as exceptions.
    """

    source_id: str
    files_seen: int
    ingested: int
    skipped: int
    deleted: int
    errors: tuple[tuple[str, str], ...] = field(default_factory=tuple)


async def sync_project_knowledge(
    session: AsyncSession,
    *,
    project_id: str,
    workspace_path: Path | str,
    now_iso: str,
    target_chars: int = DEFAULT_TARGET_CHARS,
) -> SyncResult:
    """Re-sync one project's knowledge index from disk.

    The caller owns the transaction -- this function does NOT
    commit. The typical caller is a worker that opens a fresh
    session, calls ``sync_project_knowledge``, then commits.
    """
    if not isinstance(project_id, str) or not project_id.strip():
        raise ValidationError(
            "sync_project_knowledge requires a non-empty project_id.",
            extra={"project_id": project_id},
        )
    workspace = Path(workspace_path)

    # ---- Ensure the source row exists ---------------------------
    source = await _get_or_create_source(
        session,
        project_id=project_id.strip(),
        now_iso=now_iso,
    )

    # ---- List files on disk ------------------------------------
    # Lazy import: keeps the module free of ``omweb.projects``
    # imports at load time.
    from omweb.projects.project_prompting import (
        list_knowledge_files,
    )

    try:
        disk_files = list_knowledge_files(workspace) or []
    except Exception as exc:
        # Listing failure is fatal for this pass -- we cannot
        # know what changed if we cannot see the disk.
        logger.exception(
            "knowledge.sync.list_failed",
            extra={"project_id": project_id},
        )
        raise ValidationError(
            f"Cannot list knowledge files: {exc}",
            extra={"project_id": project_id},
        ) from exc

    # ---- Load current docs -------------------------------------
    stmt = select(KnowledgeDocModel).where(
        KnowledgeDocModel.source_id == source.id
    )
    existing_docs: dict[str, KnowledgeDocModel] = {
        d.file_path: d
        for d in (await session.execute(stmt)).scalars().all()
    }

    # ---- Sync each disk file -----------------------------------
    ingested = 0
    skipped = 0
    errors: list[tuple[str, str]] = []
    seen_paths: set[str] = set()

    for item in disk_files:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        rel_path = item.get("path")
        if not isinstance(name, str) or not isinstance(rel_path, str):
            continue
        seen_paths.add(rel_path)

        try:
            full_path = workspace / rel_path
            content = full_path.read_text(
                encoding="utf-8", errors="replace"
            )
            stat = full_path.stat()
            modified_at = datetime.fromtimestamp(
                stat.st_mtime, tz=timezone.utc
            ).isoformat().replace("+00:00", "Z")
        except OSError as exc:
            logger.warning(
                "knowledge.sync.read_failed",
                extra={
                    "project_id": project_id,
                    "file_path": rel_path,
                    "error": str(exc),
                },
            )
            errors.append((rel_path, str(exc)))
            continue

        result: IngestResult = await ingest_document(
            session,
            source_id=source.id,
            project_id=project_id.strip(),
            file_path=rel_path,
            content=content,
            modified_at=modified_at,
            now_iso=now_iso,
            target_chars=target_chars,
        )
        if result.skipped:
            skipped += 1
        else:
            ingested += 1

    # ---- Delete docs that no longer exist ----------------------
    deleted = 0
    for path, doc in existing_docs.items():
        if path in seen_paths:
            continue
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
        await session.delete(doc)
        deleted += 1

    # ---- Update last_synced_at ---------------------------------
    source.last_synced_at = now_iso
    source.updated_at = now_iso

    logger.info(
        "knowledge.sync.completed",
        extra={
            "project_id": project_id,
            "source_id": source.id,
            "files_seen": len(disk_files),
            "ingested": ingested,
            "skipped": skipped,
            "deleted": deleted,
            "errors": len(errors),
        },
    )

    return SyncResult(
        source_id=source.id,
        files_seen=len(disk_files),
        ingested=ingested,
        skipped=skipped,
        deleted=deleted,
        errors=tuple(errors),
    )


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


async def _get_or_create_source(
    session: AsyncSession,
    *,
    project_id: str,
    now_iso: str,
) -> KnowledgeSourceModel:
    """Return the source row for ``project_id``, creating if needed."""
    stmt = select(KnowledgeSourceModel).where(
        KnowledgeSourceModel.project_id == project_id,
        KnowledgeSourceModel.source_kind
        == _SOURCE_KIND_PROJECT_KNOWLEDGE,
    )
    source = (await session.execute(stmt)).scalar_one_or_none()
    if source is not None:
        return source
    source = KnowledgeSourceModel(
        id=new_id(),
        project_id=project_id,
        source_kind=_SOURCE_KIND_PROJECT_KNOWLEDGE,
        last_synced_at=None,
        created_at=now_iso,
        updated_at=now_iso,
    )
    session.add(source)
    await session.flush()
    return source


__all__ = ["SyncResult", "sync_project_knowledge"]
