// frontend/src/features/automation/editor/components/NodeConfigPanel.tsx

"use client";

/**
 * Right-hand configuration panel.
 *
 * Renders a schema-driven form for the currently selected node.
 * Field types (text, number, boolean, select, expression, json,
 * credentials, …) map to small widget components defined in this
 * file — splitting them into individual files would add indirection
 * without value at this granularity.
 *
 * The panel is remounted with `key={selectedNodeId}` so that any
 * local state (JSON textarea buffers, expression validation caches)
 * resets cleanly when the selection changes.
 */

import {
  AlertCircle,
  Info,
  Sliders,
} from "lucide-react";

import { useMemo, useState } from "react";

import { useEffect, useRef } from "react";
import { useNodeCatalog } from "../hooks/use-node-catalog";
import { validateExpression } from "../lib/expression-parser";
import { resolveFormFields } from "../lib/node-form-schema";
import { useEditorStore } from "../store/editor-store";
import type {
  NodeDefinition,
  UISchemaField,
  UISchemaSelectOption,
} from "../types";
import { useConnectedTargetPorts } from "../hooks/use-connected-ports";
import { CollapsibleSection } from "./forms/CollapsibleSection";
import { CredentialSection } from "./forms/CredentialSection";
import { ModelSelectorField } from "./forms/ModelSelectorField";
import { TemplatedInput } from "./forms/TemplatedInput";
import {
  ToolsSelectorWidget,
  type ArraySource,
} from "./forms/ToolsSelectorWidget";

export function NodeConfigPanel() {
  const selectedNodeId = useEditorStore((s) => s.selectedNodeId);
  const nodes = useEditorStore((s) => s.nodes);
  const { getNode } = useNodeCatalog();

  const selectedNode = useMemo(
    () => nodes.find((n) => n.id === selectedNodeId) ?? null,
    [nodes, selectedNodeId],
  );

  if (!selectedNode) {
    return (
      <div className="h-full flex flex-col">
        <div className="font-semibold text-foreground text-sm mb-2 flex items-center gap-1.5">
          <Sliders size={13} />
          Configuration
        </div>
        <div className="flex-1 flex items-center justify-center text-xs text-muted-foreground text-center px-4">
          Select a node on the canvas to configure it.
        </div>
      </div>
    );
  }

  const typeId =
    (selectedNode.data as { typeId?: string }).typeId ??
    selectedNode.type ??
    "";
  const definition = getNode(typeId);

  if (!definition) {
    return (
      <div className="h-full flex flex-col">
        <div className="font-semibold text-foreground text-sm mb-2 flex items-center gap-1.5">
          <Sliders size={13} />
          Configuration
        </div>
        <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-3 text-xs text-amber-700 dark:text-amber-300">
          <div className="flex items-start gap-1.5">
            <AlertCircle size={12} className="mt-0.5 shrink-0" />
            <div>
              Unknown node type{" "}
              <span className="font-mono font-semibold">{typeId || "?"}</span>
              . The backend catalog has no definition for it — the node
              cannot be configured or executed.
            </div>
          </div>
        </div>
      </div>
    );
  }

  return <NodeForm key={selectedNodeId} nodeId={selectedNodeId!} definition={definition} />;
}

// ---------------------------------------------------------------------------
// Form body
// ---------------------------------------------------------------------------

interface NodeFormProps {
  nodeId: string;
  definition: NodeDefinition;
}

function NodeForm({ nodeId, definition }: NodeFormProps) {
  const node = useEditorStore(
    (s) => s.nodes.find((n) => n.id === nodeId) ?? null,
  );
  const updateNodeParameter = useEditorStore((s) => s.updateNodeParameter);
  const updateNodeData = useEditorStore((s) => s.updateNodeData);

  const fields = useMemo(() => resolveFormFields(definition), [definition]);
  const connectedPorts = useConnectedTargetPorts(nodeId);

  const { primaryFields, advancedFields } = useMemo(() => {
    const primary: typeof fields = [];
    const advanced: typeof fields = [];
    for (const f of fields) {
      if (f.group === "advanced") advanced.push(f);
      else primary.push(f);
    }
    return { primaryFields: primary, advancedFields: advanced };
  }, [fields]);

  const parameters =
    (node?.data as { parameters?: Record<string, unknown> })?.parameters ?? {};
  const credentialRefs =
    (node?.data as { credentialRefs?: Record<string, string> })
      ?.credentialRefs ?? {};

  return (
    <div className="h-full flex flex-col min-h-0">
      {/* Auto-populates `allowed_tools` / `skills` / `mcp_servers`
          from nodes wired into the corresponding ports. This makes
          the visual connection meaningful: what the user connects
          is what the agent can call at run time. */}
      <ConnectedNodesSync
        nodeId={nodeId}
        updateNodeParameter={(key, value) =>
          updateNodeParameter(nodeId, key, value)
        }
      />
      <div className="shrink-0 mb-3">
        <div className="font-semibold text-foreground text-sm flex items-center gap-1.5">
          <Sliders size={13} />
          {definition.name}
        </div>
        <div className="text-[10px] text-muted-foreground font-mono mt-0.5">
          {definition.type_id} · v{definition.version}
        </div>
        {definition.description && (
          <div className="text-[11px] text-muted-foreground mt-1 leading-tight">
            {definition.description}
          </div>
        )}
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto -mr-1 pr-1 space-y-3">
        {/* Credential slots render before parameters — selecting a
            connection is the highest-priority prerequisite for the
            integrations that need one, so it must not be buried
            below generic form fields. */}
        {node && (
          <CredentialSection
            node={{
              id: node.id,
              type_id: definition.type_id,
              version: definition.version,
              position: {
                x: node.position.x,
                y: node.position.y,
              },
              parameters,
              credential_refs: credentialRefs,
              retry: null,
              timeout_seconds: 0,
              disabled: false,
            }}
            onChange={(slot, connectionId) =>
              updateNodeData(nodeId, {
                credentialRefs: {
                  ...credentialRefs,
                  [slot]: connectionId,
                },
              })
            }
          />
        )}

        {fields.length === 0 ? (
          <div className="flex items-start gap-1.5 text-[11px] text-muted-foreground">
            <Info size={11} className="mt-0.5 shrink-0" />
            This node has no configurable parameters.
          </div>
        ) : (
          <>
            {primaryFields.map((field) => (
              <FieldRow
                key={field.name}
                field={field}
                nodeId={nodeId}
                value={parameters[field.name]}
                credentialValue={credentialRefs[field.name]}
                isOverriddenByPort={Boolean(
                  field.overridden_by_port &&
                    connectedPorts.has(field.overridden_by_port),
                )}
                onParameterChange={(v) =>
                  updateNodeParameter(nodeId, field.name, v)
                }
                onCredentialChange={(v) =>
                  updateNodeData(nodeId, {
                    credentialRefs: {
                      ...credentialRefs,
                      [field.name]: v,
                    },
                  })
                }
              />
            ))}
            {advancedFields.length > 0 && (
              <CollapsibleSection
                title="Advanced"
                count={advancedFields.length}
              >
                {advancedFields.map((field) => (
                  <FieldRow
                    key={field.name}
                    field={field}
                    nodeId={nodeId}
                    value={parameters[field.name]}
                    credentialValue={credentialRefs[field.name]}
                    isOverriddenByPort={Boolean(
                      field.overridden_by_port &&
                        connectedPorts.has(field.overridden_by_port),
                    )}
                    onParameterChange={(v) =>
                      updateNodeParameter(nodeId, field.name, v)
                    }
                    onCredentialChange={(v) =>
                      updateNodeData(nodeId, {
                        credentialRefs: {
                          ...credentialRefs,
                          [field.name]: v,
                        },
                      })
                    }
                  />
                ))}
              </CollapsibleSection>
            )}
          </>
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Connected-nodes auto-sync
// ---------------------------------------------------------------------------

/**
 * Bridges the visual graph connections to the underlying parameters.
 *
 * When the user connects a tool node (e.g. `web.search`) to the
 * `tools` port of an `agent.run` node, this component reads the
 * source node's runtime tool id and appends it to
 * `parameters.allowed_tools`. The same applies for `skills` and
 * `mcp_servers`.
 *
 * Design constraints:
 *   * **Add-only.** Removing a connection does NOT remove the tool
 *     id from the parameter — the user can remove it explicitly via
 *     the picker. This prevents a race where a manually-added tool
 *     that happens to match a disconnected node's id would be
 *     silently removed.
 *   * **Effect deps are `[edges, nodes]`.** Parameter edits do not
 *     re-trigger the effect, so the user can freely empty the list
 *     without the sync re-adding everything on the next keystroke.
 *     If the user disconnects and reconnects the edge, the effect
 *     fires again and re-adds — which matches the intent (granting
 *     access is explicit).
 *   * **Provider-aware.** `tools.provider` / `skills.provider` /
 *     `mcp.provider` expose a list under `tool_ids` / `skill_ids` /
 *     `server_ids`; regular tool nodes (like `web.search`) use their
 *     `ui_schema.tool_id` (or a `type_id → snake_case` fallback).
 *   * **Restricted to `agent.run`.** No other node in the catalog
 *     declares `allowed_tools` / `skills` / `mcp_servers`, so
 *     running the sync elsewhere would pollute unused parameters.
 */
function ConnectedNodesSync({
  nodeId,
  updateNodeParameter,
}: {
  nodeId: string;
  updateNodeParameter: (key: string, value: unknown) => void;
}) {
  const edges = useEditorStore((s) => s.edges);
  const nodes = useEditorStore((s) => s.nodes);
  const currentNode = useEditorStore(
    (s) => s.nodes.find((n) => n.id === nodeId) ?? null,
  );
  const { getNode } = useNodeCatalog();

  // Read parameters from the live node reference inside the effect
  // body — not from a captured closure — so the effect sees the
  // latest value without needing `parameters` in its dependency
  // array (which would fire on every keystroke and re-run the sync
  // needlessly).
  const parametersRef = useRef<Record<string, unknown>>({});
  parametersRef.current =
    (currentNode?.data as { parameters?: Record<string, unknown> })
      ?.parameters ?? {};

  useEffect(() => {
    if (!currentNode) return;

    const typeId =
      ((currentNode.data as { typeId?: string }).typeId ??
        currentNode.type) ||
      "";
    if (typeId !== "agent.run") return;

    const incomingEdges = edges.filter((e) => e.target === nodeId);
    if (incomingEdges.length === 0) return;

    // Port → parameter name mapping. Kept in one place so adding a
    // fourth "grant" port later is a single-line edit.
    const portToParam: Record<string, string> = {
      tools: "allowed_tools",
      skills: "skills",
      mcp: "mcp_servers",
    };

    for (const [port, paramName] of Object.entries(portToParam)) {
      const portEdges = incomingEdges.filter(
        (e) => e.targetHandle === port,
      );
      if (portEdges.length === 0) continue;

      const connectedIds = new Set<string>();

      for (const edge of portEdges) {
        const source = nodes.find((n) => n.id === edge.source);
        if (!source) continue;

        const srcTypeId =
          ((source.data as { typeId?: string }).typeId ??
            source.type) ||
          "";
        if (!srcTypeId) continue;

        // Provider nodes: read their configured ID lists.
        if (srcTypeId === "tools.provider" && port === "tools") {
          const ids = (source.data as {
            parameters?: { tool_ids?: unknown };
          }).parameters?.tool_ids;
          if (Array.isArray(ids)) {
            for (const id of ids) {
              if (typeof id === "string" && id.length > 0) {
                connectedIds.add(id);
              }
            }
          }
          continue;
        }
        if (srcTypeId === "skills.provider" && port === "skills") {
          const ids = (source.data as {
            parameters?: { skill_ids?: unknown };
          }).parameters?.skill_ids;
          if (Array.isArray(ids)) {
            for (const id of ids) {
              if (typeof id === "string" && id.length > 0) {
                connectedIds.add(id);
              }
            }
          }
          continue;
        }
        if (srcTypeId === "mcp.provider" && port === "mcp") {
          const ids = (source.data as {
            parameters?: { server_ids?: unknown };
          }).parameters?.server_ids;
          if (Array.isArray(ids)) {
            for (const id of ids) {
              if (typeof id === "string" && id.length > 0) {
                connectedIds.add(id);
              }
            }
          }
          continue;
        }

        // Regular tool / skill / mcp nodes: use the explicit
        // `tool_id` from `ui_schema` when present, else derive it
        // from `type_id` by converting dots to underscores
        // (`web.search` → `web_search`). The derivation matches the
        // `tool_registry` id convention used by the backend.
        const def = getNode(srcTypeId);
        const uiSchema = def?.ui_schema as
          | { tool_id?: unknown }
          | undefined;
        const explicit = uiSchema?.tool_id;
        const derived =
          typeof explicit === "string" && explicit.length > 0
            ? explicit
            : srcTypeId.replace(/\./g, "_");

        connectedIds.add(derived);
      }

      if (connectedIds.size === 0) continue;

      const current =
        (parametersRef.current[paramName] as string[] | undefined) ??
        [];
      const toAdd = Array.from(connectedIds).filter(
        (id) => !current.includes(id),
      );
      if (toAdd.length > 0) {
        updateNodeParameter(paramName, [...current, ...toAdd]);
      }
    }
    // `parametersRef` deliberately excluded — it is a ref, not a
    // dependency. `currentNode` covers every node mutation that
    // could affect this sync.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edges, nodes, nodeId, currentNode, getNode, updateNodeParameter]);

  return null;
}


// ---------------------------------------------------------------------------
// Field row wrapper
// ---------------------------------------------------------------------------

interface FieldRowProps {
  field: UISchemaField;
  nodeId: string;
  value: unknown;
  credentialValue: string | undefined;
  /**
   * True when the field's `overridden_by_port` port currently has
   * an incoming edge. Renders a badge warning the user that the
   * value below will be ignored by the executor.
   */
  isOverriddenByPort?: boolean;
  onParameterChange: (value: unknown) => void;
  onCredentialChange: (value: string) => void;
}

function FieldRow({
  field,
  nodeId,
  value,
  credentialValue,
  isOverriddenByPort = false,
  onParameterChange,
  onCredentialChange,
}: FieldRowProps) {
  return (
    <div className="space-y-1">
      <label className="flex items-center gap-1.5 text-[11px] font-medium text-foreground flex-wrap">
        <span>
          {field.label}
          {field.required && (
            <span className="text-destructive ml-0.5" aria-hidden>
              *
            </span>
          )}
        </span>
        {isOverriddenByPort && field.overridden_by_port && (
          <span
            title={`This value will be ignored at run time: the "${field.overridden_by_port}" input port is connected and takes precedence.`}
            className="inline-flex items-center px-1 py-0 rounded bg-blue-500/15 text-blue-600 dark:text-blue-400 border border-blue-500/30 text-[9px] font-normal"
          >
            from port: {field.overridden_by_port}
          </span>
        )}
      </label>
      <FieldWidget
        field={field}
        nodeId={nodeId}
        value={value}
        credentialValue={credentialValue}
        onParameterChange={onParameterChange}
        onCredentialChange={onCredentialChange}
      />
      {field.description && (
        <div className="text-[10px] text-muted-foreground leading-tight">
          {field.description}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Widget dispatcher
// ---------------------------------------------------------------------------

interface FieldWidgetProps {
  field: UISchemaField;
  nodeId: string;
  value: unknown;
  credentialValue: string | undefined;
  onParameterChange: (value: unknown) => void;
  onCredentialChange: (value: string) => void;
}

/**
 * Map an `array`-typed field name to the catalog source it should
 * pull options from. Covers both `agent.run` parameter names
 * (`allowed_tools` / `skills` / `mcp_servers`) and the provider
 * nodes' parameter names (`tool_ids` / `skill_ids` / `server_ids`).
 *
 * Falls back to `"tools"` so that an unknown array field still
 * renders a usable picker instead of throwing.
 */
function resolveArraySource(fieldName: string): ArraySource {
  switch (fieldName) {
    case "skills":
    case "skill_ids":
      return "skills";
    case "mcp_servers":
    case "mcp":
    case "server_ids":
      return "mcp_servers";
    case "allowed_tools":
    case "tool_ids":
    case "tools":
    default:
      return "tools";
  }
}

function FieldWidget(props: FieldWidgetProps) {
  const { field } = props;

  switch (field.type) {
    case "textarea":
      return <TemplatedTextareaWidget {...props} />;
    case "number":
      return <NumberWidget {...props} />;
    case "boolean":
      return <BooleanWidget {...props} />;
    case "select":
      return <SelectWidget {...props} />;
    case "multiselect":
      return <MultiSelectWidget {...props} />;
    case "expression":
      return <TemplatedExpressionWidget {...props} />;
    case "json":
      return <JsonWidget {...props} />;
    case "credential_selector":
      return <CredentialWidget {...props} />;
    case "model_selector":
      // Provider + model picker backed by the same data source
      // as the chat engine selector. The widget preserves the
      // executor's ability to fall back to the automation
      // default model when the value is empty.
      return (
        <ModelSelectorField
          nodeId={props.nodeId}
          value={props.value}
          onChange={props.onParameterChange}
        />
      );
    case "array": {
      // List-of-strings field. The widget's behaviour depends on
      // which parameter the field is bound to:
      //   * `allowed_tools` — supports the `__all__` sentinel
      //   * `skills`        — literal skill ids
      //   * `mcp_servers`   — literal MCP server ids
      // The mapping lives in `resolveArraySource` below so that
      // adding a new list-shaped parameter is a single-file edit.
      const source = resolveArraySource(props.field.name);
      return (
        <ToolsSelectorWidget
          source={source}
          value={props.value}
          onChange={props.onParameterChange}
          placeholder={props.field.placeholder}
        />
      );
    }
    case "file_selector":
      return <TextWidget {...props} hint="Selection UI coming soon" />;
    case "text":
    default:
      return <TemplatedTextWidget {...props} />;
  }
}

// ---------------------------------------------------------------------------
// Templated widgets — every text-like field gets a variable picker.
// ---------------------------------------------------------------------------

function TemplatedTextWidget({
  field,
  value,
  onParameterChange,
  nodeId,
}: FieldWidgetProps & { nodeId: string }) {
  const current =
    value === undefined || value === null ? "" : String(value);
  return (
    <TemplatedInput
      nodeId={nodeId}
      value={current}
      onChange={(v) => onParameterChange(v)}
      placeholder={field.placeholder ?? ""}
    />
  );
}

function TemplatedTextareaWidget({
  field,
  value,
  onParameterChange,
  nodeId,
}: FieldWidgetProps & { nodeId: string }) {
  const current =
    value === undefined || value === null ? "" : String(value);
  return (
    <TemplatedInput
      nodeId={nodeId}
      value={current}
      onChange={(v) => onParameterChange(v)}
      placeholder={field.placeholder ?? ""}
      multiline
      rows={3}
    />
  );
}

function TemplatedExpressionWidget({
  field,
  value,
  onParameterChange,
  nodeId,
}: FieldWidgetProps & { nodeId: string }) {
  const current =
    value === undefined || value === null ? "" : String(value);
  const validation = validateExpression(current);

  return (
    <div>
      <TemplatedInput
        nodeId={nodeId}
        value={current}
        onChange={(v) => onParameterChange(v)}
        placeholder={field.placeholder ?? "{{trigger.field}}"}
        className={
          !validation.valid
            ? "border-destructive focus:ring-destructive/40"
            : ""
        }
      />
      {!validation.valid && (
        <div className="text-[10px] text-destructive mt-0.5">
          {validation.error}
        </div>
      )}
      {validation.valid && validation.tokens.length > 0 && (
        <div className="text-[10px] text-muted-foreground mt-0.5">
          {validation.tokens.length} expression
          {validation.tokens.length === 1 ? "" : "s"}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Individual widgets
// ---------------------------------------------------------------------------

const INPUT_CLASS =
  "w-full px-2 py-1.5 bg-background border border-border rounded-md text-xs " +
  "placeholder:text-muted-foreground focus:outline-none focus:ring-1 focus:ring-primary/40";

function TextWidget({
  field,
  value,
  onParameterChange,
  hint,
}: FieldWidgetProps & { hint?: string }) {
  const current =
    value === undefined || value === null ? "" : String(value);
  return (
    <div>
      <input
        type="text"
        value={current}
        onChange={(e) => onParameterChange(e.target.value)}
        placeholder={field.placeholder ?? ""}
        className={INPUT_CLASS}
      />
      {hint && (
        <div className="text-[10px] text-muted-foreground mt-0.5 italic">
          {hint}
        </div>
      )}
    </div>
  );
}

function TextareaWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  const current =
    value === undefined || value === null ? "" : String(value);
  return (
    <textarea
      value={current}
      onChange={(e) => onParameterChange(e.target.value)}
      placeholder={field.placeholder ?? ""}
      rows={3}
      className={`${INPUT_CLASS} resize-y font-mono`}
    />
  );
}

function NumberWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  const current =
    typeof value === "number"
      ? value
      : value === undefined || value === null || value === ""
        ? ""
        : Number(value);
  return (
    <input
      type="number"
      value={current}
      onChange={(e) => {
        const raw = e.target.value;
        onParameterChange(raw === "" ? undefined : Number(raw));
      }}
      placeholder={field.placeholder ?? ""}
      className={INPUT_CLASS}
    />
  );
}

function BooleanWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  return (
    <label className="flex items-center gap-2 text-xs cursor-pointer select-none">
      <input
        type="checkbox"
        checked={Boolean(value)}
        onChange={(e) => onParameterChange(e.target.checked)}
        className="rounded border-border"
      />
      <span className="text-muted-foreground">
        {Boolean(value) ? "Enabled" : "Disabled"}
        {field.placeholder && (
          <span className="ml-1 text-[10px] italic">
            ({field.placeholder})
          </span>
        )}
      </span>
    </label>
  );
}

function SelectWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  const options = field.options ?? [];
  const current =
    value === undefined || value === null ? "" : String(value);
  return (
    <select
      value={current}
      onChange={(e) => onParameterChange(e.target.value)}
      className={INPUT_CLASS}
    >
      <option value="">—</option>
      {options.map((opt) => (
        <option key={opt.value} value={opt.value}>
          {opt.label}
        </option>
      ))}
    </select>
  );
}

function MultiSelectWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  const options = field.options ?? [];
  const current = Array.isArray(value)
    ? new Set(value.map(String))
    : new Set<string>();

  const toggle = (opt: UISchemaSelectOption) => {
    const next = new Set(current);
    if (next.has(opt.value)) next.delete(opt.value);
    else next.add(opt.value);
    onParameterChange(Array.from(next));
  };

  return (
    <div className="space-y-0.5 max-h-40 overflow-y-auto border border-border rounded-md p-1.5">
      {options.length === 0 ? (
        <div className="text-[10px] text-muted-foreground">No options</div>
      ) : (
        options.map((opt) => (
          <label
            key={opt.value}
            className="flex items-center gap-2 text-xs cursor-pointer"
          >
            <input
              type="checkbox"
              checked={current.has(opt.value)}
              onChange={() => toggle(opt)}
              className="rounded border-border"
            />
            <span>{opt.label}</span>
          </label>
        ))
      )}
    </div>
  );
}

function ExpressionWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  const current =
    value === undefined || value === null ? "" : String(value);
  const validation = validateExpression(current);

  return (
    <div>
      <input
        type="text"
        value={current}
        onChange={(e) => onParameterChange(e.target.value)}
        placeholder={field.placeholder ?? "{{trigger.field}}"}
        className={`${INPUT_CLASS} font-mono ${
          !validation.valid ? "border-destructive focus:ring-destructive/40" : ""
        }`}
      />
      {!validation.valid && (
        <div className="text-[10px] text-destructive mt-0.5">
          {validation.error}
        </div>
      )}
      {validation.valid && validation.tokens.length > 0 && (
        <div className="text-[10px] text-muted-foreground mt-0.5">
          {validation.tokens.length} expression
          {validation.tokens.length === 1 ? "" : "s"}
        </div>
      )}
    </div>
  );
}

function JsonWidget({
  field,
  value,
  onParameterChange,
}: FieldWidgetProps) {
  const pretty = useMemo(
    () => JSON.stringify(value ?? {}, null, 2),
    [value],
  );
  const [text, setText] = useState(pretty);
  const [error, setError] = useState<string | null>(null);

  return (
    <div>
      <textarea
        value={text}
        onChange={(e) => {
          const next = e.target.value;
          setText(next);
          if (next.trim() === "") {
            setError(null);
            onParameterChange({});
            return;
          }
          try {
            const parsed = JSON.parse(next);
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
              setError(null);
              onParameterChange(parsed);
            } else {
              setError("Must be a JSON object");
            }
          } catch (err) {
            setError(err instanceof Error ? err.message : "Invalid JSON");
          }
        }}
        rows={4}
        placeholder={field.placeholder ?? "{}"}
        className={`${INPUT_CLASS} font-mono resize-y ${
          error ? "border-destructive focus:ring-destructive/40" : ""
        }`}
      />
      {error && (
        <div className="text-[10px] text-destructive mt-0.5">{error}</div>
      )}
    </div>
  );
}

function CredentialWidget({
  field,
  credentialValue,
  onCredentialChange,
}: FieldWidgetProps) {
  return (
    <div>
      <input
        type="text"
        value={credentialValue ?? ""}
        onChange={(e) => onCredentialChange(e.target.value)}
        placeholder={field.placeholder ?? "Connection ID (e.g. conn_abc123)"}
        className={`${INPUT_CLASS} font-mono`}
      />
      <div className="text-[10px] text-muted-foreground mt-0.5 italic">
        Reference a saved connection — never enter secrets directly.
      </div>
    </div>
  );
}
