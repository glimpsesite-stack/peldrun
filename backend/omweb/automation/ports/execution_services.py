# backend/omweb/automation/ports/execution_services.py

"""Optional service bag injected into NodeExecutor via ExecutionContext.

Some node types need external services that are scoped to the current
run's automation (policy enforcement, outbound delivery, AI gateway).
Rather than baking these into ExecutionContext's signature (which
would make it a kitchen sink and break existing tests), we bundle
them into an optional ``ExecutionServices`` object that callers can
attach.

Executors that need a specific service MUST check for ``None`` and
raise ``ExecutionError`` with a clear message when it is missing.
A missing service is not a programming error — some runtimes (unit
tests, the ``/test`` endpoint that runs without a full automation
context) legitimately provide fewer services.

Design rules
------------
* **All fields are optional.** No executor may assume any service is
  available unless the node's ``requires_credentials`` flag or its
  capability set implies it.
* **Protocols, not concrete classes.** Services are typed against
  their ports (``PolicyBrokerPort``, ``DeliveryPort``,
  ``ModelGateway``), so adapters can be swapped without touching
  executors.
* **Immutable.** ``frozen=True`` prevents accidental mutation across
  the run's lifetime.
* **No business logic.** This is a container, not a service locator.
  Do not add ``get_*()`` methods that lazily build services.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass

from omweb.automation.ports.delivery import DeliveryPort
from omweb.automation.ports.model_gateway import ModelGateway
from omweb.automation.ports.policy import PolicyBrokerPort


@dataclass(frozen=True, slots=True)
class ExecutionServices:
    """Optional services available to node executors.

    Attributes:
        policy_broker: Authorizes Action nodes (Telegram, Email,
            HTTP-with-side-effects). Provides allow/deny/approval
            decisions.
        delivery_port: Enqueues outbound messages to the outbox.
            Telegram and Email nodes use this rather than calling
            APIs directly.
        model_gateway: Executes structured AI generations. AI
            nodes use this.
        automation_id: The automation the current run belongs to.
            Passed to ``ActionRequest`` so policies evaluate
            against the correct scope.
        project_id: The project scope of the automation (None for
            global-scope automations). Also passed to
            ``ActionRequest``.
    """

    policy_broker: PolicyBrokerPort | None = None
    delivery_port: DeliveryPort | None = None
    model_gateway: ModelGateway | None = None
    automation_id: str | None = None
    project_id: str | None = None
    default_model: Any | None = None
    """``ModelSelection`` from ``domain.automation.entity``. Typed
    as ``Any`` to avoid a circular import — the entity module
    imports from ``ports`` transitively. ``ai.task`` uses this
    when the node does not specify its own model."""

    # ------------------------------------------------------------------
    # Convenience constructors
    # ------------------------------------------------------------------

    def require_policy_broker(self) -> PolicyBrokerPort:
        """Return the policy broker, or raise a clear error."""
        if self.policy_broker is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a PolicyBroker, but none is "
                "available in the execution context. Ensure the "
                "caller built ExecutionServices with a policy_broker.",
                extra={"reason": "missing_service", "service": "policy_broker"},
            )
        return self.policy_broker

    def require_delivery_port(self) -> DeliveryPort:
        if self.delivery_port is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a DeliveryPort, but none is "
                "available in the execution context.",
                extra={"reason": "missing_service", "service": "delivery_port"},
            )
        return self.delivery_port

    def require_model_gateway(self) -> ModelGateway:
        if self.model_gateway is None:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires a ModelGateway, but none is "
                "available in the execution context.",
                extra={"reason": "missing_service", "service": "model_gateway"},
            )
        return self.model_gateway

    def require_automation_id(self) -> str:
        if not self.automation_id:
            from omweb.automation.shared.errors import ExecutionError

            raise ExecutionError(
                "This node requires an automation_id, but none is "
                "available in the execution context.",
                extra={"reason": "missing_service", "service": "automation_id"},
            )
        return self.automation_id


__all__ = ["ExecutionServices"]
