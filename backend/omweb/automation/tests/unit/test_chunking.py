# backend/omweb/automation/tests/unit/test_chunking.py

"""Unit tests for Markdown chunking."""

from __future__ import annotations

import pytest

from omweb.automation.knowledge.chunking import (
    Chunk,
    chunk_markdown,
)


class TestChunkMarkdown:
    def test_heading_split(self) -> None:
        """Each heading starts a new chunk."""
        content = (
            "# First\n"
            "\n"
            "Body one.\n"
            "\n"
            "## Second\n"
            "\n"
            "Body two.\n"
        )
        chunks = chunk_markdown(content, target_chars=500)
        assert len(chunks) == 2
        assert chunks[0].heading == "# First"
        assert "Body one." in chunks[0].content
        assert chunks[1].heading == "## Second"
        assert "Body two." in chunks[1].content
        # Indices are 0-based and sequential.
        assert [c.index for c in chunks] == [0, 1]

    def test_empty_content_returns_empty(self) -> None:
        assert chunk_markdown("") == []
        assert chunk_markdown("   \n\n  ") == []
