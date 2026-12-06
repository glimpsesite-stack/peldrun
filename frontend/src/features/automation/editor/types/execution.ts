// frontend/src/features/automation/editor/types/execution.ts

/**
 * Run execution types — used by the execution monitor and the SSE
 * stream. Values mirror `GET /runs/{run_id}/state` and the payloads
 * emitted on `GET /runs/{run_id}/events`.
 */

import type { ValidationFinding } from "./validation";

export type NodeStatus =
  | "pending"
  | "ready"
  | "running"
  | "succeeded"
  | "failed"
  | "skipped";

export type EdgeStatus = "pending" | "activated" | "not_activated";

export type RunLifecycle =
  | "running"
  | "succeeded"
  | "failed"
  | "stalled"
  | "cancelled";

export interface NodeState {
  status: NodeStatus;
  /** 1-indexed attempt counter. `0` means the node was skipped. */
  attempt: number;
  output: Record<string, unknown> | null;
  /** Output handles activated by this node (e.g. `["true"]`). */
  selected_outputs: string[];
  error: Record<string, unknown> | null;
}

export interface RunState {
  run_id: string;
  graph_id: string;
  lifecycle: RunLifecycle;
  failure_reason: Record<string, unknown> | null;
  node_states: Record<string, NodeState>;
  edge_status: Record<string, EdgeStatus>;
  created_at: string;
  updated_at: string;
}

/**
 * Result of `POST /workflows/{id}/test`. `status` distinguishes
 * `succeeded`/`failed` from `validation_failed` (which means the
 * graph was rejected before execution began).
 */
export interface TestResponse {
  status: string;
  lifecycle: string | null;
  failure_reason: Record<string, unknown> | null;
  run_id: string | null;
  node_states: Record<string, NodeState>;
  findings: ValidationFinding[];
}

// ── SSE event payloads ─────────────────────────────────────────────
// The first event on a new connection is always `snapshot`. All later
// events are deltas keyed by node id or by run lifecycle field.

export type SSEEventSnapshot = RunState;

export interface SSEEventNodeStatus {
  node_id: string;
  status: NodeStatus;
  attempt: number;
  timestamp: string;
}

export interface SSEEventRunLifecycle {
  lifecycle: RunLifecycle;
  failure_reason: Record<string, unknown> | null;
  timestamp: string;
}

export interface SSEEventNotFound {
  run_id: string;
}

/**
 * Named event map for `EventSource.addEventListener`. The empty object
 * for `end` matches the backend which sends `{}` on stream close.
 */
export interface SSEEventMap {
  snapshot: SSEEventSnapshot;
  node_status: SSEEventNodeStatus;
  run_lifecycle: SSEEventRunLifecycle;
  end: Record<string, never>;
  not_found: SSEEventNotFound;
}
