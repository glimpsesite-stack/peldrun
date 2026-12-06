// frontend/src/features/automation/editor/adapters/graph-to-react-flow.ts

/**
 * Converts the wire-format `WorkflowGraph` into React Flow nodes
 * and edges. The inverse transform lives in
 * `react-flow-to-graph.ts` — the pair must remain a lossless
 * roundtrip for every field the backend persists.
 *
 * Node type mapping
 * -----------------
 * React Flow uses the node's `type` field to look up a component
 * in `nodeTypes`. We use the backend `type_id` verbatim
 * (`"core.condition"`, `"telegram.sendMessage"`, …) so that the
 * UI registry can key on the same string the catalog returns.
 */

import type { Edge, Node } from "@xyflow/react";

import type {
  GraphEdge,
  GraphNode,
  WorkflowGraph,
  WorkflowGraphResponse,
} from "../types";

/**
 * Data payload stored on every React Flow node. The graph adapter
 * does not interpret these fields — it just guarantees they survive
 * the roundtrip and are available to the node component and the
 * config panel.
 */
export interface WorkflowNodeData extends Record<string, unknown> {
  typeId: string;
  version: number;
  parameters: Record<string, unknown>;
  credentialRefs: Record<string, string>;
  retry: Record<string, unknown> | null;
  timeoutSeconds: number;
  disabled: boolean;
  /** Display label from the catalog, filled in by the editor. */
  label?: string;
}

export type WorkflowRFNode = Node<WorkflowNodeData>;
export type WorkflowRFEdge = Edge;

export interface ReactFlowGraph {
  nodes: WorkflowRFNode[];
  edges: WorkflowRFEdge[];
}

function graphNodeToRF(node: GraphNode): WorkflowRFNode {
  return {
    id: node.id,
    type: node.type_id,
    position: { x: node.position.x, y: node.position.y },
    data: {
      typeId: node.type_id,
      version: node.version,
      parameters: node.parameters ?? {},
      credentialRefs: node.credential_refs ?? {},
      retry: node.retry ?? null,
      timeoutSeconds: node.timeout_seconds ?? 0,
      disabled: node.disabled ?? false,
    },
  };
}

function graphEdgeToRF(edge: GraphEdge): WorkflowRFEdge {
  return {
    id: edge.id,
    source: edge.source,
    sourceHandle: edge.source_handle,
    target: edge.target,
    targetHandle: edge.target_handle,
    label: edge.label || undefined,
    // Route every edge through our custom component so that handle
    // labels ("true" / "false" / "success" / "error") are visible
    // and edges reflect execution status during a run. The component
    // is registered in `registry/edge-types.ts` under this key.
    type: "workflow",
  };
}

/**
 * Build React Flow nodes/edges from a `WorkflowGraph` (or a
 * `WorkflowGraphResponse` — they share the same shape for the
 * fields we care about).
 */
export function graphToReactFlow(
  graph: Pick<WorkflowGraph | WorkflowGraphResponse, "nodes" | "edges">,
): ReactFlowGraph {
  return {
    nodes: graph.nodes.map(graphNodeToRF),
    edges: graph.edges.map(graphEdgeToRF),
  };
}
