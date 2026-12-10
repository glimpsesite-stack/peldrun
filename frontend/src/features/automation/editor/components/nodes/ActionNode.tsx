// frontend/src/features/automation/editor/components/nodes/ActionNode.tsx

"use client";

/**
 * Generic node component for every non-specialised type in the
 * catalog. It derives its entire appearance from the backend
 * `NodeDefinition`:
 *
 *   * **Label**    — `definition.name` (e.g. "Run Agent").
 *   * **Subtitle** — a type-specific summary (HTTP method + URL,
 *                    Telegram chat id, AI prompt preview, tool
 *                    count, …) with `definition.description` as a
 *                    fallback for types without a dedicated case.
 *   * **Inputs**   — one row per `definition.input_ports`. Each row
 *                    renders a `<Handle type="target">` flush with
 *                    the left border, followed by the port id.
 *   * **Outputs**  — one row per `definition.output_ports` with the
 *                    port id on the right and a
 *                    `<Handle type="source">` flush with the right
 *                    border.
 *
 * Why the row-based layout
 * ------------------------
 * The previous version distributed handles with `top: 20%`,
 * `top: 40%`, … on the outer node box. On a node whose body is only
 * ~90px tall, four handles crowded the top edge while the
 * "success"/"error" legend sat at the bottom — no handle aligned
 * with its label. Worse, a user connecting an edge had no way to
 * tell `tools` from `mcp`, so connections silently attached to the
 * wrong port and the executor rejected the graph.
 *
 * Rendering each handle *inside* a dedicated flex row (with the
 * port label as a sibling) makes the handle's vertical position
 * exactly track its label. `left: -13px` / `right: -13px` cancels
 * the row's horizontal padding so the handle still sits on the
 * node's outer border — which is what React Flow uses to draw the
 * connection line.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import { AlertTriangle } from "lucide-react";

import { useNodeCatalog } from "../../hooks/use-node-catalog";
import { getNodeIcon } from "../../registry/node-icons";
import { NodeShell } from "./NodeShell";

/**
 * Legacy labels used only while the catalog has not yet loaded.
 * Once `definition` is available its `name` takes precedence.
 */
const LEGACY_LABELS: Record<string, string> = {
  "http.request": "HTTP Request",
  "telegram.sendMessage": "Send Telegram Message",
  "email.send": "Send Email",
  "ai.task": "AI Task",
};

/**
 * Nodes whose execution requires a connection reference. If the
 * user saves without selecting one, the backend rejects the graph
 * at validation time with `missing_credentials`.
 */
const REQUIRES_CREDENTIAL = new Set([
  "telegram.sendMessage",
  "email.send",
]);

interface FallbackPort {
  id: string;
  description?: string;
}

const DEFAULT_INPUT_PORTS: FallbackPort[] = [{ id: "input" }];
const DEFAULT_OUTPUT_PORTS: FallbackPort[] = [
  { id: "success" },
  { id: "error" },
];

function truncate(value: unknown, maxLen: number): string | null {
  if (typeof value !== "string" || value.length === 0) return null;
  return value.length > maxLen ? `${value.slice(0, maxLen)}…` : value;
}

function countList(value: unknown): number {
  return Array.isArray(value) ? value.length : 0;
}

function buildSubtitle(
  typeId: string,
  parameters: Record<string, unknown>,
  fallbackDescription: string | undefined,
): string {
  switch (typeId) {
    case "http.request": {
      const method = String(parameters.method ?? "GET").toUpperCase();
      const url = truncate(parameters.url, 32);
      return url ? `${method} ${url}` : `${method} · URL not set`;
    }
    case "telegram.sendMessage": {
      const chatStr = truncate(parameters.chat_id, 24);
      return chatStr ? `to ${chatStr}` : "No chat configured";
    }
    case "email.send": {
      const to = truncate(parameters.to, 28);
      return to ? `to ${to}` : "No recipient";
    }
    case "ai.task": {
      const prompt =
        parameters.user_prompt ??
        parameters.prompt ??
        parameters.system_prompt ??
        parameters.instruction ??
        parameters.input;
      const promptStr = truncate(prompt, 40);
      return promptStr ? `"${promptStr}"` : "No prompt configured";
    }
    case "agent.run": {
      const promptStr = truncate(parameters.prompt, 40);
      if (promptStr) return `"${promptStr}"`;
      if (fallbackDescription) {
        return truncate(fallbackDescription, 55) ?? "No prompt configured";
      }
      return "No prompt configured";
    }
    case "web.search": {
      const queryStr = truncate(parameters.query, 40);
      return queryStr ? `"${queryStr}"` : "No query configured";
    }
    case "tools.provider": {
      const count = countList(parameters.tool_ids);
      return count > 0
        ? `${count} tool${count === 1 ? "" : "s"} selected`
        : "No tools selected";
    }
    case "skills.provider": {
      const count = countList(parameters.skill_ids);
      return count > 0
        ? `${count} skill${count === 1 ? "" : "s"} selected`
        : "No skills selected";
    }
    case "mcp.provider": {
      const count = countList(parameters.server_ids);
      return count > 0
        ? `${count} server${count === 1 ? "" : "s"} selected`
        : "No servers selected";
    }
    default:
      if (fallbackDescription) {
        return truncate(fallbackDescription, 60) ?? "Action";
      }
      return "Action";
  }
}

export function ActionNode({ data, selected }: NodeProps) {
  const { getNode } = useNodeCatalog();
  const dataObj = data as {
    typeId?: unknown;
    parameters?: Record<string, unknown>;
    credentialRefs?: Record<string, string>;
    disabled?: unknown;
  };

  const typeId =
    typeof dataObj.typeId === "string" ? dataObj.typeId : "";
  const parameters = dataObj.parameters ?? {};
  const credentialRefs = dataObj.credentialRefs ?? {};

  const definition = typeId ? getNode(typeId) : null;

  const Icon = getNodeIcon(
    typeId,
    definition?.icon_name,
    definition?.brand_color,
  );
  const label =
    definition?.name ?? LEGACY_LABELS[typeId] ?? (typeId || "Action");
  const subtitle = buildSubtitle(
    typeId,
    parameters,
    definition?.description,
  );

  // Capability providers (web.search, knowledge.search,
  // notebook.*, tasks.list, memory.read) expose a single `tools`
  // output and no meaningful input. The backend still declares
  // a placeholder `input` port to satisfy a construction-time
  // invariant; we drop it here so the node renders as a pure
  // source.
  const isCapabilityProvider =
    definition?.ui_schema?.capability_provider === true;

  const inputPorts: FallbackPort[] = isCapabilityProvider
    ? []
    : definition
      ? (definition.input_ports ?? [])
      : DEFAULT_INPUT_PORTS;
  const outputPorts: FallbackPort[] = definition
    ? (definition.output_ports ?? [])
    : DEFAULT_OUTPUT_PORTS;

  const needsCredential = REQUIRES_CREDENTIAL.has(typeId);
  const hasCredential = Object.keys(credentialRefs).length > 0;
  const showWarning = needsCredential && !hasCredential;

  return (
    <>
      <NodeShell
        icon={Icon}
        label={label}
        subtitle={subtitle}
        selected={selected}
        disabled={Boolean(dataObj.disabled)}
      >
        {showWarning && (
          <div className="mx-3 mb-2 flex items-start gap-1.5 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-700 dark:text-amber-300">
            <AlertTriangle size={10} className="mt-0.5 shrink-0" />
            <span>No connection selected</span>
          </div>
        )}

        {/* Port section — every handle sits inside its own row so
            that it is vertically locked to its label. The negative
            offsets cancel the row padding (px-3 = 12px) and push the
            handle one pixel further to reach the border ring. */}
        {(inputPorts.length > 0 || outputPorts.length > 0) && (
        <div className="flex justify-between gap-3 px-3 pb-2 pt-1 border-t border-border/60">
          {/* Inputs — skip the whole column when the node has no
              input ports (e.g. capability declarations). */}
          {inputPorts.length > 0 && (
          <div className="flex flex-col gap-1.5 flex-1 min-w-0">
            {inputPorts.map((port) => (
              <div
                key={`in-${port.id}`}
                className="relative flex items-center h-5"
              >
                <Handle
                  type="target"
                  position={Position.Left}
                  id={port.id}
                  style={{
                    left: "-13px",
                    top: "50%",
                    transform: "translateY(-50%)",
                    zIndex: 10,
                  }}
                  title={port.description || port.id}
                />
                <span
                  className="text-[10px] uppercase tracking-wide text-muted-foreground truncate"
                  title={port.description || port.id}
                >
                  {port.id}
                </span>
              </div>
            ))}
          </div>
          )}

          {/* Outputs */}
          <div className="flex flex-col gap-1.5 flex-1 min-w-0 items-end">
            {outputPorts.map((port) => (
              <div
                key={`out-${port.id}`}
                className="relative flex items-center justify-end h-5 w-full"
              >
                <span
                  className="text-[10px] uppercase tracking-wide text-muted-foreground truncate"
                  title={port.description || port.id}
                >
                  {port.id}
                </span>
                <Handle
                  type="source"
                  position={Position.Right}
                  id={port.id}
                  style={{
                    right: "-13px",
                    top: "50%",
                    transform: "translateY(-50%)",
                    zIndex: 10,
                  }}
                  title={port.description || port.id}
                />
              </div>
            ))}
          </div>
        </div>
        )}
      </NodeShell>
    </>
  );
}
