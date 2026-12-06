// frontend/src/features/automation/editor/components/nodes/TransformNode.tsx

"use client";

/**
 * Transform node — maps/reshapes upstream data into a new object.
 *
 * Handles
 * -------
 *   input — data from upstream
 *   main  — the transformed result (single output)
 *
 * Unlike action-style nodes, transform never fails at the transport
 * layer — it either produces a valid object or a validation error
 * before execution. Therefore there is no error output handle; any
 * malformed configuration is caught by graph validation.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import { Wand2 } from "lucide-react";

import { NodeShell } from "./NodeShell";

export function TransformNode({ data, selected }: NodeProps) {
  const dataObj = data as {
    parameters?: Record<string, unknown>;
    disabled?: unknown;
  };

  const params = dataObj.parameters ?? {};
  const mapping = params.mapping ?? params.mappings ?? params.fields;

  let subtitle = "Maps upstream data";
  if (mapping && typeof mapping === "object") {
    const keyCount = Array.isArray(mapping)
      ? mapping.length
      : Object.keys(mapping).length;
    if (keyCount > 0) {
      subtitle = `${keyCount} field${keyCount === 1 ? "" : "s"} mapped`;
    }
  }

  return (
    <>
      <Handle type="target" position={Position.Left} id="input" />
      <NodeShell
        icon={Wand2}
        label="Transform"
        subtitle={subtitle}
        selected={selected}
        disabled={Boolean(dataObj.disabled)}
      />
      <Handle type="source" position={Position.Right} id="main" />
    </>
  );
}
