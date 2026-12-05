# backend/omweb/automation/application/workflows/compile.py

"""Compile a JSON workflow payload into a validated ``WorkflowVersion``.

The compile step is the only place a user-supplied workflow is
turned into domain entities. Its job:

    1. Parse each raw step dict into a ``WorkflowStep``.
    2. Run structural validation (``domain/workflow/graph.analyze``):
       duplicate IDs, missing trigger, cycles, unreachable steps,
       steps that cannot reach END.
    3. Assemble the ``WorkflowVersion`` -- DO NOT persist. The
       caller (the workflows API endpoint) opens a session and
       calls ``SqlWorkflowRepository.add_version``.

Rationale for splitting compile from persist
--------------------------------------------
The ``POST /by-automation/{id}/validate`` endpoint calls the SAME
compile step but stops before persisting. Keeping the two phases
separate guarantees that a payload which passes validate cannot
suddenly fail when saved -- the only difference between the two
paths is the final `INSERT`.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.domain.workflow.definition import (
    WorkflowVersion,
    new_workflow_version,
)
from omweb.automation.domain.workflow.graph import (
    GraphAnalysis,
    analyze,
)
from omweb.automation.domain.workflow.step import (
    StepType,
    WorkflowStep,
)
from omweb.automation.shared.errors import ValidationError


def compile_steps(
    raw_steps: list[dict[str, Any]],
) -> tuple[WorkflowStep, ...]:
    """Parse raw step dicts into ``WorkflowStep`` entities.

    Field names are read verbatim from ``WorkflowStep``'s
    dataclass definition -- adding a field to the domain
    automatically becomes acceptable in JSON without this
    function changing. ``type`` is converted to ``StepType``;
    ``retry`` is kept as an opaque dict here and passed through
    (the domain's ``__post_init__`` decides whether to accept it
    as-is or reject it).

    Raises:
        ValidationError: on missing ``id`` / ``type``, unknown
            type, or any domain invariant failure from
            ``WorkflowStep.__post_init__``.
    """
    if not isinstance(raw_steps, list) or not raw_steps:
        raise ValidationError(
            "Workflow must have at least one step.",
            extra={"count": len(raw_steps) if isinstance(raw_steps, list) else -1},
        )

    compiled: list[WorkflowStep] = []
    for idx, raw in enumerate(raw_steps):
        if not isinstance(raw, dict):
            raise ValidationError(
                f"Step at index {idx} is not an object.",
                extra={"index": idx, "type": type(raw).__name__},
            )

        step_id = raw.get("id")
        if not step_id or not isinstance(step_id, str):
            raise ValidationError(
                f"Step at index {idx} is missing a string 'id'.",
                extra={"index": idx},
            )

        raw_type = raw.get("type")
        if not raw_type:
            raise ValidationError(
                f"Step {step_id!r} is missing 'type'.",
                extra={"step_id": step_id},
            )
        try:
            step_type = (
                StepType(raw_type)
                if isinstance(raw_type, str)
                else raw_type
            )
        except ValueError as exc:
            raise ValidationError(
                f"Step {step_id!r} has invalid type {raw_type!r}. "
                f"Allowed: {[t.value for t in StepType]}.",
                extra={"step_id": step_id, "type": raw_type},
            ) from exc

        retry_raw = raw.get("retry")
        retry_obj = None
        if isinstance(retry_raw, dict) and retry_raw:
            try:
                from omweb.automation.domain.execution.retry import (
                    RetryPolicy,
                )
                retry_obj = RetryPolicy(**retry_raw)
            except (ImportError, TypeError):
                # If the retry shape is unknown, defer to the
                # domain default rather than fail -- retry is
                # optional.
                retry_obj = None

        try:
            step = WorkflowStep(
                id=step_id,
                type=step_type,
                inputs=raw.get("inputs") or {},
                settings=raw.get("settings") or {},
                output_schema=raw.get("output_schema"),
                next_on_success=raw.get("next_on_success"),
                next_on_failure=raw.get("next_on_failure"),
                branches=raw.get("branches") or {},
                retry=retry_obj,
                timeout_seconds=int(raw.get("timeout_seconds", 60)),
                permission=raw.get("permission"),
            )
        except TypeError as exc:
            # A field the domain rejected was supplied by the caller.
            # Surface which one so the UI can fix it.
            raise ValidationError(
                f"Step {step_id!r} has invalid fields: {exc}",
                extra={"step_id": step_id},
            ) from exc

        compiled.append(step)

    return tuple(compiled)


def analyze_steps(
    steps: tuple[WorkflowStep, ...],
) -> GraphAnalysis:
    """Run structural analysis (``graph.analyze``).

    Re-raises the domain's ``ValidationError`` for duplicate IDs
    or missing/extra triggers.
    """
    return analyze(list(steps))


def structural_findings(
    analysis: GraphAnalysis,
) -> list[dict[str, Any]]:
    """Convert ``GraphAnalysis`` into UI-friendly findings."""
    findings: list[dict[str, Any]] = []
    if analysis.cycles:
        for cyc in analysis.cycles:
            findings.append({
                "code": "cycle",
                "severity": "error",
                "path": "workflow",
                "message": (
                    f"Workflow contains a cycle: "
                    f"{' -> '.join(cyc.path)}."
                ),
            })
    if analysis.unreachable:
        findings.append({
            "code": "unreachable_steps",
            "severity": "error",
            "path": "workflow",
            "message": (
                f"Steps unreachable from the trigger: "
                f"{sorted(analysis.unreachable)}."
            ),
        })
    if analysis.no_path_to_end:
        findings.append({
            "code": "no_path_to_end",
            "severity": "error",
            "path": "workflow",
            "message": (
                f"Steps without a path to an END step: "
                f"{sorted(analysis.no_path_to_end)}."
            ),
        })
    return findings


def compile_workflow_version(
    *,
    definition_id: str,
    version: int,
    raw_steps: list[dict[str, Any]],
    created_by: str,
    now_iso: str,
    metadata: dict[str, Any] | None = None,
) -> WorkflowVersion:
    """Compile + validate a workflow and return the version entity.

    Does NOT persist. The caller decides whether to save (POST)
    or just report findings (POST .../validate).

    Raises:
        ValidationError: on any parse or structural failure.
    """
    steps = compile_steps(raw_steps)
    analysis = analyze_steps(steps)

    errors = structural_findings(analysis)
    error_severity = [f for f in errors if f["severity"] == "error"]
    if error_severity:
        raise ValidationError(
            "Workflow validation failed.",
            extra={"findings": error_severity},
        )

    return new_workflow_version(
        definition_id=definition_id,
        version=version,
        steps=list(steps),
        created_by=created_by,
        now_iso=now_iso,
        metadata=metadata,
    )


__all__ = [
    "analyze_steps",
    "compile_steps",
    "compile_workflow_version",
    "structural_findings",
]
