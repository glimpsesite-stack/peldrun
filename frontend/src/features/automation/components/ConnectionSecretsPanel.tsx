// frontend/src/features/automation/components/ConnectionSecretsPanel.tsx

"use client";

/**
 * Secrets manager for one connection.
 *
 * Reads secret field declarations from the package manifest (each
 * field with `secret: true` or `type: "password"`). For each secret,
 * the panel offers:
 *
 *   * a password input to SET or REPLACE the value,
 *   * a "Clear" button to DELETE the value.
 *
 * The backend never returns secret values (not even ciphertext), so
 * the panel cannot display current state. It is honest about this:
 * each field is labelled "Set or update" without implying whether a
 * value exists. `POST .../secrets/{key}` is idempotent, so setting an
 * existing value replaces it in place.
 */

import { useMemo, useState } from "react";
import { KeyRound, Trash2, Loader2, Save } from "lucide-react";
import { Button } from "@/components/ui/button";
import { showToast } from "@/components/ui/ToastNotification";
import {
  useDeleteConnectionSecret,
  useSetConnectionSecret,
} from "../api/hooks";
import {
  extractManifestFields,
  type ManifestField,
} from "../lib/schema-form";

interface Props {
  connectionId: string;
  manifest: unknown;
}

export function ConnectionSecretsPanel({ connectionId, manifest }: Props) {
  const secretFields = useMemo<ManifestField[]>(() => {
    return extractManifestFields(manifest, true).filter((f) => f.secret);
  }, [manifest]);

  const [values, setValues] = useState<Record<string, string>>({});
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [deletingKey, setDeletingKey] = useState<string | null>(null);

  const setSecret = useSetConnectionSecret();
  const deleteSecret = useDeleteConnectionSecret();

  if (secretFields.length === 0) {
    return (
      <section className="border border-border rounded-lg p-4">
        <h2 className="text-sm font-semibold mb-2 flex items-center gap-1.5">
          <KeyRound size={13} /> Secrets
        </h2>
        <p className="text-xs text-muted-foreground">
          This connector does not declare any secret fields.
        </p>
      </section>
    );
  }

  const handleSet = async (key: string) => {
    const value = (values[key] ?? "").trim();
    if (!value) {
      showToast.warning("Empty value", "Enter a value before saving.");
      return;
    }
    setSavingKey(key);
    try {
      await setSecret.mutateAsync({
        id: connectionId,
        secretKey: key,
        body: { plaintext: value },
      });
      showToast.success("Secret saved", key);
      setValues((prev) => ({ ...prev, [key]: "" }));
    } catch (err) {
      showToast.error(
        "Failed to save secret",
        err instanceof Error ? err.message : "Unknown error",
      );
    } finally {
      setSavingKey(null);
    }
  };

  const handleClear = async (key: string) => {
    setDeletingKey(key);
    try {
      const result = await deleteSecret.mutateAsync({
        id: connectionId,
        secretKey: key,
      });
      showToast.success(
        result.deleted ? "Secret removed" : "Nothing to remove",
        key,
      );
    } catch (err) {
      showToast.error(
        "Failed to clear secret",
        err instanceof Error ? err.message : "Unknown error",
      );
    } finally {
      setDeletingKey(null);
    }
  };

  return (
    <section className="border border-border rounded-lg p-4">
      <div className="flex items-center justify-between mb-3">
        <h2 className="text-sm font-semibold flex items-center gap-1.5">
          <KeyRound size={13} /> Secrets
        </h2>
        <span className="text-xs text-muted-foreground">
          {secretFields.length} field{secretFields.length === 1 ? "" : "s"}
        </span>
      </div>

      <div className="space-y-3">
        {secretFields.map((field) => (
          <div key={field.key}>
            <label className="block text-xs font-medium mb-1 flex items-center gap-1">
              <span>{field.label}</span>
              {field.required && (
                <span className="text-destructive">*</span>
              )}
              <span className="ml-auto text-[10px] text-muted-foreground font-normal">
                {field.key}
              </span>
            </label>
            {field.description && (
              <p className="text-[11px] text-muted-foreground mb-1">
                {field.description}
              </p>
            )}
            <div className="flex items-center gap-2">
              <input
                type="password"
                value={values[field.key] ?? ""}
                onChange={(e) =>
                  setValues((prev) => ({
                    ...prev,
                    [field.key]: e.target.value,
                  }))
                }
                placeholder="Set or update value…"
                autoComplete="new-password"
                className="flex-1 px-2 py-1.5 bg-background border border-border rounded-md text-sm"
                disabled={savingKey === field.key || deletingKey === field.key}
              />
              <Button
                type="button"
                size="sm"
                onClick={() => handleSet(field.key)}
                disabled={
                  !values[field.key] ||
                  savingKey === field.key ||
                  deletingKey === field.key
                }
                className="gap-1.5 shrink-0"
              >
                {savingKey === field.key ? (
                  <Loader2 size={11} className="animate-spin" />
                ) : (
                  <Save size={11} />
                )}
                Save
              </Button>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => handleClear(field.key)}
                disabled={
                  savingKey === field.key || deletingKey === field.key
                }
                className="text-destructive hover:text-destructive shrink-0 gap-1.5"
                title="Delete stored value"
              >
                {deletingKey === field.key ? (
                  <Loader2 size={11} className="animate-spin" />
                ) : (
                  <Trash2 size={11} />
                )}
              </Button>
            </div>
          </div>
        ))}
      </div>

      <p className="text-[10px] text-muted-foreground mt-3">
        Values are encrypted at rest. The API never returns them, so this
        panel cannot show whether a secret is currently set — saving an
        existing value replaces it in place.
      </p>
    </section>
  );
}
