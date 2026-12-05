// Path: frontend/src/components/chat/chat-container/hooks/use-job-details.ts
"use client";

import { useCallback, useEffect, useRef } from "react";
import type { AttachedUserFile, ChatTurn } from "@/components/chat/chat-thread";
import type { StepEvent } from "@/components/chat/chat-timeline";
import { safeRender } from "../utils";
import type { ChatStatus, TokenUsage, UsageMetrics } from "../types";
import type { ChildRunState, GeneratedImage } from "@/lib/types";
import { hydrateChildRunsFromEvents } from "@/lib/hydrate-child-runs";
import type { DelegationApprovalRequest } from "@/lib/types";


/**
 * Merge consecutive ``thought`` steps that belong to the same numeric
 * step into a single block.
 *
 * Background
 * ----------
 * The SSE stream persists EVERY thought delta as its own event in
 * ``session.json`` (one token = one event). The live SSE path in
 * ``use-sse-stream.ts`` already concatenates these deltas into the
 * last thought step during streaming, so the user sees one growing
 * bubble. But the replay path (this file) creates a separate
 * ``StepEvent`` per persisted event, which produces N separate
 * bubbles on every page refresh — one for every token the model ever
 * emitted.
 *
 * This function restores the same behavior for replay: consecutive
 * thoughts for the same step become one coherent block. A tool call,
 * observation, or any other event between two thoughts breaks the
 * run (correctly), so reasoning on either side of a tool call is
 * preserved as distinct blocks.
 *
 * Called BEFORE the empty-content filter so that whitespace-only
 * deltas (e.g. ``" "`` between words) survive concatenation — the
 * filter would otherwise drop them, corrupting word boundaries.
 */
function mergeConsecutiveThoughts(steps: StepEvent[]): StepEvent[] {
  if (!steps || steps.length === 0) return steps;
  const merged: StepEvent[] = [];
  for (const step of steps) {
    const last = merged.length > 0 ? merged[merged.length - 1] : null;
    if (
      last !== null &&
      last.type === "thought" &&
      step.type === "thought" &&
      last.step === step.step
    ) {
      // Adjacent thoughts for the same step: concatenate content.
      // Keep the earliest id/timestamp so React's key stays stable.
      merged[merged.length - 1] = {
        ...last,
        content: last.content + step.content,
      };
    } else {
      merged.push(step);
    }
  }
  return merged;
}


interface UseJobDetailsParams {
  setActiveChatId: (id: string | null) => void;
  setSubmittedPrompt: (p: string) => void;
  setSubmittedFiles: (files: AttachedUserFile[]) => void;
  setSelectedAgentId: (id: string) => void;
  setExecMode: (m: any) => void;
  setActiveModelName: (m: string) => void;
  /**
   * Sync the frontend's active-provider selection from the chat's
   * persisted `provider_name` field when a chat is loaded.
   *
   * WHY this exists (mirrors `setActiveModelName` exactly):
   *
   *   `activeProvider` in ChatContainer is sourced from the GLOBAL
   *   `useAppStorage("active_provider")` slot. Without this sync,
   *   switching to a different chat (or refreshing) leaves the
   *   current turn's identity header showing whatever provider the
   *   user last selected ANYWHERE — not the one that produced THIS
   *   chat's most recent run.
   *
   *   Historical turns are unaffected: they read their own
   *   per-turn `provider` snapshot from `session.json` (see the
   *   turns[] mapping below), so they always display the provider
   *   that actually generated them.
   *
   * The setter is optional to keep the hook usable from any future
   * consumer that does not subscribe to `active_provider` (e.g. a
   * read-only history viewer). When omitted, the sync is a no-op
   * and the existing global value is preserved.
   */
  setActiveProvider?: (p: string) => void;
  /**
   * Called after a chat is loaded from the backend. Provides the
   * authoritative provider/model of the LAST turn in the loaded
   * session (from session.json), so the caller can sync its per-turn
   * snapshot refs and keep the current turn's header showing the
   * correct provider after a reload.
   *
   * Without this, a page reload leaves `runStartProviderRef` at the
   * mount-time value while `activeProvider` is overwritten with
   * `data.provider_name` — the current turn header would then show
   * whichever value happened to win.
   */
  onChatLoaded?: (snapshot: {
    provider: string | null;
    model: string | null;
    mode?: "agent" | "chat";
  }) => void;
  setStatus: (s: ChatStatus) => void;
  setFinalResult: (r: string | null) => void;
  setSessionTimestamp: (t: string) => void;
  setHistoryTurns: React.Dispatch<React.SetStateAction<ChatTurn[]>>;
  setTokensUsed: React.Dispatch<React.SetStateAction<TokenUsage>>;
  setCurrentUsageMetrics: (m: UsageMetrics | null) => void;
  setSteps: React.Dispatch<React.SetStateAction<StepEvent[]>>;
  /**
   * [CHAT-REASONING] Reconstructs the dedicated reasoning stream for
   * Chat mode after a page refresh. Chat mode does not use `steps[]`,
   * so a naive replay would leave the reasoning panel empty even
   * though the persisted events carry the full thought stream.
   * Optional so agent-only consumers remain unaffected.
   */
  setChatReasoningText?: React.Dispatch<React.SetStateAction<string>>;
  /**
   * [Phase 6] Setter for MODEL-GENERATED images belonging to the
   * CURRENT (in-flight or just-completed) turn.
   *
   * PURPOSE
   * -------
   * ChatContainer renders the active turn from three separate
   * sources that the hook populates independently:
   *
   *   * `submittedPrompt` (from `data.prompt`) — the prompt bubble.
   *   * `finalResult`      (from `data.result`) — the deliverable text.
   *   * `setSteps`         (from `data.events`) — the timeline.
   *
   * Generated images belong to a fourth slot — `activeGeneratedImages`
   * — which the reducer fills during live streaming (see
   * use-sse-stream.ts). On a page refresh the SSE stream is not
   * connected yet, so without this hook the slot stays empty and the
   * current turn's images disappear even though they are present in
   * `data.events`.
   *
   * HYDRATION SOURCE
   * ----------------
   * We reconstruct the list from ``data.events`` filtered to
   * ``type === "image_output"``. This is the ONLY lossless source
   * for the CURRENT turn:
   *
   *   * `data.turns[-1].generated_images` is populated only AFTER the
   *     turn is flushed by chat_dispatch / agent_post_run — it is
   *     therefore the source for HISTORICAL turns (handled in the
   *     `turns.map()` block below), not for the current one.
   *
   *   * `data.events` is populated incrementally by the backend as
   *     every SSE event is persisted to run_store, so an image_output
   *     event is guaranteed to be present here regardless of whether
   *     the turn has finished flushing.
   *
   * DEDUPLICATION
   * -------------
   * Two guards:
   *   * Within the hydration loop, `image_id` dedupe (identical to
   *     the reducer's own guard in stream-reducer.ts).
   *   * Across sources: on a RUNNING job, live SSE will also emit
   *     image_output events after hydration completes. The SSE
   *     handler's `setActiveGeneratedImages` callback is the same
   *     reducer-style append-with-dedupe that this hook uses, so
   *     duplicate deliveries between hydration and SSE are collapsed.
   *
   * If omitted, the hook leaves current-turn image hydration as a
   * no-op — safe for agent-only consumers and read-only viewers.
   */
  setActiveGeneratedImages?: React.Dispatch<
    React.SetStateAction<GeneratedImage[]>
  >;
  /**
   * Setter for the CURRENT turn's delegated child-run state.
   *
   * Populated by `hydrateChildRunsFromEvents(data.events)` when the
   * job is loaded — the same map that the live SSE path builds from
   * `child_run_started` / `thought` / `tool_output` / `observation`
   * events. Without this, a page refresh during (or after) a
   * delegated run leaves `activeChildRuns` empty because:
   *
   *   * The SSE stream is not yet connected.
   *   * Once it connects, `after_sequence` skips the historical
   *     child events that produced `activeChildRuns` — only NEW
   *     events reflow.
   *
   * Optional so read-only consumers (history viewers, tests) can
   * omit it — when missing, child-run hydration is skipped and the
   * current turn renders without the SubtaskTree (same behavior as
   * pre-delegation turns).
   */
  setActiveChildRuns?: React.Dispatch<
    React.SetStateAction<Record<string, ChildRunState>>
  >;
  /**
   * Setter for delegation approval cards. Pending approvals are rebuilt from
   * the persisted event log because the SSE resume point skips the original
   * `approval_required` event after a reload.
   */
  setPendingApprovals?: React.Dispatch<
    React.SetStateAction<Record<string, DelegationApprovalRequest>>
  >;
  setCurrentStepNum: (n: number) => void;
  currentStepNumRef: React.MutableRefObject<number>;
  fetchJobFiles: (jobId: string) => void;
  /**
   * Shared "last intent wins" counter owned by ChatContainer.
   *
   * Incremented on every explicit user intent (send / regenerate /
   * new session). Each in-flight hydration captures the counter as its
   * epoch at start; after the network round-trip completes it compares
   * the counter against the captured value. If they differ, a newer
   * intent has taken over and this snapshot MUST NOT be applied — it
   * would otherwise clobber the live SSE state with stale data.
   */
  hydrationEpochRef: React.MutableRefObject<number>;
  // [Phase F.3.b] connectStream now accepts the chatId and seeding
  // metadata. This mirrors the signature exposed by useSseStream
  // (chat-container/hooks/use-sse-stream.ts) after Phase F.3.a, which
  // delegates to runStreamManager.registerRun().
  connectStream: (
    jobId: string,
    chatId?: string,
    options?: {
      prompt?: string;
      title?: string;
      agentId?: string;
      projectId?: string;
    },
  ) => void;
}

/**
 * Project the top-level ``attachments`` array returned by
 * ``GET /api/run/jobs/{id}`` into the ``AttachedUserFile`` shape consumed
 * by ``UserMessageBubble`` / ``AttachedFileCard``.
 *
 * Mirrors ``_project_attachments_for_turn`` on the backend: entries
 * without a valid string ``fileId`` are dropped, duplicates are
 * collapsed, and optional fields are only included when well-typed.
 * Non-array inputs yield ``[]`` so a schema drift on the backend never
 * crashes the container during hydration.
 */
function projectAttachmentsForCurrentTurn(
  attachments: unknown
): AttachedUserFile[] {
  if (!Array.isArray(attachments)) return [];
  const result: AttachedUserFile[] = [];
  const seen = new Set<string>();
  for (const a of attachments) {
    if (!a || typeof a !== "object") continue;
    const entry = a as Record<string, unknown>;
    const fileId = entry.fileId;
    if (typeof fileId !== "string" || !fileId) continue;
    if (seen.has(fileId)) continue;
    seen.add(fileId);
    const fileNameRaw = entry.fileName;
    const name =
      typeof fileNameRaw === "string" && fileNameRaw ? fileNameRaw : fileId;
    const item: AttachedUserFile = { name, fileId };
    const mimeType = entry.mimeType;
    if (typeof mimeType === "string" && mimeType) {
      item.mimeType = mimeType;
    }
    const width = entry.width;
    if (typeof width === "number") item.width = width;
    const height = entry.height;
    if (typeof height === "number") item.height = height;
    result.push(item);
  }
  return result;
}

/**
 * Fetches a job's persisted state (turn history, replayed events, usage)
 * and, if the job is still running, attaches the SSE stream.
 *
 * Design note:
 *   The caller passes `params` inline on every render, so its identity is
 *   not stable. To keep the returned callback referentially stable — which
 *   is essential for the parent's `useEffect(..., [initialJobId, fetchJobDetails])`
 *   dependency array — the params object is mirrored into a ref and the
 *   callback is declared with an empty dependency list.
 */
export function useJobDetails(params: UseJobDetailsParams) {
  const paramsRef = useRef(params);
  useEffect(() => {
    paramsRef.current = params;
  }, [params]);

  return useCallback(async (jobId: string) => {
    const p = paramsRef.current;
    // Each hydration claims a new epoch. A send, a new session or a newer
    // hydration bumps the counter, which invalidates this one.
    const epoch = ++p.hydrationEpochRef.current;

    try {
      const res = await fetch(`/api/run/jobs/${jobId}`);
      if (!res.ok) return;

      const data = await res.json();
      if (p.hydrationEpochRef.current !== epoch) {
        console.warn("[hydrate] dropped stale snapshot", { jobId, epoch });
        return;
      }
      if (data.chat_id) p.setActiveChatId(data.chat_id);
      if (data.prompt) p.setSubmittedPrompt(data.prompt);
      // Project the current turn's multimodal attachments. Populated
      // whenever the session carries image references at the top level
      // (i.e. before the turn has been flushed into turns[] by the next
      // run). This is the ONLY path that lets a page reload surface the
      // active turn's images; historical turns get theirs from
      // ``t.attached_files`` during the turns[] loop below.
      p.setSubmittedFiles(
        projectAttachmentsForCurrentTurn(data.attachments)
      );
      if (data.agent_id) p.setSelectedAgentId(data.agent_id);
      if (data.mode) p.setExecMode(data.mode);
      if (data.model) p.setActiveModelName(data.model);
      // Sync the active provider from the persisted session so the
      // CURRENT turn's identity header matches the provider that
      // actually produced it. Falls through silently when either
      // the backend did not expose `provider_name` (pre-fix
      // sessions) or the caller did not supply a setter (read-only
      // consumers).
      //
      // Historical turns are NOT affected by this assignment: their
      // provider comes from `t.provider` on each turn object (see
      // the turns[] mapping below), which was captured at run
      // archive time and is therefore immune to any later global
      // selection changes.
      if (data.provider_name && typeof data.provider_name === "string") {
        p.setActiveProvider?.(data.provider_name);
      }
      // Sync the caller's per-turn snapshot refs with the loaded
      // session's authoritative values. Only invoked when at least
      // one value is present so legacy sessions with no provider
      // metadata do not clear an in-flight ref.
      if (data.provider_name || data.model || data.mode) {
        p.onChatLoaded?.({
          provider:
            typeof data.provider_name === "string"
              ? data.provider_name
              : null,
          model:
            typeof data.model === "string" ? data.model : null,
          mode:
            data.mode === "agent" || data.mode === "chat"
              ? data.mode
              : undefined,
        });
      }
      if (data.status) p.setStatus(data.status);
      if (data.result) p.setFinalResult(safeRender(data.result));
      p.setSessionTimestamp(
        data.created_at || data.timestamp || new Date().toLocaleString()
      );

      if (data.turns && Array.isArray(data.turns)) {
        const loadedTurns: ChatTurn[] = data.turns.map(
          (t: any, idx: number) => {
            // Build raw steps first (no filtering). Filtering happens
            // AFTER merge so that whitespace-only thought deltas (e.g.
            // " " between words) survive concatenation.
            const rawSteps: StepEvent[] = (t.events || []).map(
              (ev: any, evIdx: number) => ({
                id: `hist-${idx}-step-${evIdx}`,
                step: ev.step || 1,
                type: ev.type || "thought",
                content: safeRender(
                  ev.data?.thought ||
                    ev.data?.output ||
                    ev.data?.content ||
                    ev.data ||
                    JSON.stringify(ev)
                ),
                toolName:
                  ev.data?.tool_name || ev.data?.name || ev.data?.tool,
                timestamp: ev.timestamp || "",
              })
            );

            // [FIX-THOUGHT-MERGE] Collapse N consecutive thought deltas
            // (same step) into one block, then filter out truly empty
            // entries. Mirrors the live-streaming behavior in
            // use-sse-stream.ts, which appends deltas to the last step.
            const mergedSteps = mergeConsecutiveThoughts(rawSteps);
            const replayedSteps = mergedSteps.filter(
              (ev: StepEvent) =>
                ev.content.trim() !== "" || Boolean(ev.toolName)
            );

            // Reconstruct reasoning text from persisted events,
            // REGARDLESS of `t.mode`.
            //
            // `t.mode` is unreliable in legacy sessions (missing
            // entirely) and in some edge cases may be stamped
            // incorrectly. The presence of `thought` events is the
            // only definitive evidence that reasoning was captured.
            // A turn that carries thoughts will display the panel;
            // a turn with none will simply skip it.
            let hydratedReasoningText: string | undefined = undefined;
            {
              const reasoningParts: string[] = [];
              (t.events || []).forEach((ev: any) => {
                if (ev.type !== "thought") return;
                const raw =
                  ev.data?.thought ??
                  ev.data?.delta ??
                  ev.data?.content;
                if (typeof raw === "string" && raw) {
                  reasoningParts.push(raw);
                }
              });
              if (reasoningParts.length > 0) {
                hydratedReasoningText = reasoningParts.join("");
              }
            }

            return {
              // v4.1 FIX (root cause): `t.job_id` is NOT guaranteed unique
              // across turns. The backend persists `turns[].job_id` as
              // the session's `chat_id` in several cases (e.g. legacy
              // sessions written before per-turn job ids existed, or
              // any turn produced by a `regenerate` that reused the
              // chat-scoped id). Because `id` is consumed as a React
              // list key in ChatThread, two such turns collide:
              //   "Encountered two children with the same key"
              //
              // Appending `idx` guarantees uniqueness in this hook,
              // which is what makes the whole history render reliably
              // after F5 — regardless of what the backend stored.
              //
              // `jobId` below is left verbatim (still carries the real
              // job id, possibly empty) because regeneration sends it
              // to `POST /api/run` as `regenerate_turn_id`. Changing
              // that field would break regeneration against older
              // sessions.
              id: `${t.job_id || "turn"}-${idx}`,
              jobId: t.job_id || "",
              prompt: t.prompt || "",
              timestamp: t.created_at || "",
              steps: replayedSteps,
              finalResult: safeRender(t.result),
              status: t.status || "completed",
              model: t.model,
              // Provider snapshot captured by the backend at turn
              // archival time (see start_run.py → turns.append({...
              // "provider": existing_chat.get("provider_name") ...})).
              //
              // This is what keeps each historical turn displaying
              // the provider that ACTUALLY produced it, even when
              // the user has since switched to a different provider.
              //
              // `||` normalizes three inputs to `undefined`:
              //   * `undefined`        → field was never set (pre-fix
              //                          sessions on disk).
              //   * `null`             → backend explicitly cleared it.
              //   * empty string ""    → legacy session that saved a
              //                          blank provider_name.
              // HistoricalTurn then falls back to `activeProvider` in
              // exactly those cases, preserving the pre-fix behavior
              // for old data without ever masking a valid provider.
              provider: t.provider || undefined,
              // Optional mode field. HistoricalTurn already infers
              // `mode` from step count when this is undefined, so this
              // is a pass-through improvement only — it does not
              // change behavior for sessions where the backend does
              // not persist `mode` per turn.
              mode:
                t.mode === "agent" || t.mode === "chat"
                  ? t.mode
                  : undefined,
              // [Phase 6] MODEL-GENERATED image references for this
              // historical turn.
              //
              // Source: ``session.json`` turns[] field
              // ``generated_images``, written by the backend at turn
              // archive time (chat_dispatch.py for chat mode,
              // agent_post_run.py for agent mode).
              //
              // Shape: exactly matches the ``GeneratedImage``
              // TypeScript interface (snake_case on the wire,
              // camelCase in the browser — but all fields here are
              // already snake_case because the backend uses the
              // same naming convention as the frontend's
              // ``GeneratedImage`` interface).
              //
              // Defensive filter: reject entries that lack a valid
              // ``image_id`` string. This guards against schema
              // drift on very old sessions (pre-Phase-6 turns may
              // carry a stale field) and against partially-written
              // entries from a crashed backend mid-archive.
              generatedImages:
                Array.isArray(t.generated_images) &&
                t.generated_images.length > 0
                  ? (t.generated_images as GeneratedImage[]).filter(
                      (gi: any) =>
                        gi &&
                        typeof gi === "object" &&
                        typeof gi.image_id === "string" &&
                        gi.image_id.length > 0,
                    )
                  : undefined,
              // [REGRESSION-FIX] Attach the reconstructed reasoning
              // text to the ChatTurn so HistoricalTurn can render
              // the Reasoning panel after a page reload.
              //
              // Root cause of the "reasoning panel disappears after
              // F5" regression: `hydratedReasoningText` was computed
              // a few lines above but never returned as part of the
              // turn object. The field was therefore `undefined` for
              // every historical turn, and HistoricalTurn's rendering
              // guard `turn.chatReasoningText && turn.chatReasoningText.trim()`
              // always failed.
              //
              // The CURRENT (last) turn was unaffected because it is
              // rendered by ChatThread from `data.events` (via
              // `setChatReasoningText`), not from this map.
              chatReasoningText: hydratedReasoningText,
              // Delegated child-run snapshots for this ARCHIVED turn.
              // Populated by the backend's `record_turn_and_sync`
              // (see chat_storage_engine.py) whenever the turn
              // produced one or more `delegate_task` invocations.
              // Omitted for turns that never delegated — keeps
              // `HistoricalTurn`'s `turn.childRuns && ...` guard
              // cheap and skips the SubtaskTree entirely.
              //
              // Shape validation: `t.child_runs` is trusted as-is
              // because the backend writes it from the same
              // `ChildRunState` shape the frontend uses. Any
              // corrupted entry will simply render as an empty lane
              // (ChildRunLane guards `events ?? []`), not crash.
              // Delegated child-run snapshots for this ARCHIVED turn.
              //
              // Resolution order:
              //
              //   1. EXPLICIT — `t.child_runs` written by the backend's
              //      `record_turn_and_sync(..., child_runs=...)` call.
              //      This is the compact form: a pre-reduced snapshot
              //      with final `status` / `deliverables` / `tokensUsed`
              //      / `durationSeconds` / `error` baked in, so the
              //      frontend skips replaying events.
              //
              //   2. RECONSTRUCT — replay `t.events` through
              //      `hydrateChildRunsFromEvents`, the SAME reducer
              //      that powers live SSE ingestion
              //      (`applyChildEvent`). This path is required today
              //      because `peldrun_engine.py` does NOT call
              //      `record_turn_and_sync` at all (that happens in the
              //      dispatcher's post-run handler, which does not
              //      currently forward `child_runs`). The child events
              //      — `child_run_started` / `thought` / `tool_call` /
              //      `observation` / `child_run_completed` — are
              //      already present in `t.events` because they flow
              //      through the same `dispatch_event` path as every
              //      other SSE event, so the reducer rebuilds the
              //      same `ChildRunState` map the user watched live.
              //
              //      Result: a page reload renders the identical
              //      `SubtaskTree` — same lanes, same events, same
              //      terminal status, same deliverables — with ZERO
              //      backend changes required.
              //
              //   3. FALLBACK — `undefined` when neither source
              //      produced a child (turn predates delegation, or
              //      delegation was disabled). `HistoricalTurn`'s
              //      `turn.childRuns && ...` guard then skips the
              //      `SubtaskTree` entirely, matching pre-multi-agent
              //      turns.
              childRuns: (() => {
                if (
                  t.child_runs &&
                  typeof t.child_runs === "object" &&
                  !Array.isArray(t.child_runs) &&
                  Object.keys(t.child_runs).length > 0
                ) {
                  return t.child_runs as Record<string, ChildRunState>;
                }
                const hydrated = hydrateChildRunsFromEvents(
                  t.events || [],
                );
                return Object.keys(hydrated).length > 0
                  ? hydrated
                  : undefined;
              })(),
              // Agent that produced THIS turn — the "from" side of
              // every child handoff banner. Written by
              // `record_turn_and_sync(..., agent_id=...)` (see
              // chat_storage_engine.py) when the caller supplies it.
              // `undefined` on turns persisted before this field
              // existed, in which case HistoricalTurn's `AgentChip`
              // falls back to "peldrun" (the built-in coordinator
              // identity) — the correct default for the vast
              // majority of archived turns.
              // Agent that produced THIS turn — the "from" side of
              // every child handoff banner.
              //
              // Resolution order:
              //
              //   1. PER-TURN — `t.agent_id`, written by the backend's
              //      `record_turn_and_sync(..., agent_id=...)` call.
              //      Correct even if the user changed the agent
              //      selection BETWEEN this turn and a later one.
              //
              //   2. SESSION-LEVEL — `data.agent_id`, the CURRENT
              //      session's agent. Accurate for turns created
              //      before this session's agent last changed. Wrong
              //      only for turns that ran under a DIFFERENT agent
              //      before a user switch — a cosmetic mislabel the
              //      `HandoffBanner` tolerates gracefully (falls back
              //      to `"peldrun"` label).
              //
              //   3. FALLBACK — `undefined`. `HistoricalTurn` passes
              //      it to `SubtaskTree`, which forwards it to
              //      `HandoffBanner`; `AgentChip` resolves
              //      `undefined` to `"peldrun"` (the built-in
              //      coordinator identity) — the correct default for
              //      the vast majority of archived turns.
              agentId: (() => {
                if (typeof t.agent_id === "string" && t.agent_id) {
                  return t.agent_id;
                }
                if (typeof data.agent_id === "string" && data.agent_id) {
                  return data.agent_id;
                }
                return undefined;
              })(),
              producedFiles: t.produced_files,
              attachedFiles: t.attachedFiles || undefined,
              usage: t.usage || undefined,
              tokensUsed: t.usage
                ? {
                    input: t.usage.prompt_tokens || t.usage.input_tokens || 0,
                    output:
                      t.usage.completion_tokens ||
                      t.usage.output_tokens ||
                      0,
                    total: t.usage.total_tokens || 0,
                  }
                : undefined,
            };
          }
        );
        p.setHistoryTurns(loadedTurns);

        if (data.usage_summary && data.usage_summary.total_tokens > 0) {
          p.setTokensUsed({
            input: data.usage_summary.input_tokens || 0,
            output: data.usage_summary.output_tokens || 0,
            total: data.usage_summary.total_tokens || 0,
          });
          p.setCurrentUsageMetrics({
            cost_usd: data.usage_summary.total_cost_usd,
            latency_ms: data.usage_summary.latency_ms,
            tokens_per_second: data.usage_summary.tokens_per_second,
          });
        }
      }

      if (data.events && Array.isArray(data.events)) {
        // Build raw steps first (no filtering). The filter runs after
        // merge so that whitespace-only thought deltas survive
        // concatenation and word boundaries are preserved.
        const rawReplayed: StepEvent[] = [];
        data.events.forEach((ev: any, idx: number) => {
          const evType = ev.type || "thought";
          const evContent =
            ev.data?.thought ||
            ev.data?.output ||
            ev.data?.content ||
            ev.data ||
            JSON.stringify(ev);
          const rendered = safeRender(evContent);
          const tool = ev.data?.tool_name || ev.data?.name || ev.data?.tool;

          const replayedStep: StepEvent = {
            id: `replay-${idx}-${Math.random()}`,
            step: ev.step || 1,
            type: evType,
            content: rendered,
            toolName: tool,
            timestamp: ev.timestamp || new Date().toLocaleTimeString(),
          };

          // image_results events carry structured image metadata
          // (proxied URLs, dimensions, source pages) that is NOT
          // recoverable from the rendered markdown string. Without
          // this preservation, the ChatTimeline receives an
          // image_results step with an empty `images` array after
          // a page refresh, so the gallery never renders again.
          if (
            evType === "image_results" &&
            ev.data &&
            typeof ev.data === "object"
          ) {
            const evImages = (ev.data as any).images;
            if (Array.isArray(evImages) && evImages.length > 0) {
              replayedStep.images = evImages;
              replayedStep.imageProvider =
                typeof (ev.data as any).provider === "string"
                  ? (ev.data as any).provider
                  : undefined;
              replayedStep.imageQuery =
                typeof (ev.data as any).query === "string"
                  ? (ev.data as any).query
                  : undefined;
            }
          }

          rawReplayed.push(replayedStep);
        });

        // [FIX-THOUGHT-MERGE] Collapse N consecutive thought deltas
        // (same step) into one block, then filter out truly empty
        // entries. This is what makes a page refresh show ONE
        // reasoning block per step instead of one bubble per token.
        const mergedReplayed = mergeConsecutiveThoughts(rawReplayed);
        const replayed = mergedReplayed.filter(
          (ev) => ev.content.trim() !== "" || Boolean(ev.toolName)
        );

        p.setSteps(replayed);
        const maxStep = replayed.reduce((max, s) => Math.max(max, s.step), 0);
        if (maxStep > 0) {
          p.setCurrentStepNum(maxStep);
          p.currentStepNumRef.current = maxStep;
        }

        // [Phase 6] Reconstruct the CURRENT turn's generated images
        // from the persisted events.
        //
        // Position in this flow
        // ---------------------
        // Runs BEFORE the reasoning-block reconstruction below so
        // that the ordering of visible artifacts matches the SSE
        // order the user originally saw: images typically stream
        // BEFORE the final reasoning wrap-up (the model "shows"
        // the image first, then explains it).
        //
        // Why this source and not `data.turns[-1]`
        // ---------------------------------------
        // The `turns[]` array describes HISTORICAL turns that have
        // already been flushed by chat_dispatch / agent_post_run.
        // The CURRENT turn is what the user is viewing right now
        // and is rendered from `data.prompt` + `data.result` +
        // `data.events` — not from `turns[-1]`. The image_output
        // events persisted in `data.events` are the only lossless
        // source for the current turn's images.
        //
        // Deduplication
        // -------------
        // Two independent guards, both cheap:
        //   * `seenIds` Set inside the loop — protects against a
        //     corrupted store that contains the same image_id twice
        //     (e.g. a retry that re-emitted the same event before
        //     the reset landed).
        //   * The `setActiveGeneratedImages` callback itself is the
        //     same reducer-style append-with-dedupe that live SSE
        //     uses (see use-sse-stream.ts), so if a reconnection
        //     happens during hydration, duplicates are collapsed at
        //     both ends.
        //
        // Failure handling
        // ----------------
        // Any per-event parse error is skipped silently — one
        // malformed image_output record must not prevent the rest
        // of the images from rendering.
        if (p.setActiveGeneratedImages) {
          const seenIds = new Set<string>();
          const hydratedImages: GeneratedImage[] = [];

          for (const ev of data.events) {
            if (!ev || ev.type !== "image_output") continue;
            const d = (ev as any).data;
            if (!d || typeof d !== "object") continue;

            const imageId = String(d.image_id || d.file_id || "");
            if (!imageId || seenIds.has(imageId)) continue;
            seenIds.add(imageId);

            try {
              hydratedImages.push({
                image_id: imageId,
                file_id:
                  typeof d.file_id === "string" && d.file_id
                    ? d.file_id
                    : imageId,
                artifact_id:
                  typeof d.artifact_id === "string"
                    ? d.artifact_id
                    : null,
                mime_type:
                  typeof d.mime_type === "string"
                    ? d.mime_type
                    : "application/octet-stream",
                width:
                  typeof d.width === "number" ? d.width : null,
                height:
                  typeof d.height === "number" ? d.height : null,
                size_bytes:
                  typeof d.size_bytes === "number"
                    ? d.size_bytes
                    : null,
                sha256:
                  typeof d.sha256 === "string" ? d.sha256 : null,
                position:
                  typeof d.position === "number" ? d.position : null,
                url: typeof d.url === "string" ? d.url : null,
                provider:
                  typeof d.provider === "string" ? d.provider : null,
                model:
                  typeof d.model === "string" ? d.model : null,
                inline: Boolean(d.inline),
                data_base64:
                  typeof d.data_base64 === "string"
                    ? d.data_base64
                    : null,
                metadata:
                  d.metadata && typeof d.metadata === "object"
                    ? (d.metadata as Record<string, unknown>)
                    : {},
              });
            } catch (imgParseErr) {
              console.warn(
                "[hydrate] dropped malformed image_output event",
                { jobId, error: imgParseErr },
              );
            }
          }

          if (hydratedImages.length > 0) {
            // Only invoke the setter when we actually found images.
            // This avoids clobbering any live SSE-accumulated state
            // for a RUNNING job — the SSE handler may already have
            // pushed a superset of what `data.events` contains
            // (data.events lags by at most one persistence cycle).
            p.setActiveGeneratedImages((prev) => {
              const existing = new Set(prev.map((i) => i.image_id));
              const merged = [...prev];
              for (const img of hydratedImages) {
                if (!existing.has(img.image_id)) {
                  merged.push(img);
                  existing.add(img.image_id);
                }
              }
              return merged;
            });
          } else if (data.status !== "running") {
            // No images and the run is terminal — clear any stale
            // state from a previously-opened session. For a RUNNING
            // job with no persisted images yet, leave state untouched
            // so a concurrent SSE delivery is not lost.
            p.setActiveGeneratedImages((prev) =>
              prev.length > 0 ? [] : prev,
            );
          }
        }

        // [CHAT-REASONING] For chat mode, reconstruct the reasoning
        // stream from the persisted events. Chat mode has no `steps`
        // timeline in the UI, so without this the reasoning panel
        // would appear empty after a page refresh — even though the
        // events clearly contain hundreds of thought deltas.
        //
        // We concatenate the deltas verbatim (no mergeConsecutiveThoughts
        // needed here because we're building a single string, not an
        // array of Steps). Deltas already include whitespace tokens
        // that preserve word boundaries.
        // Reconstruct reasoning text for the CURRENT turn,
        // REGARDLESS of `data.mode`.
        //
        // Same rationale as the per-turn reconstruction above:
        // `data.mode` is not a reliable signal. We use it only to
        // know when to explicitly CLEAR stale state for chat-mode
        // sessions that genuinely produced no thoughts. For any
        // events that contain thought deltas, we always restore
        // them so the panel survives a reload.
        if (p.setChatReasoningText) {
          const reasoningParts: string[] = [];
          data.events.forEach((ev: any) => {
            if (ev.type !== "thought") return;
            const raw =
              ev.data?.thought ??
              ev.data?.delta ??
              ev.data?.content;
            if (typeof raw === "string" && raw) {
              reasoningParts.push(raw);
            }
          });
          if (reasoningParts.length > 0) {
            p.setChatReasoningText(reasoningParts.join(""));
          } else if (data.mode === "chat") {
            // No thoughts AND explicitly chat mode — clear any
            // stale state from a previously opened session.
            p.setChatReasoningText("");
          }
        }
      }

      // -----------------------------------------------------------------
      // Hydrate the CURRENT turn's delegated child runs from the
      // persisted event log.
      //
      // This block runs REGARDLESS of `data.status` because:
      //   * A finished job has no live SSE to reflow the child events.
      //   * A running job's SSE `after_sequence` skips historical
      //     events, so it would only deliver the delta from this
      //     point forward — the child's early `thought` / `tool_call`
      //     events would never reach `activeChildRuns`.
      //
      // `hydrateChildRunsFromEvents` replays `data.events` through the
      // SAME `applyChildEvent` reducer the live path uses, so a
      // reloaded turn is indistinguishable from one that was watched
      // live — same lanes, same events, same activity strings.
      //
      // Guard: only invoke the setter when the hydrator found at least
      // one delegation. Overwriting `activeChildRuns` with `{}` for a
      // turn that never delegated would be a no-op at best and could
      // clobber state set by a concurrent live SSE event at worst.
      // -----------------------------------------------------------------
      if (p.setActiveChildRuns) {
        const hydratedChildRuns = hydrateChildRunsFromEvents(data.events);
        if (Object.keys(hydratedChildRuns).length > 0) {
          p.setActiveChildRuns(hydratedChildRuns);
        }
      }

      // Rebuild approval cards that are still waiting for an answer: every
      // approval_required event without a matching approval_resolved event.
      if (
        p.setPendingApprovals &&
        data.status === "running" &&
        Array.isArray(data.events)
      ) {
        const requested: Record<string, DelegationApprovalRequest> = {};
        const resolvedIds = new Set<string>();
        for (const ev of data.events) {
          const d = ev?.data || {};
          const approvalId =
            typeof d.approval_request_id === "string" ? d.approval_request_id : "";
          if (!approvalId) continue;
          if (ev.type === "approval_required") {
            requested[approvalId] = {
              approvalRequestId: approvalId,
              taskId: d.task_id || "",
              parentRunId: d.parent_run_id || "",
              targetAgentId: d.target_agent_id || "",
              instruction: d.instruction || "",
              status: "pending",
              timeoutSeconds: d.timeout_seconds || 300,
              createdAt: Date.now(),
            };
          } else if (ev.type === "approval_resolved") {
            resolvedIds.add(approvalId);
          }
        }
        for (const id of resolvedIds) delete requested[id];
        if (Object.keys(requested).length > 0) {
          p.setPendingApprovals(requested);
        }
      }

      p.fetchJobFiles(data.id || jobId);
      if (data.status === "running") {
        // [Phase F.3.b] Propagate the full (jobId, chatId, metadata)
        // tuple so registerRun can seed the centralized stores and
        // open the SSE stream with the correct resume point.
        //
        // `data` is the raw response from GET /api/run/jobs/{id}, whose
        // shape is documented in backend/omweb/routers/run_routes/jobs.py.
        // After Phase E.4 it includes chat_id, prompt, agent_id, and
        // is_actively_running — all of which are forwarded here.
        const resolvedJobId = data.id || jobId;
        const resolvedChatId =
          typeof data.chat_id === "string" && data.chat_id
            ? data.chat_id
            : undefined;
        const resolvedPrompt =
          typeof data.prompt === "string" ? data.prompt : undefined;
        const resolvedAgentId =
          typeof data.agent_id === "string" ? data.agent_id : undefined;

        p.connectStream(resolvedJobId, resolvedChatId, {
          prompt: resolvedPrompt,
          title: resolvedPrompt ? resolvedPrompt.slice(0, 40) : undefined,
          agentId: resolvedAgentId,
        });
      }
    } catch (e) {
      console.error("Failed to fetch job details", e);
    }
  }, []); // ← Stable identity: prevents the parent's effect from re-running.
}
