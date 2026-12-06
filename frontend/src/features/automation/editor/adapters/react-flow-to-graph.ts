// frontend/src/features/automation/editor/adapters/react-flow-to-graph.ts

/**
 * Inverse of `graph-to-react-flow.ts`. Every field the backend
 * persists must survive this transform — the pair is a contract
 * with the server, not just an internal helper.
 *
 * Fields the editor may leave undefined are normalized here:
 *   * `source_handle` / `target_handle` fall back to `"main"` / `"input"`.
 *   * `label` falls back to `""`.
 *   * `parameters` / `credential_refs` default to `{}`.
 *
 * Anything React Flow adds on its own (selected, dragging, measured,
 * style, className) is intentionally dropped — it is editor-only
 * state and has no place in the persisted graph.
 */

import type { Edge, Node } from "@xyflow/react";

import type { GraphEdge, GraphNode, WorkflowGraph } from "../types";

interface RFNodeDataShape extends Record<string, unknown> {
  typeId?: string;
  version?: number;
  parameters?: Record<string, unknown>;
  credentialRefs?: Record<string, string>;
  retry?: Record<string, unknown> | null;
  timeoutSeconds?: number;
  disabled?: boolean;
}

function rfNodeToGraph(node: Node): GraphNode {
  const data = (node.data ?? {}) as RFNodeDataShape;

  // Prefer the data payload (source of truth set by the editor).
  // Fall back to `node.type` — this preserves compatibility with
  // nodes created via `onDrop` before `data.typeId` is populated.
  const typeId = data.typeId ?? node.type ?? "core.unknown";

  return {
    id: node.id,
    type_id: typeId,
    version: typeof data.version === "number" ? data.version : 1,
    position: {
      x: node.position.x,
      y: node.position.y,
    },
    parameters: data.parameters ?? {},
    credential_refs: data.credentialRefs ?? {},
    retry: data.retry ?? null,
    timeout_seconds:
      typeof data.timeoutSeconds === "number" ? data.timeoutSeconds : 0,
    disabled: data.disabled ?? false,
  };
}

function rfEdgeToGraph(edge: Edge): GraphEdge {
  return {
    id: edge.id,
    source: edge.source,
    source_handle: edge.sourceHandle ?? "main",
    target: edge.target,
    target_handle: edge.targetHandle ?? "input",
    label: typeof edge.label === "string" ? edge.label : "",
  };
}

/**
 * Build the wire-format `WorkflowGraph` from React Flow state plus
 * any UI metadata (viewport) the caller wants to persist.
 */
export function reactFlowToGraph(
  nodes: Node[],
  edges: Edge[],
  ui: WorkflowGraph["ui"] = {},
): WorkflowGraph {
  return {
    schema_version: 2,
    nodes: nodes.map(rfNodeToGraph),
    edges: edges.map(rfEdgeToGraph),
    ui,
  };
}
