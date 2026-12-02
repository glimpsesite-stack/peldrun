# backend/omweb/automation/domain/workflow/validator.py

"""Full workflow validation layer.

Combines `WorkflowStep.__post_init__` (per-step rules) with graph
analysis (`graph.analyze`) and adds workflow-level business rules:

  1. All step types must be supported in V1 (plan §4.3).
  2. All transition targets must reference existing steps.
  3. Exactly one trigger step (enforced by `find_entry`).
  4. At least one END step.
  5. No cycles (plan §4.4 rule 3).
  6. All steps reachable from the trigger.
  7. Every step has a path to an END step.
  8. Condition steps declare non-empty branches to existing targets.
  9. No orphan outgoing transitions on END steps (enforced by step).

The validator returns a structured `ValidationReport` instead of
raising on the first error, so the API layer can return ALL problems
at once (matching the `POST /automations/{id}/validate` contract).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from omweb.automation.domain.workflow.graph import analyze
from omweb.automation.domain.workflow.step import (
    V1_STEP_TYPES,
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """A single validation problem."""

    code: str
    message: str
    step_id: str | None = None


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """Full validation output for a workflow version."""

    ok: bool
    issues: tuple[ValidationIssue, ...] = field(default_factory=tuple)

    def raise_if_invalid(self) -> None:
        """Raise `ValidationError` when the report contains issues.

        The error's `extra` field carries the structured issue list so
        the API layer can pass them through to the client unchanged.
        """
        if self.ok:
            return
        raise ValidationError(
            "Workflow validation failed.",
            extra={
                "issues": [
                    {
                        "code": i.code,
                        "message": i.message,
                        "step_id": i.step_id,
                    }
                    for i in self.issues
                ]
            },
        )


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------


def validate_steps(
    steps: list[WorkflowStep] | tuple[WorkflowStep, ...],
) -> ValidationReport:
    """Validate a workflow's steps end-to-end.

    Args:
        steps: Workflow step tuple/list.

    Returns:
        A `ValidationReport` listing every issue found. If any issue
        exists, `report.ok` is False and `report.issues` is non-empty.
    """
    issues: list[ValidationIssue] = []

    # --- Empty workflow ------------------------------------------------
    if not steps:
        return ValidationReport(
            ok=False,
            issues=(
                ValidationIssue(
                    code="empty_workflow",
                    message="Workflow must contain at least one step.",
                ),
            ),
        )

    # --- Duplicate step IDs -------------------------------------------
    # This MUST run before reference-integrity checks: collapsing
    # duplicates into a set would otherwise make every transition
    # reference to the "hidden" duplicate look like an unknown target,
    # producing misleading "unknown_transition_target" errors.
    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    for step in steps:
        if step.id in seen_ids:
            duplicate_ids.add(step.id)
        else:
            seen_ids.add(step.id)
    if duplicate_ids:
        issues.extend(
            ValidationIssue(
                code="duplicate_step_id",
                message=(
                    f"Step ID '{sid}' is declared more than once."
                ),
                step_id=sid,
            )
            for sid in sorted(duplicate_ids)
        )
        return ValidationReport(ok=False, issues=tuple(issues))

    # --- Per-step type support ----------------------------------------
    for step in steps:
        if step.type not in V1_STEP_TYPES:
            issues.append(
                ValidationIssue(
                    code="step_type_not_supported",
                    message=(
                        f"Step type '{step.type.value}' is not "
                        f"supported in this release."
                    ),
                    step_id=step.id,
                )
            )

    # --- Reference integrity ------------------------------------------
    step_ids = {s.id for s in steps}
    for step in steps:
        for target in step.outgoing_targets():
            if target not in step_ids:
                issues.append(
                    ValidationIssue(
                        code="unknown_transition_target",
                        message=(
                            f"Step '{step.id}' references unknown "
                            f"target '{target}'."
                        ),
                        step_id=step.id,
                    )
                )
        # Condition branch targets must be present too.
        if step.type == StepType.CONDITION:
            for branch_key, branch_target in step.branches.items():
                if not branch_target:
                    issues.append(
                        ValidationIssue(
                            code="empty_branch_target",
                            message=(
                                f"Condition step '{step.id}' has an "
                                f"empty target for branch "
                                f"'{branch_key}'."
                            ),
                            step_id=step.id,
                        )
                    )

    # --- If any of the above failed, we cannot safely run graph
    #     analysis (unknown targets would confuse it). Return now.
    if issues:
        return ValidationReport(ok=False, issues=tuple(issues))

    # --- Structural analysis ------------------------------------------
    try:
        analysis = analyze(steps)
    except ValidationError as exc:
        # Raised by find_entry / build_adjacency (duplicate IDs,
        # missing trigger). Convert to a report issue.
        return ValidationReport(
            ok=False,
            issues=(
                ValidationIssue(
                    code="structural_error",
                    message=str(exc),
                ),
            ),
        )

    # --- At least one END step ---------------------------------------
    has_end = any(s.type == StepType.END for s in steps)
    if not has_end:
        issues.append(
            ValidationIssue(
                code="no_end_step",
                message="Workflow must contain at least one END step.",
            )
        )

    # --- Cycles -------------------------------------------------------
    for cycle in analysis.cycles:
        issues.append(
            ValidationIssue(
                code="cycle_detected",
                message=(
                    "Workflow contains a cycle: "
                    + " -> ".join(cycle.path)
                ),
            )
        )

    # --- Unreachable steps -------------------------------------------
    for step_id in sorted(analysis.unreachable):
        issues.append(
            ValidationIssue(
                code="unreachable_step",
                message=(
                    f"Step '{step_id}' is not reachable from the "
                    f"trigger '{analysis.entry_id}'."
                ),
                step_id=step_id,
            )
        )

    # --- Steps without a path to END ---------------------------------
    for step_id in sorted(analysis.no_path_to_end):
        issues.append(
            ValidationIssue(
                code="no_path_to_end",
                message=(
                    f"Step '{step_id}' has no path leading to an "
                    f"END step."
                ),
                step_id=step_id,
            )
        )

    return ValidationReport(ok=not issues, issues=tuple(issues))


# ---------------------------------------------------------------------------
# Convenience wrapper
# ---------------------------------------------------------------------------


def validate_or_raise(
    steps: list[WorkflowStep] | tuple[WorkflowStep, ...],
) -> None:
    """Validate and raise `ValidationError` on any issue."""
    validate_steps(steps).raise_if_invalid()
