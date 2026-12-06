// frontend/src/features/automation/editor/hooks/use-publish-status.ts

"use client";

/**
 * Query hook for `GET /workflows/{id}/publish-status`.
 *
 * Returns the active version (what triggers currently execute) and
 * the latest saved version (what the user just drafted). When the
 * two differ, the editor shows an "Activate" action — the draft is
 * not what the automation runs yet.
 *
 * Graceful degradation
 * --------------------
 * If the backend returns 404 (endpoint not deployed yet), we treat
 * it as "publish metadata unavailable" rather than an error. Callers
 * use `isSupported` to hide the Activate button and fall back to the
 * plain version label — the editor remains fully functional.
 */

import { useQuery } from "@tanstack/react-query";

import {
  graphApi,
  GraphApiError,
  type PublishStatusResponse,
} from "../api/client";
import { editorKeys } from "../api/query-keys";

export interface UsePublishStatusResult {
  status: PublishStatusResponse | null;
  isLoading: boolean;
  isError: boolean;
  error: Error | null;
  /**
   * `false` when the backend does not expose publish-status (404).
   * Callers use this to hide the Activate button and skip badge
   * rendering that would otherwise show stale or undefined data.
   */
  isSupported: boolean;
  refetch: () => void;
}

export function usePublishStatus(
  automationId: string,
): UsePublishStatusResult {
  const query = useQuery({
    queryKey: editorKeys.publishStatus.byAutomation(automationId),
    queryFn: async ({ signal }): Promise<PublishStatusResponse | null> => {
      try {
        return await graphApi.publishStatus(automationId, signal);
      } catch (err) {
        if (err instanceof GraphApiError && err.status === 404) {
          // Endpoint missing OR automation missing. The editor is
          // already gated on a valid graph query, so if we got
          // here the automation exists — treat this as "publish
          // metadata not available on this deployment".
          return null;
        }
        throw err;
      }
    },
    // Refresh on window focus and every 15 s. After a save or an
    // activate, the mutation invalidates this key explicitly, so
    // the interval is just a safety net for background tabs.
    staleTime: 15_000,
    retry: 1,
  });

  // When `query.data === null` and the query succeeded, the
  // endpoint returned 404 — not supported.
  const notSupported =
    query.isSuccess && query.data === null;

  return {
    status: query.data ?? null,
    isLoading: query.isLoading,
    isError: query.isError && !notSupported,
    error: (query.error as Error | null) ?? null,
    isSupported: !notSupported,
    refetch: () => {
      void query.refetch();
    },
  };
}
