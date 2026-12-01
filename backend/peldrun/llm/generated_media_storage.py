# backend/peldrun/llm/generated_media_storage.py
"""
PELDRUN Generated Media Storage (Phase 3).

Persists generated images from LLM responses to disk, registers them
with the artifact system, and returns a reference-bearing
``LLMOutputPart`` suitable for streaming and history storage.

Design invariants
-----------------

1. **No parallel filesystem.**
   Generated images are written under
   ``{workspace_root}/generated_images/`` — inside the workspace that
   the existing ``ArtifactManager`` already owns and scans. The
   manager's ``scan_mutations`` discovers the files on the next
   reconciliation pass even if explicit registration was skipped,
   so no orphan files can accumulate outside the artifact index.

2. **Artifact registration is the durable path.**
   Every persisted image is registered via
   ``ArtifactManager.arecord_mutation``. The resulting
   ``ArtifactRef.artifact_id`` becomes the public ``file_id`` used by
   the retrieval endpoint. Because ``artifact_id`` is stable across
   revisions and lives in the append-only ``artifact_history``
   ledger, the reference survives process restarts.

3. **Graceful degradation, not silent failure.**
   If registration raises (SQLite lock, disk full, permissions), the
   FILE IS STILL WRITTEN and the caller receives a synthetic
   ``file_id`` (``gen_<hex>``). The image is usable for the current
   turn; it will NOT be retrievable after a restart because it is
   missing from the artifact ledger. A warning is logged with the
   exact path so an operator can recover the file manually.

4. **Validation precedes writes.**
   ``validate_image_bytes`` runs BEFORE any filesystem call. Malformed
   or oversized payloads are rejected with ``ValueError`` so no
   crafted provider response can write garbage to disk or exhaust
   the workspace with 64 GiB junk.

5. **Safe filenames only.**
   ``generate_safe_filename`` produces a UUID-derived ASCII name. The
   provider's original filename — if any — is NEVER used. Path
   traversal, null bytes, and Unicode trickery are prevented at the
   source.

6. **Forward-compatible URL.**
   The returned part's ``url`` is ``/api/generated-media/{file_id}``.
   This endpoint is implemented in Phase 4. Consumers that fetch it
   BEFORE Phase 4 ships will receive 404 — that is expected and
   handled by the frontend's error fallback. The ``file_id`` and
   ``artifact_id`` fields are the authoritative durable references
   and must be preferred over ``url`` when both are available.

7. **Async throughout.**
   Public methods are async. Underlying I/O (file write, SQLite) is
   dispatched via ``asyncio.to_thread`` inside the modules that
   already own those resources. No manual executor management here.

See also
--------

    * ``backend/peldrun/llm/output_media.py``        — LLMOutputPart
    * ``backend/peldrun/artifacts/manager.py``       — ArtifactManager
    * ``backend/peldrun/artifacts/store.py``         — SqliteArtifactStore
    * ``backend/peldrun/llm/stream_normalizer.py``   — persist callback
    * ``backend/peldrun/runtime/contract.py``        — WorkspaceContext
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
from uuid import uuid4

from peldrun.artifacts.manager import ArtifactManager
from peldrun.artifacts.store import (
    SqliteArtifactStore,
    get_artifact_store,
)
from peldrun.llm.output_media import (
    LLMOutputPart,
    ValidationStatus,
    generate_safe_filename,
    validate_image_bytes,
)

logger = logging.getLogger("peldrun.llm.generated_media_storage")


# ---------------------------------------------------------------------------
# Storage context
# ---------------------------------------------------------------------------


@dataclass
class MediaStorageContext:
    """
    Immutable run-scoped context required to persist generated media.

    Populated once per run by the caller (executor / dispatcher) from
    its ``WorkspaceContext`` plus the run's identity fields.

    Fields
    ------
    workspace_root
        Absolute path of the workspace directory. Generated images are
        written under ``{workspace_root}/generated_images/``. Must be
        an existing directory by the time ``persist_image`` runs —
        callers are responsible for ``mkdir``ing it before this context
        is built.
    workspace_id
        The ArtifactManager's workspace key. Usually equals the
        ``WorkspaceContext.workspace_id`` (chat_id or a project-scoped
        identifier). Used by SQLite to route artifact rows.
    chat_id / project_id
        Attribution fields, forwarded to artifact registration. May be
        ``None`` when the caller runs outside a chat/project boundary
        (rare; e.g. internal tooling). ``None`` values are preserved
        end-to-end.
    run_id / job_id
        Attribution fields written into ``artifact_history`` so that
        the generated image can be traced back to the run that produced
        it. Both optional.
    provider / model
        Diagnostic attribution merged into the reference part's
        ``metadata`` dict. Optional; when both are ``None``, no provider
        keys are added.
    """

    workspace_root: Path
    workspace_id: str
    chat_id: Optional[str] = None
    project_id: Optional[str] = None
    run_id: Optional[str] = None
    job_id: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None

    def __post_init__(self) -> None:
        # Normalize Path once. Accept both str and Path.
        self.workspace_root = Path(self.workspace_root).resolve()


# ---------------------------------------------------------------------------
# Storage implementation
# ---------------------------------------------------------------------------


class GeneratedMediaStorage:
    """
    Persist generated media items to the workspace and register them.

    One instance per run. Holds the run's ``ArtifactManager`` (whose
    baseline was already snapshotted by the caller — see
    ``build_media_storage``) and the global SQLite store. Safe to reuse
    across multiple ``persist_image`` calls within a single run — each
    call is independent and transactional at the artifact level.
    """

    def __init__(
        self,
        context: MediaStorageContext,
        *,
        artifact_manager: Optional[ArtifactManager] = None,
        store: Optional[SqliteArtifactStore] = None,
    ) -> None:
        self.context = context
        self._artifact_manager = artifact_manager
        self._store = store or get_artifact_store()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def persist_image(
        self,
        part: LLMOutputPart,
    ) -> LLMOutputPart:
        """
        Persist an inline image ``LLMOutputPart`` and return a
        reference-bearing part.

        Input states
        ------------
        * ``data`` set, ``file_id`` unset (inline bytes):
            → write file, register artifact, return reference part.
        * ``file_id`` set, ``data`` unset (already persisted):
            → return unchanged. Idempotent — callers may retry the
              persist step without duplicating files.
        * ``type != "image"``:
            → raise ``ValueError``. Routing a text/file part through
              this method is a caller bug.
        * ``data`` set but validation fails:
            → raise ``ValueError``. Bad bytes are NEVER written.
        * ``data`` unset AND ``file_id`` unset:
            → raise ``ValueError``. Malformed part.

        Returned part fields
        --------------------
        * ``type``: ``"image"``
        * ``mime_type``: authoritative MIME (from magic bytes, not the
          provider's claim)
        * ``file_id``: ``artifact_ref.artifact_id`` when registered,
          otherwise ``f"gen_{uuid}"``
        * ``artifact_id``: same as ``file_id`` when registered
        * ``url``: ``"/api/generated-media/{file_id}"`` (Phase 4 route)
        * ``sha256`` / ``width`` / ``height`` / ``size_bytes``:
          authoritative from validation
        * ``metadata``: input metadata merged with
          ``relative_path``, ``workspace_id``, and (when available)
          ``provider`` / ``model``
        * ``data``: ``None`` — bytes are on disk, not in the part
        """
        # ---------- Idempotent fast path ----------
        if part.type != "image":
            raise ValueError(
                f"persist_image called on non-image part: {part.type!r}"
            )
        if part.file_id and part.data is None:
            return part
        if part.data is None:
            raise ValueError(
                "persist_image requires either inline bytes (data) or "
                "an existing reference (file_id)."
            )

        # ---------- Validation (before any I/O) ----------
        # Diagnostic: log the exact payload type and first bytes seen by
        # the validator so any upstream mutation of ``part.data`` is visible.
        logger.warning(
            "CF_IMG_DEBUG[persist]: data_type=%s len=%s head_hex=%s "
            "declared_mime=%s",
            type(part.data).__name__,
            len(part.data),
            bytes(part.data[:16]).hex(),
            part.mime_type,
        )
        validation = validate_image_bytes(
            part.data, declared_mime=part.mime_type
        )
        if validation.status not in (
            ValidationStatus.OK,
            ValidationStatus.MIME_MISMATCH,
        ):
            raise ValueError(
                f"Image validation failed ({validation.status.value}): "
                f"{validation.message}"
            )

        # ---------- Filename ----------
        unique_id = uuid4().hex[:12]
        filename = generate_safe_filename(
            prefix="gen",
            mime_type=validation.effective_mime,
            unique_id=unique_id,
        )

        # ---------- Directory + atomic write ----------
        target_dir = self.context.workspace_root / "generated_images"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / filename

        try:
            # Write to a temp file first, then atomically rename. This
            # prevents a half-written file from appearing on disk if
            # the process dies mid-write, which would leave the
            # ArtifactManager to discover a corrupt image on the next
            # reconciliation pass.
            temp_path = target_path.with_suffix(
                target_path.suffix + ".tmp"
            )
            temp_path.write_bytes(part.data)
            temp_path.replace(target_path)
        except Exception as exc:
            # File write failures are FATAL for this part. Propagate
            # so the caller (StreamNormalizer) can decide whether to
            # fall back to inline bytes or skip the image entirely.
            logger.error(
                "Failed to write generated image to %s: %s",
                target_path,
                exc,
            )
            raise

        # ---------- Artifact registration ----------
        artifact_ref: Optional[Any] = None
        if self._artifact_manager is not None:
            try:
                artifact_ref = await self._artifact_manager.arecord_mutation(
                    file_path=target_path,
                    operation="created",
                    source_tool="llm_image_generation",
                    run_id=self.context.run_id,
                    job_id=self.context.job_id,
                )
            except Exception as exc:
                # Non-fatal: file is on disk, but not indexed. The
                # caller still receives a usable reference (synthetic
                # file_id). Image is viewable this turn; it will not
                # survive a restart.
                logger.warning(
                    "Artifact registration failed for %s: %s "
                    "(image is on disk but not indexed; it will be "
                    "retrievable this turn only).",
                    target_path,
                    exc,
                )

        # ---------- Build reference part ----------
        file_id = (
            artifact_ref.artifact_id
            if artifact_ref is not None
            else f"gen_{unique_id}"
        )

        relative_path = str(
            target_path.relative_to(self.context.workspace_root)
        ).replace("\\", "/")

        merged_metadata: Dict[str, Any] = dict(part.metadata or {})
        merged_metadata.update(
            {
                "relative_path": relative_path,
                "workspace_id": self.context.workspace_id,
            }
        )
        if self.context.provider:
            merged_metadata["provider"] = self.context.provider
        if self.context.model:
            merged_metadata["model"] = self.context.model

        reference_part = LLMOutputPart.image_part_from_reference(
            file_id=file_id,
            mime_type=validation.effective_mime,
            url=f"/api/generated-media/{file_id}",
            artifact_id=(
                artifact_ref.artifact_id if artifact_ref else None
            ),
            position=part.position,
            sha256=validation.sha256,
            width=validation.width,
            height=validation.height,
            size_bytes=validation.size_bytes,
            metadata=merged_metadata,
        )

        logger.info(
            "Persisted generated image: file_id=%s path=%s "
            "mime=%s size=%d bytes",
            file_id,
            target_path,
            validation.effective_mime,
            validation.size_bytes,
        )
        return reference_part


# ---------------------------------------------------------------------------
# Retrieval helper (used by the Phase 4 HTTP endpoint)
# ---------------------------------------------------------------------------


async def resolve_generated_media(
    file_id: str,
    *,
    store: Optional[SqliteArtifactStore] = None,
) -> Optional[Dict[str, Any]]:
    """
    Resolve a generated-media ``file_id`` to the metadata required to
    serve the file over HTTP.

    Returns ``None`` when:
      * ``file_id`` does not correspond to any artifact row.
      * The latest ``artifact_history`` record is ``operation="deleted"``.
      * The workspace manifest for the artifact's ``workspace_id`` is
        missing or has no ``workspace_root``.
      * The recorded ``relative_path`` is empty.

    Returns a dict with these keys on success (in addition to all
    columns from ``artifact_history``):
      * ``workspace_root``: absolute path string of the workspace
      * ``absolute_path``: ready-to-serve absolute path
      * ``on_disk``: bool — ``False`` when the file is missing from disk
        even though the ledger says it exists (a real anomaly worth
        surfacing in the caller's logs)

    Security note
    -------------
    This helper does NOT enforce path containment. The Phase 4 endpoint
    MUST re-validate that ``absolute_path`` is within ``workspace_root``
    before serving, using ``Path.is_relative_to`` on resolved paths.
    Containment checks belong in the endpoint because it may impose
    additional constraints (authentication, per-chat ownership, etc.)
    that this helper cannot know about.
    """
    store = store or get_artifact_store()

    record = await store.get_artifact_by_id(file_id)
    if record is None:
        return None

    workspace_id = record.get("workspace_id")
    if not workspace_id:
        return None

    manifest = await store.load_manifest(workspace_id)
    if manifest is None or not manifest.workspace_root:
        return None

    workspace_root = Path(manifest.workspace_root)
    relative_path = record.get("relative_path") or ""
    if not relative_path:
        return None

    absolute_path = workspace_root / relative_path
    record["workspace_root"] = str(workspace_root)
    record["absolute_path"] = str(absolute_path)

    if not absolute_path.exists() or not absolute_path.is_file():
        # Ledger says it exists, disk says otherwise. Return the
        # record for diagnostics, but flag the discrepancy so the
        # endpoint can log a meaningful error (500 with a body that
        # names the missing path) rather than a bare 404.
        logger.warning(
            "Generated media %s (path=%s) is registered but missing "
            "on disk.",
            file_id,
            absolute_path,
        )
        record["on_disk"] = False
        return record

    record["on_disk"] = True
    return record


# ---------------------------------------------------------------------------
# Factory (per-run entry point)
# ---------------------------------------------------------------------------


def build_media_storage(
    *,
    workspace_root: Path,
    workspace_id: str,
    chat_id: Optional[str] = None,
    project_id: Optional[str] = None,
    run_id: Optional[str] = None,
    job_id: Optional[str] = None,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    artifact_manager: Optional[ArtifactManager] = None,
) -> GeneratedMediaStorage:
    """
    Build a ``GeneratedMediaStorage`` for one run.

    Callers SHOULD pass an existing ``ArtifactManager`` (already
    constructed by the run for its own artifact tracking). Doing so
    avoids re-snapshotting the workspace baseline and keeps all
    artifact registration under the same in-memory manager — which
    guarantees consistent revision counters across files written by
    tools and by this storage layer.

    When ``artifact_manager`` is ``None``, a fresh manager is
    constructed and its baseline snapshotted so it does NOT re-register
    files that were already present before this run started. This is
    safe but slightly less efficient than reusing the run's manager.
    """
    if artifact_manager is None:
        artifact_manager = ArtifactManager(
            workspace_root=str(workspace_root),
            workspace_id=workspace_id,
            chat_id=chat_id,
        )
        artifact_manager.snapshot_baseline()

    context = MediaStorageContext(
        workspace_root=workspace_root,
        workspace_id=workspace_id,
        chat_id=chat_id,
        project_id=project_id,
        run_id=run_id,
        job_id=job_id,
        provider=provider,
        model=model,
    )
    return GeneratedMediaStorage(context, artifact_manager=artifact_manager)


__all__ = [
    "GeneratedMediaStorage",
    "MediaStorageContext",
    "build_media_storage",
    "resolve_generated_media",
]
