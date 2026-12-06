// frontend/src/lib/hydrate-child-runs.ts
import type { ChildRunState } from "./types";
import { applyChildEvent, isChildRoutedEvent } from "./child-run-reducer";

/**
 * Minimal event envelope accepted by the hydrator. Matches the shape
 * of each entry in `data.events` returned by `GET /api/run/jobs/{id}`:
 * the backend persists every SSE event verbatim, so the fields are
 * `type`, `step`, `data`, `metadata` (all optional except `type`).
 */
interface RawEvent {
  type?: string;
  step?: number;
  data?: Record<string, any>;
  metadata?: Record<string, any>;
}

/**
 * Reconstruct the `childRuns` map for a delegated run from a
 * persisted event log.
 *
 * ## Why this exists
 *
 * When a page is refreshed mid-run (or after a run that delegated to
 * specialists), the SSE stream is not yet connected, and
 * `activeChildRuns` — which is populated ONLY by live SSE events
 * through `useChildEventBuffer` — starts empty. `data.events`
 * (persisted by `run_store`) is the ONLY lossless source for the
 * current turn's child state, so a reload must replay it through the
 * SAME reducer the live path uses.
 *
 * ## Why a separate module
 *
 * Keeping the reconstruction in a pure function — no React, no hooks,
 * no side effects — means:
 *   * `use-job-details.ts` stays focused on network + state plumbing.
 *   * Unit tests can exercise the replay against fixture event logs
 *     without mounting the whole hook.
 *   * The reconstruction path and the live path (`applyChildEvent`
 *     called by `useChildEventBuffer`) share a single source of truth
 *     for the reduced state, so they cannot drift.
 *
 * ## Order of operations
 *
 * The three passes MUST run in this order because `applyChildEvent`
 * returns the map unchanged for an unknown child id:
 *
 *   1. **Seed** — build the initial `ChildRunState` record for each
 *      `child_run_started` event. Without this pass, every subsequent
 *      `thought` / `tool_output` / `observation` for that child would
 *      be a no-op.
 *   2. **Reduce** — apply every child-routed event (`thought`,
 *      `chunk`, `tool_output`, `tool_progress`, `observation`, …)
 *      through `applyChildEvent` so `events[]` is rebuilt in
 *      arrival order.
 *   3. **Finalize** — apply terminal lifecycle events
 *      (`child_run_completed` / `_failed` / `_cancelled`) to set the
 *      final `status` and capture `deliverables`, `tokensUsed`,
 *      `durationSeconds`, `error`.
 *
 * ## Failure semantics
 *
 * Malformed entries, unknown events, and events for a child that was
 * never seeded are skipped silently. A truncated JSON write (partial
 * `session.json`) must not prevent the OTHER children from
 * rendering — the user still benefits from seeing the lanes that
 * did survive.
 *
 * @returns A fresh `Record<childRunId, ChildRunState>`. Returns an
 *   empty object when the event list contains no delegations, which
 *   the caller treats as "no child runs to render" and skips calling
 *   `setActiveChildRuns` entirely.
 */
export function hydrateChildRunsFromEvents(
  events: RawEvent[] | null | undefined,
): Record<string, ChildRunState> {
  if (!Array.isArray(events) || events.length === 0) {
    return {};
  }

  // ---- Pass 1: seed from child_run_started records ----
  let childRuns: Record<string, ChildRunState> = {};
  for (const ev of events) {
    if (!ev || ev.type !== "child_run_started") continue;
    const d = ev.data || {};
    const childId =
      typeof d.child_run_id === "string" ? d.child_run_id : "";
    if (!childId) continue;
    // Idempotency: skip if already seeded (defends against a
    // corrupted log containing the same child_run_started twice —
    // e.g. an SSE reconnect that replayed the event after a
    // partial write).
    if (childRuns[childId]) continue;
    childRuns[childId] = {
      childRunId: childId,
      parentRunId:
        typeof d.parent_run_id === "string" ? d.parent_run_id : "",
      taskId: typeof d.task_id === "string" ? d.task_id : "",
      targetAgentId:
        typeof d.target_agent_id === "string"
          ? d.target_agent_id
          : "",
      instruction:
        typeof d.instruction === "string" ? d.instruction : "",
      status: "running",
      startedAt: Date.now(),
      steps: [],
      deliverables: [],
      // Model attribution: the coordinator's CHILD_RUN_STARTED
      // payload carries these after M2. Legacy sessions that predate
      // the field leave them undefined and the lane simply hides the
      // model badge.
      model:
        typeof d.model === "string" && d.model ? d.model : undefined,
      provider:
        typeof d.provider === "string" && d.provider
          ? d.provider
          : undefined,
    };
  }

  // No delegations in this run — nothing more to do.
  if (Object.keys(childRuns).length === 0) {
    return {};
  }

  // ---- Pass 2: apply every child-routed event through the reducer ----
  // The persisted event shape is already compatible with
  // `applyChildEvent`'s envelope parameter (`{type, step?, data?,
  // metadata?}`), so no adaptation is needed here.
  for (const ev of events) {
    if (!ev || !ev.type) continue;
    if (
      !isChildRoutedEvent(
        ev.type,
        ev as { metadata?: Record<string, any> },
      )
    ) {
      continue;
    }
    childRuns = applyChildEvent(childRuns, ev.type, ev);
  }

  // ---- Pass 2b: apply model-switch events ----
  //
  // CHILD_RUN_MODEL_SWITCHED is a lifecycle event but NOT a
  // "child-routed" one, so it never reaches applyChildEvent (see
  // isChildRoutedEvent's definition — the routed set is thought /
  // chunk / tool_output / tool_progress / observation /
  // child_run_step). Fold each switch into the child's record here
  // so a reloaded child lane still shows the fallback chain that
  // fired during the run.
  for (const ev of events) {
    if (!ev || ev.type !== "child_run_model_switched") continue;
    const d = ev.data || {};
    const childId =
      typeof d.child_run_id === "string" ? d.child_run_id : "";
    const existing = childRuns[childId];
    if (!childId || !existing) continue;

    const toModel = String(d.model || "");
    if (!toModel) continue;

    const switched = {
      from:
        typeof d.from_model === "string" && d.from_model
          ? d.from_model
          : undefined,
      to: toModel,
      reason: String(d.reason || ""),
    };

    childRuns[childId] = {
      ...existing,
      model: toModel,
      provider:
        typeof d.provider === "string" && d.provider
          ? d.provider
          : existing.provider,
      modelSwitches: [...(existing.modelSwitches ?? []), switched],
    };
  }

  // ---- Pass 3: finalize with terminal lifecycle events ----
  for (const ev of events) {
    if (!ev || !ev.type) continue;
    if (
      ev.type !== "child_run_completed" &&
      ev.type !== "child_run_failed" &&
      ev.type !== "child_run_cancelled"
    ) {
      continue;
    }
    const d = ev.data || {};
    const childId =
      typeof d.child_run_id === "string" ? d.child_run_id : "";
    const existing = childRuns[childId];
    if (!childId || !existing) continue;

    const finalStatus: "completed" | "failed" | "cancelled" =
      ev.type === "child_run_completed"
        ? "completed"
        : ev.type === "child_run_cancelled"
          ? "cancelled"
          : "failed";

    childRuns[childId] = {
      ...existing,
      status: finalStatus,
      finishedAt: Date.now(),
      durationSeconds:
        typeof d.duration_seconds === "number"
          ? d.duration_seconds
          : existing.durationSeconds,
      deliverables: Array.isArray(d.deliverables)
        ? (d.deliverables as string[])
        : existing.deliverables,
      tokensUsed:
        typeof d.tokens_used === "number"
          ? d.tokens_used
          : existing.tokensUsed,
      costNanoUsd:
        typeof d.cost_nano_usd === "number"
          ? d.cost_nano_usd
          : existing.costNanoUsd,
      error: typeof d.error === "string" ? d.error : existing.error,
    };
  }

  return childRuns;
}
