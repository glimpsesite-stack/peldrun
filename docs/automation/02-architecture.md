/automation/02-architecture.md

# PELDRUN Automation — Architecture

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md` first.

---

## Table of Contents

1. [Architectural Principles](#1-architectural-principles)
2. [The Layered Model](#2-the-layered-model)
3. [Layer-by-Layer Breakdown](#3-layer-by-layer-breakdown)
4. [Dependency Rules](#4-dependency-rules)
5. [Data Flow](#5-data-flow)
6. [Concurrency Model](#6-concurrency-model)
7. [Failure Isolation](#7-failure-isolation)
8. [Persistence Strategy](#8-persistence-strategy)
9. [The Outbox Pattern](#9-the-outbox-pattern)
10. [The Policy Broker](#10-the-policy-broker)
11. [Idempotency Strategy](#11-idempotency-strategy)
12. [Extension Points](#12-extension-points)
13. [Anti-Patterns](#13-anti-patterns)

---

## 1. Architectural Principles

The automation subsystem is built on eight non-negotiable principles. Every
architectural decision in this document derives from one of them.

### P1. The domain is pure

No file under `domain/` imports SQLAlchemy, FastAPI, or any other
framework. The domain describes *what* an automation, a run, and a case are;
it does not know how they are stored or served.

**Why it matters:** The domain can be tested in milliseconds with no
fixtures. It can be ported to a different storage layer (Postgres, DynamoDB)
without touching business logic.

### P2. Ports define contracts; adapters implement them

Every external concern (persistence, model calls, channel I/O, project
data) is defined as a `Protocol` under `ports/`. Concrete implementations
live under `adapters/`. The application layer depends on ports, never on
adapters.

**Why it matters:** Tests substitute `FakeAdapter` for `RealAdapter` without
mocks or monkey-patching. Swapping SQLite for Postgres touches one file, not
twenty.

### P3. Use cases orchestrate; they do not decide

Every file under `application/` is one use case. It composes domain methods
and port calls into a workflow. It does not contain business rules — those
live in the domain. It does not contain SQL — that lives in adapters.

**Why it matters:** A use case reads top-to-bottom as a sequence of
declarations. "Load the automation. Check the transition is legal. Persist
the new state. Emit a log." No hidden coupling.

### P4. Every step is durable

Any operation that could partially fail (external call, multi-row write,
network I/O) is persisted before and after execution. A crash between
persist points leaves the system in a well-defined state, and a resume
operation picks up from the last good point.

**Why it matters:** The platform executes workflows that can run for hours
across model calls, approval waits, and delivery retries. Without durability,
every crash would lose work.

### P5. Every action goes through the Policy Broker

No side-effectful action executes without `PolicyBroker.authorize_action()`
first. The broker is deterministic: it consults the automation's policies
and the run's budget. It never consults the model.

**Why it matters:** The LLM is untrusted input. A prompt injection in a
customer message cannot cause a refund to be sent, because the broker is
the gate, and the broker does not read the customer's text.

### P6. The outbox is the only path to the outside world

Every external action (send message, deliver webhook, call a model with
side effects) is written to an outbox row first. A worker picks it up and
delivers it. The request handler never performs the side effect inline.

**Why it matters:** A crash between "user clicked Send" and "Telegram
accepted the message" is a well-known distributed-systems problem. The
outbox converts it into a local durable-write problem, which SQLite solves
trivially.

### P7. Optimistic concurrency over locking

Automations use a `revision` counter. Runs use `status` matching. Neither
uses `SELECT ... FOR UPDATE`. Concurrent writers race; one wins; the other
retries with fresh state.

**Why it matters:** Pessimistic locking on SQLite is a footgun (long-held
locks block the entire writer thread). Optimistic concurrency scales to any
number of concurrent operators without ever holding a lock across a network
call.

### P8. Failure isolation is total

A crash in one subsystem must not affect the other two (chat, agent,
automation). Inside automation, a crash in one worker must not affect
its siblings. Inside a worker, a crash in one item must not affect the
rest of the batch.

**Why it matters:** The platform is designed to run unattended for weeks.
A brittle subsystem that takes down the whole process would be a
reliability disaster.

---

## 2. The Layered Model

```
┌───────────────────────────────────────────────────────────────────────┐
│                                                                       │
│  API Layer (api/v1/*)                                                 │
│  ─────────────────────                                                │
│  • FastAPI routers                                                    │
│  • Pydantic request/response models                                   │
│  • HTTP error mapping                                                 │
│  • Calls application use cases                                        │
│  • NEVER calls adapters directly                                      │
│  • NEVER touches the database                                         │
│                                                                       │
└─────────────────────────────────┬─────────────────────────────────────┘
                                  │
                                  ▼
┌───────────────────────────────────────────────────────────────────────┐
│                                                                       │
│  Application Layer (application/*)                                    │
│  ─────────────────────────────────                                    │
│  • One file per use case                                              │
│  • Orchestrates domain + ports                                        │
│  • Owns transaction boundary (for use cases that write)               │
│  • Emits structured logs                                              │
│  • NEVER contains business rules                                      │
│  • NEVER contains SQL                                                 │
│                                                                       │
└─────────────────────────────────┬─────────────────────────────────────┘
                                  │
                                  ▼
┌───────────────────────────────────────────────────────────────────────┐
│                                                                       │
│  Domain Layer (domain/*)                                              │
│  ────────────────────────                                             │
│  • Frozen dataclasses                                                 │
│  • State machine transitions                                          │
│  • Invariant validation in __post_init__                              │
│  • Pure functions (no I/O, no async)                                  │
│  • NEVER imports adapters, ports, application, api                    │
│                                                                       │
└─────────────────────────────────┬─────────────────────────────────────┘
                                  │
                                  │ ports/
                                  ▼
┌───────────────────────────────────────────────────────────────────────┐
│                                                                       │
│  Ports Layer (ports/*)                                                │
│  ────────────────────                                                 │
│  • Protocol classes (structural typing)                               │
│  • DTOs that cross the boundary                                       │
│  • NO implementations                                                 │
│  • NO imports from adapters                                           │
│                                                                       │
└─────────────────────────────────┬─────────────────────────────────────┘
                                  │
                                  ▼
┌───────────────────────────────────────────────────────────────────────┐
│                                                                       │
│  Adapters Layer (adapters/*)                                          │
│  ────────────────────────────                                         │
│  • SQLAlchemy models and repositories                                 │
│  • Channel adapters (Telegram, email)                                 │
│  • Model gateway implementations                                      │
│  • Subprocess connectors                                              │
│  • Implements ports                                                   │
│  • NEVER imports application or api                                   │
│                                                                       │
└───────────────────────────────────────────────────────────────────────┘

    Shared helpers (shared/*) are available to all layers.
    They contain no domain logic and no I/O beyond clock/paths.
```

### Why this layering

- **API depends on application, not vice versa.** The API is disposable; the
  domain is not. If the API is replaced by a GraphQL endpoint, the domain
  does not change.
- **Application depends on ports, not adapters.** The application can be
  tested against `FakeRepository` without a database.
- **Domain depends on nothing.** The domain can be extracted into a shared
  library if needed.
- **Adapters depend on ports, not application.** An adapter that implements
  `RunRepository` does not need to know which use case calls it.

### Boundary enforcement

The repository uses `.importlinter` (in `automation/pyproject.toml`) to
forbid illegal imports at CI time. Example rules:

```toml
[importlinter]
root_packages = ["peldrun_automation"]

[[importlinter.contracts]]
name = "Domain must not import adapters"
type = "forbidden"
source_modules = ["peldrun_automation.domain"]
forbidden_modules = ["peldrun_automation.adapters"]

[[importlinter.contracts]]
name = "Ports must not import application"
type = "forbidden"
source_modules = ["peldrun_automation.ports"]
forbidden_modules = ["peldrun_automation.application"]
```

A PR that breaks these rules fails CI before a single test runs.

---

## 3. Layer-by-Layer Breakdown

### 3.1 API Layer (`api/v1/`)

**Responsibility:** Translate HTTP to use case calls, and use case results
back to HTTP.

**Contains:**

- **Routers.** One file per resource family (automations, workflows, runs,
  schedules, triggers, connections, connectors, cases, contacts, events,
  deliveries, approvals). Each file exports a module-level `router`
  (`APIRouter` instance) that `api/v1/router.py` mounts.
- **Pydantic models.** Request bodies (`CreateAutomationRequest`) and
  response bodies (`AutomationResponse`). These are *not* domain entities.
  They are HTTP-shaped DTOs. Conversions between the two are explicit.
- **Error mapping.** Every router has a `_http_from_error(exc)` function
  that translates `ValidationError`, `NotFoundError`, `ConcurrencyError` to
  the correct HTTP status code with structured detail.

**Does NOT contain:**

- Business rules — no "can this transition happen?" checks. That is the
  domain's job.
- SQL — no direct ORM calls. That is the adapter's job.
- Transactions spanning multiple use cases. Every use case owns its own
  transaction.

**Anti-pattern example:**

```python
# BAD — business logic in the API layer
@router.post("/{automation_id}/pause")
async def pause_endpoint(automation_id: str, db = Depends(get_db)):
    async with db.session_factory() as sess:
        repo = SqlAutomationRepository(sess)
        automation = await repo.get(automation_id)
        if automation.status != AutomationStatus.ENABLED:
            raise HTTPException(400, "cannot pause")
        updated = replace(automation, status=AutomationStatus.PAUSED)
        await repo.update(updated, expected_revision=automation.revision)
```

**Correct:**

```python
# GOOD — API calls a use case
@router.post("/{automation_id}/pause")
async def pause_endpoint(automation_id: str, payload: TransitionRequest, db = Depends(get_db)):
    async with db.session_factory() as sess:
        try:
            automation = await pause_automation(
                session=sess,
                automation_id=automation_id,
                expected_revision=payload.expected_revision,
                now_iso=to_iso(SystemClock().now()),
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc
    return _to_response(automation)
```

The use case enforces the transition; the API just routes.

---

### 3.2 Application Layer (`application/`)

**Responsibility:** Orchestrate one business operation.

**Structure:** Every file is one function (or a small cluster of related
functions). The function signature exposes the full input contract. It
returns a DTO or a domain entity. It raises domain-level exceptions. It
NEVER returns HTTP-aware objects.

**The pattern:**

```python
async def pause_automation(
    *,
    session: AsyncSession,       # transaction carrier
    automation_id: str,
    expected_revision: int,       # optimistic concurrency
    now_iso: str,                # injected clock
) -> Automation:                 # domain entity
    repo = SqlAutomationRepository(session)
    current = await repo.get(automation_id)
    if current is None:
        raise NotFoundError(...)
    if current.revision != expected_revision:
        raise ConcurrencyError(...)
    updated = current.with_status(AutomationStatus.PAUSED, now_iso=now_iso)
    await repo.update(updated, expected_revision=expected_revision)
    logger.info("automation.status_changed", extra={...})
    return updated
```

**Rules:**

1. **Every use case takes `session`** (except read-only that can be pure).
   The caller owns the session. The use case does not commit unless it is
   the sole writer.
2. **Every use case takes `now_iso`.** The clock is injected. This makes
   tests deterministic.
3. **Every use case takes `expected_revision`** (or `expected_status` for
   runs) if it performs an update. This is how concurrency is enforced.
4. **Every use case raises domain exceptions** — not HTTP ones. The API
   layer maps them.
5. **Every use case logs once**, at the end, with the outcome. Not at every
   intermediate step.

**Naming conventions:**

| Prefix | Meaning |
|---|---|
| `create_*` | Produce a new entity |
| `update_*` | Modify existing (with revision check) |
| `get_*` | Read one |
| `list_*` | Read many |
| `validate_*` | Structural check without persistence |
| `pause_*`, `resume_*`, `cancel_*`, `escalate_*` | Specific transitions |
| `dispatch_*` | Fan-out from one trigger to N runs |
| `sync_*` | Reconcile a denormalized projection |

---

### 3.3 Domain Layer (`domain/`)

**Responsibility:** Encode business rules as pure data and pure functions.

**Structure:** Every file contains one or more frozen dataclasses. State
transitions return new instances (never mutate). Invariants are checked in
`__post_init__` and raise `ValidationError`.

**Example — the Automation entity:**

```python
@dataclass(frozen=True, slots=True)
class Automation:
    id: str
    name: str
    scope: AutomationScope
    status: AutomationStatus
    workflow_version: int
    model: ModelSelection
    # ... more fields ...

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("Automation.id must be non-empty.")
        if self.workflow_version < 1:
            raise ValidationError("workflow_version must be >= 1.")

    def with_status(self, target: AutomationStatus, *, now_iso: str) -> "Automation":
        allowed = ALLOWED_AUTOMATION_TRANSITIONS.get(self.status, frozenset())
        if target not in allowed:
            raise ValidationError(f"Invalid transition: {self.status.value} -> {target.value}")
        return replace(
            self,
            status=target,
            revision=self.revision + 1,
            updated_at=now_iso,
        )
```

**Key properties:**

1. **Frozen.** Dataclasses are `frozen=True`. No setters. No mutation.
2. **Slotted.** `slots=True` for memory efficiency in hot paths.
3. **Validating.** `__post_init__` rejects invalid state.
4. **Transitional.** State changes go through explicit `with_*()` methods.
5. **Side-effect-free.** No I/O, no async, no exceptions from external
   calls.

**State machines:**

Every domain with a lifecycle has a transition table in `status.py`:

```python
ALLOWED_AUTOMATION_TRANSITIONS: dict[AutomationStatus, frozenset[AutomationStatus]] = {
    AutomationStatus.ENABLED: frozenset({AutomationStatus.PAUSED, AutomationStatus.DISABLED}),
    AutomationStatus.PAUSED: frozenset({AutomationStatus.ENABLED, AutomationStatus.DISABLED}),
    AutomationStatus.DISABLED: frozenset({AutomationStatus.ENABLED}),
}
```

The `with_status` method validates against the table. **Never** allow a
transition that is not in the table. **Never** bypass `with_status` to set
status directly.

**Current state machines:**

| Domain | File | States |
|---|---|---|
| Automation | `domain/automation/status.py` | ENABLED, PAUSED, DISABLED |
| Run | `domain/execution/state.py` | PENDING, RUNNING, WAITING_APPROVAL, WAITING_DELAY, SUCCEEDED, FAILED, CANCELLED |
| StepRun | `domain/execution/state.py` | PENDING, RUNNING, WAITING, SUCCEEDED, FAILED, SKIPPED |
| Case | `domain/support/lifecycle.py` | OPEN, WAITING_CUSTOMER, WAITING_HUMAN, WAITING_APPROVAL, RESOLVED, CLOSED |
| Approval | `domain/automation/status.py` | PENDING, APPROVED, REJECTED, EXPIRED |
| Outbox | `domain/automation/status.py` | PENDING, SENDING, SENT, UNCERTAIN, DEAD |

---

### 3.4 Ports Layer (`ports/`)

**Responsibility:** Define the contracts the domain expects from the outside
world.

**Structure:** Every file contains one or more `Protocol` classes and the
DTOs they exchange.

**Example — `RunRepository`:**

```python
@runtime_checkable
class RunRepository(Protocol):
    async def get(self, run_id: str) -> Run | None: ...
    async def find_by_idempotency_key(self, key: str) -> Run | None: ...
    async def add(self, run: Run) -> None: ...
    async def update_status(self, run: Run, *, expected_status: RunStatus) -> None: ...
```

**Rules:**

1. **Every port is a `Protocol`**, not an abstract base class. This allows
   structural typing — a class satisfies the port if it has the right
   methods, without inheriting from anything.
2. **Every port method is `async`** (except pure computation helpers). Even
   if an implementation is synchronous today (SQLite), making the port async
   means it can be replaced by an async implementation later.
3. **Ports carry no implementation.** No default methods, no helper
   functions, no imports from adapters.
4. **Ports are `@runtime_checkable`** so `isinstance(x, Port)` works at
   runtime. This is used for feature detection (e.g. "does this adapter
   support comments?") without type gymnastics.

---

### 3.5 Adapters Layer (`adapters/`)

**Responsibility:** Implement ports against concrete technologies.

**Structure:** One file per adapter. Adapters are grouped by concern:

- `adapters/persistence/` — SQLAlchemy models, mappers, repositories
- `adapters/channels/` — Telegram, email, fake
- `adapters/models/` — model gateways
- `adapters/project/` — project data readers
- `adapters/scheduler/` — cron scheduler
- `adapters/queue/` — durable queue
- `adapters/connector_runtime/` — subprocess management
- `adapters/secrets/` — secret storage

**Example — the SQLAlchemy repository pattern:**

```python
class SqlRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, run_id: str) -> Run | None:
        stmt = select(RunModel).where(RunModel.id == run_id)
        row = (await self._session.execute(stmt)).scalar_one_or_none()
        return run_to_domain(row) if row else None

    async def add(self, run: Run) -> None:
        self._session.add(run_to_orm(run))
        try:
            await self._session.commit()
        except IntegrityError as exc:
            await self._session.rollback()
            raise ConcurrencyError(...) from exc
```

**Rules:**

1. **Repositories are constructed per-session.** They hold a reference to
   the session but do not open or close it.
2. **Repositories commit or flush**, never both. A repository that uses
   `flush` is self-contained for the caller's transaction; a repository that
   uses `commit` is self-contained for one-shot calls.
3. **`populate_existing=True` on every SELECT.** The session factory uses
   `expire_on_commit=False`, so without this, a `get` right after an `update`
   returns the stale cached instance.
4. **Domain ↔ ORM conversion is explicit.** Never use `asdict()` blindly —
   it leaks private fields and breaks invariants. Every mapper is hand-written.
5. **Adapters raise domain exceptions**, not SQLAlchemy exceptions. A
   `IntegrityError` becomes `ConcurrencyError`. An `OperationalError` becomes
   an `ExecutionError`.

---

### 3.6 Shared Layer (`shared/`)

**Responsibility:** Cross-cutting helpers with no domain knowledge.

**Contents:**

- `shared/db/` — engine, session, base model, unit of work
- `shared/security/` — crypto, permissions, sanitization
- `shared/errors.py` — the exception hierarchy
- `shared/clock.py` — injectable clock
- `shared/ids.py` — UUIDv7 generation
- `shared/logging.py` — structured logger factory
- `shared/telemetry.py` — OpenTelemetry setup
- `shared/pagination.py` — cursor pagination helpers
- `shared/idempotency.py` — idempotency key composition
- `shared/paths.py` — data directory resolution
- `shared/signals.py` — control-flow signals (e.g. pause for approval)

**Rules:**

1. **`shared/` never imports `domain/` or `application/` or `adapters/`.**
   It is below everything else.
2. **`shared/errors.py` is the single source of truth for the exception
   hierarchy.** Every domain exception inherits from a base there.
3. **`shared/clock.py` is the only place that reads the system clock.**
   Everything else takes `now_iso` as a parameter.

---

## 4. Dependency Rules

The following table shows which layer is allowed to import from which.
**Read this before adding any import.**

| From ↓ / To → | domain | ports | shared | application | adapters | api |
|---|---|---|---|---|---|---|
| **domain** | ✅ | ❌ | ✅ | ❌ | ❌ | ❌ |
| **ports** | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ |
| **shared** | ❌ | ❌ | ✅ | ❌ | ❌ | ❌ |
| **application** | ✅ | ✅ | ✅ | ✅ (own) | ❌ | ❌ |
| **adapters** | ✅ | ✅ | ✅ | ❌ | ✅ (own) | ❌ |
| **api** | ✅ | ✅ | ✅ | ✅ | ✅ (only for `deps.py` wiring) | ✅ (own) |

### Notes

- **`ports/` may import `domain/`.** A `RunRepository` port needs to
  reference the `Run` entity. That is fine — the domain is a pure data
  model.
- **`domain/` may NOT import `ports/`.** If a domain rule needs data from a
  port, that means the rule should be a use case instead.
- **`api/` may import `adapters/`** only in `deps.py`, where FastAPI
  dependency wiring happens. Every other file in `api/` should only import
  `application/` and `ports/`.
- **`adapters/` may NOT import `application/`.** Adapters serve use cases;
  they must not call them.

### How violations are detected

`importlinter` runs in CI. It parses the module graph and fails the build
if any of the rules above are violated. Adding `from omweb.automation.application.x import y` to an adapter will fail the next CI run.

### Escaping the rules

Sometimes an adapter needs a helper that lives in `application/`. Examples:

- An adapter needs a type from `application/context/provenance.py`.
- A repository needs a DTO from `application/support/`.

In these cases, the correct fix is:

1. Move the helper to `shared/` if it is generic.
2. Move the helper to `ports/` if it is a contract.
3. Duplicate the tiny piece of code in the adapter if neither applies.

**Do not** add an exception to the linter. If you feel tempted, you have
probably found a layering violation, not a legitimate exception.

---

## 5. Data Flow

### 5.1 Read path — automation detail

```
Client
  │ GET /api/automation/v1/automations/{id}
  ▼
api/v1/automations.py:get_automation_endpoint
  │
  ▼
automation_repo.get(id)  ─── adapters/persistence/repositories/automation_repo.py
  │                              │
  │                              ├─ SELECT FROM automations WHERE id = ?
  │                              ├─ map ORM row → domain.Automation
  │                              │
  ▼
_to_response(automation)         ← converts domain to HTTP response
  │
  ▼
Client
```

**No writes. No use case. The API layer calls the repository directly for
pure reads.**

This is intentional. A "get one" that returns the exact same shape as the
stored entity does not need a use case. Use cases exist to orchestrate
multiple steps; a pure read is one step.

**When is a use case used for a read?** When the read requires composition
(e.g. `GET /cases/{id}` returns a case and its messages — that composition
is a use case).

### 5.2 Write path — pause automation

```
Client
  │ POST /api/automation/v1/automations/{id}/pause
  ▼
api/v1/automations.py:pause_automation_endpoint
  │ (parses body, gets now_iso, opens session)
  ▼
application/automations/activate.py:pause_automation
  │
  ├─ automation_repo.get(id)  ─── load current entity
  │   if None: raise NotFoundError
  │
  ├─ check expected_revision  ─── optimistic concurrency
  │   if mismatch: raise ConcurrencyError
  │
  ├─ current.with_status(PAUSED, now_iso)  ─── domain transition
  │   if invalid: raise ValidationError
  │
  ├─ automation_repo.update(updated, expected_revision)
  │   └─ UPDATE automations SET ... WHERE id = ? AND revision = ?
  │      if rowcount == 0: raise ConcurrencyError
  │
  └─ logger.info("automation.status_changed", ...)
  │
  ▼
AutomationResponse
  │
  ▼
Client (200 OK)
```

### 5.3 Trigger path — schedule fires

```
scheduler_worker.run (loop)
  │
  ▼
scheduler_worker.run_once
  │
  ▼
dispatch_due_schedules (application/triggers/intake.py)
  │
  ├─ scheduler.claim_due_schedules(now)
  │   └─ UPDATE schedules SET state='claimed' WHERE ...
  │      RETURNING id, automation_id, next_fire_at, ...
  │
  ├─ for each claimed request:
  │   ├─ automation_repo.get(automation_id)
  │   ├─ if automation paused/deleted: skip
  │   ├─ create_run(...)  ─── idempotent
  │   │   └─ run_repo.add + queue.enqueue
  │   └─ scheduler.complete_fire(...)
  │       └─ UPDATE schedules SET next_fire_at = ...
  │
  └─ return IntakeResult
```

### 5.4 Execution path — run worker executes

```
run_worker.run (loop)
  │
  ▼
run_worker.run_once
  │
  ├─ queue.lease_one(worker_id, now)
  │   └─ UPDATE run_queue SET leased_by=?, lease_expires_at=?
  │      WHERE status='pending' AND run_id IN (...)
  │
  ├─ WorkflowExecutor.execute(run_id)
  │   │
  │   ├─ run_repo.get(run_id)
  │   ├─ if terminal: return  ─── idempotent
  │   ├─ run.with_status(RUNNING)  ─── transition
  │   ├─ workflow_loader.load(automation_id, workflow_version)
  │   │
  │   ├─ for step in workflow.steps:
  │   │   ├─ skip if step_run already SUCCEEDED  ─── idempotent
  │   │   ├─ create step_run (PENDING)
  │   │   ├─ step_run.with_status(RUNNING)
  │   │   ├─ dispatcher.execute(step)  ─── AI/action/etc.
  │   │   └─ step_run.with_status(SUCCEEDED, output_payload)
  │   │
  │   └─ run.with_status(SUCCEEDED)
  │
  └─ queue.complete(lease_id)
```

### 5.5 Delivery path — outbox worker sends

```
outbox_worker.run (loop)
  │
  ▼
outbox_worker.run_once
  │
  ├─ outbox_repo.recover_expired(now)
  │   └─ UPDATE outbox SET status='pending' WHERE status='sending' AND lease_expired
  │
  ├─ for _ in range(max_per_pass):
  │   ├─ outbox_repo.claim_next(worker_id, lease_seconds, now)
  │   │   └─ UPDATE outbox SET status='sending' WHERE ...
  │   │
  │   ├─ channel = channel_resolver(item.channel_kind)
  │   │
  │   ├─ result = channel.send(SendRequest(...))
  │   │   ├─ success:    outbox_repo.complete(sent)
  │   │   ├─ retryable:  outbox_repo.fail(retry_at=backoff)
  │   │   ├─ uncertain:  outbox_repo.mark_uncertain()
  │   │   └─ permanent:  outbox_repo.fail(retry_at=None) → DEAD
  │   │
  │   └─ (continue to next item)
  │
  └─ sess.commit()  ← the entire pass is atomic
```

### 5.6 Event path — inbound message creates case

```
Connector process (telegram.py)
  │ long-polls Telegram API
  │ on message: sends JSON-RPC event to automation service
  ▼
adapters/channels/telegram.py:fetch_inbound
  │ returns InboundMessage DTO
  ▼
application/triggers/event_intake.py:ingest_inbound_message
  │
  ├─ event_repo.add_event(connection_id, external_id, ...)
  │   └─ INSERT INTO inbox_events
  │
  └─ return IngestResult
  │
  (later, on next inbox_worker pass)
  ▼
inbox_worker.run_once
  │
  ├─ event_repo.claim_next(worker_id, now)
  │
  └─ dispatch_inbound_event(event)
      │
      ├─ event_repo.find_subscriptions(event_type, connection_id)
      ├─ for each subscription:
      │   ├─ automation_repo.get(automation_id)
      │   ├─ if paused: skip
      │   └─ create_run(...)  ─── idempotent
      │
      └─ event_repo.complete(event_id)
  │
  (later, on next run_worker pass)
  ▼
run_worker executes the workflow
  │
  ... (workflow has a trigger step that calls process_inbound_message)
  │
  ▼
application/support/process_message.py
  │
  ├─ resolve_or_create_contact
  ├─ match_or_create_case
  └─ add_message (INBOUND)
```

---

## 6. Concurrency Model

### 6.1 The single-writer rule

The automation service is a single-process deployment. It uses SQLite in
WAL mode, which permits one writer at a time. Multiple asyncio tasks
(workers) contend for the writer lock, and SQLite serializes them.

**Consequences:**

- **All writes are serialized.** There is never parallel writing.
- **Reads are concurrent** (WAL allows multiple readers).
- **Long transactions block all writers.** Never hold a transaction across
  a network call.

**Consequence for design:**

- **Never hold a session open across an `await` that touches the network.**
  Load what you need, close the session, do the network call, open a new
  session to persist.
- **Use `lease` + `heartbeat` for long-running work.** A run that could
  take 10 minutes must not hold a transaction for 10 minutes.
- **Batch writes.** Multiple `INSERT`s in one transaction are dramatically
  faster than sequential transactions.

### 6.2 Optimistic concurrency primitives

| Entity | Primitive | Field | Failure |
|---|---|---|---|
| Automation | Revision counter | `revision` | `ConcurrencyError` |
| Run | Status match | `status` | `ConcurrencyError` |
| StepRun | Status match | `status` | `ConcurrencyError` |
| Outbox | Status + lease | `status` + `lease_owner` | Retry-safe (`reclaim`) |
| Queue item | Status + lease | `status` + `lease_owner` | Retry-safe |
| Event | Status + lease | `status` + `lease_owner` | Retry-safe |
| Schedule | Status match | `state` | Retry-safe (`release_claim`) |

**The rule:** if two writers race to update the same row, exactly one wins
(rowcount=1); the other fails (rowcount=0) and raises `ConcurrencyError`.
The caller can retry with fresh state or surface the conflict to the user.

**Never** use a lock (SELECT FOR UPDATE). SQLite does not support it
efficiently, and optimistic concurrency has no such cost.

### 6.3 Leases

For long-running work (queued items, inbox events, outbox items), a worker
**leases** an item:

```sql
UPDATE run_queue
SET status = 'leased', leased_by = ?, lease_expires_at = ?
WHERE run_id = ? AND status = 'pending'
```

If the worker crashes, the lease expires. On the next pass,
`recover_expired_leases`:

```sql
UPDATE run_queue
SET status = 'pending', leased_by = NULL, lease_expires_at = NULL
WHERE status = 'leased' AND lease_expires_at < ?
```

This is the "at-least-once" guarantee: an item may be leased twice if the
first worker was too slow, but the item's idempotency key ensures the
downstream effect happens at most once.

### 6.4 Idempotency keys

Every trigger that could fire twice gets an idempotency key:

| Source | Key composition |
|---|---|
| Manual run | Caller-supplied, or `manual:{uuid4}` per click |
| Scheduled run | `sched:{schedule_id}:{scheduled_for}` |
| Event run | `event:{automation_id}:{event_id}` |
| Conditional run | `cond:{schedule_id}:{scheduled_for}` |
| Reply to case | `case_reply:{case_id}:{reply_key}` |
| Case task creation | `case:{case_id}:{title}` |
| Delivery | `case_reply:{case_id}:{reply_key}` (same as above) |

The key is stored in a `UNIQUE` column. A second insert with the same key
fails with `IntegrityError`, which the repository translates to
`ConcurrencyError`. The use case catches this and re-reads the winner.

**Never** compute idempotency keys from `now()`. The whole point is that
two callers computing the key for the same event get the same result.

---

## 7. Failure Isolation

### 7.1 Level 1 — Subsystem isolation

The three major subsystems (chat, agent, automation) do not share process
resources at the lifecycle level:

- The automation service is initialized after chat and agent.
- If automation bootstrap fails, chat and agent continue normally.
- If automation crashes, chat and agent continue normally.
- If chat or agent crashes, automation continues normally.

**How:** `omweb/main.py` wraps each subsystem's startup in a try/except. A
failed bootstrap is logged at ERROR, not raised.

### 7.2 Level 2 — Worker isolation

Inside automation, each worker is independent:

- `inbox_worker.run(stop_event)` — one task
- `scheduler_worker.run(stop_event)` — one task
- `run_worker.run(stop_event)` — one task
- `outbox_worker.run(stop_event)` — one task
- `recovery_worker.run(stop_event)` — one task
- `knowledge_worker.run(stop_event)` — one task

Each is started by `WorkerSupervisor`. If one worker crashes:

- The crash is logged.
- The other workers continue.
- The supervisor marks the crashed worker as crashed in its health endpoint.
- The supervisor does NOT restart it automatically.

**Rationale:** Auto-restart hides bugs. If a worker crashes deterministically
(e.g. always raises on the first iteration), auto-restart creates an infinite
crash loop that floods logs and burns CPU. Better: crash once, log loudly,
wait for operator intervention.

### 7.3 Level 3 — Item isolation

Inside a worker's per-pass loop, each item is processed in its own try/except:

```python
for item in batch:
    try:
        await self._process_one(item, now_iso)
    except Exception as exc:
        logger.exception("worker.item_failed", extra={"item_id": item.id})
        # Continue to next item
```

A single poisoned item does not stop the batch. The item is logged, and the
worker moves on.

### 7.4 Level 4 — Action isolation

Inside a run, each step is guarded:

```python
try:
    output = await step_dispatcher.execute(step, step_run)
except RunPausedForApproval as pause:
    return await self._pause_run(run, pause)
except Exception as exc:
    return await self._fail_run(run, code="step_execution_failed", message=str(exc))
```

A failing step fails the whole run — but only the run. Other runs continue.
The step's failure is recorded in `step_runs` for debugging.

---

## 8. Persistence Strategy

### 8.1 SQLite configuration

```python
# shared/db/engine.py
engine = create_async_engine(
    f"sqlite+aiosqlite:///{db_path}",
    connect_args={"check_same_thread": False},
    pool_pre_ping=True,
)

# On each connection:
PRAGMA journal_mode = WAL;        # concurrent readers, single writer
PRAGMA synchronous = NORMAL;      # balance durability and speed
PRAGMA foreign_keys = ON;         # enforce FK constraints
PRAGMA busy_timeout = 5000;       # wait up to 5s on locks
```

### 8.2 Session lifecycle

```python
async with db_config.session_factory() as sess:
    # sess is an AsyncSession
    # use it
    # it auto-closes on exit
```

The session factory:

- Sets `autoflush=False` (flush is explicit)
- Sets `expire_on_commit=False` (returned objects remain usable after commit)
- Is NOT shared between requests; every request opens its own session

### 8.3 Transaction boundaries

**Rules:**

1. **Read-only endpoints**: one session, no commit, closed at the end.
2. **Write endpoints**: one session, one commit at the end (inside the try
   block), rollback on exception.
3. **Use cases that orchestrate multiple writes**: the caller commits, the
   use case uses `flush` only.
4. **Repository methods**: either `flush` only (composable) or `commit`
   only (self-contained). Never both.

**Where each applies:**

| Layer | Pattern | Reason |
|---|---|---|
| API endpoints | commit at end | The endpoint is the transaction boundary |
| Application use cases | flush only | The caller composes them |
| Repositories (composable) | flush only | Lets use cases compose |
| Repositories (one-shot) | commit | Workers call them directly |

**Examples:**

- `SqlAutomationRepository.add()` — commits. Called from a worker that has
  no outer transaction.
- `SqlConnectorRepository.add_connection()` — flushes. Called from
  `create_connection` use case, which is called from an API endpoint that
  commits.

### 8.4 Migrations

- **All migrations are in `migrations/versions/`.**
- **Migration numbers are monotonic** (13 migrations so far).
- **The head is run at startup** by `main.py` before any worker starts.
- **Adding a migration:**
  1. `alembic revision -m "description"`
  2. Write `upgrade()` and `downgrade()`
  3. Never edit an applied migration.

**Migration history:**

| # | Name | Adds |
|---|---|---|
| 1 | initial_schema_automation_workflow | automations, workflows, steps |
| 2 | add_execution_tables | runs, run_steps |
| 3 | add_durable_queue | run_queue |
| 4 | add_schedules_table | schedules |
| 5 | add_knowledge_index | knowledge_docs, chunks, FTS5 |
| 6 | add_accounting_tables | usage_ledger, budget_reservations |
| 7 | add_policy_tables | policies, decisions, approvals |
| 8 | add_connector_tables | connector_packages, connections, secrets, state |
| 9 | add_outbox_tables | outbox, delivery_attempts |
| 10 | add_approved_permissions | `connector_packages.approved_permissions_json` |
| 11 | add_support_tables | contacts, contact_identities, cases, case_messages |
| 12 | add_event_tables | inbox_events, event_subscriptions |
| 13 | add_case_scope_to_outbox | `outbox.case_id`, nullable `run_id` |

### 8.5 Backup strategy

The automation DB is a single SQLite file. Backup is:

```powershell
# While the service is running (WAL mode makes this safe)
sqlite3 D:\AI\peldrun\storage\automation.db ".backup D:\backup\automation-$(date).db"
```

Or copy `automation.db`, `automation.db-wal`, and `automation.db-shm` while
stopped.

**Backup cadence:** daily for production, or before every upgrade.

---

## 9. The Outbox Pattern

### 9.1 Why outbox

Sending a message to an external service is *not atomic* with any local
state. The two standard failure modes:

1. **Send succeeded, but the local transaction rolled back.** The message
   was delivered but the platform thinks it wasn't. → Duplicate send.
2. **Local transaction committed, but the send failed.** The platform thinks
   the message was sent, but the customer never received it. → Silent loss.

The outbox pattern fixes both by *reversing* the transaction order:

1. Write the intent to send into `outbox` **in the same transaction** that
   records the decision.
2. The transaction commits.
3. A separate worker reads the outbox and delivers the message.
4. The worker marks the row `sent`, `uncertain`, or `dead`.

**Result:** the intent is durable before any send. If delivery fails, the
intent remains in the outbox and can be retried. If the worker crashes, the
intent is not lost.

### 9.2 Outbox state machine

```
PENDING ──claim──> SENDING ──complete──> SENT
                     │
                     ├──fail (retryable)──> PENDING (with retry_at)
                     │
                     ├──fail (permanent)──> DEAD
                     │
                     └──mark_uncertain──> UNCERTAIN (terminal)
```

- **PENDING**: waiting to be delivered.
- **SENDING**: a worker is currently delivering it (has a lease).
- **SENT**: delivered successfully (has `external_message_id`).
- **UNCERTAIN**: the send may or may not have succeeded (timeout, network
  error after send). Terminal. Manual reconciliation required.
- **DEAD**: delivery permanently failed (invalid recipient, exhausted
  retries, permanent channel error). Terminal.

### 9.3 Idempotency key

Every outbox row has a **globally unique `idempotency_key`**. Attempts to
insert a second row with the same key fail with `IntegrityError`, which
the enqueue use case treats as "already queued" and returns the existing
row.

**Key composition for the reply flow:**

```
case_reply:{case_id}:{reply_key}
```

Where `reply_key` is:
- The request's `Idempotency-Key` header if present, or
- A UUIDv4 generated once per click, if not.

This means:
- A double-click produces two requests with the **same** header → one outbox row.
- A curl without the header produces two requests with different UUIDs → two rows.

**The header is the caller's promise.** If the caller does not supply it,
the platform treats each call as a distinct intent.

### 9.4 Delivery attempts

Every attempt is recorded in `delivery_attempts`:

| Column | Purpose |
|---|---|
| `outbox_id` | Which item was attempted |
| `attempt_number` | 1-indexed |
| `started_at`, `finished_at` | Timing |
| `status` | `sent`, `failed`, `uncertain` |
| `error_code`, `error_message` | Why it failed |

`outbox.last_error_json` overwrites on every retry (only the most recent
error is visible). `delivery_attempts` keeps the full sequence.

### 9.5 Uncertainty handling

An `UNCERTAIN` row must **never** be retried automatically. Retrying would
risk double-delivery.

The manual reconciliation path (not yet implemented):

1. Operator sees the uncertain row in the UI.
2. Operator checks the external service (did the message arrive?).
3. Operator marks it `sent` (with the external id) or `dead` (permanent
   failure).

Until that path exists, `UNCERTAIN` is effectively `DEAD` for the operator.

---

## 10. The Policy Broker

### 10.1 The gatekeeper

`application/actions/broker.py:PolicyBroker` is the only thing standing
between an AI-generated action and an external side effect.

**Every action must call:**

```python
decision = await broker.authorize_action(
    ActionRequest(
        automation_id=automation.id,
        project_id=automation.project_id,
        run_id=run.id,
        action_type="send.telegram",
        action_ref="step:send",
        payload={"chat_id": "...", "text": "..."},
    ),
    now_iso=now_iso,
)
if not decision.is_allow:
    raise ValidationError(f"Action not authorized: {decision.reason}")
```

### 10.2 Decision precedence

The broker evaluates in this order:

1. **Existing approval**: if the run already has an approved approval for
   this `(run_id, action_type, action_ref)`, allow. Makes retries idempotent.
2. **Automation exists**: if not, deny.
3. **Budget**: if the run has exceeded `max_run_tokens`, require approval.
4. **Policies**: find the first matching rule for `action_type`. Use its
   decision (`allow`, `deny`, `require_approval`).
5. **Default**: if no rule matched, allow.

The default is `allow` — **not** `deny`. Rationale: the automation's
`ActionRegistry` (in the config) is the allowlist. If the operator
configured the action, they have opted in.

### 10.3 The ActionKind enum

`shared/security/permissions.py:ActionKind` is the closed set of
authorizable actions:

```python
class ActionKind(StrEnum):
    SEND_TELEGRAM = "send.telegram"
    SEND_EMAIL = "send.email"
    SEND_WEBHOOK = "send.webhook"
    CREATE_TASK = "task.create"
    UPDATE_TASK_STATUS = "task.update_status"
    COMMENT_ON_TASK = "task.comment"
    LINK_CASE_TO_TASK = "task.link_case"
    REPLY_TO_CASE = "case.reply"
    ESCALATE_CASE = "case.escalate"
    CHANGE_CASE_STATUS = "case.change_status"
    CALL_MODEL = "model.call"
    REQUEST_APPROVAL = "approval.request"
```

Adding a new action kind requires:

1. Add the enum member.
2. Add it to the automation's policies (or use `"*"`).
3. Update the UI to grant it.

**Never** bypass the enum. Never invent a string.

### 10.4 Approval workflow

When the broker returns `require_approval`, it creates a row in `approvals`
with status `pending`:

```
PENDING ──approve──> APPROVED ──(run resumes)──> succeeds
        ├──reject──> REJECTED
        └──expire──> EXPIRED
```

The run transitions to `waiting_approval`. An operator approves or rejects
via the approvals API. On approve, the run is re-enqueued, and the
`find_approved` short-circuit allows the action.

**Retries and approvals interact safely.** If the run executes the same
step again (crash + resume), the broker finds the approved decision and
returns `allow` immediately — no second approval required.

---

## 11. Idempotency Strategy

### 11.1 Every retry is safe

The platform assumes any operation may retry. This means every write must
be idempotent at some level.

| Operation | Idempotency mechanism |
|---|---|
| Create run from trigger | `idempotency_key` UNIQUE column |
| Create case from message | `(connection_id, external_event_id)` UNIQUE column |
| Add subscription | Diff-based sync (idempotent) |
| Enqueue delivery | `idempotency_key` UNIQUE column |
| Execute step | `(run_id, step_id, attempt)` idempotent — skip if already SUCCEEDED |
| Approve action | `(run_id, action_type, action_ref)` short-circuit |
| Task creation | Deterministic `task_id` from `idempotency_key` SHA-256 |

### 11.2 The three idempotency layers

**Layer 1 — Event deduplication**

`inbox_events` has UNIQUE `(connection_id, external_event_id)`. A channel
that redelivers the same message does not create a second event.

**Layer 2 — Run deduplication**

`runs` has UNIQUE `idempotency_key`. A trigger that fires twice for the
same event creates one run.

**Layer 3 — Delivery deduplication**

`outbox` has UNIQUE `idempotency_key`. A user who double-clicks Send
creates one delivery.

**Each layer is independently sufficient** for its own concern. Together
they guarantee that even a cascading failure (worker crash during retry
during redelivery) produces exactly one effect.

### 11.3 Effectively-once, not exactly-once

The platform **does not claim exactly-once delivery**. It claims
**effectively-once** for channels that support idempotency:

- Telegram: `sendMessage` is not idempotent by default. Sending twice
  produces two messages.
- Email: SMTP is not idempotent.
- Webhooks: depends on the receiver.

The platform's guarantee: **at most one outbox row per intent**. If the
channel delivers twice (due to network retry by the channel itself), that
is the channel's problem, not the platform's.

To convert this into effectively-once, the channel adapter must forward
the `idempotency_key` to the channel in a way the channel respects (e.g.
email `Message-ID`, webhook header). Telegram does not support this today,
so a Telegram send is at-most-once from the platform's perspective, and
the operator sees `UNCERTAIN` on timeout.

---

## 12. Extension Points

The platform is designed to be extended without touching existing code.
The following are the intended extension points.

### 12.1 New step type

To add a step type (e.g. `web_scrape`):

1. Add member to `domain/workflow/step.py:StepType`.
2. Add handler in `application/workflows/step_dispatcher.py`.
3. Add validation in `domain/workflow/validator.py` if needed.
4. Add migration for any required schema changes.
5. Update `api/v1/workflows.py` schema to allow the new step type.

**Do not** edit the executor. The executor is step-type-agnostic; it
delegates to the dispatcher.

### 12.2 New connector

To add a connector (e.g. Slack):

1. Create `connectors/bundled/slack/` directory.
2. Write `manifest.json` following the schema.
3. Write `connector.py` with `async def run(config, rpc)`.
4. Implement the connector protocol (`initialize`, `send`, `health`,
   `shutdown`, `subscribe_events`).
5. Add to `connectors/bundled/__init__.py` if bundled.
6. Add integration test in `tests/integration/test_slack_connector.py`.

**Do not** edit the supervisor, registry, or manifest parser. The connector
is discovered via the registry scan.

### 12.3 New model provider

Model providers live in PELDRUN's existing LLM infrastructure, not in
automation. To add a provider:

1. Implement `peldrun.llm.providers.factory` provider.
2. Register in `peldrun.llm.providers.registry`.
3. Use the model in an automation — no automation code change required.

### 12.4 New trigger type

To add a trigger (e.g. `webhook`):

1. Add subclass in `domain/triggers/`.
2. Register in `domain/triggers/registry.py`.
3. Add parser case if the shape is complex.
4. Add dispatch path in `application/triggers/` (if the trigger has
   dispatch logic distinct from existing paths).
5. Add API endpoint if the trigger is user-configured.

### 12.5 New context source

To add a context source (e.g. "Jira tickets"):

1. Extend `ports/project_context.py` with the new read method.
2. Implement in a new adapter (`adapters/project/jira_adapter.py`).
3. Extend `application/context/resolver.py` to consult it.
4. Extend `application/context/provenance.py:SourceType`.
5. Add to the automation's `context_config` schema.

### 12.6 New permission

To add an action kind:

1. Add enum member to `shared/security/permissions.py:ActionKind`.
2. Add to documentation (`10-security.md`).
3. Update the UI's policy editor to show the new kind.
4. Update any default policies to include it if needed.

**Do not** add a permission without a matching action. An orphan permission
is a maintenance debt.

### 12.7 New worker

To add a worker (e.g. "analytics worker"):

1. Create `workers/analytics_worker.py` with `async def run(stop_event)`.
2. Register in `main.py`'s `WorkerSupervisor` initialization.
3. Add shutdown handling in `main.py`.
4. Add integration test in `tests/integration/test_workers_e2e.py`.

**Do not** add a worker that runs in a hot loop. Workers sleep on empty
passes. A worker that spins will burn CPU.

---

## 13. Anti-Patterns

These are the mistakes to avoid. Every one has been made and fixed at
least once.

### 13.1 Calling an adapter from the API layer

**Wrong:**

```python
@router.get("/{automation_id}")
async def get_automation_endpoint(automation_id: str, db = Depends(get_db)):
    async with db.session_factory() as sess:
        repo = SqlAutomationRepository(sess)  # ← adapter in API
        automation = await repo.get(automation_id)
    return automation
```

**Right:**

```python
@router.get("/{automation_id}")
async def get_automation_endpoint(automation_id: str, db = Depends(get_db)):
    async with db.session_factory() as sess:
        automation = await get_automation(session=sess, automation_id=automation_id)
    return _to_response(automation)
```

Even for a "simple get", use a use case. The use case can add caching,
validation, or cross-cutting concerns later without touching the API.

### 13.2 Business rules in the API layer

**Wrong:**

```python
if automation.status == "enabled":
    new_status = "paused"
else:
    raise HTTPException(400, "cannot pause")
```

**Right:**

```python
updated = automation.with_status(AutomationStatus.PAUSED, now_iso=now_iso)
# if the transition is illegal, with_status raises ValidationError
```

The state machine belongs to the domain. The API translates exceptions.

### 13.3 SQL in the application layer

**Wrong:**

```python
async def list_automations(session, project_id):
    rows = await session.execute(
        select(AutomationModel).where(AutomationModel.project_id == project_id)
    )
    return [to_domain(r) for r in rows]
```

**Right:**

```python
async def list_automations(session, project_id):
    repo = SqlAutomationRepository(session)
    return await repo.list_for_project(project_id)
```

The application layer orchestrates; it does not query.

### 13.4 Mutable domain entities

**Wrong:**

```python
automation.status = AutomationStatus.PAUSED
```

**Right:**

```python
paused = automation.with_status(AutomationStatus.PAUSED, now_iso=now_iso)
```

Domain entities are frozen. Every change produces a new instance with a
new revision. This is what makes optimistic concurrency work.

### 13.5 Holding a session across a network call

**Wrong:**

```python
async with db.session_factory() as sess:
    run = await run_repo.get(run_id)
    result = await model_gateway.call(...)  # network — 30 seconds
    await run_repo.update_status(run, ...)  # ← session held for 30s
```

**Right:**

```python
async with db.session_factory() as sess:
    run = await run_repo.get(run_id)
# session closed

result = await model_gateway.call(...)  # network — session not held

async with db.session_factory() as sess:
    run = await run_repo.get(run_id)  # reload
    await run_repo.update_status(...)
```

**Or:** use a lease. Lease the item, do the network call, then update.
The lease protects against double-processing; the closed session frees the
SQLite writer lock.

### 13.6 Auto-restart workers

**Wrong:**

```python
while not stop_event.is_set():
    try:
        await worker.run_once()
    except Exception:
        logger.exception("worker crashed")
        # restart immediately
```

**Right:**

```python
while not stop_event.is_set():
    try:
        await worker.run_once()
    except Exception:
        logger.exception("worker crashed")
        await asyncio.sleep(1)  # backoff
```

Or better: let the worker crash and mark it as crashed in the supervisor.
The operator sees it in `/readyz`.

### 13.7 Retrying UNCERTAIN outbox rows

**Wrong:**

```python
if item.status == "uncertain":
    # retry it
    await repo.retry(item.id)
```

**Right:**

```python
if item.status == "uncertain":
    # NEVER retry
    # Wait for manual reconciliation
    logger.warning("uncertain delivery needs manual review", extra={"outbox_id": item.id})
```

An `UNCERTAIN` row might have been delivered. Retrying risks double-send.

### 13.8 `asdict()` on domain entities

**Wrong:**

```python
from dataclasses import asdict
payload = asdict(step)
```

**Right:**

```python
payload = {
    "id": step.id,
    "type": step.type.value,
    "inputs": step.inputs,
    # ... explicitly listed
}
```

`asdict()` leaks private fields and breaks when new fields are added.
Hand-write the mapping so reviewers see exactly what crosses the boundary.

### 13.9 Bypassing the Policy Broker

**Wrong:**

```python
async def execute_action(step, run):
    if step.permission == "send.telegram":
        await channel.send(...)  # ← no broker check
```

**Right:**

```python
async def execute_action(step, run):
    decision = await broker.authorize_action(
        ActionRequest(...), now_iso=now_iso
    )
    if not decision.is_allow:
        raise ValidationError(...)
    await channel.send(...)
```

Every action, no exceptions. The broker is the only gate.

### 13.10 Implicit dependencies

**Wrong:**

```python
def pause_automation(automation_id):
    from omweb.config import STORAGE_ROOT  # ← hidden global
    repo = SqlAutomationRepository(STORAGE_ROOT)  # ← implicit
```

**Right:**

```python
def pause_automation(*, session, automation_id, now_iso):
    # Everything is a parameter. No hidden globals.
```

Implicit dependencies cannot be replaced in tests. Every dependency is
a parameter.

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Engineers implementing or extending the platform
- **Enforcement**: Any PR that introduces a pattern from section 13 is
  rejected in review.
- **Review cadence**: Update when the layering rules change, when a new
  state machine is added, or when a new pattern is introduced.
