// src/features/memory/lib/useSettingsDraft.ts

/**
 * One draft/baseline/diff implementation for every settings form.
 *
 * Replaces three copy-pasted blocks (`AISettingsForm`,
 * `MemoryRetrievalSettingsForm`, `AgenticSettingsForm`) that each had
 * their own `deepClone`, `computeDiff`, hydrate-effect and `saveSucceeded`
 * flag.
 *
 * Why the old "hydrate when `saveSucceeded`" pattern was wrong
 * ------------------------------------------------------------
 * `mutateAsync` resolves as soon as the PATCH returns. The settings
 * query is only *invalidated* at that point (fire-and-forget, see
 * `mutations.ts`), so its data is still the OLD snapshot when the flag
 * flips. The effect then re-cloned the old snapshot into the draft --
 * the user's just-saved values visually reverted -- and, because the
 * flag was already cleared, the fresh server data arriving a moment
 * later was never adopted. The form stayed on stale values and reported
 * "unsaved changes".
 *
 * The rule here is state-based instead of event-based:
 *
 *   * `baseline` = the last server snapshot the draft was derived from.
 *   * When new server data arrives:
 *       - draft is CLEAN (equals baseline)  -> adopt the server data;
 *       - draft is DIRTY (user is mid-edit) -> keep the draft, move the
 *         baseline, so the diff is computed against the newest server.
 *   * After a successful save, `markSaved(snapshot)` moves the baseline
 *     to what was sent, so the form is clean immediately -- before the
 *     refetch lands -- and any edits made while saving stay dirty.
 */

import { useCallback, useMemo, useState } from 'react';

// ---------------------------------------------------------------------------
// Pure helpers (exported for tests)
// ---------------------------------------------------------------------------

export function deepClone<T>(value: T): T {
  if (value === null || typeof value !== 'object') return value;
  if (Array.isArray(value)) return value.map(deepClone) as T;
  const out: Record<string, unknown> = {};
  for (const [key, inner] of Object.entries(value as Record<string, unknown>)) {
    out[key] = deepClone(inner);
  }
  return out as T;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (!isPlainObject(a) && !Array.isArray(a)) return false;
  if (!isPlainObject(b) && !Array.isArray(b)) return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  const ka = Object.keys(a);
  const kb = Object.keys(b);
  if (ka.length !== kb.length) return false;
  return ka.every(
    (key) =>
      Object.prototype.hasOwnProperty.call(b, key) &&
      deepEqual(
        (a as Record<string, unknown>)[key],
        (b as Record<string, unknown>)[key],
      ),
  );
}

/**
 * Dict-valued settings the backend REPLACES as a whole instead of
 * merging (mirror of `_ATOMIC_KEYS` in `peldrun.memory.domain.settings`).
 * A partial diff of such a dict would silently drop its other keys.
 */
const ATOMIC_KEYS: ReadonlySet<string> = new Set(['extraction_extra_body']);

/**
 * Minimal diff: only the changed leaves, nested objects kept as nested
 * partials (`{extraction: {model_id}}`), arrays and atomic dicts whole.
 */
export function computeLeafDiff(
  base: unknown,
  draft: unknown,
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (!isPlainObject(base) || !isPlainObject(draft)) return out;
  for (const key of new Set([...Object.keys(base), ...Object.keys(draft)])) {
    const b = base[key];
    const d = draft[key];
    if (d === undefined || deepEqual(b, d)) continue;
    out[key] =
      !ATOMIC_KEYS.has(key) && isPlainObject(b) && isPlainObject(d)
        ? computeLeafDiff(b, d)
        : d;
  }
  return out;
}

export interface DraftState<T> {
  baseline: T | null;
  draft: T | null;
}

/** What to do with a (possibly new) server snapshot. See module doc. */
export function reconcile<T>(prev: DraftState<T>, server: T): DraftState<T> {
  if (prev.baseline === null || prev.draft === null) {
    return { baseline: deepClone(server), draft: deepClone(server) };
  }
  if (deepEqual(server, prev.baseline)) return prev;
  const wasClean = deepEqual(prev.draft, prev.baseline);
  return {
    baseline: deepClone(server),
    draft: wasClean ? deepClone(server) : prev.draft,
  };
}

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

export interface SettingsDraft<T> {
  /** `null` until the first server snapshot arrives. */
  draft: T | null;
  /** The server snapshot the draft is compared against. */
  baseline: T | null;
  setDraft: (next: T | ((prev: T) => T)) => void;
  /** Changed leaves vs. the baseline; `{}` when clean. */
  diff: Record<string, unknown>;
  isDirty: boolean;
  /** Drop local edits, back to the baseline. */
  reset: () => void;
  /** Call after a successful save with the draft snapshot that was sent. */
  markSaved: (saved: T) => void;
}

/**
 * @param server The server-side slice this form owns. Merge any
 *   frontend defaults INTO it before passing, so draft and baseline
 *   share the same shape (otherwise defaults show up as phantom edits).
 */
export function useSettingsDraft<T>(server: T | undefined): SettingsDraft<T> {
  const [state, setState] = useState<DraftState<T>>({
    baseline: null,
    draft: null,
  });
  const [lastServer, setLastServer] = useState<T | undefined>(undefined);

  // Adjust state during render (React's documented alternative to a
  // sync-effect): no extra commit, no flash of stale values. Compared
  // by value, so a caller that builds `server` anew each render does
  // not loop.
  if (!deepEqual(server, lastServer)) {
    setLastServer(server === undefined ? undefined : deepClone(server));
    if (server !== undefined) {
      setState((prev) => reconcile(prev, server));
    }
  }

  const setDraft = useCallback((next: T | ((prev: T) => T)) => {
    setState((prev) => {
      if (prev.draft === null) return prev;
      const value =
        typeof next === 'function'
          ? (next as (p: T) => T)(prev.draft)
          : next;
      return { ...prev, draft: value };
    });
  }, []);

  const reset = useCallback(() => {
    setState((prev) =>
      prev.baseline === null
        ? prev
        : { ...prev, draft: deepClone(prev.baseline) },
    );
  }, []);

  const markSaved = useCallback((saved: T) => {
    setState((prev) => ({ ...prev, baseline: deepClone(saved) }));
  }, []);

  const diff = useMemo(
    () =>
      state.baseline && state.draft
        ? computeLeafDiff(state.baseline, state.draft)
        : {},
    [state.baseline, state.draft],
  );

  return {
    draft: state.draft,
    baseline: state.baseline,
    setDraft,
    diff,
    isDirty: Object.keys(diff).length > 0,
    reset,
    markSaved,
  };
}
