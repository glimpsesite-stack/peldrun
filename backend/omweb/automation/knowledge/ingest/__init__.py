# backend/omweb/automation/knowledge/ingest/__init__.py

"""Ingestion pipeline for the derived knowledge index.

Bridges the canonical files on disk to the four indexed tables
(``knowledge_sources``, ``knowledge_docs``, ``knowledge_chunks``,
``knowledge_fts``). The pipeline is deterministic: given the same
file content, it produces byte-identical chunk rows.
"""

from __future__ import annotations

from omweb.automation.knowledge.ingest.pipeline import (
    IngestResult,
    ingest_document,
)

__all__ = ["IngestResult", "ingest_document"]
