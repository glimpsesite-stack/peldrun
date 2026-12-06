// frontend/src/features/automation/components/ConnectorManifestCard.tsx

"use client";

/**
 * Read-only summary of a connector package manifest.
 *
 * Splits the manifest into the parts users actually care about:
 *
 *   Auth          — how the connector authenticates (fields count,
 *                   secret fields highlighted).
 *   Config        — non-secret configuration fields.
 *   Capabilities  — declared channels / events / transport.
 *   Permissions   — network / filesystem flags the manifest requests.
 *
 * Anything not recognized is silently ignored, so adding a field to
 * a future manifest does not break this component. The whole raw
 * manifest is offered at the bottom under a collapsible "Raw JSON"
 * section for debugging.
 */

import { useState } from "react";
import {
  KeyRound,
  Settings,
  Zap,
  ShieldCheck,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import {
  extractManifestFields,
  type ManifestField,
} from "../lib/schema-form";

interface Props {
  manifest: unknown;
}

function asRecord(v: unknown): Record<string, unknown> | null {
  return v && typeof v === "object" && !Array.isArray(v)
    ? (v as Record<string, unknown>)
    : null;
}

export function ConnectorManifestCard({ manifest }: Props) {
  const [showRaw, setShowRaw] = useState(false);

  if (!manifest) {
    return (
      <div className="border border-border rounded-lg p-3 bg-muted/30 text-xs text-muted-foreground">
        No manifest available for this package.
      </div>
    );
  }

  const m = asRecord(manifest) ?? {};

  const allFields = extractManifestFields(manifest, true);
  const authFields: ManifestField[] = allFields.filter((f) => f.secret);
  const configFields: ManifestField[] = allFields.filter((f) => !f.secret);

  const capabilities = asRecord(m.capabilities);
  const permissions = asRecord(m.permissions);
  const transport =
    typeof m.transport === "string" ? m.transport : null;
  const apiContract =
    typeof m.api_contract === "string" ? m.api_contract : null;

  const events = Array.isArray(m.events)
    ? (m.events as unknown[]).filter((e) => typeof e === "string")
    : [];
  const channels = Array.isArray(m.channels)
    ? (m.channels as unknown[]).filter((c) => typeof c === "string")
    : [];

  return (
    <div className="border border-border rounded-lg bg-card divide-y divide-border">
      {/* Auth */}
      <section className="p-3">
        <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-2 flex items-center gap-1.5">
          <KeyRound size={12} /> Auth
        </h3>
        {authFields.length === 0 ? (
          <p className="text-xs text-muted-foreground italic">
            No secret fields declared.
          </p>
        ) : (
          <ul className="space-y-1">
            {authFields.map((f) => (
              <li
                key={f.key}
                className="flex items-center justify-between text-xs"
              >
                <span className="flex items-center gap-1.5">
                  <KeyRound size={10} className="text-muted-foreground" />
                  <span>{f.label}</span>
                  {f.required && (
                    <span className="text-destructive">*</span>
                  )}
                </span>
                <span className="font-mono text-muted-foreground">
                  {f.key}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Config */}
      <section className="p-3">
        <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-2 flex items-center gap-1.5">
          <Settings size={12} /> Config
        </h3>
        {configFields.length === 0 ? (
          <p className="text-xs text-muted-foreground italic">
            No config fields declared.
          </p>
        ) : (
          <ul className="space-y-1">
            {configFields.map((f) => (
              <li
                key={f.key}
                className="flex items-center justify-between text-xs"
              >
                <span className="flex items-center gap-1.5">
                  <Settings
                    size={10}
                    className="text-muted-foreground"
                  />
                  <span>{f.label}</span>
                  {f.required && (
                    <span className="text-destructive">*</span>
                  )}
                </span>
                <span className="font-mono text-muted-foreground">
                  {f.key}
                  {f.type !== "text" && (
                    <span className="text-[10px] ml-1">({f.type})</span>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Capabilities */}
      {(transport || apiContract || events.length > 0 || channels.length > 0) && (
        <section className="p-3">
          <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-2 flex items-center gap-1.5">
            <Zap size={12} /> Capabilities
          </h3>
          <ul className="space-y-1 text-xs">
            {transport && (
              <li className="flex items-center justify-between">
                <span>Transport</span>
                <span className="font-mono text-muted-foreground">
                  {transport}
                </span>
              </li>
            )}
            {apiContract && (
              <li className="flex items-center justify-between">
                <span>API contract</span>
                <span className="font-mono text-muted-foreground">
                  {apiContract}
                </span>
              </li>
            )}
            {channels.length > 0 && (
              <li className="flex items-center justify-between">
                <span>Channels</span>
                <span className="text-muted-foreground">
                  {channels.join(", ")}
                </span>
              </li>
            )}
            {events.length > 0 && (
              <li className="flex items-start justify-between gap-2">
                <span className="shrink-0">Events</span>
                <span className="text-muted-foreground text-right font-mono text-[10px] break-all">
                  {events.join(", ")}
                </span>
              </li>
            )}
          </ul>
        </section>
      )}

      {/* Permissions */}
      {permissions && Object.keys(permissions).length > 0 && (
        <section className="p-3">
          <h3 className="text-xs font-semibold text-muted-foreground uppercase tracking-wider mb-2 flex items-center gap-1.5">
            <ShieldCheck size={12} /> Permissions requested
          </h3>
          <ul className="space-y-1 text-xs">
            {Object.entries(permissions).map(([key, value]) => (
              <li key={key} className="flex items-center justify-between">
                <span className="font-mono">{key}</span>
                <span className="text-muted-foreground">
                  {typeof value === "boolean"
                    ? value
                      ? "required"
                      : "not required"
                    : String(value)}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {/* Raw JSON */}
      <section>
        <button
          type="button"
          onClick={() => setShowRaw((v) => !v)}
          className="w-full flex items-center justify-between px-3 py-2 text-xs text-muted-foreground hover:text-foreground"
        >
          <span>Raw manifest</span>
          {showRaw ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </button>
        {showRaw && (
          <pre className="px-3 pb-3 text-[10px] overflow-x-auto max-h-96">
            {JSON.stringify(manifest, null, 2)}
          </pre>
        )}
      </section>
    </div>
  );
}
