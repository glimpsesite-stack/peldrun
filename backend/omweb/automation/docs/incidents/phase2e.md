<!-- docs/incidents/phase2e.md -->

# Phase 2E Incident Log

This file records bugs discovered during Phase 2E (ORM Models + Mappers)
and how they were caught. Its purpose is to identify patterns that
need to become permanent process rules in `docs/development/orm-checklist.md`.

## Bugs Found

### Bug 1 -- `description` missing from `AutomationModel`

**Symptom.** `automation_to_orm` referenced `AutomationModel.description`
but the model did not declare the column. Would have raised
`AttributeError` at first INSERT, after the migration was already
applied to a live database.

**Caught by.** `test_mappers_roundtrip.py::TestAutomationMapper::
test_orm_has_description_column` -- an explicit assertion that the
ORM model has every field the mapper writes.

**Root cause.** The mapper was written from the domain entity
(`Automation.description` exists) without a corresponding mechanical
check that the ORM model had matching columns. The `import` succeeded
because the mapper only referenced the attribute at call time, not at
import time.

**Fix.** Added `description: Mapped[str | None]` column to
`AutomationModel` + regenerated the migration.

**Pattern.** Model <-> Mapper field drift.

---

### Bug 2 -- `created_by` missing from `AutomationVersionModel`

**Symptom.** Identical to Bug 1 but on `AutomationVersionModel`.

**Caught by.** Same test file, three failing tests
(`test_roundtrip_preserves_all_fields`, `test_updated_at_mirrors_created_at`,
`test_snapshot_serialised_canonically`), all from `automation_version_to_orm`.

**Root cause.** Same as Bug 1.

**Fix.** Added `created_by: Mapped[str]` column + regenerated migration.

**Pattern.** Model <-> Mapper field drift.

---

### Bug 3 -- Migration header names the template, not the output

**Symptom.** Every generated migration file started with:

    # backend/omweb/automation/migrations/script.py.mako

That is the TEMPLATE path, not the migration's own path. Confusing for
future maintainers, and violates the project rule that every file
carries its own relative path as a comment.

**Caught by.** Manual review of the first autogenerate output.

**Root cause.** `script.py.mako` contained a hardcoded comment line
at the top, which Alembic copied verbatim into every generated file.

**Fix.** Replaced the hardcoded comment with a block that documents
the canonical path format (the exact path is dynamic and cannot be
hardcoded) and reiterates the "do not edit manually" rule.

**Pattern.** Template artefact leaking into generated output.

---

### Bug 4 -- `env.py` swallowed real import errors

**Symptom.** `_load_target_metadata()` wrapped the models import in
`try: ... except ImportError: pass`. During Phase 1 (no models yet)
this was intentional: empty metadata still allows `alembic upgrade`
to create the `alembic_version` table. Once Phase 2E added models,
the `pass` became dangerous -- any real import error (missing
dependency, syntax error, circular import) would be swallowed
silently, and the next autogenerate would produce an EMPTY migration
that would then be applied to production, leaving the DB schema-less.

**Caught by.** Manual review of the migration diff and reasoning
about failure modes, NOT by an automated test.

**Root cause.** Defensive programming (broad `except`) that made
sense at one point but never got removed when its justification
expired.

**Fix.** Removed the `try/except` entirely; the import is now a
hard requirement. A broken models package must fail Alembic loudly
at generation time, not silently at `upgrade head` on production.

**Pattern.** Stale defensive code outliving its justification.

---

## Process Rules Extracted

### Rule 1 -- Every mapper needs a round-trip test

Every new mapper must ship with a `test_mappers_roundtrip.py::Test<Entity>`
class that walks EVERY field. Bug 1 and Bug 2 were caught by exactly
this pattern within 60 seconds of running the tests; both would have
otherwise reached production, because no other test in the codebase
exercises `automation_to_orm` or `automation_version_to_orm`.

**Enforcement.** The test file structure (one class per entity, one
test per concern, an explicit `hasattr` check per field the mapper
writes) makes omission visible in code review. A PR that adds a mapper
without a matching test class should be rejected.

### Rule 2 -- Never swallow exceptions in bootstrap code

`except ImportError: pass` and similar constructs are allowed ONLY
while explicitly guarded by a test that proves the swallow path still
works after each phase transition. Once the swallow path's original
justification expires (e.g. "no models yet"), the guard must be
deleted, not left as a comment.

**Enforcement.** Add to `docs/development/code-review-checklist.md`:
"Any `except ImportError` (or similar) must reference a corresponding
test that exercises the swallow path, or be deleted."

### Rule 3 -- Always review autogenerate output before `upgrade head`

Alembic autogenerate does not detect every change. It missed:
- `description` column (Bug 1)
- `created_by` column (Bug 2)

...because those columns did not exist on the model at all. But it
also cannot detect things like semantically-wrong `nullable` values,
missing server defaults, or indexes that match names but not column
orders. Every migration MUST be reviewed line-by-line against the ORM
model source before `upgrade head`. A checklist for this review is
tracked in `docs/development/orm-checklist.md`.

## Timeline

| Phase | Event |
|---|---|
| 2E batch 1 | `AutomationModel`, `AutomationVersionModel` written |
| 2E batch 2 | `workflow` models written |
| 2E review | Bug 1 identified by round-trip test |
| 2E review | Bug 2 identified by round-trip test |
| 2F preflight | Bug 3 identified by manual migration review |
| 2F preflight | Bug 4 identified by manual env.py review |
| 2F regenerate | Migration regenerated with Bugs 1 & 2 fixed |
| 2F apply | (pending) `alembic upgrade head` |
