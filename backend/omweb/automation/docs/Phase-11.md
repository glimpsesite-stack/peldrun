
## 📄 الملف: `backend/omweb/automation/docs/HANDOFF.md`

```markdown
# PELDRUN Automation — Engineering Handoff

**Audience**: Senior engineers joining the project to continue
from Phase 11 onwards.

**Status**: Phases 1–10 complete. 440 tests green. Phase 11 scoped
at the end of this document.

**Last verified**: 2026-12-03 (all migrations applied, full test
suite passing in ~63s on Windows / Python 3.12.10).

---

## 1. What this project is (30 seconds)

PELDRUN Automation is a **local-first, single-user workflow
platform** that runs scheduled and event-triggered automations for
projects. It is architecturally **independent** from PELDRUN Chat
and Agent Workspace: it does not open chat sessions, does not load
agent skills, and does not depend on conversation history. It
shares resources (Memory, Knowledge, Tasks, LLM) only through
narrow, explicit ports.

The three subsystems are separated by design (plan v2.0 §3):

| System | Purpose | Automation may... |
|--------|---------|-------------------|
| Chat | User ↔ model dialogue | NOT create sessions |
| Agent Workspace | Tools/skills/MCP runtime | NOT invoke as executor |
| **Automation** | Scheduled + event workflows | Own its runtime |

The Automation runtime executes `WorkflowVersion` snapshots
(via `runs`), dispatches each `WorkflowStep` to a typed executor
(`AI_TASK`, `ACTION`, `CONDITION`, ...), enforces policies and
budgets, delivers side effects through a transactional outbox,
and records every decision in an audit-grade `decisions` table.

---

## 2. Quick start (5 minutes)

### 2.1 Prerequisites

- Python 3.12+
- SQLite with FTS5 (any python.org wheel includes it)
- Windows / macOS / Linux; tested on Windows + PowerShell

### 2.2 First-time setup

```powershell
# From the repository root
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"

# Apply all migrations (9 total, idempotent)
cd omweb\automation
alembic upgrade head
cd ..\..\

# Verify the test suite (should be 440 passed)
python -m pytest omweb/automation/tests/ -v
```

### 2.3 Daily loop

```powershell
# Run the full suite
python -m pytest omweb/automation/tests/ -v

# Run only the tests you touched
python -m pytest omweb/automation/tests/unit/test_manifest.py -v

# Add a migration after changing an ORM model
cd omweb\automation
alembic revision --autogenerate -m "describe change"
# IMPORTANT: review the generated file by hand before committing
alembic upgrade head
```

### 2.4 Where the DB lives

`%LOCALAPPDATA%/peldrun/storage/automation/automation.db`
(resolved by `shared/paths.AutomationPaths.resolve(STORAGE_ROOT)`;
do not hardcode any other location).

---

## 3. Architecture at a glance

```
┌────────────────────────────────────────────────────────────────────┐
│ FastAPI app (omweb/main.py)                                        │
│   │                                                                │
│   ├─ lifespan startup (block 0f)                                   │
│   │    ├─ AutomationPaths.resolve(STORAGE_ROOT)                    │
│   │    ├─ create_database(db_path) → AsyncEngine + session factory │
│   │    ├─ run alembic upgrade head (in a worker thread)            │
│   │    ├─ construct SubprocessRuntime + ConnectorSupervisor        │
│   │    ├─ construct Telegram/Email channels                        │
│   │    └─ spawn OutboxWorker as an asyncio task                    │
│   │                                                                │
│   └─ /api/automation/v1/* routers                                  │
└────────────────────────────────────────────────────────────────────┘
           │
           ▼
┌────────────────────────────────────────────────────────────────────┐
│ Application layer (use cases)                                       │
│   create_run, dispatch_due_schedules, WorkflowExecutor,             │
│   PolicyBroker, StepDispatcher, enqueue_delivery, ContextResolver   │
└────────────────────────────────────────────────────────────────────┘
           │
           ▼
┌────────────────────────────────────────────────────────────────────┐
│ Domain layer (pure, no SQLAlchemy, no I/O)                          │
│   entities, value objects, state machines, retry/backoff math       │
└────────────────────────────────────────────────────────────────────┘
           │
           ▼
┌────────────────────────────────────────────────────────────────────┐
│ Ports (Protocols, no implementations)                              │
│   RunRepository, StepRunRepository, DeliveryPort, ModelGateway,     │
│   PolicyBrokerPort, ApprovalPort, ConnectorRuntimePort, ChannelPort │
└────────────────────────────────────────────────────────────────────┘
           │
           ▼
┌────────────────────────────────────────────────────────────────────┐
│ Adapters (concrete implementations)                                │
│   SqlRunRepository, SqlOutboxRepository, SubprocessRuntime,         │
│   TelegramChannel, FakeChannel, SqliteDurableQueue, SqliteScheduler │
└────────────────────────────────────────────────────────────────────┘
           │
           ▼
┌────────────────────────────────────────────────────────────────────┐
│ Persistence (SQLAlchemy 2 async, SQLite WAL)                        │
│   ORM models + pure-function mappers + repositories                 │
└────────────────────────────────────────────────────────────────────┘
```

### 3.1 The two golden rules

**Rule 1 — Dependency direction.** `application/` and `domain/` may
NOT import from `adapters/` or `api/`. Enforced by convention today
(import-linter lands in Phase 16). If you find yourself wanting to
import a repository inside a use case, inject it via the constructor
instead.

**Rule 2 — Domain purity.** `domain/` must be importable without
SQLAlchemy, without any I/O, without any framework. Every domain
entity is a frozen dataclass; every domain function is pure. This is
what makes ~40% of the test suite fast.

---

## 4. File map (what lives where)

```
backend/omweb/automation/
│
├── migrations/versions/                          # Alembic migrations
│   ├── 20261202_1815_c58db5777d6c_initial_schema_automation_workflow.py
│   ├── 20261202_1855_fd26beb631e0_add_execution_tables_runs_run_steps.py
│   ├── 20261202_1915_c47658bd6e58_add_durable_queue_run_queue.py
│   ├── 20261202_2000_e5f6a1b2c3d4_add_schedules_table.py
│   ├── 20261202_2100_a7b8c9d0e1f2_add_knowledge_index.py
│   ├── 20261202_2200_b8c9d0e1f2a3_add_accounting_tables.py
│   ├── 20261202_2300_c9d0e1f2a3b4_add_policy_tables.py
│   ├── 20261202_2330_d0e1f2a3b4c5_add_connector_tables.py
│   └── 20261203_0000_e1f2a3b4c5d6_add_outbox_tables.py
│
├── domain/                                        # Pure Python
│   ├── automation/                                # Automation entity, status
│   ├── workflow/                                  # WorkflowDefinition/Version/Step
│   ├── execution/                                 # Run, StepRun, state tables
│   ├── triggers/                                  # (schedules live in domain/execution)
│   └── support/                                   # (Phase 11 — empty today)
│
├── ports/                                         # Protocols only
│   ├── automation_repository.py
│   ├── run_repository.py
│   ├── step_run_repository.py
│   ├── delivery.py                                # DeliveryPort + OutboxItem
│   ├── connector_runtime.py                       # ConnectorRuntimePort + ProcessInfo
│   ├── channel.py                                 # ChannelPort + SendResult, InboundMessage
│   ├── model_gateway.py                           # ModelGateway + request/result
│   ├── policy.py                                  # PolicyBrokerPort + ActionRequest/Decision
│   ├── approval.py                                # ApprovalPort
│   ├── budget.py                                  # BudgetPort
│   ├── scheduler.py                               # SchedulerPort
│   ├── queue.py                                   # DurableQueuePort
│   ├── secret_store.py                            # (Phase 11)
│   └── project_context.py                         # ContextResolver dependencies
│
├── application/                                   # Use cases (orchestration)
│   ├── automations/                               # create/update/validate/activate
│   ├── workflows/
│   │   ├── execute.py                             # WorkflowExecutor
│   │   └── step_dispatcher.py                     # StepDispatcher + executors
│   ├── runs/
│   │   ├── create.py                              # create_run
│   │   ├── resume.py                              # (Phase 11)
│   │   └── recover.py                             # (Phase 11)
│   ├── triggers/
│   │   ├── intake.py                              # dispatch_due_schedules
│   │   └── (event intake — Phase 11)
│   ├── actions/
│   │   └── broker.py                              # PolicyBroker
│   ├── approvals/
│   │   ├── request.py                             # (thin wrappers around broker)
│   │   └── decide.py                              # (thin wrappers)
│   ├── delivery/
│   │   └── enqueue.py                             # enqueue_delivery use case
│   ├── context/
│   │   └── resolver.py                            # ContextResolver
│   └── support/                                   # (Phase 11 — empty today)
│
├── adapters/
│   ├── persistence/
│   │   ├── models/                                # SQLAlchemy ORM (one file per bounded context)
│   │   │   ├── automation.py, workflow.py, execution.py, queue.py,
│   │   │   ├── schedule.py, knowledge.py, accounting.py, policy.py,
│   │   │   ├── connector.py, delivery.py
│   │   │   └── __init__.py                        # registry — DO NOT skip imports
│   │   ├── mappers/                               # Pure functions (domain ↔ ORM)
│   │   │   ├── automation_mapper.py, workflow_mapper.py,
│   │   │   ├── run_mapper.py, step_run_mapper.py
│   │   └── repositories/
│   │       ├── automation_repo.py, run_repo.py, step_run_repo.py,
│   │       ├── policy_repo.py, approval_repo.py, budget_repo.py,
│   │       ├── connector_repo.py, outbox_repo.py
│   ├── queue/sqlite_queue.py                      # DurableQueuePort impl
│   ├── scheduler/sqlite_scheduler.py              # SchedulerPort impl
│   ├── connector_runtime/subprocess_runtime.py    # ConnectorRuntimePort impl
│   └── channels/
│       ├── fake.py                                # for tests + dry runs
│       ├── telegram.py                            # ChannelPort over RPC
│       └── email.py                               # ChannelPort over RPC
│
├── connectors/                                    # Connector platform
│   ├── manifest.py                                # parse + validate + DTO
│   ├── registry.py                                # scan disk → RegisteredManifest
│   ├── supervisor.py                              # validate + gate + spawn
│   ├── rpc.py                                     # JSON-RPC 2.0 codec
│   ├── runner.py                                  # SDK — spawned as a child process
│   └── bundled/
│       └── telegram/
│           ├── manifest.json
│           └── connector.py                       # TelegramConnector
│
├── workers/
│   ├── scheduler_worker.py                        # SchedulerWorker
│   ├── run_worker.py                              # RunWorker (Phase 3)
│   └── outbox_worker.py                           # OutboxWorker (Phase 10)
│
├── api/v1/
│   ├── router.py                                  # APIRouter aggregation
│   ├── health.py                                  # /healthz + /readyz
│   └── (Phase 11 adds: connections.py, approvals.py,
│        cases.py, tasks.py, schedules.py)
│
├── shared/
│   ├── ids.py                                     # UUIDv7
│   ├── clock.py                                   # SystemClock, FakeClock, to_iso/from_iso
│   ├── errors.py                                  # AutomationError hierarchy
│   ├── signals.py                                 # WorkflowSignal + RunPausedForApproval
│   ├── idempotency.py                             # one builder per level
│   ├── pagination.py                              # cursor codec
│   ├── paths.py                                   # AutomationPaths
│   ├── db/
│   │   ├── base.py                                # Base, IdMixin, TimestampMixin, ...
│   │   ├── engine.py                              # AsyncEngine builder (WAL, PRAGMA)
│   │   └── session.py                             # DatabaseConfig, create_database
│   └── security/                                  # (Phase 11 — auth, crypto, permissions)
│
├── tests/
│   ├── conftest.py                                # db_config, session, fake_clock, client
│   ├── unit/                                      # fast, no DB
│   ├── integration/                               # real SQLite, temp file, migrations applied
│   └── e2e/                                       # full stack (create_run → worker → run terminal)
│
└── docs/
    ├── incidents/
    │   ├── phase2e.md, phase4.md, phase5.md, phase6.md,
    │   ├── phase7.md, phase8.md, phase9.md, phase10.md
    └── HANDOFF.md                                 # this file
```

---

## 5. What has been built (Phases 1–10)

| Phase | Delivered | Tests | Key files |
|-------|-----------|-------|-----------|
| 1 | Bootstrap: paths, engine, health endpoints, `main.py` block 0f | ~8 | `shared/paths.py`, `shared/db/`, `api/v1/health.py` |
| 2 | Domain entities + 5 ORM models + mappers + 2 repositories | ~60 | `domain/automation/`, `domain/workflow/`, `adapters/persistence/` |
| 3 | Durable execution: `Run`, `StepRun`, `run_queue`, `RunWorker` | ~50 | `application/runs/create.py`, `workers/run_worker.py`, `adapters/queue/` |
| 4 | `ModelGateway` port + `PeldrunModelGateway` adapter + `StepDispatcher` | ~35 | `ports/model_gateway.py`, `application/workflows/step_dispatcher.py` |
| 5 | Scheduler: `SqliteScheduler`, `SchedulerWorker`, `dispatch_due_schedules` | ~30 | `adapters/scheduler/`, `workers/scheduler_worker.py`, `application/triggers/intake.py` |
| 6 | Context Resolver: memory, knowledge list, instructions, tasks, notebooks | ~10 | `application/context/resolver.py` |
| 7 | Knowledge index: FTS5, Arabic normalize, chunking, sync | ~6 | `knowledge/`, `adapters/persistence/models/knowledge.py` |
| 8 | Budget: `BudgetPort`, reservations + ledger, `BudgetedModelGateway` | ~11 | `ports/budget.py`, `adapters/persistence/repositories/budget_repo.py` |
| 9 | Policy Broker + Approvals + ACTION step gating | ~15 | `application/actions/broker.py`, `application/approvals/`, `shared/signals.py` |
| 10 | Connectors (manifest/registry/supervisor/rpc/runner), Telegram bundled package, `outbox` + `delivery_attempts`, `DeliveryPort`, `OutboxWorker`, `TelegramChannel`, `EmailChannel`, `enqueue_delivery`, `RunPausedForApproval` → `WAITING_APPROVAL` | ~49 | many |
| **Total** | | **440** | |

### 5.1 Database schema (9 migrations)

```
Automation:      automations, automation_versions
Workflow:        workflow_definitions, workflow_versions, workflow_steps
Execution:       runs, run_steps
Queue:           run_queue
Schedules:       schedules
Knowledge:       knowledge_sources, knowledge_docs, knowledge_chunks,
                 knowledge_fts (virtual FTS5)
Accounting:      usage_ledger, budget_reservations
Policy:          policies, decisions, approvals
Connectors:      connector_packages, connections, connection_secrets,
                 connection_state
Delivery:        outbox, delivery_attempts
```

### 5.2 State machines

**Run** (`domain/automation/status.RunStatus`)

```
PENDING ─► RUNNING ─► SUCCEEDED
              │
              ├─► FAILED               (terminal)
              ├─► WAITING_APPROVAL ─► RUNNING  (resume)
              └─► CANCELLED            (terminal)
```

**StepRun** (`domain/automation/status.StepRunStatus`)

```
PENDING ─► RUNNING ─► SUCCEEDED
              │
              ├─► FAILED ─► PENDING  (retry)
              └─► FAILED             (terminal after max_attempts)
```

**Outbox** (`ports/delivery.OutboxStatus`)

```
PENDING ─► SENDING ─► SENT              (terminal)
              │
              ├─► UNCERTAIN             (terminal — needs reconciliation)
              ├─► PENDING               (retry)
              └─► DEAD                  (terminal — exhausted or permanent)
```

**Connector process** (`ports/connector_runtime.ConnectorRuntimePort`)

```
STOPPED ─► RUNNING ─► STOPPED
             │
             └─► CRASHED ─► backoff ─► STOPPED ─► backoff elapsed ─► RUNNING
```

### 5.3 Idempotency keys (`shared/idempotency.py`)

**Each level has its own builder — DO NOT collapse them.**

| Level | Components | Function |
|-------|-----------|----------|
| Event | `(connection_id, external_event_id)` | `event_key` |
| Run | `(automation_id, trigger_event_id)` | `run_key` |
| Scheduled Run | `(automation_id, scheduled_for)` | `scheduled_run_key` |
| Step | `(run_id, step_id, attempt)` | `step_key` |
| Action | `(run_id, action_id)` | `action_key` |
| Delivery | `(outbox_item_id)` | `delivery_key` |
| Outbox (Phase 10) | `f"{run_id}:{step_id}"` — literal, not hashed | inline in `_ActionExecutor` |

**Never use `now()` in a key.** Scheduled runs use the ORIGINAL
`scheduled_for` slot (plan §5.3), even after misfire handling.

---

## 6. Conventions (you will be expected to follow these)

### 6.1 Naming

| Thing | Convention | Example |
|-------|-----------|---------|
| Domain entity | noun, frozen dataclass | `Automation`, `WorkflowStep` |
| ORM model | `*Model`, inherits `Base + IdMixin + TimestampMixin` | `AutomationModel` |
| Port | `*Port` protocol, `Repository` for CRUD | `DeliveryPort`, `RunRepository` |
| Adapter | `Sql*Repository`, `Sqlite*`, `Subprocess*`, `*Channel` | `SqlRunRepository`, `TelegramChannel` |
| Use case | verb-first function name | `create_run`, `enqueue_delivery`, `authorize_action` |
| Mapper | `X_to_domain`, `X_to_orm` — pure functions | `run_to_domain`, `run_to_orm` |
| Migration | `YYYYMMDD_HHMM_<rev>_<slug>.py` | `20261203_0000_e1f2a3b4c5d6_...` |
| Test | `test_*.py`, class `Test*` grouping | `test_outbox_repo.py::TestAddAndFind` |

### 6.2 Error taxonomy (`shared/errors.py`)

All errors inherit from `AutomationError` and carry:

- `code` — stable snake_case string for the client
- `status_code` — HTTP status
- `default_message` — English, translated at the frontend
- `extra` — structured payload (never contains secrets)

Key classes: `ValidationError`, `ConcurrencyError`, `ExecutionError`,
`ConfigurationError`, `DependencyUnavailableError`.

**Signals are NOT errors.** `RunPausedForApproval` inherits from
`WorkflowSignal`, not `AutomationError`. Signals change control
flow (pause); errors fail the run.

### 6.3 The four ADRs (in `docs/architecture-decisions.md`)

| ADR | Decision | Why it matters |
|-----|----------|----------------|
| **001** | Separate persistence mapper layer | Pure-function mappers, round-trip test per field, `test_orm_has_*` catches drift |
| **002** | Repository Ports live under `ports/` | Enforces the dependency direction structurally |
| **003** | `docs/incidents/` is permanent | Every non-trivial bug is logged with Symptom / Caught by / Root cause / Fix / Pattern |
| **005** | No `relationship()`, explicit flush | Every multi-entity insert must flush parent → child in FK order |

**ADR-004** reserved for Phase 11 decision (likely the Case Engine
boundary).

### 6.4 Logging

Structured key/value via `logger.info("event_name", extra={...})`.
Event name is a dotted path: `execute.run_succeeded`,
`outbox_worker.reclaimed`, `broker.unknown_rule_decision`.

Never `logger.info(f"text {x}")` — the log aggregator needs
`event_name` and the dict.

### 6.5 Test discipline

- **One test class per concern.** Not one per method.
- **Fixtures from `conftest.py`.** `db_config`, `session`,
  `fake_clock`, `client` — do not re-invent.
- **Every repository has an integration test.**
- **Every mapper has a round-trip test** (`test_mappers_*.py`).
- **Every use case has an e2e test** that exercises the full
  stack with a real DB.

---

## 7. Things that WILL bite you

These are hard-won lessons. Read them before your first PR.

### 7.1 Session rollback on `async with` exit ⚠️

```python
async with db_config.session_factory() as sess:
    repo = SqlOutboxRepository(sess)
    await repo.claim_next(...)   # uses flush() only
# ← __aexit__ calls close() which ROLLS BACK
```

`AsyncSession.__aexit__` → `close()` → rollback uncommitted.

**Rule:** if the repo uses `flush()` (not `commit()`), the CALLER
must `await sess.commit()` before leaving the `async with` block.
This is exactly what bit the `OutboxWorker` in Phase 10.

Which repos commit internally:
- ✅ `SqlAutomationRepository`, `SqlRunRepository`, `SqlStepRunRepository`
- ❌ `SqlOutboxRepository`, `SqlBudgetRepository`,
  `SqlPolicyRepository`, `SqlApprovalRepository`,
  `SqlConnectorRepository`
- ✅ `SqliteDurableQueue` (uses its own commit)
- ✅ `SqliteScheduler` (uses its own commit)

**Check before composing.** The correct pattern for the "❌" group
is a wrapping session that owns the commit boundary (see
`OutboxWorker.run_once`).

### 7.2 `populate_existing=True` on every SELECT

Because `session_factory` uses `expire_on_commit=False`, an
already-loaded ORM instance keeps its old attribute values after an
UPDATE. Without `.execution_options(populate_existing=True)` a
`get` right after an `update` returns the STALE cached instance.

Every SELECT in every repository must include it. It is not
optional.

### 7.3 No `relationship()`, flush manually

Per ADR-005. When you insert a parent + child:

```python
sess.add(parent)
await sess.flush()        # ← parent must exist before child's FK check
sess.add(child)
await sess.commit()
```

The test seeds (`test_end_to_end.py`, `test_ai_workflow.py`)
document this pattern inline.

### 7.4 Signals are caught before exceptions

`WorkflowExecutor.execute` looks like:

```python
try:
    for step in workflow.steps:
        await self._execute_step(...)
except RunPausedForApproval as pause:   # ← FIRST
    return await self._pause_run(...)
except Exception as exc:                # ← SECOND
    return await self._fail_run(...)
```

If you add a new signal (e.g., `RunPausedForDelay`), you MUST add
its `except` clause BEFORE the generic one, otherwise it will be
treated as `FAILED`.

### 7.5 `chat_id=None` in the memory adapter is load-bearing

`MemoryAdapter.retrieve(chat_id=None)` is enforced by a test
(`test_chat_id_none_and_limit_respected`). Passing a real chat id
would let an Automation run accidentally read a user's chat
session — exactly the failure mode plan §3 rule 1 forbids.

### 7.6 The outbox state machine is enforced in SQL, not Python

`SqlOutboxRepository` uses `UPDATE ... WHERE status = <expected>`
for every transition. A zero-rowcount means the lease was lost
(or another worker moved the row). The repository raises
`OutboxLeaseLostError` in that case. Do not add a Python-level
`if item.status == ...` check before the SQL — the SQL is the
authority.

### 7.7 `SqlOutboxRepository.fail` needs `now_iso`

It is NOT derived internally. The port's `fail` signature in
`ports/delivery.py` does not include `now_iso` — but the
implementation does (as a keyword-only optional). This is a
deliberate mismatch that will bite you if you call `fail` through
the port type. Always pass `now_iso=` explicitly.

**TODO Phase 11:** align the port signature to match the impl.

### 7.8 Connector entry-point is passed at `start` time

`SubprocessRuntime.start` requires `entry_point: str`. It comes
from `manifest.runtime_entry_point`. The supervisor extracts it.
The child process reads `PELDRUN_CONNECTOR_ENTRY` from its
environment. If you spawn a connector without setting this env
var, the child exits immediately with a clear error — but it is
your job to set it.

### 7.9 Alembic must be run from `omweb/automation`

`alembic.ini` lives there. From `backend/`, use
`alembic -c omweb\automation\alembic.ini`. From `omweb/automation/`,
plain `alembic` works.

### 7.10 `models/__init__.py` is a registry

Every model module MUST be imported there. Adding a model module
without adding it to `__init__.py` means `Base.metadata` does not
know about its tables — Alembic autogenerate will not see them.

---

## 8. Cookbook — how to add X

### 8.1 Add a new workflow step type

1. Add the type to `domain/workflow/step.StepType` enum.
2. Add validation in `WorkflowStep.__post_init__` (what
   `settings` keys does it require?).
3. Add a `_XxxExecutor` class in
   `application/workflows/step_dispatcher.py`.
4. Register it in `StepDispatcher.__init__`'s `_executors` dict.
5. Add a unit test in `tests/unit/test_step_dispatcher.py`
   (happy path + error path).
6. If the step needs new fields, add them to `WorkflowStep` and
   to the `workflow_steps` migration + mapper.

### 8.2 Add a new repository

1. Define the Protocol in `ports/`.
2. Define the ORM model in `adapters/persistence/models/<ctx>.py`.
3. Register the module in `models/__init__.py`.
4. Create the migration (`alembic revision --autogenerate`).
5. Write `adapters/persistence/mappers/<ctx>_mapper.py` — pure
   functions, one pair per entity.
6. Write `adapters/persistence/repositories/<ctx>_repo.py`.
7. Add an integration test in `tests/integration/test_<ctx>_repo.py`
   covering: add+get roundtrip, missing returns None, duplicate
   raises ConcurrencyError, concurrency on update, soft delete
   (if applicable).
8. Update `main.py`'s block 0f if a worker needs the repo.

### 8.3 Add a new use case

1. Define a function in `application/<feature>/<verb>.py`.
2. Inject every dependency as a keyword-only parameter (ports,
   not concrete adapters).
3. Every write goes through a repository or use case — never
   touch `session` directly.
4. Return a DTO from `ports/`, never the ORM model.
5. Add an e2e test in `tests/e2e/` that exercises the full
   stack (create → worker → terminal state).

### 8.4 Add a new bundled connector

1. Create `connectors/bundled/<name>/__init__.py`.
2. Write `manifest.json` following the schema at
   `connectors/manifest.py::_KNOWN_TOP_LEVEL`.
3. Write `connector.py` with:
   - `async def initialize(config)` — read the config, validate,
     raise on missing fields
   - `async def health()` → `{"ok": bool}`
   - `async def shutdown()` — release resources
   - `async def send(params)` → `{"external_message_id": str}` or
     `{"error_code": str, "error_message": str}`
   - `async def fetch_inbound(params)` →
     `{"messages": [...], "offset": int}`
4. Add a `ChannelPort` adapter in `adapters/channels/<name>.py`
   following the Telegram pattern.
5. Register the channel in `main.py`'s `_resolve_channel`.

### 8.5 Add a new policy decision reason

1. Add the reason code to `_VALID_DECISIONS`-adjacent constants
   (currently `ports/policy.py`).
2. Add the branch in `PolicyBroker.authorize_action`.
3. Add a test in `tests/integration/test_broker.py` for the new
   branch.
4. If the new reason triggers an approval, use
   `_record_with_approval` — never call `create_pending` directly.

---

## 9. Quick reference maps

### 9.1 "Where do I find X?"

| Question | File |
|----------|------|
| How does a run start? | `application/runs/create.py::create_run` |
| How does a step execute? | `application/workflows/execute.py::WorkflowExecutor` |
| What runs a step type? | `application/workflows/step_dispatcher.py` |
| How is a policy evaluated? | `application/actions/broker.py::PolicyBroker` |
| How is an approval created? | same file, `_record_with_approval` |
| How does a delivery get queued? | `application/delivery/enqueue.py` |
| How does an outbox item get sent? | `workers/outbox_worker.py` |
| How is a schedule claimed? | `application/triggers/intake.py::dispatch_due_schedules` |
| How is a connector spawned? | `connectors/supervisor.py` → `adapters/connector_runtime/subprocess_runtime.py` |
| How is a manifest validated? | `connectors/manifest.py::parse_manifest` |
| How is the JSON-RPC wire encoded? | `connectors/rpc.py` |
| What are the retry rules? | `domain/workflow/step.py::RetryPolicy` + `shared/retry.py` (if exists) |
| What are the idempotency keys? | `shared/idempotency.py` |
| What are the state transitions? | `domain/automation/status.py` |
| How do I get `now_iso`? | `shared/clock.py::SystemClock().now_iso()` |
| What's a `RunPausedForApproval`? | `shared/signals.py` |

### 9.2 Error codes (top-level `code` field)

| Code | Meaning | Where raised |
|------|---------|--------------|
| `automation_error` | Base | (fallback) |
| `validation_error` | Bad input | `ValidationError` |
| `concurrency_error` | Optimistic lock lost | `ConcurrencyError` |
| `execution_error` | Step failed | `ExecutionError` |
| `configuration_error` | Missing model/vault entry | `ConfigurationError` |
| `dependency_unavailable` | Provider/connector down | `DependencyUnavailableError` |
| `action_denied` | Policy denied | `_ActionExecutor` |
| `waiting_approval` | Run paused | `RunPausedForApproval` → run `error.code` |
| `workflow_not_found` | Workflow version missing | `WorkflowExecutor._fail_run` |
| `step_execution_failed` | Any step threw | `WorkflowExecutor._fail_run` |
| `budget_exceeded` | Reservation rejected | `BudgetedModelGateway` |

### 9.3 Adding a new HTTP route

1. Create `api/v1/<resource>.py` with an `APIRouter`.
2. Inject `DatabaseConfig` via FastAPI dependency — look at
   `api/v1/deps.py` (create it if it doesn't exist; today the
   router reads `request.app.state.automation_db`).
3. Use cases → session → repository → DTO → JSON.
4. Register in `api/v1/router.py`.
5. Add an integration test in
   `tests/integration/test_<resource>_endpoints.py`.

---

## 10. Gap analysis vs the original plan (`Automation.md`)

The original plan is a ~1000-line design document. This section
maps its major items to the current state.

### 10.1 In scope, fully implemented

| Plan § | Item | Status |
|--------|------|--------|
| §3, §4 | Independent runtime, modular monolith | ✅ |
| §8 | Automation entity + versioning | ✅ |
| §9, §10 | Workflow definition + 8 step types (6 impl) | ✅ (AI_TASK, ACTION, CONDITION, TRANSFORM, DELAY, END, TRIGGER) |
| §11.1 | Schedule trigger (cron/interval/one-time) | ✅ |
| §11.4 | Manual trigger | ✅ |
| §12 | Overlap + misfire policies | ✅ |
| §18–§20 | Model Gateway via `peldrun.llm` | ✅ |
| §21 | Token accounting | ✅ (in `usage_ledger`) |
| §34, §35 | Durable execution | ✅ |
| §36 | SQLite queue with leases | ✅ |
| §37 | Per-level idempotency keys | ✅ |
| §38 | Transactional outbox | ✅ |
| §40 | Policy Broker | ✅ |
| §41 | Prompt-injection defenses (external = untrusted) | ✅ (system prompt separate from user prompt) |
| §45–§47 | SQLite WAL, table layout | ✅ |
| §49 | Backend Bridge (internal) | ⏳ Phase 11 |

### 10.2 In scope, partially implemented

| Plan § | Item | Current state | Gap |
|--------|------|---------------|-----|
| §11.2 | Event trigger | Models (`inbox_events`, `event_subscriptions`) NOT created yet | No migration, no `inbox_worker`, no `event intake` use case |
| §14 | Context sources | Resolver exists; sources: memory, knowledge list, instructions, tasks, notebooks | Knowledge content search not wired into resolver; notebook adapter missing (Phase 6 gap) |
| §16 | Knowledge retrieval | FTS5 index + Arabic normalize | Vector/hybrid search deferred |
| §22–§25 | Connector platform | Manifest, registry, supervisor, runtime, SDK, channels | Email bundled package missing; connection lifecycle API missing |
| §32 | Human-in-the-loop modes | `WAITING_APPROVAL` exists | No API to list/decide/resume; no escalation logic |
| §33 | Task Integration | `TaskManager` exists in `omweb.projects` | Automation side has no adapter to call it |
| §44 | Connector security | Manifest permissions, supervisor gate | Secret store (`secret_store.py`) not implemented |

### 10.3 Not started

| Plan § | Item |
|--------|------|
| §27–§31 | Case Engine (Contacts, Cases, Case Messages) |
| §33 | Automation → TaskManager adapter |
| §48 | Full API surface (`/v1/automations`, `/v1/runs`, `/v1/approvals`, `/v1/cases`, `/v1/schedules`) |
| §50–§55 | Frontend (Automation UI, Support Desk UI) |
| §69 | Metrics endpoint |

### 10.4 Explicitly out of scope (per plan)

- New chat system, new memory system, new Tasks system
- Visual workflow editor (structured form only)
- Code execution steps (sandbox deferred)
- Multi-worker coordination (single worker per process)

---

## 11. Phase 11 roadmap (concrete)

Order matters — each phase depends on the previous.

### Phase 11.1 — Connection lifecycle API (~4 files + 4 tests)

**Goal:** an operator can list connections, test them, start and
stop the underlying connector processes.

**Files to create:**
- `api/v1/connections.py` — 5 endpoints:
  - `GET /v1/connections` (list, cursor pagination)
  - `POST /v1/connections` (create from a package)
  - `POST /v1/connections/{id}/test` (calls `ChannelPort.test_connection`)
  - `POST /v1/connections/{id}/start` (calls `ConnectorSupervisor.ensure_running`)
  - `POST /v1/connections/{id}/stop`
- `api/v1/deps.py` — `get_db_config`, `get_connector_supervisor`,
  `get_channel_registry`
- `tests/integration/test_connections_endpoints.py`

**Key considerations:**
- `start` requires the operator to have previously granted
  permissions. Today the supervisor's `approved_permissions` dict
  is empty, so every start raises `PermissionDeniedError`. Add an
  endpoint to grant permissions (or read them from
  `connections.rate_limit_json` — a future field).
- The response must never include `connection_secrets.ciphertext`
  or `storage_ref`.

### Phase 11.2 — Approvals API + resume (~5 files + 5 tests)

**Goal:** an operator can list pending approvals, decide them, and
the run resumes automatically.

**Files to create:**
- `api/v1/approvals.py` — 3 endpoints:
  - `GET /v1/approvals` (filter by status/run/automation)
  - `GET /v1/approvals/{id}`
  - `POST /v1/approvals/{id}/decision` (approve or deny)
- `application/approvals/list.py` — use case
- `application/runs/resume.py` — `resume_run_after_approval`:
  reads `runs.error` for `approval_id`, calls `decide_approval`,
  transitions run `WAITING_APPROVAL → RUNNING`, re-enqueues into
  `run_queue`
- `tests/integration/test_approvals_endpoints.py`
- `tests/integration/test_resume_after_approval.py`

**Key considerations:**
- On denial, the run transitions to `FAILED` with
  `error.code = "approval_denied"`.
- On approval, the ACTION step must be re-executed (the outbox
  enqueue is idempotent on `{run_id}:{step_id}`, so no duplicate
  delivery).
- The resume must be atomic (transaction spanning `decide_approval`
  + `update_status` + `queue.enqueue`).

### Phase 11.3 — Case Engine (~6 files + 6 tests)

**Goal:** a support workflow can receive an inbound message,
correlate it to a contact + case, draft a reply, and (after
approval) send it.

**Files to create:**
- Migration `f2a3b4c5d6e7_add_support_tables.py`:
  - `contacts`, `contact_identities`, `cases`, `case_messages`
- `adapters/persistence/models/support.py`
- `adapters/persistence/repositories/support_repo.py`
- `application/support/resolve_contact.py`,
  `application/support/match_case.py`,
  `application/support/process_message.py`
- `tests/integration/test_support_repo.py`
- `tests/e2e/test_support_message_to_reply.py`

**Key considerations:**
- Contact identity merging is manual, not model-driven (plan §30).
- Each case message carries `context_references` (provenance).
- No auto-reply loops: `Auto-Submitted` and `no-reply@` filtered
  by the email connector BEFORE reaching `process_message`.

### Phase 11.4 — Tasks Integration (~3 files + 3 tests)

**Goal:** a workflow can read and update PELDRUN Tasks via an
adapter that wraps `omweb.projects.task_manager.TaskManager`.

**Files to create:**
- `ports/project_tasks.py` — protocol
- `adapters/project/tasks_adapter.py` — concrete, wraps
  `TaskManager`
- `application/tasks/create_task.py`, `application/tasks/update_status.py`
- `tests/integration/test_tasks_adapter.py`
- `tests/integration/test_task_use_cases.py`

**Key considerations:**
- Read-only today (per Phase 6 gap note). Write path needs new
  `TaskManager` methods: `add_comment`, `link_case`, `update_fields`.
- Every write must carry `actor` (`automation:{automation_id}`)
  and `idempotency_key` for audit.

### Phase 11.5 — Event intake (~4 files + 3 tests)

**Goal:** connectors can push inbound events into a durable inbox
that the scheduler-equivalent (an `InboxWorker`) turns into runs.

**Files to create:**
- Migration `a3b4c5d6e7f8_add_event_tables.py`:
  - `inbox_events`, `event_subscriptions`
- `application/triggers/event_intake.py` — `dispatch_inbound_event`
- `workers/inbox_worker.py`
- `tests/integration/test_event_intake.py`
- `tests/e2e/test_telegram_to_case_e2e.py` (full support flow)

**Key considerations:**
- Event idempotency is `event_key(connection_id, external_event_id)`,
  enforced by UNIQUE constraint.
- Inbound message → `InboundMessage` (via `ChannelPort.fetch_inbound`)
  → `inbox_events` row → run creation → `process_message` step.
- This is the phase that finally wires Telegram end-to-end.

---

## 12. Pre-PR checklist

Before opening a PR, confirm all of these:

- [ ] `python -m pytest omweb/automation/tests/ -v` → 440+ passed
- [ ] `alembic upgrade head` runs cleanly against a fresh DB
- [ ] If you added a migration: `alembic downgrade -1` then
      `alembic upgrade head` also works
- [ ] If you added an ORM model: it is imported in
      `models/__init__.py`
- [ ] If you added a mapper: round-trip test exists
- [ ] If you added a repository: integration test exists
- [ ] If you added a use case: e2e test exists
- [ ] If you added a new error code: it is in the error codes table
      (§9.2) and in the plan gap analysis (§10)
- [ ] If you added a signal: it is caught BEFORE the generic
      `except Exception` in `WorkflowExecutor.execute`
- [ ] No `relationship()` in any ORM model
- [ ] No `now()` in any idempotency key
- [ ] No Arabic text in code, comments, or log lines
- [ ] All docstrings in English; all user-facing messages in
      English (translated at the frontend)
- [ ] If you touched the outbox worker: the explicit
      `await sess.commit()` is present
- [ ] If you added a new bundled connector: the manifest is valid
      and the entry point contains a `:`

---

## 13. Where to search when...

| Symptom | Look at |
|---------|---------|
| "The update didn't take" | `populate_existing=True` missing on the SELECT |
| "Run is stuck in PENDING" | Worker not polling, or `run_queue` item not eligible |
| "Run is stuck in WAITING_APPROVAL" | No approval decision, or `resume` not wired (Phase 11) |
| "Outbox item is PENDING after delivery" | Missing `await sess.commit()` in the worker |
| "Connector child exits immediately" | `PELDRUN_CONNECTOR_ENTRY` missing or malformed |
| "`PermissionDeniedError` on start" | `approved_permissions` empty (Phase 11 adds the grant) |
| "FTS5 missing" | Python build without FTS5 — reinstall from python.org |
| "FK constraint fails on insert" | Forgot `await sess.flush()` between parent and child |
| "StepRun is stuck in RUNNING" | Step threw but wasn't caught — check `_execute_step`'s try/except |
| "Policy decision is `no_policy_default`" | No policy matches — expected; register a policy |
| "`ConcurrencyError` on update" | Revision mismatch or status changed under you |
| "Test hangs on async fixture" | Missing `pytestmark = pytest.mark.asyncio` |

---

## 14. Contacts and further reading

- Original plan: `Automation.md` (repository root)
- ADRs: `docs/architecture-decisions.md`
- Phase incidents: `docs/incidents/phase*.md`
- Pytest config: `pytest.ini` at repo root
- Alembic config: `backend/omweb/automation/alembic.ini`

---

**End of handoff.** If you can read this document, run the test
suite, and apply a migration, you are ready to start Phase 11.
```

---

## ملخص ما تم في هذه الجولة (Phase 10 close-out)

| البند | الحالة |
|-------|--------|
| **الاختبارات** | 440 نجحت، 0 فشل، 0 تحذير |
| **الميغريشنز** | 9 مطبَّقة، downgrade يعمل |
| **Entry-point plumb-through** | ✅ مغلق — `SubprocessRuntime.start(entry_point=...)` |
| **Outbox worker rollback** | ✅ مغلق — `await sess.commit()` صريح |
| **`test_outbox_*` نُقلت** | ✅ إلى `tests/integration/` |
| **`test_rpc.py` بدون `pytestmark`** | ✅ |
| **`docs/incidents/phase10.md`** | ✅ محدَّث مع "Closed During Phase 10" |
| **`docs/HANDOFF.md`** | ✅ هذه الوثيقة |

### ما يحتاجه المهندس الجديد لبدء Phase 11

1. يقرأ `docs/HANDOFF.md` (45 دقيقة).
2. يشغّل `pytest` — يجب 440.
3. يقرأ `docs/incidents/phase10.md` (5 دقائق).
4. يبدأ بـ **Phase 11.1** (Connection lifecycle API) — القسم §11.1 من الـ handoff يحدد الملفات والاعتبارات.

### الملفات الحرجة التي سيفتحها أولاً في Phase 11

| للاطلاع على | الملف |
|-------------|-------|
| نمط API الحالي | `api/v1/router.py`, `api/v1/health.py` |
| نمط use case | `application/runs/create.py` |
| نمط repository | `adapters/persistence/repositories/run_repo.py` |
| نمط connector wiring | `main.py` block 0f |
| نمط worker | `workers/outbox_worker.py` |
| نمط signal handling | `application/workflows/execute.py` |

**Phase 10 مُغلق رسمياً. ✅**
