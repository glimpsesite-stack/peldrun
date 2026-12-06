// frontend/src/features/automation/editor/components/forms/CredentialSection.tsx

"use client";

/**
 * Credential slot declaration + dropdown renderer for nodes that
 * require a saved connection.
 *
 * A "slot" is a named reference in `GraphNode.credential_refs`
 * (e.g. `{ telegram: "conn-abc123" }`). The backend uses the slot
 * name to resolve the correct connection at execution time, so the
 * slot id is part of the graph contract and MUST match what the
 * node executor expects.
 *
 * This file is the single source of truth for slot metadata. Any
 * node type that requires a connection adds an entry to
 * `CREDENTIAL_SLOTS` — the rest of the UI (config panel, canvas
 * warning banner, test guard) reads from here.
 */

import {
  AlertCircle,
  ExternalLink,
  Loader2,
} from "lucide-react";
import Link from "next/link";

import { useConnections } from "../../hooks/use-connections";
import type { Connection } from "@/features/automation/types";
import type { GraphNode } from "../../types/graph";

export interface CredentialSlot {
  /** Key in `credential_refs`, e.g. `"telegram"`. */
  slot: string;
  /** Expected `channel_kind` for the matching connections. */
  channelKind: string;
  /** Human-readable label shown to the user. */
  label: string;
}

/**
 * The registry of slots, keyed by node `type_id`. Extend this map
 * when a new integration lands on the backend that requires a
 * connection.
 */
export const CREDENTIAL_SLOTS: Record<string, CredentialSlot[]> = {
  "telegram.sendMessage": [
    { slot: "telegram", channelKind: "telegram", label: "Telegram Connection" },
  ],
  "email.send": [
    { slot: "email", channelKind: "email", label: "Email Connection" },
  ],
};

/** Returns the slot list for a node type, or an empty array. */
export function getCredentialSlots(typeId: string): CredentialSlot[] {
  return CREDENTIAL_SLOTS[typeId] ?? [];
}

/** True when the node type has at least one required slot. */
export function requiresCredentials(typeId: string): boolean {
  return getCredentialSlots(typeId).length > 0;
}

/**
 * True when every slot has a non-empty value in `credential_refs`.
 * A node with no slots is always considered satisfied.
 */
export function hasAllCredentials(node: {
  type_id?: string;
  typeId?: string;
  credential_refs?: Record<string, string>;
  credentialRefs?: Record<string, string>;
}): boolean {
  const typeId = node.type_id ?? node.typeId ?? "";
  const slots = getCredentialSlots(typeId);
  if (slots.length === 0) return true;
  const refs = node.credential_refs ?? node.credentialRefs ?? {};
  return slots.every((s) => {
    const v = refs[s.slot];
    return typeof v === "string" && v.length > 0;
  });
}

// ---------------------------------------------------------------------------
// Renderer
// ---------------------------------------------------------------------------

export interface CredentialSectionProps {
  node: GraphNode;
  onChange: (slot: string, connectionId: string) => void;
}

export function CredentialSection({
  node,
  onChange,
}: CredentialSectionProps) {
  const slots = getCredentialSlots(node.type_id);
  if (slots.length === 0) return null;

  return (
    <div className="rounded-md border border-amber-500/30 bg-amber-500/5 p-2.5 space-y-2.5">
      <div className="text-[11px] font-semibold text-amber-700 dark:text-amber-300 uppercase tracking-wide">
        Required Connection
      </div>
      {slots.map((slot) => (
        <CredentialSlotField
          key={slot.slot}
          slot={slot}
          value={node.credential_refs?.[slot.slot] ?? ""}
          onChange={(v) => onChange(slot.slot, v)}
        />
      ))}
    </div>
  );
}

function CredentialSlotField({
  slot,
  value,
  onChange,
}: {
  slot: CredentialSlot;
  value: string;
  onChange: (value: string) => void;
}) {
  const {
    connections: matching,
    allConnections,
    isLoading,
    isError,
    error,
    refetch,
  } = useConnections(slot.channelKind);

  // Prefer matching connections, but never present the user with an
  // empty dropdown when we have SOMETHING usable. The filter is a
  // heuristic — the user is the final arbiter of which connection is
  // correct for this slot.
  const hasMatch = matching.length > 0;
  const connections = hasMatch ? matching : allConnections;
  const isFallback = !hasMatch && allConnections.length > 0;

  return (
    <div className="space-y-1">
      <label className="block text-[11px] font-medium text-foreground">
        {slot.label}
        <span className="text-destructive ml-0.5" aria-hidden>
          *
        </span>
      </label>

      {isLoading ? (
        <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground">
          <Loader2 size={11} className="animate-spin" />
          Loading connections…
        </div>
      ) : isError ? (
        <div className="flex items-start gap-1.5 text-[11px] text-destructive">
          <AlertCircle size={11} className="mt-0.5 shrink-0" />
          <span>{error?.message ?? "Failed to load connections."}</span>
        </div>
      ) : allConnections.length === 0 ? (
        <div className="text-[11px] text-amber-700 dark:text-amber-300">
          No connections configured yet.{" "}
          <Link
            href="/automations/connections"
            className="underline inline-flex items-center gap-0.5 hover:text-foreground"
          >
            Configure one
            <ExternalLink size={9} />
          </Link>
        </div>
      ) : (
        <>
          {isFallback && (
            <div className="text-[10px] text-amber-600 dark:text-amber-400 italic leading-tight">
              No {slot.channelKind} connection auto-detected. Showing
              all — verify the package in the option below.
            </div>
          )}
          <select
            value={value}
            onChange={(e) => onChange(e.target.value)}
            className="w-full px-2 py-1.5 bg-background border border-border rounded-md text-xs focus:outline-none focus:ring-1 focus:ring-primary/40"
          >
            <option value="">— Select connection —</option>
            {connections.map((conn: Connection) => (
              <option
                key={conn.connection_id}
                value={conn.connection_id}
              >
                {conn.name} · {conn.package_id}
              </option>
            ))}
          </select>
          <div className="flex items-center gap-2 text-[10px] text-muted-foreground">
            <button
              type="button"
              onClick={refetch}
              className="underline hover:text-foreground"
            >
              Refresh
            </button>
            <span className="text-border">·</span>
            <Link
              href="/automations/connections"
              className="underline hover:text-foreground inline-flex items-center gap-0.5"
            >
              Manage
              <ExternalLink size={8} />
            </Link>
          </div>
        </>
      )}
    </div>
  );
}
