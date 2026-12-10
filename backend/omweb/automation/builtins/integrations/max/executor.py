# backend/omweb/automation/builtins/integrations/max/executor.py

"""Executor for ``max.sendMessage``.

Flow (mirrors ``telegram.sendMessage``):
----
1. Read ``credential_refs["max"]`` → connection id (not a
   secret; the access token lives in the connection's secret
   store and is resolved by the outbox worker at delivery time).
2. Read ``parameters`` (chat_id, text, parse_mode).
3. Substitute ``{{path}}`` templates against ``context.data_context``.
4. Build an ``ActionRequest`` and ask the ``PolicyBroker``.
5. On allow: enqueue delivery via ``DeliveryPort``. Return success.
6. On deny: return error with the policy decision.
7. On approval-required: raise ``RunPausedForApproval`` so the
   V2 runtime pauses and resumes correctly after a human decision.

The node does NOT talk to MAX directly. Delivery happens in the
existing outbox worker, which resolves the connection's
credentials and calls the MAX Bot API through the connector
subprocess (``MaxConnector`` in webhook or polling mode).
"""

from __future__ import annotations

from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.application.workflows.template import substitute
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.ports.policy import ActionRequest
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.signals import RunPausedForApproval


class MaxSendExecutor:
    """Enqueue a MAX message for the outbox worker."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        # ─── 1. Validate services ───────────────────────────────
        if context.services is None:
            raise ExecutionError(
                f"Node {node.id!r} (max.sendMessage) requires "
                f"ExecutionServices, but none was provided. This "
                f"happens when the graph is run without a full "
                f"RunWorker (e.g. ad-hoc test invocations). Wire "
                f"the node through /api/automation/v2/workflows/"
                f"{{id}}/test for a proper test run.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )

        # ─── 2. Read parameters first (we need connection_id) ───
        params = node.parameters or {}
        ctx = context.data_context

        # ─── 3. Resolve connection id ───────────────────────────
        # Try the explicit UI parameter first, then fallback to credential_refs.
        connection_id = params.get("connection_id")
        if not connection_id:
            connection_id = (node.credential_refs or {}).get("max")

        if not connection_id:
            raise ExecutionError(
                f"Node {node.id!r} (max.sendMessage) requires "
                f"a 'connection_id' parameter or a 'max' credential slot. "
                f"Please select a MAX connection in the node settings.",
                extra={
                    "reason": "missing_credential",
                    "node_id": node.id,
                },
            )

        raw_chat_id = params.get("chat_id")
        if not isinstance(raw_chat_id, (str, int)):
            raise ExecutionError(
                f"Node {node.id!r}: 'chat_id' must be a string or "
                f"number.",
                extra={
                    "reason": "invalid_chat_id",
                    "node_id": node.id,
                },
            )
        chat_id = str(substitute(str(raw_chat_id), ctx)).strip()
        if not chat_id:
            raise ExecutionError(
                f"Node {node.id!r}: 'chat_id' resolved to an empty "
                f"string.",
                extra={
                    "reason": "empty_chat_id",
                    "node_id": node.id,
                },
            )

        raw_text = params.get("text")
        if not isinstance(raw_text, str):
            raise ExecutionError(
                f"Node {node.id!r}: 'text' must be a string.",
                extra={
                    "reason": "invalid_text",
                    "node_id": node.id,
                },
            )
        text = substitute(raw_text, ctx)
        if not isinstance(text, str) or not text.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'text' resolved to an empty "
                f"string.",
                extra={
                    "reason": "empty_text",
                    "node_id": node.id,
                },
            )

        payload: dict = {"chat_id": chat_id, "text": text}
        raw_parse_mode = params.get("parse_mode")
        if (
            isinstance(raw_parse_mode, str)
            and raw_parse_mode.strip()
        ):
            payload["parse_mode"] = raw_parse_mode.strip()

        # ─── 4. Authorize via policy broker ─────────────────────
        broker = context.services.require_policy_broker()
        automation_id = context.services.require_automation_id()
        request = ActionRequest(
            run_id=context.run_id,
            automation_id=automation_id,
            project_id=context.services.project_id,
            action_type="max",
            action_ref=None,
            payload=payload,
        )
        decision = await broker.authorize_action(
            request, now_iso=context.now_iso
        )

        if decision.requires_approval:
            # P1-1: pause the run for human approval.
            raise RunPausedForApproval(
                approval_id=decision.approval_id or "",
                decision_id=decision.decision_id or "",
                action_type="max",
                step_id=node.id,
            )

        if not decision.is_allow:
            return NodeResult(
                output={
                    "status": "denied",
                    "reason_code": decision.reason_code,
                    "decision_id": decision.decision_id or "",
                },
                selected_outputs=("error",),
                metadata={
                    "reason": "policy_denied",
                    "decision_id": decision.decision_id,
                },
            )

        # ─── 5. Enqueue delivery ────────────────────────────────
        delivery_port = context.services.require_delivery_port()
        idempotency_key = f"{context.run_id}:{node.id}"

        # Resolve the support case this run belongs to (when any).
        # Mirrors telegram/executor.py -- see its comment for the
        # full rationale.
        _case_id: str | None = None
        if isinstance(ctx, dict):
            _trigger = ctx.get("trigger")
            if isinstance(_trigger, dict):
                _raw_case_id = _trigger.get("case_id")
                if (
                    isinstance(_raw_case_id, str)
                    and _raw_case_id.strip()
                ):
                    _case_id = _raw_case_id.strip()

        item = await enqueue_delivery(
            run_id=context.run_id,
            case_id=_case_id,
            connection_id=connection_id,
            channel_kind="max",
            payload=payload,
            idempotency_key=idempotency_key,
            delivery_port=delivery_port,
            now_iso=context.now_iso,
            create_case_message=True,
        )

        return NodeResult(
            output={
                "status": "queued",
                "outbox_item_id": item.id,
                "outbox_status": item.status,
                "chat_id": chat_id,
                "connection_id": connection_id,
            },
            selected_outputs=("success",),
            metadata={"decision_id": decision.decision_id},
        )


__all__ = ["MaxSendExecutor"]
