// frontend/src/components/chat/agents/ChildRunLane.tsx
"use client";

import React, { useState } from "react";
import { ChevronDown, ChevronRight, RotateCcw, Square } from "lucide-react";
import type { ChildEvent, ChildRunState } from "@/lib/types";
import { HandoffBanner } from "./HandoffBanner";
import { useDelegationConfig } from "@/lib/delegation/use-delegation-config";
import type { ModelRef } from "@/lib/delegation/types";

/** Render a single child event as one row inside the lane. */
function EventRow({ event }: { event: ChildEvent }) {
  switch (event.kind) {
    case "step":
      return (
        <div className="pt-1 text-[10px] uppercase tracking-wide text-muted-foreground">
          {event.text}
        </div>
      );
    case "thought":
      return (
        <p className="whitespace-pre-wrap italic text-muted-foreground">
          {event.text}
        </p>
      );
    case "chunk":
      return (
        <p className="whitespace-pre-wrap text-foreground">{event.text}</p>
      );
    case "error":
      return <p className="text-red-500">{event.text}</p>;
    case "tool": {
      // Only show the tool row when it has interesting state; a bare
      // "running" tool with no args and no output is visually
      // indistinguishable from a spinner with no context. We still
      // render it so the tool name is visible while it executes.
      const output = event.output || event.liveOutput || "";
      const truncated =
        output.length > 2000 ? output.slice(-2000) + "\n…" : output;
      return (
        <details className="rounded border border-border bg-card/60 px-2 py-1">
          <summary className="cursor-pointer select-none text-[11px]">
            <span className="font-mono text-foreground">
              {event.toolName || "tool"}
            </span>
            <span className="ml-2 text-muted-foreground">
              {event.status || "running"}
            </span>
          </summary>
          {truncated && (
            <pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap text-[11px] font-mono text-muted-foreground">
              {truncated}
            </pre>
          )}
        </details>
      );
    }
    default:
      return null;
  }
}

interface ChildRunLaneProps {
  /** Full child-run record from the parent's `childRuns` map. */
  child: ChildRunState;
  /** The delegating agent's id (the parent of this child run). */
  parentAgentId?: string;
  /** Invoked when the user clicks "Stop" on a running child. */
  onCancel?: (childRunId: string) => void | Promise<void>;
  /** Invoked when the user clicks a deliverable path. */
  onSelectFile?: (path: string) => void;
  /**
   * Optional callback: invoked with a ready-to-send message that asks
   * the team lead to re-run this child with a different model. When
   * omitted (or when no candidates are available in the delegation
   * policy), the "Re-run with…" button is hidden.
   */
  onRerunWithModel?: (message: string) => void;
}

/**
 * Live timeline for a single delegated child run.
 *
 * ## Auto-expand behavior
 *
 * The lane opens automatically while the child is `running` and
 * collapses when the child finishes, so the user sees the activity in
 * the moment it matters. Once the user manually toggles the chevron,
 * their choice wins for the rest of that child's lifetime — this is
 * why `userOpen` is tri-state (`boolean | null`): `null` means
 * "follow the status", any other value is an explicit user intent.
 *
 * ## Model badge + cost + fallback switches
 *
 * The lane header carries three pieces of attribution once a child
 * has run:
 *   * a badge showing the current `provider · model` (updates when a
 *     fallback fires),
 *   * a cost chip once `CHILD_RUN_COMPLETED` reports a non-zero
 *     cost,
 *   * one "switched to X" chip per fallback, with the failure reason
 *     in the tooltip.
 *
 * ## Re-run with another model
 *
 * On a terminal child, a "Re-run with another model…" button appears
 * below the deliverables. It shows the model candidates pulled from
 * the CURRENT delegation policy (per-specialist `model` + `tiers` +
 * `fallbacks` + the shared `default`), which is exactly the set the
 * backend will accept for a `model_override`. Selecting one builds a
 * message and hands it to `onRerunWithModel` — the container calls
 * the same `onSend` function the composer uses, so the message goes
 * through the standard pipeline: the lead re-reads it and re-invokes
 * `delegate_task` with the requested `model_override`.
 */
export function ChildRunLane({
  child,
  parentAgentId,
  onCancel,
  onSelectFile,
  onRerunWithModel,
}: ChildRunLaneProps) {
  const isRunning = child.status === "running";
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const open = userOpen ?? isRunning;
  const events = child.events ?? [];

  // Per-specialist model candidates, pulled from the current delegation
  // policy. The backend's `candidates()` gate only accepts a
  // `model_override` that already appears here, so this list is
  // authoritative for what the user can actually ask for.
  const { config } = useDelegationConfig();
  const policy = config.agents[child.targetAgentId] ?? config.default ?? {};

  const candidates: Array<{ ref: ModelRef; label: string }> = [];
  const seenRefs = new Set<string>();
  const pushCandidate = (ref: ModelRef | undefined, prefix = "") => {
    if (!ref) return;
    const key = `${ref.provider_id}::${ref.model_id}`;
    if (seenRefs.has(key)) return;
    seenRefs.add(key);
    candidates.push({
      ref,
      label: `${prefix}${ref.provider_id} / ${ref.model_id}`,
    });
  };
  pushCandidate(policy.model);
  if (policy.tiers) {
    pushCandidate(policy.tiers.economy, "economy: ");
    pushCandidate(policy.tiers.balanced, "balanced: ");
    pushCandidate(policy.tiers.premium, "premium: ");
  }
  (policy.fallbacks ?? []).forEach((fb, i) =>
    pushCandidate(fb, `fallback ${i + 1}: `),
  );

  const canRerun =
    !!onRerunWithModel && !isRunning && candidates.length > 0;

  const [rerunOpen, setRerunOpen] = useState(false);

  const handleRerun = (ref: ModelRef) => {
    setRerunOpen(false);
    if (!onRerunWithModel) return;
    const message =
      `Re-run your previous delegation to "${child.targetAgentId}" ` +
      `with the same instruction, using model_override ` +
      `{"provider_id":"${ref.provider_id}","model_id":"${ref.model_id}"}.`;
    onRerunWithModel(message);
  };

  return (
    <div className="space-y-2 rounded-md bg-card border border-border p-2">
      <HandoffBanner
        fromAgentId={parentAgentId}
        toAgentId={child.targetAgentId}
        instruction={child.instruction}
        status={child.status}
      />
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <button
          type="button"
          onClick={() => setUserOpen(!open)}
          className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground"
        >
          {open ? (
            <ChevronDown className="h-3.5 w-3.5" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5" />
          )}
          <span>{events.length} event{events.length === 1 ? "" : "s"}</span>
        </button>
        {/* Model badge — shows which provider/model is actually
            running this child. Absent when the child inherited the
            parent's model AND the coordinator omitted the name (legacy
            session). */}
        {child.model && (
          <span
            className="rounded bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
            title={
              child.provider
                ? `Running on ${child.provider}`
                : "Running on the resolved model"
            }
          >
            {child.provider ? `${child.provider} · ` : ""}
            {child.model}
          </span>
        )}
        {/* Cost chip — shown only after CHILD_RUN_COMPLETED reports a
            non-zero cost. Zero costs on local models are suppressed so
            the lane does not clutter with "$0.0000" chips. */}
        {typeof child.costNanoUsd === "number" && child.costNanoUsd > 0 && (
          <span
            className="font-mono text-[10px] text-muted-foreground"
            title={`${child.tokensUsed ?? 0} tokens`}
          >
            ${(child.costNanoUsd / 1e9).toFixed(4)}
          </span>
        )}
        {/* Model-switch notes. One chip per fallback; the tooltip
            carries the provider error excerpt that triggered it. */}
        {(child.modelSwitches ?? []).map((s, i) => (
          <span
            key={i}
            className="rounded bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-600 dark:text-amber-400"
            title={s.reason || "Provider-side failure triggered a fallback"}
          >
            switched to {s.to}
          </span>
        ))}
        {isRunning && onCancel && (
          <button
            type="button"
            onClick={() => {
              void onCancel(child.childRunId);
            }}
            className="ml-auto inline-flex items-center gap-1 text-red-500 hover:underline"
            title="Cancel this subtask only"
          >
            <Square className="h-3 w-3" />
            Stop
          </button>
        )}
      </div>
      {open && (
        <div className="space-y-1 text-xs">
          {events.length === 0 ? (
            <p className="text-muted-foreground italic">Waiting for first event…</p>
          ) : (
            events.map((e) => <EventRow key={e.id} event={e} />)
          )}
        </div>
      )}
      {child.deliverables && child.deliverables.length > 0 && (
        <div className="flex flex-wrap gap-1.5">
          {child.deliverables.map((path) => (
            <button
              key={path}
              type="button"
              onClick={() => onSelectFile?.(path)}
              className="rounded bg-muted px-2 py-0.5 font-mono text-[11px] hover:bg-muted/70"
            >
              {path}
            </button>
          ))}
        </div>
      )}
      {/* Re-run with another model — only for terminal children with at
          least one candidate in the operator's policy. */}
      {canRerun && (
        <div className="relative border-t border-border/50 pt-1">
          <button
            type="button"
            onClick={() => setRerunOpen((v) => !v)}
            aria-haspopup="menu"
            aria-expanded={rerunOpen}
            className="inline-flex items-center gap-1 text-[11px] text-primary hover:underline"
          >
            <RotateCcw size={11} />
            Re-run with another model…
          </button>
          {rerunOpen && (
            <div className="absolute bottom-full left-0 z-40 mb-1 w-64 rounded border border-border bg-card p-1 shadow-lg">
              <p className="px-2 py-1 text-[10px] uppercase tracking-wide text-muted-foreground">
                Re-delegate to {child.targetAgentId}
              </p>
              {candidates.map((c) => (
                <button
                  key={`${c.ref.provider_id}::${c.ref.model_id}`}
                  type="button"
                  onClick={() => handleRerun(c.ref)}
                  className="block w-full truncate rounded px-2 py-1 text-left text-[11px] hover:bg-muted"
                  title={c.label}
                >
                  {c.label}
                </button>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export default ChildRunLane;
