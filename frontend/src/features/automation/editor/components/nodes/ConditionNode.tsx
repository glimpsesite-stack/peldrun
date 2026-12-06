// frontend/src/features/automation/editor/components/nodes/ConditionNode.tsx

"use client";

/**
 * Condition node — evaluates a field/operator/value triplet and
 * activates exactly one of two outputs (`true` or `false`).
 *
 * The two source handles are visually stacked on the right side.
 * Their ids MUST match the backend `output_ports` ids (`true`,
 * `false`) — otherwise edges will be rejected by validation with
 * `invalid_port`. Do not rename these without changing the backend
 * definition too.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import { GitBranch } from "lucide-react";

import { NodeShell } from "./NodeShell";

function buildSubtitle(parameters: Record<string, unknown>): string {
  const field = typeof parameters.field === "string" ? parameters.field : "";
  const operator =
    typeof parameters.operator === "string" ? parameters.operator : "";
  const value = parameters.value;

  if (!field || !operator) return "Not configured";

  const valuePart =
    value === undefined || value === null
      ? ""
      : ` ${typeof value === "string" ? `"${value}"` : String(value)}`;

  return `${field} ${operator}${valuePart}`;
}

export function ConditionNode({ data, selected }: NodeProps) {
  const params =
    (data as { parameters?: Record<string, unknown> }).parameters ?? {};
  const subtitle = buildSubtitle(params);

  return (
    <>
      <Handle type="target" position={Position.Left} id="input" />
      <NodeShell
        icon={GitBranch}
        label="Condition"
        subtitle={subtitle}
        selected={selected}
      >
        <div className="flex items-center justify-between px-3 pb-2 text-[10px] uppercase tracking-wide text-muted-foreground">
          <span>True</span>
          <span>False</span>
        </div>
      </NodeShell>
      <Handle
        type="source"
        position={Position.Right}
        id="true"
        style={{ top: "55%" }}
      />
      <Handle
        type="source"
        position={Position.Right}
        id="false"
        style={{ top: "80%" }}
      />
    </>
  );
}
