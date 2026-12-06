// frontend/src/features/automation/editor/types/graph.ts

/**
 * Workflow graph contract — mirrors the payload accepted by
 * `PUT /api/automation/v2/workflows/{automation_id}/graph` and
 * returned by the corresponding `GET`.
 *
 * This is the ONLY shape that crosses the wire. React Flow nodes
 * and edges are a local editor concern; use the adapters in
 * `editor/adapters/` to convert between the two.
 */

export interface NodePosition {
  x: number;
  y: number;
}

export interface GraphNode {
  /** Unique within the workflow. Referenced by `GraphEdge.source/target`. */
  id: string;
  /** Registry key, e.g. `core.condition`. Must exist in the node catalog. */
  type_id: string;
  /** Node definition version — allows multiple generations to coexist. */
  version: number;
  position: NodePosition;
  /** User-provided configuration matching the node's `input_schema`. */
  parameters: Record<string, unknown>;
  /**
   * Credential references (connection ids). Never store secrets here —
   * the backend resolves the actual value at execution time.
   */
  credential_refs: Record<string, string>;
  retry: Record<string, unknown> | null;
  timeout_seconds: number;
  disabled: boolean;
}

export interface GraphEdge {
  id: string;
  /** Source node id. */
  source: string;
  /**
   * The specific output port the edge comes from. Multiple outputs per
   * node (e.g. Condition: `true`/`false`) require this field — `source`
   * alone is not enough.
   */
  source_handle: string;
  /** Target node id. */
  target: string;
  /** The input port the edge connects to. */
  target_handle: string;
  /** Optional human-readable label shown on the edge. */
  label: string;
}

export interface GraphUIMetadata {
  viewport?: { x: number; y: number; zoom: number };
  /** Reserved for future UI state — not interpreted by the backend. */
  [key: string]: unknown;
}

export interface WorkflowGraph {
  /** Always `2` for graph-format workflows. */
  schema_version: number;
  nodes: GraphNode[];
  edges: GraphEdge[];
  ui: GraphUIMetadata;
}

/**
 * Full response from `GET /workflows/{id}/graph`. Extends the write
 * shape with version and provenance metadata.
 */
export interface WorkflowGraphResponse extends WorkflowGraph {
  id: string;
  definition_id: string;
  automation_id: string;
  /** Immutable version number assigned by the backend on save. */
  version: number;
  created_by: string;
  /** ISO 8601 timestamp. */
  created_at: string;
  /**
   * True when the stored graph was auto-converted from a legacy V1
   * workflow. The editor should show a "Migrate to V2" banner.
   */
  is_v1_migrated: boolean;
}
