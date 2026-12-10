// frontend/src/features/automation/editor/types/catalog.ts

/**
 * Node catalog types — mirrors the shape returned by
 * `GET /api/automation/v2/nodes`.
 *
 * The catalog is the single source of truth for what a node can do:
 * its ports, its configuration schema, and its UI hints. The
 * frontend MUST derive forms and connection rules from these
 * definitions instead of hard-coding per-node behaviour.
 *
 * Keep this file in sync with the backend `NodeDefinitionResponse`
 * Pydantic model. Never import React or UI code here.
 */

export type PortDirection = "input" | "output";

/**
 * Data types accepted at a port. `json` is the permissive fallback
 * used by generic nodes; specific integrations should declare a
 * narrower type to enable connection validation in the editor.
 */
export type DataType =
  | "json"
  | "string"
  | "number"
  | "boolean"
  | "object"
  | "array"
  | "file"
  | "null";

export interface PortDefinition {
  /** Stable identifier — must match a Handle id in the node component. */
  id: string;
  direction: PortDirection;
  data_type: DataType;
  /** If true, an incoming edge must exist before the node can execute. */
  required: boolean;
  /**
   * If true, the port may accept many edges. If false, the editor
   * prevents a second connection to the same port.
   */
  multiple: boolean;
  description: string;
}

/**
 * A single field in the node configuration panel. `type` drives the
 * widget that the editor renders. `name` matches a key in the node's
 * `parameters` object.
 */
export type UISchemaFieldType =
  | "text"
  | "textarea"
  | "number"
  | "boolean"
  | "select"
  | "multiselect"
  | "expression"
  | "json"
  | "credential_selector"
  | "file_selector"
  | "model_selector"
  | "array";

export interface UISchemaSelectOption {
  value: string;
  label: string;
}

export interface UISchemaField {
  name: string;
  type: UISchemaFieldType;
  label: string;
  required: boolean;
  placeholder?: string;
  description?: string;
  /** Only present for `select` and `multiselect` fields. */
  options?: UISchemaSelectOption[];
  /** Default value shown when a node is first dropped onto the canvas. */
  default?: unknown;
  /**
   * Optional grouping hint. Fields with `group: "advanced"` are
   * rendered inside a collapsed-by-default section at the bottom
   * of the form, keeping primary parameters above the fold.
   */
  group?: string;
  /**
   * Name of the input port that, when connected, overrides this
   * parameter at execution time. The config panel uses this to
   * render a "from port" badge so the user understands why the
   * parameter may be ignored during a run.
   */
  overridden_by_port?: string;
}

export interface UISchema {
  fields: UISchemaField[];
  /**
   * When `true`, the node is a **capability declaration** rather
   * than an execution step: it exposes a single `tools` output
   * that feeds an agent's `tools` input, and has no meaningful
   * input of its own.
   *
   * The backend still declares a placeholder `input` port (a
   * construction-time constraint in `NodeDefinition`), but the
   * canvas component hides it so the node renders as a pure
   * source — the user only sees the `tools` handle.
   */
  capability_provider?: boolean;
    /** Optional runtime tool id (e.g. `web_search`). */
  tool_id?: string;
}

/**
 * Full node definition as registered in the backend `NodeCatalog`.
 * One definition per `(type_id, version)` pair.
 */
export interface NodeDefinition {
  type_id: string;
  version: number;
  name: string;
  category: string;
  description: string;
  input_ports: PortDefinition[];
  output_ports: PortDefinition[];
  /** JSON Schema for the `parameters` object. */
  input_schema: Record<string, unknown>;
  /** JSON Schema for the `output` object produced by the executor. */
  output_schema: Record<string, unknown>;
  /** Rendering hints for the config panel. */
  ui_schema: UISchema;
  capabilities: string[];
  supports_retry: boolean;
  supports_timeout: boolean;
  requires_credentials: boolean;
  /** Optional custom icon identifier (e.g., 'telegram'). */
  icon_name?: string;
  /** Optional brand color (hex, rgb) for the icon. */
  brand_color?: string;
}

export interface NodeListResponse {
  nodes: NodeDefinition[];
  categories: string[];
  total: number;
}
