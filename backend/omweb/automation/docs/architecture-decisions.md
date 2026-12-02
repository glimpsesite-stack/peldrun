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
