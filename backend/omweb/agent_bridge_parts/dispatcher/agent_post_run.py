# backend/omweb/agent_bridge_parts/dispatcher/agent_post_run.py
"""
Agent-mode post-run state verification and terminal-signal synthesis.

Extracted verbatim from the [Phase H] block of ``run_instrumented``.

THE BUG THIS BLOCK EXISTS TO FIX
--------------------------------
PeldrunEngine catches LLM/provider errors INSIDE ``executor.execute()``: it
logs, calls ``job_manager.fail_job()``, and RETURNS NORMALLY without
re-raising. Before this verification existed the dispatcher therefore:

  1. saw ``await engine.run(context)`` return cleanly,
  2. signalled ``complete_run`` to the monitor (wrong),
  3. never dispatched an ERROR event,
  4. left ``streaming.py`` waiting forever for a terminal event (only ping
     heartbeats), so the SSE stream never closed,
  5. left the frontend stuck in "running" with no error at all.

The fix inspects the ACTUAL PERSISTED job state after the engine returns and
synthesizes the missing terminal event, so the frontend always receives
exactly one terminal signal.

IMPORT PATH IS LOAD-BEARING
---------------------------
``ACTIVE_JOB_EVENTS`` lives in ``omweb/routers/run_routes/state.py``, NOT in
``omweb/agent_bridge_parts/state.py``. The two modules share the basename
"state" but are different files. A previous ``from .state import ...``
resolved to the wrong one and raised ImportError, which the outer handler
turned into an ERROR event carrying the ImportError text instead of the real
provider error. The import stays LAZY and UNGUARDED here on purpose: an
ImportError must propagate to the dispatch error handler exactly as before.

NO FINAL SYNTHESIS (deliberate)
-------------------------------
On the success path this block does NOT dispatch a FINAL event. PeldrunEngine
always calls ``complete_job`` AND dispatches its own FINAL before returning;
synthesizing another one produced duplicates because the engine's event bus
and ACTIVE_JOB_EVENTS were out of sync. If the engine crashes before sending
FINAL, the dispatch error handler covers it.

RETURN CONTRACT
---------------
Returns True ONLY on the success branch. The caller runs the After-Turn
memory hook exclusively in that case -- preserving the original nesting,
where the hook lived inside the ``else`` branch.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from omweb.job_manager import job_manager
from omweb.sse_events import SSEEvent, SSEEventType, dispatch_event

from ..errors import format_smart_error
from .monitor_hooks import (
    safe_monitor_cancel_run,
    safe_monitor_complete_run,
    safe_monitor_fail_run,
)
from .session_log import append_session_log

logger = logging.getLogger(__name__)

# Event types that already constitute a terminal signal for the frontend.
_TERMINAL_TYPES = {"final", "error", "cancelled", "done"}


async def verify_and_finalize_agent_run(
    job_id: str,
    chat_id: str,
    project_id: str,
    model_name: str,
    provider_name: str,
) -> bool:
    """
    Reconcile monitor state, session log and SSE terminal signal with the
    persisted job status. Returns True when the run completed successfully.
    """
    # Lazy + unguarded on purpose -- see the module docstring.
    from omweb.routers.run_routes.state import (
        ACTIVE_JOB_EVENTS as _ACTIVE_JOB_EVENTS,
    )

    final_job = job_manager.get_job(job_id)
    final_status = (final_job.status if final_job else "").lower()
    final_error = (final_job.error if final_job else None) or ""

    _events = _ACTIVE_JOB_EVENTS.get(job_id) or []
    _already_terminal = any(
        str(ev.get("type", "")).lower() in _TERMINAL_TYPES
        for ev in _events
    )

    if final_status == "failed":
        err_msg = format_smart_error(
            Exception(final_error or "Execution failed."),
            model_name,
            provider_name,
        )
        safe_monitor_fail_run(job_id, error_message=err_msg)
        append_session_log(
            chat_id, project_id, "ERROR",
            final_error or "Execution failed.",
        )
        if not _already_terminal:
            logger.warning(
                "[BRIDGE] Engine returned with status=failed for job "
                "%s but did NOT dispatch a terminal SSE event. "
                "Synthesizing ERROR: %s",
                job_id,
                final_error or "(no message)",
            )
            await dispatch_event(
                job_id,
                SSEEvent(
                    type=SSEEventType.ERROR,
                    step=1,
                    data={
                        "message": err_msg,
                        "model": model_name,
                        "provider": provider_name,
                    },
                ),
            )
        return False

    if final_status == "cancelled":
        safe_monitor_cancel_run(job_id)
        append_session_log(
            chat_id, project_id, "SYSTEM",
            "Execution cancelled.",
        )
        if not _already_terminal:
            logger.warning(
                "[BRIDGE] Engine returned with status=cancelled for "
                "job %s but did NOT dispatch a terminal SSE event. "
                "Synthesizing CANCELLED.",
                job_id,
            )
            await dispatch_event(
                job_id,
                SSEEvent(
                    type=SSEEventType.CANCELLED,
                    step=1,
                    data={"message": "Execution cancelled."},
                ),
            )
        return False

    # Success path: monitor + session log only. NO FINAL synthesis.
    safe_monitor_complete_run(job_id)
    append_session_log(
        chat_id, project_id, "FINAL",
        "Execution completed successfully.",
    )

    # ------------------------------------------------------------------
    # Phase 5 — Persist generated image references to session.json.
    #
    # The agent-mode run already persisted every generated image to
    # disk and registered it with the artifact system (Phase 3), and
    # emitted one IMAGE_OUTPUT SSE event per image (Phase 4). But SSE
    # is ephemeral: after a page refresh the frontend rebuilds the
    # turn from session.json and needs the image references to
    # re-render them. Without this step, images would appear live
    # and then vanish on refresh — the exact failure mode Phase 7 of
    # the plan exists to prevent.
    #
    # Query strategy
    # --------------
    # The artifact ledger (SQLite, ``artifact_history`` table) records
    # every mutation with the run's ``job_id`` and the
    # ``source_tool="llm_image_generation"`` marker written by
    # ``GeneratedMediaStorage.persist_image`` (Phase 3). That is the
    # authoritative source of "which generated images belong to this
    # run". We filter on:
    #
    #   * chat_id     — routes to the correct session folder
    #   * job_id      — scoped to THIS run only (a chat may have
    #                   multiple runs, each producing images)
    #   * source_tool — excludes unrelated image artifacts (user
    #                   uploads, workspace files, search results)
    #   * operation   — only "created" rows; generated images are
    #                   write-once, so "updated" would be an anomaly
    #                   worth logging if it ever appeared
    #
    # Reading dimensions from disk
    # ----------------------------
    # The artifact record does NOT carry width/height (they are known
    # only to the LLMOutputPart at generation time, which is not
    # persisted — only file_id/sha256/size_bytes are). The frontend
    # needs them to reserve layout space and avoid visual jump when
    # the image loads, and it cannot re-derive them before loading.
    # We parse the file header via ``extract_image_dimensions`` —
    # cheap (header bytes only, not the whole image) and one-shot
    # per refresh.
    #
    # Failure handling
    # ----------------
    # Any exception during this block is logged at WARNING and
    # swallowed. The run itself succeeded — the user saw the images
    # live during the SSE stream. Only the post-refresh display is
    # affected. Failing the whole run because of a session.json
    # write error would be a worse outcome for the user.
    #
    # Idempotency
    # -----------
    # ``append_generated_images_to_last_turn`` dedupes by
    # ``image_id``. A repeated call for the same job (retry, resume,
    # double-dispatch) does not create duplicates. Same-job reruns
    # that legitimately produce new images create new artifact_ids
    # and land as additional entries — correct behavior.
    # ------------------------------------------------------------------
    if chat_id:
        try:
            from pathlib import Path as _Path

            from peldrun.artifacts.store import (
                get_artifact_store as _get_artifact_store,
            )
            from peldrun.llm.output_media import (
                extract_image_dimensions as _extract_image_dimensions,
            )

            _store = _get_artifact_store()
            _history = await _store.list_artifact_history(
                chat_id=chat_id
            )

            _image_rows: List[Dict[str, Any]] = [
                row for row in _history
                if row.get("job_id") == job_id
                and row.get("source_tool") == "llm_image_generation"
                and row.get("operation") == "created"
            ]

            if _image_rows:
                # Resolve workspace root once so dimension extraction
                # does not need to re-fetch the manifest per image.
                _manifest = await _store.load_manifest(
                    workspace_id=chat_id
                )
                _ws_root_str = (
                    _manifest.workspace_root if _manifest else None
                )

                _image_refs: List[Dict[str, Any]] = []
                # ``list_artifact_history`` already returns rows in
                # ``(timestamp ASC, history_id ASC)`` order, so the
                # enumeration reconstructs the stream position within
                # this run without needing the original SSE position
                # field (which is not persisted).
                for _pos, _row in enumerate(_image_rows, start=1):
                    _artifact_id = _row.get("artifact_id") or ""
                    _relative_path = _row.get("relative_path") or ""
                    if not _artifact_id:
                        continue

                    # Best-effort dimension extraction. A read failure
                    # downgrades the entry to "dimensions unknown" —
                    # the frontend then relies on <img onLoad> to
                    # resolve them.
                    _width: Any = None
                    _height: Any = None
                    if _ws_root_str and _relative_path:
                        try:
                            _abs = _Path(_ws_root_str) / _relative_path
                            if _abs.is_file():
                                _raw = _abs.read_bytes()
                                _width, _height = _extract_image_dimensions(
                                    _raw, _row.get("mime_type")
                                )
                        except Exception as _dim_err:
                            logger.debug(
                                "[BRIDGE] Could not extract dimensions "
                                "for generated image %s: %s",
                                _artifact_id,
                                _dim_err,
                            )

                    _image_refs.append(
                        {
                            "image_id": _artifact_id,
                            "file_id": _artifact_id,
                            "artifact_id": _artifact_id,
                            "mime_type": (
                                _row.get("mime_type")
                                or "application/octet-stream"
                            ),
                            "width": _width,
                            "height": _height,
                            "size_bytes": _row.get("size_bytes"),
                            "sha256": _row.get("sha256"),
                            "position": _pos,
                            "url": (
                                f"/api/generated-media/{_artifact_id}"
                            ),
                            "provider": provider_name,
                            "model": model_name,
                        }
                    )

                if _image_refs:
                    from omweb.chat_storage_engine import (
                        chat_storage_engine as _chat_storage_engine,
                    )

                    _chat_storage_engine.append_generated_images_to_last_turn(
                        chat_id=chat_id,
                        images=_image_refs,
                    )
                    logger.info(
                        "[BRIDGE] Persisted %d generated image "
                        "reference(s) to session.json for job %s.",
                        len(_image_refs),
                        job_id,
                    )
        except Exception as _img_persist_err:
            logger.warning(
                "[BRIDGE] Failed to persist generated image references "
                "to session.json for job %s: %s. Images will render "
                "live but disappear on refresh.",
                job_id,
                _img_persist_err,
            )

    return True


__all__ = ["verify_and_finalize_agent_run"]
