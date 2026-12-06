// frontend/src/features/automation/editor/hooks/use-workflow-autosave.ts

"use client";

/**
 * Debounced autosave.
 *
 * Whenever the store becomes dirty, a 2-second timer starts. If no
 * further change occurs before it fires, `useSaveGraph` runs with
 * `silent: true`. If a save is already in flight, the timer is
 * suppressed — we never queue concurrent saves for the same graph.
 *
 * Disabled conditions
 * -------------------
 *   * `enabled === false`          — caller has explicitly opted out
 *                                    (e.g. while the graph is still
 *                                    loading, or during legacy
 *                                    migration preview).
 *   * `dirty === false`            — nothing to save.
 *   * `saving === true`            — previous save still in flight.
 *   * the save mutation is pending — belt and braces on the above.
 *
 * The hook is intentionally idempotent — mounting it twice on the
 * same component is harmless because the store is the single source
 * of `dirty`.
 */

import { useEffect, useRef } from "react";

import { useEditorStore } from "../store/editor-store";
import { useSaveGraph } from "./use-save-graph";

const AUTOSAVE_DELAY_MS = 2000;

export interface UseWorkflowAutosaveOptions {
  enabled?: boolean;
}

export function useWorkflowAutosave(
  automationId: string,
  { enabled = true }: UseWorkflowAutosaveOptions = {},
) {
  const dirty = useEditorStore((s) => s.dirty);
  const saving = useEditorStore((s) => s.saving);
  const saveMutation = useSaveGraph(automationId);

  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!enabled) return;
    if (!dirty) return;
    if (saving || saveMutation.isPending) return;

    // Reset the debounce window on every change.
    if (timerRef.current) {
      clearTimeout(timerRef.current);
    }

    timerRef.current = setTimeout(() => {
      saveMutation.mutate({ silent: true });
    }, AUTOSAVE_DELAY_MS);

    return () => {
      if (timerRef.current) {
        clearTimeout(timerRef.current);
      }
    };
    // `saveMutation.mutate` is stable across renders; including the
    // mutation object would re-create the timer on every state
    // change because it is regenerated. Reference the primitive
    // pieces we actually depend on instead.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [automationId, dirty, saving, enabled, saveMutation.isPending]);
}
