# backend/omweb/automation/domain/workflow/step.py

"""Workflow step model (pure domain).

A Workflow is a directed graph of steps. Each step declares:
  * its type (trigger, ai_task, action, ...),
  * input/output schemas,
  * execution settings (retry, timeout, permission),
  * transition rules (which step to go to next).

Rules (plan §4.4):
  * Every step has a stable ID unique within its workflow.
  * Terminal types (`end`) have no outgoing transitions.
  * `action` steps MUST declare a `permission` string.
  * `ai_task` steps MUST declare an `output_schema` (used for
    structured output validation — plan §8.3).

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Step types (plan §4.3)
# ---------------------------------------------------------------------------


class StepType(StrEnum):
    """All recognized step types.

    Phase 4 (workflow engine) implements the first eight; the last
    three are reserved for later phases without breaking the domain.
    """

    TRIGGER = "trigger"
    AI_TASK = "ai_task"
    ACTION = "action"
    CONDITION = "condition"
    TRANSFORM = "transform"
    DELAY = "delay"
    APPROVAL = "approval"
    END = "end"
    # Reserved for later phases (plan §4.3).
    PARALLEL = "parallel"
    MERGE = "merge"
    LOOP = "loop"


#: Types implemented in the first release. Others raise at compile time.
V1_STEP_TYPES: frozenset[StepType] = frozenset(
    {
        StepType.TRIGGER,
        StepType.AI_TASK,
        StepType.ACTION,
        StepType.CONDITION,
        StepType.TRANSFORM,
        StepType.DELAY,
        StepType.APPROVAL,
        StepType.END,
    }
)


# ---------------------------------------------------------------------------
# Retry / timeout settings
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Retry policy for a single step."""

    max_attempts: int = 1
    initial_backoff_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    max_backoff_seconds: float = 60.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValidationError("max_attempts must be >= 1.")
        if self.initial_backoff_seconds < 0:
            raise ValidationError("initial_backoff_seconds must be >= 0.")
        if self.backoff_multiplier < 1.0:
            raise ValidationError("backoff_multiplier must be >= 1.")
        if self.max_backoff_seconds < self.initial_backoff_seconds:
            raise ValidationError(
                "max_backoff_seconds must be >= initial_backoff_seconds."
            )


# ---------------------------------------------------------------------------
# Step
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WorkflowStep:
    """A single node in a workflow graph.

    Attributes:
        id: Stable identifier, unique within the workflow.
        type: Step type (see `StepType`).
        inputs: Mapping of input name -> serialized expression/ref.
        settings: Type-specific settings (e.g. model override, url).
        output_schema: JSON Schema for the step's output (required for
            AI tasks, optional otherwise).
        next_on_success: ID of the next step on success.
        next_on_failure: ID of the next step on failure (optional).
        branches: For `condition` steps, mapping condition-key -> next id.
        retry: Retry policy for this step.
        timeout_seconds: Hard execution timeout.
        permission: Required permission string for `action` steps.
    """

    id: str
    type: StepType
    inputs: dict[str, Any] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    next_on_success: str | None = None
    next_on_failure: str | None = None
    branches: dict[str, str] = field(default_factory=dict)
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    timeout_seconds: int = 300
    permission: str | None = None

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def __post_init__(self) -> None:
        if not self.id or not self.id.strip():
            raise ValidationError("WorkflowStep.id must be non-empty.")

        if self.timeout_seconds <= 0:
            raise ValidationError("timeout_seconds must be > 0.")

        # `action` steps must declare a permission (plan §4.4 rule 5).
        if self.type == StepType.ACTION and not self.permission:
            raise ValidationError(
                f"Action step '{self.id}' must declare a permission."
            )

        # `ai_task` steps must declare a structured output schema.
        if self.type == StepType.AI_TASK and not self.output_schema:
            raise ValidationError(
                f"AI task step '{self.id}' must declare output_schema."
            )

        # `condition` steps must declare at least one branch.
        if self.type == StepType.CONDITION and not self.branches:
            raise ValidationError(
                f"Condition step '{self.id}' must declare branches."
            )

        # Terminal step must NOT declare outgoing transitions.
        if self.type == StepType.END:
            if any(
                x is not None
                for x in (self.next_on_success, self.next_on_failure)
            ) or self.branches:
                raise ValidationError(
                    f"End step '{self.id}' must not declare transitions."
                )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @property
    def is_terminal(self) -> bool:
        return self.type == StepType.END

    def outgoing_targets(self) -> set[str]:
        """Return the set of step IDs this step can transition to."""
        targets: set[str] = set(self.branches.values())
        if self.next_on_success:
            targets.add(self.next_on_success)
        if self.next_on_failure:
            targets.add(self.next_on_failure)
        return targets
