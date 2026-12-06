// frontend/src/features/automation/lib/schema-form.ts

/**
 * Manifest-driven form field extraction for connector connections.
 *
 * Connector packages declare their required configuration in
 * `manifest.auth.fields` (and sometimes `manifest.config.fields`).
 * This module normalizes those declarations into a `ManifestField[]`
 * that `ConnectionForm` can render generically, so adding a new
 * connector package never requires a code change here.
 *
 * Supported manifest shapes
 * -------------------------
 *   * `manifest.auth.fields`    — array of field objects (canonical).
 *   * `manifest.auth.fields`    — object keyed by field key (legacy).
 *   * `manifest.config.fields`  — same as above, for non-auth config.
 *   * `manifest.fields`         — top-level fallback.
 *
 * Field object shape (each field):
 *   { key: string, label?: string, type?: "text" | "password" |
 *     "number" | "select" | "checkbox" | "textarea",
 *     secret?: boolean, required?: boolean, placeholder?: string,
 *     description?: string, default?: unknown,
 *     options?: Array<{ label: string; value: string }> }
 *
 * The parser is intentionally permissive: an unrecognized field type
 * falls back to "text", a missing label falls back to the key, and a
 * missing `options` for a `select` type degrades to a `text` input.
 * The goal is "render SOMETHING usable", never "throw on a stray
 * manifest key".
 */

export type ManifestFieldType =
  | "text"
  | "password"
  | "number"
  | "select"
  | "checkbox"
  | "textarea";

export interface ManifestSelectOption {
  label: string;
  value: string;
}

export interface ManifestField {
  key: string;
  label: string;
  type: ManifestFieldType;
  secret: boolean;
  required: boolean;
  placeholder: string | null;
  description: string | null;
  defaultValue: unknown;
  options: ManifestSelectOption[];
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asStringOrNull(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value.trim() : null;
}

function normalizeType(raw: unknown): ManifestFieldType {
  if (typeof raw !== "string") return "text";
  const t = raw.trim().toLowerCase();
  if (t === "password") return "password";
  if (t === "number" || t === "integer" || t === "float") return "number";
  if (t === "select" || t === "enum" || t === "dropdown") return "select";
  if (t === "checkbox" || t === "boolean" || t === "switch") return "checkbox";
  if (t === "textarea" || t === "multiline") return "textarea";
  return "text";
}

function normalizeOptions(raw: unknown): ManifestSelectOption[] {
  if (Array.isArray(raw)) {
    const out: ManifestSelectOption[] = [];
    for (const item of raw) {
      if (typeof item === "string") {
        out.push({ label: item, value: item });
        continue;
      }
      const r = asRecord(item);
      if (!r) continue;
      const value =
        asStringOrNull(r.value) ?? asStringOrNull(r.key) ?? asStringOrNull(r.id);
      if (!value) continue;
      const label = asStringOrNull(r.label) ?? value;
      out.push({ label, value });
    }
    return out;
  }
  const obj = asRecord(raw);
  if (obj) {
    const out: ManifestSelectOption[] = [];
    for (const [k, v] of Object.entries(obj)) {
      const label = typeof v === "string" ? v : k;
      out.push({ label, value: k });
    }
    return out;
  }
  return [];
}

function normalizeField(rawKey: string, raw: unknown): ManifestField | null {
  const r = asRecord(raw);
  if (!r) return null;

  const key = asStringOrNull(r.key) ?? rawKey;
  if (!key) return null;

  const label = asStringOrNull(r.label) ?? asStringOrNull(r.title) ?? key;
  const type = normalizeType(r.type ?? r.input_type ?? r.inputType);
  const options = normalizeOptions(r.options ?? r.choices ?? r.values);

  // A `select` field with no options is unusable as a select — fall
  // back to a text input so the user can still provide a value.
  const effectiveType: ManifestFieldType =
    type === "select" && options.length === 0 ? "text" : type;

  const secret =
    r.secret === true ||
    r.is_secret === true ||
    effectiveType === "password";

  return {
    key,
    label,
    type: effectiveType,
    secret,
    required: r.required === true,
    placeholder:
      asStringOrNull(r.placeholder) ??
      asStringOrNull(r.hint) ??
      null,
    description:
      asStringOrNull(r.description) ??
      asStringOrNull(r.help) ??
      null,
    defaultValue: r.default ?? r.default_value ?? null,
    options,
  };
}

/**
 * Extract fields from a manifest. The manifest may come straight from
 * `PackageResponse.manifest`, which the backend stores as an opaque
 * object — so we accept `unknown` and validate structurally.
 *
 * `includeSecrets`:
 *   * true  — include fields with `secret: true` (used by the
 *             ConnectionForm to render password inputs).
 *   * false — filter secrets out (used by any read-only summary view
 *             that must not hint at secret field names).
 *
 * In practice both are the same call; the flag exists so callers can
 * be explicit about intent.
 */
export function extractManifestFields(
  manifest: unknown,
  includeSecrets = true,
): ManifestField[] {
  if (!manifest) return [];
  const m = asRecord(manifest);
  if (!m) return [];

  const candidates: unknown[] = [
    asRecord(m.auth)?.fields,
    asRecord(m.config)?.fields,
    asRecord(m.configuration)?.fields,
    m.fields,
  ];

  for (const candidate of candidates) {
    if (!candidate) continue;

    const fields: ManifestField[] = [];

    // Array form: [{ key: "bot_token", secret: true, ... }, ...]
    if (Array.isArray(candidate)) {
      for (const item of candidate) {
        const r = asRecord(item);
        if (!r) continue;
        const key = asStringOrNull(r.key) ?? asStringOrNull(r.name);
        if (!key) continue;
        const field = normalizeField(key, r);
        if (!field) continue;
        if (!includeSecrets && field.secret) continue;
        fields.push(field);
      }
    } else {
      // Object form: { bot_token: { secret: true, ... }, ... }
      const obj = asRecord(candidate);
      if (obj) {
        for (const [key, value] of Object.entries(obj)) {
          const field = normalizeField(key, value);
          if (!field) continue;
          if (!includeSecrets && field.secret) continue;
          fields.push(field);
        }
      }
    }

    if (fields.length > 0) return fields;
  }

  return [];
}

/**
 * Convert a `ManifestField[]` + raw value map into the split the
 * backend expects:
 *
 *   config  — non-secret values, sent inline in `CreateConnectionRequest.config`
 *   secrets — secret values, each posted separately to
 *             `POST /connections/{id}/secrets/{key}`
 *
 * Skipped fields (empty values that were not required) are omitted
 * from both maps rather than sent as empty strings, so the backend's
 * own defaults can kick in.
 */
export function splitConfigAndSecrets(
  fields: ManifestField[],
  values: Record<string, unknown>,
): {
  config: Record<string, unknown>;
  secrets: Record<string, string>;
  missing: string[];
} {
  const config: Record<string, unknown> = {};
  const secrets: Record<string, string> = {};
  const missing: string[] = [];

  for (const field of fields) {
    const raw = values[field.key];

    const isBlank =
      raw === undefined ||
      raw === null ||
      (typeof raw === "string" && raw.trim() === "");

    if (isBlank) {
      if (field.required) missing.push(field.key);
      continue;
    }

    if (field.secret) {
      secrets[field.key] = String(raw);
    } else if (field.type === "number") {
      const n = Number(raw);
      config[field.key] = Number.isFinite(n) ? n : raw;
    } else if (field.type === "checkbox") {
      config[field.key] = Boolean(raw);
    } else {
      config[field.key] = raw;
    }
  }

  return { config, secrets, missing };
}
