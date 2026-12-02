# backend/omweb/automation/knowledge/__init__.py

"""Derived knowledge index for the automation platform.

This package contains:
  * ``normalize_ar``   -- Arabic text normalization (no DB)
  * ``chunking``       -- heading-aware Markdown chunking
  * ``retrieval``      -- FTS5-backed search over the derived index

The pipeline that ingests files from ``.peldrun/knowledge/`` lands
in Phase 7 batch 3. Everything here is pure Python or reads
through an ``AsyncSession`` -- no filesystem, no HTTP, no LLM.
"""

from __future__ import annotations

from omweb.automation.knowledge.chunking import (
    Chunk,
    chunk_markdown,
)
from omweb.automation.knowledge.normalize_ar import (
    normalize_arabic,
)

__all__ = ["Chunk", "chunk_markdown", "normalize_arabic"]
