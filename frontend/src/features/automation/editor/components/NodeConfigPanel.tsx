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

import { useNodeCatalog } from "../hooks/use-node-catalog";
import { validateExpression } from "../lib/expression-parser";
import { resolveFormFields } from "../lib/node-form-schema";
import { useEditorStore } from "../store/editor-store";
import type {
  NodeDefinition,
  UISchemaField,
  UISchemaSelectOption,
} from "../types";
import { CredentialSection } from "./forms/CredentialSection";
import { TemplatedInput } from "./forms/TemplatedInput";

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

  const parameters =
    (node?.data as { parameters?: Record<string, unknown> })?.parameters ?? {};
  const credentialRefs =
    (node?.data as { credentialRefs?: Record<string, string> })
      ?.credentialRefs ?? {};

  return (
    <div className="h-full flex flex-col min-h-0">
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
          fields.map((field) => (
            <FieldRow
              key={field.name}
              field={field}
              nodeId={nodeId}
              value={parameters[field.name]}
              credentialValue={credentialRefs[field.name]}
              onParameterChange={(v) =>
                updateNodeParameter(nodeId, field.name, v)
              }
              onCredentialChange={(v) =>
                updateNodeData(nodeId, {
                  credentialRefs: { ...credentialRefs, [field.name]: v },
                })
              }
            />
          ))
        )}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Field row wrapper
// ---------------------------------------------------------------------------

interface FieldRowProps {
  field: UISchemaField;
  nodeId: string;
  value: unknown;
  credentialValue: string | undefined;
  onParameterChange: (value: unknown) => void;
  onCredentialChange: (value: string) => void;
}

function FieldRow({
  field,
  nodeId,
  value,
  credentialValue,
  onParameterChange,
  onCredentialChange,
}: FieldRowProps) {
  return (
    <div className="space-y-1">
      <label className="block text-[11px] font-medium text-foreground">
        {field.label}
        {field.required && (
          <span className="text-destructive ml-0.5" aria-hidden>
            *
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
    case "file_selector":
    case "model_selector":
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
