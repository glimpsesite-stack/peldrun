# إجابات على الأسئلة (أ) و (ب) — التوصية المعمارية

## (أ) Connector Runtime Isolation

**التوصية: Process Isolation في V1 → Containers فقط عند إضافة Third-Party Plugins في V2.**

السبب العملي:
- **Containers الآن = تكلفة بلا مبرر**: cold start 200-400ms لكل تنفيذ، تعقيد orchestration، نقطة فشل جديدة — كل هذا مقابل حماية لا تمس الفئة الأولى (First-Party Connectors التي كتبناها بأنفسنا).
- **Process Isolation يغطي 90% من التهديد الواقعي**: عزل UID، حدود `RLIMIT_*`، read-only FS، وقت تنفيذ محدد، منع env inheritance.
- **الـ Containers تصبح إجبارية عندما يدخل كود لم نكتبه** (Plugin Marketplace) — عندها فقط يستحق التعقيد.
- **SSRF Node** يجب أن يُحمى **على مستوى التطبيق دائماً** — هذا مستقل عن نموذج العزل.

## (ب) Sqlite Durable Queue

**التوصية: SQLite كـ Adapter خلف Port الآن → Postgres-backed Queue عند الحاجة المقاسة → Redis فقط إذا فشل Postgres في القياس.**

السبب:
- **لا تلتزم بمزوّد Queue قبل القياس**. البنية تسمح بالتبديل، لكن الكود يجب أن يعتمد على `ExecutionSchedulerPort` فقط.
- **Postgres قبل Redis**: لديك Postgres أصلاً، معاملات enqueue ذرية مع بيانات العمل، `SKIP LOCKED` + `pgmq`/`pg-boss` نمط مُجرَّب. Redis يضيف مكون infra + نمط فشل جديد.
- **n8n اختار Redis لأن قدرته آلاف/ثانية**. أتمتتنا ستكون 1-50/ثانية في معظم الحالات. لا تدفع ثمن Redis لسقف لن تبلغه قريباً.

**متى نهاجر؟ (Triggers قابلة للقياس)**:
- p99 job pickup latency > 2s على مدار 24 ساعة
- Queue depth > 10k مستمر لساعة
- الحاجة لـ Multi-instance Workers على storage مشترك
- وصول SQLite إلى سقف الـ write throughput الفعلي

سأوثّق هذا في ملفي ADR الأول والثاني.

---

# Phase 0 — Baseline Findings للخمس ملفات

قبل الملفات، خلاصة سريعة (ستفصّل كل نقطة داخل `phase0-baseline-findings.md`):

| # | الملف | أخطر مشكلة |
|---|---|---|
| 1 | `step_dispatcher.py` | `_ConditionExecutor` يختار `branches[0]` ولا يقيّم أي شرط فعلي |
| 2 | `execute.py` | `for step in workflow.steps` — **لا يوجد Graph Execution**، الـ branch يُهمَل |
| 3 | `definition.py` | لا `schema_version` ولا `edges` ولا `draft_version`/`published_version` |
| 4 | `step.py` | لا `source_handle` ولا `node version` ولا `credential_refs` |
| 5 | `compile.py` | Retry يُسقَط بصمت (import خاطئ)، timeout default 60 vs domain 300 |

---

## الملفات النهائية (4 ملفات هذه الدفعة)

```markdown
<!-- docs/adr/ADR-008-connector-isolation-strategy.md -->

# ADR-008: Connector Isolation Strategy

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** Architecture
- **Related:** ADR-001 (Modular Monolith), Blueprint §20.3 (Connector Isolation)

## Context

Peldrun's connector runtime (`backend/omweb/automation/connectors/runner.py`,
`supervisor.py`) currently provides process boundaries but has not been audited
for hard isolation guarantees. The blueprint requires that untrusted plugin
code cannot compromise the host process, the API server, or other tenants.

Two isolation models are viable:

1. **Process isolation** — each connector runs in a dedicated OS subprocess
   with restricted privileges, resource limits, and network restrictions.
2. **Container isolation** — each connector runs in a container (Docker,
   gVisor, or Firecracker microVM) with filesystem and network namespacing.

Each has a different cost profile and a different threat model.

## Decision

**V1 (Releases A–E): Use process isolation with strict limits.**
Container orchestration is deferred to V2 (third-party plugin marketplace).

### Process isolation requirements (MUST)

Each connector invocation MUST:

1. Run in a dedicated subprocess (never `exec` inside the worker's address space).
2. Drop to an unprivileged UID that is not the API or worker UID.
3. Apply OS resource limits before executing user code:
   - `RLIMIT_CPU` — CPU seconds cap
   - `RLIMIT_AS` — address space cap
   - `RLIMIT_NOFILE` — open file descriptors cap
   - `RLIMIT_NPROC` — process count cap
4. Enforce a wall-clock timeout; on exceed, send `SIGKILL` (not `SIGTERM` —
   connector code may ignore the latter).
5. Mount a read-only filesystem root for the process; allow writes only to a
   per-invocation `tmpdir` that is deleted after completion.
6. Deny network egress by default; allow only explicitly-permitted hosts
   (enforced via OS-level filtering or per-connector network namespace).
7. Inherit no environment variables from the parent except an explicit
   allowlist (`PATH`, `LANG`, `TZ`).
8. Receive secrets via **stdin only** (never `argv`, never environment).
   The parent MUST zero the secret buffer in memory after writing it.

### HTTP Node SSRF is independent of connector isolation

Regardless of the isolation model, the `http.request` node MUST enforce SSRF
protection at the application layer (Blueprint §20.2). Isolation does not
substitute for URL/DNS/IP validation.

### V2 (future): Container isolation for third-party plugins

When the plugin marketplace is introduced, third-party connectors MUST run in
containers (gVisor or Firecracker preferred over Docker for stronger isolation).
First-party connectors MAY remain process-isolated if audited.

## Consequences

### Positive

- No added infrastructure cost in V1.
- Keeps ADR-001 (Modular Monolith) intact for V1.
- Process isolation mitigates the realistic threat classes for first-party
  audited connectors (buggy code, resource exhaustion, accidental data access).

### Negative

- Process isolation is weaker than containers against kernel exploits.
- Network egress filtering requires OS-level tooling (iptables/nftables or
  seccomp) that is not portable across all deployment targets (notably macOS
  developer machines and some restricted container runtimes).
- Per-connector UIDs complicate the development environment setup.

### Mitigations

- For local development, relax per-UID separation but keep resource limits and
  timeout enforcement (dev environment is already trusted).
- Document the network egress limitation in the deployment guide; production
  deployments MUST provide OS-level filtering.

## Alternatives Considered

### Containers now (rejected for V1)

Adds 200–400ms cold start per invocation, orchestration complexity, and a new
failure mode (container daemon unavailability). Not justified for first-party
audited connectors.

### No isolation (rejected)

Violates Blueprint §20.3.

### WASM sandbox (deferred)

Promising for pure-compute connectors. Cannot replace SDKs requiring native
libraries, network sockets, or vendor SDKs that ship only as Python packages.
Revisit in V2 as a third isolation tier for specific connector classes.

## Open Questions

- Which connector SDKs are currently in use that would break under
  `RLIMIT_NPROC=1`? (Some SDKs spawn worker threads or subprocesses internally.)
- Do we require per-connector UIDs today, or can we share one unprivileged UID
  in V1 with documented risk? **Recommendation:** per-connector UIDs if the OS
  allows; otherwise shared UID with an explicit note in the security policy.
- What is the current default timeout per connector invocation, and does it
  align with `WorkflowStep.timeout_seconds`? (Today it is unclear — see
  Phase 0 findings CP-002 and ST-006.)
```

```markdown
<!-- docs/adr/ADR-009-queue-architecture-and-migration-path.md -->

# ADR-009: Durable Queue Architecture and Migration Path

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** Architecture
- **Related:** ADR-001 (Modular Monolith), ADR-005 (Durable Execution), Blueprint §31

## Context

`SqliteDurableQueue` is the current durable queue implementation backing the run
worker. The blueprint requires that scheduling be portable behind a Port so
that the queue technology can change without touching the Graph Runtime.

Three migration paths are plausible:

1. Stay on SQLite indefinitely.
2. Migrate to a Postgres-backed queue (SKIP LOCKED, e.g. `pgmq` or the
   `pg-boss` pattern).
3. Migrate to Redis / BullMQ (n8n queue-mode pattern).

The decision affects operational complexity, blast radius of failures, and
transactional guarantees of enqueue.

## Decision

**Treat the queue as an `ExecutionSchedulerPort`. `SqliteDurableQueue` is the
first adapter. Do NOT commit to a queue vendor.**

Migration path when triggers fire: **SQLite → Postgres-backed → (only if
measured) Redis**.

### Mandatory interface (`ExecutionSchedulerPort`)

The Port MUST be defined in V1 even if `SqliteDurableQueue` is the only
implementation. Workers MUST depend only on the Port, never on SQLite.

Minimum methods:

- `enqueue(run_id, priority, schedule_at)` — schedule a run for pickup.
- `lease(queue_name, visibility_timeout_seconds) -> Lease | None` — atomically
  pick a run and hold a lease for the visibility window.
- `heartbeat(lease) -> bool` — extend the lease; returns `False` if the lease
  was lost (another worker owns it).
- `complete(lease)` — mark the run as successfully processed.
- `fail(lease, retry_at, error)` — mark the run as failed; requeue after
  `retry_at` if within policy.
- `dead(lease, reason)` — send to dead-letter; no further retries.

`lease()` semantics MUST include **visibility timeout** (Temporal/n8n style).
A plain `pop()` without lease renewal is insufficient — long-running nodes
will be stolen by another worker mid-flight, causing duplicate side effects.

### Migration triggers (any one fires the migration)

- Measured p99 job pickup latency > 2 seconds over a 24-hour window.
- Sustained queue depth > 10,000 items for 1 hour.
- Requirement for multi-instance workers on shared storage (horizontal scaling).
- Reaching `SqliteDurableQueue`'s single-writer throughput ceiling under
  realistic production load.

None of these triggers is assumed to be active at V1 launch. **Measure first.**

### Why Postgres before Redis

- Postgres is already deployed (or a reasonable assumption).
- Transactional enqueue via the Outbox pattern is natural.
- `SKIP LOCKED` + `LISTEN/NOTIFY` gives multi-instance workers without a
  new infrastructure component.
- `pgmq` and `pg-boss` are proven battle-tested patterns.

### Why Redis is deferred

- n8n adopted Redis because its throughput requirements reach thousands of
  jobs per second. Peldrun's automation workloads will be in the 1–50/sec
  range for the foreseeable future.
- Redis adds a new failure mode (data loss on restart if persistence is not
  tuned), a new backup target, and a new operational surface.
- The Redis case is only justified by **measured** throughput that Postgres
  cannot sustain.

## Consequences

### Positive

- Zero new infrastructure until justified by measurement.
- Transactional enqueue with business data via Outbox.
- Preserves ADR-001 (Modular Monolith).
- Port/Adapter design makes the queue swappable without touching runtime.

### Negative

- Postgres queue has a lower throughput ceiling than Redis (~1k/sec vs ~10k+
  jobs/sec). Acceptable at current scale.
- Requires implementing `ExecutionSchedulerPort` and refactoring the worker
  to depend on the Port (net new work, but necessary regardless of queue).
- Requires implementing lease renewal and dead-letter handling if not already
  present in `SqliteDurableQueue`.

## Implementation Requirements (V1)

1. Define `ExecutionSchedulerPort` in
   `backend/omweb/automation/ports/execution_scheduler.py`.
2. Wrap `SqliteDurableQueue` in an adapter that implements the Port.
3. Update `run_worker.py` to depend only on the Port.
4. Add lease renewal: a long-running step MUST call `heartbeat()` on a fixed
   interval; the worker MUST abort if heartbeat returns `False`.
5. Add dead-letter handling: after `max_attempts`, `dead()` must be called and
   the run must be marked FAILED with a durable error record.
6. Emit `queue.enqueue`, `queue.lease`, `queue.complete`, `queue.fail`,
   `queue.dead` events to the execution event log (Blueprint §12.3).

## Alternatives Considered

### Redis immediately (rejected for V1)

Premature. Adds one infrastructure component, one failure mode, one backup
target. No measured justification.

### Postgres immediately (rejected for V1)

We don't yet know if SQLite's ceiling is a production problem. The cost of
premature migration is not zero (migration bugs, downtime, new runbook).

### Temporal (rejected for V1)

Temporal is a full replacement for the runtime, not just a queue. Keep as
reference architecture for the execution model (Blueprint §30), but do not
replace the runtime in V1. Re-evaluate in V2 if durable execution needs outgrow
our homegrown engine.

## Open Questions

- What is the current measured ceiling of `SqliteDurableQueue` in production?
  Must be measured before Phase 8 (Scaling).
- Does the current worker implement lease renewal? If not, long-running nodes
  have a recovery hazard today that must be fixed regardless of queue choice.
- Is `run_worker.py` currently coupled to `SqliteDurableQueue` directly, or
  already behind an interface? **Must verify** in Phase 0 batch 2.
```

```markdown
<!-- docs/audit/phase0-baseline-findings.md -->

# Phase 0 — Baseline Findings (Batch 1)

**Scope:** 5 files reviewed (batch 1 of 3)
**Date:** 2026-12-06
**Reviewer:** Architecture
**Status:** Preliminary (pending batch 2 and batch 3)

This document records the exact current behavior of the automation engine
before any modification. It is the reference for Phase 0's exit gate (see
`phase0-exit-checklist.md`). No code changes are proposed here — this is a
frozen record of what exists.

## Files reviewed in this batch

1. `backend/omweb/automation/application/workflows/execute.py`
2. `backend/omweb/automation/application/workflows/step_dispatcher.py`
3. `backend/omweb/automation/domain/workflow/definition.py`
4. `backend/omweb/automation/domain/workflow/step.py`
5. `backend/omweb/automation/application/workflows/compile.py`

## Severity legend

- **CRITICAL** — blocks the blueprint; must fix before Release A ships.
- **HIGH** — violates a blueprint invariant; must fix within Release A–C.
- **MEDIUM** — degrades correctness or maintainability; schedule in roadmap.
- **LOW** — inconsistency or cleanup; fix opportunistically.

## 1. `execute.py`

### EX-001 (CRITICAL) — Line-ordered execution, not graph execution

```python
for step in workflow.steps:
```

`WorkflowExecutor.execute()` iterates `workflow.steps` in tuple order. It does
not consult `next_on_success`, `next_on_failure`, or `branches`. Every step in
the version runs unconditionally, in declaration order.

**Impact:** The engine does not execute a graph. It executes a list. This is
Blueprint Problem #2 at its root.

**Blueprint reference:** §1.1, §2.2 (Problem #2), §11.

### EX-002 (CRITICAL) — Branch selection is captured and discarded

`StepResult.branch` is populated by executors (`step_dispatcher.py`) but is
dropped in `execute.py`:

```python
dispatch_result = await self._dispatch_step(...)
if dispatch_result is not None:
    output_payload = dispatch_result.output
    token_usage = dispatch_result.token_usage
```

`_execute_step()` returns `output_payload` (a dict), not `StepResult`. The
`branch` attribute never reaches `execute()`. Even if `_ConditionExecutor`
were fixed to evaluate correctly, the result would be ignored.

**Impact:** Branch semantics are unobservable from the runtime loop.

**Blueprint reference:** §11.3, §11.5.

### EX-003 (CRITICAL) — Context is polluted by non-selected steps

```python
run_context[step.id] = step_output
```

Every step's output is added to the substitution context regardless of whether
the step's incoming edge was logically activated. Combined with EX-001, every
declared step executes and writes to context.

**Impact:** Downstream `{{step_id.field}}` references may resolve to output
from steps that should have been skipped. Silent data corruption risk.

**Blueprint reference:** §11.3 (edge activation tracking).

### EX-004 (HIGH) — No error branch routing

`next_on_failure` is never consulted. A step that raises causes
`_fail_run(...)`, ending the run. There is no routing to `next_on_failure`
when declared.

**Impact:** Error-handling flows are impossible in V1 today, despite the field
existing in `WorkflowStep`.

**Blueprint reference:** §11.3, §21.

### EX-005 (HIGH) — No "not activated" tracking

When `Condition` selects one output, the other outputs are not recorded as
`NOT_ACTIVATED`. Merge nodes (when implemented) would wait indefinitely for
inputs that will never arrive.

**Impact:** Blocks Merge node implementation. Also prevents execution viewer
from showing skipped paths accurately.

**Blueprint reference:** §11.3 ("يتم تسجيل المسار الآخر باعتباره غير مختار").

### EX-006 (HIGH) — Sequential execution only

No parallel scheduling. Independent nodes (e.g., two Actions with no shared
dependencies) execute serially. Blueprint §11.8 requires bounded parallel
execution.

**Impact:** Performance ceiling; also blocks PARALLEL and MERGE nodes.

**Blueprint reference:** §11.8.

### EX-007 (HIGH) — No cancellation check inside the loop

Once `execute()` enters the `for` loop, there is no checkpoint where a
cancellation signal could be observed. `RunPausedForApproval` is a specific
control-flow exception, not a general cancellation mechanism.

**Impact:** Long-running workflows cannot be interrupted without killing the
worker.

**Blueprint reference:** §12.7.

### EX-008 (MEDIUM) — Idempotency shortcut returns first succeeded attempt

```python
for existing_sr in existing:
    if existing_sr.status is StepRunStatus.SUCCEEDED:
        prev = getattr(existing_sr, "output_payload", None)
        return dict(prev) if isinstance(prev, dict) else None
```

If multiple SUCCEEDED attempts exist (possible after a partial failure where a
later attempt succeeded), the first one is returned. In V1 with no retries this
cannot occur. Once retries land, the ordering assumption must be revisited.

**Blueprint reference:** §12.3, §12.4.

### EX-009 (MEDIUM) — `token_usage` kwarg may not exist on StepRun

The code passes `token_usage=...` to `StepRun.with_status(...)`. The file's own
docstring flags this as a "pending assumption." If `StepRun` does not yet
support this kwarg, this line raises `TypeError` at runtime.

**Impact:** Silent failure mode for AI_TASK steps until verified. **Must
verify in batch 2** by reading `domain/execution/step_run.py`.

### EX-010 (LOW) — No `duration_ms` recorded per step

Not persisted. Execution viewer (Blueprint §17.3) requires it.

### EX-011 (LOW) — Per-step timeout is declared but not enforced

`step.timeout_seconds` is never passed to the dispatcher or executor. Only the
AI gateway enforces its own timeout. Other executors (HTTP, Action, etc.) do
not respect `timeout_seconds`.

## 2. `step_dispatcher.py`

### SD-001 (CRITICAL) — `_ConditionExecutor` never evaluates the condition

```python
class _ConditionExecutor:
    async def execute(self, step, step_run, *, now_iso, context=None):
        branches = list((step.branches or {}).keys())
        return StepResult(
            output={"branches": branches},
            branch=branches[0] if branches else None,
        )
```

The condition expression is never read. `step.inputs` and `step.settings` are
ignored entirely. The executor always returns the first-declared branch key.

**Impact:** Conditional branching is functionally nonexistent. This is
Blueprint Problem #3 verbatim.

**Blueprint reference:** §2.2 (Problem #3), §11.3.

### SD-002 (HIGH) — `_DelayExecutor` blocks the worker

```python
if seconds > 0:
    await asyncio.sleep(seconds)
```

The worker process is blocked for the delay duration. A crash mid-delay loses
the wait entirely. Blueprint §12.5 requires durable wait with `wake_at` +
re-enqueue.

**Impact:** Long delays consume worker capacity; short delays are non-durable.

**Blueprint reference:** §12.5.

### SD-003 (HIGH) — Dispatcher lacks executors for reserved node types

`StepDispatcher.__init__` registers executors for: `END`, `TRIGGER`, `AI_TASK`,
`TRANSFORM`, `CONDITION`, `DELAY`, and conditionally `ACTION`. It does **not**
register: `APPROVAL`, `PARALLEL`, `MERGE`, `LOOP`.

`StepType` enum includes all of them. A workflow declaring any of those types
is accepted by `WorkflowStep.__post_init__` but fails at dispatch time with
`ExecutionError("No executor registered...")`.

**Impact:** Users can save graphs that cannot run. Blueprint Problem #4.

**Blueprint reference:** §2.2 (Problem #4), §25.

### SD-004 (MEDIUM) — TRIGGER is registered as a noop executor

`StepType.TRIGGER: noop`. Semantically, a trigger is what *starts* a run — it
should never appear as an executable step inside `workflow.steps`. The noop
masks the design confusion: if a legacy workflow has a TRIGGER step, it
"succeeds" silently.

**Impact:** No immediate bug, but it hides a data-model issue that the Legacy
Adapter must resolve explicitly (Trigger should become the graph's entry node,
not a runtime-executed step).

### SD-005 (MEDIUM) — `StepResult.branch` is singular

Blueprint §11.5 defines `selected_outputs: tuple[str, ...]` (plural). Current
model supports only one branch per step, which cannot represent multi-output
nodes (Switch with N cases, or parallel branch activation).

**Impact:** Blocks Switch node and any multi-output node design.

### SD-006 (MEDIUM) — Action idempotency key omits item identity

```python
idempotency_key = f"{step_run.run_id}:{step.id}"
```

Correct for retries of the *same* step invocation (the key must be stable
across attempts — Blueprint §12.4). But it omits item identity, so once Loop
lands, the same Action step invoked N times for N items will collide on the
same key.

**Impact:** Latent bug for Loop. No impact today.

### SD-007 (LOW) — Silent zero on invalid delay input

```python
seconds = float(raw_seconds) if isinstance(raw_seconds, (int, float)) else 0.0
```

Non-numeric input silently becomes 0. Should validate and raise.

### SD-008 (LOW) — Empty-context substitution behavior unverified

`context or {}` then `substitute(raw, ctx)`. Behavior on missing references
depends on `template.substitute` — **must verify in batch 2**.

## 3. `definition.py`

### DF-001 (CRITICAL) — `WorkflowVersion` has no edges

```python
steps: tuple[WorkflowStep, ...]
```

Linear sequence. No `nodes` + `edges` structure. Blueprint §7 requires
`nodes: list[GraphNode]` and `edges: list[GraphEdge]` with explicit
`source_handle` / `target_handle`.

**Impact:** Graph semantics cannot be persisted. This is Blueprint Problem #1
at the domain layer.

**Blueprint reference:** §2.2 (Problem #1), §7.

### DF-002 (CRITICAL) — No `schema_version` field

`WorkflowVersion` has no `schema_version`. Blueprint §7.1 example shows
`"schema_version": 2`. Without it, V1 and V2 rows cannot be distinguished in
the same table.

**Impact:** Blocks the "V1 rows preserved, V2 rows added" migration strategy.

**Blueprint reference:** §7.1, §18.

### DF-003 (HIGH) — No draft/published distinction

`WorkflowDefinition` has `current_version` only. Blueprint §13 requires
`draft_version` and `published_version`. Production triggers must fire against
the published version; edits must go to draft.

**Impact:** Publishing lifecycle (Blueprint §13) is not expressible. A run
created now pins `workflow_version` from the run row — but the workflow's
"current" version is the only one referenced by the API.

**Blueprint reference:** §13, §2.2 (Problem #6).

### DF-004 (MEDIUM) — `metadata` is untyped

`WorkflowVersion.metadata: dict[str, Any] = field(default_factory=dict)`. Used
nowhere in the reviewed files. Blueprint §18.4 says canvas viewport belongs
here. Untyped dict allows arbitrary data to bypass validation.

**Impact:** Risk of drift between what the API accepts and what the frontend
sends.

### DF-005 (LOW) — No structural invariant at construction

`WorkflowVersion.__post_init__` requires `steps` to be non-empty but does not
check graph invariants (no cycle, reachability, path to END). Those checks live
in `compile.py`. A programmatically-constructed `WorkflowVersion` can be
structurally invalid.

**Impact:** Requires discipline: all `WorkflowVersion` construction must go
through `compile_workflow_version`. Should be documented on the class.

## 4. `step.py`

### ST-001 (CRITICAL) — No `source_handle` concept

```python
branches: dict[str, str]  # branch_key -> target_step_id
next_on_success: str | None
next_on_failure: str | None
```

No `source_handle`. Blueprint §7.2 requires `source_handle` because a node can
have multiple outputs (`true`/`false` for Condition, `success`/`error` for
Action, `case_1`/`case_2`/`default` for Switch). The current model only encodes
handle identity *implicitly* via which field contains the target ID.

**Impact:** Cannot map cleanly to graph edges. The Legacy Adapter must infer
`source_handle` from which field is populated (`branches["true"]` →
`source_handle="true"`, `next_on_success` → `source_handle="success"`, etc.).

**Blueprint reference:** §7.2.

### ST-002 (CRITICAL) — No `version` field on steps

Blueprint §7.1 requires each node to declare `"version": 1`. Current
`WorkflowStep` has `id` and `type` but no `version`.

**Impact:** Node versioning (§25) impossible. If a node's behavior changes,
existing pinned runs cannot distinguish old from new.

### ST-003 (HIGH) — No `position` field

Blueprint §7.1 requires `position: {x, y}` per node. Current model has none.

**Impact:** UI positions must be stored elsewhere (in `WorkflowVersion.metadata`
perhaps), which creates two sources of truth for what is really one entity.

### ST-004 (HIGH) — Credentials embedded in `settings`

`_ActionExecutor` reads `settings.get("connection_id")` directly. This means
credentials are stored inside the step's `settings` dict, which is serialized
to `workflow_versions.metadata_json` and possibly to logs.

Blueprint §14.2 and §20.1 require `credential_refs` as a separate field from
`parameters`/`settings`.

**Impact:** Secrets are in graph data. Must be extracted before Release A.

**Blueprint reference:** §14.2, §20.1.

### ST-005 (MEDIUM) — Two `RetryPolicy` classes (probable)

`step.py` defines `RetryPolicy` at line ~58. `compile.py` imports
`RetryPolicy` from `omweb.automation.domain.execution.retry` (different
module) inside a `try/except ImportError`. If the target module exists, there
are two classes; if not, retry is silently dropped (see CP-001).

**Must verify in batch 2** by reading `domain/execution/retry.py`.

### ST-006 (MEDIUM) — Timeout default mismatch

`WorkflowStep.timeout_seconds: int = 300` (domain default).
`compile.py` line ~118: `timeout_seconds=int(raw.get("timeout_seconds", 60))`.

When a user omits `timeout_seconds` in JSON, the value becomes 60, not 300.
Constructed-in-code steps default to 300. Silent divergence.

### ST-007 (LOW) — `type` is enum, not `type_id`

Blueprint §7.1 requires `type_id: str` (e.g., `"telegram.sendMessage"`). Current
model uses `StepType` enum with 11 fixed values. Adding a node type requires
code changes to the enum.

**Impact:** Blocks the plugin-driven node registry (§8). The enum must become
`type_id: str` resolved via `NodeCatalog`.

## 5. `compile.py`

### CP-001 (CRITICAL) — Retry is silently dropped

```python
retry_raw = raw.get("retry")
retry_obj = None
if isinstance(retry_raw, dict) and retry_raw:
    try:
        from omweb.automation.domain.execution.retry import (
            RetryPolicy,
        )
        retry_obj = RetryPolicy(**retry_raw)
    except (ImportError, TypeError):
        retry_obj = None
```

If `domain.execution.retry` does not exist, `ImportError` is swallowed and
retry is dropped silently. If it exists, it's a different class from
`step.RetryPolicy`. Either way, user-provided retry settings are lost.

**Impact:** Silent data loss. Retry policy becomes a decorative field.

**Blueprint reference:** §21.1.

### CP-002 (HIGH) — Timeout default 60 vs 300

See ST-006. This is the compile-side of the same divergence.

### CP-003 (HIGH) — No port validation

Blueprint §7.3 requires `PortDefinition` per node. `compile_steps` has no port
concept, so no port validation is possible. Invalid connections (wrong data
type, missing handle) cannot be detected.

**Impact:** Frontend could send any edge and it would be accepted.

**Blueprint reference:** §7.3.

### CP-004 (HIGH) — No credential validation

Blueprint §13.3 publish step 3 requires credential existence checks.
`compile_workflow_version` does not verify that `credential_refs` point to
existing, accessible connections.

**Impact:** Publish succeeds with broken credentials; failure surfaces at
runtime.

### CP-005 (HIGH) — No expression validation

`step.inputs` and `step.settings` may contain `{{...}}` placeholders. These are
not parsed or validated at compile time. Malformed expressions fail at runtime.

**Impact:** Runtime crashes from configuration errors that could be caught at
save/publish time.

**Blueprint reference:** §15.

### CP-006 (MEDIUM) — `structural_findings` covers only 3 checks

Currently reported: `cycles`, `unreachable`, `no_path_to_end`. Blueprint §10.2
lists 14 error codes. Missing: `missing_trigger` (relies on `analyze` raising
rather than a finding), `duplicate_ids` (same), `invalid_connection`,
`invalid_port`, `incompatible_data_type`, `multiple_triggers`,
`missing_credentials`, `permission_denied`, `invalid_expression`,
`unsupported_node_version`.

**Impact:** Users get opaque errors from `analyze` rather than structured
findings.

**Blueprint reference:** §10.2.

### CP-007 (MEDIUM) — `analyze(list(steps))` on a tuple

`compile_steps` returns `tuple`, but `analyze_steps` calls `analyze(list(steps))`.
Works but suggests `analyze` was designed for a different call path. Low risk;
document the contract.

### CP-008 (LOW) — `int()` raising `ValueError` instead of `ValidationError`

```python
timeout_seconds=int(raw.get("timeout_seconds", 60))
```

If user passes `"abc"`, `int("abc")` raises `ValueError` (not
`ValidationError`). Inconsistent with the surrounding error contract.

## Consolidated issue table

| ID | File | Severity | Blueprint ref |
|----|------|----------|---------------|
| EX-001 | execute.py | CRITICAL | §11 (graph execution) |
| EX-002 | execute.py | CRITICAL | §11.5 (branch discarded) |
| EX-003 | execute.py | CRITICAL | §11.3 (context pollution) |
| EX-004 | execute.py | HIGH | §11.3 (error routing) |
| EX-005 | execute.py | HIGH | §11.3 (not-activated) |
| EX-006 | execute.py | HIGH | §11.8 (parallel) |
| EX-007 | execute.py | HIGH | §12.7 (cancellation) |
| EX-008 | execute.py | MEDIUM | §12.4 (retry) |
| EX-009 | execute.py | MEDIUM | (verify in batch 2) |
| EX-010 | execute.py | LOW | §17.3 (duration) |
| EX-011 | execute.py | LOW | timeout enforcement |
| SD-001 | step_dispatcher.py | CRITICAL | §11.3 (condition) |
| SD-002 | step_dispatcher.py | HIGH | §12.5 (delay) |
| SD-003 | step_dispatcher.py | HIGH | §25 (node types) |
| SD-004 | step_dispatcher.py | MEDIUM | semantic confusion |
| SD-005 | step_dispatcher.py | MEDIUM | §11.5 (plural outputs) |
| SD-006 | step_dispatcher.py | MEDIUM | §12.4 (loop collision) |
| SD-007 | step_dispatcher.py | LOW | input validation |
| SD-008 | step_dispatcher.py | LOW | §15 (template) |
| DF-001 | definition.py | CRITICAL | §7 (graph contract) |
| DF-002 | definition.py | CRITICAL | §7.1 (schema_version) |
| DF-003 | definition.py | HIGH | §13 (draft/published) |
| DF-004 | definition.py | MEDIUM | §18.4 (metadata typing) |
| DF-005 | definition.py | LOW | invariant documentation |
| ST-001 | step.py | CRITICAL | §7.2 (source_handle) |
| ST-002 | step.py | CRITICAL | §7.1 (node version) |
| ST-003 | step.py | HIGH | §7.1 (position) |
| ST-004 | step.py | HIGH | §14.2 (§20.1 credentials) |
| ST-005 | step.py | MEDIUM | (verify in batch 2) |
| ST-006 | step.py | MEDIUM | timeout divergence |
| ST-007 | step.py | LOW | §7.1 (§8 type_id) |
| CP-001 | compile.py | CRITICAL | §21.1 (retry drop) |
| CP-002 | compile.py | HIGH | timeout divergence |
| CP-003 | compile.py | HIGH | §7.3 (ports) |
| CP-004 | compile.py | HIGH | §13.3 (credentials) |
| CP-005 | compile.py | HIGH | §15 (expressions) |
| CP-006 | compile.py | MEDIUM | §10.2 (finding codes) |
| CP-007 | compile.py | LOW | internal API |
| CP-008 | compile.py | LOW | error type |

## Mapping to Blueprint §2.2 problems

| Blueprint problem | Covered by |
|-------------------|-----------|
| #1 (Editor not graph editor) | DF-001, ST-001, ST-007 |
| #2 (Execution not graph) | EX-001, EX-002, EX-003 |
| #3 (Condition incomplete) | SD-001 |
| #4 (Node types incomplete) | SD-003 |
| #5 (UI data not through API) | (pending batch 2 — API) |
| #6 (No draft/publish separation) | DF-003 |

## Verified assumptions

- `WorkflowExecutor` is idempotent across re-invocations (EX-008 documents the
  edge case, but baseline idempotency holds).
- `RunPausedForApproval` correctly transitions a run to `WAITING_APPROVAL` and
  is durably persisted.
- `_fail_run` transitions only from RUNNING — the `if run.status is not
  RunStatus.RUNNING: return run` guard is correct.

## Pending verification (batch 2)

- EX-009: does `StepRun.with_status()` accept `token_usage`?
- ST-005 / CP-001: does `domain/execution/retry.py` exist? If so, does it
  define a `RetryPolicy` that duplicates `step.RetryPolicy`?
- SD-008: how does `template.substitute` behave on missing references?
- `domain/workflow/graph.py::analyze` — does it correctly handle branches?
- `SqliteDurableQueue` — does it support lease renewal?
- `run_worker.py` — is it coupled to SQLite directly or already behind a
  Port?
- API shape (§2.2 Problem #5) — does `api/v1/workflows.py` return the full
  version payload or only the summarized form?
```

```markdown
<!-- docs/audit/phase0-exit-checklist.md -->

# Phase 0 — Exit Checklist (Gate to Phase 1)

**Purpose:** Phase 1 (Graph Domain & Persistence) MUST NOT start until every
item below is satisfied. This is the "no-touch" gate from Blueprint §23.

**Owner:** Architecture
**Sign-off required:** Lead Engineer + Architecture

## A. Baseline documentation

- [ ] `phase0-baseline-findings.md` complete (batch 1 done; batch 2 and batch 3
      pending).
- [ ] Legacy Compatibility Contract drafted (`phase0-legacy-compatibility-contract.md`,
      batch 3).
- [ ] Existing tests inventoried and categorized (unit / integration / e2e).
- [ ] Existing test coverage baseline recorded (line coverage and critical-path
      coverage).

## B. Regression tests (must exist and pass BEFORE any code change)

- [ ] **Save/read round-trip**: save a V1 workflow via
      `SqlWorkflowRepository.add_version()`, read it back, assert the domain
      entity is byte-equivalent to what was saved (all fields, all steps, all
      transitions).
- [ ] **Execute V1 linear workflow**: run a 3-step workflow (TRIGGER →
      TRANSFORM → END) with the current executor, assert step order and outputs
      are recorded correctly in `step_runs`.
- [ ] **Approval pause/resume**: run a workflow with an ACTION step that
      returns `requires_approval`, assert the run reaches `WAITING_APPROVAL`
      with the correct error payload, then resume and assert it completes.
- [ ] **Idempotent re-execution**: run a completed workflow again, assert zero
      new `step_runs` are created.
- [ ] **Failure handling**: run a workflow whose step raises, assert the run
      reaches `FAILED` with the correct error and no exception escapes to the
      worker.
- [ ] **Context substitution**: run a workflow with `{{trigger.x}}` in a
      TRANSFORM step, assert the substituted value matches the input payload.

## C. Architecture contracts frozen

- [ ] `ExecutionSchedulerPort` interface defined in
      `backend/omweb/automation/ports/execution_scheduler.py` (even if only
      `SqliteDurableQueue` implements it).
- [ ] `NodeCatalogPort` interface defined in
      `backend/omweb/automation/ports/node_catalog.py`.
- [ ] `NodeExecutorPort` interface defined in
      `backend/omweb/automation/ports/node_executor.py` (may extend the existing
      `StepExecutor` Protocol).
- [ ] `GraphRepositoryPort` interface defined in
      `backend/omweb/automation/ports/graph_repository.py`.
- [ ] `ExecutionEventRepositoryPort` interface defined in
      `backend/omweb/automation/ports/execution_event_repository.py`.
- [ ] Every Port has at least one adapter stub or existing implementation
      referenced in its docstring.

## D. Legacy preservation guarantees

- [ ] The `workflow_versions` table is **not** modified in Phase 1 (V2 schema
      is added as new columns/tables; V1 rows are not backfilled, migrated, or
      deleted).
- [ ] A migration test proves that a database with V1-only rows can be upgraded
      to the new schema and the V1 rows remain readable via
      `SqlWorkflowRepository.get_version()`.
- [ ] A migration rollback test proves the schema can revert cleanly (or the
      migration is documented as forward-only with a specific reason).

## E. Branch semantics ready (test specifications, not yet passing)

The following test specifications must be written (failing is expected — they
document the target behavior that Phase 5 will satisfy):

- [ ] Condition `true` selection does NOT activate the `false` edge.
- [ ] A Merge node does not wait for a `NOT_ACTIVATED` edge.
- [ ] An ACTION step that fails routes to `next_on_failure` if declared;
      otherwise the run fails.
- [ ] Two independent branches execute in parallel (when PARALLEL is enabled).

## F. Decisions frozen

- [ ] ADR-008 (Connector Isolation Strategy) — status = Accepted or Proposed
      with open-questions resolved.
- [ ] ADR-009 (Queue Architecture) — status = Accepted or Proposed with
      open-questions resolved.
- [ ] ADR-010 (Legacy Compatibility Strategy) — written and reviewed (deferred
      to batch 3).
- [ ] ADR-011 (Graph Contract V2) — written and reviewed (deferred to Phase 1
      kickoff).

## G. Outstanding technical questions answered

- [ ] EX-009: Does `StepRun.with_status()` accept `token_usage`?
- [ ] ST-005 / CP-001: Is there a duplicate `RetryPolicy` class in
      `domain/execution/retry.py`, or does the import silently fail?
- [ ] SD-008: What does `template.substitute` do on missing references
      (raise / leave placeholder / replace with empty)?
- [ ] `SqliteDurableQueue`: lease semantics — does it support heartbeat
      renewal today?
- [ ] `run_worker.py`: is it coupled to `SqliteDurableQueue` directly, or
      already behind an interface?

## Sign-off

| Role | Name | Date | Status |
|------|------|------|--------|
| Lead Engineer | — | — | pending |
| Architecture | — | — | pending |
| QA | — | — | pending |

**All items in sections A–G MUST be checked before Phase 1 begins.**
```

---
