// frontend/src/components/chat/agents/ActiveAgentsStrip.tsx
"use client";

import React from "react";
import type { ChildRunState } from "@/lib/types";
import { AgentChip } from "./AgentChip";

interface ActiveAgentsStripProps {
  /** Child runs of the current turn. Only `status === "running"` are shown. */
  childRuns: Record<string, ChildRunState>;
  /** The parent (delegating) agent, rendered as the "from" side of the strip. */
  parentAgentId?: string;
  /** Extra classes forwarded to the outer container. */
  className?: string;
}

/**
 * One-line summary of who is currently working.
 *
 * Rendered ABOVE the child lanes and only when at least one child is
 * running. Two design decisions worth documenting:
 *
 *   1. The strip disappears entirely when nothing is running — showing
 *      "no agents active" during an idle turn would be visual noise
 *      with zero information content.
 *
 *   2. Parallel delegations render as a comma-separated list of chips
 *      rather than a stacked column. The strip is a heartbeat, not a
 *      dashboard — the detailed activity lives in `ChildRunLane`. The
 *      strip's job is to answer one question: "is anything happening
 *      right now?".
 */
export function ActiveAgentsStrip({
  childRuns,
  parentAgentId,
  className,
}: ActiveAgentsStripProps) {
  const running = Object.values(childRuns).filter(
    (c) => c.status === "running",
  );
  if (running.length === 0) return null;

  return (
    <div
      className={
        "flex flex-wrap items-center gap-2 text-xs text-muted-foreground" +
        (className ? " " + className : "")
      }
    >
      <AgentChip agentId={parentAgentId} />
      <span className="text-[11px]">delegated to</span>
      {running.map((c) => (
        <span
          key={c.childRunId}
          className="inline-flex items-center gap-1.5 min-w-0"
        >
          <AgentChip agentId={c.targetAgentId} pulse />
          {c.activity && (
            <span className="truncate text-[11px] italic text-muted-foreground">
              {c.activity}
            </span>
          )}
        </span>
      ))}
    </div>
  );
}

export default ActiveAgentsStrip;
