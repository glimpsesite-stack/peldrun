docs/automation/03-domain-model.md

# PELDRUN Automation — Domain Model

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md` and `02-architecture.md` first.

---

## Table of Contents

1. [Domain Model Overview](#1-domain-model-overview)
2. [Bounded Contexts](#2-bounded-contexts)
3. [Shared Value Objects](#3-shared-value-objects)
4. [Automation Context](#4-automation-context)
5. [Workflow Context](#5-workflow-context)
6. [Execution Context](#6-execution-context)
7. [Trigger Context](#7-trigger-context)
8. [Policy Context](#8-policy-context)
9. [Support Context](#9-support-context)
10. [Cross-Context Relationships](#10-cross-context-relationships)
11. [Entity Lifecycles](#11-entity-lifecycles)
12. [Invariants Reference](#12-invariants-reference)
13. [Factories and Constructors](#13-factories-and-constructors)
14. [Domain Event Reference](#14-domain-event-reference)

---

## 1. Domain Model Overview

The automation domain is decomposed into six bounded contexts. Each
context is a self-contained set of entities, value objects, and rules.

```
┌──────────────────┐         ┌──────────────────┐
│   Automation     │◄────────│    Workflow      │
│   Context        │ owns    │    Context       │
└────────┬─────────┘         └──────────────────┘
         │
         │ owns
         ▼
┌──────────────────┐         ┌──────────────────┐
│   Execution      │◄────────│    Trigger       │
│   Context        │ starts  │    Context       │
└────────┬─────────┘         └──────────────────┘
         │
         │ gated by
         ▼
┌──────────────────┐         ┌──────────────────┐
│   Policy         │         │    Support       │
│   Context        │         │    Context       │
└──────────────────┘         └──────────────────┘
```

| Context | Responsibility | Root aggregate |
|---|---|---|
| **Automation** | Define what to run and how | `Automation` |
| **Workflow** | Define the step-by-step plan | `WorkflowDefinition` (owns `WorkflowVersion`s) |
| **Execution** | Track a single attempt | `Run` (owns `StepRun`s) |
| **Trigger** | Define how runs start | (no aggregate — value objects only) |
| **Policy** | Decide if an action is allowed | `Decision` (value object) |
| **Support** | Manage customer cases | `Case` (owns `CaseMessage`s, links to `Contact`) |

**Bounded context rules:**

1. An entity in one context may hold a **reference** (by ID) to an entity
   in another context. It must never hold a full entity from another
   context.
2. Contexts communicate via **application use cases**, not direct method
   calls between aggregates.
3. A transaction may span aggregates within one context. It must never
   span contexts without an explicit coordinator (a use case that opens
   multiple sessions).

---

## 2. Bounded Contexts

### 2.1 Automation Context

**Package:** `domain/automation/`
**Aggregate root:** `Automation`

The automation context owns the definition of an automation. It answers:
"what is this automation?" and "is it enabled?"

**Entities:**

- `Automation` — the aggregate root
- `AutomationVersion` — an immutable snapshot of an automation at a
  specific revision

**Value objects:**

- `AutomationScope` — global vs. project
- `ModelSelection` — provider + model + optional connection
- `AutomationStatus` — enabled, paused, disabled (enum)

**Related concepts outside the domain:**

- `AutomationRepository` (port) — persistence contract
- `SqlAutomationRepository` (adapter) — SQLite implementation
- `application/automations/*` — use cases that operate on the aggregate

### 2.2 Workflow Context

**Package:** `domain/workflow/`
**Aggregate root:** `WorkflowDefinition`

The workflow context owns the step-by-step execution plan. It answers:
"what happens during a run?"

**Entities:**

- `WorkflowDefinition` — logical container, one per automation
- `WorkflowVersion` — immutable snapshot of the steps at a version
- `WorkflowStep` — one step in a version

**Value objects:**

- `StepType` — the step discriminator (enum)
- `RetryPolicy` — retry configuration for a step
- Graph analysis structures (`Cycle`, `GraphAnalysis`) — pure value objects

**Related concepts outside the domain:**

- `WorkflowRepository` (port) — persistence contract
- `WorkflowLoader` (port) — the executor's view of the repo
- `application/workflows/*` — compile, execute, dispatch

### 2.3 Execution Context

**Package:** `domain/execution/`
**Aggregate root:** `Run`

The execution context owns one attempt at running a workflow. It answers:
"did it succeed?" and "what happened at each step?"

**Entities:**

- `Run` — the aggregate root, one row per execution
- `StepRun` — one row per step attempt (a step can retry)

**Value objects:**

- `RunStatus` — pending, running, waiting_approval, waiting_delay,
  succeeded, failed, cancelled (enum)
- `StepRunStatus` — pending, running, waiting, succeeded, failed, skipped
  (enum)
- `RetryPolicy` — how a failed step is retried

**State machines:**

- `ALLOWED_RUN_TRANSITIONS`
- `ALLOWED_STEP_TRANSITIONS`

**Related concepts outside the domain:**

- `RunRepository`, `StepRunRepository` (ports)
- `DurableQueue` (port) — the run's queue membership
- `application/runs/*` — create, cancel, resume, recover

### 2.4 Trigger Context

**Package:** `domain/triggers/`
**Aggregate root:** none (triggers are value objects)

The trigger context defines how runs start. Triggers are stored inside
`Automation.triggers` as a tuple of JSON-safe dicts. This context provides
typed parsing and validation on top of those dicts.

**Value objects:**

- `BaseTrigger` — abstract base
- `ManualTrigger` — fires on explicit operator action
- `ScheduleTrigger` — fires on a timer (cron, interval, one_time)
- `EventTrigger` — fires on inbound events
- `ConditionTrigger` — fires on schedule but only if a predicate holds

**Related concepts outside the domain:**

- `parser.py` — converts raw dicts to typed triggers
- `registry.py` — the trigger type → class mapping
- Scheduler adapter (for the actual firing)

### 2.5 Policy Context

**Package:** `domain/policy/`
**Aggregate root:** `Decision` (value object)

The policy context decides whether an action is allowed, denied, or
requires approval. It is deterministic: it consults rules and budgets,
never the model.

**Value objects:**

- `Decision` — the outcome of policy evaluation
- `DecisionOutcome` — allow, deny, require_approval (enum)

**Related concepts outside the domain:**

- `PolicyBroker` (application) — the orchestrator that produces decisions
- `Approval` (in `domain/automation/status.py`) — persisted approval state
- `PolicyRepository` (port) — where rules are stored

### 2.6 Support Context

**Package:** `domain/support/`
**Aggregate root:** `Case`

The support context manages customer cases. It answers: "who is the
customer?" and "what is the state of their issue?"

**Entities:**

- `Case` — the aggregate root
- `CaseMessage` — one message in the case timeline
- `Contact` — the customer identity

**Value objects:**

- `CaseStatus` — open, waiting_customer, waiting_human, waiting_approval,
  resolved, closed (enum)
- `MessageDirection` — inbound, outbound, draft, internal_note, system_event
- `ContactIdentity` — one channel-specific identity (e.g. telegram +12345)

**State machines:**

- `ALLOWED_CASE_TRANSITIONS`

**Related concepts outside the domain:**

- `SqlSupportRepository` (adapter) — no port yet
- `application/support/*` — process_message, draft, reply, escalation

---

## 3. Shared Value Objects

### 3.1 AutomationScope

**Location:** `domain/automation/entity.py`
**Shape:**

```python
@dataclass(frozen=True, slots=True)
class AutomationScope:
    type: ScopeType              # GLOBAL or PROJECT
    project_id: str | None = None
```

**Invariants:**

- `type == PROJECT` → `project_id` must be non-empty
- `type == GLOBAL` → `project_id` must be `None`

**Why a dedicated type:** Prevents the "project_id=''" bug. If a caller
passes an empty string, the value object rejects it in `__post_init__`
before any persistence happens.

### 3.2 ModelSelection

**Location:** `domain/automation/entity.py`
**Shape:**

```python
@dataclass(frozen=True, slots=True)
class ModelSelection:
    provider_id: str
    model_id: str
    connection_id: str | None = None
```

**Invariants:**

- `provider_id` non-empty
- `model_id` non-empty
- `connection_id`, when present, references a real connection

### 3.3 RetryPolicy

**Location:** `domain/execution/retry.py`
**Shape (conceptual):**

```python
@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int             # >= 1
    initial_delay_seconds: int    # >= 0
    max_delay_seconds: int        # >= initial
    backoff_multiplier: float     # >= 1.0
    retryable_error_codes: tuple[str, ...] = ()
```

**Behavior:** The executor consults the policy when a step fails. If the
error code is in `retryable_error_codes` (or the list is empty for "all"),
the step is retried after `delay = min(initial * multiplier^attempt,
max_delay)`.

### 3.4 ContactIdentity

**Location:** `domain/support/contact.py`
**Shape:**

```python
@dataclass(frozen=True, slots=True)
class ContactIdentity:
    kind: str              # "telegram", "email", "whatsapp"
    value: str             # "12345", "user@host", "+201234"
    verified: bool = False
    disabled: bool = False
```

**Invariants:**

- `kind` non-empty
- `value` non-empty
- `(kind, value)` is globally unique across active identities (enforced by
  a partial UNIQUE index in the DB, `WHERE disabled = 0`)

**Notes:**

- A `Contact` may have multiple identities (one per channel). Merging two
  identities into one contact is a deliberate workflow, never automatic.
- A disabled identity does not participate in uniqueness. This allows
  re-onboarding the same Telegram ID after deletion.

### 3.5 ActionKind

**Location:** `shared/security/permissions.py`
**Shape:** `StrEnum` with members like `SEND_TELEGRAM`, `CREATE_TASK`,
`CALL_MODEL`, etc.

**Purpose:** The closed set of authorizable actions. Every action that
needs the Policy Broker's blessing must correspond to an `ActionKind`.

**Rule:** Adding a new action kind requires a coordinated change: the
enum, the policy schema, the UI, and the documentation.

### 3.6 SourceType

**Location:** `application/context/provenance.py`
**Values:** `PROJECT_MEMORY`, `PROJECT_KNOWLEDGE`, `NOTEBOOK`,
`INSTRUCTIONS`, `PROJECT_TASKS`, `ATTACHMENT`, `EXTERNAL_URL`.

**Purpose:** Classify the source of context passed to the model. Every
piece of context is tagged with its `SourceType`, its `source_id`, its
`chunk_id` (if applicable), and a `content_hash`.

---

## 4. Automation Context

### 4.1 The Automation Entity

**Location:** `domain/automation/entity.py`

```python
@dataclass(frozen=True, slots=True)
class Automation:
    id: str
    name: str
    scope: AutomationScope
    status: AutomationStatus
    workflow_version: int
    model: ModelSelection
    triggers: tuple[dict[str, Any], ...] = ()
    description: str | None = None
    context_config: dict[str, Any] = {}
    policies: dict[str, Any] = {}
    budgets: dict[str, Any] = {}
    concurrency: dict[str, Any] = {}
    failure_policy: dict[str, Any] = {}
    retention_policy: dict[str, Any] = {}
    revision: int = 1
    created_at: str = ""
    updated_at: str = ""
    deleted_at: str | None = None
```

**Field reference:**

| Field | Type | Purpose |
|---|---|---|
| `id` | `str` | UUIDv7, stable identity |
| `name` | `str` | Display name, non-empty |
| `scope` | `AutomationScope` | Global or project |
| `status` | `AutomationStatus` | Lifecycle state |
| `workflow_version` | `int` | Active workflow version (>= 1) |
| `model` | `ModelSelection` | Default model for AI steps |
| `triggers` | `tuple[dict]` | Serialized triggers (see §7) |
| `description` | `str \| None` | Free-form text |
| `context_config` | `dict` | Which context sources to include |
| `policies` | `dict` | Allowed actions |
| `budgets` | `dict` | Token/cost limits |
| `concurrency` | `dict` | Overlap policy |
| `failure_policy` | `dict` | Retry/fail behavior |
| `retention_policy` | `dict` | How long to keep runs |
| `revision` | `int` | Optimistic concurrency counter |
| `created_at` | `str` | ISO 8601 UTC |
| `updated_at` | `str` | ISO 8601 UTC |
| `deleted_at` | `str \| None` | Soft delete marker |

**Derived properties:**

- `is_deleted` → `deleted_at is not None`
- `project_id` → `scope.project_id`
- `is_global` → `scope.type == ScopeType.GLOBAL`

### 4.2 State Transitions

```
              pause                  pause
ENABLED ─────────────► PAUSED  ──────────────►  DISABLED
   ▲                     │                        │
   │      resume         │                        │
   └─────────────────────┘                        │
                                                   │
              enable                               │
   ◄───────────────────────────────────────────────┘
```

Full transition table:

| From | To | Method | Meaning |
|---|---|---|---|
| ENABLED | PAUSED | `with_status(PAUSED)` | Operator pauses |
| ENABLED | DISABLED | `with_status(DISABLED)` | Operator disables |
| PAUSED | ENABLED | `with_status(ENABLED)` | Operator resumes |
| PAUSED | DISABLED | `with_status(DISABLED)` | Operator disables |
| DISABLED | ENABLED | `with_status(ENABLED)` | Operator re-enables |

**Illegal transitions** raise `ValidationError`:
- ENABLED → ENABLED (already there)
- PAUSED → PAUSED
- DISABLED → PAUSED (must re-enable first)
- DISABLED → DISABLED

### 4.3 Operations

**Loading + editing:**

```python
automation = await repo.get(id)               # load
new = automation.with_status(PAUSED, now_iso) # new instance, revision+1
await repo.update(new, expected_revision=automation.revision)
```

**Soft delete:**

```python
deleted = automation.with_soft_delete(now_iso)
await repo.update(deleted, expected_revision=automation.revision)
```

### 4.4 AutomationVersion

**Location:** `domain/automation/version.py`

```python
@dataclass(frozen=True, slots=True)
class AutomationVersion:
    id: str
    automation_id: str
    version: int
    snapshot: dict[str, Any]
    created_by: str
    created_at: str
```

**Purpose:** An immutable snapshot of the entire automation definition at
each edit. Every edit produces a new `AutomationVersion`. Historical runs
can reference the exact version they used.

**When to create a version:** On every `PATCH`. The `update_automation`
use case is responsible for calling `repo.add_version(snapshot)` after
persisting the new `Automation` row.

**Why version:** If an automation is edited today, a run started yesterday
must reference yesterday's definition. Without versions, "what did this
run actually execute?" becomes unanswerable.

---

## 5. Workflow Context

### 5.1 WorkflowDefinition

**Location:** `domain/workflow/definition.py`

```python
@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    id: str
    automation_id: str
    name: str
    current_version: int
    created_at: str
    updated_at: str
```

**Constraint:** UNIQUE on `automation_id` — each automation owns exactly
one workflow definition. A future "workflow template library" would need
to relax this.

**Invariants:**

- `id` non-empty
- `automation_id` non-empty
- `name` non-empty
- `current_version >= 1`

### 5.2 WorkflowVersion

**Location:** `domain/workflow/definition.py`

```python
@dataclass(frozen=True, slots=True)
class WorkflowVersion:
    id: str
    definition_id: str
    version: int
    steps: tuple[WorkflowStep, ...]
    created_by: str
    created_at: str
    metadata: dict[str, Any] = {}
```

**Purpose:** An immutable snapshot of the steps at a specific version.

**Constraint:** UNIQUE on `(definition_id, version)`.

**Invariants:**

- `steps` is a non-empty tuple
- Every step in `steps` has a unique `id`

**Helpers:**

- `step_by_id(step_id)` → returns the step or `None`
- `step_ids` → frozenset of all step IDs

### 5.3 WorkflowStep

**Location:** `domain/workflow/step.py`

```python
@dataclass(frozen=True, slots=True)
class WorkflowStep:
    id: str
    type: StepType
    inputs: dict[str, Any] = {}
    settings: dict[str, Any] = {}
    output_schema: dict[str, Any] | None = None
    next_on_success: str | None = None
    next_on_failure: str | None = None
    branches: dict[str, str] = {}
    retry: RetryPolicy | None = None
    timeout_seconds: int = 60
    permission: str | None = None
```

**Field reference:**

| Field | Purpose |
|---|---|
| `id` | Logical ID (e.g. `"classify"`), unique within a version |
| `type` | Discriminator (see StepType below) |
| `inputs` | Static inputs (often overridden by previous step outputs) |
| `settings` | Step-type-specific settings |
| `output_schema` | JSON schema for structured output (AI steps) |
| `next_on_success` | Step ID to transition to on success |
| `next_on_failure` | Step ID to transition to on failure |
| `branches` | Condition → step ID mapping (CONDITION steps) |
| `retry` | Retry policy (None = no retry) |
| `timeout_seconds` | Per-step timeout |
| `permission` | Required `ActionKind` (ACTION steps) |

### 5.4 StepType

**Location:** `domain/workflow/step.py`

| Value | Purpose | Requires |
|---|---|---|
| `trigger` | Entry point | Exactly one per workflow |
| `ai_task` | Call a model | `output_schema` (recommended) |
| `action` | Execute external action | `permission` |
| `condition` | Branch on predicate | `branches` |
| `transform` | Reshape data | `settings.transform` |
| `delay` | Wait N seconds | `settings.seconds` |
| `approval` | Pause for human approval | — |
| `parallel` | Run branches concurrently | `branches` |
| `merge` | Combine parallel branches | — |
| `loop` | Iterate collection | `settings.max_iterations` |
| `end` | Terminal step | — |

### 5.5 Workflow Structural Rules

The `graph.analyze()` function enforces these rules at compile time:

1. **Exactly one TRIGGER step.** Zero or more than one raises
   `ValidationError`.
2. **No duplicate step IDs.** Duplicates raise immediately.
3. **Every step is reachable from the trigger.** Unreachable steps fail
   validation.
4. **Every step has a path to at least one END step.** Steps that cannot
   reach END fail validation.
5. **No cycles.** Cycles fail validation.

**Non-structural rules (in `validator.py`):**

6. Every `next_on_success` / `next_on_failure` references a real step ID.
7. Every branch target references a real step ID.
8. Every ACTION step declares a `permission`.
9. Every AI_TASK step has an `output_schema` (recommended but not required).
10. Loop steps have a positive `max_iterations`.

### 5.6 Graph Analysis

**Location:** `domain/workflow/graph.py`

```python
@dataclass(frozen=True, slots=True)
class GraphAnalysis:
    adj: dict[str, set[str]]         # adjacency map
    entry_id: str                     # the trigger step's ID
    reachable: set[str]               # steps reachable from trigger
    unreachable: set[str]             # steps NOT reachable
    cycles: tuple[Cycle, ...]         # detected cycles
    no_path_to_end: set[str]          # steps that cannot reach END
```

**Complexity:** All analyses run in O(N + E) where N = number of steps,
E = number of edges.

**Output usage:** `structural_findings(analysis)` converts the analysis
into UI-friendly findings (code, severity, path, message). These are
returned by `POST /workflows/.../validate` and `POST /automations/.../dry-run`.

---

## 6. Execution Context

### 6.1 The Run Entity

**Location:** `domain/execution/run.py`

```python
@dataclass(frozen=True, slots=True)
class Run:
    id: str
    automation_id: str
    project_id: str | None
    workflow_version: int
    status: RunStatus
    trigger_kind: str              # "manual", "schedule", "event", "condition"
    idempotency_key: str
    input_payload: dict[str, Any] = {}
    trigger_event_id: str | None = None
    scheduled_for: str | None = None
    output_payload: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    created_at: str = ""
    updated_at: str = ""
```

**Field reference:**

| Field | Purpose |
|---|---|
| `id` | UUIDv7 |
| `automation_id` | FK to the automation |
| `project_id` | Denormalized from the automation's scope at creation |
| `workflow_version` | Pinned to the automation's `workflow_version` at creation |
| `status` | Lifecycle state |
| `trigger_kind` | How it started |
| `idempotency_key` | UNIQUE — deduplication key |
| `input_payload` | The data the run was triggered with |
| `trigger_event_id` | FK to `inbox_events.id` for event-triggered runs |
| `scheduled_for` | The original fire slot for scheduled runs |
| `output_payload` | The run's final result |
| `error` | Error details when failed or paused |
| `created_at`, `updated_at` | ISO 8601 UTC |

**Derived properties:**

- `is_terminal` → status is SUCCEEDED, FAILED, or CANCELLED

### 6.2 RunStateMachine

**Location:** `domain/execution/state.py`

```
PENDING ──start──> RUNNING ──complete──> SUCCEEDED (terminal)
   │                  │
   ├──cancel──>       ├──pause_for_approval──> WAITING_APPROVAL
   │   CANCELLED      │                           │
   │   (terminal)     │                           ├──approve──> RUNNING
   │                  │                           │
   │                  ├──pause_for_delay──>  WAITING_DELAY
   │                  │                           │
   │                  │                           ├──delay_elapsed──> RUNNING
   │                  │
   │                  ├──fail──> FAILED (terminal)
   │                  │
   │                  └──cancel──> CANCELLED (terminal)
   │
   └──fail──> FAILED (terminal)
```

Full transition table:

| From | Allowed to |
|---|---|
| PENDING | RUNNING, FAILED, CANCELLED |
| RUNNING | WAITING_APPROVAL, WAITING_DELAY, SUCCEEDED, FAILED, CANCELLED |
| WAITING_APPROVAL | RUNNING, FAILED, CANCELLED |
| WAITING_DELAY | RUNNING, FAILED, CANCELLED |
| SUCCEEDED | (terminal) |
| FAILED | (terminal) |
| CANCELLED | (terminal) |

**Transition helper:**

```python
run = run.with_status(RunStatus.RUNNING, now_iso=now_iso)
# raises ValidationError if transition is illegal
```

### 6.3 The StepRun Entity

**Location:** `domain/execution/step_run.py`

```python
@dataclass(frozen=True, slots=True)
class StepRun:
    id: str
    run_id: str
    step_id: str
    attempt: int                   # 1-indexed
    status: StepRunStatus
    idempotency_key: str
    input_payload: dict[str, Any] = {}
    output_payload: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    token_usage: dict[str, Any] | None = None
    created_at: str = ""
    updated_at: str = ""
    started_at: str | None = None
    completed_at: str | None = None
```

**Key insight:** A step may be attempted multiple times (retries). Each
attempt is a separate `StepRun` row with a monotonically increasing
`attempt` number. The executor's idempotency check skips steps where a
**succeeded** `StepRun` already exists.

### 6.4 StepRunStateMachine

| From | Allowed to |
|---|---|
| PENDING | RUNNING, FAILED, SKIPPED |
| RUNNING | SUCCEEDED, FAILED, WAITING, SKIPPED |
| WAITING | RUNNING, FAILED, SKIPPED |
| FAILED | RUNNING (retry path) |
| SUCCEEDED | (terminal) |
| SKIPPED | (terminal) |

### 6.5 Durable Execution Semantics

The executor's contract is:

> Given a run_id, execute every step in order. On crash, resume from the
> last step that succeeded. Never execute a SUCCEEDED step twice.

**The algorithm:**

```python
async def execute(self, run_id, *, now_iso):
    run = await self.run_repo.get(run_id)
    if run.is_terminal:
        return run  # idempotent

    if run.status is PENDING:
        run = await self._transition(run, RUNNING)

    workflow = await self.workflow_loader.load(run.automation_id, run.workflow_version)

    for step in workflow.steps:
        existing = await self.step_run_repo.list_for_run_and_step(run.id, step.id)
        if any(sr.status is SUCCEEDED for sr in existing):
            continue  # idempotent

        attempt = await self.step_run_repo.next_attempt_number(run.id, step.id)
        step_run = new_step_run(run_id=run.id, step_id=step.id, attempt=attempt, ...)
        await self.step_run_repo.add(step_run)
        step_run = await self._transition_step(step_run, RUNNING)

        try:
            output = await self.dispatcher.execute(step, step_run, now_iso=now_iso)
            await self._transition_step(step_run, SUCCEEDED, output=output)
        except RunPausedForApproval as pause:
            return await self._pause_run(run, pause)
        except Exception as exc:
            return await self._fail_run(run, code="step_execution_failed", message=str(exc))

    return await self._transition(run, SUCCEEDED)
```

**Consequences:**

- A crash between "step N succeeded" and "step N+1 started" → resume picks up at N+1.
- A crash during "step N executing" → step N will be retried (attempt 2).
- A crash between "run transitioned to RUNNING" and "step 1 started" → step 1 runs on resume.

### 6.6 Retry Semantics

When a step fails:

1. The current `StepRun` transitions to FAILED.
2. The executor checks the step's retry policy.
3. If `attempt < max_attempts` **and** the error is retryable:
   - A new `StepRun` is created with `attempt + 1`.
   - The executor retries the step.
4. Otherwise, the run fails.

**Retryable vs. non-retryable** depends on the `RetryPolicy.retryable_error_codes`.
An empty list means "all errors are retryable" (aggressive). A populated
list restricts retries to specific error codes.

---

## 7. Trigger Context

### 7.1 The Trigger Base

**Location:** `domain/triggers/base.py`

```python
@dataclass(frozen=True, slots=True)
class BaseTrigger:
    type: ClassVar[str] = ""
    extra: dict[str, Any] = {}
```

**Key insight:** Triggers are **not** stored as Python objects. They are
stored as JSON-safe dicts inside `Automation.triggers`. The typed classes
are an overlay for validation and clarity.

**Round-trip invariant:**

```python
parse_trigger(x).to_dict() == x  # for every valid x
```

Any change that loses a key is a bug. `extra` preserves forward-compatible
fields a future version might add.

### 7.2 ManualTrigger

**Location:** `domain/triggers/manual.py`

```python
{"type": "manual"}
```

No configuration. Fires only on explicit operator action.

**Why it exists as a type:** So validation can distinguish "this automation
has no triggers" (a warning) from "this automation has a manual trigger"
(fine for on-demand use).

### 7.3 ScheduleTrigger

**Location:** `domain/triggers/schedule.py`

```python
{
    "type": "schedule",
    "kind": "cron" | "interval" | "one_time",
    # cron:
    "expression": "0 9 * * *",
    "timezone": "Africa/Cairo",
    # interval:
    "interval_seconds": 3600,
    # one_time:
    "one_shot_at": "2026-06-01T10:00:00Z",
    # common:
    "misfire_policy": "skip" | "run_once" | "catch_up",
    "max_catch_up": 10,
}
```

**Validation:**

- `kind` must be one of the three.
- `cron` kind: `expression` must be non-empty.
- `interval` kind: `interval_seconds > 0`.
- `one_time` kind: `one_shot_at` must be non-empty.
- `misfire_policy` must be one of the three.
- `max_catch_up >= 1`.

**Note:** Cron syntax validity is NOT checked here. That happens at
schedule-creation time via `SqliteScheduler.compute_next_fire`, which
raises on malformed expressions. This keeps trigger parsing fast (called on
every automation save) while catching bad cron at the point of persistence.

### 7.4 EventTrigger

**Location:** `domain/triggers/event.py`

```python
{
    "type": "event",
    "event_type": "telegram.message.received",
    "connection_id": "conn-42",  # optional
}
```

**Validation:**

- `event_type` must be a dotted, namespaced string (contains at least one
  `.`).
- `event_type` must be non-empty and <= 200 characters.
- `connection_id`, when present, must be non-empty.

**Matching:** The platform matches inbound events to triggers by exact
string equality on `event_type`. Wildcards are not supported.

### 7.5 ConditionTrigger

**Location:** `domain/triggers/condition.py`

```python
{
    "type": "condition",
    "expression": "0 * * * *",         # poll schedule
    "condition": "payload.price > 100",
    "timezone": "UTC",
}
```

**Validation:**

- `expression` non-empty (poll cadence).
- `condition` non-empty and <= 4000 characters.
- `timezone` non-empty.

**Semantics:** The condition is evaluated at each poll. If it returns
`False`, no run is created. If it returns `True`, a run is created with the
poll's context as input.

**Note:** The condition evaluator is not yet implemented. Today this
trigger serves as a validated carrier for the (expression, condition) pair,
so a UI can build it and a future runtime can consume it.

### 7.6 Parsing

**Location:** `domain/triggers/parser.py`

```python
def parse_trigger(raw: dict[str, Any]) -> BaseTrigger: ...
def parse_triggers(raw_triggers: list[dict] | tuple[dict, ...]) -> tuple[BaseTrigger, ...]: ...
```

**Behavior:**

- Looks up the `type` field in `TRIGGER_CLASSES`.
- Extracts known fields into kwargs.
- Extracts unknown fields into `extra`.
- Calls the class constructor, which validates invariants.
- Raises `ValidationError` on unknown type, missing type, or invalid
  fields.

**Registry:** `domain/triggers/registry.py:TRIGGER_CLASSES` maps
`"manual"` → `ManualTrigger`, `"schedule"` → `ScheduleTrigger`,
`"event"` → `EventTrigger`, `"condition"` → `ConditionTrigger`. Adding a
new trigger kind requires only a new class and a registry entry.

---

## 8. Policy Context

### 8.1 The Decision Value Object

**Location:** `domain/policy/decisions.py`

```python
@dataclass(frozen=True, slots=True)
class Decision:
    outcome: DecisionOutcome
    reason: str                         # machine-readable code
    approval_kind: str | None = None    # only for REQUIRE_APPROVAL
    matched_rule_id: str | None = None
    metadata: dict[str, Any] = {}
```

**DecisionOutcome** (enum): `ALLOW`, `DENY`, `REQUIRE_APPROVAL`.

**Invariants:**

- `reason` non-empty.
- `outcome == REQUIRE_APPROVAL` → `approval_kind` must be non-None.
- `outcome != REQUIRE_APPROVAL` → `approval_kind` must be None.

**Convenience predicates:**

- `is_allow` → outcome is ALLOW
- `is_deny` → outcome is DENY
- `is_approval_required` → outcome is REQUIRE_APPROVAL

**Factories:**

- `allow(reason="allowed", matched_rule_id=None)`
- `deny(reason, matched_rule_id=None, metadata=None)`
- `require_approval(reason, approval_kind, matched_rule_id=None, metadata=None)`

### 8.2 Decision Reason Codes

The `reason` field is a machine-readable code. These are the current ones:

| Code | Meaning |
|---|---|
| `approval_granted` | Existing approval matched; short-circuit allow |
| `automation_not_found` | The automation row is missing |
| `budget_exceeded` | The run has exceeded its token budget |
| `no_policy_default` | No policy matched; default allow |
| `policy_matched_allow` | A policy rule explicitly allowed |
| `policy_matched_deny` | A policy rule explicitly denied |
| `policy_matched_require_approval` | A policy rule required approval |
| `unknown_policy_decision` | A rule's decision was unrecognized; fail closed |

### 8.3 The Policy Broker

**Location:** `application/actions/broker.py`

The broker is not part of the domain (it orchestrates I/O), but it is the
only consumer of `Decision`. Its job:

1. Check for existing approvals (idempotent short-circuit).
2. Check automation existence.
3. Check budget.
4. Evaluate policies in order.
5. Return `allow` / `deny` / `require_approval`.

Every decision is persisted in `policy_decisions` with a stable
`decision_id`. This is what makes the audit trail complete.

### 8.4 Approval Entity

**Location:** `domain/automation/status.py` (enum only)

The `Approval` DTO is defined in `ports/approval.py`. Its lifecycle:

```
PENDING ──approve──> APPROVED (terminal)
        ├──reject──> REJECTED (terminal)
        └──expire──> EXPIRED (terminal)
```

Approvals are stored in the `approvals` table. The broker's
`find_approved` method queries for an APPROVED row matching
`(run_id, action_type, action_ref)`. If found, the action is allowed
without re-evaluation.

---

## 9. Support Context

### 9.1 The Case Entity

**Location:** `domain/support/case.py`

```python
@dataclass(frozen=True, slots=True)
class Case:
    id: str
    project_id: str | None
    contact_id: str
    connection_id: str
    external_thread_key: str
    status: CaseStatus
    priority: str = "medium"
    subject: str | None = None
    category: str | None = None
    assigned_to: str | None = None
    resolved_at: str | None = None
    closed_at: str | None = None
    metadata: dict[str, Any] = {}
    created_at: str = ""
    updated_at: str = ""
```

**Field reference:**

| Field | Purpose |
|---|---|
| `id` | UUIDv7 |
| `project_id` | Project scope, or None for global |
| `contact_id` | FK to `contacts.id` |
| `connection_id` | FK to `connections.id` (which channel delivered this) |
| `external_thread_key` | Channel-specific thread ID (Telegram chat_id, email root) |
| `status` | Lifecycle state |
| `priority` | `low`, `medium`, `high`, `urgent` |
| `subject` | Optional subject line |
| `category` | Optional classification |
| `assigned_to` | Optional human assignee |
| `resolved_at`, `closed_at` | Timestamps when terminal states entered |
| `metadata` | Free-form JSON |

**Constraint:** `(project_id, external_thread_key)` may repeat across time
(a customer can open a new case on the same thread after the previous one
closed), but only one *open* case per thread at a time.

### 9.2 CaseStatus and Transitions

**Location:** `domain/support/lifecycle.py`

```
       ┌──────────────────────────────┐
       ▼                              │
     OPEN ◄────────────┐               │
       │               │               │
       ├──► WAITING_CUSTOMER ──────────┤
       │               │               │
       ├──► WAITING_HUMAN ─────────────┤
       │               │               │
       ├──► WAITING_APPROVAL ──────────┤
       │               │               │
       ├──► RESOLVED ──┴──► CLOSED
       │
       └──► CLOSED
```

Full transition table:

| From | Allowed to |
|---|---|
| OPEN | WAITING_CUSTOMER, WAITING_HUMAN, WAITING_APPROVAL, RESOLVED, CLOSED |
| WAITING_CUSTOMER | OPEN, WAITING_HUMAN, WAITING_APPROVAL, RESOLVED, CLOSED |
| WAITING_HUMAN | OPEN, WAITING_CUSTOMER, WAITING_APPROVAL, RESOLVED, CLOSED |
| WAITING_APPROVAL | OPEN, WAITING_CUSTOMER, WAITING_HUMAN, RESOLVED, CLOSED |
| RESOLVED | CLOSED |
| CLOSED | (terminal) |

**Helper functions:**

- `can_transition(current, target) -> bool` — boolean check without raising
- `assert_case_transition(current, target)` — raises on illegal
- `is_case_terminal(status)` — True for CLOSED only

**Note:** RESOLVED is not terminal. A resolved case may be closed later.
Only CLOSED is terminal.

### 9.3 The Contact Entity

**Location:** `domain/support/contact.py`

```python
@dataclass(frozen=True, slots=True)
class Contact:
    id: str
    project_id: str | None
    created_at: str
    updated_at: str
    display_name: str | None = None
    identities: tuple[ContactIdentity, ...] = ()
    merged_into: str | None = None
    consent_state: str | None = None
    metadata: dict[str, Any] = {}
```

**Field reference:**

| Field | Purpose |
|---|---|
| `id` | UUIDv7 |
| `project_id` | Project scope |
| `display_name` | Human-readable name (from first message) |
| `identities` | Tuple of channel-specific identities |
| `merged_into` | If non-None, this contact has been merged into another |
| `consent_state` | Optional consent marker |
| `metadata` | Free-form JSON |

**Invariants:**

- Every `(kind, value)` pair within `identities` is unique.
- `merged_into != id` (no self-merge).

**Derived:**

- `is_merged` → `merged_into is not None`
- `find_identity(kind, value)` → the matching identity or None

**Operations:**

- `with_identity(identity, now_iso)` → new Contact with the added identity
- `with_merge(target_id, now_iso)` → new Contact with merged_into set

### 9.4 The CaseMessage Entity

**Location:** `domain/support/message.py`

```python
@dataclass(frozen=True, slots=True)
class CaseMessage:
    id: str
    case_id: str
    direction: MessageDirection
    channel: str
    sender: str
    content_text: str
    created_at: str
    updated_at: str
    external_message_id: str | None = None
    thread_id: str | None = None
    content_html: str | None = None
    attachments: tuple[dict[str, Any], ...] = ()
    delivery_status: str | None = None
    related_run_id: str | None = None
    context_references: tuple[dict[str, Any], ...] = ()
```

**MessageDirection** (enum):

| Value | Meaning |
|---|---|
| `inbound` | Customer → platform |
| `outbound` | Platform → customer |
| `draft` | AI-generated, awaiting review |
| `internal_note` | Operator-only note |
| `system_event` | Status change, escalation, etc. |

**Invariants:**

- Non-draft messages require non-empty `content_text`.
- INBOUND and OUTBOUND require `external_message_id` (for deduplication).
- DRAFT may be empty (still being generated).

**Transitions:**

- `promote_draft_to_outbound(external_message_id, now_iso, delivery_status)`
  — only valid for DRAFT messages
- `with_delivery_status(status, now_iso)` — for tracking outbound delivery

### 9.5 Factories

The support domain exposes three factory functions:

**`new_inbound_message`:**
```python
new_inbound_message(
    case_id=...,
    channel=...,
    sender=...,
    content_text=...,
    external_message_id=...,
    now_iso=...,
    thread_id=None,
    attachments=(),
)
```

**`new_draft_message`:**
```python
new_draft_message(
    case_id=...,
    channel=...,
    sender=...,
    content_text=...,
    now_iso=...,
    related_run_id=None,
    context_references=(),
)
```

**`new_outbound_message`:**
```python
new_outbound_message(
    case_id=...,
    channel=...,
    sender=...,
    content_text=...,
    now_iso=...,
    external_message_id=None,
    delivery_status=None,
    thread_id=None,
    related_run_id=None,
    context_references=(),
)
```

**`new_case`:**
```python
new_case(
    project_id=...,
    contact_id=...,
    connection_id=...,
    external_thread_key=...,
    now_iso=...,
    subject=None,
    priority="medium",
)
```

**`new_contact`:**
```python
new_contact(
    project_id=...,
    now_iso=...,
    display_name=None,
    identities=(),
    consent_state=None,
)
```

---

## 10. Cross-Context Relationships

### 10.1 Reference Map

```
        ┌─────────────────────────────────────┐
        │          Automation                 │
        │  (aggregate root)                   │
        └──────────┬──────────────────────────┘
                   │ 1:N
                   │
     ┌─────────────┼─────────────┬────────────────┐
     │             │             │                │
     ▼             ▼             ▼                ▼
┌────────┐  ┌──────────┐  ┌─────────┐   ┌──────────────┐
│Workflow│  │  Run     │  │Schedule │   │Subscription  │
│Definition│ │(1:N)    │  │(0..N)   │   │(0..N)        │
└───┬────┘  └────┬─────┘  └─────────┘   └──────────────┘
    │ 1:N        │ 1:N
    ▼            ▼
┌─────────┐  ┌───────────┐
│Workflow │  │ StepRun   │
│Version  │  │(1:N per   │
│         │  │ run)      │
└────┬────┘  └───────────┘
     │ 1:N
     ▼
┌─────────┐
│Step     │
└─────────┘

        ┌─────────────────────────────────────┐
        │          Contact                    │
        │  (aggregate root)                   │
        └──────────┬──────────────────────────┘
                   │ 1:N
                   ▼
        ┌─────────────────────────────────────┐
        │          Case                       │
        │  (aggregate root)                   │
        └──────────┬──────────────────────────┘
                   │ 1:N
                   ▼
        ┌─────────────────────────────────────┐
        │          CaseMessage                │
        └─────────────────────────────────────┘
```

### 10.2 Referencing Rules

- **Workflow → Automation:** `WorkflowDefinition.automation_id` is an FK
  to `automations.id`. Deleting an automation cascades to its definition,
  versions, and steps.
- **Run → Automation:** `Run.automation_id` is an FK. Runs are NOT
  cascade-deleted when an automation is soft-deleted — they are retained
  for audit.
- **Run → WorkflowVersion:** `Run.workflow_version` is an INTEGER, not an
  FK. The pair `(automation_id, workflow_version)` uniquely identifies the
  version. This avoids a FK to a specific row while preserving the lookup.
- **StepRun → Run:** FK with CASCADE. Deleting a run removes its step runs.
- **Case → Contact:** FK. Deleting a contact cascades to its cases
  (documented risk — contacts are rarely deleted).
- **CaseMessage → Case:** FK with CASCADE.
- **Approval → Run:** `approval.run_id` FK with CASCADE.
- **Outbox → Run:** FK with `ON DELETE SET NULL` (outbox rows may survive
  the run).
- **Outbox → Case:** FK with `ON DELETE SET NULL` (case-scoped deliveries).

### 10.3 Cross-Context Lookups

The application layer is the only place cross-context lookups happen. For
example, `dispatch_inbound_event` (application/triggers) reads:

1. An event from `inbox_events` (via `EventIntakePort`).
2. Subscriptions for that event (via `EventIntakePort.find_subscriptions`).
3. The matching automation (via `AutomationRepository`).
4. Creates a run (via `run_repo.add` + `queue.enqueue`).

Four contexts touched, all coordinated by one use case. The domain
entities never call each other.

---

## 11. Entity Lifecycles

### 11.1 Automation Lifecycle

```
                ┌──────────────────────────┐
                │                          │
[created] ──► ENABLED ◄──► PAUSED          │
                │             │            │
                ▼             ▼            │
             DISABLED ◄───────┘            │
                │                          │
                │ (soft delete)            │
                ▼                          │
             [deleted]  ──────────────────┘
                │       (can be re-enabled)
                ▼
              [gone]
```

**Retention:** Soft-deleted automations remain in the DB. A retention
worker (not yet implemented) will eventually hard-delete them and their
associated versions.

### 11.2 Run Lifecycle

```
[created] ──► PENDING
                 │
                 ├──► RUNNING ──► SUCCEEDED  [terminal]
                 │      │
                 │      ├──► WAITING_APPROVAL
                 │      │        │
                 │      │        └──► RUNNING
                 │      │
                 │      ├──► WAITING_DELAY
                 │      │        │
                 │      │        └──► RUNNING
                 │      │
                 │      ├──► FAILED  [terminal]
                 │      │
                 │      └──► CANCELLED  [terminal]
                 │
                 └──► FAILED  [terminal]
```

**Retention:** Runs are retained for `automation.retention_policy` duration
(default: 90 days). A retention worker (future) will hard-delete old runs
and their step runs.

### 11.3 Case Lifecycle

```
[created] ──► OPEN
                 │
                 ├──► WAITING_CUSTOMER ──┐
                 ├──► WAITING_HUMAN ─────┤
                 ├──► WAITING_APPROVAL ──┤
                 │                        │ (any waiting state)
                 │                        └──► OPEN
                 │
                 └──► RESOLVED ──► CLOSED  [terminal]
                        │
                        └──► CLOSED  [terminal]
```

**Retention:** Cases are retained indefinitely by default. A retention
policy can archive closed cases after N days.

### 11.4 Outbox Lifecycle

```
[created] ──► PENDING
                 │
                 ├──► SENDING ──► SENT  [terminal]
                 │      │
                 │      ├──► PENDING (retry)
                 │      │
                 │      ├──► UNCERTAIN  [terminal]
                 │      │
                 │      └──► DEAD  [terminal]
                 │
                 └──► (never transitions without a send attempt)
```

**Retention:** Sent outbox rows are kept for 30 days (default). Dead and
uncertain rows are kept until manually reconciled.

---

## 12. Invariants Reference

The following invariants are enforced by `__post_init__` on their
respective entities. Violating any of them raises `ValidationError`
immediately at construction time.

### 12.1 Automation

- `id` non-empty
- `name` non-empty
- `workflow_version >= 1`
- `revision >= 1`
- `scope` invariant (see §3.1)

### 12.2 AutomationVersion

- `id`, `automation_id`, `created_by`, `created_at` non-empty
- `version >= 1`
- `snapshot` is a dict

### 12.3 WorkflowDefinition

- `id`, `automation_id`, `name` non-empty
- `current_version >= 1`

### 12.4 WorkflowVersion

- `id`, `definition_id`, `created_by`, `created_at` non-empty
- `version >= 1`
- `steps` is a non-empty tuple

### 12.5 WorkflowStep

- `id` non-empty
- `type` is a valid `StepType`
- If `type == ACTION`, `permission` must be non-empty
- `timeout_seconds >= 1`

### 12.6 Run

- `id`, `automation_id`, `idempotency_key` non-empty
- `workflow_version >= 1`
- `trigger_kind` is one of the 4 known kinds
- Status transition must be legal per `ALLOWED_RUN_TRANSITIONS`

### 12.7 StepRun

- `id`, `run_id`, `step_id`, `idempotency_key` non-empty
- `attempt >= 1`
- Status transition must be legal per `ALLOWED_STEP_TRANSITIONS`

### 12.8 Case

- `id`, `contact_id`, `connection_id`, `external_thread_key` non-empty
- `status` is a valid `CaseStatus`
- Status transitions must be legal per `ALLOWED_CASE_TRANSITIONS`

### 12.9 CaseMessage

- `id`, `case_id`, `channel`, `sender` non-empty
- Non-draft messages require non-empty `content_text`
- INBOUND and OUTBOUND require `external_message_id`

### 12.10 Contact

- `id`, `created_at`, `updated_at` non-empty
- `merged_into != id`
- No duplicate `(kind, value)` pairs within `identities`

### 12.11 ContactIdentity

- `kind` non-empty
- `value` non-empty

### 12.12 Decision

- `reason` non-empty
- `outcome == REQUIRE_APPROVAL` iff `approval_kind` is non-None

### 12.13 Triggers

- ManualTrigger: no additional invariants
- ScheduleTrigger: kind-specific required fields, misfire_policy valid, max_catch_up >= 1
- EventTrigger: event_type dotted and non-empty, connection_id (if present) non-empty
- ConditionTrigger: expression and condition non-empty, timezone non-empty

### 12.14 ContextReference (provenance)

- `source_id` and `retrieved_at` non-empty
- `content_hash`, when present, starts with `sha256:`
- `score`, when present, is in `[0, 1]`

---

## 13. Factories and Constructors

Every domain aggregate has a factory function prefixed with `new_` that
generates a fresh instance with a new UUIDv7 and correct defaults.

### 13.1 new_automation

```python
new_automation(
    *,
    name: str,
    scope: AutomationScope,
    workflow_version: int,
    model: ModelSelection,
    triggers: tuple[dict[str, Any], ...] = (),
    description: str | None = None,
    context_config: dict | None = None,
    policies: dict | None = None,
    budgets: dict | None = None,
    concurrency: dict | None = None,
    failure_policy: dict | None = None,
    retention_policy: dict | None = None,
    now_iso: str,
) -> Automation
```

Creates an automation in `ENABLED` status with `revision=1`. All dicts
default to empty `{}` if `None`.

### 13.2 new_workflow_definition + new_workflow_version

```python
new_workflow_definition(
    *,
    automation_id: str,
    name: str,
    now_iso: str,
) -> WorkflowDefinition

new_workflow_version(
    *,
    definition_id: str,
    version: int,
    steps: list[WorkflowStep],
    created_by: str,
    now_iso: str,
    metadata: dict | None = None,
) -> WorkflowVersion
```

### 13.3 new_run

```python
new_run(
    *,
    automation_id: str,
    workflow_version: int,
    trigger_kind: str,
    idempotency_key: str,
    now_iso: str,
    project_id: str | None = None,
    trigger_event_id: str | None = None,
    scheduled_for: str | None = None,
    input_payload: dict | None = None,
) -> Run
```

Creates a run in `PENDING` status.

### 13.4 new_step_run

```python
new_step_run(
    *,
    run_id: str,
    step_id: str,
    attempt: int,
    idempotency_key: str,
    now_iso: str,
    input_payload: dict | None = None,
) -> StepRun
```

Creates a step run in `PENDING` status.

### 13.5 new_case + new_contact + message factories

See §9.5.

---

## 14. Domain Event Reference

The domain does not emit events directly (there is no `EventBus` inside
the domain). Instead, **application use cases** emit structured logs that
act as domain events.

### 14.1 Automation events

| Event name | When | Logged by |
|---|---|---|
| `automation.created` | After a new automation is persisted | `create_automation` |
| `automation.created.subscriptions` | After subscription sync | `create_automation` |
| `automation.updated` | After an edit | `update_automation` |
| `automation.updated.subscriptions` | After subscription sync | `update_automation` |
| `automation.status_changed` | After a lifecycle transition | `pause/resume/enable/disable` |

### 14.2 Run events

| Event name | When |
|---|---|
| `run.cancelled` | After a manual cancellation |
| `execute.run_already_terminal` | When the executor sees a terminal run |
| `execute.run_succeeded` | After all steps succeed |
| `execute.run_failed` | After any step failure |
| `execute.run_paused_for_approval` | When a step requires approval |

### 14.3 Support events

| Event name | When |
|---|---|
| `support.draft_created` | After a draft is persisted |
| `support.reply_queued` | After a reply is enqueued |
| `event_intake.ingested` | After an event is stored |
| `event_intake.duplicate_delivery` | On duplicate event |
| `event_intake.dispatched` | After subscriptions are processed |
| `event_intake.skip_disabled_automation` | When an automation is paused |

### 14.4 Worker events

| Event name | When |
|---|---|
| `inbox_worker.started/stopped` | Worker lifecycle |
| `scheduler_worker.started/stopped/pass` | Worker lifecycle + pass summary |
| `run_worker.started/stopped/execution_error` | Worker lifecycle + errors |
| `outbox_worker.started/stopped/reclaimed` | Worker lifecycle + lease reclaim |
| `recovery_worker.started/stopped` | Worker lifecycle |
| `knowledge_worker.started/stopped/pass_completed` | Worker lifecycle |
| `worker_supervisor.started/stopped/worker_crashed` | Supervisor lifecycle |

**Every log carries:** `event`, `level`, `timestamp`, `logger`, `extra`.

**Correlation:** Every log emitted during a run carries `run_id`. Every
log emitted during a case-related action carries `case_id`. This makes
`grep`-based tracing possible without an external tracing system.

**Future:** When OpenTelemetry integration lands, these logs will be
supplemented by spans. The log events will remain the primary human-readable
audit trail.

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Engineers reading, editing, or debugging domain logic
- **Enforcement**: Any entity that changes an invariant must update this
  document in the same PR.
- **Review cadence**: Update whenever:
  - A new entity is added to a bounded context
  - A state machine gains a state or transition
  - A cross-context reference is added
  - A factory's signature changes
