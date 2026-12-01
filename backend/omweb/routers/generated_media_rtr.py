# backend/omweb/routers/generated_media_rtr.py
"""
Generated media retrieval endpoint.

Serves the images that the LLM generated during a run. The image is
identified by its ``file_id`` — the same value embedded in the
``IMAGE_OUTPUT`` SSE event's ``file_id`` / ``image_id`` fields (see
``peldrun.events.schema.ImageOutputPayload`` and
``omweb.sse_events.SSEEventType.IMAGE_OUTPUT``).

Public API
----------
    GET /api/generated-media/{file_id}
        Streams the raw image bytes with ``Cache-Control: immutable``
        and an ``ETag`` derived from the content's sha256.

    GET /api/generated-media/{file_id}?download=1
        Same bytes but with ``Content-Disposition: attachment`` so the
        browser saves the file instead of rendering it inline.

Registration
------------
Mount this router in the application setup module (typically
``omweb/main.py`` or ``omweb/app.py``) under the ``/api`` prefix::

    from omweb.routers import generated_media_rtr
    app.include_router(generated_media_rtr.router, prefix="/api")

The resulting URL matches what ``GeneratedMediaStorage.persist_image``
embeds in the ``LLMOutputPart.url`` field:
``/api/generated-media/{file_id}``.

Security
--------
The ``file_id`` is resolved through ``resolve_generated_media()``
(see ``peldrun.llm.generated_media_storage``), which reads the
artifact ledger in SQLite. Path traversal via ``file_id`` is
impossible because the value is a UUID and is only used as a SQL
lookup key — never as a path segment.

Path traversal via the ledger is prevented at two layers:

  1. ``ArtifactManager.arecord_mutation`` only records paths inside
     ``workspace_root`` (enforced by ``ArtifactRef.from_path`` which
     calls ``relative_to``).
  2. This endpoint re-verifies
     ``absolute_path.is_relative_to(workspace_root)`` before reading
     — cheap defense in depth against hand-edited DB rows.

MIME negotiation
----------------
The content type is derived from the ACTUAL BYTES via
``detect_image_mime``, not from the stored artifact metadata. A
provider that mislabelled an image at generation time (or a database
row that was mutated after the fact) cannot make this endpoint serve
the wrong MIME — which would break rendering in some browsers and
trigger Content-Security-Policy violations in others.

Authentication
--------------
None. This matches the existing local-first endpoints in
``files.py`` and ``image_proxy_rtr.py``: the application assumes a
single-user deployment behind a loopback interface. A future
multi-user build SHOULD add a session check that compares
``record["workspace_id"]`` against the caller's session ownership
before serving the bytes.
"""

from __future__ import annotations

import logging
import mimetypes
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from peldrun.llm.generated_media_storage import resolve_generated_media
from peldrun.llm.output_media import detect_image_mime

logger = logging.getLogger("omweb.routers.generated_media")

router = APIRouter()


# ---------------------------------------------------------------------------
# Cache policy
# ---------------------------------------------------------------------------
# One year, immutable. Safe because `file_id` is a stable UUID per
# artifact: `ArtifactManager.arecord_mutation` creates a NEW
# `ArtifactRef` (and therefore a new `artifact_id`) on first write
# and mutates the existing ref in place on revisions. So the SAME
# `file_id` always points at the SAME bytes, forever.
#
# Regenerating an image produces a different UUID — different URL,
# no cache-invalidation dance required.
_CACHE_CONTROL_IMMUTABLE = "public, max-age=31536000, immutable"


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get("/generated-media")
async def list_generated_media(
    chat_id: str = Query(
        ...,
        description=(
            "Chat (or job) identifier used as the workspace key when "
            "the image was persisted. This is the SAME value that "
            "GeneratedMediaStorage receives as `workspace_id` at "
            "persist time (see chat_dispatch.py / executor.py), so a "
            "single query reliably returns all generated images "
            "belonging to the chat."
        ),
    ),
) -> dict:
    """
    List every MODEL-GENERATED image belonging to a chat.

    Return shape
    ------------
    ``{"images": [ {...}, ... ]}``

    Each entry carries every field ``artifacts-tab.tsx`` needs to
    render the image alongside regular workspace files:

      * ``image_id`` / ``file_id`` — the stable identifier used for
        React keys and disk lookup (they are equal by construction;
        see ``GeneratedMediaStorage.persist_image``).
      * ``name`` — display filename (already sanitized at persist time).
      * ``relative_path`` — workspace-relative path (for debugging).
      * ``mime_type`` — authoritative MIME from magic bytes.
      * ``size_bytes`` / ``sha256`` — for card metadata.
      * ``created_at`` — Unix timestamp from ``artifact_history``.
      * ``url`` — canonical retrieval URL (no ``?download=1``).
      * ``download_url`` — same URL plus ``?download=1``.

    Ordering
    --------
    Oldest first, matching the order the model produced them. The
    ``artifact_history`` table already returns rows in
    ``(timestamp ASC, history_id ASC)`` order, so no explicit sort is
    applied here — that would just duplicate work.

    Filter
    ------
    Only rows with ``source_tool == "llm_image_generation"`` AND
    ``operation == "created"`` are included. This excludes:

      * User-uploaded images (``source_tool`` is NULL or the tool's
        own name).
      * Files the agent created via ``file_saver`` / ``bash`` /
        ``image_search`` (different ``source_tool``).
      * Deleted images (``operation == "deleted"``).

    Failure handling
    ----------------
    A database error returns an empty list with a 200 status rather
    than raising. Rationale: the artifacts tab periodically polls
    this endpoint (every 3s). A transient SQLite lock must not break
    the entire panel — the next poll will succeed and the images
    will appear. The backend logs the error for diagnostics.
    """
    if not chat_id or not isinstance(chat_id, str):
        return {"images": []}

    try:
        from peldrun.artifacts.store import get_artifact_store

        store = get_artifact_store()
        history = await store.list_artifact_history(chat_id=chat_id)
    except Exception as exc:
        logger.warning(
            "Failed to list generated media for chat %r: %s",
            chat_id,
            exc,
        )
        return {"images": []}

    images = []
    for row in history:
        if row.get("source_tool") != "llm_image_generation":
            continue
        if row.get("operation") != "created":
            continue
        artifact_id = row.get("artifact_id")
        if not artifact_id or not isinstance(artifact_id, str):
            continue

        base_url = f"/api/generated-media/{artifact_id}"
        images.append(
            {
                "image_id": artifact_id,
                "file_id": artifact_id,
                "name": row.get("name") or f"{artifact_id}.png",
                "relative_path": row.get("relative_path") or "",
                "mime_type": row.get("mime_type")
                or "application/octet-stream",
                "size_bytes": row.get("size_bytes") or 0,
                "sha256": row.get("sha256"),
                "created_at": row.get("timestamp"),
                "url": base_url,
                "download_url": f"{base_url}?download=1",
            }
        )

    return {"images": images}


@router.get("/generated-media/{file_id}")
async def get_generated_media(
    file_id: str,
    download: bool = Query(
        default=False,
        description=(
            "When true, respond with Content-Disposition: attachment "
            "so the browser saves the file instead of rendering it."
        ),
    ),
) -> Response:
    """
    Serve a single generated image by its stable ``file_id``.

    Response headers
    ----------------
    * ``Content-Type``       — derived from the actual bytes (magic
                               bytes), falling back to the recorded
                               MIME only if detection fails.
    * ``Cache-Control``      — immutable, 1 year (see module comment).
    * ``Content-Disposition``— ``inline`` by default, ``attachment``
                               when ``?download=1``.
    * ``X-Content-Type-Options`` — ``nosniff``. Prevents old browsers
                               from guessing the type and executing
                               image bytes as HTML/JS.
    * ``ETag``               — strong validator from sha256, when the
                               artifact record carries one.

    Error codes
    -----------
    * ``400`` — ``file_id`` is syntactically invalid (contains path
                separators or ``..``). This is a client bug; the
                legitimate IDs are UUIDs.
    * ``404`` — no artifact record matches ``file_id``, OR the
                latest record for it is ``operation="deleted"``.
    * ``500`` — the artifact record exists but the file on disk is
                missing (data corruption) or path containment is
                violated. Both indicate server-side anomalies that
                operators need to see in logs.
    """
    # ------------------------------------------------------------------
    # 1. Reject obviously malformed IDs.
    #
    # `resolve_generated_media` runs the value through a parameterized
    # SQL query, so it is safe against SQL injection regardless of
    # what we pass. But this guard gives a fast, clean 400 to clients
    # that are clearly not using UUIDs (e.g. probes, fuzzing,
    # accidental path concatenation) instead of a DB lookup that
    # returns no rows.
    # ------------------------------------------------------------------
    if (
        not file_id
        or not isinstance(file_id, str)
        or "/" in file_id
        or "\\" in file_id
        or ".." in file_id
    ):
        raise HTTPException(status_code=400, detail="Invalid file_id")

    # ------------------------------------------------------------------
    # 2. Resolve via the artifact ledger.
    # ------------------------------------------------------------------
    record = await resolve_generated_media(file_id)
    if record is None:
        raise HTTPException(
            status_code=404,
            detail=f"Generated media not found: {file_id}",
        )

    if not record.get("on_disk"):
        # The ledger row exists, but the file is missing from disk.
        # Causes: manual deletion, disk corruption, antivirus
        # quarantine, external tampering. Return 500 (server-side
        # anomaly) rather than 404 (client error) so monitoring
        # surfaces the issue.
        logger.error(
            "Generated media %s (path=%s) is registered but missing "
            "on disk.",
            file_id,
            record.get("absolute_path"),
        )
        raise HTTPException(
            status_code=500,
            detail=f"Generated media file missing on disk: {file_id}",
        )

    # ------------------------------------------------------------------
    # 3. Path containment (defense in depth).
    #
    # The ledger should only ever contain workspace-relative paths
    # because `ArtifactRef.from_path` enforces it at write time.
    # Re-checking here catches hand-edited DB rows and future
    # refactors that might weaken that invariant.
    # ------------------------------------------------------------------
    try:
        workspace_root = Path(record["workspace_root"]).resolve()
        absolute_path = Path(record["absolute_path"]).resolve()
        absolute_path.relative_to(workspace_root)
    except (KeyError, ValueError, OSError) as containment_err:
        logger.error(
            "Path containment check failed for generated media %s: %s "
            "(workspace_root=%r, absolute_path=%r)",
            file_id,
            containment_err,
            record.get("workspace_root"),
            record.get("absolute_path"),
        )
        raise HTTPException(
            status_code=500,
            detail=f"Generated media path containment violated: {file_id}",
        )

    # ------------------------------------------------------------------
    # 4. Read bytes.
    #
    # Phase 3 bounded every persisted image to <= 64 MiB, so holding
    # the bytes in memory is safe. If that bound ever changes,
    # switch to `StreamingResponse` and re-verify the size header
    # here to prevent a misbehaving client from streaming a huge
    # file through this endpoint.
    # ------------------------------------------------------------------
    try:
        data = absolute_path.read_bytes()
    except OSError as read_err:
        logger.error(
            "Failed to read generated media %s from %s: %s",
            file_id,
            absolute_path,
            read_err,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to read generated media: {file_id}",
        )

    # ------------------------------------------------------------------
    # 5. Authoritative MIME.
    #
    # `detect_image_mime` returns one of the four formats accepted at
    # persist time (PNG, JPEG, GIF, WebP). Falling back to the
    # stored MIME is defensive: it should never trigger, but if it
    # does, we prefer an imperfect served MIME to a 500.
    # ------------------------------------------------------------------
    detected_mime: Optional[str] = detect_image_mime(data)
    if detected_mime is None:
        detected_mime = record.get("mime_type") or "application/octet-stream"
        logger.warning(
            "Generated media %s: magic bytes did not identify a known "
            "image format; falling back to stored MIME %r.",
            file_id,
            detected_mime,
        )

    # ------------------------------------------------------------------
    # 6. Content-Disposition filename.
    # ------------------------------------------------------------------
    filename = _safe_filename(
        record.get("name") or absolute_path.name, detected_mime
    )
    disposition_kind = "attachment" if download else "inline"
    content_disposition = f'{disposition_kind}; filename="{filename}"'

    # ------------------------------------------------------------------
    # 7. Build response headers.
    # ------------------------------------------------------------------
    headers: dict[str, str] = {
        "Cache-Control": _CACHE_CONTROL_IMMUTABLE,
        "Content-Disposition": content_disposition,
        "X-Content-Type-Options": "nosniff",
    }

    sha256 = record.get("sha256")
    if isinstance(sha256, str) and sha256:
        headers["ETag"] = f'"{sha256}"'

    return Response(
        content=data,
        media_type=detected_mime,
        headers=headers,
    )


# ---------------------------------------------------------------------------
# Filename sanitizer
# ---------------------------------------------------------------------------


def _safe_filename(name: str, mime_type: str) -> str:
    """
    Return a filename safe for the ``Content-Disposition`` header.

    The ``name`` argument comes from either the artifact record (which
    was produced by ``generate_safe_filename`` at persist time) or the
    on-disk filename (also produced by that helper). Both are already
    safe. This function is defense in depth: it strips characters that
    could break HTTP header parsing — quotes, backslashes, control
    characters, and any non-ASCII codepoint that an HTTP header may
    reject depending on the client.

    Falls back to a conservative ``"generated_image.<ext>"`` when the
    input is empty or sanitizes down to nothing, and infers the
    extension from ``mime_type`` when the name does not already carry
    one.
    """
    if not isinstance(name, str) or not name:
        name = "generated_image"

    # Replace any character outside [A-Za-z0-9._-] with an underscore.
    # This is deliberately stricter than RFC 6266 allows; the goal is
    # maximum interoperability across clients, not maximal fidelity.
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    if not cleaned:
        cleaned = "generated_image"

    if "." not in cleaned:
        ext = mimetypes.guess_extension(mime_type) or ".bin"
        # `mimetypes.guess_extension("image/jpeg")` returns ".jpg" on
        # Python 3.7+, but on very old builds it may return ".jpe".
        # Both are safe; we do not override.
        cleaned = f"{cleaned}{ext}"

    return cleaned


__all__ = ["router"]
