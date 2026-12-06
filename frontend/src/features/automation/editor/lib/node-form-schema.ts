// frontend/src/features/automation/editor/lib/node-form-schema.ts

/**
 * Builds a renderable field list for a node's configuration panel.
 *
 * Two sources are merged:
 *   1. `ui_schema.fields` — explicit rendering hints from the node
 *      author (preferred, may declare display-only fields).
 *   2. `input_schema.properties` — JSON Schema for parameters. Any
 *      property not covered by `ui_schema` is auto-converted to a
 *      sensible field type.
 *
 * Merged priority: `ui_schema` wins on label/placeholder/options,
 * `input_schema` wins on required/default when `ui_schema` does not
 * specify them. This gives node authors a way to opt in per-field.
 */

import type {
  NodeDefinition,
  UISchemaField,
  UISchemaFieldType,
  UISchemaSelectOption,
} from "../types";

interface JSONSchemaProp {
  type?: string;
  format?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: unknown[];
  items?: unknown;
}

interface JSONSchemaRoot {
  properties?: Record<string, JSONSchemaProp>;
  required?: string[];
}

function inferFieldType(prop: JSONSchemaProp | undefined): UISchemaFieldType {
  if (!prop) return "text";
  if (Array.isArray(prop.enum)) return "select";
  if (prop.type === "number" || prop.type === "integer") return "number";
  if (prop.type === "boolean") return "boolean";
  if (prop.type === "object" || prop.type === "array") return "json";
  if (prop.format === "textarea" || prop.format === "multiline") {
    return "textarea";
  }
  return "text";
}

function normalizeEnum(
  enumValues: unknown[] | undefined,
): UISchemaSelectOption[] | undefined {
  if (!Array.isArray(enumValues)) return undefined;
  return enumValues.map((value) => ({
    value: String(value),
    label: String(value),
  }));
}

/**
 * Resolves the form field list for the given node definition. The
 * returned array is safe to iterate — no null entries, no duplicates.
 */
export function resolveFormFields(
  definition: NodeDefinition,
): UISchemaField[] {
  const uiFields = definition.ui_schema?.fields ?? [];
  const schemaRoot = (definition.input_schema ?? {}) as JSONSchemaRoot;
  const schemaProps = schemaRoot.properties ?? {};
  const requiredSet = new Set(schemaRoot.required ?? []);

  const fields: UISchemaField[] = [];
  const seen = new Set<string>();

  for (const uiField of uiFields) {
    seen.add(uiField.name);
    const prop = schemaProps[uiField.name];
    fields.push({
      ...uiField,
      required:
        typeof uiField.required === "boolean"
          ? uiField.required
          : requiredSet.has(uiField.name),
      default:
        uiField.default !== undefined
          ? uiField.default
          : prop?.default,
      description: uiField.description ?? prop?.description,
      options:
        uiField.options ?? normalizeEnum(prop?.enum) ?? undefined,
    });
  }

  for (const [name, prop] of Object.entries(schemaProps)) {
    if (seen.has(name)) continue;
    const p = prop as JSONSchemaProp;
    fields.push({
      name,
      type: inferFieldType(p),
      label: p.title ?? name,
      required: requiredSet.has(name),
      placeholder: undefined,
      description: p.description,
      default: p.default,
      options: normalizeEnum(p.enum),
    });
  }

  return fields;
}
