// frontend/src/features/automation/editor/components/nodes/EndNode.tsx

"use client";

/**
 * Terminal node — marks the end of a branch.
 *
 * Has a single input handle (`input`) and NO output handles. A
 * workflow must contain at least one reachable path from a trigger
 * to an end node, otherwise the backend rejects it with
 * `no_terminal_path`.
 *
 * End nodes never produce a value that downstream nodes can
 * reference, so their `output_schema` on the backend is empty.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import { Square } from "lucide-react";

import { NodeShell } from "./NodeShell";

export function EndNode({ data, selected }: NodeProps) {
  const label =
    typeof (data as { label?: unknown }).label === "string"
      ? (data as { label: string }).label
      : "End";

  return (
    <>
      <Handle type="target" position={Position.Left} id="input" />
      <NodeShell
        icon={Square}
        label={label}
        subtitle="Workflow terminates here"
        selected={selected}
      />
    </>
  );
}
