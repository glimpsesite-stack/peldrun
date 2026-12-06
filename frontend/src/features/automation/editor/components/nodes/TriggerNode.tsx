// frontend/src/features/automation/editor/components/nodes/TriggerNode.tsx

"use client";

/**
 * Entry node for a workflow graph.
 *
 * Trigger nodes have exactly one output (`main`) and NO input —
 * React Flow therefore renders a source Handle only. The backend
 * validation requires at least one trigger node (`missing_trigger`
 * finding otherwise).
 *
 * NOTE: The current backend catalog does not yet register
 * `core.trigger.start`. Once it does, this component is ready to
 * render it without changes. Until then, dropping a trigger into a
 * graph will fail validation on save — that is a backend gap, not
 * a frontend one.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import { Play } from "lucide-react";

import { NodeShell } from "./NodeShell";

export function TriggerNode({ data, selected }: NodeProps) {
  const label =
    typeof (data as { label?: unknown }).label === "string"
      ? ((data as { label: string }).label)
      : "Start";

  return (
    <>
      <NodeShell
        icon={Play}
        label={label}
        subtitle="Workflow entry point"
        selected={selected}
      />
      <Handle type="source" position={Position.Right} id="main" />
    </>
  );
}
