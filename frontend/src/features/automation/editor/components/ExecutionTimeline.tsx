// frontend/src/features/automation/editor/components/ExecutionTimeline.tsx

"use client";

/**
 * Vertical list of every node in the workflow, decorated with the
 * current execution status. Clicking a row selects it — the debug
 * panel on the right then shows the node's input/output/error.
 *
 * Nodes without an entry in `nodeStates` are rendered as `pending`.
 * That covers nodes that have not yet been reached (e.g. skipped
 * branches, nodes downstream of a failure) as well as nodes the
 * backend did not report on.
 */

import {
  AlertCircle,
  CheckCircle2,
  Circle,
  Loader2,
  MinusCircle,
  XCircle,
} from "lucide-react";

import { useEditorStore } from "../store/editor-store";
import { useExecutionStore } from "../store/execution-store";
import type { NodeStatus } from "../types";

interface StatusMeta {
  icon: typeof CheckCircle2;
  iconClass: string;
  label: string;
}

const STATUS_META: Record<NodeStatus, StatusMeta> = {
  pending: {
    icon: Circle,
    iconClass: "text-muted-foreground/60",
    label: "Pending",
  },
  ready: { icon: Circle, iconClass: "text-blue-500", label: "Ready" },
  running: {
    icon: Loader2,
    iconClass: "text-blue-500 animate-spin",
    label: "Running",
  },
  succeeded: {
    icon: CheckCircle2,
    iconClass: "text-emerald-500",
    label: "Succeeded",
  },
  failed: { icon: XCircle, iconClass: "text-destructive", label: "Failed" },
  skipped: {
    icon: MinusCircle,
    iconClass: "text-muted-foreground",
    label: "Skipped",
  },
};

export function ExecutionTimeline() {
  const nodes = useEditorStore((s) => s.nodes);
  const nodeStates = useExecutionStore((s) => s.nodeStates);
  const selectedNodeId = useExecutionStore((s) => s.selectedNodeId);
  const selectNode = useExecutionStore((s) => s.selectNode);

  if (nodes.length === 0) {
    return (
      <div className="h-full flex items-center justify-center text-xs text-muted-foreground">
        No nodes to display.
      </div>
    );
  }

  // Sort so nodes with a result appear first, then pending — makes
  // it easy to spot the point of failure without scrolling.
  const ordered = [...nodes].sort((a, b) => {
    const aRank = rankFor(nodeStates[a.id]?.status);
    const bRank = rankFor(nodeStates[b.id]?.status);
    return aRank - bRank;
  });

  return (
    <div className="h-full flex flex-col">
      <div className="shrink-0 text-[10px] uppercase tracking-wide font-semibold text-muted-foreground px-3 py-1.5 border-b border-border">
        Nodes · {nodes.length}
      </div>
      <ul className="flex-1 overflow-y-auto py-1">
        {ordered.map((node) => {
          const state = nodeStates[node.id];
          const status: NodeStatus = state?.status ?? "pending";
          const meta = STATUS_META[status];
          const Icon = meta.icon;
          const label =
            (node.data as { label?: string })?.label ??
            node.type ??
            node.id;
          const isSelected = selectedNodeId === node.id;

          return (
            <li key={node.id}>
              <button
                type="button"
                onClick={() => selectNode(node.id)}
                title={`${label} (${meta.label})`}
                className={`w-full flex items-start gap-2 px-3 py-1.5 text-left text-xs hover:bg-muted/50 transition-colors ${
                  isSelected ? "bg-muted" : ""
                }`}
              >
                <Icon
                  size={13}
                  className={`shrink-0 mt-0.5 ${meta.iconClass}`}
                />
                <div className="flex-1 min-w-0">
                  <div className="font-medium text-foreground truncate">
                    {label}
                  </div>
                  <div className="text-[10px] text-muted-foreground font-mono truncate">
                    {node.id}
                  </div>
                </div>
                {state && state.attempt > 0 && (
                  <span className="text-[10px] text-muted-foreground shrink-0 tabular-nums">
                    #{state.attempt}
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/**
 * Lower rank = higher in the list. Succeeded/failed nodes float to
 * the top; pending nodes sink to the bottom.
 */
function rankFor(status: NodeStatus | undefined): number {
  switch (status) {
    case "failed":
      return 0;
    case "succeeded":
      return 1;
    case "running":
      return 2;
    case "ready":
      return 3;
    case "skipped":
      return 4;
    case "pending":
    case undefined:
      return 5;
    default:
      return 6;
  }
}
