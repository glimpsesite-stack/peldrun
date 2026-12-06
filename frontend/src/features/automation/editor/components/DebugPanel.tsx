// frontend/src/features/automation/editor/components/DebugPanel.tsx

"use client";

/**
 * Detail view for a single node's execution result.
 *
 * Shows:
 *   * status badge + attempt count
 *   * selected output handles (e.g. `["true"]` for a condition)
 *   * error payload (red, monospaced)
 *   * output payload (grey, monospaced, scrollable)
 *
 * Everything is read-only — this is a diagnostic panel, not an
 * editing surface. Any changes must be made through the config panel
 * on the right of the canvas.
 */

import { AlertCircle, Info, PlayCircle } from "lucide-react";

import { useExecutionStore } from "../store/execution-store";

export function DebugPanel() {
  const selectedNodeId = useExecutionStore((s) => s.selectedNodeId);
  const state = useExecutionStore((s) =>
    s.selectedNodeId ? s.nodeStates[s.selectedNodeId] : null,
  );

  if (!selectedNodeId) {
    return (
      <div className="h-full flex items-center justify-center text-xs text-muted-foreground">
        <div className="flex flex-col items-center gap-2 px-4 text-center">
          <Info size={14} />
          <span>Select a node to inspect its execution.</span>
        </div>
      </div>
    );
  }

  if (!state) {
    return (
      <div className="h-full flex items-center justify-center text-xs text-muted-foreground">
        <div className="flex flex-col items-center gap-2 px-4 text-center">
          <PlayCircle size={14} />
          <span>
            Node <span className="font-mono">{selectedNodeId}</span> has
            not executed yet.
          </span>
        </div>
      </div>
    );
  }

  const isError = state.status === "failed";
  const isSkipped = state.status === "skipped";

  return (
    <div className="h-full overflow-y-auto p-3 space-y-3 text-xs">
      <Section title="Status">
        <div className="flex items-center gap-2">
          <span
            className={`font-mono font-semibold ${
              isError
                ? "text-destructive"
                : isSkipped
                  ? "text-muted-foreground"
                  : "text-emerald-600 dark:text-emerald-400"
            }`}
          >
            {state.status}
          </span>
          {state.attempt > 0 && (
            <span className="text-[10px] text-muted-foreground">
              attempt #{state.attempt}
            </span>
          )}
        </div>
      </Section>

      {state.selected_outputs.length > 0 && (
        <Section title="Selected Outputs">
          <div className="flex flex-wrap gap-1">
            {state.selected_outputs.map((output) => (
              <span
                key={output}
                className="px-1.5 py-0.5 bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 rounded font-mono text-[10px]"
              >
                {output}
              </span>
            ))}
          </div>
        </Section>
      )}

      {state.error && (
        <Section title="Error" tone="error">
          <div className="flex items-start gap-1.5 rounded border border-destructive/30 bg-destructive/5 p-2">
            <AlertCircle
              size={11}
              className="text-destructive shrink-0 mt-0.5"
            />
            <pre className="flex-1 whitespace-pre-wrap break-words font-mono text-[10px] text-destructive">
              {JSON.stringify(state.error, null, 2)}
            </pre>
          </div>
        </Section>
      )}

      {state.output && (
        <Section title="Output">
          <pre className="whitespace-pre-wrap break-words font-mono text-[10px] bg-muted/50 rounded p-2 max-h-72 overflow-auto">
            {JSON.stringify(state.output, null, 2)}
          </pre>
        </Section>
      )}

      {!state.error && !state.output && !isSkipped && (
        <Section title="Output">
          <div className="text-[10px] text-muted-foreground italic">
            Node produced no output object.
          </div>
        </Section>
      )}
    </div>
  );
}

function Section({
  title,
  tone,
  children,
}: {
  title: string;
  tone?: "error";
  children: React.ReactNode;
}) {
  return (
    <div>
      <div
        className={`text-[10px] font-semibold uppercase tracking-wide mb-1 ${
          tone === "error" ? "text-destructive" : "text-muted-foreground"
        }`}
      >
        {title}
      </div>
      {children}
    </div>
  );
}
