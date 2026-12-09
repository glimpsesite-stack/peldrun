// frontend/src/app/automations/[id]/workflow/page.tsx

"use client";

/**
 * Full-screen workflow editor route.
 *
 * Modes
 * -----
 *   1. Manual editing: `/automations/{id}/workflow`
 *   2. Watching a live run: `/automations/{id}/workflow?run={run_id}`
 *
 * The two modes share the same page — when `?run=` is present, we
 * subscribe to that run's SSE stream and the execution store
 * populates node and edge decorations on the canvas. Opening the
 * execution panel happens automatically as the first `snapshot`
 * event arrives.
 *
 * Layout strategy
 * ---------------
 * The root layout may contain an app header, sidebar, or padding.
 * Rather than relying on parent layouts to hide themselves for this
 * route, we use `fixed inset-0` — the page overlays the whole
 * viewport regardless of where it renders in the tree. Local
 * reasoning, no cross-app coordination.
 *
 * Suspense boundary
 * -----------------
 * `useSearchParams` requires a Suspense ancestor in Next 15+. The
 * outer component supplies one and delegates the real work to
 * `EditorContent`, which is where the hook is actually called.
 */

import { Suspense, useCallback, useEffect } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";


import {
  Activity,
  ArrowLeft,
  Maximize2,
  Minimize2,
  Zap,
} from "lucide-react";

import { Button } from "@/components/ui/button";
import { graphApi, GraphApiError } from "@/features/automation/editor/api/client";
import { editorKeys } from "@/features/automation/editor/api/query-keys";
import { GraphWorkflowEditor } from "@/features/automation/editor/components/GraphWorkflowEditor";
import { useEditorStore } from "@/features/automation/editor/store/editor-store";
import { useFullscreen } from "@/features/automation/editor/hooks/use-fullscreen";
import { useWatchRun } from "@/features/automation/editor/hooks/use-watch-run";

export default function FullscreenWorkflowEditorPage() {
  return (
    <Suspense
      fallback={
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-background text-sm text-muted-foreground">
          Loading editor…
        </div>
      }
    >
      <EditorContent />
    </Suspense>
  );
}

function EditorContent() {
  const params = useParams();
  const router = useRouter();
  const searchParams = useSearchParams();
  const automationId = params.id as string;
  const watchedRunId = searchParams.get("run");

  const { isFullscreen, toggle, isSupported } = useFullscreen();

  // Watch a live run if the URL carries `?run=abc123`. Passing null
  // is a no-op — the editor behaves identically for manual editing.
  // The hook writes into the execution store, which drives the node
  // and edge decorations on the canvas.
  useWatchRun(watchedRunId);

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

  const error: Error | null =
    query.error && !isNotFound ? (query.error as Error) : null;

  const graph = query.data ?? null;

  // The editor store is a Zustand singleton shared across automations.
  // Without an explicit reset, navigating from one automation's
  // workflow to another's leaves the previous nodes/edges in memory.
  // Two failure modes result:
  //
  //   1. New automation has no workflow yet (404). `graph` stays
  //      null forever, so `GraphWorkflowEditor` never calls
  //      `setGraph` — the canvas displays the PREVIOUS automation's
  //      workflow under the NEW automation's URL.
  //
  //   2. Slow load of the new graph. During the fetch window the
  //      store still holds the previous automation's nodes, which
  //      the canvas renders as if they belonged to the current one.
  //


  // We reset the store on every automationId change, before the new

  // Triggers (Telegram, schedule, webhook) live on the automation
  // entity, not inside the graph. Users coming from n8n/Zapier
  // expect a "Telegram Trigger" node inside the canvas; this link
  // bridges that mental model by taking them to where triggers are
  // actually configured. The `#triggers` fragment is a hint for the
  // edit page to scroll to the relevant section — it degrades to a
  // no-op if that anchor does not exist yet.
  const triggersHref = `/automations/${automationId}/edit#triggers`;

  const handleClose = useCallback(() => {
    // Prefer `back()` so the user lands on whatever they came from
    // (usually the edit page). Fall back to the edit URL for direct
    // navigation (bookmark, shared link, refresh).
    if (typeof window !== "undefined" && window.history.length > 1) {
      router.back();
    } else {
      router.push(`/automations/${automationId}/edit`);
    }
  }, [router, automationId]);

  return (
    <div className="fixed inset-0 z-50 flex flex-col bg-background">
      {/* Top bar */}
      <header className="h-12 shrink-0 border-b border-border bg-background flex items-center gap-2 px-3">
        <Button
          variant="ghost"
          size="sm"
          onClick={handleClose}
          className="gap-1.5"
        >
          <ArrowLeft size={14} />
          Back
        </Button>

        <div className="h-5 w-px bg-border mx-1" />

        <div className="flex-1 min-w-0">
          <div className="text-sm font-semibold text-foreground truncate flex items-center gap-2">
            Workflow Editor
            {watchedRunId && (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-blue-500/20 text-blue-700 dark:text-blue-300 font-mono inline-flex items-center gap-1">
                <Activity size={9} />
                Watching {watchedRunId.slice(0, 8)}
              </span>
            )}
            {!watchedRunId && (
              <Link
                href={triggersHref}
                className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/25 hover:text-amber-800 dark:hover:text-amber-200 font-medium inline-flex items-center gap-1 transition-colors"
                title="Triggers (Telegram, schedule, webhook) are configured in the automation settings. Click to open them."
              >
                <Zap size={9} />
                Add Trigger
              </Link>
            )}
          </div>
          {graph && (
            <div className="text-[11px] text-muted-foreground">
              {graph.nodes.length} nodes · {graph.edges.length} edges
              {typeof graph.version === "number" && (
                <> · v{graph.version}</>
              )}
            </div>
          )}
        </div>

        {isSupported && (
          <Button
            variant="ghost"
            size="sm"
            onClick={toggle}
            title={isFullscreen ? "Exit fullscreen" : "Enter fullscreen"}
            className="gap-1.5"
          >
            {isFullscreen ? (
              <Minimize2 size={14} />
            ) : (
              <Maximize2 size={14} />
            )}
            <span className="hidden sm:inline">
              {isFullscreen ? "Exit Fullscreen" : "Fullscreen"}
            </span>
          </Button>
        )}
      </header>

      {/* Editor fills the remaining height */}
      <div className="flex-1 min-h-0 overflow-hidden">
        <GraphWorkflowEditor
          // Force a full remount when the automation changes. This
          // resets any internal state in the editor component
          // (`initialized` flags, autosave timers, viewport caches)
          // that would otherwise survive a route change and cause
          // cross-automation leakage.
          key={automationId}
          automationId={automationId}
          graph={graph}
          loading={query.isLoading}
          error={error}
        />
      </div>
    </div>
  );
}
