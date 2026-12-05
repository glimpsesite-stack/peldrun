// frontend/src/components/chat/agents/AgentChip.tsx
"use client";

import React from "react";
import { getAgentIdentity } from "@/lib/agent-identity";

interface AgentChipProps {
  /** Raw agent id (built-in or custom). Falls back to the coordinator. */
  agentId?: string;
  /**
   * When true, the icon animates with a subtle pulse — used while
   * the agent is actively working so a strip of running agents is
   * visually distinguishable from idle ones.
   */
  pulse?: boolean;
  /** Extra classes appended to the outer span. */
  className?: string;
}

/**
 * Compact pill showing an agent's icon and label.
 *
 * The color is always derived from `getAgentIdentity` so a given
 * agent renders identically everywhere it appears (handoff banner,
 * active-agents strip, child lane header). Rendering the tint as
 * `color + "1f"` (12.5% alpha) instead of a solid fill keeps the
 * chip legible against both light and dark backgrounds without a
 * theme-dependent second color.
 */
export function AgentChip({ agentId, pulse = false, className }: AgentChipProps) {
  const identity = getAgentIdentity(agentId);
  const Icon = identity.icon;
  return (
    <span
      className={
        "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap" +
        (className ? " " + className : "")
      }
      style={{ backgroundColor: `${identity.color}1f`, color: identity.color }}
      title={identity.label}
    >
      <Icon className={`h-3.5 w-3.5 shrink-0 ${pulse ? "animate-pulse" : ""}`} />
      <span className="truncate">{identity.label}</span>
    </span>
  );
}

export default AgentChip;
