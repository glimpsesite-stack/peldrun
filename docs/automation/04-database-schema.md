 docs/automation/04-database-schema.md

# PELDRUN Automation — Database Schema

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md`, `02-architecture.md`, and `03-domain-model.md` first.

---

## Table of Contents

1. [Database Overview](#1-database-overview)
2. [Conventions](#2-conventions)
3. [Migration History](#3-migration-history)
4. [Table Reference — Automation Context](#4-table-reference--automation-context)
5. [Table Reference — Workflow Context](#5-table-reference--workflow-context)
6. [Table Reference — Execution Context](#6-table-reference--execution-context)
7. [Table Reference — Trigger Context](#7-table-reference--trigger-context)
8. [Table Reference — Connector Context](#8-table-reference--connector-context)
9. [Table Reference — Policy Context](#9-table-reference--policy-context)
10. [Table Reference — Support Context](#10-table-reference--support-context)
11. [Table Reference — Delivery Context](#11-table-reference--delivery-context)
12. [Table Reference — Knowledge Context](#12-table-reference--knowledge-context)
13. [Table Reference — Accounting Context](#13-table-reference--accounting-context)
14. [Foreign Key Reference](#14-foreign-key-reference)
15. [Index Reference](#15-index-reference)
16. [Common Queries](#16-common-queries)
17. [Schema Evolution Guidelines](#17-schema-evolution-guidelines)

---

## 1. Database Overview

The automation subsystem uses **SQLite** in WAL mode as its storage engine.
The database file lives at:

```
<PELDRUN_DATA>/automation.db
```

With its WAL companions:

```
<PELDRUN_DATA>/automation.db-wal
<PELDRUN_DATA>/automation.db-shm
```

### 1.1 Why SQLite

- **Local-first.** Single-user deployment, no external DB service.
- **Transactional.** Full ACID guarantees with WAL.
- **Portable.** One file; trivial backup and migration.
- **Well-known.** No exotic behavior; every ORM supports it.
- **Durable enough.** WAL with `synchronous=NORMAL` survives process
  crashes; only OS-level crashes risk losing the last ~1 second of writes
  (accepted trade-off for local single-user).

### 1.2 Configuration

The engine is created with:

```python
create_async_engine(
    f"sqlite+aiosqlite:///{db_path}",
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)
```

Each connection sets:

```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```

### 1.3 Table Count

| Context | Tables | Purpose |
|---|---|---|
| Automation | 2 | automations, automation_versions |
| Workflow | 3 | workflow_definitions, workflow_versions, workflow_steps |
| Execution | 2 | runs, run_steps |
| Trigger | 3 | run_queue, schedules, inbox_events, event_subscriptions |
| Connector | 4 | connector_packages, connections, connection_secrets, connection_state |
| Policy | 3 | policies, policy_decisions, approvals |
| Support | 4 | contacts, contact_identities, cases, case_messages |
| Delivery | 2 | outbox, delivery_attempts |
| Knowledge | 4 | knowledge_sources, knowledge_docs, knowledge_chunks, knowledge_fts |
| Accounting | 2 | usage_ledger, budget_reservations |

**Total: 29 tables** (excluding indexes and FTS5 internal tables).

---

## 2. Conventions

### 2.1 Naming

- **Tables:** snake_case, plural (`automations`, `cases`, `runs`).
- **Columns:** snake_case, singular (`automation_id`, `created_at`).
- **Indexes:** `ix_<table>_<columns>` for regular indexes,
  `uq_<table>_<columns>` for unique constraints.
- **Foreign keys:** `<referenced_table_singular>_id` (e.g. `automation_id`).

### 2.2 Types

SQLite is dynamically typed, but we enforce schema via SQLAlchemy types:

| Domain concept | SQLAlchemy type | SQLite storage |
|---|---|---|
| UUIDv7 | `String(36)` | TEXT |
| ISO 8601 timestamp | `String(30)` | TEXT |
| Boolean | `Integer` (0/1) | INTEGER |
| Enum | `String(N)` (value) | TEXT |
| Integer | `Integer` | INTEGER |
| Float | `Float` | REAL |
| JSON blob | `Text` | TEXT |
| FTS5 virtual | `VIRTUAL TABLE` | FTS5 |

### 2.3 Timestamps

All timestamps are **ISO 8601 UTC strings**:

```
"2026-12-06T14:30:00Z"          (canonical)
"2026-12-06T14:30:00+00:00"     (accepted on parse)
```

String comparison works lexicographically because all strings are
normalized to the same format. **Never** store naive timestamps or local
time.

### 2.4 IDs

All primary keys are **UUIDv7** (time-ordered, sortable, globally unique).
UUIDv7 embeds a millisecond timestamp in the first 48 bits, so
`ORDER BY id ASC` is approximately `ORDER BY created_at ASC` without an
index. This is used implicitly in a few places but **never** relied upon —
all ordering queries use explicit `created_at` columns.

### 2.5 JSON Storage

JSON blobs are stored as `TEXT` with:

- `ensure_ascii=False` (preserve non-ASCII characters, needed for Arabic)
- `sort_keys=True` (deterministic hashes for idempotency and change
  detection)

Example: `{"description": "طلب جديد", "priority": "high"}` is stored
literally with UTF-8 bytes, not escaped as `\u...`.

### 2.6 Soft Delete

Only `automations` uses soft delete (`deleted_at` column). Other entities
either use hard delete (`DELETE FROM ...`) or a status column
(`status = 'disabled'`).

---

## 3. Migration History

All migrations live under `migrations/versions/`. They are applied at
startup via `alembic upgrade head`.

| # | Revision ID | Description |
|---|---|---|
| 1 | `c58db5777d6c` | Initial schema: automations, workflow_definitions, workflow_versions, workflow_steps |
| 2 | `fd26beb631e0` | Execution tables: runs, run_steps |
| 3 | `c47658bd6e58` | Durable queue: run_queue |
| 4 | `e5f6a1b2c3d4` | Schedules: schedules |
| 5 | `a7b8c9d0e1f2` | Knowledge index: knowledge_sources, knowledge_docs, knowledge_chunks, knowledge_fts (FTS5) |
| 6 | `b8c9d0e1f2a3` | Accounting: usage_ledger, budget_reservations |
| 7 | `c9d0e1f2a3b4` | Policy: policies, policy_decisions, approvals |
| 8 | `d0e1f2a3b4c5` | Connector: connector_packages, connections, connection_secrets, connection_state |
| 9 | `e1f2a3b4c5d6` | Outbox: outbox, delivery_attempts |
| 10 | `a1b2c3d4e5f6` | Add approved_permissions_json to connector_packages |
| 11 | `f2a3b4c5d6e7` | Support: contacts, contact_identities, cases, case_messages |
| 12 | `g3b4c5d6e7f8` | Event: inbox_events, event_subscriptions |
| 13 | `h4c5d6e7f8a9` | Add case_id and nullable run_id to outbox |

**Current head:** `h4c5d6e7f8a9`.

**Never edit an applied migration.** If a column needs changing, add a
new migration. The schema on disk must match the migration history exactly.

---

## 4. Table Reference — Automation Context

### 4.1 `automations`

The aggregate root of the automation definition.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `scope_type` | `String(20)` | NOT NULL | `"global"` or `"project"` |
| `project_id` | `String(36)` | NULL | Required for project scope |
| `name` | `String(200)` | NOT NULL | Display name |
| `description` | `Text` | NULL | Free-form |
| `status` | `String(20)` | NOT NULL, DEFAULT `"enabled"` | Lifecycle |
| `workflow_version` | `Integer` | NOT NULL | Active workflow version |
| `model_provider_id` | `String(100)` | NOT NULL | e.g. `"deepseek"` |
| `model_model_id` | `String(200)` | NOT NULL | e.g. `"deepseek-chat"` |
| `model_connection_id` | `String(36)` | NULL | FK to `connections.id` |
| `triggers_json` | `Text` | NOT NULL, DEFAULT `"[]"` | Serialized triggers |
| `context_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Context config |
| `policies_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Allowed actions |
| `budgets_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Token budgets |
| `concurrency_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Overlap policy |
| `failure_policy_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Retry config |
| `retention_policy_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Retention config |
| `revision` | `Integer` | NOT NULL, DEFAULT `1` | Optimistic concurrency |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `deleted_at` | `String(30)` | NULL | Soft delete marker |

**Indexes:**

- `ix_automations_scope_project` on `(scope_type, project_id)` — for
  `list_for_project` and `list_global`.
- `ix_automations_status` on `status`.
- `ix_automations_deleted_at` on `deleted_at`.

**Triggers payload shape:** see `03-domain-model.md §7` for the four
trigger types (`manual`, `schedule`, `event`, `condition`).

**Migration:** #1.

### 4.2 `automation_versions`

Immutable snapshots of the automation definition at each edit.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `automation_id` | `String(36)` | NOT NULL, FK → `automations.id` ON DELETE CASCADE | Parent |
| `version` | `Integer` | NOT NULL | Monotonic |
| `snapshot_json` | `Text` | NOT NULL | Full serialized definition |
| `created_by` | `String(200)` | NOT NULL | Actor |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_automation_versions_automation_version` on
`(automation_id, version)`.

**Index:** `ix_automation_versions_automation_id` on `automation_id`.

**Migration:** #1 (added in initial schema, refined in later migration as
needed).

**Note:** `automation_versions` is INSERT-only. No UPDATE, no DELETE (except
via CASCADE from parent deletion or retention policy).

---

## 5. Table Reference — Workflow Context

### 5.1 `workflow_definitions`

One per automation. The logical container.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `automation_id` | `String(36)` | NOT NULL, UNIQUE, FK → `automations.id` ON DELETE CASCADE | Owner |
| `name` | `String(200)` | NOT NULL | Display name |
| `current_version` | `Integer` | NOT NULL, DEFAULT `1` | Active version pointer |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_workflow_definitions_automation_id` on
`automation_id`. Enforces one workflow per automation.

**Migration:** #1.

### 5.2 `workflow_versions`

Immutable snapshots of the steps at a specific version.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `definition_id` | `String(36)` | NOT NULL, FK → `workflow_definitions.id` ON DELETE CASCADE | Parent |
| `version` | `Integer` | NOT NULL | Monotonic |
| `created_by` | `String(200)` | NOT NULL | Actor |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `metadata_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Optional metadata |

**Unique constraint:** `uq_workflow_versions_definition_version` on
`(definition_id, version)`.

**Index:** `ix_workflow_versions_definition_id` on `definition_id`.

**Migration:** #1.

**Note:** Versions are INSERT-only. A workflow edit creates a new row; the
old version remains for historical run reproducibility.

### 5.3 `workflow_steps`

One row per step in a version. Ordered by `order_index`.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 (row ID) |
| `workflow_version_id` | `String(36)` | NOT NULL, FK → `workflow_versions.id` ON DELETE CASCADE | Parent |
| `step_id` | `String(120)` | NOT NULL | Logical step ID (unique within version) |
| `order_index` | `Integer` | NOT NULL | Execution order |
| `type` | `String(30)` | NOT NULL | StepType value |
| `inputs_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Static inputs |
| `settings_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Step-specific settings |
| `output_schema_json` | `Text` | NULL | JSON schema for output |
| `next_on_success` | `String(120)` | NULL | Next step ID |
| `next_on_failure` | `String(120)` | NULL | Next step ID |
| `branches_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Condition → step ID |
| `retry_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Retry policy |
| `timeout_seconds` | `Integer` | NOT NULL, DEFAULT `60` | Per-step timeout |
| `permission` | `String(120)` | NULL | Required `ActionKind` |

**Unique constraint:** `uq_workflow_steps_version_step_id` on
`(workflow_version_id, step_id)`.

**Index:** `ix_workflow_steps_version_order` on
`(workflow_version_id, order_index)` — this is the primary read pattern
(load all steps for a version in order).

**Migration:** #1.

**Important:** `next_on_success` / `next_on_failure` / `branches_json`
reference `step_id` values **within the same version**. This is NOT a
foreign key constraint (SQLite cannot express a self-referencing FK on a
composite key without a subquery). Referential integrity is enforced by the
domain validator at compile time.

---

## 6. Table Reference — Execution Context

### 6.1 `runs`

One row per execution attempt of a workflow.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `automation_id` | `String(36)` | NOT NULL, FK → `automations.id` ON DELETE CASCADE | Parent automation |
| `project_id` | `String(36)` | NULL | Denormalized from scope |
| `workflow_version` | `Integer` | NOT NULL | Pinned version |
| `status` | `String(20)` | NOT NULL, DEFAULT `"pending"` | Lifecycle |
| `trigger_kind` | `String(20)` | NOT NULL | `manual`, `schedule`, `event`, `condition` |
| `trigger_event_id` | `String(36)` | NULL, FK → `inbox_events.id` ON DELETE SET NULL | Event source |
| `scheduled_for` | `String(30)` | NULL | Original fire slot for scheduled runs |
| `idempotency_key` | `String(128)` | NOT NULL, UNIQUE | Deduplication |
| `input_payload_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Trigger input |
| `output_payload_json` | `Text` | NULL | Final output |
| `error_json` | `Text` | NULL | Error details |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `started_at` | `String(30)` | NULL | When RUNNING entered |
| `finished_at` | `String(30)` | NULL | When terminal entered |

**Unique constraint:** `uq_runs_idempotency_key` on `idempotency_key`.

**Indexes:**

- `ix_runs_automation_created` on `(automation_id, created_at DESC)` —
  listing runs for an automation.
- `ix_runs_project_created` on `(project_id, created_at DESC)` — listing
  project runs.
- `ix_runs_status` on `status`.
- `ix_runs_idempotency` on `idempotency_key` (duplicate of UNIQUE but
  explicit for clarity).

**Migration:** #2.

**Note:** `idempotency_key` is the **primary deduplication primitive**.
Two attempts to create the same run produce one row.

### 6.2 `run_steps`

One row per step attempt within a run.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `run_id` | `String(36)` | NOT NULL, FK → `runs.id` ON DELETE CASCADE | Parent run |
| `step_id` | `String(120)` | NOT NULL | Logical step ID (from workflow) |
| `attempt` | `Integer` | NOT NULL | 1-indexed retry counter |
| `status` | `String(20)` | NOT NULL, DEFAULT `"pending"` | Lifecycle |
| `idempotency_key` | `String(128)` | NOT NULL, UNIQUE | `{run_id}:{step_id}:{attempt}` |
| `input_payload_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Step input |
| `output_payload_json` | `Text` | NULL | Step output |
| `error_json` | `Text` | NULL | Error details |
| `token_usage_json` | `Text` | NULL | Input/output tokens, cost |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `started_at` | `String(30)` | NULL | When RUNNING entered |
| `completed_at` | `String(30)` | NULL | When terminal entered |

**Unique constraint:** `uq_run_steps_idempotency_key` on
`idempotency_key`.

**Index:** `ix_run_steps_run_step` on `(run_id, step_id, attempt DESC)` —
the primary read pattern (check latest attempt for a step).

**Migration:** #2.

**Note:** A step may have multiple rows (attempt 1, 2, 3) if retries occur.
The executor skips a step if any attempt succeeded.

---

## 7. Table Reference — Trigger Context

### 7.1 `run_queue`

The durable queue of pending runs.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `run_id` | `String(36)` | NOT NULL, UNIQUE, FK → `runs.id` ON DELETE CASCADE | Item |
| `status` | `String(20)` | NOT NULL, DEFAULT `"pending"` | `pending`, `leased`, `completed`, `dead` |
| `priority` | `Integer` | NOT NULL, DEFAULT `0` | Higher = sooner |
| `attempt` | `Integer` | NOT NULL, DEFAULT `0` | Retry counter |
| `max_attempts` | `Integer` | NOT NULL, DEFAULT `3` | Retry limit |
| `available_at` | `String(30)` | NOT NULL | Earliest lease time |
| `leased_by` | `String(120)` | NULL | Worker ID |
| `lease_expires_at` | `String(30)` | NULL | Lease expiry |
| `last_error_json` | `Text` | NULL | Most recent error |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_run_queue_run_id` on `run_id` (one queue item
per run).

**Indexes:**

- `ix_run_queue_pickup` on `(status, available_at, priority DESC)` —
  the lease query.
- `ix_run_queue_lease` on `(status, lease_expires_at)` — the lease expiry
  recovery query.

**Migration:** #3.

### 7.2 `schedules`

One row per schedule trigger.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `automation_id` | `String(36)` | NOT NULL, FK → `automations.id` ON DELETE CASCADE | Owner |
| `kind` | `String(20)` | NOT NULL | `cron`, `interval`, `one_time` |
| `cron_expression` | `String(200)` | NULL | Required for cron kind |
| `interval_seconds` | `Integer` | NULL | Required for interval kind |
| `one_shot_at` | `String(30)` | NULL | Required for one_time kind |
| `timezone` | `String(60)` | NOT NULL, DEFAULT `"UTC"` | IANA TZ |
| `misfire_policy` | `String(20)` | NOT NULL, DEFAULT `"skip"` | `skip`, `run_once`, `catch_up` |
| `max_catch_up` | `Integer` | NOT NULL, DEFAULT `10` | Backfill cap |
| `state` | `String(20)` | NOT NULL, DEFAULT `"pending"` | `pending`, `claimed`, `paused`, `completed` |
| `next_fire_at` | `String(30)` | NULL | Next scheduled fire |
| `last_fire_at` | `String(30)` | NULL | Previous fire |
| `claimed_at` | `String(30)` | NULL | Lease timestamp |
| `claimed_by` | `String(120)` | NULL | Worker ID |
| `metadata_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Free-form |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `revision` | `Integer` | NOT NULL, DEFAULT `1` | Optimistic concurrency |

**Indexes:**

- `ix_schedules_state_next_fire` on `(state, next_fire_at)` — the claim
  query.
- `ix_schedules_automation` on `automation_id`.

**Migration:** #4.

### 7.3 `inbox_events`

Normalized inbound events from channels.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `connection_id` | `String(36)` | NOT NULL, FK → `connections.id` ON DELETE CASCADE | Source connection |
| `external_event_id` | `String(200)` | NOT NULL | Channel-side ID |
| `event_type` | `String(200)` | NOT NULL | e.g. `telegram.message.received` |
| `payload_json` | `Text` | NOT NULL | Full event payload |
| `status` | `String(20)` | NOT NULL, DEFAULT `"pending"` | `pending`, `processing`, `done`, `dead` |
| `attempt` | `Integer` | NOT NULL, DEFAULT `0` | Retry counter |
| `max_attempts` | `Integer` | NOT NULL, DEFAULT `3` | Retry limit |
| `available_at` | `String(30)` | NOT NULL | Earliest claim time |
| `lease_owner` | `String(120)` | NULL | Worker ID |
| `lease_expires_at` | `String(30)` | NULL | Lease expiry |
| `processed_at` | `String(30)` | NULL | When done |
| `error_json` | `Text` | NULL | Last error |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_inbox_events_connection_external` on
`(connection_id, external_event_id)`.

**Indexes:**

- `ix_inbox_events_status_available` on `(status, available_at, created_at)` —
  the claim query.
- `ix_inbox_events_lease` on `(status, lease_expires_at)` — the expiry
  recovery query.
- `ix_inbox_events_type` on `event_type` — for subscription filtering.

**Migration:** #12.

### 7.4 `event_subscriptions`

Denormalized projection of automation event triggers.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `automation_id` | `String(36)` | NOT NULL, FK → `automations.id` ON DELETE CASCADE | Subscriber |
| `project_id` | `String(36)` | NULL | Denormalized |
| `event_type` | `String(200)` | NULL | NULL matches any event type |
| `connection_id` | `String(36)` | NULL, FK → `connections.id` ON DELETE SET NULL | NULL matches any connection |
| `enabled` | `Integer` | NOT NULL, DEFAULT `1` | Boolean |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Index:**

- `ix_event_subscriptions_type_connection` on `(event_type, connection_id)` —
  the dispatch query.
- `ix_event_subscriptions_automation` on `automation_id`.

**Migration:** #12.

**Note:** This table is a **projection**, not the source of truth. The
source of truth is `automations.triggers_json`. The `SubscriptionManager`
keeps it in sync on every automation create/update.

---

## 8. Table Reference — Connector Context

### 8.1 `connector_packages`

Installed connector packages.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `package_key` | `String(100)` | NOT NULL | e.g. `"telegram"`, `"email-imap"` |
| `version` | `String(30)` | NOT NULL | SemVer-ish |
| `name` | `String(200)` | NOT NULL | Display name |
| `manifest_json` | `Text` | NOT NULL | Full manifest |
| `source` | `String(20)` | NOT NULL | `"bundled"` or `"installed"` |
| `source_hash` | `String(64)` | NOT NULL | SHA-256 of manifest file |
| `status` | `String(20)` | NOT NULL, DEFAULT `"active"` | `active`, `disabled` |
| `approved_permissions_json` | `Text` | NULL | `{"network": bool, "filesystem": bool}` |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_connector_packages_key_version` on
`(package_key, version)`.

**Migration:** #8, with #10 adding `approved_permissions_json`.

**Note:** Historical versions are kept. Installing v1.0.0 then v1.1.0
leaves both rows; the `active` one is determined by matching against
connections.

### 8.2 `connections`

One per configured channel instance.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `package_id` | `String(36)` | NOT NULL, FK → `connector_packages.id` ON DELETE RESTRICT | Package |
| `scope_type` | `String(20)` | NOT NULL | `"global"` or `"project"` |
| `project_id` | `String(36)` | NULL | Required for project |
| `name` | `String(200)` | NOT NULL | Display name |
| `status` | `String(20)` | NOT NULL, DEFAULT `"active"` | `active`, `disabled` |
| `health` | `String(30)` | NOT NULL, DEFAULT `"unknown"` | Last health probe |
| `config_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Non-secret config |
| `rate_limit_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Rate limit config |
| `last_tested_at` | `String(30)` | NULL | Last test time |
| `last_tested_result_json` | `Text` | NULL | Last test result |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `revision` | `Integer` | NOT NULL, DEFAULT `1` | Optimistic concurrency |
| `deleted_at` | `String(30)` | NULL | Soft delete |

**Indexes:**

- `ix_connections_scope_project` on `(scope_type, project_id)`.
- `ix_connections_package` on `package_id`.
- `ix_connections_status` on `status`.

**Migration:** #8.

**Note:** Secrets are NOT in `config_json`. They live in
`connection_secrets`, encrypted at rest.

### 8.3 `connection_secrets`

Encrypted secret material.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `connection_id` | `String(36)` | NOT NULL, FK → `connections.id` ON DELETE CASCADE | Owner |
| `secret_key` | `String(120)` | NOT NULL | e.g. `"bot_token"` |
| `backend` | `String(20)` | NOT NULL | `"keyring"` or `"encrypted_db"` |
| `storage_ref` | `String(500)` | NULL | Keyring reference (keyring backend only) |
| `ciphertext` | `Text` | NULL | Base64url(nonce ‖ ct ‖ tag) (encrypted_db only) |
| `nonce` | `String(30)` | NULL | Base64url nonce (encrypted_db only) |
| `algorithm` | `String(30)` | NULL | `"aes-256-gcm"` |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_connection_secrets_connection_key` on
`(connection_id, secret_key)`.

**Migration:** #8.

**Critical invariant:** Either `storage_ref` is set (keyring) OR
(`ciphertext`, `nonce`, `algorithm`) are set (encrypted_db). Never both.

**Encryption AAD:** `f"{project_id or 'global'}|{connection_id}|{secret_key}"`.
Copying the ciphertext column to a different row fails authentication.

### 8.4 `connection_state`

Small mutable state (offsets, UIDs).

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `connection_id` | `String(36)` | NOT NULL, FK → `connections.id` ON DELETE CASCADE | Owner |
| `state_key` | `String(120)` | NOT NULL | e.g. `"telegram_offset"` |
| `value_json` | `Text` | NOT NULL | Arbitrary JSON value |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_connection_state_connection_key` on
`(connection_id, state_key)`.

**Migration:** #8.

**Usage:** Channel adapters use this to persist cursor state. Telegram's
`update_id` offset, email's `UIDVALIDITY`/`UID`.

---

## 9. Table Reference — Policy Context

### 9.1 `policies`

Named policy documents.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `name` | `String(200)` | NOT NULL | Display name |
| `scope_type` | `String(20)` | NOT NULL | `"global"` or `"automation"` |
| `automation_id` | `String(36)` | NULL, FK → `automations.id` ON DELETE CASCADE | For automation-scoped |
| `rules_json` | `Text` | NOT NULL, DEFAULT `"[]"` | Rule list |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `revision` | `Integer` | NOT NULL, DEFAULT `1` | Optimistic concurrency |

**Index:** `ix_policies_scope_automation` on
`(scope_type, automation_id)`.

**Migration:** #7.

### 9.2 `policy_decisions`

Every decision the broker makes.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `run_id` | `String(36)` | NOT NULL, FK → `runs.id` ON DELETE CASCADE | Run |
| `automation_id` | `String(36)` | NOT NULL | Denormalized |
| `action_type` | `String(120)` | NOT NULL | `ActionKind` value |
| `action_ref` | `String(200)` | NULL | Step ID or other reference |
| `decision` | `String(20)` | NOT NULL | `allow`, `deny`, `require_approval` |
| `reason_code` | `String(80)` | NOT NULL | Machine-readable |
| `reason_detail_json` | `Text` | NULL | Extra context |
| `policy_id` | `String(36)` | NULL | Matched policy |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Index:** `ix_policy_decisions_run` on `(run_id, created_at DESC)`.

**Migration:** #7.

### 9.3 `approvals`

Human approval requests.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `decision_id` | `String(36)` | NOT NULL, FK → `policy_decisions.id` ON DELETE CASCADE | Parent decision |
| `run_id` | `String(36)` | NOT NULL, FK → `runs.id` ON DELETE CASCADE | Run |
| `automation_id` | `String(36)` | NOT NULL | Denormalized |
| `action_type` | `String(120)` | NOT NULL | ActionKind |
| `action_ref` | `String(200)` | NULL | Step ref |
| `payload_json` | `Text` | NOT NULL | Action payload |
| `status` | `String(20)` | NOT NULL, DEFAULT `"pending"` | `pending`, `approved`, `rejected`, `expired` |
| `requested_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `expires_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `decided_at` | `String(30)` | NULL | When decided |
| `decided_by` | `String(200)` | NULL | Actor |
| `reason` | `Text` | NULL | Decision reason |

**Indexes:**

- `ix_approvals_run_status` on `(run_id, status)`.
- `ix_approvals_status_expires` on `(status, expires_at)` — the expiry
  sweep query.

**Migration:** #7.

---

## 10. Table Reference — Support Context

### 10.1 `contacts`

Customer identity.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `project_id` | `String(36)` | NULL | Scope |
| `display_name` | `String(200)` | NULL | Human name |
| `merged_into` | `String(36)` | NULL, FK → `contacts.id` ON DELETE SET NULL | Merge target |
| `consent_state` | `String(30)` | NULL | Privacy marker |
| `metadata_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Free-form |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Index:** `ix_contacts_project` on `project_id`.

**Migration:** #11.

### 10.2 `contact_identities`

Channel-specific identities for a contact.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `Integer` | PRIMARY KEY AUTOINCREMENT | Internal |
| `contact_id` | `String(36)` | NOT NULL, FK → `contacts.id` ON DELETE CASCADE | Owner |
| `kind` | `String(30)` | NOT NULL | `telegram`, `email`, `whatsapp` |
| `value` | `String(200)` | NOT NULL | `"12345"`, `"user@host"` |
| `verified` | `Integer` | NOT NULL, DEFAULT `0` | Boolean |
| `disabled` | `Integer` | NOT NULL, DEFAULT `0` | Boolean |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_contact_identities_kind_value_active` on
`(kind, value)` WHERE `disabled = 0` — a **partial UNIQUE index**.

**Index:** `ix_contact_identities_contact` on `contact_id`.

**Migration:** #11.

**Note:** The `WHERE disabled = 0` clause means a disabled identity does
NOT participate in uniqueness. This allows re-onboarding the same Telegram
ID after deletion.

### 10.3 `cases`

Customer support cases.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `project_id` | `String(36)` | NULL | Scope |
| `contact_id` | `String(36)` | NOT NULL, FK → `contacts.id` ON DELETE CASCADE | Customer |
| `connection_id` | `String(36)` | NOT NULL, FK → `connections.id` ON DELETE CASCADE | Channel |
| `external_thread_key` | `String(200)` | NOT NULL | Channel thread ID |
| `status` | `String(30)` | NOT NULL, DEFAULT `"open"` | Lifecycle |
| `priority` | `String(20)` | NOT NULL, DEFAULT `"medium"` | Priority |
| `subject` | `String(300)` | NULL | Subject line |
| `category` | `String(120)` | NULL | Classification |
| `assigned_to` | `String(200)` | NULL | Human assignee |
| `resolved_at` | `String(30)` | NULL | When resolved |
| `closed_at` | `String(30)` | NULL | When closed |
| `metadata_json` | `Text` | NOT NULL, DEFAULT `"{}"` | Free-form |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Indexes:**

- `ix_cases_project_updated` on `(project_id, updated_at DESC)` — listing.
- `ix_cases_contact_open` on `(contact_id, status)` — matching.
- `ix_cases_thread` on `(project_id, external_thread_key)` — thread
  correlation.

**Migration:** #11.

### 10.4 `case_messages`

Messages in a case timeline.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `case_id` | `String(36)` | NOT NULL, FK → `cases.id` ON DELETE CASCADE | Owner |
| `direction` | `String(20)` | NOT NULL | `inbound`, `outbound`, `draft`, `internal_note`, `system_event` |
| `channel` | `String(30)` | NOT NULL | `telegram`, `email`, `system` |
| `sender` | `String(200)` | NOT NULL | Sender ID |
| `content_text` | `Text` | NOT NULL | Plain text content |
| `content_html` | `Text` | NULL | HTML rendering |
| `external_message_id` | `String(200)` | NULL | Channel-side ID |
| `thread_id` | `String(200)` | NULL | Channel thread |
| `attachments_json` | `Text` | NOT NULL, DEFAULT `"[]"` | Attachment metadata |
| `delivery_status` | `String(30)` | NULL | `queued`, `sending`, `sent`, `failed` |
| `related_run_id` | `String(36)` | NULL, FK → `runs.id` ON DELETE SET NULL | Run that produced it |
| `context_references_json` | `Text` | NOT NULL, DEFAULT `"[]"` | Provenance refs |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Index:** `ix_case_messages_case_created` on
`(case_id, created_at ASC)` — the timeline query.

**Migration:** #11.

**Note:** `context_references_json` records which sources fed the model
for AI-generated messages. See `05-api-reference.md` for the format.

---

## 11. Table Reference — Delivery Context

### 11.1 `outbox`

Transactional outbox items.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `run_id` | `String(36)` | NULL, FK → `runs.id` ON DELETE CASCADE | Run (nullable for case-scoped) |
| `case_id` | `String(36)` | NULL, FK → `cases.id` ON DELETE SET NULL | Case scope |
| `connection_id` | `String(36)` | NOT NULL, FK → `connections.id` ON DELETE RESTRICT | Target connection |
| `channel_kind` | `String(20)` | NOT NULL | `telegram`, `email`, `webhook` |
| `payload_json` | `Text` | NOT NULL | Channel-specific payload |
| `idempotency_key` | `String(128)` | NOT NULL, UNIQUE | Deduplication |
| `status` | `String(20)` | NOT NULL, DEFAULT `"pending"` | `pending`, `sending`, `sent`, `uncertain`, `dead` |
| `available_at` | `String(30)` | NOT NULL | Earliest claim time |
| `attempts` | `Integer` | NOT NULL, DEFAULT `0` | Attempt counter |
| `max_attempts` | `Integer` | NOT NULL, DEFAULT `3` | Retry limit |
| `lease_owner` | `String(120)` | NULL | Worker ID |
| `lease_expires_at` | `String(30)` | NULL | Lease expiry |
| `last_error_json` | `Text` | NULL | Most recent error |
| `external_message_id` | `String(200)` | NULL | Channel-side ID after send |
| `sent_at` | `String(30)` | NULL | When delivered |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_outbox_idempotency_key` on `idempotency_key`.

**Indexes:**

- `ix_outbox_pickup` on `(status, available_at)` — the claim query.
- `ix_outbox_expiry` on `(status, lease_expires_at)` — the lease expiry
  recovery query.
- `ix_outbox_connection` on `connection_id`.
- `ix_outbox_run_id` on `run_id`.
- `ix_outbox_case_id` on `case_id`.

**Migration:** #9, with #13 adding `case_id` and making `run_id` nullable.

**Note:** The `connection_id` FK uses `ON DELETE RESTRICT` — a connection
with pending outbox items cannot be hard-deleted. Soft-delete the
connection instead.

### 11.2 `delivery_attempts`

Append-only forensic detail per delivery attempt.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `outbox_id` | `String(36)` | NOT NULL, FK → `outbox.id` ON DELETE CASCADE | Parent |
| `attempt_number` | `Integer` | NOT NULL | 1-indexed |
| `started_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `finished_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `status` | `String(20)` | NOT NULL | `sent`, `failed`, `uncertain` |
| `error_code` | `String(80)` | NULL | Error code |
| `error_message` | `String(500)` | NULL | Error message |
| `external_message_id` | `String(200)` | NULL | Channel-side ID |

**Unique constraint:** `uq_delivery_attempts_outbox_number` on
`(outbox_id, attempt_number)`.

**Index:** `ix_delivery_attempts_outbox_id` on `outbox_id`.

**Migration:** #9.

---

## 12. Table Reference — Knowledge Context

### 12.1 `knowledge_sources`

One per knowledge source (currently one per project).

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `project_id` | `String(36)` | NOT NULL | Project |
| `source_kind` | `String(50)` | NOT NULL | `"project_knowledge"` |
| `last_synced_at` | `String(30)` | NULL | Last successful sync |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_knowledge_sources_project_kind` on
`(project_id, source_kind)`.

**Migration:** #5.

### 12.2 `knowledge_docs`

One per file in a knowledge source.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `source_id` | `String(36)` | NOT NULL, FK → `knowledge_sources.id` ON DELETE CASCADE | Source |
| `file_path` | `String(500)` | NOT NULL | Relative path |
| `file_hash` | `String(64)` | NOT NULL | SHA-256 of raw bytes |
| `file_size` | `Integer` | NOT NULL | Bytes |
| `modified_at` | `String(30)` | NOT NULL | File mtime |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Unique constraint:** `uq_knowledge_docs_source_path` on
`(source_id, file_path)`.

**Migration:** #5.

### 12.3 `knowledge_chunks`

Chunks of a document, ready for retrieval.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `doc_id` | `String(36)` | NOT NULL, FK → `knowledge_docs.id` ON DELETE CASCADE | Document |
| `chunk_index` | `Integer` | NOT NULL | 0-indexed |
| `heading` | `String(500)` | NULL | Nearest heading |
| `content` | `Text` | NOT NULL | Chunk text |
| `char_count` | `Integer` | NOT NULL | Length |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `updated_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Index:** `ix_knowledge_chunks_doc` on `(doc_id, chunk_index)`.

**Migration:** #5.

### 12.4 `knowledge_fts` (FTS5 virtual table)

Full-text index over chunks.

| Column | Type | Purpose |
|---|---|---|
| `chunk_id` | UNINDEXED | FK to `knowledge_chunks.id` |
| `doc_id` | UNINDEXED | FK to `knowledge_docs.id` |
| `source_id` | UNINDEXED | FK to `knowledge_sources.id` |
| `project_id` | UNINDEXED | Project scope |
| `heading` | indexed | Heading text |
| `content` | indexed | Body text |

**Migration:** #5.

**Note:** This is a `VIRTUAL TABLE` created with:

```sql
CREATE VIRTUAL TABLE knowledge_fts USING fts5(
    chunk_id UNINDEXED,
    doc_id UNINDEXED,
    source_id UNINDEXED,
    project_id UNINDEXED,
    heading,
    content,
    tokenize='unicode61 remove_diacritics 2'
);
```

The tokenizer handles Arabic and other non-ASCII scripts reasonably well.
`remove_diacritics 2` normalizes Arabic diacritics during tokenization, but
the `normalize_ar` pipeline does more aggressive normalization (tatweel,
alef variants) before storage.

---

## 13. Table Reference — Accounting Context

### 13.1 `usage_ledger`

Per-call token/cost accounting.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `run_id` | `String(36)` | NOT NULL, FK → `runs.id` ON DELETE CASCADE | Run |
| `step_id` | `String(120)` | NULL | Step that made the call |
| `provider_id` | `String(100)` | NOT NULL | Provider |
| `model_id` | `String(200)` | NOT NULL | Model |
| `input_tokens` | `Integer` | NULL | Tokens in |
| `output_tokens` | `Integer` | NULL | Tokens out |
| `estimated_cost_usd` | `Float` | NULL | Estimated cost |
| `usage_source` | `String(30)` | NOT NULL | `reported`, `estimated`, `unknown` |
| `created_at` | `String(30)` | NOT NULL | ISO 8601 UTC |

**Index:** `ix_usage_ledger_run` on `(run_id, created_at)`.

**Migration:** #6.

**Note:** `usage_source` is critical. `reported` means the provider
returned token counts. `estimated` means we computed from string length.
`unknown` means we could not determine. Never lie about this — a bug in
cost reporting causes silent budget overruns.

### 13.2 `budget_reservations`

Pre-flight budget reservations to prevent overruns.

| Column | Type | Constraint | Purpose |
|---|---|---|---|
| `id` | `String(36)` | PRIMARY KEY | UUIDv7 |
| `run_id` | `String(36)` | NOT NULL, FK → `runs.id` ON DELETE CASCADE | Run |
| `tokens_reserved` | `Integer` | NOT NULL | Reserved |
| `tokens_consumed` | `Integer` | NOT NULL, DEFAULT `0` | Actual |
| `reserved_at` | `String(30)` | NOT NULL | ISO 8601 UTC |
| `released_at` | `String(30)` | NULL | When released |
| `release_reason` | `String(50)` | NULL | `consumed`, `cancelled`, `expired` |

**Index:** `ix_budget_reservations_run` on `(run_id, released_at)`.

**Migration:** #6.

---

## 14. Foreign Key Reference

The following table lists every FK in the schema, its target, and its
deletion behavior.

| Source | Column | Target | ON DELETE |
|---|---|---|---|
| `automation_versions` | `automation_id` | `automations.id` | CASCADE |
| `workflow_definitions` | `automation_id` | `automations.id` | CASCADE |
| `workflow_versions` | `definition_id` | `workflow_definitions.id` | CASCADE |
| `workflow_steps` | `workflow_version_id` | `workflow_versions.id` | CASCADE |
| `runs` | `automation_id` | `automations.id` | CASCADE |
| `runs` | `trigger_event_id` | `inbox_events.id` | SET NULL |
| `run_steps` | `run_id` | `runs.id` | CASCADE |
| `run_queue` | `run_id` | `runs.id` | CASCADE |
| `schedules` | `automation_id` | `automations.id` | CASCADE |
| `inbox_events` | `connection_id` | `connections.id` | CASCADE |
| `event_subscriptions` | `automation_id` | `automations.id` | CASCADE |
| `event_subscriptions` | `connection_id` | `connections.id` | SET NULL |
| `connector_packages` | (no FK) | — | — |
| `connections` | `package_id` | `connector_packages.id` | RESTRICT |
| `connection_secrets` | `connection_id` | `connections.id` | CASCADE |
| `connection_state` | `connection_id` | `connections.id` | CASCADE |
| `policies` | `automation_id` | `automations.id` | CASCADE |
| `policy_decisions` | `run_id` | `runs.id` | CASCADE |
| `approvals` | `decision_id` | `policy_decisions.id` | CASCADE |
| `approvals` | `run_id` | `runs.id` | CASCADE |
| `contacts` | `merged_into` | `contacts.id` | SET NULL |
| `contact_identities` | `contact_id` | `contacts.id` | CASCADE |
| `cases` | `contact_id` | `contacts.id` | CASCADE |
| `cases` | `connection_id` | `connections.id` | CASCADE |
| `case_messages` | `case_id` | `cases.id` | CASCADE |
| `case_messages` | `related_run_id` | `runs.id` | SET NULL |
| `outbox` | `run_id` | `runs.id` | CASCADE |
| `outbox` | `case_id` | `cases.id` | SET NULL |
| `outbox` | `connection_id` | `connections.id` | RESTRICT |
| `delivery_attempts` | `outbox_id` | `outbox.id` | CASCADE |
| `knowledge_docs` | `source_id` | `knowledge_sources.id` | CASCADE |
| `knowledge_chunks` | `doc_id` | `knowledge_docs.id` | CASCADE |
| `usage_ledger` | `run_id` | `runs.id` | CASCADE |
| `budget_reservations` | `run_id` | `runs.id` | CASCADE |

**Rules of thumb:**

- **CASCADE** for true ownership (parent deleted → children deleted).
- **SET NULL** for soft references (event subscriber, case-run link).
- **RESTRICT** when a parent cannot disappear while children exist
  (connection with pending outbox items).

**Any FK that disappears after the fact is a mistake.** If a source column
becomes nullable, the FK behavior must be SET NULL, not CASCADE.

---

## 15. Index Reference

Complete list of all indexes, grouped by table.

### 15.1 Automations

| Index | Columns | Purpose |
|---|---|---|
| `ix_automations_scope_project` | `(scope_type, project_id)` | Listing |
| `ix_automations_status` | `status` | Filtering |
| `ix_automations_deleted_at` | `deleted_at` | Soft delete queries |

### 15.2 Runs

| Index | Columns | Purpose |
|---|---|---|
| `ix_runs_automation_created` | `(automation_id, created_at DESC)` | List runs for automation |
| `ix_runs_project_created` | `(project_id, created_at DESC)` | List project runs |
| `ix_runs_status` | `status` | Status filter |
| `uq_runs_idempotency_key` | `idempotency_key` UNIQUE | Deduplication |

### 15.3 Run Queue

| Index | Columns | Purpose |
|---|---|---|
| `ix_run_queue_pickup` | `(status, available_at, priority DESC)` | Lease query |
| `ix_run_queue_lease` | `(status, lease_expires_at)` | Lease expiry recovery |
| `uq_run_queue_run_id` | `run_id` UNIQUE | One queue item per run |

### 15.4 Schedules

| Index | Columns | Purpose |
|---|---|---|
| `ix_schedules_state_next_fire` | `(state, next_fire_at)` | Claim query |
| `ix_schedules_automation` | `automation_id` | List per automation |

### 15.5 Inbox Events

| Index | Columns | Purpose |
|---|---|---|
| `ix_inbox_events_status_available` | `(status, available_at, created_at)` | Claim query |
| `ix_inbox_events_lease` | `(status, lease_expires_at)` | Lease expiry |
| `ix_inbox_events_type` | `event_type` | Subscription filter |
| `uq_inbox_events_connection_external` | `(connection_id, external_event_id)` UNIQUE | Deduplication |

### 15.6 Event Subscriptions

| Index | Columns | Purpose |
|---|---|---|
| `ix_event_subscriptions_type_connection` | `(event_type, connection_id)` | Dispatch query |
| `ix_event_subscriptions_automation` | `automation_id` | List per automation |

### 15.7 Outbox

| Index | Columns | Purpose |
|---|---|---|
| `ix_outbox_pickup` | `(status, available_at)` | Claim query |
| `ix_outbox_expiry` | `(status, lease_expires_at)` | Lease expiry |
| `ix_outbox_connection` | `connection_id` | FK lookup |
| `ix_outbox_run_id` | `run_id` | FK lookup |
| `ix_outbox_case_id` | `case_id` | FK lookup |
| `uq_outbox_idempotency_key` | `idempotency_key` UNIQUE | Deduplication |

### 15.8 Cases

| Index | Columns | Purpose |
|---|---|---|
| `ix_cases_project_updated` | `(project_id, updated_at DESC)` | Listing |
| `ix_cases_contact_open` | `(contact_id, status)` | Matching |
| `ix_cases_thread` | `(project_id, external_thread_key)` | Thread correlation |

### 15.9 Case Messages

| Index | Columns | Purpose |
|---|---|---|
| `ix_case_messages_case_created` | `(case_id, created_at ASC)` | Timeline |

### 15.10 Knowledge Chunks

| Index | Columns | Purpose |
|---|---|---|
| `ix_knowledge_chunks_doc` | `(doc_id, chunk_index)` | Reconstruct doc |

---

## 16. Common Queries

The following sections document the queries that the platform runs most
often. Knowing them is necessary to make schema changes safely.

### 16.1 List automations for a project

```sql
SELECT * FROM automations
WHERE scope_type = 'project'
  AND project_id = :project_id
  AND deleted_at IS NULL
ORDER BY created_at DESC
LIMIT :limit;
```

Uses: `ix_automations_scope_project`, `ix_automations_deleted_at`.

### 16.2 Claim a due schedule

```sql
-- Phase 1: Select due IDs
SELECT id FROM schedules
WHERE state = 'pending'
  AND next_fire_at IS NOT NULL
  AND next_fire_at <= :now
ORDER BY next_fire_at ASC
LIMIT :max_count;

-- Phase 2: Claim exactly those IDs
UPDATE schedules
SET state = 'claimed',
    claimed_at = :now,
    claimed_by = 'scheduler'
WHERE id IN (:ids)
  AND state = 'pending'
RETURNING id, automation_id, next_fire_at, misfire_policy, max_catch_up;
```

Uses: `ix_schedules_state_next_fire`.

### 16.3 Find open case for a contact

```sql
SELECT * FROM cases
WHERE contact_id = :contact_id
  AND project_id = :project_id
  AND status IN ('open', 'waiting_customer', 'waiting_human', 'waiting_approval')
ORDER BY created_at DESC
LIMIT 1;
```

Uses: `ix_cases_contact_open`.

### 16.4 Dispatch subscriptions for an event

```sql
SELECT * FROM event_subscriptions
WHERE enabled = 1
  AND (event_type IS NULL OR event_type = :event_type)
  AND (connection_id IS NULL OR connection_id = :connection_id)
ORDER BY created_at ASC;
```

Uses: `ix_event_subscriptions_type_connection`.

### 16.5 Load a workflow version with steps

```sql
-- Two-step: version row then ordered steps
SELECT * FROM workflow_versions
WHERE definition_id = :definition_id
  AND version = :version;

SELECT * FROM workflow_steps
WHERE workflow_version_id = :version_id
ORDER BY order_index ASC;
```

Uses: `uq_workflow_versions_definition_version`,
`ix_workflow_steps_version_order`.

### 16.6 Find matching policy decision for a run

```sql
SELECT * FROM policy_decisions
WHERE run_id = :run_id
  AND action_type = :action_type
  AND action_ref = :action_ref
  AND decision = 'allow'
ORDER BY created_at DESC
LIMIT 1;
```

Uses: `ix_policy_decisions_run`.

### 16.7 Claim an outbox item

```sql
-- Reclaim expired leases first
UPDATE outbox
SET status = 'pending', lease_owner = NULL, lease_expires_at = NULL
WHERE status = 'sending' AND lease_expires_at < :now;

-- Then claim the oldest available
SELECT * FROM outbox
WHERE status = 'pending' AND available_at <= :now
ORDER BY available_at ASC
LIMIT 1;

UPDATE outbox
SET status = 'sending', lease_owner = :worker_id, lease_expires_at = :lease_expiry
WHERE id = :id AND status = 'pending'
RETURNING *;
```

Uses: `ix_outbox_expiry`, `ix_outbox_pickup`.

### 16.8 Search knowledge chunks (FTS5)

```sql
SELECT
    kf.chunk_id,
    kf.doc_id,
    kf.heading,
    snippet(knowledge_fts, 5, '[[', ']]', '...', 32) AS snippet,
    bm25(knowledge_fts) AS rank_score
FROM knowledge_fts kf
WHERE knowledge_fts MATCH :fts_query
  AND kf.project_id = :project_id
ORDER BY rank_score ASC
LIMIT :limit;
```

The `MATCH` operand is a pre-processed FTS5 query (quoted terms, joined
with `OR`). See `knowledge/retrieval/fts.py` for the query builder.

---

## 17. Schema Evolution Guidelines

### 17.1 Adding a column

1. Create a new Alembic revision.
2. In `upgrade()`, use `op.add_column(table_name, sa.Column(...))`.
3. The column must be `nullable=True` OR have a `server_default` — SQLite
   cannot add a `NOT NULL` column without a default to an existing table.
4. In `downgrade()`, use `op.drop_column(table_name, column_name)`.
5. Update the ORM model.
6. Update the mapper if the column affects domain ↔ ORM conversion.
7. Update this document.

### 17.2 Renaming a column

**Do NOT rename in place.** SQLite requires a full table rebuild.

**Correct approach:**

1. Add the new column (`nullable=True`, no default yet).
2. Backfill: `UPDATE table SET new_col = old_col`.
3. Make the new column `NOT NULL` (new migration).
4. Drop the old column.
5. Update all ORM, mapper, and repository code.

Each step is its own migration so a rollback at any stage is safe.

### 17.3 Adding an index

1. Create a new migration.
2. `op.create_index(name, table, columns)`.
3. In `downgrade()`, `op.drop_index(name, table_name=table)`.

Adding an index on a large existing table locks the DB during creation.
For the automation DB (small, single-user), this is fine. For a
hypothetical large deployment, use `CREATE INDEX CONCURRENTLY` in
production (not supported by SQLite; migrate to Postgres first).

### 17.4 Adding a foreign key

**SQLite does not support adding a FK to an existing table without a full
table rebuild.** For new FKs:

1. Create a new table with the FK in place.
2. Backfill from the old table.
3. Drop the old table.
4. Rename the new table.

This is rare; most FK changes are on new tables. Coordinate with the
platform owner before attempting.

### 17.5 Adding a partial UNIQUE index

```python
op.create_index(
    "uq_contact_identities_kind_value_active",
    "contact_identities",
    ["kind", "value"],
    unique=True,
    sqlite_where=sa.text("disabled = 0"),
)
```

The `sqlite_where` argument is essential. Without it, the unique constraint
applies to disabled rows too, which is not what we want.

### 17.6 Testing migrations

**Always test both directions:**

```powershell
# Upgrade
alembic upgrade head
python -m pytest omweb/automation/tests -q

# Downgrade one step
alembic downgrade -1
python -m pytest omweb/automation/tests -q

# Re-upgrade
alembic upgrade head
python -m pytest omweb/automation/tests -q
```

If the tests pass on downgrade, the downgrade is safe. If they fail, the
downgrade has a bug — usually a missing `drop_index` or `drop_table`.

### 17.7 Never do the following

- **Never** edit an applied migration. Add a new one.
- **Never** use `sa.Enum` with SQLite. Use `sa.String` with a check
  constraint if you must, but `String` + domain validation is simpler.
- **Never** set `PRAGMA foreign_keys = OFF` in a migration. If a
  migration needs to temporarily disable FKs, it must restore them in the
  same transaction.
- **Never** drop a column that is referenced by an active FK. Drop the FK
  first (via table rebuild), or set the reference to NULL.
- **Never** add a `NOT NULL` column without a `server_default`. It will
  fail on existing rows.

### 17.8 Data migration vs. schema migration

**Schema migration:** changes the structure (add column, add index).

**Data migration:** changes existing data (backfill, normalize, transform).

Keep them separate. A schema migration that also does a data backfill is
hard to rollback — if the backfill logic is wrong, you must reverse the
data. Two migrations are easier to reason about.

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Engineers writing migrations or debugging schema-related
  issues
- **Enforcement**: Any migration PR must update this document. Any query
  added to the codebase must cite the index it uses (or justify the lack
  of one).
- **Review cadence**: Update whenever:
  - A new migration is added
  - A column type changes
  - An index is added or removed
  - A query pattern becomes a documented "hot path"
