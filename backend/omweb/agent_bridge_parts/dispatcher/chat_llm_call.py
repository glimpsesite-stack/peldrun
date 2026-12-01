# backend/omweb/agent_bridge_parts/dispatcher/chat_llm_call.py
"""
Chat-mode LLM invocation: SSE stream handlers + adapter execution policy.

Extracted verbatim from ``run_direct_chat``.

EXECUTION POLICY (order is load-bearing)
----------------------------------------
  1. Create the adapter through ``provider_factory`` -- ONE entry point for
     built-in, native and Store-installed plugin providers alike.
  2. Try STREAMING first, so SSE deltas fire as tokens arrive.
  3. ``asyncio.CancelledError`` is re-raised untouched. Swallowing it would
     break user-initiated Stop and the cancellation ledger record.
  4. An OOM error is re-raised immediately, NEVER retried. The retry would
     allocate again on top of memory the failed attempt did not free, and
     fail with a worse error.
  5. Any other streaming failure falls back to a single non-streaming
     ``generate`` call.
  6. ``adapter.close()`` ALWAYS runs in ``finally``, and its own failure is
     swallowed at DEBUG -- a close error must not mask the real result or
     the real exception.

The ``adapter = None`` initialization matters: if ``provider_factory.create``
raises, ``finally`` must not attempt to close a half-built object.

SSE HANDLER PAYLOADS
--------------------
Both handlers deliberately send the same text under THREE keys
(``delta`` / ``text`` / ``content``, plus ``thought`` for thoughts). Different
frontend consumers read different keys; dropping any of them silently breaks
one of the renderers. The thought handler additionally sets ``is_delta=True``
so the UI appends rather than replaces.
"""
from __future__ import annotations

import asyncio
import base64 as _b64
import logging
from typing import Any, Awaitable, Callable, Optional

from omweb.sse_events import SSEEvent, SSEEventType, dispatch_event
from peldrun.llm.client import _is_oom_error
from peldrun.llm.providers import provider_factory
from peldrun.llm.stream_normalizer import collect_response

logger = logging.getLogger(__name__)


def make_chunk_handler(
    job_id: str,
    model_name: str,
) -> Callable[[str], Awaitable[None]]:
    """Build the assistant-text delta handler bound to a job/model."""

    async def _handle_chunk(delta_text: str) -> None:
        await dispatch_event(
            job_id,
            SSEEvent(
                type=SSEEventType.CHUNK,
                step=1,
                data={
                    "delta": delta_text,
                    "text": delta_text,
                    "content": delta_text,
                    "model": model_name,
                },
            ),
        )

    return _handle_chunk


def make_thought_chunk_handler(
    job_id: str,
    model_name: str,
) -> Callable[[str], Awaitable[None]]:
    """Build the reasoning-trace delta handler bound to a job/model."""

    async def _handle_thought_chunk(thought_delta: str) -> None:
        await dispatch_event(
            job_id,
            SSEEvent(
                type=SSEEventType.THOUGHT,
                step=1,
                data={
                    "delta": thought_delta,
                    "thought": thought_delta,
                    "content": thought_delta,
                    "is_delta": True,
                    "model": model_name,
                },
            ),
        )

    return _handle_thought_chunk


def make_image_output_handler(
    job_id: str,
    model_name: str,
    chat_id: Optional[str] = None,
) -> Callable[[Any], Awaitable[None]]:
    """Build the image-output handler bound to a job/model/chat.

    [Phase 5 — Direct Chat Image Output]

    Fires ONCE PER generated image that the StreamNormalizer surfaces
    during ``collect_response``. Receives an ``LLMOutputPart`` that
    was ALREADY passed through the persist callback (when one is
    supplied to ``invoke_chat_llm``), so it either:

      * carries a durable reference (``file_id`` set, ``data`` cleared)
        — the normal happy path, or
      * carries inline bytes (persistence failed) — degradation path.

    The handler translates the part into the wire-safe
    ``IMAGE_OUTPUT`` SSE payload (mirrors
    ``peldrun.events.schema.ImageOutputPayload``), preserving the
    exact same shape the agent mode emits via
    ``ToolCallAgent._on_image_output``. Frontend Phase 6 consumes
    both modes identically.

    Failure handling: any exception during emission is logged at
    DEBUG and swallowed. A broken SSE subscriber must never abort
    the streaming loop — the image was already persisted or (in the
    degradation case) captured in the response's output_parts.

    Args
    ----
    job_id
        Run identifier — required for SSE routing.
    model_name
        Model that produced the image — included in the payload for
        diagnostics and per-provider UI hints.
    chat_id
        Optional chat identifier, included in the payload for
        client-side session correlation. Passed as ``None`` when
        the caller does not know it yet (rare in direct chat).
    """

    async def _handle_image_output(image_part: Any) -> None:
        try:
            file_id = getattr(image_part, "file_id", None) or ""
            is_inline = (
                getattr(image_part, "data", None) is not None
                and not file_id
            )
            data_base64: Optional[str] = None
            if is_inline:
                try:
                    data_base64 = _b64.b64encode(
                        image_part.data
                    ).decode("ascii")
                except Exception as b64_err:
                    logger.warning(
                        "[BRIDGE DIRECT CHAT] Failed to base64-encode "
                        "inline image (file_id=%r): %s",
                        file_id,
                        b64_err,
                    )
                    return

            meta = (
                image_part.metadata
                if isinstance(getattr(image_part, "metadata", None), dict)
                else {}
            )

            payload = {
                "image_id": file_id or f"inline_{job_id[-8:]}",
                "file_id": file_id,
                "artifact_id": getattr(image_part, "artifact_id", None),
                "mime_type": (
                    getattr(image_part, "mime_type", None)
                    or "application/octet-stream"
                ),
                "width": getattr(image_part, "width", None),
                "height": getattr(image_part, "height", None),
                "size_bytes": getattr(image_part, "size_bytes", None),
                "sha256": getattr(image_part, "sha256", None),
                "position": getattr(image_part, "position", None),
                "url": getattr(image_part, "url", None),
                "provider": meta.get("provider"),
                "model": meta.get("model") or model_name,
                "inline": is_inline,
                "data_base64": data_base64,
                "metadata": meta,
                "job_id": job_id,
            }
            if chat_id:
                payload["chat_id"] = chat_id

            await dispatch_event(
                job_id,
                SSEEvent(
                    type=SSEEventType.IMAGE_OUTPUT,
                    step=1,
                    data=payload,
                ),
            )
        except Exception as emit_err:
            logger.debug(
                "[BRIDGE DIRECT CHAT] Failed to emit IMAGE_OUTPUT "
                "for file_id=%r: %s",
                getattr(image_part, "file_id", None),
                emit_err,
            )

    return _handle_image_output


async def invoke_chat_llm(
    *,
    adapter_provider_id: str,
    connection: Any,
    llm_request: Any,
    model_name: str,
    on_chunk: Callable[[str], Awaitable[None]],
    on_thought_chunk: Callable[[str], Awaitable[None]],
    on_image_persist: Optional[Callable[[Any], Awaitable[Any]]] = None,
    on_image_output: Optional[Callable[[Any], Awaitable[None]]] = None,
) -> Any:
    """
    Execute the chat completion and return the normalized response.

    Raises whatever the provider raises when both streaming and the
    non-streaming fallback fail, plus CancelledError and OOM errors
    unchanged. The caller's error handler owns job failure + ledger.
    """
    adapter = None
    try:
        adapter = provider_factory.create(adapter_provider_id, connection)
        try:
            response = await collect_response(
                adapter.stream(llm_request),
                model=model_name,
                on_chunk=on_chunk,
                on_thought_chunk=on_thought_chunk,
                # Phase 5: forward image callbacks so the streaming
                # path persists inline images and emits IMAGE_OUTPUT
                # SSE events per image, exactly like agent mode
                # (via ToolCallAgent).
                on_image_persist=on_image_persist,
                on_image_output=on_image_output,
            )
        except asyncio.CancelledError:
            raise
        except Exception as stream_err:
            if _is_oom_error(stream_err):
                logger.error(
                    "[BRIDGE DIRECT CHAT] OOM detected for model %r: %s. "
                    "Not retrying.",
                    model_name,
                    stream_err,
                )
                raise
            logger.warning(
                "[BRIDGE DIRECT CHAT] Streaming call failed (%s). "
                "Falling back to non-streaming.",
                stream_err,
            )
            response = await adapter.generate(llm_request)

            # ----------------------------------------------------------
            # Phase 5: Non-streaming fallback image post-processing.
            #
            # ``adapter.generate()`` returns a fully-assembled
            # ``LLMResponse`` — it does not invoke the streaming
            # callbacks. When the caller supplied image callbacks, we
            # must apply them here so the non-streaming path produces
            # the same observable behavior as the streaming one
            # (persistence + SSE emission per image).
            #
            # Mirrors ``_ToolCallAgentBridge.generate``'s non-streaming
            # branch in ``executor.py`` (Phase 4). The invariants and
            # failure semantics are identical:
            #
            #   * A persist callback that fails → log WARNING, keep
            #     inline bytes (image works for this turn only).
            #   * A persist callback that returns an invalid part
            #     (data still set, file_id missing) → log WARNING,
            #     keep original part.
            #   * An output callback that fails → log DEBUG, keep
            #     going. The response's output_parts are unaffected.
            #
            # ``response.output_parts`` is mutated in place so the
            # caller (chat_dispatch) later saves reference parts to
            # session.json — never inline bytes.
            # ----------------------------------------------------------
            if response.output_parts and (
                on_image_persist is not None
                or on_image_output is not None
            ):
                for _idx, _part in enumerate(response.output_parts):
                    if not _part.is_image():
                        continue

                    if (
                        on_image_persist is not None
                        and _part.data is not None
                    ):
                        try:
                            _persisted = on_image_persist(_part)
                            if asyncio.iscoroutine(_persisted):
                                _persisted = await _persisted
                            if (
                                _persisted is not None
                                and _persisted.data is None
                                and _persisted.file_id
                            ):
                                response.output_parts[_idx] = _persisted
                                _part = _persisted
                            else:
                                logger.warning(
                                    "[BRIDGE DIRECT CHAT] Non-streaming "
                                    "persist returned an invalid part "
                                    "for index %d; keeping inline bytes.",
                                    _idx,
                                )
                        except Exception as _persist_err:
                            logger.warning(
                                "[BRIDGE DIRECT CHAT] Non-streaming "
                                "image persistence failed for index %d: "
                                "%s",
                                _idx,
                                _persist_err,
                            )

                    if on_image_output is not None:
                        try:
                            _emit_res = on_image_output(_part)
                            if asyncio.iscoroutine(_emit_res):
                                await _emit_res
                        except Exception as _emit_err:
                            logger.debug(
                                "[BRIDGE DIRECT CHAT] Non-streaming "
                                "on_image_output callback error for "
                                "index %d: %s",
                                _idx,
                                _emit_err,
                            )
    finally:
        if adapter is not None:
            try:
                await adapter.close()
            except Exception as close_err:
                logger.debug(
                    "[BRIDGE DIRECT CHAT] adapter.close() raised: %s",
                    close_err,
                )
    return response


__all__ = [
    "make_chunk_handler",
    "make_thought_chunk_handler",
    "make_image_output_handler",
    "invoke_chat_llm",
]
