// frontend/src/components/chat/SubtaskTree.tsx
"use client";

import React from "react";
import { GitFork } from "lucide-react";
import type { ChildRunState } from "@/lib/types";
import { ActiveAgentsStrip } from "./agents/ActiveAgentsStrip";
import { ChildRunLane } from "./agents/ChildRunLane";

interface SubtaskTreeProps {
  /** Child runs of the current turn. Rendered sorted by `startedAt`. */
  childRuns: Record<string, ChildRunState>;
  /**
   * The delegating agent's id. Forwarded to every `ChildRunLane` so
   * each handoff banner can render "Coordinator → Coder" rather than
   * "Unknown → Coder". Optional for backward compatibility with
   * external consumers — `SubtaskTree` falls back to `"peldrun"`
   * (the built-in coordinator identity) inside `AgentChip` when
   * missing.
   */
  parentAgentId?: string;
  /** Invoked when the user clicks "Stop" on a running child. */
  onCancelSubtask?: (childRunId: string) => Promise<void>;
  /** Invoked when the user clicks a deliverable path. */
  onSelectFile?: (filePath: string) => void;
  /**
   * Optional callback: invoked with a ready-to-send message that asks
   * the team lead to re-run a completed child on a different model.
   * Wired by the container to the same `onSend` function the composer
   * uses, so the message flows through the standard pipeline. When
   * omitted, the "Re-run with…" button is hidden in every lane.
   */
  onRerunWithModel?: (message: string) => void;
}

/**
 * The multi-agent observability tree for the ACTIVE turn.
 *
 * ## Layout
 *
 *   ┌─ ActiveAgentsStrip (only when something is running)
 *   └─ N × ChildRunLane  (each: HandoffBanner + collapsible events)
 *
 * When two or more children are running SIMULTANEOUSLY, lanes render
 * as a two-column grid on ≥md screens; otherwise they stack. This
 * makes parallel delegation visually distinct from sequential
 * delegation without requiring extra chrome.
 *
 * ## Why the file was rewritten
 *
 * The historical implementation rendered a coarse per-child summary
 * (status badge, duration, deliverables) from `ChildRunState.steps`.
 * That model lost everything the child produced in real time — the
 * live stream was discarded by the historical reducer. The new
 * `ChildRunLane` renders the fine-grained `ChildRunState.events`
 * array (populated by `applyChildEvent`), so the user sees the
 * specialist's thoughts and tool calls AS THEY HAPPEN rather than
 * only at completion.
 */
export function SubtaskTree({
  childRuns,
  parentAgentId,
  onCancelSubtask,
  onSelectFile,
  onRerunWithModel,
}: SubtaskTreeProps) {
  const runsList = Object.values(childRuns || {});
  if (runsList.length === 0) {
    return null;
  }

  const sorted = [...runsList].sort((a, b) => a.startedAt - b.startedAt);
  const runningCount = sorted.filter((c) => c.status === "running").length;
  const parallel = runningCount > 1;

  return (
    <section className="rounded-sm border border-orange-50 bg-custom backdrop-blur-sm overflow-hidden my-3 shadow-sm">
      <div className="px-3.5 py-2.5 bg-muted/40 border-b border-border flex items-center justify-between">
        <div className="flex items-center gap-2 text-xs font-semibold text-foreground">
          <GitFork size={14} className="text-primary" />
          <span>Delegated Specialist Subtasks ({sorted.length})</span>
        </div>
        {parallel && (
          <span className="text-[10px] font-mono text-muted-foreground">
            {runningCount} running in parallel
          </span>
        )}
      </div>

      <div className="p-3 space-y-2">
        <ActiveAgentsStrip
          childRuns={childRuns}
          parentAgentId={parentAgentId}
        />
        <div className={parallel ? "grid gap-2 md:grid-cols-2" : "space-y-2"}>
          {sorted.map((child) => (
            <ChildRunLane
              key={child.childRunId}
              child={child}
              parentAgentId={parentAgentId}
              onCancel={onCancelSubtask}
              onSelectFile={onSelectFile}
              onRerunWithModel={onRerunWithModel}
            />
          ))}
        </div>
      </div>
    </section>
  );
}

export default SubtaskTree;
