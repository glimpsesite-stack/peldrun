docs/automation/05-api-reference.md

# PELDRUN Automation — API Reference

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md`, `02-architecture.md`, `03-domain-model.md`, `04-database-schema.md`.

---

## Table of Contents

1. [General API Conventions](#1-general-api-conventions)
2. [Authentication & Authorization](#2-authentication--authorization)
3. [Error Responses](#3-error-responses)
4. [Pagination and Filtering](#4-pagination-and-filtering)
5. [Idempotency](#5-idempotency)
6. [Concurrency Control](#6-concurrency-control)
7. [Health Endpoints](#7-health-endpoints)
8. [Automations Endpoints](#8-automations-endpoints)
9. [Workflows Endpoints](#9-workflows-endpoints)
10. [Runs Endpoints](#10-runs-endpoints)
11. [Schedules Endpoints](#11-schedules-endpoints)
12. [Triggers Endpoints](#12-triggers-endpoints)
13. [Connections Endpoints](#13-connections-endpoints)
14. [Connectors Endpoints](#14-connectors-endpoints)
15. [Cases Endpoints](#15-cases-endpoints)
16. [Contacts Endpoints](#16-contacts-endpoints)
17. [Events Endpoints](#17-events-endpoints)
18. [Deliveries Endpoints](#18-deliveries-endpoints)
19. [Approvals Endpoints](#19-approvals-endpoints)
20. [Common Workflows](#20-common-workflows)
21. [Endpoint Summary](#21-endpoint-summary)

---

## 1. General API Conventions

### 1.1 Base Path

All automation endpoints are mounted under:

```
/api/automation/v1/
```

This prefix is composed of:

- `/api` — PELDRUN's canonical API prefix
- `/automation` — the automation subsystem
- `/v1` — the API version

**Full URLs** in a local deployment:

```
http://localhost:8088/api/automation/v1/automations
http://localhost:8088/api/automation/v1/connections
```

### 1.2 Content Type

All request bodies and responses use `application/json`.

**Exception:** `POST /connectors/install` uses `multipart/form-data` for
file upload.

### 1.3 Time Format

All timestamps in requests and responses are **ISO 8601 UTC strings**:

```
"2026-12-06T14:30:00Z"
```

**Never** send or expect naive timestamps or local time.

### 1.4 ID Format

All IDs are **UUIDv7** (36-character strings):

```
"01a24805-717a-7515-97f5-3642eb1c0bb8"
```

ID types used across endpoints:

- **`automation_id`** — an Automation
- **`definition_id`** — a WorkflowDefinition
- **`version`** — an integer version number
- **`run_id`** — a Run
- **`step_id`** — a logical step ID (short string like `"classify"`)
- **`schedule_id`** — a Schedule
- **`connection_id`** — a Connection
- **`package_id`** — a ConnectorPackage
- **`case_id`** — a Support Case
- **`contact_id`** — a Contact
- **`event_id`** — an Inbox Event
- **`approval_id`** — an Approval

### 1.5 Request/Response Conventions

- **Snake_case field names.** `automation_id`, `created_at`, `workflow_version`.
- **`null` for absent optional values.** Not empty string, not `false`.
- **Empty arrays are `[]`.** Not `null`.
- **Booleans are JSON booleans.** Not 0/1, not "true"/"false".
- **Enums are lowercase snake_case strings.** `"enabled"`, `"waiting_customer"`.

### 1.6 Casing Example

Correct request body:

```json
{
  "name": "My Automation",
  "scope_type": "project",
  "project_id": "01a24805-717a-7515-97f5-3642eb1c0bb8",
  "workflow_version": 1,
  "provider_id": "deepseek",
  "model_id": "deepseek-chat"
}
```

Incorrect (would fail with 400):

```json
{
  "Name": "My Automation",
  "scopeType": "project",
  "projectId": "01a24805-717a-7515-97f5-3642eb1c0bb8"
}
```

---

## 2. Authentication & Authorization

### 2.1 In-Process Deployment

The automation service is mounted inside the PELDRUN backend (`omweb.main`)
and shares its authentication model. All endpoints are protected by:

1. **PELDRUN's session middleware** — verifies the user's session cookie.
2. **Project authorization** — the outer router verifies the user has
   access to any `project_id` in the request.

There is **no separate API token** for in-process deployments. The BFF
pattern (see `12-frontend-integration.md`) handles auth between the Next.js
frontend and the automation service.

### 2.2 Standalone Deployment (Future)

If the automation service is deployed as a separate process in the future,
it will require:

- A service-to-service token (`AUTOMATION_API_TOKEN` env var).
- The token is passed as `Authorization: Bearer <token>`.
- The token is scoped to the automation API namespace only.

This is **not implemented today**. All endpoints assume in-process
deployment.

### 2.3 Permission Failures

| Scenario | Response |
|---|---|
| No session cookie | 401 Unauthorized |
| Session expired | 401 Unauthorized |
| Valid session but no project access | 403 Forbidden |
| Valid session, project deleted | 404 Not Found |

---

## 3. Error Responses

### 3.1 Error Shape

All error responses use a consistent envelope:

```json
{
  "error": "validation_error",
  "message": "Human-readable description",
  "extra": { "field": "name", "reason": "must be non-empty" }
}
```

**Fields:**

| Field | Type | Purpose |
|---|---|---|
| `error` | string | Machine-readable error code |
| `message` | string | Human-readable description |
| `extra` | object | Context-specific details (may be empty) |

### 3.2 HTTP Status Codes

| Code | Meaning | When |
|---|---|---|
| **200** | OK | Successful GET/PATCH/POST (non-create) |
| **201** | Created | Successful POST that creates a resource |
| **400** | Bad Request | Client error: invalid input, invalid transition |
| **401** | Unauthorized | Missing or expired session |
| **403** | Forbidden | Session valid but no project access |
| **404** | Not Found | Resource does not exist |
| **409** | Conflict | Optimistic concurrency violation |
| **422** | Unprocessable Entity | (Never returned; normalized to 400) |
| **500** | Internal Server Error | Unexpected server error |
| **503** | Service Unavailable | Subsystem not initialized |

### 3.3 Error Codes

The `error` field carries one of these stable codes:

| Code | HTTP | Meaning |
|---|---|---|
| `validation_error` | 400 | Input failed domain validation |
| `invalid_transition` | 400 | State transition not allowed |
| `not_found` | 404 | Resource not found |
| `concurrency_error` | 409 | Optimistic concurrency violation |
| `automation_disabled` | 400 | Cannot run a disabled automation |
| `workflow_missing` | 400 | Automation has no workflow |
| `workflow_version_missing` | 400 | Workflow version not found |
| `case_not_project_scoped` | 400 | Global cases cannot own project tasks |
| `database_not_initialized` | 503 | Automation DB not initialized |
| `connector_supervisor_unavailable` | 503 | Connector supervisor not ready |
| `channel_resolver_unavailable` | 503 | Channel resolver not ready |
| `permission_denied` | 403 | Operator has not granted permissions |
| `connector_contract_mismatch` | 409 | Manifest contract not supported |
| `restart_backoff` | 503 | Connector is in restart backoff |
| `secret_store_error` | 500 | Secret storage backend failed |
| `manifest_invalid` | 400 | Manifest failed parsing/validation |
| `internal_error` | 500 | Unexpected server error |

### 3.4 Example Error Responses

**Validation error:**

```json
{
  "error": "validation_error",
  "message": "Automation name must be non-empty.",
  "extra": { "name": "" }
}
```

**Concurrency error:**

```json
{
  "error": "concurrency_error",
  "message": "Automation 01a24805... revision mismatch: expected 1, current 2.",
  "extra": {
    "automation_id": "01a24805-717a-7515-97f5-3642eb1c0bb8",
    "expected_revision": 1,
    "current_revision": 2
  }
}
```

**Invalid transition:**

```json
{
  "error": "invalid_transition",
  "message": "Cannot move case from 'closed' to 'open'.",
  "extra": {
    "from": "closed",
    "to": "open",
    "allowed": []
  }
}
```

---

## 4. Pagination and Filtering

### 4.1 Current Model: Simple Limit

The automation API uses a **limit-based** pagination model, not cursor-based.

**List endpoints accept:**

| Parameter | Type | Default | Max |
|---|---|---|---|
| `limit` | int | 50 | 200 |

**Response:**

```json
{
  "items": [...],
  "count": 42
}
```

`count` is the number of items in **this response**, not the total. There
is no `total` field today.

### 4.2 Why Not Cursor Pagination

The single-user deployment expects small result sets:

- Automations per project: typically < 10
- Runs per automation per day: typically < 100
- Cases per project: typically < 500
- Events per connection per day: typically < 100

Cursor pagination is overkill for these scales. When the platform
supports teams (future), cursor pagination will be added via the
`shared/pagination.py` helpers.

### 4.3 Filtering Patterns

Every list endpoint supports a specific set of filters. Examples:

**Automations:**

```
GET /automations?project_id=abc&status=all&include_deleted=false&limit=50
```

**Runs:**

```
GET /runs?automation_id=xyz&status=succeeded&limit=20
```

**Schedules:**

```
GET /schedules?automation_id=xyz&state=pending&limit=50
```

**Cases:**

```
GET /cases?project_id=abc&status=open&contact_id=xyz&limit=50
```

### 4.4 Sorting

All list endpoints return items in a **fixed order** (usually
`created_at DESC`). There is no `sort_by` parameter.

- Automations: `created_at DESC`
- Runs: `created_at DESC`
- Schedules: `created_at DESC`
- Cases: `updated_at DESC`
- Events: `created_at DESC`
- Outbox items: `created_at DESC`

If sorting by a different field is needed, filter client-side or file a
feature request.

---

## 5. Idempotency

### 5.1 Where Idempotency Applies

The following endpoints support the `Idempotency-Key` header (or a body
fallback):

| Endpoint | Header | Body fallback |
|---|---|---|
| `POST /runs` | `Idempotency-Key` | `idempotency_key` |
| `POST /cases/{id}/reply` | `Idempotency-Key` | `reply_key` |
| `POST /cases/{id}/tasks` | — | `idempotency_key` |

### 5.2 Header Semantics

When the caller sends `Idempotency-Key: <value>`:

- The server uses `<value>` as the idempotency key.
- Two requests with the **same** key produce **one** resource.
- The second request returns the same resource, not a 409.

When the caller omits the header:

- A fresh UUIDv4 is generated per request.
- Two requests (even if semantically identical) produce **two** resources.
- This is the correct behavior for "each click is a distinct intent."

### 5.3 Example: Idempotent Reply

```http
POST /api/automation/v1/cases/case-1/reply
Content-Type: application/json
Idempotency-Key: click-abc-123

{
  "sender": "operator:alice",
  "draft_message_id": "draft-1"
}
```

First call:

```json
{
  "case": { "case_id": "case-1", "status": "waiting_customer", ... },
  "message": { "message_id": "msg-1", "direction": "outbound", ... },
  "outbox_item_id": "outbox-1",
  "delivery_status": "queued",
  "promoted_draft": true
}
```

Second call with the same `Idempotency-Key`:

```json
{
  "case": { ... },
  "message": { "message_id": "msg-1", ... },  // same msg
  "outbox_item_id": "outbox-1",                // same outbox
  "delivery_status": "queued",
  "promoted_draft": true
}
```

Only one outbox row exists. Only one message was sent.

### 5.4 Body Fallback

For clients that cannot set custom headers (rare in modern browsers), the
body accepts an `idempotency_key` (or `reply_key`) field. If both header
and body are present, the **header wins**.

### 5.5 What Idempotency Does NOT Do

- **Does not deduplicate by content.** Two requests with different keys
  but identical payloads produce two resources.
- **Does not persist indefinitely.** The idempotency key remains in the
  resource row until the resource is deleted. For replies, that's the
  outbox row's lifetime.
- **Does not apply to PATCH/PUT/DELETE.** Those use optimistic
  concurrency (revision/status), not idempotency keys.

---

## 6. Concurrency Control

### 6.1 Revision-Based (Automations, Schedules, Connections)

Automations, schedules, and connections use a **revision counter**.

**Every mutating request must include `expected_revision`:**

```json
{
  "expected_revision": 3,
  "name": "New name"
}
```

If the current revision in the DB is not 3, the request fails with 409:

```json
{
  "error": "concurrency_error",
  "message": "Automation ... revision mismatch: expected 3, current 4.",
  "extra": {
    "automation_id": "...",
    "expected_revision": 3,
    "current_revision": 4
  }
}
```

**The correct response to a 409:** reload the resource, re-apply the
change with the fresh revision, retry.

### 6.2 Status-Based (Runs, StepRuns, Cases, Outbox)

Runs, step runs, cases, and outbox items use **status matching**, not
revision counters. The `allowed_transitions` field in the response tells
the client which transitions are legal.

Example from a run response:

```json
{
  "run_id": "run-1",
  "status": "running",
  "allowed_transitions": ["succeeded", "failed", "cancelled", "waiting_approval"]
}
```

The client should only show buttons for allowed transitions.

### 6.3 Lease-Based (Queue, Events)

Queue items and inbox events use **leases** with expiry. Two workers
cannot process the same item simultaneously. Lease expiry is automatic:
`recover_expired_leases` runs on every worker pass.

---

## 7. Health Endpoints

### 7.1 GET `/api/automation/v1/healthz`

**Purpose:** Simple health check. Returns 200 if the service is alive.

**Response:**

```json
{
  "status": "ok",
  "app": "peldrun-automation",
  "version": "2.0"
}
```

**Use case:** Kubernetes liveness probe, monitoring ping.

### 7.2 GET `/api/automation/v1/readyz`

**Purpose:** Readiness check. Returns 200 if all subsystems are initialized.

**Response (ready):**

```json
{
  "status": "ready",
  "database": "ok",
  "workers": {
    "inbox": { "running": true, "crashed": false },
    "scheduler": { "running": true, "crashed": false },
    "run": { "running": true, "crashed": false },
    "outbox": { "running": true, "crashed": false },
    "recovery": { "running": true, "crashed": false },
    "knowledge": { "running": true, "crashed": false }
  }
}
```

**Response (not ready):**

```json
{
  "status": "not_ready",
  "reason": "database_not_initialized",
  "detail": "Automation DB is not initialized. Check server logs."
}
```

**Status codes:**

- 200 — ready
- 503 — not ready

**Use case:** Kubernetes readiness probe, UI status banner.

---

## 8. Automations Endpoints

### 8.1 List Automations

```
GET /api/automation/v1/automations
```

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `project_id` | string | — | If present, list project automations; if absent, list global |
| `status` | string | `all` | `enabled`, `paused`, `disabled`, or `all` |
| `include_deleted` | bool | `false` | Include soft-deleted |
| `limit` | int | 50 | Max 200 |

**Response (200):**

```json
{
  "items": [
    {
      "automation_id": "01a24805-717a-7515-97f5-3642eb1c0bb8",
      "name": "Daily AI News",
      "description": "Fetch and summarize AI news",
      "scope_type": "project",
      "project_id": "proj-1",
      "status": "enabled",
      "workflow_version": 1,
      "model": {
        "provider_id": "deepseek",
        "model_id": "deepseek-chat",
        "connection_id": null
      },
      "triggers": [
        {
          "type": "schedule",
          "kind": "cron",
          "expression": "0 9 * * *",
          "timezone": "Africa/Cairo",
          "misfire_policy": "skip",
          "max_catch_up": 10
        }
      ],
      "context_config": {},
      "policies": {},
      "budgets": { "max_run_tokens": 8000 },
      "concurrency": {},
      "failure_policy": {},
      "retention_policy": {},
      "revision": 1,
      "created_at": "2026-12-01T10:00:00Z",
      "updated_at": "2026-12-01T10:00:00Z",
      "deleted_at": null,
      "allowed_transitions": ["paused", "disabled"]
    }
  ],
  "count": 1
}
```

### 8.2 Create Automation

```
POST /api/automation/v1/automations
```

**Request body:**

```json
{
  "name": "Daily AI News",
  "description": "Fetch and summarize AI news",
  "scope_type": "project",
  "project_id": "proj-1",
  "workflow_version": 1,
  "provider_id": "deepseek",
  "model_id": "deepseek-chat",
  "connection_id": null,
  "triggers": [
    { "type": "schedule", "kind": "cron", "expression": "0 9 * * *", "timezone": "Africa/Cairo" }
  ],
  "context_config": {},
  "policies": { "allowed_actions": ["model.call"] },
  "budgets": { "max_run_tokens": 8000 },
  "concurrency": {},
  "failure_policy": {},
  "retention_policy": {}
}
```

**Fields:**

| Field | Type | Required | Notes |
|---|---|---|---|
| `name` | string | ✅ | Non-empty, 1-200 chars |
| `scope_type` | `"global"` \| `"project"` | ✅ | |
| `project_id` | string | if project scope | Must be absent for global |
| `workflow_version` | int | ✅ | >= 1 |
| `provider_id` | string | ✅ | Model provider ID |
| `model_id` | string | ✅ | Model ID |
| `connection_id` | string | — | FK to a connection |
| `triggers` | array | — | Empty array allowed |
| `description` | string | — | 0-2000 chars |
| `context_config` | object | — | Context sources |
| `policies` | object | — | `{allowed_actions: [...]}` |
| `budgets` | object | — | `{max_run_tokens, max_daily_tokens}` |
| `concurrency` | object | — | Overlap policy |
| `failure_policy` | object | — | Retry config |
| `retention_policy` | object | — | Retention config |

**Response (201):** Same shape as list item.

**Errors:**

- 400 `validation_error` — invalid input
- 409 `concurrency_error` — (rare) ID collision

**Side effect:** Creates `event_subscriptions` rows for any `event` triggers.
Best-effort — sync failure does not roll back the automation.

### 8.3 Get Automation

```
GET /api/automation/v1/automations/{automation_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

### 8.4 Update Automation

```
PATCH /api/automation/v1/automations/{automation_id}
```

**Request body:**

```json
{
  "expected_revision": 1,
  "name": "New Name",
  "triggers": [ ... ]
}
```

Only supplied fields are updated. All other fields remain unchanged.

**Fields that can be patched:**

- `expected_revision` (required)
- `name`, `description`
- `triggers`, `context_config`, `policies`, `budgets`, `concurrency`,
  `failure_policy`, `retention_policy`
- `provider_id`, `model_id`, `connection_id` (model selection)

**Fields that CANNOT be patched:**

- `scope_type`, `project_id` — must delete + recreate
- `workflow_version` — bump via workflow API
- `status` — use pause/resume/enable/disable

**Response (200):** Same shape as list item, with `revision + 1`.

**Errors:**

- 400 `validation_error`
- 404 `not_found`
- 409 `concurrency_error`

**Side effect:** Re-syncs `event_subscriptions` if `triggers` changed.

### 8.5 Soft Delete Automation

```
DELETE /api/automation/v1/automations/{automation_id}?expected_revision=1
```

**Response (200):**

```json
{
  "automation_id": "...",
  "deleted_at": "2026-12-06T14:30:00Z",
  "expected_revision": 1
}
```

The row is not removed from the DB; only `deleted_at` is set. Historical
runs still reference it.

**Errors:**

- 404 `not_found`
- 409 `concurrency_error`

### 8.6 Pause Automation

```
POST /api/automation/v1/automations/{automation_id}/pause
```

**Request body:**

```json
{ "expected_revision": 1 }
```

**Transitions:** `enabled → paused`

**Response (200):** Updated automation with `status: "paused"`.

**Errors:**

- 400 `invalid_transition` — from `disabled` or `paused`
- 404 `not_found`
- 409 `concurrency_error`

### 8.7 Resume Automation

```
POST /api/automation/v1/automations/{automation_id}/resume
```

**Transitions:** `paused → enabled`

Same request/response shape as pause.

### 8.8 Enable Automation

```
POST /api/automation/v1/automations/{automation_id}/enable
```

**Transitions:** `disabled → enabled`

Same request/response shape as pause.

### 8.9 Disable Automation

```
POST /api/automation/v1/automations/{automation_id}/disable
```

**Transitions:** `enabled|paused → disabled`

In-flight runs are **not** cancelled; use `POST /runs/{id}/cancel` for that.

### 8.10 Validate Automation

```
POST /api/automation/v1/automations/{automation_id}/validate
```

**Purpose:** Structural validation without persistence. Safe to call at any
time; no side effects.

**Response (200):**

```json
{
  "automation_id": "...",
  "valid": true,
  "errors": [],
  "warnings": [
    {
      "code": "no_triggers",
      "message": "Automation has no triggers; it can only be run manually.",
      "path": "triggers",
      "severity": "warning"
    }
  ]
}
```

**Findings:**

| Code | Severity | Meaning |
|---|---|---|
| `workflow_version_invalid` | error | workflow_version < 1 |
| `model_provider_missing` | error | No provider |
| `model_id_missing` | error | No model |
| `trigger_not_object` | error | Trigger is not a dict |
| `trigger_type_missing` | error | Trigger lacks `type` |
| `trigger_type_invalid` | error | Unknown trigger type |
| `schedule_expression_missing` | error | Schedule without expression |
| `event_type_missing` | error | Event trigger without event_type |
| `budget_negative` | error | Budget value < 0 |
| `no_triggers` | warning | No triggers configured |

### 8.11 Dry Run Automation

```
POST /api/automation/v1/automations/{automation_id}/dry-run
```

**Purpose:** Report what would happen if the automation ran now. No
execution, no side effects.

**Request body:**

```json
{ "input_payload": {} }
```

**Response (200):**

```json
{
  "automation_id": "...",
  "workflow_version": 1,
  "valid": true,
  "findings": [
    {
      "code": "unknown_action_kind",
      "severity": "warning",
      "path": "steps[send].permission",
      "message": "Step 'send' references unknown action kind 'send.slack'."
    }
  ],
  "planned_steps": [
    {
      "step_id": "start",
      "type": "trigger",
      "requires_approval": false,
      "reason": "no approval required",
      "permission_granted": null
    },
    {
      "step_id": "send",
      "type": "action",
      "requires_approval": true,
      "reason": "action 'send.telegram' not granted by automation policy",
      "permission_granted": false
    },
    {
      "step_id": "end",
      "type": "end",
      "requires_approval": false,
      "reason": "no approval required",
      "permission_granted": null
    }
  ]
}
```

**Errors:**

- 400 `workflow_missing` — automation has no workflow yet
- 400 `workflow_version_missing` — workflow definition exists but the
  version is not found
- 404 `not_found`

---

## 9. Workflows Endpoints

### 9.1 Get Workflow for Automation

```
GET /api/automation/v1/workflows/by-automation/{automation_id}
```

**Response (200):**

```json
{
  "definition": {
    "definition_id": "01a24805-...",
    "automation_id": "01a24805-...",
    "name": "Workflow for auto-1",
    "current_version": 1,
    "created_at": "2026-12-01T10:00:00Z",
    "updated_at": "2026-12-01T10:00:00Z"
  },
  "version": {
    "version_id": "01a24806-...",
    "definition_id": "01a24805-...",
    "version": 1,
    "created_by": "operator:alice",
    "created_at": "2026-12-01T10:00:00Z",
    "steps": [
      {
        "id": "start",
        "type": "trigger",
        "inputs": {},
        "settings": {},
        "output_schema": null,
        "next_on_success": "end",
        "next_on_failure": null,
        "branches": {},
        "retry": null,
        "timeout_seconds": 60,
        "permission": null
      },
      {
        "id": "end",
        "type": "end",
        "inputs": {},
        "settings": {},
        "output_schema": null,
        "next_on_success": null,
        "next_on_failure": null,
        "branches": {},
        "retry": null,
        "timeout_seconds": 60,
        "permission": null
      }
    ]
  }
}
```

**Errors:**

- 404 `not_found` — no workflow defined for this automation
- 500 `workflow_version_missing` — definition points at a missing version

### 9.2 Create Workflow Version

```
POST /api/automation/v1/workflows/by-automation/{automation_id}
```

**Behavior:**

- If no definition exists for this automation: creates one at version 1.
- If a definition exists: creates version `current + 1`, bumps
  `current_version`.

**Request body:**

```json
{
  "steps": [
    {
      "id": "start",
      "type": "trigger",
      "next_on_success": "classify"
    },
    {
      "id": "classify",
      "type": "ai_task",
      "inputs": { "prompt": "Classify this message: {{content}}" },
      "settings": { "model": "deepseek-chat" },
      "output_schema": {
        "type": "object",
        "properties": {
          "category": { "type": "string" }
        },
        "required": ["category"]
      },
      "next_on_success": "send"
    },
    {
      "id": "send",
      "type": "action",
      "permission": "send.telegram",
      "settings": { "connection_id": "conn-1" },
      "next_on_success": "end"
    },
    {
      "id": "end",
      "type": "end"
    }
  ],
  "actor": "operator:alice"
}
```

**Response (201):** Same shape as §9.1.

**Validation:** The request is compiled and structurally validated before
persistence. Cycles, unreachable steps, missing trigger, or no path to END
fail with 400.

**Errors:**

- 400 `validation_error` — invalid steps, cycle, unreachable, etc.
- 409 `concurrency_error` — version number collision (rare)

### 9.3 Validate Workflow (Without Saving)

```
POST /api/automation/v1/workflows/by-automation/{automation_id}/validate
```

**Request body:** Same as create.

**Response (200):**

```json
{
  "valid": true,
  "findings": []
}
```

Or:

```json
{
  "valid": false,
  "findings": [
    {
      "code": "unreachable_steps",
      "severity": "error",
      "path": "workflow",
      "message": "Steps unreachable from the trigger: ['orphan']."
    }
  ]
}
```

**Note:** This endpoint always returns 200. The `valid` field distinguishes
success from failure. Do not check the status code — check `valid`.

### 9.4 Get Specific Version

```
GET /api/automation/v1/workflows/{definition_id}/versions/{version}
```

**Response (200):**

```json
{
  "version_id": "01a24806-...",
  "definition_id": "01a24805-...",
  "version": 1,
  "created_by": "operator:alice",
  "created_at": "2026-12-01T10:00:00Z",
  "steps": [ ... ]
}
```

**Errors:**

- 404 `not_found`

---

## 10. Runs Endpoints

### 10.1 List Runs

```
GET /api/automation/v1/runs?automation_id=X&status=all&limit=50
```

Or:

```
GET /api/automation/v1/runs?project_id=Y&status=all&limit=50
```

**Must supply exactly one of `automation_id` or `project_id`.** Supplying
both or neither returns 400.

**Query parameters:**

| Parameter | Type | Default | Description |
|---|---|---|---|
| `automation_id` | string | — | Filter by automation |
| `project_id` | string | — | Filter by project |
| `status` | string | `all` | `pending`, `running`, `waiting_approval`, `waiting_delay`, `succeeded`, `failed`, `cancelled`, `all` |
| `limit` | int | 50 | Max 200 |

**Response (200):**

```json
{
  "items": [
    {
      "run_id": "01a24807-...",
      "automation_id": "01a24805-...",
      "project_id": "proj-1",
      "workflow_version": 1,
      "status": "succeeded",
      "trigger_kind": "manual",
      "trigger_event_id": null,
      "scheduled_for": null,
      "idempotency_key": "manual:abc-123",
      "input_payload": {},
      "output_payload": { "result": "ok" },
      "error": null,
      "created_at": "2026-12-06T14:00:00Z",
      "updated_at": "2026-12-06T14:00:05Z",
      "allowed_transitions": []
    }
  ],
  "count": 1
}
```

**Errors:**

- 400 `ambiguous_scope` — both or neither of automation_id/project_id

### 10.2 Create Manual Run

```
POST /api/automation/v1/runs
```

**Request body:**

```json
{
  "automation_id": "01a24805-...",
  "input_payload": { "user_query": "test" },
  "idempotency_key": "manual-click-1"
}
```

**Fields:**

| Field | Type | Required | Notes |
|---|---|---|---|
| `automation_id` | string | ✅ | Must reference an enabled automation |
| `input_payload` | object | — | Passed to workflow as `run.input_payload` |
| `idempotency_key` | string | — | If missing, UUIDv4 generated |

**Behavior:**

- If the automation is `disabled`, returns 400 `automation_disabled`.
- If `paused`, the run is created and executed (pause only affects
  scheduled/event triggers, not manual runs).
- If `idempotency_key` matches an existing run, returns that run.

**Response (201):** Same shape as list item, `status: "pending"` initially.

**Errors:**

- 400 `automation_disabled`
- 404 `not_found` — automation not found

### 10.3 Get Run

```
GET /api/automation/v1/runs/{run_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

### 10.4 Cancel Run

```
POST /api/automation/v1/runs/{run_id}/cancel
```

**Request body:**

```json
{
  "reason": "Operator cancelled after 30s",
  "actor": "operator:alice"
}
```

**Behavior:** The run transitions to `cancelled`. Cancellation is
**cooperative** — a step currently executing completes first, and the
`cancelled` status is observed before the next step.

**Response (200):** Updated run with `status: "cancelled"`.

**Errors:**

- 400 `invalid_transition` — run is already terminal
- 404 `not_found`
- 409 `concurrency_error` — a worker advanced the run first

---

## 11. Schedules Endpoints

### 11.1 List Schedules

```
GET /api/automation/v1/schedules?automation_id=X&state=all&limit=50
```

**Query parameters:**

| Parameter | Type | Required | Default |
|---|---|---|---|
| `automation_id` | string | ✅ | — |
| `state` | string | — | `all` (`pending`, `paused`, `claimed`, `completed`) |
| `limit` | int | — | 50 |

**Response (200):**

```json
{
  "items": [
    {
      "schedule_id": "01a24808-...",
      "automation_id": "01a24805-...",
      "kind": "cron",
      "timezone": "Africa/Cairo",
      "misfire_policy": "skip",
      "max_catch_up": 10,
      "state": "pending",
      "next_fire_at": "2026-12-07T07:00:00Z",
      "last_fire_at": "2026-12-06T07:00:00Z",
      "claimed_at": null,
      "claimed_by": null,
      "cron_expression": "0 9 * * *",
      "interval_seconds": null,
      "one_shot_at": null,
      "metadata": {}
    }
  ],
  "count": 1
}
```

### 11.2 Create Schedule

```
POST /api/automation/v1/schedules
```

**Request body:**

```json
{
  "automation_id": "01a24805-...",
  "trigger": {
    "type": "schedule",
    "kind": "cron",
    "expression": "0 9 * * *",
    "timezone": "Africa/Cairo",
    "misfire_policy": "skip",
    "max_catch_up": 10
  }
}
```

**Behavior:**

- Creates a `schedules` row.
- Computes `next_fire_at` from the cron expression and current time.
- If the cron is invalid, returns 400 and rolls back the row.

**Response (201):** Same shape as list item.

**Errors:**

- 400 `validation_error` — invalid cron, unknown timezone, bad trigger
- 404 `not_found` — automation not found

### 11.3 Get Schedule

```
GET /api/automation/v1/schedules/{schedule_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

### 11.4 Patch Schedule

```
PATCH /api/automation/v1/schedules/{schedule_id}
```

**Request body:**

```json
{
  "expression": "0 8 * * *",
  "timezone": "Africa/Cairo",
  "misfire_policy": "run_once",
  "max_catch_up": 5
}
```

**Behavior:** Only supplied fields are updated. If any fire-adjacent field
is provided (`expression`, `timezone`, `interval_seconds`, `one_shot_at`),
`next_fire_at` is recomputed.

**Response (200):** Same shape as list item.

**Errors:**

- 400 `validation_error`
- 404 `not_found`

### 11.5 Pause Schedule

```
POST /api/automation/v1/schedules/{schedule_id}/pause
```

**Transitions:** `pending → paused`

The `next_fire_at` is **preserved** so the UI shows "would fire at T" while
paused.

**Response (200):** Same shape as list item, `state: "paused"`.

**Errors:**

- 400 `validation_error` — cannot pause completed or claimed schedule
- 404 `not_found`

### 11.6 Resume Schedule

```
POST /api/automation/v1/schedules/{schedule_id}/resume
```

**Transitions:** `paused → pending`

`next_fire_at` is **recomputed from now**. The pause window is not
backfilled — resume is a fresh start.

**Response (200):** Same shape as list item, `state: "pending"`.

**Errors:**

- 400 `validation_error` — cannot resume non-paused schedule
- 404 `not_found`

### 11.7 Delete Schedule

```
DELETE /api/automation/v1/schedules/{schedule_id}
```

**Behavior:** Hard delete. Historical runs are unaffected (runs reference
`automation_id`, not `schedule_id`).

**Response (200):**

```json
{
  "schedule_id": "...",
  "deleted": true
}
```

`deleted: false` when the schedule was already gone (idempotent).

### 11.8 Preview Schedule

```
POST /api/automation/v1/schedules/{schedule_id}/preview?count=5
```

**Purpose:** Compute the next N fire times for this schedule. Useful for
debugging cron expressions and showing the operator what to expect.

**Query parameters:**

| Parameter | Type | Default | Max |
|---|---|---|---|
| `count` | int | 5 | 20 |

**Response (200):**

```json
{
  "schedule_id": "...",
  "next_fires": [
    "2026-12-07T07:00:00Z",
    "2026-12-08T07:00:00Z",
    "2026-12-09T07:00:00Z",
    "2026-12-10T07:00:00Z",
    "2026-12-11T07:00:00Z"
  ],
  "count": 5
}
```

**Note:** The times are UTC. Display them in the schedule's timezone on
the client side.

**Errors:**

- 404 `not_found`

---

## 12. Triggers Endpoints

### 12.1 List Triggers for Automation

```
GET /api/automation/v1/triggers/by-automation/{automation_id}
```

**Purpose:** Return the automation's triggers as parsed, typed entities.
The `raw` field preserves the original dict shape.

**Response (200):**

```json
{
  "automation_id": "...",
  "items": [
    {
      "type": "schedule",
      "raw": {
        "type": "schedule",
        "kind": "cron",
        "expression": "0 9 * * *",
        "timezone": "Africa/Cairo",
        "misfire_policy": "skip",
        "max_catch_up": 10
      }
    },
    {
      "type": "event",
      "raw": {
        "type": "event",
        "event_type": "telegram.message.received"
      }
    }
  ],
  "count": 2
}
```

**Errors:**

- 404 `not_found` — automation not found
- 422 `invalid_stored_trigger` — a stored trigger fails to parse (data
  integrity issue)

### 12.2 Validate Trigger

```
POST /api/automation/v1/triggers/validate
```

**Purpose:** Validate a raw trigger dict without saving it. Always returns
200, with `valid` distinguishing success from failure.

**Request body:**

```json
{
  "type": "schedule",
  "kind": "cron",
  "expression": "0 9 * * *",
  "timezone": "Africa/Cairo"
}
```

**Response (200) — valid:**

```json
{
  "valid": true,
  "parsed": {
    "type": "schedule",
    "kind": "cron",
    "expression": "0 9 * * *",
    "timezone": "Africa/Cairo",
    "misfire_policy": "skip",
    "max_catch_up": 10
  },
  "error": null
}
```

**Response (200) — invalid:**

```json
{
  "valid": false,
  "parsed": null,
  "error": {
    "code": "validation_error",
    "message": "Invalid schedule kind 'weekly'. Allowed: ['cron', 'interval', 'one_time'].",
    "extra": { "kind": "weekly" }
  }
}
```

---

## 13. Connections Endpoints

### 13.1 List Connections

```
GET /api/automation/v1/connections?scope_type=project&project_id=X&status=active
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `scope_type` | string | — |
| `project_id` | string | — |
| `status` | string | `active` (`active`, `disabled`, `all`) |

**Response (200):**

```json
{
  "items": [
    {
      "connection_id": "01a24809-...",
      "package_id": "01a2480a-...",
      "scope_type": "project",
      "project_id": "proj-1",
      "name": "Support Bot",
      "status": "active",
      "health": "healthy",
      "config": { "bot_username": "@support_bot" },
      "rate_limit": { "messages_per_second": 30 },
      "last_tested_at": "2026-12-06T10:00:00Z",
      "last_tested_result": { "ok": true },
      "revision": 1
    }
  ],
  "count": 1
}
```

**Note:** `config` never contains secrets. Secrets are in a separate table
and never returned by this API.

### 13.2 Create Connection

```
POST /api/automation/v1/connections
```

**Request body:**

```json
{
  "package_id": "01a2480a-...",
  "scope_type": "project",
  "project_id": "proj-1",
  "name": "Support Bot",
  "config": { "bot_username": "@support_bot" },
  "rate_limit": { "messages_per_second": 30 }
}
```

**Response (201):** Same shape as list item, `status: "active"`,
`health: "unknown"`.

**Errors:**

- 400 `validation_error` — invalid package, scope, or config
- 404 `not_found` — package not found

### 13.3 Get Connection

```
GET /api/automation/v1/connections/{connection_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

### 13.4 Test Connection

```
POST /api/automation/v1/connections/{connection_id}/test
```

**Purpose:** Probe the connection's underlying channel (verify credentials,
network reachability). Persists the result on the connection.

**Request body:** Empty or `{ "channel_kind": "telegram" }`.

**Response (200):**

```json
{
  "connection_id": "...",
  "ok": true,
  "error_code": null,
  "error_message": null,
  "details": { "latency_ms": 145 }
}
```

**Response (200) — failure:**

```json
{
  "connection_id": "...",
  "ok": false,
  "error_code": "invalid_credentials",
  "error_message": "Telegram rejected the bot token.",
  "details": {}
}
```

**Note:** Returns 200 even on test failure. The `ok` field distinguishes
success. This lets the UI show the diagnostic without treating it as an
HTTP error.

### 13.5 Start Connection

```
POST /api/automation/v1/connections/{connection_id}/start
```

**Purpose:** Spawn the connector process for this connection.

**Idempotent:** Calling start on an already-running connection returns
`already_running: true` without side effects.

**Response (200):**

```json
{
  "connection_id": "...",
  "package_key": "telegram",
  "version": "1.0.0",
  "already_running": false,
  "process": { "pid": 12345 }
}
```

**Errors:**

- 400 `validation_error` — connection or package inactive
- 400 `manifest_invalid` — stored manifest failed to parse
- 403 `permission_denied` — operator has not granted required permissions
- 409 `connector_contract_mismatch` — manifest declares unsupported
  `api_contract`
- 503 `restart_backoff` — connector crashed repeatedly in a short window

### 13.6 Stop Connection

```
POST /api/automation/v1/connections/{connection_id}/stop
```

**Idempotent:** Stopping a stopped connection returns `was_running: false`.

**Response (200):**

```json
{
  "connection_id": "...",
  "package_key": "telegram",
  "version": "1.0.0",
  "was_running": true
}
```

### 13.7 Grant Permissions

```
POST /api/automation/v1/connections/{connection_id}/permissions
```

**Purpose:** Grant the operator's approval for the package's declared
permissions. This is required before a connection can be started.

**Request body:**

```json
{
  "network": true,
  "filesystem": false
}
```

**Note:** Permissions are **per-package**, not per-connection. Two
connections backed by the same package share the grant.

**Response (200):**

```json
{
  "connection_id": "...",
  "package_key": "telegram",
  "granted": {
    "network": true,
    "filesystem": false
  }
}
```

### 13.8 Set Secret

```
POST /api/automation/v1/connections/{connection_id}/secrets/{secret_key}
```

**Purpose:** Encrypt and store a secret for this connection.

**Request body:**

```json
{ "plaintext": "1234567890:ABCDEFGHIJKLMNOPQRSTUVWXYZ" }
```

**Response (201):**

```json
{
  "connection_id": "...",
  "secret_key": "bot_token",
  "backend": "encrypted_db",
  "algorithm": "aes-256-gcm"
}
```

**Backend values:**

- `keyring` — OS keyring (Windows Credential Manager, macOS Keychain,
  Linux Secret Service)
- `encrypted_db` — AES-256-GCM ciphertext in `connection_secrets`

The platform prefers `keyring` and falls back to `encrypted_db`. The
response tells you which was used.

**Idempotent:** Setting the same `(connection_id, secret_key)` overwrites
in place.

**Errors:**

- 400 `validation_error` — empty plaintext
- 404 `not_found` — connection not found
- 500 `secret_store_error` — master key missing, keyring broken

### 13.9 Delete Secret

```
DELETE /api/automation/v1/connections/{connection_id}/secrets/{secret_key}
```

**Response (200):**

```json
{
  "connection_id": "...",
  "secret_key": "bot_token",
  "deleted": true
}
```

`deleted: false` when the secret was already gone (idempotent).

**Errors:**

- 404 `not_found` — connection not found
- 500 `secret_store_error` — keyring unreachable

---

## 14. Connectors Endpoints

### 14.1 List Connector Packages

```
GET /api/automation/v1/connectors?status=active
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `status` | string | `active` (`active`, `disabled`, `all`) |

**Response (200):**

```json
{
  "items": [
    {
      "package_id": "01a2480a-...",
      "package_key": "telegram",
      "version": "1.0.0",
      "name": "Telegram",
      "source": "bundled",
      "source_hash": "a1b2c3d4...",
      "status": "active",
      "manifest": {
        "id": "telegram",
        "name": "Telegram",
        "version": "1.0.0",
        "api_contract": "peldrun.connector.v1",
        "auth": { "type": "bot_token" },
        "capabilities": {
          "inbound_events": ["message.received"],
          "outbound_actions": ["message.send"]
        },
        "permissions": {
          "network": true,
          "filesystem": false
        }
      },
      "approved_permissions": {
        "network": true,
        "filesystem": false
      }
    }
  ],
  "count": 1
}
```

### 14.2 Get Connector Package

```
GET /api/automation/v1/connectors/{package_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

### 14.3 Install Connector Package

```
POST /api/automation/v1/connectors/install
```

**Content type:** `multipart/form-data`

**Request:**

```
Content-Type: multipart/form-data; boundary=----WebKitFormBoundary...
Content-Disposition: form-data; name="file"; filename="slack-1.0.0.zip"

<binary ZIP data>
```

**Behavior:**

1. Extract the ZIP to a temp directory.
2. Parse `manifest.json` from the archive root.
3. Validate against the manifest schema.
4. Reject if a package with the same `(package_key, version)` exists.
5. Reject if a `bundled/<package_key>/` exists (bundled cannot be
   overridden).
6. Move the extracted directory to `installed/<package_key>-<version>/`.
7. Insert a row in `connector_packages`.

**Response (201):**

```json
{
  "package": { ... },
  "source_hash": "a1b2c3d4...",
  "installed_dir": "/path/to/packages/installed/slack-1.0.0"
}
```

**Errors:**

- 400 `invalid_upload` — file is not a `.zip`
- 400 `empty_upload` — zero-byte upload
- 400 `validation_error` — missing manifest, invalid JSON, invalid schema,
  or bundled collision
- 409 `concurrency_error` — same `(package_key, version)` already installed

### 14.4 Uninstall Connector Package

```
DELETE /api/automation/v1/connectors/{package_id}
```

**Behavior:**

1. Reject if the package is bundled (cannot uninstall).
2. Move the directory to `<packages>/.trash/<package_key>-<version>-<uuid>`.
3. Transition the `connector_packages.status` to `disabled`.
4. Best-effort delete the trash directory.

**Note:** The DB row is not deleted; it is disabled. Historical
connections and runs still resolve their `package_id`.

**Response (200):**

```json
{
  "package_key": "slack",
  "version": "1.0.0",
  "removed_dir": "/path/to/packages/installed/slack-1.0.0"
}
```

`removed_dir` is `null` when the directory was already absent (only the DB
was reconciled).

**Errors:**

- 400 `validation_error` — bundled package
- 404 `not_found`

---

## 15. Cases Endpoints

### 15.1 List Cases

```
GET /api/automation/v1/cases?project_id=X&status=all&limit=50
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `project_id` | string | — |
| `status` | string | `all` |
| `contact_id` | string | — |
| `connection_id` | string | — |
| `limit` | int | 50 |

**Statuses:** `open`, `waiting_customer`, `waiting_human`,
`waiting_approval`, `resolved`, `closed`, `all`.

**Response (200):**

```json
{
  "items": [
    {
      "case_id": "01a24810-...",
      "project_id": "proj-1",
      "contact_id": "01a24811-...",
      "connection_id": "01a24809-...",
      "external_thread_key": "telegram:123456789",
      "status": "open",
      "priority": "medium",
      "subject": "Order status",
      "category": null,
      "assigned_to": null,
      "resolved_at": null,
      "closed_at": null,
      "metadata": {},
      "created_at": "2026-12-06T14:00:00Z",
      "updated_at": "2026-12-06T14:05:00Z",
      "allowed_transitions": ["waiting_customer", "waiting_human", "waiting_approval", "resolved", "closed"]
    }
  ],
  "count": 1
}
```

### 15.2 Get Case with Messages

```
GET /api/automation/v1/cases/{case_id}
```

**Response (200):**

```json
{
  "case": { ... as in list ... },
  "messages": [
    {
      "message_id": "01a24812-...",
      "case_id": "01a24810-...",
      "direction": "inbound",
      "channel": "telegram",
      "sender": "user-12345",
      "content_text": "Where is my order?",
      "content_html": null,
      "external_message_id": "tg-msg-42",
      "thread_id": "telegram:123456789",
      "attachments": [],
      "delivery_status": null,
      "related_run_id": null,
      "context_references": [],
      "created_at": "2026-12-06T14:00:00Z",
      "updated_at": "2026-12-06T14:00:00Z"
    }
  ]
}
```

**Errors:**

- 404 `not_found`

### 15.3 List Case Messages

```
GET /api/automation/v1/cases/{case_id}/messages
```

**Purpose:** Same as §15.2 but returns only the messages array (no case
metadata). Useful for polling the thread without re-fetching the case.

**Response (200):** Array of message objects (as in §15.2).

### 15.4 Get Case Timeline

```
GET /api/automation/v1/cases/{case_id}/timeline
```

**Purpose:** UI-friendly projection of the messages. Groups by direction
and includes display metadata.

**Response (200):**

```json
{
  "case_id": "...",
  "entries": [
    {
      "at": "2026-12-06T14:00:00Z",
      "kind": "inbound",
      "message_id": "...",
      "actor": "user-12345",
      "text": "Where is my order?",
      "delivery_status": null,
      "related_run_id": null
    },
    {
      "at": "2026-12-06T14:05:00Z",
      "kind": "draft",
      "message_id": "...",
      "actor": "automation:auto-1",
      "text": "Your order ships today.",
      "delivery_status": null,
      "related_run_id": "run-1"
    }
  ],
  "count": 2
}
```

**Kinds:** `inbound`, `outbound`, `draft`, `internal_note`, `system_event`.

### 15.5 Create Draft Reply

```
POST /api/automation/v1/cases/{case_id}/drafts
```

**Purpose:** Record a draft reply on the case timeline. Nothing is sent.

**Request body:**

```json
{
  "content_text": "Your order ships today.",
  "sender": "automation:auto-1",
  "channel": "telegram",
  "related_run_id": "run-1",
  "context_references": [
    {
      "source_type": "project_knowledge",
      "source_id": "doc-1",
      "chunk_id": "chunk-3",
      "content_hash": "sha256:abc..."
    }
  ]
}
```

**Fields:**

| Field | Type | Required | Notes |
|---|---|---|---|
| `content_text` | string | ✅ | 1-20000 chars |
| `sender` | string | ✅ | `automation:auto-1` or `operator:alice` |
| `channel` | string | — | Auto-detected from newest message |
| `related_run_id` | string | — | FK to runs.id |
| `context_references` | array | — | Provenance refs |

**Response (200):**

```json
{
  "case": { ... status now "waiting_approval" ... },
  "message": { ... direction "draft" ... },
  "case_waiting_approval": true
}
```

**Side effect:** If the case was in `open` state and the transition to
`waiting_approval` is legal, the case status is changed.

### 15.6 Send Reply

```
POST /api/automation/v1/cases/{case_id}/reply
```

**Purpose:** Queue a reply for delivery via the outbox. Nothing is sent
synchronously.

**Request headers:** `Idempotency-Key: <token>` (recommended).

**Request body:**

```json
{
  "sender": "operator:alice",
  "draft_message_id": "01a24813-..."
}
```

Or, for an inline reply (no pre-existing draft):

```json
{
  "sender": "operator:alice",
  "content_text": "Checking with the warehouse.",
  "subject": "Re: Order status"
}
```

**Fields:**

| Field | Type | Required | Notes |
|---|---|---|---|
| `sender` | string | ✅ | Actor |
| `draft_message_id` | string | One of these | Promote an existing draft |
| `content_text` | string | One of these | Write a fresh reply |
| `subject` | string | — | Email subject |
| `reply_key` | string | — | Fallback for Idempotency-Key header |
| `mark_waiting_customer` | bool | — | Default true |

**Exactly one of `draft_message_id` or `content_text`** must be supplied.

**Response (200):**

```json
{
  "case": { ... status "waiting_customer" ... },
  "message": { ... direction "outbound" ... },
  "outbox_item_id": "01a24814-...",
  "delivery_status": "queued",
  "promoted_draft": true
}
```

**Errors:**

- 400 `validation_error` — neither/both of draft/content, case closed,
  draft from another case, contact has no identity on channel
- 404 `not_found` — case, contact, or draft not found

**Idempotency:** Replaying the same request with the same
`Idempotency-Key` produces one delivery, not two.

### 15.7 Escalate Case

```
POST /api/automation/v1/cases/{case_id}/escalate
```

**Purpose:** Move the case to `waiting_human` and record why.

**Request body:**

```json
{
  "reason": "Customer mentions legal action",
  "actor": "automation:auto-1",
  "assign_to": "operator:alice"
}
```

**Response (200):** Updated case with `status: "waiting_human"`.

**Errors:**

- 400 `invalid_transition`
- 404 `not_found`

### 15.8 Change Case Status

```
POST /api/automation/v1/cases/{case_id}/status
```

**Purpose:** Apply an explicit lifecycle transition. Used by the UI when
the operator clicks a status button.

**Request body:**

```json
{
  "target_status": "resolved",
  "actor": "operator:alice",
  "reason": "Answered on the phone"
}
```

**Response (200):** Updated case.

**Errors:**

- 400 `invalid_transition` — with `allowed` list in `extra`
- 404 `not_found`

**Side effect:** If `reason` is provided, a `system_event` message is
appended to the case timeline.

### 15.9 Create Case Task

```
POST /api/automation/v1/cases/{case_id}/tasks
```

**Purpose:** Create a project task linked to this case.

**Request body:**

```json
{
  "title": "Refund request review",
  "description": "Customer requested refund for order #123",
  "priority": "high",
  "assignee": "operator:alice",
  "actor": "operator:alice",
  "idempotency_key": "case-1:refund-review"
}
```

**Response (200):**

```json
{
  "task_id": "task-abc...",
  "project_id": "proj-1",
  "status": "todo",
  "title": "Refund request review"
}
```

**Behavior:**

- If a task with the same `(idempotency_key)` exists in a different
  project, returns 400.
- If it exists in the same project, returns the existing task.
- Otherwise creates a new task with `metadata.case_id` set.
- If the task adapter supports `CaseAwareTaskPort`, also creates a
  first-class `task_case_links` row.

**Errors:**

- 400 `case_not_project_scoped` — global cases cannot own project tasks
- 404 `not_found` — case not found

---

## 16. Contacts Endpoints

### 16.1 List Contacts

```
GET /api/automation/v1/contacts?project_id=X&merged=false&limit=50
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `project_id` | string | — |
| `merged` | bool | false |
| `limit` | int | 50 |

**Response (200):**

```json
{
  "items": [
    {
      "contact_id": "01a24811-...",
      "project_id": "proj-1",
      "display_name": "Alice",
      "identities": [
        {
          "kind": "telegram",
          "value": "123456789",
          "verified": false,
          "disabled": false
        }
      ],
      "merged_into": null,
      "consent_state": null,
      "metadata": {},
      "created_at": "2026-12-01T10:00:00Z",
      "updated_at": "2026-12-01T10:00:00Z"
    }
  ],
  "count": 1
}
```

### 16.2 Get Contact

```
GET /api/automation/v1/contacts/{contact_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

---

## 17. Events Endpoints

### 17.1 List Inbox Events

```
GET /api/automation/v1/events?status=pending&connection_id=X&event_type=Y&limit=50
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `status` | string | — |
| `connection_id` | string | — |
| `event_type` | string | — |
| `limit` | int | 50 |

**Statuses:** `pending`, `processing`, `done`, `dead`.

**Response (200):**

```json
{
  "items": [
    {
      "event_id": "01a24815-...",
      "connection_id": "01a24809-...",
      "external_event_id": "tg-msg-42",
      "event_type": "telegram.message.received",
      "payload": {
        "channel_kind": "telegram",
        "content": "Where is my order?",
        "sender_external_id": "123456789"
      },
      "status": "done",
      "attempt": 1,
      "max_attempts": 3,
      "available_at": "2026-12-06T14:00:00Z",
      "lease_owner": null,
      "lease_expires_at": null,
      "processed_at": "2026-12-06T14:00:05Z",
      "error": null,
      "created_at": "2026-12-06T14:00:00Z",
      "updated_at": "2026-12-06T14:00:05Z"
    }
  ],
  "count": 1
}
```

### 17.2 Replay Event

```
POST /api/automation/v1/events/{event_id}/replay
```

**Purpose:** Requeue a failed or dead event for a fresh dispatch.

**Behavior:**

- Resets `status` to `pending`, `attempt` to 0.
- Sets `available_at` to now (so the next inbox_worker pass picks it up).
- Clears `lease_owner`, `lease_expires_at`, `error_json`.

**Response (200):** Updated event.

**Errors:**

- 404 `not_found`
- 409 `concurrency_error` — event is currently leased by a worker

---

## 18. Deliveries Endpoints

### 18.1 List Outbox Items

```
GET /api/automation/v1/deliveries?status=pending&limit=50
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `status` | string | — |
| `limit` | int | 50 |

**Response (200):**

```json
{
  "items": [
    {
      "outbox_id": "01a24816-...",
      "run_id": null,
      "case_id": "01a24810-...",
      "connection_id": "01a24809-...",
      "channel_kind": "telegram",
      "status": "pending",
      "attempts": 0,
      "max_attempts": 3,
      "available_at": "2026-12-06T14:05:00Z",
      "leased_by": null,
      "lease_expires_at": null,
      "last_error": null,
      "external_message_id": null,
      "sent_at": null,
      "created_at": "2026-12-06T14:05:00Z",
      "updated_at": "2026-12-06T14:05:00Z"
    }
  ],
  "count": 1
}
```

**Note:** The `payload` field is not returned by the list endpoint because
it may contain sensitive message content. Use `GET /{outbox_id}` to fetch
a specific item with payload.

### 18.2 Get Outbox Item

```
GET /api/automation/v1/deliveries/{outbox_id}
```

**Response (200):** Full item including `payload`.

**Errors:**

- 404 `not_found`

### 18.3 Reconcile Uncertain Delivery

```
POST /api/automation/v1/deliveries/{outbox_id}/reconcile
```

**Purpose:** Manually resolve an `uncertain` outbox item (network timeout
— did the send succeed or not?).

**Request body:**

```json
{
  "resolution": "sent",
  "external_message_id": "tg-msg-42",
  "note": "Verified in Telegram client"
}
```

Or:

```json
{
  "resolution": "dead",
  "note": "Message never arrived"
}
```

**Response (200):** Updated outbox item.

**Errors:**

- 400 `validation_error` — item is not in `uncertain` status
- 404 `not_found`

**Note:** This is the ONLY way to move an `uncertain` item to a terminal
state. Auto-retry is disabled.

---

## 19. Approvals Endpoints

### 19.1 List Approvals

```
GET /api/automation/v1/approvals?status=pending&run_id=X&limit=50
```

**Query parameters:**

| Parameter | Type | Default |
|---|---|---|
| `status` | string | `pending` (`pending`, `approved`, `rejected`, `expired`, `all`) |
| `run_id` | string | — |
| `limit` | int | 50 |

**Response (200):**

```json
{
  "items": [
    {
      "approval_id": "01a24817-...",
      "decision_id": "01a24818-...",
      "run_id": "01a24807-...",
      "automation_id": "01a24805-...",
      "action_type": "send.telegram",
      "action_ref": "step:send",
      "payload": {
        "chat_id": "123456789",
        "text": "Your order ships today."
      },
      "status": "pending",
      "requested_at": "2026-12-06T14:00:00Z",
      "expires_at": "2026-12-06T15:00:00Z",
      "decided_at": null,
      "decided_by": null,
      "reason": null
    }
  ],
  "count": 1
}
```

### 19.2 Get Approval

```
GET /api/automation/v1/approvals/{approval_id}
```

**Response (200):** Same shape as list item.

**Errors:**

- 404 `not_found`

### 19.3 Decide Approval

```
POST /api/automation/v1/approvals/{approval_id}/decision
```

**Request body:**

```json
{
  "decision": "approve",
  "actor": "operator:alice",
  "reason": "Legitimate refund request"
}
```

Or:

```json
{
  "decision": "reject",
  "actor": "operator:alice",
  "reason": "Amount exceeds policy limit"
}
```

**Response (200):** Updated approval with `status: "approved"` or
`"rejected"`.

**Side effect:**

- On `approve`: the run is re-enqueued. On execution, the broker finds the
  approved decision and allows the action.
- On `reject`: the run is failed. The step is not retried.

**Errors:**

- 400 `validation_error` — approval is not pending (already decided or
  expired)
- 404 `not_found`

---

## 20. Common Workflows

### 20.1 Create an Automation from Scratch

```
1. POST /automations                        → automation_id
2. POST /workflows/by-automation/{id}       → workflow definition
3. POST /schedules (if schedule trigger)    → schedule row
   OR rely on auto-synced event subscriptions
4. POST /automations/{id}/validate          → check findings
5. POST /automations/{id}/dry-run           → preview execution plan
6. POST /runs (or wait for trigger)         → run created + queued
7. GET /runs/{run_id}                       → poll for status
```

### 20.2 Configure a Telegram Bot

```
1. GET /connectors?status=active            → find telegram package_id
2. POST /connections                         → create connection
3. POST /connections/{id}/permissions        → grant network: true
4. POST /connections/{id}/secrets/bot_token  → store bot token
5. POST /connections/{id}/test               → verify connectivity
6. POST /connections/{id}/start              → spawn connector process
```

### 20.3 Handle an Inbound Customer Message

This is the critical path. It happens automatically once you've created
an automation with an event trigger for `telegram.message.received`.

```
1. [Telegram] → message arrives
2. [Connector] → sends JSON-RPC event to automation service
3. [inbox_worker] → ingests event into inbox_events
4. [inbox_worker] → dispatches event to subscriptions
5. [run_worker] → executes the automation's workflow
6. [workflow] → trigger step calls process_inbound_message
7. [support] → resolve contact, match case, add inbound message
8. [workflow] → ai_task step drafts a reply
9. [workflow] → action step calls broker → requires approval
10. [approvals] → operator receives approval request
11. [operator] → approves via POST /approvals/{id}/decision
12. [run_worker] → re-executes, sends via outbox
13. [outbox_worker] → delivers message to Telegram
14. [support] → case status updated to waiting_customer
```

**What the UI must show at each stage:**

- Events arriving: `GET /events?status=pending`
- Runs in progress: `GET /runs?status=running`
- Approvals pending: `GET /approvals?status=pending`
- Case timeline: `GET /cases/{id}/timeline`

### 20.4 Debug a Failed Run

```
1. GET /runs/{run_id}                        → status, error
2. GET /runs/{run_id}/steps                  → (endpoint pending; use DB directly for now)
3. GET /events?run_id={run_id}               → source event
4. GET /approvals?run_id={run_id}            → if paused for approval
```

Note: `/runs/{run_id}/steps` is not yet exposed. For now, the run's `error`
field usually contains the failure reason. A dedicated step endpoint is
planned.

### 20.5 Reconcile an Uncertain Delivery

```
1. GET /deliveries?status=uncertain          → find the item
2. GET /deliveries/{id}                      → see payload
3. (Manually verify via external service — e.g., check Telegram)
4. POST /deliveries/{id}/reconcile           → mark sent or dead
```

---

## 21. Endpoint Summary

Complete list of all 62 endpoints.

### Health (2)
- `GET  /healthz`
- `GET  /readyz`

### Automations (11)
- `GET    /automations`
- `POST   /automations`
- `GET    /automations/{id}`
- `PATCH  /automations/{id}`
- `DELETE /automations/{id}`
- `POST   /automations/{id}/pause`
- `POST   /automations/{id}/resume`
- `POST   /automations/{id}/enable`
- `POST   /automations/{id}/disable`
- `POST   /automations/{id}/validate`
- `POST   /automations/{id}/dry-run`

### Workflows (4)
- `GET  /workflows/by-automation/{automation_id}`
- `POST /workflows/by-automation/{automation_id}`
- `POST /workflows/by-automation/{automation_id}/validate`
- `GET  /workflows/{definition_id}/versions/{version}`

### Runs (4)
- `GET  /runs`
- `POST /runs`
- `GET  /runs/{run_id}`
- `POST /runs/{run_id}/cancel`

### Schedules (8)
- `GET    /schedules`
- `POST   /schedules`
- `GET    /schedules/{id}`
- `PATCH  /schedules/{id}`
- `POST   /schedules/{id}/pause`
- `POST   /schedules/{id}/resume`
- `DELETE /schedules/{id}`
- `POST   /schedules/{id}/preview`

### Triggers (2)
- `GET  /triggers/by-automation/{automation_id}`
- `POST /triggers/validate`

### Connections (9)
- `GET    /connections`
- `POST   /connections`
- `GET    /connections/{id}`
- `POST   /connections/{id}/test`
- `POST   /connections/{id}/start`
- `POST   /connections/{id}/stop`
- `POST   /connections/{id}/permissions`
- `POST   /connections/{id}/secrets/{secret_key}`
- `DELETE /connections/{id}/secrets/{secret_key}`

### Connectors (4)
- `GET    /connectors`
- `GET    /connectors/{package_id}`
- `POST   /connectors/install`
- `DELETE /connectors/{package_id}`

### Cases (9)
- `GET  /cases`
- `GET  /cases/{case_id}`
- `GET  /cases/{case_id}/messages`
- `GET  /cases/{case_id}/timeline`
- `POST /cases/{case_id}/drafts`
- `POST /cases/{case_id}/reply`
- `POST /cases/{case_id}/escalate`
- `POST /cases/{case_id}/status`
- `POST /cases/{case_id}/tasks`

### Contacts (2)
- `GET /contacts`
- `GET /contacts/{contact_id}`

### Events (2)
- `GET  /events`
- `POST /events/{event_id}/replay`

### Deliveries (3)
- `GET  /deliveries`
- `GET  /deliveries/{outbox_id}`
- `POST /deliveries/{outbox_id}/reconcile`

### Approvals (3)
- `GET  /approvals`
- `GET  /approvals/{approval_id}`
- `POST /approvals/{approval_id}/decision`

**Total: 62 endpoints.**

### Endpoints NOT yet implemented (deferred)

- `GET /runs/{run_id}/steps` — inspect step runs (planned)
- `GET /runs/{run_id}/events` — SSE stream of run progress (planned)
- `GET /usage` — token usage summary per automation/project (planned)
- `GET /metrics` — Prometheus-style metrics (planned)

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Frontend developers, API consumers, integration engineers
- **Source of truth**: The live OpenAPI schema at `/openapi.json` is
  authoritative. This document is a human-readable companion that explains
  the *why* and provides workflow examples.
- **Enforcement**: Any endpoint added, changed, or removed must be
  documented here in the same PR. Any breaking change to a request or
  response shape requires a version bump.
- **Testing**: Every documented endpoint has at least one integration test
  in `tests/integration/`. If you find an endpoint without a test, that is
  a bug — file it.
