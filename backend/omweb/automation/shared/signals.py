# backend/omweb/automation/shared/signals.py

"""Control-flow signals for the workflow engine.

Signals are distinct from errors:

* An **error** means something went wrong; the run is ``FAILED``
  (or the step is retried per its policy).
* A **signal** means "stop executing and transition the run to a
  non-failed, non-terminal state that requires external action
  before resuming." The plan (v2.0 §32, §38) enumerates these
  states: ``WAITING_APPROVAL`` today, ``WAITING_EVENT`` and
  ``WAITING_DELAY`` in future phases.

The workflow executor catches signals BEFORE the generic
``except Exception`` handler so that a signal does not become a
``FAILED`` run. This ordering is enforced structurally: signals
inherit from ``WorkflowSignal`` (not ``AutomationError``), and
``execute.py`` has a dedicated ``except RunPausedForApproval``
clause that precedes the generic one.

Signals carry structured metadata the executor persists onto the
run's ``error`` field so a UI can surface the waiting condition
without a second query.
"""

from __future__ import annotations


class WorkflowSignal(Exception):
    """Base class for non-error control-flow signals.

    Signals must NOT be treated as failures. They are caught
    explicitly by the executor's dispatch loop; the plan (§32)
    enumerates the states they produce as legitimate pauses.
    """


class RunPausedForApproval(WorkflowSignal):
    """Emitted when a step requires human approval before proceeding.

    The ``approval_id`` and ``decision_id`` are already persisted
    by the Policy Broker by the time this signal is raised, so the
    executor does not need to create them. It only transitions the
    run to ``WAITING_APPROVAL`` and stores the metadata on the
    run's ``error`` field.

    Attributes:
        approval_id: The pending ``approvals`` row's id. The UI
            uses this to link directly to the approval card.
        decision_id: The ``decisions`` audit row's id. Useful for
            cross-referencing the policy that triggered the pause.
        action_type: The action whose approval is pending. Shown
            to the operator in the approval UI.
        step_id: The step that raised the signal. Two steps in the
            same run may have pending approvals; this identifies
            which one is currently blocking.
    """

    def __init__(
        self,
        *,
        approval_id: str,
        decision_id: str,
        action_type: str,
        step_id: str,
    ) -> None:
        super().__init__(
            f"run paused for approval of {action_type!r} "
            f"(approval_id={approval_id})"
        )
        self.approval_id = approval_id
        self.decision_id = decision_id
        self.action_type = action_type
        self.step_id = step_id

    def as_error_payload(self) -> dict[str, str]:
        """Return the dict that ``execute.py`` stores on the run.

        Kept here (not in ``execute.py``) so the field names stay
        in sync with the class attributes. A future ``resume``
        endpoint that re-reads this payload can rely on the exact
        same keys.
        """
        return {
            "code": "waiting_approval",
            "approval_id": self.approval_id,
            "decision_id": self.decision_id,
            "action_type": self.action_type,
            "step_id": self.step_id,
        }


__all__ = ["RunPausedForApproval", "WorkflowSignal"]
