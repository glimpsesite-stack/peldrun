// frontend/src/lib/use-child-event-buffer.ts
"use client";

import { useCallback, useEffect, useRef } from "react";
import type { ChildRunState } from "./types";
import { applyChildEvent } from "./child-run-reducer";

/**
 * useChildEventBuffer — coalesce child-run SSE events into one React
 * state flush per animation frame.
 *
 * ## Why this exists
 *
 * A delegated child run can produce 30–60 events per second while a
 * tool streams. Each event mutates `childRuns` (adding a `thought`,
 * appending a `chunk`, patching a tool's `liveOutput`, …). Applying
 * each one synchronously would trigger a full ChatContainer re-render
 * per chunk — the same problem `useToolStreamBuffer` solves for the
 * parent timeline.
 *
 * This hook accumulates incoming events in a ref and flushes them
 * through `applyChildEvent` ONCE per animation frame (~60 Hz cap).
 * Interleaving between a child's thought and tool events is preserved
 * because they are stored as a plain array, not merged by key.
 *
 * ## Why a for-loop instead of `Array.reduce`
 *
 * TypeScript's overload resolution for `reduce` can lose the
 * accumulator type when the callback delegates to another function
 * whose return type is a `type` alias (`ChildRuns = Record<...>`),
 * falling back to inferring the accumulator as the ARRAY element type.
 * The for-loop keeps the accumulator type unambiguous and compiles
 * identically under every `strict` setting.
 *
 * ## Cleanup
 *
 * The hook cancels any pending `requestAnimationFrame` on unmount and
 * clears the queue. `discard()` is exposed so the caller can drop
 * in-flight events when a run ends, avoiding a stale batch flushing
 * into a NEW run's state.
 */
export function useChildEventBuffer(
  setChildRuns: React.Dispatch<
    React.SetStateAction<Record<string, ChildRunState>>
  >,
): {
  push: (type: string, payload: any) => void;
  flush: () => void;
  discard: () => void;
} {
  const queueRef = useRef<Array<{ type: string; payload: any }>>([]);
  const rafRef = useRef<number | null>(null);

  // Mirror the setter so the callbacks never invalidate on parent
  // re-render. React's `useState` setter is stable, but a future
  // refactor might swap it for a wrapper — mirroring keeps this hook
  // future-proof.
  const setRef = useRef(setChildRuns);
  useEffect(() => {
    setRef.current = setChildRuns;
  }, [setChildRuns]);

  const flushNow = useCallback(() => {
    rafRef.current = null;
    if (queueRef.current.length === 0) return;
    // Snapshot then clear so re-entrant pushes (e.g. a subscriber
    // that synchronously pushes during flush) land in the NEXT frame
    // instead of being silently dropped.
    const batch = queueRef.current;
    queueRef.current = [];
    setRef.current((prev) => {
      let acc: Record<string, ChildRunState> = prev;
      for (let i = 0; i < batch.length; i++) {
        acc = applyChildEvent(acc, batch[i].type, batch[i].payload);
      }
      return acc;
    });
  }, []);

  const scheduleFlush = useCallback(() => {
    if (rafRef.current !== null) return; // already scheduled
    // SSR / non-DOM fallback — flush synchronously.
    if (
      typeof window === "undefined" ||
      typeof requestAnimationFrame !== "function"
    ) {
      flushNow();
      return;
    }
    rafRef.current = requestAnimationFrame(flushNow);
  }, [flushNow]);

  const push = useCallback(
    (type: string, payload: any) => {
      queueRef.current.push({ type, payload });
      scheduleFlush();
    },
    [scheduleFlush],
  );

  /**
   * Force a synchronous flush of everything currently buffered. Use
   * this immediately before a lifecycle event (`child_run_completed`)
   * so pending child events land in the finalized record.
   */
  const flush = useCallback(() => {
    if (rafRef.current !== null) {
      if (typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafRef.current);
      }
      rafRef.current = null;
    }
    flushNow();
  }, [flushNow]);

  /**
   * Drop everything buffered without applying it. Use this when a run
   * ends or a NEW run starts — buffered events from the previous run
   * must never leak into the new state.
   */
  const discard = useCallback(() => {
    if (rafRef.current !== null) {
      if (typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(rafRef.current);
      }
      rafRef.current = null;
    }
    queueRef.current = [];
  }, []);

  // Cleanup on unmount.
  useEffect(() => {
    return () => {
      if (
        rafRef.current !== null &&
        typeof cancelAnimationFrame === "function"
      ) {
        cancelAnimationFrame(rafRef.current);
        rafRef.current = null;
      }
      queueRef.current = [];
    };
  }, []);

  return { push, flush, discard };
}
