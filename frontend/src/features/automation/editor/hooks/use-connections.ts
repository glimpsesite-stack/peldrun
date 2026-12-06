// frontend/src/features/automation/editor/hooks/use-connections.ts

"use client";

/**
 * Read-only access to the project's saved connections.
 *
 * The editor uses this to populate the credential dropdown on nodes
 * that require a connection (Telegram, Email). The list is shared
 * with the rest of the automation feature (V1), so we reuse the V1
 * endpoint `GET /api/automation/v1/connections`.
 *
 * Filtering strategy
 * ------------------
 * The V1 response exposes only `package_id` (e.g. "peldrun.telegram",
 * "peldrun.email.smtp", or a user-chosen id) with no dedicated
 * `channel_kind` field. Requiring an exact substring match is too
 * brittle — a legitimate connection named `peldrun.tg` would be
 * filtered out and the user would be stuck with an empty dropdown.
 *
 * We therefore:
 *   1. Try a lenient match (canonical word + common aliases).
 *   2. Always return `allConnections` alongside the filtered set so
 *      the UI can fall back to "show everything" when no match is
 *      found. This trades a tiny bit of UI noise for the guarantee
 *      that the user can ALWAYS pick their connection.
 */

import { useQuery } from "@tanstack/react-query";

import {
  automationApi,
  AutomationApiError,
} from "@/features/automation/api/client";
import type { Connection } from "@/features/automation/types";

/**
 * Single query key for the full list. The `channelKind` parameter
 * is applied client-side so we never fetch the same dataset twice
 * (e.g. once for Telegram, once for Email).
 */
export const connectionsQueryKey = ["automation", "connections"] as const;

export interface UseConnectionsResult {
  /** Connections matching the requested channel kind (or all if null). */
  connections: Connection[];
  /** All connections regardless of filter. Used for fallback UI. */
  allConnections: Connection[];
  isLoading: boolean;
  isError: boolean;
  error: Error | null;
  /** Force-refresh the list (e.g. after creating a connection). */
  refetch: () => void;
}

interface MaybeWrapped {
  items?: Connection[];
  connections?: Connection[];
}

function normalizeResponse(payload: unknown): Connection[] {
  if (!payload) return [];
  if (Array.isArray(payload)) return payload as Connection[];
  if (typeof payload !== "object") return [];
  const obj = payload as MaybeWrapped & Record<string, unknown>;
  if (Array.isArray(obj.items)) return obj.items;
  if (Array.isArray(obj.connections)) return obj.connections;
  return [];
}

/**
 * Lenient package-id matcher. Accepts the canonical word plus common
 * short aliases so that a legitimately-configured connection is not
 * hidden because its package name does not follow the expected
 * convention. Matches against both `package_id` and the user-visible
 * `name` to cover the "I named my bot whatever I wanted" case.
 */
function matchesChannelKind(
  connection: Connection,
  channelKind: string,
): boolean {
  const kind = channelKind.toLowerCase();
  const pkg = (connection.package_id ?? "").toLowerCase();
  const name = (connection.name ?? "").toLowerCase();

  // Direct substring on package_id
  if (pkg.includes(kind)) return true;

  // Aliases on package_id
  if (kind === "telegram" && (pkg.includes(".tg") || pkg.includes("bot"))) {
    return true;
  }
  if (kind === "email" && (pkg.includes("smtp") || pkg.includes("mail"))) {
    return true;
  }

  // Last resort: match the user-facing connection name. A user who
  // creates a Telegram connection almost always includes "telegram"
  // in the name — using it as a signal is safer than an empty list.
  if (name.includes(kind)) return true;

  return false;
}

/**
 * Fetches the project's connections. When `channelKind` is provided,
 * the result is filtered client-side using `matchesChannelKind`.
 * `allConnections` is always returned so the caller can fall back to
 * the full list when the filter yields nothing.
 */
export function useConnections(
  channelKind: string | null = null,
): UseConnectionsResult {
  const query = useQuery({
    queryKey: connectionsQueryKey,
    queryFn: async ({ signal }) => {
      try {
        const response = await automationApi.connections.list({}, signal);
        return normalizeResponse(response);
      } catch (err) {
        // A brand-new project may have zero connections. Some API
        // versions return 404 rather than an empty list. Treat both
        // identically: an empty result, never an error banner.
        if (err instanceof AutomationApiError && err.status === 404) {
          return [];
        }
        throw err;
      }
    },
    staleTime: 30_000,
  });

  const allConnections = query.data ?? [];
  const connections = channelKind
    ? allConnections.filter((c) => matchesChannelKind(c, channelKind))
    : allConnections;

  return {
    connections,
    allConnections,
    isLoading: query.isLoading,
    isError: query.isError,
    error: (query.error as Error | null) ?? null,
    refetch: () => {
      void query.refetch();
    },
  };
}
