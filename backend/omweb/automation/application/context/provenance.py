# backend/omweb/automation/application/context/provenance.py

"""Context provenance: track which sources fed a run.

Every piece of knowledge, memory, or project instruction passed
to the model MUST be tagged with its origin so the run record
can answer, months later:

    * Which sources did the model actually read?
    * Which chunk of which file?
    * Was the file's content identical to what the model saw?
    * If the file changed since, is the answer still supported?

The plan (§17) makes this non-negotiable: "every piece of
information passed to the model must have a reference."

Shape
-----

One reference, as stored on ``runs.run_context_refs`` and
returned by the context resolver::

    {
        "source_type": "project_knowledge",
        "source_id": "knowledge-doc-12",
        "chunk_id": "chunk-8",
        "project_id": "project-123",
        "content_hash": "sha256:...",
        "retrieved_at": "2026-12-02T10:00:00Z",
        "score": 0.87,
        "extra": {"file_path": ".peldrun/knowledge/manual.pdf", "page": 3}
    }

``ContextReference`` is a frozen dataclass so it is hashable,
comparable by value, and safe to accumulate in sets during a
single resolver pass. ``ProvenanceCollector`` is the mutable
companion that use cases hold while resolving -- it dedupes by
``(source_type, source_id, chunk_id)`` so the same chunk
retrieved twice is recorded once.

Design notes
------------

1. **source_type is an enum, not a free string.**
   A typo like ``"project_knowlege"`` would silently create a
   reference the UI cannot render. The ``SourceType`` enum is
   the single source of truth; ``from_dict`` rejects unknown
   values, which means a corrupt reference from an old version
   of the platform fails loudly instead of corrupting the audit
   trail.

2. **content_hash is optional but strongly preferred.**
   Sources that can compute it (files, notebook pages) always
   should; sources that cannot (a live web fetch, a memory
   search whose storage does not hash) pass ``None``. The
   distinction matters: a missing hash means "we cannot prove
   the source was identical", a mismatched hash means "the
   source changed". Both are useful; they are not the same.

3. **``extra`` is source-specific.**
   File paths, page numbers, memory IDs, task IDs -- anything
   the UI needs to deep-link to the source. Stored as a
   dict so adding a new source type does not require a schema
   change.

4. **Retrieval score is not content.**
   ``score`` lives on the reference for the operator's benefit
   (why was this chunk picked?). It is NOT included in the
   ``dedupe_key`` because two retrievals of the same chunk with
   slightly different scores are still the same source chunk.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterable

from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Source types
# ---------------------------------------------------------------------------


class SourceType(StrEnum):
    """Where a context reference came from.

    Names are stable strings (Stored in ``run_context_refs``);
    renaming a member is a schema change. Adding a member is safe
    -- readers that do not recognize it fail ``from_dict`` but
    never corrupt existing records.
    """

    PROJECT_MEMORY = "project_memory"
    PROJECT_KNOWLEDGE = "project_knowledge"
    NOTEBOOK = "notebook"
    INSTRUCTIONS = "instructions"
    PROJECT_TASKS = "project_tasks"
    ATTACHMENT = "attachment"
    EXTERNAL_URL = "external_url"


# ---------------------------------------------------------------------------
# Reference
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContextReference:
    """One source used in a single run.

    Attributes:
        source_type: See ``SourceType``.
        source_id: Opaque ID of the containing resource (file
            path, memory ID, notebook ID, task ID).
        chunk_id: Sub-identifier within the source (page,
            section, FTS hit position). ``None`` when the
            source is used whole (e.g. an instruction block).
        project_id: Project scope, or ``None`` for global.
        content_hash: ``"sha256:<hex>"`` or ``None``.
        retrieved_at: ISO 8601 UTC timestamp.
        score: Retrieval score in [0, 1], or ``None`` when the
            source was used whole (instructions, tasks).
        extra: Source-specific extras (file_path, page,
            memory_id, ...).
    """

    source_type: SourceType
    source_id: str
    retrieved_at: str
    chunk_id: str | None = None
    project_id: str | None = None
    content_hash: str | None = None
    score: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.source_id or not self.source_id.strip():
            raise ValidationError(
                "ContextReference.source_id must be non-empty.",
            )
        if not self.retrieved_at or not self.retrieved_at.strip():
            raise ValidationError(
                "ContextReference.retrieved_at must be non-empty.",
            )
        if self.content_hash is not None:
            if not isinstance(self.content_hash, str):
                raise ValidationError(
                    "content_hash must be a string or None.",
                )
            if not self.content_hash.startswith("sha256:"):
                raise ValidationError(
                    "content_hash must start with 'sha256:'.",
                    extra={"value": self.content_hash},
                )
        if self.score is not None:
            if not isinstance(self.score, (int, float)):
                raise ValidationError(
                    "score must be a float or None.",
                )
            if self.score < 0.0 or self.score > 1.0:
                raise ValidationError(
                    "score must be in [0, 1].",
                    extra={"score": self.score},
                )
        if not isinstance(self.extra, dict):
            raise ValidationError(
                "extra must be a dict.",
            )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Return the JSON-safe representation."""
        return {
            "source_type": self.source_type.value,
            "source_id": self.source_id,
            "chunk_id": self.chunk_id,
            "project_id": self.project_id,
            "content_hash": self.content_hash,
            "retrieved_at": self.retrieved_at,
            "score": self.score,
            "extra": dict(self.extra),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ContextReference":
        """Parse a reference from a stored dict.

        Raises ``ValidationError`` on unknown ``source_type`` or
        missing required fields. Old records whose ``source_type``
        is not in the current enum will fail here -- that is
        intentional, because silently coercing them to a fallback
        would corrupt the audit trail.
        """
        if not isinstance(raw, dict):
            raise ValidationError(
                "Reference must be a dict.",
                extra={"type": type(raw).__name__},
            )
        try:
            source_type = SourceType(raw["source_type"])
        except KeyError as exc:
            raise ValidationError(
                "Reference is missing 'source_type'.",
            ) from exc
        except ValueError as exc:
            raise ValidationError(
                f"Unknown source_type {raw.get('source_type')!r}.",
                extra={"source_type": raw.get("source_type")},
            ) from exc

        return cls(
            source_type=source_type,
            source_id=str(raw.get("source_id", "")),
            chunk_id=(
                str(raw["chunk_id"])
                if raw.get("chunk_id") is not None
                else None
            ),
            project_id=(
                str(raw["project_id"])
                if raw.get("project_id") is not None
                else None
            ),
            content_hash=(
                str(raw["content_hash"])
                if raw.get("content_hash") is not None
                else None
            ),
            retrieved_at=str(raw.get("retrieved_at", "")),
            score=(
                float(raw["score"])
                if raw.get("score") is not None
                else None
            ),
            extra=dict(raw.get("extra") or {}),
        )

    # ------------------------------------------------------------------
    # Identity
    # ------------------------------------------------------------------

    def dedupe_key(self) -> tuple[str, str, str | None]:
        """Stable identity used to collapse duplicate references.

        Two retrievals of the same chunk with different scores
        are the same reference for provenance purposes.
        """
        return (self.source_type.value, self.source_id, self.chunk_id)


# ---------------------------------------------------------------------------
# Hashing
# ---------------------------------------------------------------------------


def content_hash_bytes(data: bytes) -> str:
    """Return the ``sha256:<hex>`` hash of ``data``."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


def content_hash_text(text: str) -> str:
    """Return the ``sha256:<hex>`` hash of ``text`` (UTF-8 encoded)."""
    return content_hash_bytes(text.encode("utf-8"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def new_reference(
    *,
    source_type: SourceType | str,
    source_id: str,
    retrieved_at: str,
    chunk_id: str | None = None,
    project_id: str | None = None,
    content_hash: str | None = None,
    score: float | None = None,
    extra: dict[str, Any] | None = None,
) -> ContextReference:
    """Convenience factory that accepts strings for ``source_type``.

    Lets call sites use the enum or its ``.value`` interchangeably
    without each caller having to remember which one
    ``ContextReference`` accepts.
    """
    return ContextReference(
        source_type=SourceType(source_type),
        source_id=source_id,
        retrieved_at=retrieved_at,
        chunk_id=chunk_id,
        project_id=project_id,
        content_hash=content_hash,
        score=score,
        extra=extra or {},
    )


def refs_to_dicts(
    refs: Iterable[ContextReference],
) -> list[dict[str, Any]]:
    """Serialize a sequence of references (order preserved)."""
    return [r.to_dict() for r in refs]


def dicts_to_refs(
    raws: Iterable[dict[str, Any]],
) -> list[ContextReference]:
    """Parse a stored sequence, propagating the first parse error."""
    return [ContextReference.from_dict(r) for r in raws]


# ---------------------------------------------------------------------------
# Collector
# ---------------------------------------------------------------------------


class ProvenanceCollector:
    """Accumulate references during one context resolver pass.

    Usage::

        collector = ProvenanceCollector()
        for hit in await search_kb(query):
            collector.add(new_reference(...))
            collector.add(new_reference(...))  # same chunk -> deduped
        snapshot = collector.snapshot()  # tuple of unique refs

    Dedup key is ``(source_type, source_id, chunk_id)``. The
    first occurrence wins; later duplicates with updated scores
    are ignored (the source content is what matters for
    provenance, not the score of the last query).
    """

    def __init__(self) -> None:
        self._seen: dict[
            tuple[str, str, str | None], ContextReference
        ] = {}

    def add(self, ref: ContextReference) -> bool:
        """Add one reference. Returns True if new, False if dup."""
        key = ref.dedupe_key()
        if key in self._seen:
            return False
        self._seen[key] = ref
        return True

    def extend(
        self, refs: Iterable[ContextReference]
    ) -> int:
        """Add many references. Returns the count of NEW ones."""
        added = 0
        for ref in refs:
            if self.add(ref):
                added += 1
        return added

    def snapshot(self) -> tuple[ContextReference, ...]:
        """Immutable view of every unique reference collected."""
        return tuple(self._seen.values())

    def to_dicts(self) -> list[dict[str, Any]]:
        """Serialized view, ready for storage."""
        return refs_to_dicts(self._seen.values())

    def __len__(self) -> int:
        return len(self._seen)


__all__ = [
    "ContextReference",
    "ProvenanceCollector",
    "SourceType",
    "content_hash_bytes",
    "content_hash_text",
    "dicts_to_refs",
    "new_reference",
    "refs_to_dicts",
]
