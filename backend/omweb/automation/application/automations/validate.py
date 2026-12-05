# backend/omweb/automation/application/automations/validate.py

"""Use case: check an Automation definition for problems.

Validation is deliberately separated from creation and update:

  * The create/update paths accept almost any JSON -- they trust
    the caller to build a structurally correct payload. That is
    fast and matches the "edit now, validate later" flow the UI
    needs (an operator drafts an automation over several sessions
    before they are ready to turn it on).
  * ``validate_automation`` runs the checks that could fail at
    execution time. It NEVER executes anything: no model call,
    no workflow compilation, no side effects. It is safe to run
    on every keystroke from the editor.

Scope of checks in this batch
-----------------------------
1. Structural invariants that the domain already enforces
   (re-runs them defensively; cheap).
2. Trigger shape: every trigger has a ``type``; schedule
   triggers have an ``expression``; event triggers have an
   ``event_type``; manual triggers need nothing.
3. Model selection: provider and model are non-empty.
4. Workflow version: >= 1.

Checks that are intentionally NOT here yet
------------------------------------------
- **Cron expression parsing**: depends on the scheduler
  implementation (``adapters/scheduler/sqlite_scheduler.py``).
  Parsing here would duplicate the parser and drift out of
  sync. The scheduler exposes a pure parser helper the
  validation path will call once the wiring exists; tracked as
  a follow-up.
- **Workflow existence**: requires the workflow repository,
  which lands with the workflows API. Until then, an
  automation whose ``workflow_version`` is out of range will
  fail at Run time with a clear "workflow not found" error --
  not silent.
- **Model availability**: requires the Model Gateway catalog.
  The ``dry-run`` endpoint (deferred to the runs batch) is the
  right place for that check because it can also estimate
  cost.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.automation_repo import (
    SqlAutomationRepository,
)
from omweb.automation.shared.errors import NotFoundError


_VALID_TRIGGER_TYPES: frozenset[str] = frozenset(
    {"schedule", "event", "condition", "manual"}
)


@dataclass(frozen=True, slots=True)
class ValidationFinding:
    """One problem (or warning) discovered during validation.

    Attributes:
        code: Stable machine-readable identifier. The UI switches
            on this, never on the human message.
        message: Human-readable description.
        path: JSON-pointer-ish path into the definition, when
            applicable (e.g. ``"triggers[0].expression"``).
        severity: ``"error"`` blocks activation; ``"warning"``
            does not.
    """

    code: str
    message: str
    path: str = ""
    severity: str = "error"


@dataclass(frozen=True, slots=True)
class ValidationResult:
    """Outcome of ``validate_automation``.

    Attributes:
        automation_id: The automation that was checked.
        valid: ``True`` when no ``error`` severity findings
            exist. Warnings do not affect ``valid``.
        errors: Tuple of ``error``-severity findings.
        warnings: Tuple of ``warning``-severity findings.
    """

    automation_id: str
    valid: bool
    errors: tuple[ValidationFinding, ...] = field(
        default_factory=tuple
    )
    warnings: tuple[ValidationFinding, ...] = field(
        default_factory=tuple
    )


async def validate_automation(
    *,
    session: AsyncSession,
    automation_id: str,
) -> ValidationResult:
    """Run structural checks against an automation definition.

    Args:
        session: Open ``AsyncSession`` (read only).
        automation_id: Row to validate. Missing row raises
            ``NotFoundError``.

    Returns:
        ``ValidationResult`` describing every finding. The caller
        decides whether to surface errors to the operator, block
        activation, or log warnings silently.
    """
    repo = SqlAutomationRepository(session)
    automation = await repo.get(automation_id)
    if automation is None:
        raise NotFoundError(
            f"Automation {automation_id!r} not found.",
            extra={"automation_id": automation_id},
        )

    errors: list[ValidationFinding] = []
    warnings: list[ValidationFinding] = []

    # ---- Workflow version ----------------------------------------
    if automation.workflow_version < 1:
        errors.append(
            ValidationFinding(
                code="workflow_version_invalid",
                message=(
                    "workflow_version must be >= 1."
                ),
                path="workflow_version",
            )
        )

    # ---- Model selection -----------------------------------------
    if not automation.model.provider_id:
        errors.append(
            ValidationFinding(
                code="model_provider_missing",
                message="model.provider_id is required.",
                path="model.provider_id",
            )
        )
    if not automation.model.model_id:
        errors.append(
            ValidationFinding(
                code="model_id_missing",
                message="model.model_id is required.",
                path="model.model_id",
            )
        )

    # ---- Triggers ------------------------------------------------
    if not automation.triggers:
        # Not an error today -- an automation without triggers is
        # only runnable manually, which is a legitimate state
        # during drafting. Flag it as a warning so the UI can
        # gently suggest adding one.
        warnings.append(
            ValidationFinding(
                code="no_triggers",
                message=(
                    "Automation has no triggers; it can only be "
                    "run manually."
                ),
                path="triggers",
                severity="warning",
            )
        )

    for idx, trigger in enumerate(automation.triggers):
        path = f"triggers[{idx}]"
        if not isinstance(trigger, dict):
            errors.append(
                ValidationFinding(
                    code="trigger_not_object",
                    message="Each trigger must be a JSON object.",
                    path=path,
                )
            )
            continue

        ttype = trigger.get("type")
        if not ttype:
            errors.append(
                ValidationFinding(
                    code="trigger_type_missing",
                    message="Trigger is missing its 'type' field.",
                    path=f"{path}.type",
                )
            )
            continue

        if ttype not in _VALID_TRIGGER_TYPES:
            errors.append(
                ValidationFinding(
                    code="trigger_type_invalid",
                    message=(
                        f"Unknown trigger type {ttype!r}. "
                        f"Allowed: {sorted(_VALID_TRIGGER_TYPES)}."
                    ),
                    path=f"{path}.type",
                )
            )
            continue

        if ttype == "schedule":
            expr = trigger.get("expression")
            if not expr or not isinstance(expr, str):
                errors.append(
                    ValidationFinding(
                        code="schedule_expression_missing",
                        message=(
                            "Schedule triggers require a cron "
                            "expression."
                        ),
                        path=f"{path}.expression",
                    )
                )
            tz = trigger.get("timezone")
            if tz is not None and not isinstance(tz, str):
                errors.append(
                    ValidationFinding(
                        code="schedule_timezone_invalid",
                        message=(
                            "timezone must be an IANA string "
                            "when supplied."
                        ),
                        path=f"{path}.timezone",
                    )
                )
        elif ttype == "event":
            event_type = trigger.get("event_type")
            if not event_type or not isinstance(event_type, str):
                errors.append(
                    ValidationFinding(
                        code="event_type_missing",
                        message=(
                            "Event triggers require an "
                            "'event_type'."
                        ),
                        path=f"{path}.event_type",
                    )
                )
        elif ttype == "condition":
            # Condition triggers are composition over a schedule:
            # they need the schedule fields too.
            expr = trigger.get("expression")
            if not expr:
                errors.append(
                    ValidationFinding(
                        code="condition_expression_missing",
                        message=(
                            "Condition triggers require an "
                            "'expression' to poll."
                        ),
                        path=f"{path}.expression",
                    )
                )
        # ``manual`` needs nothing.

    # ---- Budgets -------------------------------------------------
    for key, value in (automation.budgets or {}).items():
        if isinstance(value, (int, float)) and value < 0:
            errors.append(
                ValidationFinding(
                    code="budget_negative",
                    message=(
                        f"Budget field {key!r} must be >= 0."
                    ),
                    path=f"budgets.{key}",
                )
            )

    return ValidationResult(
        automation_id=automation.id,
        valid=len(errors) == 0,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )


__all__ = [
    "ValidationFinding",
    "ValidationResult",
    "validate_automation",
]
