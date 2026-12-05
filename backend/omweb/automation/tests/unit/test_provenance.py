# backend/omweb/automation/tests/unit/test_provenance.py

"""Unit tests for ``application/context/provenance.py``.

Covers the round-trip contract (``to_dict`` -> ``from_dict``),
the dedupe contract (same ``(source_type, source_id, chunk_id)``
collapses), and the hashing helpers.
"""

from __future__ import annotations

import pytest

from omweb.automation.application.context.provenance import (
    ContextReference,
    ProvenanceCollector,
    SourceType,
    content_hash_bytes,
    content_hash_text,
    dicts_to_refs,
    new_reference,
    refs_to_dicts,
)
from omweb.automation.shared.errors import ValidationError


_NOW = "2026-01-01T12:00:00Z"


class TestContextReference:
    def test_minimal_round_trip(self) -> None:
        ref = ContextReference(
            source_type=SourceType.INSTRUCTIONS,
            source_id="proj-instr-1",
            retrieved_at=_NOW,
        )
        d = ref.to_dict()
        assert d["source_type"] == "instructions"
        assert d["source_id"] == "proj-instr-1"
        assert d["chunk_id"] is None
        assert d["score"] is None

        back = ContextReference.from_dict(d)
        assert back == ref

    def test_full_round_trip(self) -> None:
        ref = ContextReference(
            source_type=SourceType.PROJECT_KNOWLEDGE,
            source_id="knowledge-doc-12",
            chunk_id="chunk-8",
            project_id="proj-1",
            content_hash="sha256:" + "a" * 64,
            retrieved_at=_NOW,
            score=0.87,
            extra={"file_path": ".peldrun/knowledge/manual.pdf", "page": 3},
        )
        back = ContextReference.from_dict(ref.to_dict())
        assert back == ref

    def test_empty_source_id_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ContextReference(
                source_type=SourceType.NOTEBOOK,
                source_id="",
                retrieved_at=_NOW,
            )

    def test_empty_retrieved_at_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ContextReference(
                source_type=SourceType.NOTEBOOK,
                source_id="nb-1",
                retrieved_at="",
            )

    def test_score_out_of_range_rejected(self) -> None:
        with pytest.raises(ValidationError):
            ContextReference(
                source_type=SourceType.PROJECT_MEMORY,
                source_id="mem-1",
                retrieved_at=_NOW,
                score=1.5,
            )
        with pytest.raises(ValidationError):
            ContextReference(
                source_type=SourceType.PROJECT_MEMORY,
                source_id="mem-1",
                retrieved_at=_NOW,
                score=-0.1,
            )

    def test_unknown_source_type_rejected_on_parse(self) -> None:
        with pytest.raises(ValidationError):
            ContextReference.from_dict(
                {
                    "source_type": "not.a.real.source",
                    "source_id": "x",
                    "retrieved_at": _NOW,
                }
            )

    def test_missing_source_type_rejected_on_parse(self) -> None:
        with pytest.raises(ValidationError):
            ContextReference.from_dict(
                {"source_id": "x", "retrieved_at": _NOW}
            )

    def test_dedupe_key_ignores_score(self) -> None:
        a = ContextReference(
            source_type=SourceType.PROJECT_KNOWLEDGE,
            source_id="doc-1",
            chunk_id="chunk-1",
            retrieved_at=_NOW,
            score=0.5,
        )
        b = ContextReference(
            source_type=SourceType.PROJECT_KNOWLEDGE,
            source_id="doc-1",
            chunk_id="chunk-1",
            retrieved_at=_NOW,
            score=0.9,
        )
        assert a.dedupe_key() == b.dedupe_key()


class TestHashing:
    def test_hash_bytes_deterministic(self) -> None:
        h1 = content_hash_bytes(b"hello")
        h2 = content_hash_bytes(b"hello")
        assert h1 == h2
        assert h1.startswith("sha256:")
        assert len(h1) == len("sha256:") + 64

    def test_hash_bytes_differs(self) -> None:
        h1 = content_hash_bytes(b"hello")
        h2 = content_hash_bytes(b"world")
        assert h1 != h2

    def test_hash_text_matches_bytes(self) -> None:
        assert content_hash_text("hello") == content_hash_bytes(
            b"hello"
        )


class TestFactory:
    def test_new_reference_accepts_string_source_type(self) -> None:
        ref = new_reference(
            source_type="project_knowledge",
            source_id="doc-1",
            retrieved_at=_NOW,
        )
        assert ref.source_type is SourceType.PROJECT_KNOWLEDGE

    def test_new_reference_accepts_enum(self) -> None:
        ref = new_reference(
            source_type=SourceType.NOTEBOOK,
            source_id="nb-1",
            retrieved_at=_NOW,
        )
        assert ref.source_type is SourceType.NOTEBOOK


class TestBatchHelpers:
    def test_refs_to_dicts_round_trip(self) -> None:
        refs = [
            new_reference(
                source_type=SourceType.PROJECT_MEMORY,
                source_id="mem-1",
                retrieved_at=_NOW,
            ),
            new_reference(
                source_type=SourceType.PROJECT_KNOWLEDGE,
                source_id="doc-1",
                chunk_id="chunk-2",
                retrieved_at=_NOW,
                score=0.5,
            ),
        ]
        dicts = refs_to_dicts(refs)
        assert len(dicts) == 2
        back = dicts_to_refs(dicts)
        assert back == refs


class TestCollector:
    def test_empty_collector(self) -> None:
        c = ProvenanceCollector()
        assert len(c) == 0
        assert c.snapshot() == ()
        assert c.to_dicts() == []

    def test_dedupe_same_chunk_different_scores(self) -> None:
        c = ProvenanceCollector()
        added1 = c.add(
            new_reference(
                source_type=SourceType.PROJECT_KNOWLEDGE,
                source_id="doc-1",
                chunk_id="chunk-1",
                retrieved_at=_NOW,
                score=0.5,
            )
        )
        added2 = c.add(
            new_reference(
                source_type=SourceType.PROJECT_KNOWLEDGE,
                source_id="doc-1",
                chunk_id="chunk-1",
                retrieved_at=_NOW,
                score=0.9,
            )
        )
        assert added1 is True
        assert added2 is False
        assert len(c) == 1
        # First occurrence wins (0.5)
        assert c.snapshot()[0].score == 0.5

    def test_different_chunks_not_deduped(self) -> None:
        c = ProvenanceCollector()
        c.add(
            new_reference(
                source_type=SourceType.PROJECT_KNOWLEDGE,
                source_id="doc-1",
                chunk_id="chunk-1",
                retrieved_at=_NOW,
            )
        )
        c.add(
            new_reference(
                source_type=SourceType.PROJECT_KNOWLEDGE,
                source_id="doc-1",
                chunk_id="chunk-2",
                retrieved_at=_NOW,
            )
        )
        assert len(c) == 2

    def test_extend_returns_new_count(self) -> None:
        c = ProvenanceCollector()
        first = c.extend(
            [
                new_reference(
                    source_type=SourceType.NOTEBOOK,
                    source_id="nb-1",
                    chunk_id="p-1",
                    retrieved_at=_NOW,
                ),
                new_reference(
                    source_type=SourceType.NOTEBOOK,
                    source_id="nb-1",
                    chunk_id="p-2",
                    retrieved_at=_NOW,
                ),
            ]
        )
        assert first == 2

        # Re-add same two + one new
        second = c.extend(
            [
                new_reference(
                    source_type=SourceType.NOTEBOOK,
                    source_id="nb-1",
                    chunk_id="p-1",
                    retrieved_at=_NOW,
                ),
                new_reference(
                    source_type=SourceType.NOTEBOOK,
                    source_id="nb-1",
                    chunk_id="p-2",
                    retrieved_at=_NOW,
                ),
                new_reference(
                    source_type=SourceType.NOTEBOOK,
                    source_id="nb-1",
                    chunk_id="p-3",
                    retrieved_at=_NOW,
                ),
            ]
        )
        assert second == 1
        assert len(c) == 3


__all__: list[str] = []
