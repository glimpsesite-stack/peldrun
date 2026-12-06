// frontend/src/features/automation/editor/lib/upstream-variables.ts

/**
 * Computes the list of template variables available to a given node.
 *
 * Rules
 * -----
 *   1. Only UPSTREAM nodes qualify (BFS over reverse edges).
 *   2. The trigger node is always included (its output is
 *      `{{trigger.*}}`) because every node is downstream of it.
 *   3. Fields come from the BEST available output schema, in this
 *      order of preference:
 *        a) `node.parameters.output_schema` — the user-configured
 *           schema on the node itself (e.g. `ai.task`).
 *        b) `definition.output_schema` — the catalog-provided schema
 *           (e.g. `telegram.sendMessage` has a fixed reply shape).
 *        c) For trigger nodes, a **known field list** — the trigger
 *           output is a dynamic event payload, so the catalog
 *           cannot describe it statically. The list below mirrors
 *           what the backend actually produces for
 *           `message.received` events.
 *        d) A single `output` fallback for anything else — with a
 *           clear warning so the user knows the field names are
 *           not discoverable and must be typed manually.
 *
 * The output is grouped by source node, ready for the picker UI.
 */

import type { NodeDefinition } from "../types";
import type { Node, Edge } from "@xyflow/react";

export interface VariableField {
  /** Bare field name, e.g. `"reply"`. */
  name: string;
  /** Full template, e.g. `"{{ai_task_x.reply}}"`. */
  template: string;
  /** Description from the output schema, if any. */
  description?: string;
  /** JSON-schema type hint, e.g. `"string"`, `"number"`. */
  type?: string;
  /** Marks a field whose template may not resolve at runtime. */
  warning?: boolean;
}

export interface VariableGroup {
  /** Node id, e.g. `"ai_task_mxccblnf"`. */
  nodeId: string;
  /** Human label, e.g. `"AI Task"`. */
  label: string;
  /** Node type, e.g. `"ai.task"`. */
  typeId: string;
  /** For the trigger, prefix is `"trigger"` instead of the node id. */
  isTrigger: boolean;
  fields: VariableField[];
}

const TRIGGER_TYPE_ID = "core.trigger.start";

interface OutputSchemaProperty {
  type?: string;
  description?: string;
  title?: string;
}

interface OutputSchema {
  properties?: Record<string, OutputSchemaProperty>;
}

/**
 * Fields exposed by the trigger node's output.
 *
 * The backend does not advertise a static schema for the trigger
 * because its shape depends on the event source. In practice, every
 * inbound event (Telegram, email, webhook) goes through the same
 * normalization layer and produces these top-level fields. Keeping
 * the list here lets the picker offer real variables even though
 * the catalog has no schema for them.
 *
 * If the backend ever adds a proper `output_schema` for the trigger,
 * the schema path (a/b above) will win automatically — this list
 * becomes a fallback only.
 */
const TRIGGER_KNOWN_FIELDS: VariableField[] = [
  {
    name: "content",
    template: "{{trigger.content}}",
    description: "The message text (or body)",
    type: "string",
  },
  {
    name: "sender_external_id",
    template: "{{trigger.sender_external_id}}",
    description: "The sender's ID on the platform (use as chat_id)",
    type: "string",
  },
  {
    name: "sender_display_name",
    template: "{{trigger.sender_display_name}}",
    description: "Human-readable sender name",
    type: "string",
  },
  {
    name: "external_message_id",
    template: "{{trigger.external_message_id}}",
    description: "The platform's ID for this message",
    type: "string",
  },
  {
    name: "received_at",
    template: "{{trigger.received_at}}",
    description: "ISO 8601 timestamp of receipt",
    type: "string",
  },
  {
    name: "thread_key",
    template: "{{trigger.thread_key}}",
    description: "Thread identifier (usually the sender's ID)",
    type: "string",
  },
  {
    name: "reply_to_external_id",
    template: "{{trigger.reply_to_external_id}}",
    description: "ID of the message being replied to (may be null)",
    type: "string",
  },
  {
    name: "attachments",
    template: "{{trigger.attachments}}",
    description: "List of attached files",
    type: "array",
  },
  {
    name: "raw_payload",
    template: "{{trigger.raw_payload}}",
    description: "Full provider payload — advanced use",
    type: "object",
  },
];

/**
 * Extracts variable groups reachable from `nodeId`.
 */
export function computeUpstreamVariables(
  nodeId: string,
  nodes: Node[],
  edges: Edge[],
  definitionsByTypeId: Map<string, NodeDefinition>,
): VariableGroup[] {
  const currentNode = nodes.find((n) => n.id === nodeId);
  if (!currentNode) return [];

  const upstreamIds = collectUpstreamIds(nodeId, edges);
  const groups: VariableGroup[] = [];

  // Trigger first — always available, always scoped as `trigger`.
  const triggerNode = nodes.find(
    (n) => (n.type ?? "") === TRIGGER_TYPE_ID,
  );
  if (triggerNode) {
    const def = definitionsByTypeId.get(TRIGGER_TYPE_ID);
    groups.push(buildGroup(triggerNode, def, "trigger"));
  }

  // Then other reachable nodes, ordered by BFS order.
  for (const id of upstreamIds) {
    if (id === triggerNode?.id) continue;
    const node = nodes.find((n) => n.id === id);
    if (!node) continue;
    const typeId = node.type ?? "";
    if (!typeId) continue;
    const def = definitionsByTypeId.get(typeId);
    groups.push(buildGroup(node, def, node.id));
  }

  return groups;
}

/**
 * BFS upstream traversal. Returns node ids reachable by following
 * edges backwards from `startId`, excluding `startId` itself.
 */
function collectUpstreamIds(startId: string, edges: Edge[]): string[] {
  const incoming = new Map<string, string[]>();
  for (const edge of edges) {
    const list = incoming.get(edge.target) ?? [];
    list.push(edge.source);
    incoming.set(edge.target, list);
  }

  const visited = new Set<string>();
  const queue: string[] = [startId];

  while (queue.length > 0) {
    const current = queue.shift()!;
    const sources = incoming.get(current) ?? [];
    for (const source of sources) {
      if (visited.has(source)) continue;
      visited.add(source);
      queue.push(source);
    }
  }

  visited.delete(startId);
  return Array.from(visited);
}

/**
 * Reads the best-available output schema for a node, in preference
 * order: user-configured on the node → catalog-provided → undefined.
 */
function resolveOutputSchema(
  node: Node,
  definition: NodeDefinition | undefined,
): OutputSchema | undefined {
  // (a) Node-level override (e.g. `ai.task` lets the user declare
  // the shape they want the model to produce).
  const nodeParams = (node.data as { parameters?: Record<string, unknown> })
    ?.parameters;
  const nodeSchema = nodeParams?.output_schema;
  if (
    nodeSchema &&
    typeof nodeSchema === "object" &&
    !Array.isArray(nodeSchema)
  ) {
    const props = (nodeSchema as OutputSchema).properties;
    if (props && Object.keys(props).length > 0) {
      return nodeSchema as OutputSchema;
    }
  }

  // (b) Catalog-provided schema.
  if (definition?.output_schema) {
    const props = (definition.output_schema as OutputSchema).properties;
    if (props && Object.keys(props).length > 0) {
      return definition.output_schema as OutputSchema;
    }
  }

  return undefined;
}

function buildGroup(
  node: Node,
  definition: NodeDefinition | undefined,
  prefix: string,
): VariableGroup {
  const label =
    (node.data as { label?: string })?.label ??
    definition?.name ??
    node.type ??
    prefix;

  const schema = resolveOutputSchema(node, definition);
  const fields: VariableField[] = [];

  if (schema?.properties) {
    for (const [name, meta] of Object.entries(schema.properties)) {
      fields.push({
        name,
        template: `{{${prefix}.${name}}}`,
        description: meta.description ?? meta.title,
        type: meta.type,
      });
    }
  }

  // (c) Trigger-specific known fields. Only kicks in when neither
  // the node nor the catalog provide a schema — which is the current
  // situation for `core.trigger.start`.
  if (fields.length === 0 && prefix === "trigger") {
    fields.push(...TRIGGER_KNOWN_FIELDS);
  }

  // (d) Last-resort fallback. Still useful (a `{{node.output}}` at
  // least references a real object at runtime), but flagged so the
  // user knows the specific field names are unknown.
  if (fields.length === 0) {
    fields.push({
      name: "output",
      template: `{{${prefix}.output}}`,
      description: definition
        ? "Catalog does not document this node's output fields — the template may not resolve at runtime."
        : "Unknown node type — field names are not available.",
      warning: true,
    });
  }

  return {
    nodeId: node.id,
    label,
    typeId: node.type ?? "",
    isTrigger: prefix === "trigger",
    fields,
  };
}

/**
 * Inserts `insert` at the current cursor position inside `container`.
 */
export function insertAtCursor(
  container: HTMLInputElement | HTMLTextAreaElement,
  insert: string,
  currentValue: string,
): string {
  const start = container.selectionStart ?? currentValue.length;
  const end = container.selectionEnd ?? currentValue.length;
  return (
    currentValue.slice(0, start) + insert + currentValue.slice(end)
  );
}
