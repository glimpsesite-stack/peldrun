# backend/omweb/automation/tests/integration/test_sync.py

"""Integration tests for ``sync_project_knowledge``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.models.knowledge import (
    KnowledgeDocModel,
)
from omweb.automation.knowledge.sync import (
    sync_project_knowledge,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


def _write_knowledge_file(
    workspace: Path, name: str, content: str
) -> Path:
    """Create <workspace>/.peldrun/knowledge/<name> with content."""
    folder = workspace / ".peldrun" / "knowledge"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


class TestSync:
    async def test_first_sync_indexes_then_second_skips(
        self,
        db_config: DatabaseConfig,
        tmp_path: Path,
    ) -> None:
        """Files indexed on first pass, skipped on second."""
        _write_knowledge_file(
            tmp_path, "a.md", "# A\n\nAlpha content."
        )
        _write_knowledge_file(
            tmp_path, "b.md", "# B\n\nBeta content."
        )

        # First sync.
        async with db_config.session_factory() as s1:
            result = await sync_project_knowledge(
                s1,
                project_id="proj-sync",
                workspace_path=tmp_path,
                now_iso=_NOW,
            )
            await s1.commit()

        assert result.files_seen == 2
        assert result.ingested == 2
        assert result.skipped == 0
        assert result.deleted == 0

        # Second sync -- no changes.
        async with db_config.session_factory() as s2:
            result2 = await sync_project_knowledge(
                s2,
                project_id="proj-sync",
                workspace_path=tmp_path,
                now_iso=_NOW,
            )
            await s2.commit()

        assert result2.files_seen == 2
        assert result2.ingested == 0
        assert result2.skipped == 2

    async def test_deleted_file_removed_from_index(
        self,
        db_config: DatabaseConfig,
        tmp_path: Path,
    ) -> None:
        """A file deleted on disk disappears from docs + FTS."""
        a_path = _write_knowledge_file(
            tmp_path, "a.md", "# A\n\nAlpha."
        )
        _write_knowledge_file(
            tmp_path, "b.md", "# B\n\nBeta."
        )

        # First sync -- both present.
        async with db_config.session_factory() as s1:
            await sync_project_knowledge(
                s1,
                project_id="proj-del",
                workspace_path=tmp_path,
                now_iso=_NOW,
            )
            await s1.commit()

        # Delete ``a.md`` on disk.
        a_path.unlink()

        # Second sync -- one doc should be gone.
        async with db_config.session_factory() as s2:
            result = await sync_project_knowledge(
                s2,
                project_id="proj-del",
                workspace_path=tmp_path,
                now_iso=_NOW,
            )
            await s2.commit()

        assert result.deleted == 1

        # Verify DB state.
        async with db_config.session_factory() as s3:
            docs = (
                await s3.execute(
                    select(KnowledgeDocModel).where(
                        KnowledgeDocModel.file_path.contains(
                            "a.md"
                        )
                    )
                )
            ).scalars().all()
            assert docs == []

            fts_row = await s3.execute(
                text(
                    "SELECT COUNT(*) FROM knowledge_fts "
                    "WHERE project_id = 'proj-del'"
                )
            )
            # Only the surviving doc (b.md) contributes FTS rows.
            # Its content has one chunk, so count is 1.
            assert fts_row.scalar_one() == 1
