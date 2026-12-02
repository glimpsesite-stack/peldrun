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
