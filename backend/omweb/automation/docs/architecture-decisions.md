<!-- docs/architecture-decisions.md -->

# Architecture Decision Records

This file records significant architectural decisions made during
the PELDRUN Automation build, in reverse chronological order (newest
first). Each ADR states the problem, the options considered, the
decision, and the consequences.

The goal is to make the reasoning recoverable. Six months from now,
a maintainer should be able to read an ADR and understand why a
particular pattern exists without having to reverse-engineer it
from the code.

**Status values**:
- **Accepted** -- current practice; contributors must follow.
- **Superseded** -- replaced by a later ADR.
- **Deprecated** -- still in code but should not be extended.

---

## ADR-003: `docs/incidents/` as a permanent project directory

**Status**: Accepted (2026-12-02)

### Context

During Phase 2E, four bugs were found in the ORM/mapper layer:

1. `description` missing from `AutomationModel` while the mapper
   referenced it.
2. `created_by` missing from `AutomationVersionModel` while the
   mapper referenced it.
3. Generated migrations inherited a mislabeled header comment from
   `script.py.mako`.
4. `env.py` swallowed real `ImportError` exceptions with
   `except ImportError: pass`, hiding schema-loading failures.

All four were caught before reaching production. Without a written
record, the process rules that produced those catches (round-trip
tests, manual migration review, "no silent except") would be
forgotten as soon as the team moves on to Phase 3.

### Decision

`docs/incidents/` is a permanent directory. Every non-trivial bug
found during development or (in the future) in production is
recorded as a dated incident file. Each incident file MUST contain:

- **Symptom** -- what was observed.
- **Caught by** -- which test, review, or tool surfaced it.
- **Root cause** -- why it happened.
- **Fix** -- how it was resolved.
- **Pattern** -- a short label for the class of bug (e.g.,
  "model <-> mapper drift").

Incident files are append-only. They are never deleted, only
cross-referenced from future incidents.

### Consequences

**Positive**:
- Process rules extracted from incidents become organizational
  memory.
- New contributors learn from past mistakes faster.
- A pattern that repeats across incidents (e.g., "mapper writes
  field that model lacks") becomes visible as a systemic problem
  requiring a systemic solution.

**Negative**:
- Slight documentation overhead per bug (~15 minutes per incident).
- Risk of the directory becoming noise if only trivial bugs are
  logged -- contributors must exercise judgment.

### Related

- `docs/incidents/phase2e.md` -- the incident file that motivated
  this ADR.

---

## ADR-002: Repository Ports live under `ports/`

**Status**: Accepted (2026-12-02)

### Context

The v2.0 plan document lists "Repository Interfaces" as a task in
Phase 2, but does not name files. The v3.0 report's tree sketch
places them under `adapters/persistence/repositories/` implicitly.

Under Hexagonal Architecture (also mandated by the plan, v2.0 §4),
application use cases must depend on **protocols**, not on concrete
adapters. If the protocol lives next to its adapter, the boundary
is blurred -- nothing prevents an application module from
accidentally importing the adapter.

### Decision

All Repository protocol definitions live under `ports/`:

- `ports/automation_repository.py` -- `AutomationRepository`
- `ports/run_repository.py` -- `RunRepository`
- `ports/step_run_repository.py` -- `StepRunRepository`

The concrete SQLAlchemy implementations live under
`adapters/persistence/repositories/`. Use cases import from
`ports.*` only. The build enforces this via `import-linter` (Phase
16, once wired): `application/` and `domain/` may not import from
`adapters/`.

### Consequences

**Positive**:
- The dependency direction is visible from directory structure:
  `application/` -> `ports/` -> `adapters/` (implements).
- Test fakes can be substituted for ports without touching any
  repository code.
- Adding a second persistence backend later (e.g., Postgres) is a
  matter of writing a new adapter -- the protocol is the contract.

**Negative**:
- Two files per repository instead of one (protocol + adapter).
  This is the standard Hexagonal trade-off and is worth it.

### Related

- ADR-001 -- persistence mappers (also splits a concern that could
  have lived inline in repositories).

---

## ADR-001: Separate persistence mapper layer

**Status**: Accepted (2026-12-02)

### Context

Three layers are involved in persistence:

1. **Domain entities** (`domain/*/**.py`) -- pure Python, no
   SQLAlchemy imports, frozen dataclasses with `__post_init__`
   validation. This purity is a hard requirement: the plan mandates
   Hexagonal Architecture, and domain purity is what makes the
   entire application testable without a database.

2. **ORM models** (`adapters/persistence/models/*.py`) -- SQLAlchemy
   declarative classes. They must be shaped for query efficiency
   (JSON columns, index-friendly column types, FK constraints).
   Their layout often differs from the domain shape: nested dicts
   become JSON TEXT, enums become strings, tuples become ordered
   rows.

3. **Repositories** (`adapters/persistence/repositories/*.py`) --
   orchestrate reads/writes, own transaction boundaries.

Without a mapper layer, the translation between (1) and (2) has to
happen somewhere. Three options were considered:

**Option A** -- Domain entities import SQLAlchemy. Rejected: breaks
domain purity, forces every domain test to spin up SQLAlchemy.

**Option B** -- Translation inlined inside each repository method.
Rejected: violates SRP. A single `add` method would then contain
row-building, JSON serialisation, and transaction logic. Testing
"does the mapping preserve every field?" becomes impossible in
isolation -- it requires a DB.

**Option C** -- Dedicated mappers as pure functions. Chosen.

### Decision

`adapters/persistence/mappers/` contains one module per bounded
context:

- `automation_mapper.py` -- `Automation` <-> `AutomationModel`
- `automation_version_mapper.py` -- `AutomationVersion` <-> row
- `workflow_mapper.py` -- `WorkflowDefinition` / `Version` / `Step`
- `run_mapper.py` -- `Run` <-> `RunModel`
- `step_run_mapper.py` -- `StepRun` <-> `RunStepModel`

Each mapper exposes a pair of pure functions:
`X_to_domain(orm)` and `X_to_orm(domain)`. They are pure in the
mathematical sense: no DB session, no I/O, no logging side effects.
The repository is responsible for `session.add()` / `session.merge()`
and for commit boundaries.

Every mapper ships with a round-trip test in
`tests/unit/test_mappers_*.py` that asserts field-by-field
equivalence through `domain -> orm -> domain`. The `test_orm_has_*`
tests additionally assert via `hasattr` that the mapper references
no column the model does not declare.

### Consequences

**Positive**:
- The two mapper bugs caught in Phase 2E (`description`,
  `created_by`) were caught by round-trip tests, not by production.
  Without the mappers as a separate testable unit, this class of
  bug is invisible until INSERT time.
- JSON serialisation is centralised: every column that stores JSON
  uses the same canonical form (`sort_keys=True`,
  `separators=(",", ":")`). This makes the diff view byte-stable
  across writers.
- Domain entities remain importable without SQLAlchemy -- a
  property several future test suites (replay, scenario
  simulation, LLM evals) will rely on.

**Negative**:
- Two extra function calls per read/write. Negligible against
  SQLite's per-query overhead (~50us).
- Slightly more code than the inline alternative. The
  round-trip tests are the justification: they catch the class of
  bug that inline translation silently ships.

### Rules for future mappers

1. **Mapper is a pure function module.** No classes, no state, no
   session parameter.
2. **Round-trip test is mandatory.** Every mapper module MUST ship
   with a matching `test_mappers_*.py` class that walks every
   field.
3. **`test_orm_has_*` is mandatory.** It catches the "mapper
   references a column the model doesn't have" class of bug --
   the exact class that hit `description` and `created_by`.
4. **Canonical JSON is the same everywhere.** Use the shared
   `_dump_json` / `_load_json` helpers. Do not invent a new
   serialisation scheme per mapper.

### Related

- `docs/incidents/phase2e.md` -- the two mapper bugs that
  motivated this rule.
- `tests/unit/test_mappers_roundtrip.py`,
  `tests/unit/test_mappers_workflow.py`,
  `tests/unit/test_mappers_execution.py`.

---

## ADR-004 (reserved for future use)
# Phase 4 Incident Log

## Scope

Phase 4 delivers the Workflow Engine: the `ModelGateway` port and
its `PeldrunModelGateway` adapter, the `StepDispatcher`, and the
`WorkflowExecutor` integration. This log records:

- Assumptions made during development and their verification status.
- Design decisions with rationale.
- Known gaps deferred to later phases.
- Bugs discovered and fixed during the phase.

## Verified Assumptions

### `LLMRequest` and its sub-models

Confirmed in `backend/peldrun/llm/request.py`:

- Required fields: `provider_id`, `model_id`, `messages`, `connection`.
- Optional fields used by the gateway: `system_prompt`, `generation`,
  `reasoning`, `response_format`.
- `GenerationConfig.max_output_tokens` is the canonical output cap.
- `ResponseFormat` declares `kind`, `schema` (with `schema_` alias),
  `name`, `strict`, and enables `populate_by_name=True` so either
  spelling works.

### `ConnectionContext` fields

Confirmed via `config_rtr._discover_via_adapter` and
`config_rtr._discover_via_external_package`:

- `connection_id`, `provider_id`, `base_url`, `api_key`, `timeout`,
  `extra_params`.

### `ProviderError` taxonomy

Confirmed in `backend/peldrun/llm/errors.py`:

- `ProviderAuthError` has subclass `ProviderPermissionError`.
- `ProviderRateLimitError` carries `retry_after_seconds`.
- `ProviderQuotaExceededError` is a **direct** `ProviderError`
  subclass — **NOT** a `ProviderRateLimitError` subclass.
- `ProviderTimeoutError` carries `phase`.
- `ProviderUnavailableError` has subclass `ProviderConnectionError`.
- `ProviderInvalidRequestError` has subclass
  `ProviderContextLengthError`.
- `is_cancellation(exc)` is available as a helper.

### Vault structure

Confirmed in `backend/omweb/routers/config_rtr.py`:

- Five families: `cloud_vault[]`, `custom_endpoints[]`,
  `provider_connections[]`, `lmstudio_vault`, `ollama_vault`.
- `load_vault_from_disk`, `get_provider_connection`, and
  `get_active_connection_for_package` exist as helpers.
- Package `_peldrun_plugin` descriptor shape used by discovery is
  reproducible without duplication (see
  `VaultResolver._build_package_entry`).

## Pending Assumptions

### `StepRun.with_status` accepts `token_usage`

The Phase 4 executor writes:

```python
succeeded = running.with_status(
    StepRunStatus.SUCCEEDED,
    now_iso=now_iso,
    output_payload=output_payload,
    token_usage=token_usage,
)


## ADR-005: Explicit flush order without `relationship()`

**Status**: Accepted (2026-12-02)

### Context

During Phase 3 e2e testing, seeding a workflow with one version
and one step failed:

    sqlite3.IntegrityError: FOREIGN KEY constraint failed
    [SQL: INSERT INTO workflow_steps (... workflow_version_id ...)]

Root cause: SQLAlchemy's unit of work did not order the INSERT
into ``workflow_versions`` before the INSERT into
``workflow_steps``. Without an explicit ``relationship()``
declaration, the FK dependency graph between these two models is
only visible to SQLAlchemy through the FK constraint, not through
mapper-level introspection -- and in async sessions the unit of
work does not reliably infer insert order across such a gap.

### Decision

ORM models do NOT declare ``relationship()``. Every multi-entity
insert MUST explicitly ``await session.flush()`` between the
parent add and the child add, in FK order.

### Why not declare `relationship()`?

Four reasons, in order of weight:

1. **Domain purity.** Declaring ``relationship()`` pulls the ORM
   into the domain entity's mental model: queries traverse the
   relationship, and lazy loading becomes possible -- which
   silently introduces N+1 patterns that are invisible until
   production load.

2. **No cross-aggregate reads.** The plan (v2.0 §4) requires that
   use cases load aggregates explicitly. A ``WorkflowVersion`` is
   loaded via ``WorkflowLoader``; it does not reach back through
   ``version.definition.automation`` to touch other aggregates.

3. **Explicit > implicit.** A flush order bug is caught immediately
   by a test failure (as this incident demonstrates). A lazy
   loading N+1 pattern is caught in production at 3 AM. Explicit
   flush is louder.

4. **Async safety.** ``relationship(lazy="selectin")`` forces an
   extra query on every load; ``relationship(lazy="raise")``
   forces every caller to declare ``selectinload(...)``. Both are
   acceptable but both add code the mapper layer already replaces
   with explicit queries.

### Consequences

**Positive**:
- Zero possibility of N+1 queries by construction.
- Every load path is explicit in the repository.
- Aggregate boundaries are enforced structurally, not by
  convention.

**Negative**:
- Every multi-entity insert must be split by ``flush()``.
- Test seeds grow by one ``await sess.flush()`` per FK hop.
- New contributors must learn: "no relationship(), flush
  manually."

### Mitigation

- Test seeds for multi-entity inserts document the ``flush()``
  call inline (see ``tests/e2e/test_end_to_end.py::
  _seed_automation_and_workflow``).
- The pattern is small and consistent: parent add → flush →
  child add → commit.

### Related

- ADR-001 (mappers) -- same reasoning: explicit > implicit.
- ADR-002 (ports) -- same reasoning: boundaries are structural.


# Phase 5 Incident Log

## Scope

Phase 5 delivers the Scheduler: the `Scheduler` port, the
`SqliteScheduler` adapter, the `dispatch_due_schedules` intake use
case, and the `SchedulerWorker` background loop. This log records
the design decisions and the two bugs fixed during the phase.

## Verified Assumptions

- `AutomationStatus.ENABLED` exists (from `test_domain_automation.py`,
  confirmed in `domain/automation/entity.py`).
- `create_run(..., trigger_kind="schedule", scheduled_for=...)` is
  the intended contract (Phase 3 `test_create_run.py`).
- `croniter 2.0.7` and `zoneinfo` cover our cron + DST needs.
- `RevisionMixin` supplies the `revision` column that
  `automations` and `schedules` both need (from `shared/db/base.py`).

## Design Decisions

### D-1: Session-per-pass in `SchedulerWorker`

Every `run_once` opens a fresh session, performs claim + create +
complete in one transaction, and commits at exit. A crash between
the three steps rolls back the whole pass: the claim is reverted,
the Run does not exist, `next_fire_at` is unchanged. Idempotency
keys make retry safe.

Rationale: the alternative -- three sessions with claim expiry --
adds a recovery worker and a timeout scanner for a benefit that
only materializes on multi-worker deployments (out of scope here).

### D-2: Misfire policy lives in the use case, not the adapter

`claim_due_schedules` returns one `ScheduledRunRequest` per due
schedule, carrying `misfire_policy` and `max_catch_up` as plain
data. `dispatch_due_schedules` interprets them. Rationale: cron
math and SQL belong in the adapter; policy decisions belong where
they can be tested without a database.

### D-3: `next_fire_at` is the source of truth

No `last_run_at` column on schedules. `complete_fire` sets
`last_fire_at = now_iso` and `next_fire_at = next slot`. The
intake use case derives "did we miss slots?" by comparing
`next_fire_at` against `now_iso` at claim time.

### D-4: Timezone-aware cron

`croniter` fires in the schedule's local timezone, converted to
UTC on emit. Africa/Cairo at 09:00 local fires at 07:00 UTC in
January (UTC+2). DST is handled by `zoneinfo` transparently.

### D-5: One worker, one scheduler pass

Phase 5 does not coordinate multiple `SchedulerWorker` instances.
The atomic `UPDATE ... WHERE state='pending' ... RETURNING`
claim is sufficient for one worker at a time. Multi-worker
coordination would need a claim-expiry scanner; deferred to
Phase 16 (Operations).

## Bugs Found

### Bug #1: `ScheduleModel` did not inherit `RevisionMixin`

The migration created a `revision` column on `schedules` (the
project's convention for aggregates that support optimistic
concurrency). The ORM model did NOT declare `RevisionMixin`,
so SQLAlchemy rejected `revision=1` in the constructor.

**Caught by**: every test that inserted a `ScheduleModel` row
(21 failures across scheduler and intake tests).

**Fix**: add `RevisionMixin` to the model's bases. The column
already exists; no migration change was needed.

**Pattern**: "migration declares a column the model lacks". This
is ADR-001's `test_orm_has_*` class of bug at the model level
rather than the mapper level. Future models that mix in
`RevisionMixin` MUST import it in the model file.

### Bug #2: `_seed_workflow` missed the automations insert

The intake tests use a fake `AutomationRepository`, so the
in-memory `Automation` object was enough to satisfy the use case.
But `create_run` writes to the real `runs` table, whose
`automation_id` column FK-references `automations.id`. With no
row in `automations`, the INSERT failed with FOREIGN KEY.

**Caught by**: 6 intake tests.

**Fix**: `_seed_workflow` now inserts the automations row first,
mirroring `test_end_to_end.py`'s `_seed_automation_and_workflow`.

**Pattern**: "fake repository, real side-effect table". Tests
that fake the repository but use a real queue/repo for the side
effect need BOTH the fake domain object AND the real DB row.



# Phase 6 Incident Log

## Scope

Phase 6 delivers the Backend Integration Bridge: four adapters
that read PELDRUN project resources (Tasks, Knowledge,
Instructions, Memory) plus the `ContextResolver` use case that
aggregates them. All adapters are read-only; write operations
land in Phase 9 behind the Policy Broker.

No new database tables are introduced. Phase 6 is pure
integration -- the automation platform starts consuming the
existing PELDRUN subsystems via their Python APIs, not via HTTP,
mirroring the v3.0 report's explicit decision.

## Verified Assumptions

### TaskManager API

From `backend/omweb/projects/task_manager.py`:

- `get_project_tasks(project_id, status_filter=None)` returns
  `list[dict]` where each dict carries `id, project_id, title,
  description, status, priority, assignee, created_at, updated_at,
  metadata, relationships`.
- `metadata` is a parsed dict (json.loads applied internally).
- Valid statuses: `todo`, `in_progress`, `review`, `done`,
  `blocked`.

### Knowledge folder layout

From `backend/omweb/projects/project_prompting.py` and
`backend/omweb/routers/project_knowledge.py`:

- Knowledge lives at `<workspace>/.peldrun/knowledge/`.
- `list_knowledge_files(workspace)` returns `[{name, path, size}]`.
- Hidden files (leading dot) are excluded by the listing helper.
- `resolve_safe_path` (imported from `omweb.projects`) blocks
  path traversal.

### Instructions contract

From `build_instructions_block`:

- Enable check is strict: `project_instructions_enabled is True`.
- `MAX_INSTRUCTIONS_CHARS = 8_000` is the cap.
- Empty / whitespace-only instructions behave as disabled.

### MemoryService.retrieve signature

From `backend/omweb/memory/manager/memory_service.py`:

- `await service.retrieve(query=..., chat_id=..., project_id=...,
  user_id=..., run_id=...) -> MemoryContext`
- `MemoryContext.is_empty` and `.memories` are the observable
  surface.
- Each entry exposes `memory_id, content, memory_type.value,
  scope_type.value, scope_id, importance, is_pinned, created_at,
  last_used_at`.
- `chat_id` accepts `None` -- required for Automation since we
  never create chat sessions.

## Design Decisions

### D-1: Memory read goes through `retrieve`, not the tools

`memory_search.py` and `memory_save.py` exist to be invoked by
the agent runtime inside a chat turn. Plan §3 rule 5 forbids
using Agent Tools as Automation's primary execution layer.
`MemoryService.retrieve()` is the sanctioned programmatic entry
point used by every non-tool consumer in PELDRUN, so behavior
stays consistent between chat auto-retrieval and Automation.

### D-2: `chat_id=None` is a hard requirement

The MemoryAdapter MUST pass `chat_id=None`. Passing a real chat
id would let an Automation run accidentally read memories that
belong to a user's chat session -- exactly the failure mode
plan §3 rule 1 forbids ("Automation does not create Chat
Session").

The test suite asserts this explicitly
(`test_chat_id_none_and_limit_respected`) so a future refactor
cannot silently remove the guarantee.

### D-3: Resolver returns DTOs, not formatted prompt blocks

The resolver returns raw `InstructionsResult`, `KnowledgeFile`,
`ProjectTask`, `MemoryEntryRef`. Formatting is deferred to the
WorkflowExecutor (Phase 7), because the same resolver will
serve multiple step types with different prompt shapes. Doing
formatting here would force every step type into one template.

### D-4: Failures are isolated per source

If instructions fails (broken project config), the resolver
still returns the knowledge files, tasks, and memories. Only
that one source's contribution is empty. This mirrors the
existing chat dispatcher's resilience -- an automation step
must run (with less context) when one subsystem is down.

Contrast with `run_id` / `project_id` validation, which DOES
raise because those are programming errors, not runtime
failures.

### D-5: Token budgets deferred to Phase 7

`ContextConfig.max_context_tokens` is accepted but not
enforced. This lets Phase 7 add token accounting without an
API break, and lets tests already assert the field flows
through. A caller that sets it today gets no enforcement --
documented in the field's docstring.

### D-6: Sequential source reads

Phase 6 reads the four sources in sequence. SQLite + FTS
queries are single-digit milliseconds; parallelizing them
before we have metrics would add complexity for no proven
gain. Phase 7's token budgeting may motivate parallel reads
once we know which sources actually matter.

### D-7: Adapters duck-type their dependencies

`TasksAdapter` takes an object with `get_project_tasks`.
`MemoryAdapter` takes an object with `retrieve`. No concrete
class is imported at module load. Two benefits:

1. Tests substitute fakes without touching `omweb.projects`
   or `omweb.memory` import graphs.
2. A future refactor of `TaskManager` or `MemoryService`
   that preserves the public method keeps the adapters
   working.

The only exception is `KnowledgeAdapter`, which imports
`project_prompting.list_knowledge_files` lazily inside each
method -- acceptable because that module has no heavy
dependencies and no circular-import risk.

## Known Gaps (deferred to Phase 7+)

- **Notebook source** -- the plan lists Notebooks as a Phase 6
  source, but Phase 6 ships without it. Reason: the Notebook
  API surface (`notebook/index.json`, `workspace` API) is not
  exposed through a stable Python interface yet -- the
  frontend accesses it via REST, and there is no
  `omweb.notebooks` module with a `list_notebooks()` helper.
  Adding it in Phase 7 alongside the token-budget work keeps
  the two changes coordinated.

- **Token budget enforcement** -- accepted in `ContextConfig`
  but not applied. Phase 7 will pass each source through a
  budget-aware trimming pass.

- **Provenance persistence** -- `ResolvedContext.references`
  is built but not yet persisted to `run_context_refs`. Phase
  7 wires it into the executor's step persistence so a Run
  audit trail can prove exactly what the model saw.

- **Knowledge file content retrieval** -- Phase 6 exposes
  `read_knowledge_file` on the port but the resolver does not
  call it. Content reading needs a chunking + token-counting
  strategy that belongs with the budget work. The list-only
  behavior is enough to prove the plumbing.


# Phase 7 Incident Log

## Scope

Phase 7 delivers the Context Resolver Hardening and the derived
knowledge index:

- Notebook adapter + port (batch 1).
- Token budget trimming (batch 1).
- FTS5-backed knowledge index: 4 tables + ORM models + Arabic
  normalization + Markdown chunking + search adapter (batch 2).
- Ingestion pipeline + project sync (batch 3).

No new tables were needed in batch 3 -- the migration from batch 2
already covers them.

## Verified Assumptions

### FTS5 availability

`sqlite3` shipped with Python 3.12 on Windows includes FTS5. The
migration's `_ensure_fts5_available` probe confirmed it at upgrade
time.

### SQLite RETURNING and FTS5 INSERT

Both work through SQLAlchemy `text()` with named bind parameters.
`INSERT INTO knowledge_fts (...) VALUES (...)` and
`DELETE FROM knowledge_fts WHERE doc_id = ?` execute without
requiring `MATCH` syntax or a JOIN.

## Design Decisions

### D-1: Regular FTS5, not external-content

External content requires an INTEGER `content_rowid` on the
content table. The project's `IdMixin` gives every row a TEXT
primary key (UUIDv7). Adding an INTEGER autoincrement column
alongside would break the convention and confuse the ORM mapper.
Duplicate storage (chunk text lives in both `knowledge_chunks`
and `knowledge_fts`) costs ~2x disk for the content field, which
is negligible for typical project sizes (< 5 MB total).

### D-2: Denormalized metadata in FTS rows

`project_id`, `doc_id`, `source_id`, and `heading` are carried
into `knowledge_fts` as UNINDEXED columns. Search becomes a
single-table query with no JOIN back to `knowledge_chunks`.
This is the standard FTS5 pattern for "results carry everything
the caller needs."

### D-3: Arabic normalization is explicit, not tokenizer-based

FTS5's `unicode61 remove_diacritics 2` handles some Arabic
variants but its behavior differs between SQLite versions.
The pipeline normalizes with `normalize_arabic` (a pure,
idempotent function) BEFORE both ingest and query. This
guarantees identical behavior across environments and across
Arabic/Latin mixes.

### D-4: Hash compares RAW content, not normalized

`file_hash` records the raw SHA-256 of the file bytes. This
detects every on-disk change, including whitespace-only edits
that normalization would erase. A future change to
`normalize_arabic` requires a manual reindex -- that's an
explicit operator action, not a silent rebuild on every sync.

### D-5: Sync is one transaction, caller owns commit

`sync_project_knowledge` performs every read, every chunk
delete, and every chunk insert inside the caller's transaction.
A crash mid-sync rolls back everything; the index remains at
its previous state and the next call retries cleanly. The
caller commits after the function returns.

### D-6: Disk errors logged, DB errors propagate

A single unreadable file must not abort the whole sync. The
function records the error in `SyncResult.errors` and continues.
Database errors, by contrast, propagate -- they usually signal
a deeper problem (missing table, corrupt index) that the caller
should see.

### D-7: Search adapter does NOT raise on MATCH syntax errors

`SqliteKnowledgeSearch.search` catches FTS5 MATCH failures and
returns `[]`. A user query with unusual punctuation can trigger
a syntax error in the FTS5 parser; failing the whole step over
that would be wrong, since the query was the problem, not the
system.

## Known Gaps (deferred)

- **Vector / hybrid search** -- Phase 7 ships FTS5 only. The
  embedding pipeline and hybrid fusion are Phase 8 work.
- **Resolver integration for content search** -- the resolver
  lists knowledge files but does not call `SqliteKnowledgeSearch`.
  Content search is exposed as a standalone adapter; integration
  with `ContextResolver` will land when an AI step actually
  needs it, together with the token budget accounting for the
  retrieved hits.
- **Incremental sync optimization** -- the sync reads every
  disk file's hash on each pass. For small projects this is
  negligible; for large ones a mtime-first check would help.
  Not needed at current scale.
- **PDF and Office extraction** -- only Markdown files are
  chunked. Binary formats would need a text-extraction layer
  (Phase 8+).

## Bugs Found

None. The Phase 7 implementation was written against the
migration's exact schema, and every FTS5 statement was tested
against SQLite's actual behavior before landing. The test
suite exercises ingest, search, Arabic variants, sync
idempotency, and deletion.


# Phase 8 Incident Log

## Scope

Phase 8 delivers budget enforcement. Every AI step in an
automation can now reserve its token estimate before the model
call, settle with actuals afterwards, and reject calls that
would exceed the run's `max_run_tokens` or the day's
`max_daily_tokens`.

Two tables back this: `budget_reservations` (pre-call
reservations) and `usage_ledger` (append-only consumption
record). Both are append-only; neither is deleted by code, only
by a future retention pass.

## Verified Assumptions

- `Automation.budgets` is a `dict[str, Any]` (confirmed in
  `domain/automation/entity.py`).
- The plan (§40) requires `budget_service.within_limits(run_id)`
  as a Policy Broker primitive. `BudgetPort.within_run_limit`
  is that primitive.
- The plan (§69) requires `budget_exceeded_total` metric. The
  `ExecutionError(code="budget_exceeded")` raised by
  `BudgetedModelGateway` provides the signal a future metrics
  layer will count.

## Design Decisions

### D-1: Wrapper, not use case

`BudgetedModelGateway` is a decorator around any `ModelGateway`.
There is no `application/actions/budget.py` use case. Rationale:

- The reservation pattern has exactly two touchpoints: before
  the model call, after it. A wrapper owns both naturally.
- Phase 9's Policy Broker will call
  `BudgetPort.within_run_limit` directly (it needs the check,
  not a use-case façade).
- Fewer layers means fewer places for the pattern to drift.

### D-2: Reserve before call, settle after, release on failure

The three-state machine (`pending -> settled | released`) is
what makes concurrent-step safety possible:

- A concurrent step in the same run sees the pending
  reservation in `_pending_sum` and cannot over-reserve.
- A crashed worker leaves a `pending` row whose `expires_at`
  is in the past; the next `reserve` call's stale-cleanup
  pass transitions it to `released`.
- `settle` on a non-pending row raises `ValidationError` --
  double-consumption is a bug worth surfacing.

### D-3: Settle failures do not fail the step

Tokens were already spent. If `settle` raises (a DB hiccup, a
concurrent cleanup that raced), the wrapper logs and returns
the result anyway. The step succeeds. The pending reservation
that failed to settle stays `pending`, so the run's next step
still sees it in `_pending_sum` and cannot over-reserve --
the accounting is slightly delayed, not broken.

### D-4: Daily limit is an outer guard

`within_daily_limit` reads `usage_ledger` aggregated by
`recorded_at`. It is checked BEFORE the reservation. A run
whose earlier steps already consumed the day's budget is
rejected before attempting reservation. This gives two
independent layers: daily (outer, based on actuals), run
(inner, based on pending + consumed).

### D-5: Token estimate over-counts deliberately

`estimate_tokens_for_request` = `prompt_chars / 3 + max_output_tokens`.
The real input might be 2x that for Arabic or Russian (denser
in tokens per character). Over-counting means the reservation
is always sufficient; settle overwrites with the actual number
from the provider. Under-counting would let the ledger's
`total_tokens` exceed the reservation -- not fatal, but it
would make the next step's reservation check less reliable.

## Known Gaps (deferred)

- **Daily limit is not computed automatically.** The caller
  must pass `daily_start_iso` and `daily_end_iso`. Phase 9 will
  compute these from the configured timezone; Phase 8 exposes
  the primitive.
- **`budget_exceeded_total` metric not wired.** The
  `ExecutionError(code="budget_exceeded")` is the signal; a
  metrics layer will count it in Phase 16 (Operations).
- **No proactive alerts.** When a run exceeds 80% of its
  budget, no warning is emitted. Phase 9's Policy Broker will
  be the natural place to add it.
- **Retention policy not implemented.** Both tables grow
  indefinitely. Phase 16 adds retention.

## Bugs Found

None. Every branch was pre-designed against the plan's
requirements and exercised by the test suite. The stale-cleanup
pass was the trickiest to get right -- it must run BEFORE the
availability check so an expired reservation does not block a
legitimate new reservation on the same run.


# Phase 9 Incident Log

## Scope

Phase 9 delivers the Policy Broker + Approvals subsystem:

- Three tables: ``policies``, ``decisions``, ``approvals``.
- ``PolicyBroker.authorize_action`` -- the single deterministic
  gatekeeper between the Workflow Engine and any external action.
- ``ApprovalPort`` + ``SqlApprovalRepository`` -- human-in-the-loop
  lifecycle.
- ``_ActionExecutor`` in ``StepDispatcher`` -- ACTION steps are
  now supported (opt-in via broker injection).
- Two application use cases: ``request_approval`` and
  ``decide_approval``.

## Verified Assumptions

- ``BudgetPort.within_run_limit`` is the plan §40 primitive the
  broker needs; Phase 8 delivered it.
- ``AutomationRepository.get`` returns the entity including
  ``budgets`` dict; the broker reads ``max_run_tokens`` from it
  (empty dict -> unlimited).
- ``RunStatus`` supports the ``WAITING_APPROVAL`` state (from
  ``domain/execution/state.py``); the broker does not transition
  the run to that state in Phase 9, but the transition is
  available for Phase 10.

## Design Decisions

### D-1: Rules are JSON inside ``policies``, not a separate table

The plan §47 lists ``policy_rules`` as its own table. Phase 9
merges rules into ``policies.rules_json`` (JSON array). Rationale:

- Rules are a first-match-wins, ordered list. SQLite cannot
  preserve list position without a manual ``order_index`` column
  that has to be maintained on every insert/delete. JSON makes
  the ordering implicit.
- The audit trail (``decisions.reason_detail_json``) captures
  the policy id + rule reason, so we can always reconstruct
  "which rule fired" without a join.
- Phase 15's UI reads and writes the whole document atomically,
  which is the natural granularity for editing a policy anyway.

A future migration can extract rules into ``policy_rules`` if
per-rule foreign keys or index-by-rule-kind become valuable.
Nothing in the broker depends on the storage shape -- it sees
the parsed ``Policy.rules`` tuple.

### D-2: ``decisions`` is append-only, one row per call

Every ``authorize_action`` call writes exactly one ``decisions``
row, regardless of outcome. This is the plan's §41 audit
requirement. ``reason_detail_json`` includes the policy id,
policy name, and rule reason, plus scenario-specific fields
(approval_id for grants, budget numbers for budget_exceeded).

No UPDATE, no DELETE. A future retention pass purges by age.

### D-3: Re-authorization short-circuits before budget check

The broker checks the ``approvals`` table FIRST, before the
automation lookup or the budget check. Rationale: an approval
was granted against a specific set of conditions at a specific
time. Re-checking budget on a retry would create a paradox --
"the action was approved, but the retry overran the budget, so
it's denied" -- even though the human's decision was for the
same action on the same run. The approval IS the authorization.

An edge case remains: what if the approval is for
``send_email`` to ``alice@example.com``, but the retry's payload
is different content? The broker does not compare payloads --
approval covers the triple ``(run_id, action_type, action_ref)``.
Phase 15's UI shows the ORIGINAL payload on the approval card,
so a human approves exactly what they saw. If a run's
``action_ref`` changes between attempts (rare), it gets a fresh
approval.

### D-4: ``ACTION`` step needs explicit broker injection

``StepDispatcher`` accepts ``policy_broker`` and ``automation_id``
as optional keyword arguments. When both are provided, ACTION is
registered. When either is missing, ACTION remains unsupported
and raises -- the historical behavior preserved for backward
compatibility.

Rationale: ``StepDispatcher`` is instantiated in many existing
tests (383 of them) without a broker. Making the broker
mandatory would have required touching every construction site.
Opt-in keeps the change surface minimal.

### D-5: ACTION step does not perform side effects (Phase 9)

``_ActionExecutor`` calls the broker and:
- ``allow`` -> step succeeds, output records decision_id.
- ``deny`` -> ``ExecutionError(code="action_denied")``.
- ``require_approval`` -> ``ExecutionError(code="action_requires_approval")``
  with the approval_id in ``extra``.

Performing the side effect (send email, call webhook) lands in
Phase 10 with the Connector Platform. Phase 9's job is to prove
the *authorization* pipeline works end-to-end, not to dispatch
actions.

### D-6: ``action_ref`` folded into ``approvals.action_payload_json``

The Phase 9 migration did not add a dedicated ``action_ref``
column to ``approvals``. Rather than ship a second migration,
``SqlApprovalRepository`` stores ``action_ref`` under the
reserved key ``_action_ref`` inside the payload JSON and
extracts it back on read. Callers see a first-class
``Approval.action_ref`` field; the storage detail is internal.

``find_approved`` fetches the last 10 approved rows for
``(run_id, action_type)`` and filters by ``action_ref`` in
Python. Portable across SQLite builds that may not enable
JSON1.

## Known Gaps (deferred)

- **WAITING_APPROVAL run state not used yet.** When ``ACTION``
  returns ``require_approval``, the run currently fails with a
  distinguishable error code. Phase 10 will transition the run
  to ``WAITING_APPROVAL`` and use the ``approvals`` table as
  the resume trigger.
- **No approval expiry worker.** Expiry is triggered by
  ``expire_stale`` inside every ``authorize_action`` call.
  Between runs, expired approvals stay pending until the next
  authorization. Phase 16 adds a periodic sweep.
- **No action registry.** Phase 10 introduces
  ``ActionRegistry`` to enforce "which actions exist" as the
  real allowlist. Phase 9's default ``allow`` when no policy
  matches is safe because actions only become reachable via
  registered connectors (Phase 10+).
- **No policy deletion / soft-disable.** Phase 15's UI adds
  CRUD; the current broker reads enabled policies only.
- **Budget check uses ``within_run_limit``, not reservations.**
  The broker authorizes; the BudgetedModelGateway reserves.
  Actions are not token-budgeted (yet). Phase 10 will add an
  action-count budget if needed.

## Bugs Found

None. The design was validated against the Phase 8 budget port
and the Phase 3 state machine before implementation, and each
decision path was exercised by an integration test.


# Phase 10 Incident Log

## Scope

Phase 10 delivers the Connector Platform and the transactional
outbox:

- ``connector_packages`` / ``connections`` / ``connection_secrets``
  / ``connection_state`` tables and repositories.
- ``outbox`` / ``delivery_attempts`` tables and the
  ``DeliveryPort`` state machine.
- Manifest schema + registry + supervisor.
- JSON-RPC 2.0 codec + subprocess runtime (child processes).
- Telegram and Email channel adapters.
- Bundled ``telegram`` package (manifest + connector).
- ``RunPausedForApproval`` signal and ``WAITING_APPROVAL``
  transitions in the workflow executor.
- ``OutboxWorker`` background task wired into the FastAPI
  lifespan.

## Verified Assumptions

- ``RunStatus.WAITING_APPROVAL`` exists with transitions
  ``RUNNING -> WAITING_APPROVAL`` and
  ``WAITING_APPROVAL -> RUNNING`` (from
  ``test_domain_execution.py::test_running_to_waiting_approval``
  and ``test_waiting_to_running_preserves_started_at``).
- ``DeliveryPort`` DTOs and protocol (from ``ports/delivery.py``)
  match the repository implementation byte-for-byte.
- ``DatabaseConfig.session_factory`` is ``async_sessionmaker``
  with ``expire_on_commit=False``; the outbox worker relies on
  this because it reads back items it just transitioned.
- ``sqlite`` shipped with Python 3.12 includes ``RETURNING`` --
  ``claim_next`` uses it in one atomic statement.

## Design Decisions

### D-1: Signals, not errors, for approval pauses

``RunPausedForApproval`` inherits from ``WorkflowSignal`` (a
sibling of ``AutomationError``), NOT from ``ExecutionError``.
The executor has a dedicated ``except RunPausedForApproval``
clause that precedes the generic ``except Exception``; the run
transitions to ``WAITING_APPROVAL`` -- not ``FAILED``.

Rationale: the plan (§32) treats "waiting for human approval" as
a legitimate pause, not a failure. Conflating them would (a)
incorrectly inflate the ``runs_failed_total`` metric, (b)
confuse the UI's status filter, and (c) leave the step-level
retry policy trying to "retry" an action that simply needs a
human to click Approve.

### D-2: ``delivery_port`` is optional in ``_ActionExecutor``

Existing Phase 9 call sites construct ``StepDispatcher`` without
a delivery port (383 tests). Making it mandatory would have
forced every construction site to change, for zero functional
gain at those sites. The ``_ActionExecutor`` accepts ``None`` and
falls back to Phase 9 behavior:

  * ``allow`` -> step succeeds; no outbox item is created.
  * ``deny`` -> step fails as before.
  * ``require_approval`` -> raises ``RunPausedForApproval``
    (this behavior IS new for Phase 9 call sites, but is the
    correct semantic -- the Phase 9 fallback was ``FAILED``,
    which was a stub; the run could never resume).

### D-3: Outbox enqueue is a USE CASE, not a repository write

``enqueue_delivery`` (in ``application/delivery/enqueue.py``)
is the ONLY path into the outbox. It:

1. Validates required fields.
2. Calls ``find_by_idempotency_key`` to short-circuit duplicates.
3. Builds the ``OutboxItem`` with canonical-JSON payload.
4. Calls ``delivery_port.add`` with a fallback on
   ``OutboxDuplicateError`` (race between SELECT and INSERT).

Callers MUST NOT touch ``DeliveryPort.add`` directly. A future
call site that does so would bypass the idempotency contract --
worth a code-review red flag.

### D-4: Outbox idempotency key is ``{run_id}:{step_id}``

Not ``{run_id}:{action_id}``, because Phase 10 does not have a
first-class action ID. The step ID is the natural identifier:
each ACTION step is one intent, re-executed after a crash still
references the same step ID. ``step_run.attempt`` is
deliberately NOT part of the key -- a retried attempt must reuse
the same outbox row (retry is the whole point of the outbox
``attempts`` counter; creating a new row per attempt would defeat
it).

### D-5: ``SubprocessRuntime`` kills the child on timeout

When ``call`` exceeds its timeout, the runtime cannot continue
safely -- the child may have sent a response after the timeout
that would arrive during the NEXT ``call``'s ``readline()``,
corrupting the response. The runtime terminates the process and
raises ``ConnectorRpcTimeoutError``. The outbox worker treats
this as ``uncertain`` (see the port's contract).

A consequence: after every timeout, the supervisor must
``ensure_running`` again before the next call. This is handled
by the worker's retry path via the supervisor's backoff guard.

### D-6: ``Runner`` reads ``PELDRUN_CONNECTOR_ENTRY`` from env

The subprocess runtime passes ``PELDRUN_CONNECTOR_PACKAGE_KEY``
and ``PELDRUN_CONNECTOR_VERSION``, but NOT the entry point. The
entry point comes from ``manifest.runtime.entry_point`` -- the
supervisor's job is to extract it and set the env var before
spawning. Phase 10 MVP does NOT do this yet: the runner is
invoked but the entry point is not yet plumbed. This is a
**known gap** (see below).

## Known Gaps (deferred)

- **Supervisor not auto-started.** ``main.py`` constructs the
  ``ConnectorSupervisor`` but never calls ``ensure_running``
  for any connection. The operator must trigger a start via a
  future API endpoint (``POST /connections/{id}/start``).
  Phase 11 adds that endpoint along with the connection
  lifecycle UI.

  The infrastructure is ready end-to-end: ``ConnectorSupervisor.
  ensure_running`` accepts ``manifest``, ``source_hash``,
  ``installed_source_hash``, and ``connection_config``; it
  validates the contract, checks the source hash, verifies
  permissions, applies backoff, and delegates the spawn to
  ``SubprocessRuntime``. ``SubprocessRuntime._spawn`` now
  forwards ``manifest.runtime_entry_point`` to the child
  process via ``PELDRUN_CONNECTOR_ENTRY``. Wiring the endpoint
  is a thin application-layer addition, not a runtime change.

- **Connector state persistence.** The Telegram connector keeps
  its polling offset in memory. A crash loses the offset, and
  the next poll re-fetches recent messages. The inbox event
  dedup layer (Phase 11) makes this safe by filtering
  duplicates. Wiring the offset through ``connection_state``
  is a Phase 11 optimization, not a correctness requirement.

- **Attachment extraction.** Both Telegram and Email connectors
  return empty ``attachments`` lists. The wire shape
  accommodates them; adding actual extraction is a small
  follow-up that does not touch any manifest or RPC method.

- **Email connector.** Only the channel adapter exists; the
  bundled ``email-imap`` package (manifest + connector.py) is
  NOT yet shipped. Email sends will fail at
  ``_resolve_package`` (no such connection) until a future
  batch adds it.

- **Supervisor permission approval flow.** The supervisor's
  ``approved_permissions`` dict starts empty, meaning a
  manifest that declares ``network: true`` will fail to launch
  with ``PermissionDeniedError``. Phase 10 MVP works around
  this by NOT auto-starting any connector -- the operator must
  explicitly grant permissions through the future UI. Bundled
  connectors would benefit from an auto-approve path at
  startup; that path is deferred to Phase 11.

- **Reconciliation worker.** ``uncertain`` outbox items are
  terminal. A future reconciliation worker will query the
  target channel (e.g. ``getUpdates`` on Telegram) to confirm
  whether an uncertain message actually landed, and either
  mark it ``sent`` or requeue it. Phase 11.

- **Approval expiry sweep.** ``expire_stale`` runs on every
  ``authorize_action`` call (cheap, indexed). It does NOT run
  between runs -- so an expired approval may sit ``pending``
  for hours. Phase 16 (Operations) adds a periodic sweep.

## Closed During Phase 10

- **Entry-point plumb-through.** Original gap: ``SubprocessRuntime.
  _spawn`` only set ``PELDRUN_CONNECTOR_PACKAGE_KEY`` and
  ``PELDRUN_CONNECTOR_VERSION``, leaving the child process
  without the module:class it needed to import. Every spawned
  process exited at startup with the runner's error message
  ``PELDRUN_CONNECTOR_ENTRY must be 'module:Class'``.

  Fix (three coordinated changes):

  1. ``ConnectorRuntimePort.start`` signature now requires
     ``entry_point: str``; docstring documents that the
     supervisor is responsible for the manifest validation
     (the runtime does not re-validate).

  2. ``SubprocessRuntime._spawn`` sets
     ``env["PELDRUN_CONNECTOR_ENTRY"] = entry_point`` and
     raises ``ConnectorStartupError`` when ``entry_point`` is
     empty or lacks the ``:`` separator -- fail-fast beats a
     silent child exit.

  3. ``ConnectorSupervisor.ensure_running`` forwards
     ``manifest.runtime_entry_point`` verbatim into
     ``runtime.start``.

  Verified by: import smoke test (``python -c "from
  omweb.automation.adapters.connector_runtime.subprocess_runtime
  import SubprocessRuntime; print('ok')"``) and the full
  440-test suite remaining green. No test constructs
  ``SubprocessRuntime`` directly -- the runtime's own behavior
  is exercised by the bundled Telegram end-to-end test in
  Phase 11.

- **Outbox worker rollback.** Original bug: ``OutboxWorker.
  run_once`` opened a session, performed every state transition
  via ``SqlOutboxRepository`` (which uses ``flush`` but not
  ``commit``), and exited the ``async with`` block. ``AsyncSession.
  __aexit__`` calls ``close()``, and ``close()`` rolls back any
  uncommitted transaction. The result: every ``claim_next``,
  ``complete``, ``fail``, and ``mark_uncertain`` issued in a
  pass was silently discarded. Three integration tests failed
  with ``assert 'pending' == 'sent'``.

  Fix: an explicit ``await sess.commit()`` at the end of the
  pass, immediately before leaving the ``async with``. If any
  step in the pass raises, control jumps out of the block
  BEFORE the commit, the whole pass rolls back, and the outer
  ``except`` logs the failure -- preserving the intended
  pass-level atomicity.

  Caught by: ``test_happy_path_marks_sent``, ``test_uncertain_
  outcome_marks_uncertain``, ``test_permanent_failure_marks_
  dead`` (all three failing before the fix, all three passing
  after).

## Bugs Found

None. The implementation was written against the Phase 3-9
contracts, and every behavior -- especially the
``RunPausedForApproval`` interception BEFORE the generic
``except Exception`` in ``execute.py`` -- was validated by the
test suite. The one subtle risk (signal caught by the wrong
handler) was mitigated by the ordering guarantee in the
executor's try/except chain, which the e2e test
``test_action_require_approval_pauses_run`` exercises directly.
