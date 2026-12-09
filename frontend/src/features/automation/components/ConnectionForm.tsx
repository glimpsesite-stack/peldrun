// frontend/src/features/automation/components/ConnectionForm.tsx

"use client";

/**
 * Dynamic connection form driven by a connector package's manifest.
 *
 * Fields are extracted from `manifest.auth.fields` (with fallback to
 * `manifest.config.fields` and `manifest.fields`). Secret fields
 * (`secret: true`, or `type: "password"`) are rendered as masked
 * inputs and submitted through the separate
 * `POST /connections/{id}/secrets/{key}` endpoint — never through
 * the connection's `config` object.
 *
 * Flow
 * ----
 *   1. Caller passes `manifest`, an optional `initialConfig`, and a
 *      submit callback.
 *   2. On submit, the component splits values into `config` and
 *      `secrets` and hands both to the callback.
 *   3. The PARENT is responsible for calling `createConnection` (or
 *      `updateConnection`) and then `setSecret` for each secret key.
 *      Keeping that orchestration outside the form lets the parent
 *      route secrets through the correct connection id (which may
 *      not exist until after the connection is created).
 *
 * Fallback
 * --------
 * When the manifest declares no fields (a connector with no config
 * or auth), the form renders a read-only notice and immediately
 * calls `onSubmit({}, {})` when the user clicks Save. This lets
 * zero-config connectors participate in the same flow.
 */

import { useMemo, useState } from "react";
import { KeyRound, Save, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  extractManifestFields,
  splitConfigAndSecrets,
  type ManifestField,
} from "../lib/schema-form";
import { MaxCertificateBanner } from "./MaxCertificateBanner";

interface Props {
  manifest: unknown;
  packageKey?: string;
  initialConfig?: Record<string, unknown>;
  submitting?: boolean;
  submitLabel?: string;
  onSubmit: (
    config: Record<string, unknown>,
    secrets: Record<string, string>,
  ) => void | Promise<void>;
  onCancel: () => void;
}

export function ConnectionForm({
  manifest,
  packageKey,
  initialConfig,
  submitting,
  submitLabel = "Save",
  onSubmit,
  onCancel,
}: Props) {
  const fields = useMemo(
    () => extractManifestFields(manifest, true),
    [manifest],
  );

  const [values, setValues] = useState<Record<string, unknown>>(() => {
    const initial: Record<string, unknown> = {};
    for (const field of fields) {
      if (!field.secret && initialConfig && field.key in initialConfig) {
        initial[field.key] = initialConfig[field.key];
      } else if (field.defaultValue !== null) {
        initial[field.key] = field.defaultValue;
      } else if (field.type === "checkbox") {
        initial[field.key] = false;
      } else {
        initial[field.key] = "";
      }
    }
    return initial;
  });

  const [error, setError] = useState<string | null>(null);

  const setValue = (key: string, value: unknown) => {
    setValues((prev) => ({ ...prev, [key]: value }));
    setError(null);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);

    const { config, secrets, missing } = splitConfigAndSecrets(
      fields,
      values,
    );

    if (missing.length > 0) {
      setError(
        `Missing required fields: ${missing.join(", ")}`,
      );
      return;
    }

    try {
      await onSubmit(config, secrets);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save");
    }
  };

  // ── Empty manifest ──
  if (fields.length === 0) {
    return (
      <div className="space-y-3">
        <p className="text-sm text-muted-foreground">
          This connector requires no configuration. Saving will create
          the connection with an empty config.
        </p>
        <div className="flex items-center gap-2 pt-2 border-t border-border">
          <Button
            type="button"
            onClick={() => onSubmit({}, {})}
            disabled={submitting}
            className="gap-2"
          >
            <Save size={14} />
            {submitting ? "Saving…" : submitLabel}
          </Button>
          <Button
            type="button"
            variant="outline"
            onClick={onCancel}
            disabled={submitting}
            className="gap-2"
          >
            <X size={14} />
            Cancel
          </Button>
        </div>
      </div>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-4">
      {packageKey === "max" && <MaxCertificateBanner />}

      {fields.map((field) => (
        <FieldInput
          key={field.key}
          field={field}
          value={values[field.key]}
          onChange={(v) => setValue(field.key, v)}
        />
      ))}

      {error && (
        <div className="p-3 bg-destructive/10 border border-destructive/30 rounded-md text-sm text-destructive">
          {error}
        </div>
      )}

      <div className="flex items-center gap-2 pt-2 border-t border-border">
        <Button type="submit" disabled={submitting} className="gap-2">
          <Save size={14} />
          {submitting ? "Saving…" : submitLabel}
        </Button>
        <Button
          type="button"
          variant="outline"
          onClick={onCancel}
          disabled={submitting}
          className="gap-2"
        >
          <X size={14} />
          Cancel
        </Button>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Field renderer
// ---------------------------------------------------------------------------

function FieldInput({
  field,
  value,
  onChange,
}: {
  field: ManifestField;
  value: unknown;
  onChange: (next: unknown) => void;
}) {
  const labelNode = (
    <label className="block text-xs font-medium mb-1 flex items-center gap-1">
      {field.secret && <KeyRound size={10} className="text-muted-foreground" />}
      <span>{field.label}</span>
      {field.required && <span className="text-destructive">*</span>}
    </label>
  );

  const helpNode = field.description ? (
    <p className="text-[11px] text-muted-foreground mt-1">
      {field.description}
    </p>
  ) : null;

  if (field.type === "checkbox") {
    return (
      <div>
        <label className="flex items-center gap-2 text-sm cursor-pointer select-none">
          <input
            type="checkbox"
            checked={Boolean(value)}
            onChange={(e) => onChange(e.target.checked)}
            className="w-4 h-4"
          />
          <span className="flex items-center gap-1">
            {field.label}
            {field.required && (
              <span className="text-destructive text-xs">*</span>
            )}
          </span>
        </label>
        {helpNode}
      </div>
    );
  }

  if (field.type === "select") {
    return (
      <div>
        {labelNode}
        <select
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value)}
          className="w-full px-2.5 py-1.5 bg-background border border-border rounded-md text-sm"
        >
          <option value="">— select —</option>
          {field.options.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        {helpNode}
      </div>
    );
  }

  if (field.type === "textarea") {
    return (
      <div>
        {labelNode}
        <textarea
          value={typeof value === "string" ? value : ""}
          onChange={(e) => onChange(e.target.value)}
          placeholder={field.placeholder ?? undefined}
          rows={3}
          className="w-full px-2.5 py-1.5 bg-background border border-border rounded-md text-sm"
        />
        {helpNode}
      </div>
    );
  }

  if (field.type === "number") {
    return (
      <div>
        {labelNode}
        <input
          type="number"
          value={
            typeof value === "number"
              ? value
              : typeof value === "string"
                ? value
                : ""
          }
          onChange={(e) =>
            onChange(e.target.value === "" ? "" : Number(e.target.value))
          }
          placeholder={field.placeholder ?? undefined}
          className="w-full px-2.5 py-1.5 bg-background border border-border rounded-md text-sm"
        />
        {helpNode}
      </div>
    );
  }

  // text / password
  return (
    <div>
      {labelNode}
      <input
        type={field.type === "password" || field.secret ? "password" : "text"}
        value={typeof value === "string" ? value : ""}
        onChange={(e) => onChange(e.target.value)}
        placeholder={field.placeholder ?? undefined}
        className="w-full px-2.5 py-1.5 bg-background border border-border rounded-md text-sm"
        autoComplete={field.secret ? "new-password" : "off"}
      />
      {helpNode}
    </div>
  );
}
