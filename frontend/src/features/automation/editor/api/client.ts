// frontend/src/features/automation/editor/api/client.ts

/**
 * Typed HTTP client for the Automation V2 API.
 *
 * Every call goes through `/api/automation/v2/*`. The Next.js rewrite
 * (same as V1) forwards that to `PELDRUN_BACKEND_URL`.
 *
 * Design
 * ------
 *   * `request<T>()` is the only function that touches `fetch`.
 *   * Every operation returns a fully typed promise.
 *   * Failures surface as `GraphApiError` (status + parsed detail),
 *     never as a generic `Error`.
 *   * The SSE endpoint is exposed as a factory, not a promise — it
 *     returns a live `EventSource` that the caller owns and closes.
 *
 * Do NOT call `fetch` directly from components or hooks. Use this
 * module, or a React Query hook built on top of it.
 */

import type {
  NodeDefinition,
  NodeListResponse,
  ValidateResponse,
  WorkflowGraph,
  WorkflowGraphResponse,
  RunState,
  TestResponse,
} from "../types";

const BASE = "/api/automation/v2";

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

export interface GraphApiErrorDetail {
  error?: string;
  message?: string;
  findings?: unknown;
  extra?: unknown;
  [key: string]: unknown;
}

export class GraphApiError extends Error {
  public readonly status: number;
  public readonly detail: GraphApiErrorDetail | null;
  public readonly raw: unknown;

  constructor(status: number, raw: unknown) {
    super(extractMessage(status, raw));
    this.name = "GraphApiError";
    this.status = status;
    this.raw = raw;
    this.detail = asDetail(raw);
  }
}

function asDetail(raw: unknown): GraphApiErrorDetail | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (obj.detail && typeof obj.detail === "object") {
    return obj.detail as GraphApiErrorDetail;
  }
  return obj as GraphApiErrorDetail;
}

function extractMessage(status: number, raw: unknown): string {
  const detail = asDetail(raw);
  if (detail?.message) return detail.message;
  if (detail?.error) return detail.error;
  if (typeof raw === "string") return raw;
  return `Request failed with status ${status}`;
}

// ---------------------------------------------------------------------------
// Request plumbing
// ---------------------------------------------------------------------------

function qs(params?: object): string {
  if (!params) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    search.set(key, String(value));
  }
  const s = search.toString();
  return s ? `?${s}` : "";
}

async function request<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Accept")) headers.set("Accept", "application/json");
  if (init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(`${BASE}/${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new GraphApiError(response.status, body);
  }

  if (response.status === 204 || response.status === 205) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

// ---------------------------------------------------------------------------
// Node catalog
// ---------------------------------------------------------------------------

export interface NodeListQuery {
  category?: string;
  latest_only?: boolean;
}

// ---------------------------------------------------------------------------
// Publish types
// ---------------------------------------------------------------------------

export interface PublishResponse {
  automation_id: string;
  published_version: number;
  previous_version: number;
  /** ISO 8601 timestamp of the moment the version became active. */
  published_at: string;
}

export interface PublishStatusResponse {
  automation_id: string;
  /** Version triggers will execute. `null` for a brand-new automation. */
  active_version: number | null;
  /** Newest saved version, or `null` if nothing has been saved yet. */
  latest_version: number | null;
  /** True when `active_version === latest_version`. */
  is_published: boolean;
}

export const nodeCatalogApi = {
  list: (params: NodeListQuery = {}, signal?: AbortSignal) =>
    request<NodeListResponse>(`nodes${qs(params)}`, { signal }),

  get: (typeId: string, version?: number, signal?: AbortSignal) =>
    request<NodeDefinition>(
      `nodes/${encodeURIComponent(typeId)}${qs({ version })}`,
      { signal },
    ),

  categories: (signal?: AbortSignal) =>
    request<{ categories: string[] }>("nodes/categories", { signal }),
};

// ---------------------------------------------------------------------------
// Workflow graph
// ---------------------------------------------------------------------------

export const graphApi = {
  get: (automationId: string, version?: number, signal?: AbortSignal) =>
    request<WorkflowGraphResponse>(
      `workflows/${encodeURIComponent(automationId)}/graph${qs({ version })}`,
      { signal },
    ),

  save: (
    automationId: string,
    graph: WorkflowGraph,
    actor = "operator",
    signal?: AbortSignal,
  ) =>
    request<WorkflowGraphResponse>(
      `workflows/${encodeURIComponent(automationId)}/graph${qs({ actor })}`,
      {
        method: "PUT",
        body: JSON.stringify(graph),
        signal,
      },
    ),

  validate: (
    automationId: string,
    graph: WorkflowGraph,
    signal?: AbortSignal,
  ) =>
    request<ValidateResponse>(
      `workflows/${encodeURIComponent(automationId)}/validate`,
      {
        method: "POST",
        body: JSON.stringify(graph),
        signal,
      },
    ),

  test: (
    automationId: string,
    graph: WorkflowGraph,
    inputData: Record<string, unknown> = {},
    timeoutSeconds = 60,
    signal?: AbortSignal,
  ) =>
    request<TestResponse>(
      `workflows/${encodeURIComponent(automationId)}/test`,
      {
        method: "POST",
        body: JSON.stringify({
          graph,
          input_data: inputData,
          timeout_seconds: timeoutSeconds,
        }),
        signal,
      },
    ),

  migratePreview: (
    automationId: string,
    version?: number,
    signal?: AbortSignal,
  ) =>
    request<WorkflowGraphResponse>(
      `workflows/${encodeURIComponent(automationId)}/graph/migrate-preview${qs({ version })}`,
      { method: "POST", signal },
    ),

  migrate: (automationId: string, version?: number, signal?: AbortSignal) =>
    request<WorkflowGraphResponse>(
      `workflows/${encodeURIComponent(automationId)}/graph/migrate${qs({ version })}`,
      { method: "POST", signal },
    ),

  /**
   * Promote a workflow version to active. Passing `undefined` for
   * `targetVersion` publishes the latest saved version, which is
   * what the editor's "Activate" button does.
   */
  publish: (
    automationId: string,
    targetVersion?: number,
    expectedRevision?: number,
    signal?: AbortSignal,
  ) =>
    request<PublishResponse>(
      `workflows/${encodeURIComponent(automationId)}/publish${qs({
        target_version: targetVersion,
        expected_revision: expectedRevision,
      })}`,
      { method: "POST", signal },
    ),

  publishStatus: (automationId: string, signal?: AbortSignal) =>
    request<PublishStatusResponse>(
      `workflows/${encodeURIComponent(automationId)}/publish-status`,
      { signal },
    ),
};

// ---------------------------------------------------------------------------
// Runs / execution
// ---------------------------------------------------------------------------

export const runsApi = {
  getState: (runId: string, signal?: AbortSignal) =>
    request<RunState>(`runs/${encodeURIComponent(runId)}/state`, { signal }),

  cancel: (runId: string, signal?: AbortSignal) =>
    request<{
      run_id: string;
      previous_status: string;
      new_status: string;
      message: string;
    }>(`runs/${encodeURIComponent(runId)}/cancel`, {
      method: "POST",
      signal,
    }),

  /**
   * Opens the SSE stream for a run. The caller is responsible for
   * closing the returned EventSource on unmount.
   *
   * NOTE: the backend polls internally at ~500 ms — do not expect
   * sub-100 ms latency. The first event on any successful connection
   * is always `snapshot`, so reconnect flows simply replay state.
   */
  streamEvents: (runId: string): EventSource =>
    new EventSource(`${BASE}/runs/${encodeURIComponent(runId)}/events`),
};

// ---------------------------------------------------------------------------
// Aggregate export
// ---------------------------------------------------------------------------

export const automationV2Api = {
  nodes: nodeCatalogApi,
  graph: graphApi,
  runs: runsApi,
} as const;

export type AutomationV2Api = typeof automationV2Api;
