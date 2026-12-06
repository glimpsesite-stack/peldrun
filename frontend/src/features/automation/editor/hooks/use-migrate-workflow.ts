// frontend/src/features/automation/editor/hooks/use-migrate-workflow.ts

"use client";

/**
 * Two mutations used by the V1 → V2 migration flow.
 *
 *   useMigratePreview — POST /graph/migrate-preview
 *     Read-only. Returns the converted V2 graph without persisting.
 *     Used to populate the confirmation modal.
 *
 *   useMigrateCommit — POST /graph/migrate
 *     Creates a new V2 version and preserves the original V1 row.
 *     On success, replaces the cached graph so the banner disappears
 *     without a network round-trip.
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";

import { showToast } from "@/components/ui/ToastNotification";

import { graphApi, GraphApiError } from "../api/client";
import { editorKeys } from "../api/query-keys";
import type { WorkflowGraphResponse } from "../types";

export function useMigratePreview(automationId: string) {
  return useMutation<WorkflowGraphResponse, GraphApiError, void>({
    mutationFn: () => graphApi.migratePreview(automationId),
  });
}

export function useMigrateCommit(automationId: string) {
  const queryClient = useQueryClient();

  return useMutation<WorkflowGraphResponse, GraphApiError, void>({
    mutationFn: () => graphApi.migrate(automationId),

    onSuccess: (data) => {
      // Replace the cache entry with the freshly-created V2 version:
      //   * `is_v1_migrated` is now false → banner unmounts.
      //   * `version` is bumped → version badge updates.
      //   * Any other observer (launcher) sees the change too.
      queryClient.setQueryData(
        editorKeys.graph.byAutomation(automationId),
        data,
      );

      showToast.success(
        "Migrated to V2",
        `Version v${data.version} created. The original V1 version is preserved but not active.`,
      );
    },

    onError: (error) => {
      showToast.error(
        "Migration failed",
        error.message || "Unknown error",
      );
    },
  });
}
