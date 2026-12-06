// frontend/src/features/automation/editor/components/nodes/DelayNode.tsx

"use client";

/**
 * Delay node — pauses the workflow for a configured number of
 * seconds before passing control downstream.
 *
 * Handles
 * -------
 *   input — data from upstream
 *   main  — the same data, after the wait
 *
 * Backend constraint
 * ------------------
 * `core.delay` currently caps the wait at 60 seconds per the
 * backend definition. Longer delays require a scheduled resume
 * (future phase). The node does not need to display this limit —
 * the config panel is the authoritative place to surface it.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import { Clock } from "lucide-react";

import { NodeShell } from "./NodeShell";

function formatDuration(parameters: Record<string, unknown>): string {
  const raw =
    parameters.delay_seconds ??
    parameters.seconds ??
    parameters.duration ??
    parameters.delay;

  if (raw === undefined || raw === null || raw === "") {
    return "Not configured";
  }
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0) {
    return "Invalid duration";
  }
  if (n < 60) return `${n}s`;
  const minutes = Math.round(n / 60);
  return `${minutes}m`;
}

export function DelayNode({ data, selected }: NodeProps) {
  const dataObj = data as {
    parameters?: Record<string, unknown>;
    disabled?: unknown;
  };
  const subtitle = formatDuration(dataObj.parameters ?? {});

  return (
    <>
      <Handle type="target" position={Position.Left} id="input" />
      <NodeShell
        icon={Clock}
        label="Delay"
        subtitle={`Waits ${subtitle}`}
        selected={selected}
        disabled={Boolean(dataObj.disabled)}
      />
      <Handle type="source" position={Position.Right} id="main" />
    </>
  );
}
