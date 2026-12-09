// frontend/src/features/automation/editor/registry/node-ui-registry.ts

/**
 * Maps every registered `type_id` to its React Flow component.
 *
 * CRITICAL: this object MUST be declared at module scope — never
 * inside a React component. React Flow's `nodeTypes` prop is compared
 * by reference on every render; a fresh object each render would
 * cause it to unmount and remount every node, destroying performance
 * and losing local UI state (focus, cursor position in text inputs,
 * animation states). This is documented by React Flow itself:
 * https://reactflow.dev/learn/troubleshooting#002-node-types
 *
 * Fallback behaviour
 * ------------------
 * Any `type_id` not present here falls back to `ActionNode`. That
 * lets the backend ship a new node type without a frontend release —
 * the user sees a generic "Action" box with the correct handles
 * until a dedicated visual component is added.
 *
 * When adding a new node UI, register it in the relevant block below
 * so that adding new types is one-line.
 */

import type { NodeTypes } from "@xyflow/react";

import { ActionNode } from "../components/nodes/ActionNode";
import { ConditionNode } from "../components/nodes/ConditionNode";
import { DelayNode } from "../components/nodes/DelayNode";
import { EndNode } from "../components/nodes/EndNode";
import { TransformNode } from "../components/nodes/TransformNode";
import { TriggerNode } from "../components/nodes/TriggerNode";

/**
 * Component chosen for any `type_id` not explicitly mapped. Kept as
 * a named export so tests and diagnostics can reference it.
 */
export const fallbackNodeComponent = ActionNode;

/**
 * Module-scope map passed verbatim to `<ReactFlow nodeTypes={...} />`.
 * Do not wrap this in `useMemo` — that would still allocate a new
 * reference per render, defeating the purpose.
 */
export const nodeTypes: NodeTypes = {
  // ── Fallback ──────────────────────────────────────────────────────
  // React Flow looks for the literal key "default" when a node's
  // `type` is not present in this map. Without it, React Flow falls
  // back to its built-in blank node, which renders as an empty box
  // with handles — exactly the "blank node" symptom. `ActionNode`
  // already reads `data.typeId` and renders the correct icon /
  // label, so using it here gives every unregistered type a
  // meaningful appearance until a dedicated component is added.
  default: ActionNode,

  // ── Trigger ───────────────────────────────────────────────────────
  "core.trigger.start": TriggerNode,

  // ── Core ──────────────────────────────────────────────────────────
  "core.condition": ConditionNode,
  "core.transform": TransformNode,
  "core.delay": DelayNode,
  "core.end": EndNode,

  // ── Integration / Communication / AI ──────────────────────────────
  // These share a single component that renders per-`typeId` icons
  // and configuration summaries. Adding a new integration with the
  // same success/error shape requires only a catalog entry on the
  // backend — no frontend code change.
  "http.request": ActionNode,
  "telegram.sendMessage": ActionNode,
  "email.send": ActionNode,
  "ai.task": ActionNode,

  // ── AI (runtime agent) ────────────────────────────────────────────
  "agent.run": ActionNode,

  // ── Tools ─────────────────────────────────────────────────────────
  // `web.search` is the tool consumer; the three `.provider` nodes
  // are producers of id lists (tools / skills / MCP servers). All
  // of them render through the generic ActionNode, which draws
  // the correct number of input/output handles from the catalog
  // definition at render time.
  "web.search": ActionNode,
  "tools.provider": ActionNode,
  "skills.provider": ActionNode,
  "mcp.provider": ActionNode,
};

/**
 * Resolves the component for a `type_id`, applying the fallback when
 * the type is unknown. Used by tests and by any diagnostic UI that
 * needs the same resolution logic as React Flow.
 */
export function resolveNodeComponent(typeId: string | undefined) {
  if (!typeId) return fallbackNodeComponent;
  return nodeTypes[typeId] ?? fallbackNodeComponent;
}
