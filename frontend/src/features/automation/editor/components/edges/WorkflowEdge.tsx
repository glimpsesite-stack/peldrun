// frontend/src/features/automation/editor/components/edges/WorkflowEdge.tsx

"use client";

/**
 * Custom edge renderer for the workflow canvas.
 *
 * Responsibilities
 * ----------------
 *   1. Paint the edge in a colour that reflects its execution status:
 *      - activated      → emerald, thick, dashed
 *      - not_activated  → grey, dashed, dimmed
 *      - pending        → slate (default)
 *   2. Render the source handle label (e.g. "true", "false", "success",
 *      "error") as a small pill over the edge midpoint so users can
 *      tell which branch an edge carries without hovering.
 *
 * Reads edge status directly from the execution store — the store's
 * `edgeStatus` field is a stable object reference so subscribing
 * here does not trigger React 19's "getSnapshot should be cached"
 * warning. Per-edge status is looked up by id.
 *
 * The edge is intentionally non-interactive for now (no inline
 * toolbar). Deleting an edge is done via the standard React Flow
 * selection + Backspace path already wired in the canvas.
 */

import {
  BaseEdge,
  EdgeLabelRenderer,
  getBezierPath,
  type EdgeProps,
} from "@xyflow/react";

import { useExecutionStore } from "../../store/execution-store";

/**
 * Handles whose label we do NOT render as a pill — these are the
 * generic "there's only one path through here" handles. Showing
 * "main" or "input" on every edge would add visual noise without
 * adding information.
 */
const SILENT_HANDLES = new Set(["main", "input"]);

export function WorkflowEdge(props: EdgeProps) {
  const {
    id,
    sourceX,
    sourceY,
    targetX,
    targetY,
    sourcePosition,
    targetPosition,
    sourceHandleId,
    label,
    markerEnd,
    selected,
  } = props;

  const edgeStatus = useExecutionStore((s) => s.edgeStatus);
  const status = edgeStatus[id] ?? "pending";

  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const stroke =
    status === "activated"
      ? "#10b981"
      : status === "not_activated"
        ? "#9ca3af"
        : selected
          ? "#3b82f6"
          : "#94a3b8";

  const strokeWidth =
    status === "activated" ? 2.5 : selected ? 2 : 1.5;
  const strokeDasharray =
    status === "activated" ? "6 3" : status === "not_activated" ? "3 3" : undefined;
  const opacity = status === "not_activated" ? 0.5 : 1;

  const handleLabel =
    sourceHandleId && !SILENT_HANDLES.has(sourceHandleId)
      ? sourceHandleId
      : null;
  const userLabel = typeof label === "string" ? label : null;
  const displayLabel = handleLabel ?? userLabel;

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={markerEnd}
        style={{
          stroke,
          strokeWidth,
          strokeDasharray,
          opacity,
        }}
      />
      {displayLabel && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`,
              pointerEvents: "none",
            }}
            className="px-1.5 py-0.5 rounded bg-background border border-border text-[9px] font-mono text-muted-foreground shadow-sm"
          >
            {displayLabel}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}
