// frontend/src/features/automation/editor/components/GraphEditorSection.tsx

"use client";

/**
 * Self-contained adapter between the automation edit page and the
 * pure `GraphWorkflowEditor` component.
 *
 * Responsibilities
 * ----------------
 *   * Fetch `GET /workflows/{id}/graph` via React Query.
 *   * Translate the backend's 404 (no graph yet) into `graph = null`
 *     — the editor then renders an empty canvas instead of an error.
 *   * Provide a fixed-height container so the canvas has room to
 *     render. The parent page has no height constraints of its own.
 *
 * Why a separate file?
 * --------------------
 * `GraphWorkflowEditor` is deliberately pure (props-only, no fetch)
 * so it can be dropped into tests or alternate routes without a
 * QueryClient. The page, meanwhile, already owns several queries
 * (automation, workflow, etc.) and should not grow a sixth one
 * inline. This wrapper keeps both concerns in the right place.
 */

import { useQuery } from "@tanstack/react-query";

import { graphApi, GraphApiError } from "../api/client";
import { editorKeys } from "../api/query-keys";
import { GraphWorkflowEditor } from "./GraphWorkflowEditor";
import { MigrationBanner } from "./MigrationBanner";

export interface GraphEditorSectionProps {
  automationId: string;
  /** Optional fixed height. Defaults to 70vh with a 560px floor. */
  heightClassName?: string;
}

export function GraphEditorSection({
  automationId,
  heightClassName = "h-[70vh] min-h-[560px]",
}: GraphEditorSectionProps) {
  const query = useQuery({
    queryKey: editorKeys.graph.byAutomation(automationId),
    queryFn: ({ signal }) => graphApi.get(automationId, undefined, signal),
    // A fresh automation has no graph row — 404 is not an error.
    retry: (failureCount, error) => {
      if (error instanceof GraphApiError && error.status === 404) {
        return false;
      }
      return failureCount < 2;
    },
  });

  // 404 → empty canvas. Any other failure → surface the error.
  const isNotFound =
    query.error instanceof GraphApiError && query.error.status === 404;

  const error: Error | null =
    query.error && !isNotFound ? (query.error as Error) : null;

  const graph = query.data ?? null;

  return (
    <div className={`${heightClassName} w-full flex flex-col`}>
      {graph?.is_v1_migrated && (
        <MigrationBanner automationId={automationId} />
      )}
      <div className="flex-1 min-h-0">
        <GraphWorkflowEditor
          automationId={automationId}
          graph={graph}
          loading={query.isLoading}
          error={error}
        />
      </div>
    </div>
  );
}
