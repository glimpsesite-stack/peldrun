
<!-- docs/audit/phase0-baseline-findings-batch2.md -->

# Phase 0 — Baseline Findings (Batch 2 — Delta)

**Scope:** 7 files reviewed (batch 2 of 3)
**Date:** 2026-12-06
**Reviewer:** Architecture
**Status:** Preliminary (batch 3 pending — frontend + queue internals)

This document is a **delta** over `phase0-baseline-findings.md`. It records:
1. Resolutions of items marked "Pending verification (batch 2)" in batch 1.
2. New findings from the 7 files reviewed in batch 2.
3. Corrections to batch 1 severity ratings where evidence changed.

No code changes proposed here.

## Files reviewed in this batch

1. `backend/omweb/automation/domain/execution/retry.py`
2. `backend/omweb/automation/domain/execution/step_run.py`
3. `backend/omweb/automation/domain/workflow/graph.py`
4. `backend/omweb/automation/application/workflows/template.py`
5. `backend/omweb/automation/adapters/persistence/models/execution.py`
6. `backend/omweb/automation/adapters/persistence/models/workflow.py`
7. `backend/omweb/automation/workers/run_worker.py`
8. `backend/omweb/automation/api/v1/workflows.py`

(Note: 8 files — the parent document says 5; batch 2 was larger by request.)

## Resolutions of batch 1 pending items

### RESOLVED-EX-009 — `StepRun.with_status()` accepts `token_usage`

**Status: RESOLVED — no issue.**

`step_run.py::with_status()` signature:
```python
def with_status(
    self,
    target: StepRunStatus,
    *,
    now_iso: str,
    output_payload: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    token_usage: dict[str, Any] | None = None,
    context_references: tuple[dict[str, Any], ...] | None = None,
) -> "StepRun":
```

The `token_usage=` kwarg passed by `execute.py::_execute_step()` is valid. The
"pending assumption" comment in `execute.py` is stale and should be removed
when the file is next touched.

### RESOLVED-EX-010 — `duration_ms` IS computed

**Status: RESOLVED — no issue.**

`step_run.py::with_status()` computes `duration_ms` from `started_at` and
`finished_at` on terminal transition when both exist. The step run row carries
`duration_ms: Mapped[int | None]` in `execution.py::RunStepModel`.

### RESOLVED-ST-005 — No duplicate `RetryPolicy` class

**Status: RESOLVED — no duplicate. But CP-001 is confirmed worse.**

`retry.py` imports `RetryPolicy` from `step.py`. There is exactly one class.
`retry.py` exports only `compute_backoff_seconds` and `should_retry` — no
`RetryPolicy` re-export.

### ESCALATED-CP-001 — Retry is silently dropped on EVERY compile

**Status: CONFIRMED CRITICAL — worse than initially documented.**

`compile.py` line:
```python
from omweb.automation.domain.execution.retry import RetryPolicy
```

`domain/execution/retry.py` does **NOT** define or re-export `RetryPolicy`.
It imports it from `step.py` under the name `RetryPolicy` (usable within
`retry.py`), but the import statement is:

```python
from omweb.automation.domain.workflow.step import RetryPolicy
```

This means `RetryPolicy` is available in `retry.py`'s module namespace by
import, and `from omweb.automation.domain.execution.retry import RetryPolicy`
WILL succeed — because Python re-exports imported names.

**Revised finding:** the import does NOT raise `ImportError`. But then
`RetryPolicy(**retry_raw)` is called. `RetryPolicy` fields are:
`max_attempts`, `initial_backoff_seconds`, `backoff_multiplier`,
`max_backoff_seconds`.

The API (`StepPayload.retry`) accepts a `dict[str, Any] | None`. If a client
sends the canonical blueprint shape:
```json
{
  "max_attempts": 3,
  "initial_delay": 1,
  "multiplier": 2,
  "max_delay": 60,
  "jitter": true
}
```

`RetryPolicy(**{...})` raises `TypeError` on the unknown keys (`initial_delay`,
`multiplier`, `max_delay`, `jitter`). The `except (ImportError, TypeError):`
catches it and sets `retry_obj = None`. **Retry silently dropped.**

If the client sends the domain shape exactly (`initial_backoff_seconds` etc.),
retry IS applied correctly.

**Conclusion:** CP-001 is a **field-name contract mismatch** between the
blueprint's documented retry shape (§21.1) and the domain's `RetryPolicy`
field names. The silent fallback masks the mismatch. This is still CRITICAL —
the most common client-side payload (blueprint shape) is silently discarded.

**Fix scope:** Phase 4 (compile) must reject unknown retry keys with a
structured finding, not silently drop. Also: the blueprint retry shape and the
domain shape must be unified, OR a mapping layer must be documented.

### RESOLVED-SD-008 — `template.substitute` never raises

**Status: RESOLVED — behavior documented.**

`template.substitute()`:
- Never raises.
- Missing path → leaves `{{...}}` intact.
- `None` value → `""`.
- `dict`/`list` value → `json.dumps`.
- Non-string keys in dicts → not substituted (values only).
- Nested dict/list → recursively substituted.

See new findings TPL-001 through TPL-005 for limits.

---

## New findings (batch 2)

### `retry.py`

#### RTY-001 (MEDIUM) — `compute_backoff_seconds` is dead code

Neither `execute.py`, `step_dispatcher.py`, nor `run_worker.py` call
`compute_backoff_seconds` or `should_retry`. The retry policy is stored but
never computed. This confirms CP-001's blast radius: retry is not only dropped
at compile time — even if it were preserved, nothing would consume it.

**Blueprint reference:** §21.1.

#### RTY-002 (LOW) — Deterministic by default; no jitter applied at queue level

The module docstring says: "the worker is responsible for honoring the
returned delay" and "deterministic — no jitter by default." But if the queue
layer (SqliteDurableQueue) does not apply jitter either, thundering herd on
retry is possible. Verify in batch 3 (`sqlite_queue.py`).

### `step_run.py`

#### SR-001 (MEDIUM) — `output_payload=None` means "keep current", not "clear"

```python
output_payload=output_payload
if output_payload is not None
else self.output_payload,
```

A failed step attempt cannot clear a previously-set output. Since each
attempt is a separate row, this is only relevant within a single StepRun row
that transitions PENDING → RUNNING → FAILED. In that flow, output was never
set, so no issue in practice. But if a future "re-run in place" mode appears,
this silent-keep behavior will surprise. Document it explicitly on the method.

#### SR-002 (LOW) — `context_references: tuple[dict, ...]` in frozen dataclass

The tuple is frozen but its elements are dicts (mutable). A caller can mutate
`step_run.context_references[0]["x"] = ...` without violating the frozen
contract. Minor correctness risk. Consider `tuple[Mapping, ...]` or a deep
freeze at construction.

#### SR-003 (LOW) — `_duration_ms` silently returns `None` on `ValueError`

Reasonable — corrupted timestamps should not crash a run. But the caller
cannot distinguish "no started_at" from "corrupted timestamp". No immediate
fix; note for observability.

### `graph.py`

#### GR-001 (MEDIUM) — `find_entry` raises `ValidationError` directly

`analyze()` calls `find_entry()` which raises on 0 or >1 TRIGGER steps. This
means `structural_findings()` never sees those as findings — they surface as
a single `ValidationError` caught by the API. Inconsistent with `cycles` and
`unreachable` which return as findings.

**Consequence:** the API's validate endpoint returns **one** finding for
"missing trigger" instead of all findings. A client with 5 problems sees 1.

**Blueprint reference:** §10.2 (`missing_trigger`, `multiple_triggers` should
be findings, not exceptions).

#### GR-002 (MEDIUM) — Reachability is handle-agnostic

```python
def outgoing_targets(self) -> set[str]:
    targets: set[str] = set(self.branches.values())
    if self.next_on_success:
        targets.add(self.next_on_success)
    if self.next_on_failure:
        targets.add(self.next_on_failure)
    return targets
```

`analyze()` treats all outgoing edges as always-live. Consequences:

- A `Condition` step with `true -> A` and `false -> B` — both `A` and `B` are
  reachable. Correct at the structural level (both CAN be reached).
- A `Merge` node (future) with one input from `true` branch and one from
  `false` branch — Merge is "reachable" from both. But at runtime, only ONE
  branch fires (condition selects one output). Merge must wait for
  `NOT_ACTIVATED` on the other edge (Blueprint §11.7). Structural analysis
  cannot express this today.
- A `Condition` with only `true -> A` and NO `false` edge — structurally valid,
  but semantically a bug (what happens if condition is false?). **Not detected
  today.** This is a `missing_required_output` finding V2 must add.

**Blueprint reference:** §11.3, §11.7, §7.2.

#### GR-003 (LOW) — `find_cycles` DFS iterator sharing is correct but subtle

`stack.append((nxt, iter(adj.get(nxt, ()))))` re-iterates the child's
adjacency each time. When a child is popped, its frame's `it` has already
advanced past the last element that caused the push — but the for-loop
doesn't resume on the child's siblings after the child is processed. This is
correct (standard iterative DFS pattern), but requires the `advanced` flag
and `break`. Fine, but a comment would help future maintainers.

#### GR-004 (LOW) — `find_steps_without_end` reverse BFS is correct

`list.pop()` with no argument is `O(1)` (end of list). Correct and efficient.
No issue.

#### GR-005 (MEDIUM) — Missing V2 validations

`analyze()` does not detect:
- Missing required output on multi-output nodes (Condition without `false`).
- Multiple inputs to a single-input port.
- Port data type incompatibility (String → Number).
- Self-edges (`source == target`).
- `credential_refs` pointing at nonexistent connections.
- `unsupported_node_version` (no version field today).

These are §10.2 codes `invalid_connection`, `invalid_port`,
`incompatible_data_type`, `missing_credentials`, `unsupported_node_version`.
All are V2 additions in `graph_validation.py` (new file, Phase 4).

### `template.py`

#### TPL-001 (MEDIUM) — Path syntax cannot express array indexing or quoted keys

Regex: `\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}`

Does not support:
- `{{trigger.items[0]}}` — array indexing
- `{{trigger["user-name"]}}` — quoted keys with special chars
- Escaped braces `{{{{` for literal `{{`

**Blueprint reference:** §15.3 requires "Auto Suggestions" and "Type
Awareness" — the parser cannot represent common data access patterns (JSON
arrays are ubiquitous in HTTP responses).

**Fix scope:** Phase 4 or Phase 7 (Expression Engine). Extend the regex OR
replace with a proper parser. Recommendation: keep `substitute()` simple for
V1, add a richer `expression_parser.py` in Phase 7 for the UI-facing engine.

#### TPL-002 (MEDIUM) — Non-scalar substitution loses data shape

```python
if isinstance(cursor, (dict, list)):
    import json
    return json.dumps(cursor, ensure_ascii=False)
```

`{"x": "{{trigger}}"}` where `trigger` is `{"a": 1}` produces
`{"x": "{\"a\":1}"}` — `x` is now a STRING containing JSON, not a dict.

This means:
- Passing a full object between nodes via templates is impossible.
- The consumer must parse the string back.

Correct behavior would be: if the entire string is a single placeholder,
return the raw value (no `str()`). This is what n8n does. **Fix scope:**
Phase 4 or 7.

#### TPL-003 (LOW) — No output size cap

A large `trigger` dict substituted into a string can produce a megabyte. No
limit. Combined with API-006 (no request size limit on `steps`), this is a
DoS vector. Verify in batch 3 whether FastAPI middleware sets a body size
limit.

#### TPL-004 (LOW) — Nested `{{` in one string not handled

`"{{a}} {{b}}"` works. `"{{{{"` matches zero placeholders (fine). But
`"{{a}}}}"` matches `{{a}}` then leaves `}}` — the regex stops at the first
`}}`. Consistent with "no escaping" contract; document it.

#### TPL-005 (MEDIUM) — Dict keys not substituted

`substitute({"{{k}}": "v"}, ctx)` returns `{"{{k}}": "v"}` — key not
processed. Only values are substituted. This is a deliberate choice but
surprising. Document or fix.

### `execution.py` (models)

#### EXM-001 (HIGH) — No `execution_events` table

Blueprint §12.3 requires an append-only `execution_events` table with
`(run_id, sequence)` unique constraint. Not present. Blocker for Phase 5
(Graph Runtime) and Phase 7 (Execution Monitor).

**Blueprint reference:** §12.3, §18.2.

#### EXM-002 (MEDIUM) — `error_json` is `Text`, not `JSON_TEXT`

```python
error_json: Mapped[str | None] = mapped_column(
    Text, nullable=True
)
```

Other payload columns use `JSON_TEXT` (which presumably includes JSON codec
handling). `error_json` requires manual serialization. Verify mapper behavior
in batch 3 — if the mapper does `json.dumps` before insert and `json.loads`
after read, no issue. If not, `error_json` is a raw string and cannot be
queried structurally.

#### EXM-003 (MEDIUM) — No `parent_run_id` / `child_run_id`

Blueprint §25 lists `Sub-Workflow` as a planned node type. Sub-workflows
require a parent/child run link. Not modeled. Deferred to Phase 6 or later,
but note the schema gap.

#### EXM-004 (LOW) — `context_references_json` default `"[]"` vs domain tuple

Mapper must normalize tuple ↔ list on round-trip. Standard, not a bug.

#### EXM-005 (LOW) — `runs.error_json` used by `_pause_run` as approval metadata

`execute.py::_pause_run` writes `signal.as_error_payload()` into `error`. This
overloads `error` with control-flow metadata (approval pending). Querying
"failed runs" (`WHERE error_json IS NOT NULL`) will include approval-paused
runs. **Not a bug in isolation**, but the retention/analytics layer must
filter. Consider a separate `pause_metadata_json` column in V2.

### `workflow.py` (models)

#### WFM-001 (CRITICAL) — No `schema_version` on `workflow_versions`

Confirms DF-002. Migration to Graph V2 requires a `schema_version` column to
distinguish V1 rows from V2 rows in the same table.

**Blueprint reference:** §7.1, §18.

#### WFM-002 (CRITICAL) — No `draft_version` / `published_version`

Confirms DF-003. `workflow_definitions` has only `current_version`.

**Blueprint reference:** §13, §2.2 Problem #6.

#### WFM-003 (HIGH) — `workflow_steps` lacks V2 fields

No columns for:
- `node_version: int`
- `type_id: str` (vs current `type` enum)
- `position_x: float`, `position_y: float`
- `credential_refs_json: JSON_TEXT`
- `source_handle: str` (transitions need this; today only implicit via
  `next_on_success`/`branches_json`)

V2 needs either a new `workflow_nodes`+`workflow_edges` pair OR an extended
`workflow_steps` with a `schema_version` discriminator. Both are valid; the
choice is Phase 1.

**Blueprint reference:** §7, §18.2.

#### WFM-004 (MEDIUM) — No node-level capability columns

Blueprint §14.2 shows `capabilities: ["message.send"]` per node definition.
Today those live only in code. Fine for now — the Node Catalog will own them
in Phase 2. Not a schema issue; a reminder that `WorkflowStepModel` does NOT
need to store capabilities.

#### WFM-005 (LOW) — No index on `workflow_versions.created_at`

"Show latest 10 versions" query does a sort. Add index in Phase 1.

#### WFM-006 (LOW) — `workflow_steps.order_index` semantically wrong for graphs

In V1, steps are a sequence, so `order_index` = execution order. In V2, order
is derived from edges, not from a column. `order_index` should be renamed
`display_order` (positional), or dropped once edges exist. Note in Phase 1.

### `run_worker.py`

#### RW-001 (CRITICAL) — No lease renewal / heartbeat

`run_once()`:
```python
leased = await queue.lease_one(...)
...
await executor.execute(leased.run_id, now_iso=now_iso)
...
await queue.complete(leased.queue_item_id, ...)
```

No `heartbeat()` call. If `executor.execute()` takes longer than
`lease_duration_seconds` (default 60s), the lease expires and another worker
can lease the same run → **duplicate execution → duplicate side effects**.

**This is a launch blocker.** Blueprint §11.6 (scheduler) and §12.7
(cancellation) both require lease renewal for long-running nodes. §14.2 and
§21 also assume durable execution.

**Fix scope:** Phase 5 (Graph Runtime) must add a heartbeat task. The
`ExecutionSchedulerPort` (ADR-009) MUST include `heartbeat(lease) -> bool`.

#### RW-002 (CRITICAL) — `SqliteDurableQueue` is imported directly

```python
from omweb.automation.adapters.queue.sqlite_queue import (
    SqliteDurableQueue,
)
...
queue = SqliteDurableQueue(sess)
```

Not behind a Port. Confirms ADR-009 open question. Any queue migration
(Postgres, Redis, or even a different SQLite schema) requires editing
`run_worker.py`.

**Fix scope:** Phase 1 must define `ExecutionSchedulerPort`. Phase 5 must
refactor `run_worker.py` to depend on the Port only.

#### RW-003 (HIGH) — No dead-letter mechanism visible

`queue.fail(leased.queue_item_id, ...)` is called on exception. Whether the
queue item is retried, dead-lettered, or dropped after N failures is unknown
(see batch 3: `sqlite_queue.py`). Blueprint §12.7 requires dead-letter
handling.

#### RW-004 (HIGH) — Silent no-op fallback if no dispatcher

`_resolve_dispatcher()`:
```python
if self._dispatcher is not None:
    return self._dispatcher
if self._dispatcher_factory is None:
    return None
```

Returns `None` → `WorkflowExecutor` treats it as "Phase 3 no-op mode" → every
step "succeeds" with a fake output `{"step_id": ..., "step_type": ...}`.

**Production misconfiguration risk:** if `dispatcher_factory` is not wired,
every run appears to succeed while doing nothing. Blueprint §21 requires
"Missing Node Handler → فشل واضح". Silent success violates this.

**Fix scope:** Phase 3 (or sooner): fail loudly on `None` in production mode.
The "no-op mode" was appropriate for early testing but is a footgun now.

#### RW-005 (MEDIUM) — No intra-worker concurrency

One worker runs one item at a time. `run_once()` is fully sequential within
the worker. Blueprint §11.8 (parallel execution) requires bounded concurrency
at the runtime level; today there is none.

#### RW-006 (MEDIUM) — Stale `now_iso` across the run

```python
if now_iso is None:
    now_iso = to_iso(self._clock.now())  # captured ONCE per run_once()
...
await executor.execute(leased.run_id, now_iso=now_iso)  # reused
```

`now_iso` is captured at lease time. Every `with_status(..., now_iso=now_iso)`
inside `executor.execute()` uses the lease-time timestamp. For a 5-minute run,
`SUCCEEDED.started_at` and `finished_at` are both the lease time →
`duration_ms = 0`.

**Fix scope:** `execute.py` must call `to_iso(SystemClock().now())` per
transition, OR accept a clock injectable. This is a Phase 5 fix.

#### RW-007 (LOW) — `idle_sleep_seconds = 0.5` throughput ceiling

~2 runs/sec per worker. Fine for local; note for scaling. Not urgent.

### `workflows.py` (API)

#### API-001 (CRITICAL) — Response carries steps, not graph

`VersionResponse.steps: list[StepResponse]`. No `edges`, no `position`, no
`source_handle`. Confirms DF-001 at the API layer. Blueprint §16.2 requires
`GET /workflows/{id}/graph`.

#### API-002 (CRITICAL) — No draft / publish endpoints

Endpoints today: `GET /by-automation/{id}`, `POST /by-automation/{id}`,
`POST /by-automation/{id}/validate`, `GET /{definition_id}/versions/{version}`.

Missing (Blueprint §13.2):
- `POST /workflows/{automation_id}/draft`
- `POST /workflows/{automation_id}/publish`
- `GET  /workflows/{automation_id}/draft`
- `GET  /workflows/{automation_id}/published`
- `POST /workflows/{automation_id}/test`

**Publishing today = implicit.** See API-009.

#### API-003 (HIGH) — No `credential_refs` in `StepPayload`

`StepPayload` fields: `id`, `type`, `inputs`, `settings`, `output_schema`,
`next_on_success`, `next_on_failure`, `branches`, `retry`, `timeout_seconds`,
`permission`. No `credential_refs`.

Confirms ST-004. Credentials can only travel via `settings` (opaque dict).

#### API-004 (HIGH) — `extra="allow"` + `compile_steps` silent data loss

```python
class StepPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
```

Combined with `compile.py::compile_steps`:
```python
step = WorkflowStep(
    id=step_id,
    type=step_type,
    inputs=raw.get("inputs") or {},
    ...
)
```

`WorkflowStep` reads only known fields. Any extra field a client sends
(`credential_refs`, `node_version`, `position`, `source_handle`) passes
Pydantic but is silently dropped by `compile_steps`.

**Impact:** client thinks it saved V2-shaped data; server silently saves V1.
**Fix scope:** Phase 4 must either forbid extras or map them explicitly.

**Blueprint reference:** §16.4 ("رفض الحقول غير المعروفة حيثما يلزم").

#### API-005 (HIGH) — `actor` is user-controlled

```python
actor: str = Field(default="operator", max_length=200)
```

If auth middleware exists upstream, this is fine (middleware overwrites). If
not, a user can claim any identity, weakening audit. **Verify in batch 3.**

**Blueprint reference:** §20.5 (Tenant Isolation).

#### API-006 (HIGH) — No size limits

`steps: list[StepPayload]` has `min_length=1` but no `max_length`. No limit
on `settings`/`inputs` dict size. No total payload limit visible in this
module. Combined with TPL-003, DoS risk. Verify batch 3 whether FastAPI
middleware sets body-size limits.

**Blueprint reference:** §16.4 ("حدود حجم الرسم، وعدد النود، وعدد الحواف").

#### API-007 (MEDIUM) — No `metadata` in `VersionResponse`

`WorkflowVersion.metadata` exists; `_version_to_response` omits it.
Canvas viewport (§18.4) cannot be saved via this API.

#### API-008 (MEDIUM) — No idempotency key on POST create

Double-submit creates two versions (second 409s on the optimistic lock, per
the comment). No client-side retry deduplication. Acceptable in local dev;
note for Phase 8.

#### API-009 (MEDIUM) — Create endpoint is the "publish" (draft/publish collapsed)

The inline comment inside `create_workflow_endpoint`:
```python
# [ROOT CAUSE FIX]
# The UI saves a new workflow version here, but the
# automation row still points at the OLD version...
await update_automation(..., workflow_version=next_version, ...)
```

Every save **immediately** publishes: the automation row's
`workflow_version` is updated in the same transaction. There is no draft.

**Blueprint reference:** §13, §2.2 Problem #6.

#### API-010 (LOW) — `_step_to_response` wraps `asdict` in `try/except`

```python
try:
    from dataclasses import asdict
    retry_dict = asdict(step.retry)
except Exception:
    retry_dict = None
```

`step.retry` is a frozen dataclass — `asdict` always works. The catch masks a
real error if `retry` is somehow not a dataclass (legacy row without mapper
normalization). Minor; note for mapper review.

#### API-011 (LOW) — No audit event on create/publish

Blueprint §20.1 requires audit events for credential-adjacent operations.
Today no event is emitted from this endpoint. Not a security bug per se
(credentials are in `settings`, not `credential_refs`), but once ST-004 is
fixed, audit will be mandatory.

---

## Consolidated new issue table (batch 2)

| ID | File | Severity | Blueprint ref |
|----|------|----------|---------------|
| RTY-001 | retry.py | MEDIUM | §21.1 (dead code) |
| SR-001 | step_run.py | MEDIUM | (silent keep) |
| SR-002 | step_run.py | LOW | (freeze semantics) |
| SR-003 | step_run.py | LOW | (silent None) |
| GR-001 | graph.py | MEDIUM | §10.2 (findings vs exceptions) |
| GR-002 | graph.py | MEDIUM | §11.3, §11.7 (handle-aware) |
| GR-005 | graph.py | MEDIUM | §10.2 (missing validations) |
| TPL-001 | template.py | MEDIUM | §15.3 (path syntax) |
| TPL-002 | template.py | MEDIUM | §15 (data shape loss) |
| TPL-005 | template.py | MEDIUM | §15 (keys not substituted) |
| EXM-001 | execution.py | HIGH | §12.3 (events table) |
| EXM-002 | execution.py | MEDIUM | (column type) |
| EXM-003 | execution.py | MEDIUM | §25 (sub-workflows) |
| EXM-005 | execution.py | LOW | (error overloading) |
| WFM-001 | workflow.py | CRITICAL | §7.1, §18 (schema_version) |
| WFM-002 | workflow.py | CRITICAL | §13 (draft/published) |
| WFM-003 | workflow.py | HIGH | §7, §18.2 (V2 columns) |
| WFM-005 | workflow.py | LOW | (index) |
| WFM-006 | workflow.py | LOW | (order_index) |
| RW-001 | run_worker.py | CRITICAL | §11.6, §12.7 (lease renewal) |
| RW-002 | run_worker.py | CRITICAL | §31 (Port coupling) |
| RW-003 | run_worker.py | HIGH | §12.7 (dead-letter) |
| RW-004 | run_worker.py | HIGH | §21 (silent success) |
| RW-005 | run_worker.py | MEDIUM | §11.8 (parallel) |
| RW-006 | run_worker.py | MEDIUM | §17.3 (stale timestamps) |
| RW-007 | run_worker.py | LOW | (throughput) |
| API-001 | workflows.py | CRITICAL | §16.2 (graph endpoint) |
| API-002 | workflows.py | CRITICAL | §13.2 (draft/publish) |
| API-003 | workflows.py | HIGH | §14.2 (credential_refs) |
| API-004 | workflows.py | HIGH | §16.4 (silent drop) |
| API-005 | workflows.py | HIGH | §20.5 (actor) |
| API-006 | workflows.py | HIGH | §16.4 (size limits) |
| API-007 | workflows.py | MEDIUM | §18.4 (metadata) |
| API-008 | workflows.py | MEDIUM | (idempotency) |
| API-009 | workflows.py | MEDIUM | §13 (draft/publish collapsed) |
| API-010 | workflows.py | LOW | (silent None) |
| API-011 | workflows.py | LOW | §20.1 (audit) |

## Blueprint problem coverage update

| Blueprint problem | Covered by (batch 1 + batch 2) |
|-------------------|-------------------------------|
| #1 (Editor not graph editor) | DF-001, ST-001, ST-007, API-001, WFM-003 |
| #2 (Execution not graph) | EX-001, EX-002, EX-003, GR-002 |
| #3 (Condition incomplete) | SD-001 |
| #4 (Node types incomplete) | SD-003 |
| #5 (UI data not through API) | API-001, API-003, API-004, API-007 |
| #6 (No draft/publish separation) | DF-003, WFM-002, API-002, API-009 |

## Batch 3 request list (blockers)

The following files must be reviewed before Phase 0 exit:

1. `backend/omweb/automation/adapters/queue/sqlite_queue.py` (RW-001, RW-003, RTY-002)
2. `backend/omweb/automation/adapters/persistence/repositories/workflow_repo.py` (mapper behavior, WFM-001/003)
3. `backend/omweb/automation/adapters/persistence/repositories/step_run_repo.py` (EXM-002, SR-001 in practice)
4. `backend/omweb/automation/application/automations/update.py` (API-009 contract)
5. `backend/omweb/automation/domain/automation/entity.py` (API-005 audit actor, credential scope)

Frontend files can be batch 4.
```

```markdown
<!-- docs/audit/phase0-baseline-findings.md — FIND & REPLACE -->

### FIND (section at end of file)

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

### REPLACE WITH

## Resolutions from batch 2 (see `phase0-baseline-findings-batch2.md`)

| Item | Resolution | Status |
|------|-----------|--------|
| EX-009 | `StepRun.with_status()` accepts `token_usage` | RESOLVED — no issue |
| EX-010 | `duration_ms` IS computed on terminal transition | RESOLVED — no issue |
| ST-005 | Single `RetryPolicy` class; no duplicate | RESOLVED — no issue |
| CP-001 | Retry dropped silently due to field-name mismatch with §21.1 shape | ESCALATED to CRITICAL confirmed |
| SD-008 | `substitute()` never raises; preserves placeholders | RESOLVED — documented |
| GR-002 | Reachability is handle-agnostic; blocks Merge semantics | NEW — see batch 2 |
| RW-001 | No lease renewal; run >60s is stealable | NEW CRITICAL |
| RW-002 | `SqliteDurableQueue` imported directly, no Port | NEW CRITICAL |
| API-001 | `VersionResponse` has no graph/edges | NEW CRITICAL |

## Pending verification (batch 3)

- `SqliteDurableQueue` — lease semantics, heartbeat, dead-letter (see RW-001, RW-003)
- Mapper behavior for `error_json` vs `JSON_TEXT` (see EXM-002)
- `automation.update` contract for implicit publish (see API-009)
- Auth middleware presence / `actor` override (see API-005)
- FastAPI body-size limit middleware (see API-006, TPL-003)
- Frontend `WorkflowEditor` behavior for unsaved changes (Blueprint §24.1)
```

```markdown
<!-- docs/audit/phase0-exit-checklist.md — FIND & REPLACE -->

### FIND (section G)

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

### REPLACE WITH

## G. Outstanding technical questions answered

**Batch 1 + batch 2 resolutions:**

- [x] EX-009: `StepRun.with_status()` accepts `token_usage`. No issue.
- [x] EX-010: `duration_ms` is computed on terminal transition. No issue.
- [x] ST-005: Single `RetryPolicy` in `step.py`; `retry.py` re-exports it.
      No duplicate class.
- [x] CP-001: ESCALATED to CRITICAL confirmed — retry field-name mismatch
      with §21.1 shape causes silent drop. See batch 2 `CP-001 (escalated)`.
- [x] SD-008: `substitute()` never raises; missing paths preserved; `None`
      → `""`; dict/list → JSON string. Data-shape loss noted (TPL-002).
- [x] GR-002: Reachability is handle-agnostic. Confirms V2 `graph_validation.py`
      must be handle-aware.
- [x] RW-001: No lease renewal in `run_worker.py`. **CRITICAL — launch blocker.**
- [x] RW-002: `SqliteDurableQueue` imported directly. Port not yet defined.
- [x] API-001: `VersionResponse` has no graph. V2 graph endpoint required.

**Batch 3 resolutions pending:**

- [ ] `SqliteDurableQueue` internals: heartbeat, dead-letter, retry policy
      shape on `fail()`. (Blocks ADR-009 acceptance.)
- [ ] `SqlWorkflowRepository`: does the mapper handle `schema_version`
      absence gracefully? (Blocks WFM-001 migration design.)
- [ ] `SqlStepRunRepository`: how is `error_json` serialized? (EXM-002.)
- [ ] `update_automation`: is the transaction boundary safe against partial
      publish? (API-009.)
- [ ] `Automation.revision`: how is optimistic locking implemented? (API-005.)
- [ ] Auth middleware: does it override `StepPayload.actor`? (API-005.)
- [ ] Body-size limit middleware: present or absent? (API-006, TPL-003.)
- [ ] Frontend `WorkflowEditor`: unsaved-changes handling, autosave
      behavior. (Blueprint §24.1.)
```

```markdown
<!-- docs/adr/ADR-009-queue-architecture-and-migration-path.md — FIND & REPLACE -->

### FIND (section at end of file)

## Open Questions

- What is the current measured ceiling of `SqliteDurableQueue` in production?
  Must be measured before Phase 8 (Scaling).
- Does the current worker implement lease renewal? If not, long-running nodes
  have a recovery hazard today that must be fixed regardless of queue choice.
- Is `run_worker.py` currently coupled to `SqliteDurableQueue` directly, or
  already behind an interface? **Must verify** in Phase 0 batch 2.

### REPLACE WITH

## Open Questions (updated after Phase 0 batch 2)

### Resolved

- **`run_worker.py` coupling:** RESOLVED — **direct import, not a Port.**
  See `phase0-baseline-findings-batch2.md` RW-002. Refactoring to a Port is
  mandatory in Phase 1 per this ADR's implementation requirements.

- **Lease renewal:** RESOLVED — **not implemented.** See RW-001. Long-running
  runs (>60s) are currently stealable. This is a **launch blocker** and must
  be fixed in Phase 5 regardless of queue choice. The `ExecutionSchedulerPort`
  interface MUST include `heartbeat(lease) -> bool` from day one.

- **Redis availability:** RESOLVED — confirmed: **this is a local app with no
  Redis.** Reinforces the SQLite-now decision.

### Pending (batch 3)

- **`SqliteDurableQueue` internals:** Does `lease_one`/`complete`/`fail`
  support visibility-timeout semantics that permit `heartbeat`? Or is the
  lease a hard timeout without renewal? Must read
  `backend/omweb/automation/adapters/queue/sqlite_queue.py`. If the current
  queue cannot express heartbeat, adding `ExecutionSchedulerPort` will need
  a wrapper that emulates it, OR the SQLite adapter must be extended in
  Phase 5.

- **Dead-letter:** Does `queue.fail()` retry indefinitely, or transition to a
  dead state after N attempts? Must read the same file.

- **Measured throughput ceiling:** Still pending measurement. Must be
  measured before Phase 8 (Scaling). Local-app context suggests the ceiling
  will not be reached in V1, but this is an assumption, not a measurement.

### Decision reaffirmed

Given the confirmed local-app context (no Redis, no multi-instance workers),
the migration path remains:

**SQLite adapter (V1) → measure → Postgres adapter (V2 if triggered) → Redis
(V3 only if Postgres cannot sustain measured load).**

The `ExecutionSchedulerPort` interface is the invariant. The adapter is the
variable. No further ADR changes until batch 3 resolves the queue-internals
questions.
```

---

## 📥 طلب الدفعة الثالثة (5 ملفات — تحل آخر Pending items)

| # | الملف | يحل |
|---|---|---|
| 1 | `backend/omweb/automation/adapters/queue/sqlite_queue.py` | RW-001, RW-003, RTY-002, ADR-009 pending |
| 2 | `backend/omweb/automation/adapters/persistence/repositories/workflow_repo.py` | WFM-001/003, migration design |
| 3 | `backend/omweb/automation/adapters/persistence/repositories/step_run_repo.py` | EXM-002 |
| 4 | `backend/omweb/automation/application/automations/update.py` | API-009 (publish transaction) |
| 5 | `backend/omweb/automation/domain/automation/entity.py` | API-005 (revision, project_id) |

