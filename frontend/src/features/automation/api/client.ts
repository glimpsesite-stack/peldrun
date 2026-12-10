// frontend/src/features/automation/api/client.ts

/**
 * Typed HTTP client for the automation backend.
 *
 * Every call goes through `/api/automation/v1/*` — a same-origin
 * URL. The Next.js rewrite in `next.config.mjs` forwards that to
 * `PELDRUN_BACKEND_URL` (default `http://127.0.0.1:8088`). No env
 * var or user configuration is required for a local install.
 *
 * Design
 * ------
 *   * `request<T>()` is the only function that touches `fetch`.
 *   * Every operation returns a fully typed promise.
 *   * Failures surface as `AutomationApiError` (status + parsed
 *     `detail`), never as a generic `Error`.
 *   * `Idempotency-Key` is opt-in per call — required only by
 *     `POST /cases/{id}/reply`.
 *   * Query params are typed from the generated OpenAPI schema,
 *     so adding a new field in the backend requires only
 *     regenerating `schema.d.ts`.
 *
 * Do NOT call `fetch` directly from components. Use this module.
 */

import type { components, paths } from "./schema";

type Schemas = components["schemas"];

// ---------------------------------------------------------------------------
// Query parameter aliases (derived from the schema)
// ---------------------------------------------------------------------------

export type AutomationListQuery = NonNullable<
  paths["/api/automation/v1/automations"]["get"]["parameters"]["query"]
>;
export type ScheduleListQuery = NonNullable<
  paths["/api/automation/v1/schedules"]["get"]["parameters"]["query"]
>;
export type RunListQuery = NonNullable<
  paths["/api/automation/v1/runs"]["get"]["parameters"]["query"]
>;
export type EventListQuery = NonNullable<
  paths["/api/automation/v1/events"]["get"]["parameters"]["query"]
>;
export type DeliveryListQuery = NonNullable<
  paths["/api/automation/v1/deliveries"]["get"]["parameters"]["query"]
>;
export type ApprovalListQuery = NonNullable<
  paths["/api/automation/v1/approvals"]["get"]["parameters"]["query"]
>;
export type CaseListQuery = NonNullable<
  paths["/api/automation/v1/cases"]["get"]["parameters"]["query"]
>;
export type ContactListQuery = NonNullable<
  paths["/api/automation/v1/contacts"]["get"]["parameters"]["query"]
>;
export type ConnectionListQuery = NonNullable<
  paths["/api/automation/v1/connections"]["get"]["parameters"]["query"]
>;
export type ConnectorListQuery = NonNullable<
  paths["/api/automation/v1/connectors"]["get"]["parameters"]["query"]
>;

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

export class AutomationApiError extends Error {
  public readonly status: number;
  public readonly detail: unknown;

  constructor(status: number, detail: unknown) {
    super(extractErrorMessage(status, detail));
    this.name = "AutomationApiError";
    this.status = status;
    this.detail = detail;
  }
}

function extractErrorMessage(status: number, detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((item) =>
        item && typeof item === "object" && "msg" in item
          ? String((item as { msg: unknown }).msg)
          : JSON.stringify(item),
      )
      .join("; ");
  }
  if (detail && typeof detail === "object") {
    if ("message" in detail && typeof (detail as { message: unknown }).message === "string") {
      return (detail as { message: string }).message;
    }
    if ("detail" in detail) {
      return extractErrorMessage(status, (detail as { detail: unknown }).detail);
    }
    if ("code" in detail) {
      return String((detail as { code: unknown }).code);
    }
  }
  return `Request failed with status ${status}`;
}

// ---------------------------------------------------------------------------
// Request plumbing
// ---------------------------------------------------------------------------

const BASE = "/api/automation/v1";

function qs(params?: object): string {
  if (!params) return "";
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) continue;
    search.set(key, String(value));
  }
  const serialized = search.toString();
  return serialized ? `?${serialized}` : "";
}

interface RequestInitWithIdempotency extends RequestInit {
  idempotencyKey?: string;
}

async function request<T>(
  path: string,
  init: RequestInitWithIdempotency = {},
): Promise<T> {
  const { idempotencyKey, ...rest } = init;
  const headers = new Headers(rest.headers);
  if (!headers.has("Accept")) {
    headers.set("Accept", "application/json");
  }
  if (rest.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (idempotencyKey) {
    headers.set("Idempotency-Key", idempotencyKey);
  }

  const response = await fetch(`${BASE}/${path}`, {
    ...rest,
    headers,
    cache: "no-store",
  });

  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new AutomationApiError(
      response.status,
      body && typeof body === "object" && "detail" in body
        ? (body as { detail: unknown }).detail
        : body,
    );
  }

  if (response.status === 204 || response.status === 205) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

// ---------------------------------------------------------------------------
// API surface
// ---------------------------------------------------------------------------

export const automationApi = {
  health: {
    healthz: (signal?: AbortSignal) =>
      request<Record<string, string>>("healthz", { signal }),
    readyz: (signal?: AbortSignal) =>
      request<Record<string, unknown>>("readyz", { signal }),
  },

  automations: {
    list: (params: AutomationListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["AutomationListResponse"]>(`automations${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["AutomationResponse"]>(`automations/${id}`, { signal }),
    create: (body: Schemas["CreateAutomationRequest"]) =>
      request<Schemas["AutomationResponse"]>("automations", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    update: (id: string, body: Schemas["UpdateAutomationRequest"]) =>
      request<Schemas["AutomationResponse"]>(`automations/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      }),
    delete: (id: string, expectedRevision: number) =>
      request<{ automation_id?: string; deleted_at?: string | null }>(
        `automations/${id}?expected_revision=${expectedRevision}`,
        { method: "DELETE" },
      ),
    pause: (id: string, body: Schemas["TransitionRequest"]) =>
      request<Schemas["AutomationResponse"]>(`automations/${id}/pause`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    resume: (id: string, body: Schemas["TransitionRequest"]) =>
      request<Schemas["AutomationResponse"]>(`automations/${id}/resume`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    enable: (id: string, body: Schemas["TransitionRequest"]) =>
      request<Schemas["AutomationResponse"]>(`automations/${id}/enable`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    disable: (id: string, body: Schemas["TransitionRequest"]) =>
      request<Schemas["AutomationResponse"]>(`automations/${id}/disable`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    validate: (id: string) =>
      request<Schemas["ValidationResponse"]>(`automations/${id}/validate`, {
        method: "POST",
      }),
    dryRun: (id: string, body: Schemas["DryRunRequest"] = {}) =>
      request<Schemas["DryRunResponse"]>(`automations/${id}/dry-run`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  workflows: {
    getByAutomation: (automationId: string, signal?: AbortSignal) =>
      request<Schemas["WorkflowResponse"]>(
        `workflows/by-automation/${automationId}`,
        { signal },
      ),
    create: (automationId: string, body: Schemas["CompileWorkflowRequest"]) =>
      request<Schemas["WorkflowResponse"]>(
        `workflows/by-automation/${automationId}`,
        { method: "POST", body: JSON.stringify(body) },
      ),
    validate: (automationId: string, body: Schemas["CompileWorkflowRequest"]) =>
      request<Schemas["ValidateResponse"]>(
        `workflows/by-automation/${automationId}/validate`,
        { method: "POST", body: JSON.stringify(body) },
      ),
    getVersion: (definitionId: string, version: number, signal?: AbortSignal) =>
      request<Schemas["VersionResponse"]>(
        `workflows/${definitionId}/versions/${version}`,
        { signal },
      ),
  },

  triggers: {
    listByAutomation: (automationId: string, signal?: AbortSignal) =>
      request<Schemas["TriggerListResponse"]>(
        `triggers/by-automation/${automationId}`,
        { signal },
      ),
    validate: (body: Schemas["ValidateTriggerRequest"]) =>
      request<Schemas["ValidateTriggerResponse"]>("triggers/validate", {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  schedules: {
    list: (params: ScheduleListQuery, signal?: AbortSignal) =>
      request<Schemas["ScheduleListResponse"]>(`schedules${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["ScheduleResponse"]>(`schedules/${id}`, { signal }),
    create: (body: Schemas["CreateScheduleRequest"]) =>
      request<Schemas["ScheduleResponse"]>("schedules", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    update: (id: string, body: Schemas["PatchScheduleRequest"]) =>
      request<Schemas["ScheduleResponse"]>(`schedules/${id}`, {
        method: "PATCH",
        body: JSON.stringify(body),
      }),
    delete: (id: string) =>
      request<Record<string, unknown>>(`schedules/${id}`, { method: "DELETE" }),
    pause: (id: string) =>
      request<Schemas["ScheduleResponse"]>(`schedules/${id}/pause`, {
        method: "POST",
      }),
    resume: (id: string) =>
      request<Schemas["ScheduleResponse"]>(`schedules/${id}/resume`, {
        method: "POST",
      }),
    preview: (id: string, count = 5) =>
      request<Schemas["PreviewResponse"]>(
        `schedules/${id}/preview?count=${count}`,
        { method: "POST" },
      ),
  },

  runs: {
    list: (params: RunListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["RunListResponse"]>(`runs${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["RunResponse"]>(`runs/${id}`, { signal }),
    create: (body: Schemas["CreateRunRequest"]) =>
      request<Schemas["RunResponse"]>("runs", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    cancel: (id: string, body: Schemas["CancelRunRequest"]) =>
      request<Schemas["RunResponse"]>(`runs/${id}/cancel`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  events: {
    list: (params: EventListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["InboxEventListResponse"]>(`events${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["InboxEventResponse"]>(`events/${id}`, { signal }),
    replay: (id: string, body: Schemas["ReplayRequest"]) =>
      request<Schemas["ReplayResponse"]>(`events/${id}/replay`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  deliveries: {
    listUncertain: (params: DeliveryListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["DeliveryListResponse"]>(
        `deliveries${qs(params)}`,
        { signal },
      ),
    reconcile: (id: string, body: Schemas["ReconcileRequest"]) =>
      request<Schemas["ReconcileResponse"]>(`deliveries/${id}/reconcile`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  approvals: {
    list: (params: ApprovalListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["ApprovalListResponse"]>(`approvals${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["ApprovalResponse"]>(`approvals/${id}`, { signal }),
    decide: (id: string, body: Schemas["DecideApprovalRequest"]) =>
      request<Schemas["DecideApprovalResponse"]>(`approvals/${id}/decision`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  cases: {
    list: (params: CaseListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["CaseListResponse"]>(`cases${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["CaseDetailResponse"]>(`cases/${id}`, { signal }),
    listMessages: (id: string, signal?: AbortSignal) =>
      request<Schemas["CaseMessageResponse"][]>(`cases/${id}/messages`, {
        signal,
      }),
    timeline: (id: string, signal?: AbortSignal) =>
      request<Schemas["TimelineResponse"]>(`cases/${id}/timeline`, { signal }),
    createDraft: (id: string, body: Schemas["CreateDraftRequest"]) =>
      request<Schemas["DraftResponse"]>(`cases/${id}/drafts`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    reply: (id: string, body: Schemas["ReplyRequest"], idempotencyKey: string) =>
      request<Schemas["ReplyResponse"]>(`cases/${id}/reply`, {
        method: "POST",
        body: JSON.stringify(body),
        idempotencyKey,
      }),
    escalate: (id: string, body: Schemas["EscalateRequest"]) =>
      request<Schemas["CaseResponse"]>(`cases/${id}/escalate`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    setStatus: (id: string, body: Schemas["StatusRequest"]) =>
      request<Schemas["CaseResponse"]>(`cases/${id}/status`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    handback: (id: string, body: { actor: string; reason?: string | null }) =>
      request<Schemas["CaseResponse"]>(`cases/${id}/handback`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
    createTask: (id: string, body: Schemas["CaseTaskRequest"]) =>
      request<Schemas["CaseTaskResponse"]>(`cases/${id}/tasks`, {
        method: "POST",
        body: JSON.stringify(body),
      }),
  },

  contacts: {
    list: (params: ContactListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["ContactListResponse"]>(`contacts${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["ContactResponse"]>(`contacts/${id}`, { signal }),
  },

  connections: {
    list: (params: ConnectionListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["ConnectionListResponse"]>(`connections${qs(params)}`, {
        signal,
      }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["ConnectionResponse"]>(`connections/${id}`, { signal }),
    create: (body: Schemas["CreateConnectionRequest"]) =>
      request<Schemas["ConnectionResponse"]>("connections", {
        method: "POST",
        body: JSON.stringify(body),
      }),
    test: (
      id: string,
      body?: Schemas["omweb__automation__api__v1__connections__TestConnectionRequest"],
    ) =>
      request<Schemas["TestConnectionResponse"]>(`connections/${id}/test`, {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      }),
    start: (id: string) =>
      request<Schemas["StartConnectionResponse"]>(`connections/${id}/start`, {
        method: "POST",
      }),
    stop: (id: string) =>
      request<Schemas["StopConnectionResponse"]>(`connections/${id}/stop`, {
        method: "POST",
      }),
    grantPermissions: (id: string, body: Schemas["GrantPermissionsRequest"]) =>
      request<Schemas["GrantPermissionsResponse"]>(
        `connections/${id}/permissions`,
        { method: "POST", body: JSON.stringify(body) },
      ),
    setSecret: (id: string, secretKey: string, body: Schemas["SetSecretRequest"]) =>
      request<Schemas["SetSecretResponse"]>(
        `connections/${id}/secrets/${encodeURIComponent(secretKey)}`,
        { method: "POST", body: JSON.stringify(body) },
      ),
    deleteSecret: (id: string, secretKey: string) =>
      request<Schemas["DeleteSecretResponse"]>(
        `connections/${id}/secrets/${encodeURIComponent(secretKey)}`,
        { method: "DELETE" },
      ),
    delete: (id: string, expectedRevision: number, signal?: AbortSignal) =>
      request(
        `/connections/${id}?expected_revision=${expectedRevision}`,
        {
          method: "DELETE",
          signal,
        },
      ),
  },

  connectors: {
    list: (params: ConnectorListQuery = {}, signal?: AbortSignal) =>
      request<Schemas["PackageListResponse"]>(`connectors${qs(params)}`, { signal }),
    get: (id: string, signal?: AbortSignal) =>
      request<Schemas["PackageResponse"]>(`connectors/${id}`, { signal }),
  },
} as const;

export type AutomationApi = typeof automationApi;
