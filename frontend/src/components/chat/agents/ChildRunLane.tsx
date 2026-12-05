// frontend/src/components/chat/agents/ChildRunLane.tsx
"use client";

import React, { useState } from "react";
import { ChevronDown, ChevronRight, Square } from "lucide-react";
import type { ChildEvent, ChildRunState } from "@/lib/types";
import { HandoffBanner } from "./HandoffBanner";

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
 * ## Why events instead of `steps`
 *
 * `ChildRunState.steps` (the coarse `StepGroup[]` array) is kept for
 * historical sessions that were persisted before the fine-grained
 * event stream existed. Live child runs populate `events` (via
 * `applyChildEvent`) — a compact, ordered log that renders the model's
 * reasoning, tool invocations, and streamed output in arrival order
 * without paying for the parent reducer's `StepGroup` machinery.
 */
export function ChildRunLane({
  child,
  parentAgentId,
  onCancel,
  onSelectFile,
}: ChildRunLaneProps) {
  const isRunning = child.status === "running";
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const open = userOpen ?? isRunning;
  const events = child.events ?? [];

  return (
    <div className="space-y-2 rounded-md bg-card border border-border p-2">
      <HandoffBanner
        fromAgentId={parentAgentId}
        toAgentId={child.targetAgentId}
        instruction={child.instruction}
        status={child.status}
      />
      <div className="flex items-center gap-2 text-xs">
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
    </div>
  );
}

export default ChildRunLane;
