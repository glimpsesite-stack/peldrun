// frontend/src/features/automation/editor/components/WorkflowEditorLauncher.tsx

"use client";

/**
 * Card shown on the automation edit page in place of the inline
 * editor. Clicking the primary CTA navigates to the dedicated
 * full-screen editor route at `/automations/{id}/workflow`.
 *
 * Why a launcher instead of an inline editor?
 * -------------------------------------------
 * A workflow graph needs every available pixel — a 900px column
 * inside a metadata form is not enough to drag, zoom, and debug.
 * Moving it to its own route also keeps the edit page short and
 * focused on metadata, and gives the editor an unambiguous URL
 * users can bookmark or share.
 *
 * The card shows a summary of what the user will find (node and
 * edge counts, current version) so they know whether the workflow
 * is empty or has content before committing to the full-screen view.
 */

import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  ArrowRight,
  Loader2,
  Plus,
  Workflow,
} from "lucide-react";
import { useRouter } from "next/navigation";

import { Button } from "@/components/ui/button";
import { graphApi, GraphApiError } from "../api/client";
import { editorKeys } from "../api/query-keys";

export interface WorkflowEditorLauncherProps {
  automationId: string;
}

export function WorkflowEditorLauncher({
  automationId,
}: WorkflowEditorLauncherProps) {
  const router = useRouter();
  const editorHref = `/automations/${automationId}/workflow`;

  const query = useQuery({
    queryKey: editorKeys.graph.byAutomation(automationId),
    queryFn: ({ signal }) => graphApi.get(automationId, undefined, signal),
    retry: (failureCount, error) => {
      if (error instanceof GraphApiError && error.status === 404) {
        return false;
      }
      return failureCount < 2;
    },
  });

  const isNotFound =
    query.error instanceof GraphApiError && query.error.status === 404;

  // True when the loaded graph came from an auto-converted V1
  // workflow. Shown as a badge and used to adapt the CTA text.
  const isV1 = query.data?.is_v1_migrated === true;

  // Real failure (auth, 500, network) — show error state.
  if (query.error && !isNotFound) {
    return (
      <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-6">
        <div className="flex items-start gap-3">
          <AlertCircle className="text-destructive shrink-0 mt-0.5" size={18} />
          <div>
            <div className="font-semibold text-destructive">
              Failed to load workflow
            </div>
            <p className="text-sm text-muted-foreground mt-1">
              {query.error.message || "Unknown error"}
            </p>
          </div>
        </div>
      </div>
    );
  }

  const isLoading = query.isLoading;
  const hasGraph = Boolean(query.data);
  const nodeCount = query.data?.nodes?.length ?? 0;
  const edgeCount = query.data?.edges?.length ?? 0;
  const version = query.data?.version;

  return (
    <div className="rounded-lg border border-border bg-card p-6">
      <div className="flex items-start gap-4">
        <div className="rounded-lg bg-primary/10 p-2.5 shrink-0">
          <Workflow className="text-primary" size={22} />
        </div>

        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h3 className="text-base font-semibold text-foreground">
              Visual Workflow Editor
            </h3>
            {isV1 && (
              <span
                className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-700 dark:text-amber-300 font-medium"
                title="Legacy workflow — will prompt migration on open"
              >
                V1 format
              </span>
            )}
          </div>
          <p className="text-sm text-muted-foreground mt-1">
            {hasGraph
              ? "Drag nodes, connect them, and build your workflow visually."
              : "Start building your workflow with drag-and-drop."}
          </p>

          {isLoading ? (
            <div className="flex items-center gap-2 mt-3 text-xs text-muted-foreground">
              <Loader2 size={12} className="animate-spin" />
              Loading workflow…
            </div>
          ) : hasGraph ? (
            <div className="flex items-center gap-3 mt-3 text-xs text-muted-foreground">
              <span>
                <span className="font-semibold text-foreground">
                  {nodeCount}
                </span>{" "}
                {nodeCount === 1 ? "node" : "nodes"}
              </span>
              <span className="text-border">·</span>
              <span>
                <span className="font-semibold text-foreground">
                  {edgeCount}
                </span>{" "}
                {edgeCount === 1 ? "edge" : "edges"}
              </span>
              {typeof version === "number" && (
                <>
                  <span className="text-border">·</span>
                  <span>
                    version{" "}
                    <span className="font-mono font-semibold text-foreground">
                      v{version}
                    </span>
                  </span>
                </>
              )}
            </div>
          ) : (
            <div className="mt-3 text-xs text-muted-foreground">
              No workflow saved yet — open the editor to create one.
            </div>
          )}
        </div>
      </div>

      <div className="mt-5 flex items-center gap-2">
        <Button
          onClick={() => router.push(editorHref)}
          className="gap-1.5"
        >
          {isV1 ? (
            <>
              Migrate & Open Editor
              <ArrowRight size={13} />
            </>
          ) : hasGraph ? (
            <>
              Open Full-Screen Editor
              <ArrowRight size={13} />
            </>
          ) : (
            <>
              <Plus size={13} />
              Create Workflow
            </>
          )}
        </Button>
      </div>
    </div>
  );
}
