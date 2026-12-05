// frontend/src/components/chat/agents/HandoffBanner.tsx
"use client";

import React from "react";
import { ArrowRight, CheckCircle2, Loader2, XCircle } from "lucide-react";
import { AgentChip } from "./AgentChip";

/**
 * Lifecycle status for a delegation handoff. Mirrors
 * `ChildRunState["status"]` verbatim so callers can pass the raw
 * status without a cast. `"pending"` is treated the same as
 * `"running"` for icon purposes (the child is about to start) but
 * does NOT trigger the "returned" arrow reversal — only terminal
 * states indicate the result has come back.
 */
export type HandoffStatus =
  | "pending"
  | "running"
  | "completed"
  | "failed"
  | "cancelled";

interface HandoffBannerProps {
  /** Delegating agent (typically the coordinator). */
  fromAgentId?: string;
  /** Receiving specialist agent. */
  toAgentId?: string;
  /** The instruction the coordinator passed to the specialist. */
  instruction?: string;
  status: HandoffStatus;
}

function isReturned(status: HandoffStatus): boolean {
  return (
    status === "completed" || status === "failed" || status === "cancelled"
  );
}

/**
 * Visual banner describing a delegation edge: "Coordinator → Coder"
 * while running, "Coder → Coordinator" once the child returns.
 *
 * The direction reversal is intentional: during execution the user
 * cares about WHERE the work went; after it completes the user cares
 * that it came BACK. Showing the same arrow in both phases would hide
 * the most important signal — completion.
 *
 * The instruction line is only shown while `status === "running"`
 * (or pending) because once the child finishes, the instruction is
 * still available in the lane body and repeating it in the banner
 * would waste vertical space.
 */
export function HandoffBanner({
  fromAgentId,
  toAgentId,
  instruction,
  status,
}: HandoffBannerProps) {
  const returned = isReturned(status);
  const [from, to] = returned
    ? [toAgentId, fromAgentId]
    : [fromAgentId, toAgentId];

  return (
    <div className="flex flex-col gap-1 rounded-lg border border-border bg-muted/30 px-3 py-2 text-xs">
      <div className="flex items-center gap-2 flex-wrap">
        <AgentChip agentId={from} />
        <ArrowRight className="h-3.5 w-3.5 text-muted-foreground shrink-0" />
        <AgentChip
          agentId={to}
          pulse={status === "running" || status === "pending"}
        />
        <span className="ml-auto shrink-0">
          {(status === "running" || status === "pending") && (
            <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />
          )}
          {status === "completed" && (
            <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
          )}
          {(status === "failed" || status === "cancelled") && (
            <XCircle className="h-3.5 w-3.5 text-red-500" />
          )}
        </span>
      </div>
      {instruction && !returned && (
        <p className="line-clamp-2 text-muted-foreground">{instruction}</p>
      )}
    </div>
  );
}

export default HandoffBanner;
