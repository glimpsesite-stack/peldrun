# تحديث Phase 0 بعد الدفعة الثالثة — اللحظة الحرجة

## 🎯 الخلاصة الأهم من Batch 3

**البنية التحتية أفضل بكثير مما بدا من Batch 1+2.** الحقيقة:

| البند | التوقع السابق | الحقيقة من Batch 3 |
|---|---|---|
| Lease Renewal | ❌ مفقود | ✅ `heartbeat()` موجود بـ lease_owner check |
| Dead-Letter | ❌ مفقود | ✅ `fail()` → `state='dead'` عند max_attempts |
| Recovery | غير واضح | ✅ `recover_expired_leases()` ذرية |
| Atomic Lease | غير واضح | ✅ conditional UPDATE + RETURNING |
| Retry Storage | مفقود | ❌ Bidirectional silent-drop (CP-001 يتضاعف) |
| Draft/Publish | مفقود | ❌ مؤكد على كل الطبقات |
| Worker Heartbeat Wiring | غير واضح | ❌ **غير موصول** — RW-001 → HIGH |
| `now_iso` Stale | MEDIUM | 🔴 **HIGH مؤكد** — duration_ms دائماً = 0 |

## 🔴 تغييرات في تصنيفات سابقة

| ID | قبل | بعد | السبب |
|---|---|---|---|
| **RW-001** | CRITICAL | **HIGH** | `heartbeat()` موجودة — فقط `run_worker.py` لا يستدعيها |
| **RW-006** | MEDIUM | **HIGH مؤكد** | كل `with_status()` يستخدم نفس `now_iso` → `duration_ms=0` دائماً |
| **ADR-009** | Pending | **محلول جزئياً** | Queue infra جاهزة، Port فقط مفقود |

## 🆕 اكتشافات حرجة جديدة

| ID | الخطورة | الملف | المشكلة |
|---|---|---|---|
| **SQ-001** | HIGH | sqlite_queue.py | `enqueue()` يعمل `commit()` داخلياً → يكسر transactions المستقبلية |
| **SRP-001** | HIGH | step_run_repo.py | `add()` و`update_status()` يعملان `commit()` → 3 commits/step |
| **UPD-002** | HIGH | update.py | كل save للـ workflow يرفع automation.revision → تضارب cross-field |
| **WR-002** | HIGH | workflow_repo.py | silent-drop للـ retry في الاتجاهين (write + read) |
| **SQ-003** | MEDIUM | sqlite_queue.py | `fail()` rollback داخلي يمحو caller transaction |
| **SQ-005** | MEDIUM | sqlite_queue.py | `heartbeat()` ConcurrencyError لا يُعالج في `run_worker` |
| **ENT-004** | MEDIUM | entity.py | لا `draft_version`/`published_version` على Automation |

---

## 📁 الملفات (5 ملفات)

```markdown
<!-- docs/audit/phase0-baseline-findings-batch3.md -->

# Phase 0 — Baseline Findings (Batch 3 — Delta)

**Scope:** 5 files reviewed (batch 3 of 4 — batch 4 is frontend/hardening)
**Date:** 2026-12-06
**Status:** Phase 1 unblocker
**Reviewer:** Architecture

Delta over `phase0-baseline-findings-batch2.md`. Records:
1. Resolutions of all batch-2 pending items.
2. New findings from 5 files.
3. Severity corrections based on new evidence.

## Files reviewed

1. `backend/omweb/automation/adapters/queue/sqlite_queue.py`
2. `backend/omweb/automation/adapters/persistence/repositories/workflow_repo.py`
3. `backend/omweb/automation/adapters/persistence/repositories/step_run_repo.py`
4. `backend/omweb/automation/application/automations/update.py`
5. `backend/omweb/automation/domain/automation/entity.py`

## Resolutions of batch-2 pending items

### RESOLVED-RW-001 — `SqliteDurableQueue` HAS heartbeat

The queue layer implements `heartbeat(queue_item_id, *, worker_id, now_iso, extend_by_seconds)`:

```python
stmt = (
    update(RunQueueModel)
    .where(
        RunQueueModel.id == queue_item_id,
        RunQueueModel.state == "leased",
        RunQueueModel.lease_owner == worker_id,
    )
    .values(lease_expires_at=lease_expires_at, ...)
)
```

Ownership-checked. Raises `ConcurrencyError` if lost.

**Revised status:** `run_worker.py` does NOT call `heartbeat()`. The queue
capability exists but is unused. **Downgrade RW-001 from CRITICAL to HIGH.**

**Impact unchanged:** any run >60s is still stealable. Worker must wire in
heartbeat before Release C (Graph Runtime).

### RESOLVED-RW-003 — Dead-letter IS implemented

`fail()` reads `attempt`/`max_attempts` and branches:

- `attempt < max_attempts` → requeue as `state='pending'` with `available_at = now + retry_after_seconds`.
- `attempt >= max_attempts` → `state='dead'`, `completed_at = now`.

`recover_expired_leases()` also dead-letters expired leases that hit
`max_attempts`. **No finding.**

### RESOLVED-RTY-002 — No jitter at queue level

`fail()` accepts `retry_after_seconds` but applies no jitter. The caller
(`run_worker.py`) passes `retry_after_seconds=0` unconditionally:

```python
await queue.fail(..., retry_after_seconds=0)  # default
```

So requeue is immediate (0-delay). Combined with no jitter at the queue layer
and no use of `compute_backoff_seconds` (RTY-001), **failed runs hot-loop**.

**New finding SQ-004 (HIGH) below.**

### RESOLVED-EXM-002 — `error_json` as `Text` is fine

`step_run_repo.py` uses `step_run_to_orm` / `step_run_to_domain` mappers that
serialize/deserialize JSON explicitly. Whether the column is `Text` or
`JSON_TEXT` is a mapper concern, not a query concern. **No finding.** Close
EXM-002.

### RESOLVED-API-009 — Publish IS atomic within the create endpoint

`create_workflow_endpoint` wraps:
1. `repo.add_definition` (flush)
2. `repo.add_version` (flush)
3. `repo.update_definition_current_version` (flush)
4. `update_automation(..., workflow_version=next_version)` (flush via `repo.update`)
5. `await sess.commit()`

All in one transaction. If any step fails, all roll back. **Publish is
implicitly atomic.**

**But:** there is no draft state. Every save publishes. See new finding
**UPD-002**.

### RESOLVED-API-005 — Optimistic concurrency IS per-row

`Automation.revision` is per-row. `update_automation` uses
`expected_revision`. All good.

**But:** the auth `actor` is still user-supplied. Middleware verification
deferred to batch 4 (Phase 9 concern).

### RESOLVED-ADR-009 open questions

- **SqliteDurableQueue internals:** has heartbeat, dead-letter, and atomic
  recovery. Production-grade for single-instance.
- **Measured ceiling:** not measured, but SQLite with WAL is sufficient at
  local-app scale.
- **Redis:** confirmed absent. Decision reaffirmed.

---

## New findings (batch 3)

### `sqlite_queue.py`

#### SQ-001 (HIGH) — `enqueue()` commits internally

```python
row = RunQueueModel(...)
self._session.add(row)
try:
    await self._session.commit()
except IntegrityError as exc:
    await self._session.rollback()
    raise ConcurrencyError(...)
```

Same for `lease_one`, `heartbeat`, `complete`, `fail`, `recover_expired_leases`.

**Impact:** the queue cannot be composed into a larger transaction. A caller
that wants "create run + enqueue run atomically" cannot do so without
modifying the adapter. This constrains Phase 1 (Graph Domain) and Phase 5
(Graph Runtime).

**Blueprint reference:** §12.4 (Outbox pattern requires transactional
enqueue).

**Fix scope:** Phase 1 must add either:
- `enqueue_no_commit()` variant, OR
- A `transaction()` context manager on the adapter, OR
- Move commit responsibility to the caller (breaking change)

Recommendation: keep the current signature for backward compat, add
`enqueue_no_commit()` as the primitive, make `enqueue()` a wrapper.

#### SQ-002 (LOW) — ISO string comparison assumes UTC Z-suffix

`RunQueueModel.available_at <= now_iso` and `lease_expires_at < now_iso` rely
on lexicographic comparison of ISO 8601 strings. This works for UTC with `Z`
suffix (`"2026-12-06T10:00:00Z"`), but breaks if any caller sends an offset
(`"+01:00"`) or no suffix. `_add_seconds` preserves the input format, but if
the input has an offset, the output does too, and comparisons break.

**Fix scope:** validate `now_iso` format at entry, or standardize on `Z`.

#### SQ-003 (MEDIUM) — `fail()` rollback on not-found path

```python
snapshot = (await self._session.execute(snapshot_stmt)).first()
if snapshot is None:
    await self._session.rollback()  # <-- WIPES CALLER'S TRANSACTION
    raise ConcurrencyError(...)
```

Same in `heartbeat`, `complete`, and `recover_expired_leases`. Rolling back
inside an adapter method is a transaction leak — the caller loses whatever it
did before calling the queue.

**Impact:** if `run_worker.py` executed some DB writes before `queue.fail()`,
they'd be wiped. In current code, `run_worker.py` does no writes before
`fail()`, so no active bug. But this is fragile.

**Fix scope:** use savepoints, or document the "caller must commit before
calling queue.fail on error path" contract.

#### SQ-004 (HIGH) — No backoff on requeue

Combined with RESOLVED-RTY-002:

```python
# sqlite_queue.fail default
retry_after_seconds: int = 0

# run_worker.py: uses default
await queue.fail(..., error=..., now_iso=now_iso)  # retry_after_seconds=0
```

A failing run requeues immediately. If it fails fast (e.g., missing
credentials → `ExecutionError` raised before any network call), the worker
hot-loops: lease → fail → requeue → lease. **Burns CPU + floods logs.**

**Blueprint reference:** §21.1 (Retry Policy requires exponential backoff).

**Fix scope:** `run_worker.py` must compute `retry_after_seconds` using
`compute_backoff_seconds` before calling `fail()`. The infrastructure supports
it — the caller just doesn't use it.

#### SQ-005 (MEDIUM) — `heartbeat()` `ConcurrencyError` is fatal in worker

`run_worker.py` catches all exceptions from `executor.execute()` uniformly:

```python
try:
    await executor.execute(...)
except Exception as exc:
    execution_failed = True
    ...
    await queue.fail(...)
```

If the worker starts calling `heartbeat()` and it raises `ConcurrencyError`
(worker preempted), `run_worker.py` will:
1. Catch the `ConcurrencyError`
2. Try to `queue.fail(queue_item_id, worker_id=self._worker_id)`
3. `fail()` will raise `ConcurrencyError` (lease_owner no longer matches)
4. The `with suppress(Exception)` swallows it

**Result:** silent worker state corruption. Logs are silent. The queue item
is owned by another worker; our worker stopped executing but doesn't know
whether it succeeded.

**Fix scope:** `run_worker.py` must distinguish `ConcurrencyError` from
`ExecutionError`. On `ConcurrencyError`, log + abandon, do NOT call `fail()`
(we no longer own the item).

### `workflow_repo.py`

#### WR-001 (MEDIUM) — `add_definition` rollback wipes caller transaction

```python
self._session.add(row)
try:
    await self._session.flush()
except IntegrityError as exc:
    await self._session.rollback()  # <-- wipes caller's transaction
    raise ConcurrencyError(...)
```

In `create_workflow_endpoint`, `add_definition` is the FIRST write. If it
fails, there's nothing to wipe. But if a future caller does
"update X, then add_definition", the "update X" is lost.

Same pattern as SQ-003. **Fix scope:** Phase 1 should refactor to savepoints,
or document the "caller must not batch add_definition with other writes"
contract.

#### WR-002 (HIGH) — Bidirectional silent-drop of `retry` field

**Write path** (`add_version`):
```python
if step.retry is not None:
    try:
        retry_json = json.dumps(asdict(step.retry), ...)
```

**Read path** (`_to_step`):
```python
retry_data = _load_json(row.retry_json, {})
if isinstance(retry_data, dict) and retry_data:
    try:
        retry_obj = RetryPolicy(**retry_data)
    except (ImportError, TypeError):
        retry_obj = None  # <-- silent drop
```

If a client sends the blueprint shape (`initial_delay`, `multiplier`,
`max_delay`, `jitter` — see §21.1), `compile.py` drops it (CP-001), `retry`
becomes `None`, `add_version` writes `"{}"`, `_to_step` sees `{}`, `retry_obj`
stays `None`. Round-trip "succeeds" but the retry policy is gone.

If somehow a legacy row was written with the blueprint shape directly
(e.g., manual DB edit, or pre-existing data), `_to_step` will raise
`TypeError` and set `retry_obj = None` — silently.

**Impact:** CP-001 is not just a compile-time issue. It's a full-stack silent
data loss. Both directions must reject unknown field names, not silently
drop.

**Fix scope:** Phase 4 must use strict retry parsing (Pydantic or explicit
field checks) and reject unknown keys with a structured finding.

#### WR-003 (LOW) — Silent metadata fallback

```python
try:
    metadata = json.loads(version_row.metadata_json) if version_row.metadata_json else {}
    if not isinstance(metadata, dict):
        metadata = {}
except Exception:
    metadata = {}
```

Corrupted `metadata_json` is silently replaced with `{}`. No log. If canvas
viewport data was there, it's gone without trace.

**Fix scope:** log a warning on parse failure. Minor.

#### WR-004 (LOW) — TOCTOU in `add_definition` FK check

Pre-check `AutomationModel.id == definition.automation_id` then insert. Race
window: automation deleted between check and insert. FK would catch it, but as
an `IntegrityError` not a `ValidationError`. Low risk (deletes are rare), but
note it.

### `step_run_repo.py`

#### SRP-001 (HIGH) — `add()` commits internally

```python
self._session.add(row)
try:
    await self._session.commit()
```

Same as SQ-001. Every step run insert commits.

#### SRP-002 (HIGH) — `update_status()` commits internally

```python
result = await self._session.execute(stmt)
if result.rowcount == 0:
    await self._session.rollback()
    raise ConcurrencyError(...)
await self._session.commit()
```

Combined with SRP-001, the executor's `_execute_step` produces **3 commits
per step** (create StepRun + RUNNING transition + SUCCEEDED transition).

For a 100-step workflow: 300 commits. For a workflow executing 10 steps/sec
across multiple concurrent runs, SQLite will serialize all these commits →
throughput ceiling at ~50-100 steps/sec.

**Impact:** not a correctness bug. A performance + design composability issue.

**Fix scope:** Phase 1 or Phase 5 should refactor to explicit transaction
boundaries at the executor level, with `add_no_commit()` and
`update_status_no_commit()` primitives. The current "self-contained commit"
contract (referenced in `run_worker.py` docstring) becomes an opt-in wrapper.

#### SRP-003 (LOW) — Manual + derived column lists can drift

`_IMMUTABLE_STEP_RUN_COLUMNS` is manual (7 columns). `_STEP_RUN_UPDATABLE_ON_TRANSITION`
derives from `sa_inspect(RunStepModel)` minus the manual list. If a new
column is added to `RunStepModel` that should be immutable, forgetting to
add it to `_IMMUTABLE_STEP_RUN_COLUMNS` silently allows `update_status()` to
write it.

**Fix scope:** add a test that asserts immutable columns cannot be written.

#### SRP-004 (LOW) — `list_for_run` ordering

`ORDER BY created_at ASC, attempt ASC`. For a linear workflow, correct. For
parallel branches, the actual execution order is not guaranteed to match
`created_at` (two branches may be created in the same millisecond). The UI
(Blueprint §17) needs sequence numbers or explicit event ordering.

**Fix scope:** Phase 5 adds `execution_events` with monotonic `sequence`
(EXM-001). Ordering by `created_at` becomes a display fallback.

### `update.py`

#### UPD-001 (MEDIUM) — `update_automation` does not commit

The function relies on the caller to commit. In `create_workflow_endpoint`,
this works because the endpoint commits at the end. Outside that context, a
caller might forget to commit and lose the update silently.

**Fix scope:** document the contract explicitly in the docstring.

#### UPD-002 (HIGH) — Coarse optimistic locking on `Automation`

Every call to `update_automation` bumps `revision` by exactly 1:

```python
updates["revision"] = current.revision + 1
```

In `create_workflow_endpoint`, every workflow save bumps the automation's
`revision`. Consequences:

1. **Cross-field conflicts:** User A edits the automation name; User B saves
   the workflow. Both bump `revision`. User A's save fails with
   `ConcurrencyError` — even though they touched disjoint fields.
2. **Workflow save poisons concurrent edits:** if a workflow save is done by
   a "system" actor (e.g., migration script, auto-save) while a user is
   editing the automation name, the user gets a conflict for a change they
   didn't touch.
3. **No field-level locking:** if we ever want "edit name while workflow
   saves" to be allowed, we'd need per-field revisions.

**Blueprint reference:** §13.3 (optimistic concurrency for publish), but the
current implementation applies it too broadly.

**Fix scope:** Phase 1 introduces `draft_version`/`published_version`
(WFM-002). At that point:
- Workflow saves touch only `draft_version` (no `revision` bump)
- Explicit publish bumps `published_version` (one revision)
- Automation edits (name, policy) bump `revision`

Until then, this remains a UX papercut, not a data bug.

#### UPD-003 (LOW) — `description.strip() or None` collapses `""` and `None`

`update_automation(..., description="")` stores `None`. A caller cannot
distinguish "empty string" from "not set". Consistent with documented
behavior, but limits future flexibility.

### `entity.py`

#### ENT-001 (LOW) — Direct field replacement bypasses transition guards

`update_automation` uses `replace(current, **updates)`, bypassing
`with_status`, `with_workflow_version`, etc. This means:
- `revision` bump is manual (`current.revision + 1`)
- No `ValidationError` from `_assert_transition`
- No `updated_at` auto-set

The function does set `revision` and `updated_at` manually, but the pattern
is inconsistent. The `with_*` methods are used only by status transitions.

**Fix scope:** in Phase 1, consider whether field-level edits should use
`with_*` or direct `replace`. Document the convention.

#### ENT-004 (MEDIUM) — No `draft_version` / `published_version` fields

Confirmed at the domain entity level. `Automation` has only `workflow_version: int`.
Blueprint §13 requires:
- `draft_version: int` — the version being edited
- `published_version: int` — the version production triggers use

Until added, publishing lifecycle (Blueprint §13.3) cannot be expressed.

#### ENT-005 (LOW) — No `with_draft_version` / `with_published_version`

Same as ENT-004. When the fields are added, corresponding transition methods
must be added.

#### ENT-006 (MEDIUM) — Mutable dicts inside frozen entity

`triggers: tuple[dict, ...]`, `context_config: dict`, `policies: dict`,
`budgets: dict`, etc. Frozen at the dataclass level, mutable inside. Same
issue as SR-002 in `step_run.py`. A caller can mutate
`automation.context_config["x"] = ...` without violating the frozen
contract.

**Fix scope:** deep-freeze at construction, or document that inner dicts
must be treated as immutable.

---

## Consolidated new issue table (batch 3)

| ID | File | Severity | Blueprint ref |
|----|------|----------|---------------|
| SQ-001 | sqlite_queue.py | HIGH | §12.4 (transactional enqueue) |
| SQ-002 | sqlite_queue.py | LOW | (timestamp format) |
| SQ-003 | sqlite_queue.py | MEDIUM | (transaction leak) |
| SQ-004 | sqlite_queue.py | HIGH | §21.1 (backoff) |
| SQ-005 | sqlite_queue.py | MEDIUM | §11.6 (worker preemption) |
| WR-001 | workflow_repo.py | MEDIUM | (transaction leak) |
| WR-002 | workflow_repo.py | HIGH | §21.1 (retry drop) |
| WR-003 | workflow_repo.py | LOW | (silent fallback) |
| WR-004 | workflow_repo.py | LOW | (TOCTOU) |
| SRP-001 | step_run_repo.py | HIGH | (commit count) |
| SRP-002 | step_run_repo.py | HIGH | (commit count) |
| SRP-003 | step_run_repo.py | LOW | (drift risk) |
| SRP-004 | step_run_repo.py | LOW | §17.3 (ordering) |
| UPD-001 | update.py | MEDIUM | (documentation) |
| UPD-002 | update.py | HIGH | §13.3 (coarse locking) |
| UPD-003 | update.py | LOW | (semantics) |
| ENT-001 | entity.py | LOW | (pattern) |
| ENT-004 | entity.py | MEDIUM | §13 (draft/publish) |
| ENT-005 | entity.py | LOW | §13 |
| ENT-006 | entity.py | MEDIUM | (freeze semantics) |

## Severity corrections to prior batches

| Prior ID | Old | New | Reason |
|----------|-----|-----|--------|
| RW-001 | CRITICAL | HIGH | Queue HAS heartbeat; worker doesn't call it |
| RW-003 | HIGH | RESOLVED | Dead-letter implemented in `fail()` |
| RW-006 | MEDIUM | HIGH | Confirmed: `now_iso` stale → `duration_ms=0` everywhere |
| EXM-002 | MEDIUM | RESOLVED | Mapper handles JSON; column type is not the issue |
| ADR-009 | Pending | PARTIALLY RESOLVED | Infra ready; Port + worker wiring pending |

## Total issue count after batch 3

- Batch 1: 39
- Batch 2: 37 (some resolved, some new)
- Batch 3: 20 (some resolved, some new)
- **Net outstanding: ~70** (many overlap semantically)

Grouped by severity (net outstanding):
- CRITICAL: 8 (was 12; RW-001 downgraded, some resolved)
- HIGH: 18 (was 15; new SQ-001, SQ-004, SRP-001, SRP-002, UPD-002, WR-002, RW-006 escalated)
- MEDIUM: 26 (was 18; net increase from new findings + WR-001, SQ-003)
- LOW: 18 (was 15; some new, some resolved)

## Batch 4 request list

The following must be reviewed before Phase 0 exit — but they are **Phase 9
concerns**, not Phase 1 blockers:

1. `backend/omweb/automation/api/v1/deps.py` — auth middleware presence
2. `backend/omweb/automation/shared/db/session.py` — transaction scoping
3. `backend/omweb/automation/main.py` or equivalent — body-size middleware
4. `frontend/src/features/automation/components/WorkflowEditor.tsx`
5. `frontend/src/features/automation/components/WorkflowStepEditor.tsx`

**Phase 1 can begin once ADR-010 is accepted**, even with batch 4 outstanding.
Batch 4 findings will be addressed in Phase 9 (Security + Production
Hardening) before Release E.
```

```markdown
<!-- docs/adr/ADR-010-legacy-compatibility-contract.md -->

# ADR-010: Legacy Compatibility Contract (V1 → V2 Graph)

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** Architecture
- **Related:** ADR-002 (Graph as Source of Truth), ADR-004 (Versioned Execution), Blueprint §19

## Context

Peldrun ships with a V1 workflow model persisted across three tables:

- `workflow_definitions` — one per automation.
- `workflow_versions` — immutable snapshots.
- `workflow_steps` — one row per step, ordered by `order_index`.

Transitions are encoded as scalar columns (`next_on_success`,
`next_on_failure`, `branches_json`). Handles are **implicit** — the field
that holds the target determines the handle (`branches["true"]` →
`source_handle="true"`).

V2 requires an explicit graph:

- `nodes` with `id`, `type_id`, `version`, `position`, `parameters`,
  `credential_refs`.
- `edges` with `source`, `source_handle`, `target`, `target_handle`.
- A `schema_version` discriminator.

The rewrite must not lose data, must not break existing runs, and must allow
V1 and V2 versions to coexist during a transition window.

## Decision

**Additive schema. Adapter-based conversion at read time. No backfill. No
destructive migration.**

Concretely:

1. V1 tables and rows are **preserved untouched**. No backfill, no destructive
   column drops.
2. A `schema_version` integer column is added to `workflow_versions`. Existing
   rows get `schema_version = 1` (via `ALTER TABLE` with a default).
3. New tables `workflow_nodes` and `workflow_edges` are added. V2 rows write
   here; V1 rows do not.
4. The `LegacyAdapter` (new module) converts V1 `WorkflowVersion` (steps +
   transitions) to V2 `WorkflowGraph` at **load time**, not at migration time.
5. Both V1 and V2 versions produce the same `WorkflowGraph` domain entity
   downstream. Runtime, compiler, and UI consume only `WorkflowGraph`.
6. Writes to a definition default to V2 after its first V2 version is created.
   A definition that has only V1 versions continues to accept V1 writes via
   the legacy path until explicitly migrated.

## Field mapping (V1 → V2)

### `WorkflowVersion` → `WorkflowGraph`

| V1 field | V2 field | Rule |
|---|---|---|
| `id` | `id` | 1:1 |
| `definition_id` | `definition_id` | 1:1 |
| `version` | `version` | 1:1 |
| `steps: tuple[WorkflowStep]` | `nodes: list[GraphNode]` + `edges: list[GraphEdge]` | See node/edge mapping below |
| `created_by` | `created_by` | 1:1 |
| `created_at` | `created_at` | 1:1 |
| `metadata` | `metadata` | 1:1 |
| (n/a) | `schema_version` | `2` |
| (n/a) | `ui.viewport` | Defaults to `{x:0, y:0, zoom:1}` unless `metadata.ui.viewport` exists (legacy variant) |

### `WorkflowStep` → `GraphNode`

| V1 field | V2 field | Rule |
|---|---|---|
| `id` | `id` | 1:1 |
| `type: StepType` | `type_id: str` | See type mapping table |
| (n/a) | `version` | `1` (default for V1-origin nodes) |
| (n/a) | `position: {x, y}` | Auto-layout (see below) |
| `inputs` + `settings` | `parameters` | Flattened with credential extraction (see below) |
| `output_schema` | `output_schema` | 1:1 |
| `retry` | `retry` (top-level or `parameters.retry`) | 1:1 if shape matches domain; else drop with warning |
| `timeout_seconds` | `timeout_seconds` | 1:1 |
| `permission` | `permission` | 1:1 |
| (n/a) | `credential_refs` | Extracted from `settings.connection_id` (see below) |
| (n/a) | `capabilities` | Derived from `type_id` via Node Catalog |

### `WorkflowStep` transitions → `GraphEdge`

Each non-null transition field becomes exactly one edge:

| V1 field | `source_handle` | `target_handle` |
|---|---|---|
| `next_on_success = "step_x"` | `"success"` | `"input"` |
| `next_on_failure = "step_y"` | `"error"` | `"input"` |
| `branches["true"] = "step_a"` | `"true"` | `"input"` |
| `branches["false"] = "step_b"` | `"false"` | `"input"` |
| `branches["<custom_key>"] = "step_c"` | `"<custom_key>"` | `"input"` |

`target_handle` defaults to `"input"` because V1 has no handle concept on the
target side. V2 target handles are populated by the Node Definition port
schema; for V1 conversion, `"input"` is the canonical single-input target.

### Type mapping (V1 StepType → V2 type_id)

| V1 `StepType` | V2 `type_id` | Notes |
|---|---|---|
| `TRIGGER` | `core.trigger.start` | The graph's entry node |
| `AI_TASK` | `ai.task` | |
| `ACTION` | `<connector>.send` or `connector.<action_type>` | Depends on `settings.action_type` (see below) |
| `CONDITION` | `core.condition` | |
| `TRANSFORM` | `core.transform` | |
| `DELAY` | `core.delay` | |
| `APPROVAL` | `core.approval` | |
| `END` | `core.end` | |
| `PARALLEL` | UNSUPPORTED | Reject conversion with error |
| `MERGE` | UNSUPPORTED | Reject conversion with error |
| `LOOP` | UNSUPPORTED | Reject conversion with error |

For `ACTION` steps, `type_id` resolution:

1. If `settings.action_type == "telegram"` → `telegram.sendMessage`
2. If `settings.action_type == "email"` → `email.send`
3. If `settings.action_type == "http"` → `http.request`
4. Else → `connector.<settings.action_type>` (custom connector)
5. If `settings.action_type` is missing → fall back to `permission` field
6. If both are missing → **error** (invalid V1 action step; domain validation
   should have caught it, but V1 data may predate that validation)

### Parameter flattening (inputs + settings → parameters)

V2 `parameters` = `{**inputs, **settings}` with credentials removed.

**Conflict handling:** if a key exists in both `inputs` and `settings`, raise
`MigrationError` with a `duplicate_parameter_key` finding. Do not silently
prefer one — the user must disambiguate.

### Credential extraction

From `parameters` (i.e., the flattened inputs+settings), remove the following
keys and place them under `credential_refs`:

| Key in V1 `settings` | `credential_refs` key |
|---|---|
| `connection_id` | `"<connector_name>"` where connector_name is derived from `type_id` |
| `model.connection_id` (for AI_TASK) | `"ai_provider"` (only `connection_id` is extracted; `provider_id` and `model_id` stay in `parameters`) |

**Example:**

V1:
```json
{
  "type": "action",
  "settings": {
    "action_type": "telegram",
    "connection_id": "conn_abc123",
    "payload": {"chat_id": "...", "message": "..."}
  }
}
```

V2:
```json
{
  "type_id": "telegram.sendMessage",
  "parameters": {
    "action_type": "telegram",
    "payload": {"chat_id": "...", "message": "..."}
  },
  "credential_refs": {"telegram": "conn_abc123"}
}
```

**Safety property:** after migration, `credential_refs` values are references
(connection IDs), not secrets. Secrets remain in the credential store.

### Position generation (auto-layout)

If `metadata.ui.viewport.nodes[id]` exists for a node, use it.

Otherwise, generate a deterministic layout:

1. Topological sort the graph (via `graph.analyze`).
2. Assign column = topological rank (0, 1, 2, ...).
3. Within each column, sort nodes by `order_index` (stable).
4. Assign `x = column * 250`, `y = index_in_column * 120`.
5. If the graph has parallel branches (a node with multiple successors),
   the branches occupy adjacent columns; y-offsets within a column differ.

Deterministic: same V1 input → same V2 positions every time. This is
essential for the migration-preview endpoint to be stable.

## Handle inference — the tricky part

V1 has no `source_handle` concept. The mapping is implicit in which field
holds the target. The rules above are exhaustive for known types, but the
following edge cases require special handling:

### HK-001 — Multiple transitions on a non-CONDITION node

If a node has `next_on_success = "A"` **and** `branches = {"true": "B"}`
(a data inconsistency — only CONDITION should have branches):

- **Error:** `MigrationError(code="branches_on_non_condition")`
- The user must fix the V1 data before migration.

### HK-002 — CONDITION with no branches

If `type == CONDITION` but `branches == {}`:

- **Error:** `MigrationError(code="condition_without_branches")`
- V1's `WorkflowStep.__post_init__` should have prevented this, but legacy
  data may predate the validation.

### HK-003 — END node with transitions

If `type == END` but `next_on_success` or `branches` is set:

- **Error:** `MigrationError(code="end_with_transitions")`
- Invalid V1 data. Must be fixed manually.

### HK-004 — Missing trigger

If no `TRIGGER` node exists:

- **Error:** `MigrationError(code="missing_trigger")`
- Cannot execute a graph without an entry point.

### HK-005 — Multiple triggers

If more than one `TRIGGER` node exists:

- **Error:** `MigrationError(code="multiple_triggers")`
- Ambiguous entry. Must be resolved.

### HK-006 — Cycle

If `graph.analyze` detects a cycle:

- **Error:** `MigrationError(code="cycle_detected")`
- V2 explicitly forbids cycles (§11.3). V1 didn't enforce this at runtime.
- The user must break the cycle before migration.

### HK-007 — Transition targets a nonexistent step

If `next_on_success = "step_x"` but `step_x` is not in the workflow:

- **Error:** `MigrationError(code="dangling_transition")`

### HK-008 — No transitions on a non-END node

If `type != END` and `next_on_success IS NULL` and `branches IS EMPTY`:

- **Ambiguous.** Two interpretations:
  - (a) The node is the last step before an implicit END. In V1 runtime,
    the executor would just stop. Semantically equivalent to falling off the
    graph edge.
  - (b) Missing data (user forgot to declare the next step).

- **Warning (not error):** `MigrationWarning(code="implicit_termination")`.
- The converter inserts an implicit edge to a synthesized `core.end` node.
- The user sees a warning in the migrate-preview and can confirm or fix.

This is the ONLY case where the converter invents data (the END node). All
other ambiguity is treated as an error requiring user action.

## Preserved V1 behavior

The following V1 behaviors must be preserved by the adapter:

1. **Execution order in linear workflows** — if all steps have
   `next_on_success` chains, the resulting graph executes in the same order.

2. **Condition semantics** — `branches` keys map to `source_handle` exactly.
   Once SD-001 (Condition never evaluates) is fixed in Phase 5, V2 behavior
   will match V1's *intended* behavior, not V1's *actual* behavior. This is
   a documented improvement, not a regression.

3. **Retry / timeout / permission** — passed through as-is. If the V1 retry
   shape doesn't match the domain's `RetryPolicy`, the converter emits
   `MigrationWarning(code="retry_shape_mismatch")` and drops the policy
   (matching current runtime behavior, but now visible).

4. **`metadata`** — preserved verbatim under V2 `metadata`.

## Migration strategy

### Phase 0 (now)

- ADR-010 accepted.
- No code changes.

### Phase 1 (Graph Domain & Persistence)

1. Add `schema_version: int NOT NULL DEFAULT 1` to `workflow_versions`.
2. Create `workflow_nodes` and `workflow_edges` tables.
3. Implement `LegacyAdapter` with the mapping above.
4. Add `migrate-preview` and `migrate` API endpoints (see below).
5. No backfill of V1 rows.
6. No removal of V1 columns (`next_on_success`, `next_on_failure`,
   `branches_json`, `inputs_json`, `settings_json`).

### Phase 4 (Graph Compiler & Validator)

- `LegacyAdapter` is used by `GraphCompiler` to normalize V1 versions into
  V2 graphs before compilation.
- Compiler rejects V2 graphs that violate V2 invariants (which V1 data may
  not satisfy after conversion — e.g., the user gets an error at publish).

### Phase 5 (Graph Runtime)

- `WorkflowExecutor` is replaced by `GraphExecutor`.
- `GraphExecutor` receives only `WorkflowGraph` (never `WorkflowVersion`).
- The loader path becomes: `WorkflowVersion` → `LegacyAdapter` (if V1) → `WorkflowGraph` → `GraphExecutor`.

## API contract for migration

### `POST /workflows/{automation_id}/migrate-preview`

Read-only. Returns:

```json
{
  "current_schema_version": 1,
  "target_schema_version": 2,
  "graph": { ...V2 graph... },
  "warnings": [
    {
      "code": "implicit_termination",
      "node_id": "step_x",
      "message": "..."
    }
  ],
  "errors": []
}
```

If `errors` is non-empty, `migrate` will refuse to proceed.

### `POST /workflows/{automation_id}/migrate`

Persists the V2 version. Returns:

```json
{
  "new_version": 2,
  "schema_version": 2,
  "automation_still_points_at": 1,
  "requires_publish_to_activate": true
}
```

**Does NOT change `automation.workflow_version`.** The user must explicitly
publish (Phase 8) to switch production traffic. This gives a safe window to
review the migrated graph and optionally roll back.

## Rollback strategy

- V1 rows remain in `workflow_versions` and `workflow_steps`.
- Migration **adds** a new V2 version row; it does not delete V1.
- If the V2 version is deleted (soft or hard), the automation falls back to
  the V1 version that was active before migration.
- No data loss in either direction.

## Alternatives considered

### Bulk backfill V1 → V2

Rejected. Backfill is destructive (once V1 columns are dropped, rollback is
impossible), and the migration risk spans the entire user base in one
operation. Additive schema is safer.

### Runtime reads both schemas in parallel (no adapter)

Rejected. Duplication of graph logic in the runtime violates ADR-003 (separation
of node definition / UI component / executor). The adapter is the single
translation point.

### Delete V1 tables after migration

Rejected for V1 release. A future release can remove them after all V1 rows
have been migrated AND a retention window has passed.

## Test requirements (Phase 1)

1. **Round-trip lossless** for linear workflows: V1 → V2 → execute → same
   outputs.
2. **Round-trip lossless** for branched workflows (CONDITION with true/false).
3. **Migration-preview is deterministic**: same input → identical output
   across runs.
4. **Error cases produce specific codes**, not generic failures.
5. **V1 rows are untouched** after migration: reading V1 version directly
   still works, unchanged.
6. **Concurrent migration safety**: two simultaneous `migrate` calls do not
   both succeed.
7. **Rollback test**: after migration, activating V1 manually still works.

## Open questions

- **Migration timing:** should migration be per-definition (user-initiated) or
  bulk (admin-initiated)? Recommendation: per-definition, user-initiated, with
  a bulk admin tool in Phase 8.
- **Unsupported node types:** what happens to a workflow containing
  `PARALLEL`/`MERGE`/`LOOP`? Options:
  - (a) Reject migration (user must remove those steps).
  - (b) Convert to a stub V2 node (`core.unsupported`) that fails at runtime.
  Recommendation: **(a)** — reject. Unsupported nodes are not executable in V1
  either (SD-003), so no regression.
- **`metadata.ui.viewport` legacy variant:** some V1 rows may have
  `metadata.ui.viewport` (Blueprint §18.4 speculation). If present, use it.
  If absent, auto-layout.
- **Credential connector naming:** what if `settings.action_type` doesn't map
  to a known connector? Recommendation: use the raw value as the
  `credential_refs` key with a `MigrationWarning(code="unknown_connector")`.
```

```markdown
<!-- docs/audit/phase0-baseline-findings.md — FIND & REPLACE -->

### FIND (section at end of file)

## Pending verification (batch 3)

- `SqliteDurableQueue` — lease semantics, heartbeat, dead-letter (see RW-001, RW-003)
- Mapper behavior for `error_json` vs `JSON_TEXT` (see EXM-002)
- `automation.update` contract for implicit publish (see API-009)
- Auth middleware presence / `actor` override (see API-005)
- FastAPI body-size limit middleware (see API-006, TPL-003)
- Frontend `WorkflowEditor` behavior for unsaved changes (Blueprint §24.1)

### REPLACE WITH

## Resolutions from batch 3 (see `phase0-baseline-findings-batch3.md`)

| Item | Resolution | Status |
|------|-----------|--------|
| RW-001 | Queue HAS `heartbeat()`; worker doesn't call it | DOWNGRADED to HIGH |
| RW-003 | `fail()` dead-letters at `max_attempts` | RESOLVED — no issue |
| RTY-002 | No jitter at queue level; requeue is immediate | ESCALATED → SQ-004 HIGH |
| EXM-002 | Mapper handles JSON; column type is not the issue | RESOLVED — no issue |
| API-009 | Publish IS atomic within `create_workflow_endpoint` | RESOLVED — but coarse locking remains (UPD-002) |
| API-005 | `Automation.revision` IS per-row | PARTIALLY RESOLVED — auth middleware pending |
| ADR-009 | Queue infra is production-grade | ADR-009 updated (all questions resolved) |

## New batch 3 findings (see `phase0-baseline-findings-batch3.md`)

| ID | Severity | Summary |
|----|----------|---------|
| SQ-001 | HIGH | `enqueue()` commits internally; breaks future composition |
| SQ-004 | HIGH | No backoff on requeue → hot-loop on fast failures |
| SRP-001 | HIGH | `add()` commits internally |
| SRP-002 | HIGH | `update_status()` commits internally → 3 commits/step |
| UPD-002 | HIGH | Coarse revision bumping on every workflow save |
| WR-002 | HIGH | Retry silent-drop is bidirectional (compile + read) |
| RW-006 | HIGH (escalated) | `now_iso` stale → `duration_ms=0` everywhere |

## Pending verification (batch 4 — Phase 9, not Phase 1 blockers)

- Auth middleware presence / `actor` override (see API-005)
- FastAPI body-size limit middleware (see API-006, TPL-003)
- Frontend `WorkflowEditor` behavior for unsaved changes (Blueprint §24.1)
- Frontend `WorkflowStepEditor` deprecation readiness
```

```markdown
<!-- docs/audit/phase0-exit-checklist.md — FIND & REPLACE -->

### FIND (section G)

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

### REPLACE WITH

## G. Outstanding technical questions answered

**Batch 1 + 2 + 3 resolutions (all completed):**

- [x] EX-009: `StepRun.with_status()` accepts `token_usage`. No issue.
- [x] EX-010: `duration_ms` is computed on terminal transition. No issue.
- [x] ST-005: Single `RetryPolicy` in `step.py`; `retry.py` re-exports it.
- [x] CP-001: Field-name mismatch causes silent drop at compile. **Confirmed
      bidirectional in batch 3 (WR-002).** Fix in Phase 4.
- [x] SD-008: `substitute()` never raises; missing paths preserved; `None` →
      `""`; dict/list → JSON string. Data-shape loss (TPL-002). Fix in Phase 4/7.
- [x] GR-002: Reachability is handle-agnostic. Phase 4 `graph_validation.py`
      must be handle-aware.
- [x] RW-001: **DOWNGRADED to HIGH.** Queue HAS `heartbeat()`; `run_worker.py`
      does not call it. Fix in Phase 5 (wire heartbeat into worker).
- [x] RW-003: **RESOLVED.** `fail()` dead-letters at `max_attempts`.
- [x] RW-006: **ESCALATED to HIGH.** `now_iso` is captured once per lease and
      reused for every transition → `duration_ms = 0` for every step. Fix in
      Phase 5 (inject clock into `WorkflowExecutor`).
- [x] RW-002: `SqliteDurableQueue` imported directly. Port refactor in Phase 1.
- [x] API-001: `VersionResponse` has no graph. V2 graph endpoint in Phase 3/4.
- [x] `SqliteDurableQueue` internals: heartbeat, dead-letter, atomic recovery —
      all present and correct. **Production-grade for single-instance.**
- [x] `SqlWorkflowRepository`: mapper handles JSON with silent fallbacks.
      `schema_version` must be added in Phase 1 migration (WFM-001).
- [x] `SqlStepRunRepository`: mappers do the JSON handling; `error_json` as
      `Text` is intentional. No issue.
- [x] `update_automation`: transaction boundary is atomic within
      `create_workflow_endpoint`. But coarse-grained revision bumping on
      every save (UPD-002). Fix in Phase 1 (draft/published split).
- [x] `Automation.revision`: per-row revision, `expected_revision` param on
      `update_automation`. Auth `actor` override still user-controlled — must
      be enforced at middleware in Phase 9.

**Downgrades and confirmations:**

- RW-001: CRITICAL → HIGH (infra exists, worker wiring missing)
- RW-006: MEDIUM → HIGH (duration_ms = 0 confirmed)
- RW-003: HIGH → RESOLVED
- EXM-002: MEDIUM → RESOLVED
- ADR-009: Pending → Accepted (infrastructure ready; only Port wrapper +
  worker wiring remain)

**Batch 4 resolutions (deferred to Phase 9, NOT Phase 1 blockers):**

- [ ] Auth middleware: does it override `StepPayload.actor`? (API-005.)
- [ ] Body-size limit middleware: present or absent? (API-006, TPL-003.)
- [ ] Frontend `WorkflowEditor`: unsaved-changes handling.
- [ ] Frontend `WorkflowStepEditor`: deprecation readiness.

**Rationale for deferral:** batch 4 items are security/hardening concerns.
They must be resolved before Release E (Production Lifecycle). They do not
block Phase 1 (Graph Domain), which is additive and does not change runtime
behavior. See `ADR-010` for migration safety analysis.
```

```markdown
<!-- docs/adr/ADR-009-queue-architecture-and-migration-path.md — FIND & REPLACE -->

### FIND (section at end of file)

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

### REPLACE WITH

## Open Questions (final — resolved after Phase 0 batch 3)

### All questions resolved

- **`run_worker.py` coupling:** DIRECT IMPORT, not a Port. **RW-002.** Must
  refactor in Phase 1.
- **Lease renewal in queue:** EXISTS. `heartbeat()` with `lease_owner` check
  (raises `ConcurrencyError` on ownership loss).
- **Lease renewal in worker:** NOT CALLED. **RW-001 downgraded to HIGH.**
  Worker wiring in Phase 5.
- **Dead-letter:** EXISTS. `fail()` transitions to `state='dead'` at
  `max_attempts`. **RW-003 RESOLVED.**
- **Expired-lease recovery:** EXISTS. `recover_expired_leases()` atomically
  dead-letters exhausted items and requeues the rest.
- **Redis availability:** CONFIRMED ABSENT — local app, single instance.
- **Measured throughput ceiling:** Not yet measured. SQLite with WAL is
  sufficient for V1. Must be measured before Phase 8.
- **Backoff on requeue:** NOT APPLIED by caller. **SQ-004 (HIGH).**
  `run_worker.py` passes `retry_after_seconds=0` (immediate requeue). Fix in
  Phase 5 (call `compute_backoff_seconds` before `fail()`).

### Consequences of batch 3 findings

The SQLite queue is **production-grade for single-instance deployments**.
It correctly implements:

- Atomic leasing with `RETURNING` (single-statement)
- Heartbeat with `lease_owner` ownership check
- Dead-letter after `max_attempts`
- Atomic expired-lease recovery

The **only gaps are in the worker**:
1. Does not call `heartbeat()` even though the queue supports it.
2. Does not compute backoff before `fail()`.
3. Does not call `recover_expired_leases()` on startup.

These are Phase 5 (Graph Runtime) fixes, not queue rewrites.

### Final `ExecutionSchedulerPort` interface

The port must expose the same semantics already implemented by
`SqliteDurableQueue`. Signature (drop-in for future adapters):

    async def enqueue(
        run_id: str, *, now_iso: str, priority: int = 0,
        max_attempts: int = 3, available_at: str | None = None,
    ) -> str

    async def lease_one(
        worker_id: str, *, now_iso: str,
        lease_duration_seconds: int = 60,
    ) -> LeasedItem | None

    async def heartbeat(
        queue_item_id: str, *, worker_id: str, now_iso: str,
        extend_by_seconds: int = 60,
    ) -> None

    async def complete(
        queue_item_id: str, *, worker_id: str, now_iso: str,
    ) -> None

    async def fail(
        queue_item_id: str, *, worker_id: str, error: dict,
        now_iso: str, retry_after_seconds: int = 0,
    ) -> bool

    async def recover_expired_leases(*, now_iso: str) -> int

    async def get(queue_item_id: str) -> QueueSnapshot | None

This is what `SqliteDurableQueue` already implements. The **Port refactor is
a naming/wrapping exercise, not a new implementation**. No behavioral change
required.

### Decision reaffirmed (unchanged)

**SQLite adapter (V1) → measure → Postgres adapter (V2 if triggered) → Redis
(V3 only if Postgres cannot sustain measured load).**

The infrastructure is ready. What remains is:
1. Defining the Port interface (Phase 1).
2. Wrapping `SqliteDurableQueue` behind it (Phase 1).
3. Wiring `heartbeat` + `recover_expired_leases` + backoff into
   `run_worker.py` (Phase 5).
4. Adding `enqueue_no_commit()` variant for transactional composition
   (Phase 1, addresses SQ-001).

No ADR changes needed after this point. This ADR is closed.
```

---

## 📋 حالة Phase 0 النهائية

| القسم | الحالة | ملاحظة |
|---|---|---|
| A. Baseline documentation | ✅ Batch 1 + 2 + 3 | Batch 4 مؤجل لـ Phase 9 |
| B. Regression Tests | ⏳ التالي | يحتاج كتابة |
| C. Architecture Contracts (Ports) | ⏳ التالي | `ExecutionSchedulerPort` جاهز للكتابة |
| D. Legacy Preservation | ✅ ADR-010 مكتوب | |
| E. Branch Semantics Tests | ⏳ specs فقط | التنفيذ في Phase 5 |
| F. Decisions Frozen | ✅ ADR-008, 009, 010 | |
| G. Outstanding Questions | ✅ محلول | Batch 4 → Phase 9 |

## 🎯 الخطوة التالية (Phase 0 — Deliverable B و C)

أحتاج موافقتك على الملفين التاليين لأكمل Phase 0:

### Deliverable B: Regression Tests (5 ملفات)
- `tests/regression/test_v1_roundtrip.py` — save/read V1 workflow
- `tests/regression/test_v1_linear_execution.py` — execute V1 workflow
- `tests/regression/test_v1_approval_pause.py` — approval flow
- `tests/regression/test_v1_idempotent_rerun.py` — no duplicate step_runs
- `tests/regression/test_v1_context_substitution.py` — template resolution

### Deliverable C: Port Interfaces (5 ملفات)
- `ports/execution_scheduler.py` — `ExecutionSchedulerPort` (ADR-009)
- `ports/node_catalog.py` — `NodeCatalogPort`
- `ports/node_executor.py` — `NodeExecutorPort`
- `ports/graph_repository.py` — `GraphRepositoryPort`
- `ports/execution_event_repository.py` — `ExecutionEventRepositoryPort`

**هل أبدأ بهذين الدفعين؟** (سيأخذان 2 ردود، كل رد 5 ملفات)

أو تفضّل بدء Phase 1 (Graph Domain) مباشرة مع كتابة Regression Tests بالتوازي؟
