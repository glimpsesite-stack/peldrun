// frontend/src/features/automation/editor/components/nodes/ActionNode.tsx

"use client";

/**
 * Generic action-style node — used by every integration that
 * produces a side-effect with dual success/error outputs:
 *
 *   http.request
 *   telegram.sendMessage
 *   email.send
 *   ai.task
 *
 * Handles
 * -------
 *   input   — data from upstream
 *   success — action completed (transport-level success)
 *   error   — action failed (connect to a recovery branch or End)
 *
 * Behaviour
 * ---------
 *   * Icon and label are chosen per `typeId` so the same component
 *     renders "HTTP Request", "Send Telegram Message", etc., without
 *     a dedicated component per integration.
 *   * A configuration summary is derived from `parameters` (method +
 *     URL for HTTP, chat_id for Telegram, recipient for Email, first
 *     words of the prompt for AI).
 *   * A small amber warning appears when the node needs a credential
 *     (`telegram.sendMessage`, `email.send`) but `credentialRefs` is
 *     empty. This is the single most common reason a workflow fails
 *     on execution — surfacing it at the node level prevents the
 *     user having to open the config panel to notice.
 */

import { Handle, Position, type NodeProps } from "@xyflow/react";

import {
  AlertTriangle,
  Cog,
  Globe,
  Mail,
  Send,
  Sparkles,
  type LucideIcon,
} from "lucide-react";

import { NodeShell } from "./NodeShell";

const TYPE_ICONS: Record<string, LucideIcon> = {
  "http.request": Globe,
  "telegram.sendMessage": Send,
  "email.send": Mail,
  "ai.task": Sparkles,
};

const TYPE_LABELS: Record<string, string> = {
  "http.request": "HTTP Request",
  "telegram.sendMessage": "Send Telegram Message",
  "email.send": "Send Email",
  "ai.task": "AI Task",
};

/**
 * Nodes whose execution requires a connection reference. If the
 * user saves without selecting one, the backend will reject the
 * graph at validation time (`missing_credentials`).
 */
const REQUIRES_CREDENTIAL = new Set([
  "telegram.sendMessage",
  "email.send",
]);

function truncate(value: unknown, maxLen: number): string | null {
  if (typeof value !== "string" || value.length === 0) return null;
  return value.length > maxLen ? `${value.slice(0, maxLen)}…` : value;
}

function buildSubtitle(
  typeId: string,
  parameters: Record<string, unknown>,
): string {
  switch (typeId) {
    case "http.request": {
      const method = String(parameters.method ?? "GET").toUpperCase();
      const url = truncate(parameters.url, 32);
      return url ? `${method} ${url}` : `${method} · URL not set`;
    }
    case "telegram.sendMessage": {
      const chat = parameters.chat_id;
      const chatStr = truncate(chat, 24);
      return chatStr ? `to ${chatStr}` : "No chat configured";
    }
    case "email.send": {
      const to = truncate(parameters.to, 28);
      return to ? `to ${to}` : "No recipient";
    }
    case "ai.task": {
      // `ai.task` stores its instructions under `user_prompt` and
      // `system_prompt` — not the generic `prompt` key used by other
      // nodes. Prefer `user_prompt` (the one that changes per run),
      // fall back to `system_prompt` if only that was set.
      const prompt =
        parameters.user_prompt ??
        parameters.prompt ??
        parameters.system_prompt ??
        parameters.instruction ??
        parameters.input;
      const promptStr = truncate(prompt, 40);
      return promptStr ? `"${promptStr}"` : "No prompt configured";
    }
    default:
      return "Runs an external action";
  }
}

export function ActionNode({ data, selected }: NodeProps) {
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

  const Icon = TYPE_ICONS[typeId] ?? Cog;
  const label = TYPE_LABELS[typeId] ?? (typeId || "Action");
  const subtitle = buildSubtitle(typeId, parameters);

  const needsCredential = REQUIRES_CREDENTIAL.has(typeId);
  const hasCredential = Object.keys(credentialRefs).length > 0;
  const showWarning = needsCredential && !hasCredential;

  return (
    <>
      <Handle type="target" position={Position.Left} id="input" />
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
        <div className="flex items-center justify-between px-3 pb-2 text-[10px] uppercase tracking-wide text-muted-foreground">
          <span>Success</span>
          <span>Error</span>
        </div>
      </NodeShell>
      <Handle
        type="source"
        position={Position.Right}
        id="success"
        style={{ top: "55%" }}
      />
      <Handle
        type="source"
        position={Position.Right}
        id="error"
        style={{ top: "80%" }}
      />
    </>
  );
}
