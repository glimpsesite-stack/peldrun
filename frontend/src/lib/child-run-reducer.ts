// frontend/src/lib/child-run-reducer.ts
import type { ChildEvent, ChildRunState } from "./types";

/**
 * Reducer for events emitted INSIDE a delegated child run.
 *
 * ## Why this is separate from `stream-reducer.ts`
 *
 * The parent reducer (`stream-reducer.ts`) models a flat timeline with
 * full `StepGroup` / `ToolPair` semantics — it knows about streaming,
 * retries, artifacts, approvals, and image outputs. Reusing it for
 * every child would force us to build a throwaway `RunState` per child
 * and discard most of it, while ALSO leaking parent-only logic (retry
 * sentinels, image dedup) into a context where it does not apply.
 *
 * Instead, `applyChildEvent` maintains a compact `ChildEvent[]` per
 * child — just enough to render a live lane without paying the parent
 * reducer's full cost. The parent reducer delegates here whenever an
 * incoming SSE envelope carries a `child_run_id` in its metadata.
 *
 * ## Purity
 *
 * Both functions are pure: no I/O, no `Date.now()` outside `now`
 * (which the caller could inject for tests), no mutation of `prev`.
 * The returned record is always a new object if a change occurred;
 * unchanged state returns the SAME reference so React's `===` check
 * short-circuits the re-render.
 */

type ChildRuns = Record<string, ChildRunState>;

/** Hard cap on stored events per child. Bounds memory for runaway tools. */
const MAX_CHILD_EVENTS = 300;

/** Hard cap on accumulated `liveOutput` text per tool event. */
const MAX_LIVE_OUTPUT_CHARS = 8_000;

/** Hard cap on the `output` snapshot captured from observation. */
const MAX_OBSERVATION_CHARS = 4_000;

/**
 * Lifecycle event names that describe the CHILD itself, not its
 * activity. These MUST keep flowing to the parent reducer so the
 * `childRuns` record itself is created / finalized. They are NEVER
 * routed through `applyChildEvent`.
 */
const LIFECYCLE_TYPES = new Set([
  "child_run_started",
  "child_run_completed",
  "child_run_failed",
  "child_run_cancelled",
]);

/**
 * Event family prefixes that belong to the PARENT timeline even when
 * they carry a `child_run_id`. Approvals are a parent-level concern;
 * artifacts are displayed in the parent workspace tree.
 */
const EXCLUDED_PREFIXES = ["approval_", "artifact_"];

/**
 * True when the event was produced inside a delegated child run and
 * must be processed by `applyChildEvent` instead of the parent's
 * `switch (event.type)`.
 *
 * The check is defense-in-depth: even a misbehaving backend that
 * emits a `child_run_id` on a lifecycle or approval event will still
 * be routed to the parent (the only place that knows how to handle
 * it). That gives the parent reducer full control over routing
 * semantics without needing to know which child events exist.
 */
/** Resolve the child run id from the envelope, wherever the transport placed it. */
export function getChildRunId(
  envelope: { data?: Record<string, any>; metadata?: Record<string, any> } | null | undefined,
): string {
  return String(envelope?.metadata?.child_run_id || envelope?.data?.child_run_id || "");
}

export function isChildRoutedEvent(
  eventType: string,
  envelope: { data?: Record<string, any>; metadata?: Record<string, any> } | null | undefined,
): boolean {
  if (!getChildRunId(envelope)) return false;
  if (LIFECYCLE_TYPES.has(eventType)) return false;
  return !EXCLUDED_PREFIXES.some((p) => eventType.startsWith(p));
}

/**
 * Pick the first non-empty string from a list of candidate keys.
 * The backend has historically emitted the same logical field under
 * more than one name (`tool_call_id` vs `toolCallId`, `thought` vs
 * `content`); this helper normalizes without branching at every call.
 */
function firstString(
  data: Record<string, any> | undefined,
  keys: string[],
): string {
  if (!data) return "";
  for (const k of keys) {
    const v = data[k];
    if (typeof v === "string" && v.length > 0) return v;
  }
  return "";
}

/**
 * Parse tool arguments that may arrive as a JSON string, an object,
 * or `undefined`. Malformed JSON is preserved as `{ raw: <string> }`
 * so the UI can still show the user what the model emitted — silently
 * dropping the argument would be worse for debugging.
 */
function parseArgs(raw: unknown): Record<string, unknown> {
  if (raw === null || raw === undefined) return {};
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return typeof parsed === "object" && parsed !== null ? parsed : { value: parsed };
    } catch {
      return { raw };
    }
  }
  return typeof raw === "object" ? (raw as Record<string, unknown>) : { value: raw };
}

/**
 * Append text to the previous event when it shares the same kind and
 * step, otherwise start a new event. This keeps a streamed thought or
 * answer as ONE bubble instead of N bubbles — the historical SSE
 * stream emits one `chunk` event per token.
 */
function appendText(
  events: ChildEvent[],
  kind: "thought" | "chunk",
  step: number,
  text: string,
  now: number,
): void {
  const last = events[events.length - 1];
  if (last && last.kind === kind && last.step === step) {
    events[events.length - 1] = { ...last, text: (last.text || "") + text };
  } else {
    events.push({
      id: `${kind}_${step}_${now}_${events.length}`,
      kind,
      step,
      at: now,
      text,
    });
  }
}

/** In-place patch of the first tool event matching `toolCallId`. */
function patchTool(
  events: ChildEvent[],
  toolCallId: string,
  patch: Partial<ChildEvent>,
): void {
  const idx = events.findIndex(
    (e) => e.kind === "tool" && e.toolCallId === toolCallId,
  );
  if (idx !== -1) events[idx] = { ...events[idx], ...patch };
}

/**
 * Apply ONE child-routed SSE envelope to the child-run record.
 *
 * Returns the SAME reference when nothing changed (unrouted event,
 * unknown child, or an event the reducer chose to drop). Returns a NEW
 * record when the target child was updated.
 *
 * `now` is not parameterized — this function is called from reducers
 * that already timestamp each envelope. If deterministic timestamps
 * are ever needed in tests, thread `now` through the envelope instead.
 */
export function applyChildEvent(
  prev: ChildRuns | undefined,
  eventType: string,
  envelope: { data?: Record<string, any>; step?: number; metadata?: Record<string, any> } | null | undefined,
): ChildRuns {
  const all: ChildRuns = prev ?? {};
  const childId = getChildRunId(envelope);
  const child = childId ? all[childId] : undefined;
  if (!child) return all;

  const data = envelope?.data ?? {};
  const step = Number(envelope?.step ?? data.step ?? 1) || 1;
  const now = Date.now();
  const events: ChildEvent[] = child.events ? [...child.events] : [];
  let activity = child.activity;

  switch (eventType) {
    case "child_run_step":
    case "step_start": {
      events.push({
        id: `step_${step}_${now}`,
        kind: "step",
        step,
        at: now,
        text: `Step ${step}`,
      });
      activity = `Step ${step}`;
      break;
    }

    case "thought": {
      // Retry reset: drop the failed attempt's thoughts for this step,
      // then keep going. Returns a new record so React sees the change.
      if (data.reset === true) {
        return {
          ...all,
          [childId]: {
            ...child,
            events: (child.events || []).filter(
              (e) => !(e.kind === "thought" && e.step === step),
            ),
            activity: "Retrying",
            lastEventAt: now,
          },
        };
      }
      const text = firstString(data, ["thought", "content", "text", "delta"]);
      if (text) appendText(events, "thought", step, text, now);
      activity = "Thinking";
      break;
    }

    case "chunk": {
      if (data.reset === true) {
        return {
          ...all,
          [childId]: {
            ...child,
            events: (child.events || []).filter(
              (e) => !(e.kind === "chunk" && e.step === step),
            ),
            activity: "Retrying",
            lastEventAt: now,
          },
        };
      }
      const text = firstString(data, ["delta", "text", "content"]);
      if (text) appendText(events, "chunk", step, text, now);
      activity = "Writing";
      break;
    }

    case "tool_call":
    case "tool_called":
    case "tool_retry": {
      const toolCallId = String(
        data.tool_call_id || data.toolCallId || `tc_${step}_${now}`,
      );
      const toolName = String(
        data.tool_name || data.toolName || data.tool || "tool",
      );
      const existing = events.findIndex(
        (e) => e.kind === "tool" && e.toolCallId === toolCallId,
      );
      const entry: ChildEvent = {
        id: `tool_${toolCallId}`,
        kind: "tool",
        step,
        at: now,
        toolCallId,
        toolName,
        args: parseArgs(data.arguments ?? data.args),
        status: "running",
        liveOutput: "",
      };
      if (existing === -1) events.push(entry);
      else events[existing] = { ...events[existing], ...entry };
      activity = `Running ${toolName}`;
      break;
    }

    case "tool_output": {
      const toolCallId = String(data.tool_call_id || data.toolCallId || "");
      const chunk = String(data.chunk || "");
      if (!toolCallId || !chunk) return all;
      const current = events.find(
        (e) => e.kind === "tool" && e.toolCallId === toolCallId,
      );
      if (!current) return all;
      const merged = ((current.liveOutput || "") + chunk).slice(
        -MAX_LIVE_OUTPUT_CHARS,
      );
      patchTool(events, toolCallId, { liveOutput: merged });
      break;
    }

    case "observation": {
      const toolCallId = String(data.tool_call_id || data.toolCallId || "");
      if (!toolCallId) return all;
      const failed = Boolean(data.is_error || data.isError);
      const raw = data.output;
      const output =
        typeof raw === "string" ? raw : JSON.stringify(raw ?? "");
      patchTool(events, toolCallId, {
        status: failed ? "failed" : "completed",
        output: output.slice(0, MAX_OBSERVATION_CHARS),
      });
      activity = "Reviewing result";
      break;
    }

    case "error": {
      events.push({
        id: `err_${now}`,
        kind: "error",
        step,
        at: now,
        text: String(data.message || data.error || "Error"),
      });
      activity = "Error";
      break;
    }

    default:
      return all;
  }

  const trimmed =
    events.length > MAX_CHILD_EVENTS
      ? events.slice(-MAX_CHILD_EVENTS)
      : events;

  return {
    ...all,
    [childId]: { ...child, events: trimmed, activity, lastEventAt: now },
  };
}
