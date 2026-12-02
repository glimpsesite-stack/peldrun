# backend/omweb/automation/tests/integration/test_fts_search.py

"""Integration tests for FTS5 search via the ingest pipeline."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.knowledge.ingest.pipeline import (
    ingest_document,
)
from omweb.automation.knowledge.retrieval.fts import (
    SqliteKnowledgeSearch,
)
from omweb.automation.knowledge.sync import (
    _get_or_create_source,
)
from omweb.automation.shared.db.session import DatabaseConfig


pytestmark = pytest.mark.asyncio

_NOW = "2025-01-01T10:00:00Z"


@pytest_asyncio.fixture
async def session(db_config: DatabaseConfig) -> AsyncIterator[AsyncSession]:
    async with db_config.session_factory() as sess:
        yield sess


class TestFtsSearch:
    async def test_ingest_then_search_returns_chunk(
        self, session: AsyncSession
    ) -> None:
        """Ingested content is searchable via FTS5."""
        source = await _get_or_create_source(
            session, project_id="proj-1", now_iso=_NOW
        )
        await ingest_document(
            session,
            source_id=source.id,
            project_id="proj-1",
            file_path=".peldrun/knowledge/a.md",
            content="# Deployment\n\nUse Kubernetes for production.",
            modified_at=_NOW,
            now_iso=_NOW,
        )
        await session.commit()

        search = SqliteKnowledgeSearch(session)
        hits = await search.search("proj-1", "Kubernetes")

        assert len(hits) == 1
        assert "Kubernetes" in hits[0].content
        assert hits[0].heading == "# Deployment"

    async def test_arabic_variant_match(
        self, session: AsyncSession
    ) -> None:
        """Query variant matches normalized content."""
        source = await _get_or_create_source(
            session, project_id="proj-2", now_iso=_NOW
        )
        # Content has "أحمد" (alef hamza). Query uses "احمد"
        # (bare alef). Both normalize to "احمد".
        await ingest_document(
            session,
            source_id=source.id,
            project_id="proj-2",
            file_path=".peldrun/knowledge/names.md",
            content="# الفريق\n\nأحمد مسؤول النشر.",
            modified_at=_NOW,
            now_iso=_NOW,
        )
        await session.commit()

        search = SqliteKnowledgeSearch(session)
        hits = await search.search("proj-2", "احمد")

        assert len(hits) == 1
        assert "احمد" in hits[0].content
