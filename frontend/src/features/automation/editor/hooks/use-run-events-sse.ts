// frontend/src/features/automation/editor/hooks/use-run-events-sse.ts

"use client";

/**
 * Low-level wrapper around the SSE stream for a run.
 *
 * This hook does NOT touch the execution store — it just manages
 * the EventSource lifecycle and forwards typed events to the
 * caller's handlers. Keeping this layer pure makes it easy to test
 * and to reuse outside the editor (e.g. a standalone run-monitor
 * page).
 *
 * Reconnect strategy
 * ------------------
 * The backend closes the stream on terminal lifecycle, and the
 * first event on any new connection is a full `snapshot` — so a
 * simple reconnect is always safe: the client re-receives complete
 * state and no events are missed. We do NOT try to track sequence
 * numbers because the backend does not emit them for this endpoint.
 */

import { useEffect, useRef } from "react";

import { runsApi } from "../api/client";
import type {
  SSEEventNodeStatus,
  SSEEventNotFound,
  SSEEventRunLifecycle,
  SSEEventSnapshot,
} from "../types";

export interface RunEventsHandlers {
  onSnapshot?: (event: SSEEventSnapshot) => void;
  onNodeStatus?: (event: SSEEventNodeStatus) => void;
  onRunLifecycle?: (event: SSEEventRunLifecycle) => void;
  /** Called once the backend signals the stream is finished. */
  onEnd?: () => void;
  /** Called when the run id is unknown to the server. */
  onNotFound?: (event: SSEEventNotFound) => void;
  /** Called on transport errors (network drops, server 5xx). */
  onError?: (error: Event) => void;
}

/**
 * Opens an SSE connection for `runId` and forwards events to
 * `handlers`. Pass `null` for `runId` to keep the connection
 * closed — this is the "not watching anything yet" state.
 *
 * The connection is closed automatically when:
 *   * `runId` changes to a different value or to `null`
 *   * the component using the hook unmounts
 *   * the backend emits the `end` or `not_found` event
 */
export function useRunEventsSSE(
  runId: string | null,
  handlers: RunEventsHandlers,
): void {
  // Keep handlers fresh without tearing down the connection when
  // a consumer passes a new handler closure on every render.
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;

  useEffect(() => {
    if (!runId) return;

    const eventSource = runsApi.streamEvents(runId);

    const onSnapshot = (event: MessageEvent) => {
      try {
        handlersRef.current.onSnapshot?.(JSON.parse(event.data));
      } catch {
        // Malformed payload from the server — ignore and let the
        // next snapshot correct the state.
      }
    };
    const onNodeStatus = (event: MessageEvent) => {
      try {
        handlersRef.current.onNodeStatus?.(JSON.parse(event.data));
      } catch {
        // Ignore — see onSnapshot.
      }
    };
    const onRunLifecycle = (event: MessageEvent) => {
      try {
        handlersRef.current.onRunLifecycle?.(JSON.parse(event.data));
      } catch {
        // Ignore — see onSnapshot.
      }
    };
    const onEnd = () => {
      handlersRef.current.onEnd?.();
      eventSource.close();
    };
    const onNotFound = (event: MessageEvent) => {
      try {
        handlersRef.current.onNotFound?.(JSON.parse(event.data));
      } catch {
        // Ignore.
      }
      eventSource.close();
    };
    const onError = (error: Event) => {
      handlersRef.current.onError?.(error);
      // The browser will attempt to reconnect automatically. We do
      // not close the source on error — the `snapshot` event on
      // reconnect will restore state cleanly.
    };

    eventSource.addEventListener("snapshot", onSnapshot);
    eventSource.addEventListener("node_status", onNodeStatus);
    eventSource.addEventListener("run_lifecycle", onRunLifecycle);
    eventSource.addEventListener("end", onEnd);
    eventSource.addEventListener("not_found", onNotFound);
    eventSource.onerror = onError;

    return () => {
      eventSource.removeEventListener("snapshot", onSnapshot);
      eventSource.removeEventListener("node_status", onNodeStatus);
      eventSource.removeEventListener("run_lifecycle", onRunLifecycle);
      eventSource.removeEventListener("end", onEnd);
      eventSource.removeEventListener("not_found", onNotFound);
      eventSource.close();
    };
  }, [runId]);
}
