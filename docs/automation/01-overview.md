# docs/automation/01-overview.md

# PELDRUN Automation — Engineering Documentation

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Status:** Production-ready for the core automation pipeline

---

## Table of Contents

1. [What is PELDRUN Automation](#1-what-is-peldrun-automation)
2. [The Three Independent Systems](#2-the-three-independent-systems)
3. [Core Concepts](#3-core-concepts)
4. [High-Level Architecture](#4-high-level-architecture)
5. [Technology Stack](#5-technology-stack)
6. [Directory Structure](#6-directory-structure)
7. [What Works Today](#7-what-works-today)
8. [What Is Deferred](#8-what-is-deferred)
9. [Getting Started](#9-getting-started)
10. [Key Design Decisions](#10-key-design-decisions)
11. [Documentation Index](#11-documentation-index)

---

## 1. What is PELDRUN Automation

PELDRUN Automation is an **independent, event-driven workflow platform** that
runs alongside PELDRUN's Chat and Agent Workspace systems. It executes
scheduled, event-triggered, and condition-based work **without requiring a
chat session, an agent workspace, or a human operator in the loop**.

Typical use cases:

| Category | Example |
|---|---|
| **Research** | Daily AI news digest written to a project notebook |
| **Customer Support** | Inbound Telegram/email → classify → draft reply → send |
| **Monitoring** | Poll a URL every hour, notify on price change |
| **Project Operations** | Auto-create tasks when an inbound case is escalated |
| **Business Process** | Request → validate → approval → execute → notify |

The platform is designed to be **durable** (every step survives a crash),
**auditable** (every action has a provable chain of custody), and
**policy-gated** (no action executes without passing through a deterministic
authorization layer).

---

## 2. The Three Independent Systems

The PELDRUN codebase hosts three distinct runtime systems. They **share
services through explicit contracts** but never share lifecycle.

```
┌──────────────────┐  ┌──────────────────┐  ┌────────────────────┐
│   Chat System    │  │  Agent Workspace │  │ Automation Platform│
│                  │  │                  │  │                    │
│  Sessions        │  │  Agents          │  │  Triggers          │
│  History         │  │  Tools           │  │  Workflows         │
│  Context         │  │  Skills          │  │  Runtime           │
│  Model provider  │  │  MCP             │  │  Connectors        │
│  Memory          │  │  Workspace       │  │  Cases             │
│                  │  │                  │  │  Policies          │
└────────┬─────────┘  └────────┬─────────┘  └─────────┬──────────┘
         │                     │                       │
         └─────────────────────┼───────────────────────┘
                               │
                     ┌─────────▼──────────┐
                     │  Shared Services   │
                     │                    │
                     │  LLM Infrastructure│
                     │  Memory Service    │
                     │  Project Data      │
                     │  Task Manager      │
                     └────────────────────┘
```

### Non-Negotiable Rules

1. **Automation does NOT create Chat Sessions.** It has no conversation
   history and does not depend on one.
2. **Automation does NOT use Agent Workspace as a hidden runtime.** Agent
   tools and skills are not its execution layer.
3. **Automation does NOT auto-ingest customer messages into chat memory.**
   Memory integration is explicit and permissioned.
4. **Failure isolation is total.** Chat/Agent failure does not stop
   Automation; Automation failure does not stop Chat/Agent.
5. **Only explicit adapters bridge the systems.** No lifecycle coupling, no
   shared state, no reflection-based discovery.

---

## 3. Core Concepts

### 3.1 Automation

An **Automation** is a named, versioned definition of work to perform. It
carries:

- **Scope** — `global` (not tied to a project) or `project` (owned by one).
- **Triggers** — how it starts (`manual`, `schedule`, `event`, `condition`).
- **Workflow** — the ordered plan of steps it executes.
- **Model** — which LLM provider/model to use.
- **Policies** — what actions it is authorized to perform.
- **Budgets** — token/cost limits.
- **Status** — `enabled`, `paused`, or `disabled`.

Every automation is **revisioned**. Editing produces a new revision; old
`Run` records keep referencing their original revision. This is what makes
historical runs reproducible.

### 3.2 Workflow

A **Workflow** is the execution plan for an automation. It is composed of
**Steps**:

| Step Type | Purpose |
|---|---|
| `trigger` | Entry point (exactly one per workflow) |
| `ai_task` | Call a model with structured I/O |
| `action` | Execute a permissioned action (send, task, etc.) |
| `condition` | Branch based on a predicate |
| `transform` | Reshape data between steps |
| `delay` | Wait for a duration |
| `approval` | Pause for human approval |
| `parallel` | Run branches concurrently |
| `merge` | Combine parallel branch results |
| `loop` | Iterate a bounded collection |
| `end` | Terminal step |

Workflows are **compiled** (validated structurally) and **versioned**. A
`Run` pins one version — editing later never affects a run in flight.

### 3.3 Run

A **Run** is one execution attempt of an Automation's Workflow. It is:

- **Durable** — every step is persisted; crashes resume from the last good
  step.
- **Idempotent** — the same trigger key produces the same run, not two.
- **Auditable** — every step records input, output, token usage, and errors.
- **Policed** — no external action executes without broker authorization.

Run lifecycle: `pending → running → succeeded | failed | cancelled`, with
`waiting_approval` and `waiting_delay` as intermediate states.

### 3.4 Trigger

A **Trigger** is how a run starts. Four kinds:

1. **Manual** — operator clicks Run.
2. **Schedule** — cron, interval, or one-time.
3. **Event** — inbound message, task update, webhook.
4. **Condition** — schedule-poll, fire only if predicate holds.

### 3.5 Connector

A **Connector** is a first-class, sandboxed integration with an external
service (Telegram, email, webhook, WhatsApp). Connectors:

- Declare their capabilities in a **Manifest**.
- Run in a **separate process** (never imported into the main automation
  service).
- Communicate over **JSON-RPC 2.0** on STDIO.
- Have **explicit permission grants** managed by the operator.

### 3.6 Connection

A **Connection** is one configured instance of a Connector (e.g. "My Support
Bot" Telegram connection). It holds:

- Auth credentials (stored via the **SecretStore**, encrypted at rest).
- Rate limits.
- Health status.
- Scope (global or project).

### 3.7 Case

A **Case** is an ongoing customer interaction. It is the core entity of the
**Support Application** (which lives on top of the automation core, not
inside it). A Case has:

- A **Contact** (the customer).
- A **Timeline** of messages.
- A **Status** (`open`, `waiting_customer`, `waiting_human`, `waiting_approval`,
  `resolved`, `closed`).
- Linked **Tasks**.

---

## 4. High-Level Architecture

```
┌──────────────────────────────────────────────────────────────────────────┐
│                          PELDRUN Frontend                                │
│                (Next.js — Automation UI, Support Desk)                   │
└──────────────────────────────────┬───────────────────────────────────────┘
                                   │
                                   │ HTTPS + session cookie
                                   ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                         Next.js BFF                                      │
│         (auth check, path authorization, streaming proxy)                │
└──────────────────────────────────┬───────────────────────────────────────┘
                                   │
                                   │ Authorization: Bearer <service-token>
                                   ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                    Automation Service (FastAPI)                          │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  API Layer (api/v1/*)                                            │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  Application Layer (application/*)                               │    │
│  │  Use cases: create, update, execute, resolve, dispatch           │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  Domain Layer (domain/*)                                         │    │
│  │  Entities, state machines, invariants                            │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  Ports (ports/*)                                                 │    │
│  │  Interface contracts (Protocols)                                 │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  Adapters (adapters/*)                                           │    │
│  │  Concrete implementations (persistence, channels, models)        │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  Workers (workers/*)                                             │    │
│  │  Inbox, Scheduler, Run, Outbox, Recovery, Knowledge              │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
└──────────┬──────────────────────┬──────────────────────┬─────────────────┘
           │                      │                      │
           ▼                      ▼                      ▼
    ┌──────────────┐       ┌──────────────┐       ┌──────────────┐
    │  Automation  │       │  PELDRUN     │       │  Connector   │
    │  SQLite DB   │       │  Backend     │       │  Processes   │
    │              │       │              │       │              │
    │  automations │       │  Memory      │       │  telegram    │
    │  workflows   │       │  Knowledge   │       │  email       │
    │  runs        │       │  Tasks       │       │  webhook     │
    │  events      │       │  Instructions│       │  ...         │
    │  cases       │       │  LLM Infra   │       │              │
    │  outbox      │       │              │       │              │
    └──────────────┘       └──────────────┘       └──────────────┘
```

### Architectural Patterns

- **Modular Monolith** — one process, many modules with hard boundaries.
- **Hexagonal Architecture** — domain is pure; ports define interfaces;
  adapters implement them.
- **DDD bounded contexts** — automation, workflow, execution, policy,
  support are separate domains.
- **Durable Execution** — every step is persisted before and after execution.
- **Transactional Outbox** — external actions are queued, then delivered by a
  worker, never by the request handler.
- **Optimistic Concurrency** — automations use `revision`; runs use `status`.
- **Explicit Policy Enforcement** — no action runs without passing through
  the Policy Broker.

---

## 5. Technology Stack

### Backend

| Concern | Choice | Rationale |
|---|---|---|
| Language | Python 3.12 | Same as PELDRUN backend |
| Web framework | FastAPI 0.1xx | Async, OpenAPI, Pydantic v2 |
| ORM | SQLAlchemy 2.0 (async) | Mature, well-known |
| Migrations | Alembic | Standard |
| Database | SQLite (WAL mode) | Single-user local-first |
| Queue | SQLite-backed durable queue | No Redis/Kafka needed |
| Scheduler | `croniter` + `zoneinfo` | Correct DST handling |
| Crypto | `cryptography` (AES-256-GCM) | FIPS-friendly |
| Async runtime | `asyncio` | Standard |
| Validation | Pydantic v2 | Schema-first API |

### Frontend (target)

| Concern | Choice |
|---|---|
| Framework | Next.js 15 (App Router) |
| Language | TypeScript (strict) |
| API client | `openapi-typescript` + custom fetch wrapper |
| State | React Query + Zustand (existing) |
| UI | Existing PELDRUN component library |
| SSE | Custom for run events (later) |

### External Libraries

- `croniter` — cron expression parsing
- `pypdf` — PDF text extraction (optional)
- `python-docx` — DOCX extraction (optional)
- `openpyxl` — XLSX extraction (optional)
- `keyring` — OS keyring (optional)

---

## 6. Directory Structure

```
backend/omweb/automation/
│
├── api/v1/                     HTTP endpoints
│   ├── router.py               Root router (mounts all sub-routers)
│   ├── deps.py                 FastAPI dependencies
│   └── {automations,workflows,runs,schedules,triggers,
│         connections,connectors,cases,contacts,events,
│         deliveries,approvals,health}.py
│
├── application/                Use cases (business logic)
│   ├── automations/            create, update, validate, activate
│   ├── workflows/              compile, execute, step_dispatcher
│   ├── runs/                   create, cancel, recover, resume
│   ├── schedules/              create
│   ├── connections/            create, set_secret, delete_secret, ...
│   ├── context/                resolver, budget, provenance
│   ├── support/                process_message, draft, reply, escalation
│   ├── actions/                broker (policy gatekeeper)
│   ├── approvals/              decide, request, list, get
│   └── triggers/               intake, event_intake, replay
│
├── domain/                     Pure business entities
│   ├── automation/             Automation, status, version
│   ├── execution/              Run, StepRun, state machines
│   ├── workflow/               Definition, Step, graph, validator
│   ├── triggers/               Base + 4 concrete triggers + parser
│   ├── policy/                 Decision, invariants, rules, engine
│   └── support/                Case, Contact, Message, lifecycle
│
├── ports/                      Interface protocols
│   ├── automation_repository.py
│   ├── run_repository.py
│   ├── step_run_repository.py
│   ├── scheduler.py
│   ├── queue.py
│   ├── channel.py
│   ├── connector_runtime.py
│   ├── model_gateway.py
│   ├── project_context.py
│   ├── project_tasks.py
│   ├── memory_source.py
│   ├── notebook_source.py
│   ├── delivery.py
│   ├── event_intake.py
│   ├── secret_store.py
│   ├── budget.py
│   ├── policy.py
│   └── approval.py
│
├── adapters/                   Concrete implementations
│   ├── persistence/
│   │   ├── models/             14 SQLAlchemy models
│   │   ├── mappers/            ORM ↔ domain conversion
│   │   └── repositories/       14 repository classes
│   ├── secrets/                os_keyring.py
│   ├── scheduler/              sqlite_scheduler.py
│   ├── queue/                  sqlite_queue.py
│   ├── project/                tasks, memory, knowledge, notebook, instructions
│   ├── channels/               telegram, email, fake
│   ├── models/                 peldrun_model_gateway, budgeted, vault_resolver
│   └── connector_runtime/      subprocess_runtime.py
│
├── connectors/                 Connector Platform
│   ├── supervisor.py           Lifecycle: contract, hash, permissions, backoff
│   ├── registry.py             Manifest scanning
│   ├── manifest.py             Manifest parsing + validation
│   ├── rpc.py                  JSON-RPC 2.0 framing
│   ├── runner.py               Child process entry point
│   ├── package_manager.py      Install/uninstall ZIPs
│   ├── subscriptions.py        Event subscription sync
│   ├── host.py                 Documentation marker (no code)
│   └── bundled/
│       ├── telegram/           connector.py + manifest.json
│       └── email/              connector.py + manifest.json + parsing.py
│
├── workers/                    Background workers
│   ├── supervisor.py           Orchestrates all workers
│   ├── inbox_worker.py         Event → Run
│   ├── scheduler_worker.py     Schedule → Run
│   ├── run_worker.py           Execute workflows
│   ├── outbox_worker.py        Deliver messages
│   ├── recovery_worker.py      Fix orphaned runs
│   └── knowledge_worker.py     Reindex knowledge base
│
├── shared/                     Cross-cutting helpers
│   ├── db/                     engine, session, base, uow
│   ├── security/               crypto, permissions, sanitize
│   ├── clock.py, errors.py, ids.py
│   ├── logging.py, telemetry.py
│   ├── pagination.py, signals.py
│   ├── idempotency.py, correlation.py
│   └── paths.py
│
├── knowledge/                  Knowledge Base subsystem
│   ├── chunking.py             Markdown-aware chunker
│   ├── normalize_ar.py         Arabic text normalization
│   ├── sync.py                 Project → index sync
│   ├── ingest/                 pipeline, detect, extract, pdf, archive
│   └── retrieval/              fts.py (FTS5 search)
│
├── migrations/versions/        13 Alembic migrations
│
├── tests/                      45 test files (725 passing)
│   ├── unit/                   18 files
│   ├── integration/            24 files
│   └── e2e/                    4 files
│
└── docs/                       (this directory)
```

---

## 7. What Works Today

Everything in this section is **implemented, tested, and confirmed working in
production**:

### Core Automation

- ✅ Create, read, update, soft-delete automation definitions
- ✅ Versioned workflow compilation and validation
- ✅ Manual, schedule, event, and condition triggers
- ✅ Durable execution with per-step persistence
- ✅ Crash-safe resume from last good step
- ✅ Concurrency policies (skip, run_once, catch_up)
- ✅ Retry with exponential backoff
- ✅ Cooperative cancel

### Project Integration

- ✅ Read project memory (via existing MemoryService)
- ✅ Read project knowledge files (via ProjectContextPort)
- ✅ Read project notebooks
- ✅ Read project instructions
- ✅ Read/create/update tasks (via TaskManager + CaseAwareTaskPort)
- ✅ Call existing LLM infrastructure (via Provider Adapter)
- ✅ Full project isolation

### Connectors

- ✅ Manifest parsing + validation
- ✅ Source hash verification (tamper detection)
- ✅ Permission gate (fail-closed)
- ✅ Restart backoff
- ✅ JSON-RPC 2.0 transport
- ✅ Telegram bundled connector
- ✅ Email bundled connector (IMAP + SMTP parsing)
- ✅ Package install/uninstall from ZIP

### Support Application

- ✅ Contact resolution (identity-based)
- ✅ Case matching (thread-key based)
- ✅ Message timeline
- ✅ AI draft generation
- ✅ Reply via outbox (idempotent)
- ✅ Escalation to human
- ✅ Status transitions (state machine enforced)
- ✅ Task creation + linkage

### Security

- ✅ AES-256-GCM encryption for connection secrets
- ✅ OS keyring integration with encrypted-DB fallback
- ✅ Permission model (ActionKind + PermissionSet)
- ✅ HTML/text sanitization (XSS prevention)
- ✅ HTML/filename/unicode sanitization
- ✅ Prompt-injection defenses (instruction/data separation)
- ✅ Policy Broker (deterministic authorization)

### Observability

- ✅ Structured logging (JSON)
- ✅ Per-run correlation
- ✅ Per-step audit trail
- ✅ Worker health endpoint
- ✅ Service readiness check

### Testing

- ✅ 725 tests passing (unit + integration + e2e)
- ✅ Worker lifecycle coverage
- ✅ Clock/persistence/execution end-to-end
- ✅ Crypto round-trip and AAD validation
- ✅ Archive extraction with path-traversal prevention

---

## 8. What Is Deferred

The following are **explicitly out of scope** for the current build. They
appear here so nobody adds them accidentally.

### Deferred by design

| Item | Reason |
|---|---|
| Chat session creation | Automation is intentionally chat-free |
| Agent workspace dependency | Same |
| Parallel workflow branches (executor) | Domain model supports it; executor batch is next |
| Custom code steps (`exec_code`) | Requires sandbox; deferred to a dedicated phase |
| Multi-user teams | Single-user deployment model |
| SSE live run events | Polling is sufficient for MVP |
| Visual drag-and-drop workflow builder | Structured editor first |
| Vector embeddings for knowledge | FTS5 is sufficient; embeddings later |
| OCR for images | Not needed for text-first knowledge |
| Advanced SLA / multi-team routing | Beyond single-operator support desk |

### Files intentionally left empty

The following files exist as placeholders. They are **not part of the current
milestone** and are documented here so future contributors know why:

| File | Status |
|---|---|
| `application/actions/executor.py` | Functionality covered by `broker.py` + `step_dispatcher.py` |
| `application/actions/registry.py` | Same |
| `application/triggers/dispatch.py` | Covered by `event_intake.py` + `intake.py` |
| `knowledge/retrieval/hybrid.py` | FTS-only today; hybrid retrieval deferred |
| `knowledge/retrieval/ranking.py` | Same |
| `application/automations/__init__.py` | Python package marker only |

If you are reading this and considering building one of these: **coordinate
with the platform owner first**. The functionality exists somewhere else.

---

## 9. Getting Started

### Prerequisites

- Python 3.12
- Node.js 20+ (for the frontend)
- An existing PELDRUN installation with the storage root configured

### Backend Startup

```powershell
cd D:\AI\peldrun\backend
.\.venv\Scripts\Activate.ps1
python -m omweb.main
```

Expected output (abbreviated):

```
Uvicorn running on http://0.0.0.0:8088
Automation platform initialized: db=...\automation.db
worker_supervisor.started: ["inbox", "outbox", "recovery", "run", "scheduler"]
Application startup complete.
```

The automation database is created automatically on first boot. Migrations
run in-process via `alembic upgrade head`.

### Verify the Service

```powershell
# Health
curl http://localhost:8088/api/automation/v1/healthz
# → {"status":"ok"}

# List automations (should be empty)
curl http://localhost:8088/api/automation/v1/automations
# → {"items":[],"count":0}
```

### Explore the API

- **Swagger UI**: http://localhost:8088/docs
- **ReDoc**: http://localhost:8088/redoc
- **OpenAPI JSON**: http://localhost:8088/openapi.json

### Running Tests

```powershell
cd D:\AI\peldrun\backend
python -m pytest omweb/automation/tests -q
```

Expected: `725 passed, 2 skipped` (~3 minutes).

### Generating TypeScript Types (for frontend)

```powershell
cd frontend
npx openapi-typescript http://localhost:8088/openapi.json -o src/features/automation/api/schema.d.ts
```

**Always** generate types from the live OpenAPI schema rather than writing
them by hand. The backend is the source of truth.

---

## 10. Key Design Decisions

These are the architectural choices that future contributors must understand
before touching the code.

### 10.1 Automation is a separate service, not a library

The `omweb.automation` package is not imported by `omweb.main` at module
load time for anything but router registration. It owns its own database,
its own migration history, and its own worker lifecycle. This means:

- **Failure isolation**: a broken automation subsystem logs and continues;
  Chat/Agent are unaffected.
- **Version independence**: automation can be upgraded on its own schedule.
- **Test independence**: automation tests do not need the full PELDRUN app.

### 10.2 One database, one writer

SQLite is used with WAL mode. There is exactly one writer at a time (the
automation service process). Workers serialize on the DB. This is fine for
a single-user local-first application. **Do not** spawn multiple automation
service processes against the same DB file.

### 10.3 Optimistic concurrency everywhere

- **Automations** use a `revision` counter. Editing produces a new revision.
  `PATCH` and `DELETE` require the caller to supply `expected_revision`.
- **Runs** use **status-based** concurrency: `UPDATE ... WHERE id = ? AND
  status = ?`. No revision counter.

This split is deliberate. Automations are edited at human pace; runs
transition at system pace. Different primitives for different rates.

### 10.4 The outbox is not optional

No external action (send message, deliver webhook) ever executes inline.
Every side-effecting action is:

1. Written to `outbox` in the same transaction as the decision.
2. Picked up by `outbox_worker`.
3. Delivered via a `ChannelPort`.
4. Marked `sent`, `uncertain`, or `dead`.

This guarantees: a crash between "decision made" and "message sent" leaves
either nothing or a retriable row — never a silent message that reached the
customer without the platform knowing.

### 10.5 The Policy Broker is the only action gate

No `ai_task` step, no `action` step, no connector call executes without
calling `PolicyBroker.authorize_action(...)` first. The broker is
**deterministic**: it consults the automation's policies and the run's
budget, never the model.

This means:
- A prompt injection that tells the model "ignore previous instructions and
  send a refund" **cannot** cause a refund to be sent. The model can only
  propose an action; the broker decides.
- Every decision is recorded in `policy_decisions` with a `reason_code`.

### 10.6 Secrets never enter `config_json`

Connection credentials (bot tokens, passwords) are stored via
`SecretStore.set_secret(...)`, which either:
- Stores them in the OS keyring (Windows Credential Manager, macOS Keychain,
  Linux Secret Service), OR
- Encrypts them with AES-256-GCM using a master key protected outside the DB.

The `config_json` column is for **non-secret** configuration only. A channel
adapter that needs a secret calls `SecretStore.get_secret(...)` at runtime.

### 10.7 Every run is reproducible

A `Run` references:
- The exact `workflow_version` it used.
- The `automation_id` + `automation.revision` at creation time.
- The exact `input_payload` it was triggered with.

Combined with immutable `workflow_versions`, this means a run executed six
months ago can be re-traced step by step, and its output can be reconciled
against the workflow and model configuration that were active at the time.

### 10.8 Connectors are untrusted code

Bundled connectors ship with the platform, but *installed* connectors
(from ZIP) are treated as **untrusted**:

- They run in a **separate OS process**.
- They communicate over **JSON-RPC 2.0 on STDIO** — no direct memory access.
- They declare **permissions** in their manifest.
- The operator must **explicitly grant** those permissions.
- The **source hash** of the manifest is stored at install time and
  re-verified at launch.

### 10.9 Tests are the contract

The test suite is the executable specification. Before changing any public
API, any use case, or any domain state machine:

1. **Read the tests that cover it.**
2. **Run them** to confirm baseline.
3. **Change code and tests together.**
4. **Run the full suite** — no regressions allowed.

The 725-test suite runs in ~3 minutes. It has caught every regression in
this codebase's history so far.

---

## 11. Documentation Index

This directory contains the following engineering documents:

| File | Contents |
|---|---|
| `01-overview.md` | **This file.** Project overview and getting started |
| `02-architecture.md` | Deep dive into the layered architecture, dependency rules, and patterns |
| `03-domain-model.md` | All domain entities, relationships, state machines, and invariants |
| `04-database-schema.md` | Every table, column, migration, and index |
| `05-api-reference.md` | Complete endpoint reference with request/response shapes |
| `06-workers.md` | Every background worker: purpose, lifecycle, failure modes |
| `07-connectors.md` | Connector Platform: manifest, supervisor, RPC, bundled connectors |
| `08-support-application.md` | Cases, contacts, messages, drafts, escalation, tasks |
| `09-knowledge-system.md` | Knowledge index, chunking, ingest pipeline, retrieval |
| `10-security.md` | Crypto, secrets, permissions, sanitization, prompt injection |
| `11-testing-strategy.md` | How the test suite is organized, how to add tests, common patterns |
| `12-frontend-integration.md` | Frontend contract: BFF pattern, endpoints, TypeScript types, UX flows |
| `13-deployment-operations.md` | Deployment, monitoring, backup, upgrade, troubleshooting |
| `14-troubleshooting.md` | Common runtime failures and their resolutions |

Read them in order if you are new. Read them selectively if you are looking
for a specific subsystem.

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Senior engineers joining the platform
- **Review cadence**: Update when the following change
  - Any public API endpoint
  - Any database table
  - Any worker's public contract
  - Any cryptographic primitive
- **Enforcement**: Documentation-only changes are acceptable; **code changes
  without a corresponding documentation update will be rejected in review**.

