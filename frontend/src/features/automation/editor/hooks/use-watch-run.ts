// frontend/src/features/automation/editor/hooks/use-watch-run.ts

"use client";

/**
 * High-level hook that streams a run's events into the execution
 * store. Combines `useRunEventsSSE` with the store's action set so
 * consumers only need to pass a `runId`.
 *
 * Two entry points feed into the same store:
 *   1. `useTestGraph` (synchronous `/test`) — writes a full result
 *      via `applyTestResult`.
 *   2. `useWatchRun` (this hook, live SSE) — updates via
 *      `applySnapshot` / `applyNodeStatus` / `applyRunLifecycle`.
 *
 * Because both write to the same store, the ExecutionPanel,
 * timeline, and canvas decorations all work for either mode without
 * additional logic.
 */

import { useEffect, useState } from "react";

import { useExecutionStore } from "../store/execution-store";
import { useRunEventsSSE } from "./use-run-events-sse";

export interface UseWatchRunResult {
  /** True once the first `snapshot` event has been received. */
  connected: boolean;
  /** Non-null when the run id was rejected or the transport died. */
  error: string | null;
}

/**
 * Subscribes to the SSE stream for `runId` and pipes every event
 * into the execution store. Pass `null` to disconnect.
 *
 * The hook is idempotent: switching from one run to another closes
 * the previous stream and opens a new one without leaking listeners.
 */
export function useWatchRun(runId: string | null): UseWatchRunResult {
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const applySnapshot = useExecutionStore((s) => s.applySnapshot);
  const applyNodeStatus = useExecutionStore((s) => s.applyNodeStatus);
  const applyRunLifecycle = useExecutionStore((s) => s.applyRunLifecycle);
  const reset = useExecutionStore((s) => s.reset);

  // Reset state whenever the run id changes — avoids showing a
  // previous run's data while the new stream is connecting.
  useEffect(() => {
    if (!runId) return;
    reset();
    setConnected(false);
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  useRunEventsSSE(runId, {
    onSnapshot: (snapshot) => {
      applySnapshot(snapshot);
      setConnected(true);
      setError(null);
    },
    onNodeStatus: (event) => {
      applyNodeStatus(event);
    },
    onRunLifecycle: (event) => {
      applyRunLifecycle(event);
    },
    onNotFound: (event) => {
      setError(`Run ${event.run_id} not found on the server.`);
      setConnected(false);
    },
    onEnd: () => {
      setConnected(false);
    },
    onError: () => {
      // Do not surface the raw Event object — just a stable
      // message. The browser will retry automatically.
      setError("Connection lost. Reconnecting…");
      setConnected(false);
    },
  });

  return { connected, error };
}
