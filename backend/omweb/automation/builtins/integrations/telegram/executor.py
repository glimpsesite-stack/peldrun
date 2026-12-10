# backend/omweb/automation/builtins/integrations/telegram/executor.py

"""Executor for ``telegram.sendMessage``.

Flow
----
1. Read ``credential_refs["telegram"]`` → connection id (not a
   secret; the bot token lives in the connection's secret store and
   is resolved by the outbox worker at delivery time).
2. Read ``parameters`` (chat_id, text, parse_mode, ...).
3. Substitute ``{{path}}`` templates against ``context.data_context``.
4. Build an ``ActionRequest`` and ask the ``PolicyBroker``.
5. On allow: enqueue delivery via ``DeliveryPort``. Return success.
6. On deny: return error with the policy decision.
7. On approval-required: return error (approval resume is a future
   phase — the graph runtime cannot pause and resume yet).

The node does NOT talk to Telegram directly. Delivery happens in the
existing outbox worker, which resolves the connection's credentials
and calls the Telegram Bot API through the connector subprocess.
"""

from __future__ import annotations

from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.telegram.definition import (
    TELEGRAM_SEND_DEFINITION,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.ports.policy import ActionRequest
from omweb.automation.shared.errors import ExecutionError
from omweb.automation.shared.signals import RunPausedForApproval


class TelegramSendExecutor:
    """Enqueue a Telegram message for the outbox worker."""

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
                f"Node {node.id!r} (telegram.sendMessage) requires "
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

        # ─── 2. Resolve connection id ───────────────────────────
        connection_id = (node.credential_refs or {}).get("telegram")
        if not connection_id:
            raise ExecutionError(
                f"Node {node.id!r} (telegram.sendMessage) requires "
                f"a 'telegram' credential slot pointing at a "
                f"configured Telegram connection. Set "
                f"credential_refs['telegram'] = <connection_id> "
                f"on the node.",
                extra={
                    "reason": "missing_credential",
                    "node_id": node.id,
                    "credential_slot": "telegram",
                },
            )

        # ─── 3. Read + substitute parameters ────────────────────
        params = node.parameters or {}
        ctx = context.data_context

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
        if isinstance(raw_parse_mode, str) and raw_parse_mode:
            payload["parse_mode"] = raw_parse_mode
        if params.get("disable_notification"):
            payload["disable_notification"] = True

        # ─── 4. Authorize via policy broker ─────────────────────
        broker = context.services.require_policy_broker()
        automation_id = context.services.require_automation_id()
        request = ActionRequest(
            run_id=context.run_id,
            automation_id=automation_id,
            project_id=context.services.project_id,
            action_type="telegram",
            action_ref=None,
            payload=payload,
        )
        decision = await broker.authorize_action(
            request, now_iso=context.now_iso
        )

        if decision.requires_approval:
            # P1-1: pause the run for human approval. The graph
            # executor catches this, persists WAITING_APPROVAL in
            # the state, and re-raises to the worker, which
            # transitions the Run row and completes the queue
            # item. ``resume_run_after_approval`` later re-
            # enqueues the run; on the next attempt, the broker's
            # ``find_approved`` lookup returns the approved
            # decision, so the action proceeds without a second
            # pause.
            #
            # The ``node.id`` value is passed as ``step_id``
            # because ``RunPausedForApproval`` predates the V2
            # runtime and its field name reflects the V1
            # "step" terminology; the semantic meaning is
            # identical (the "thing that paused").
            raise RunPausedForApproval(
                approval_id=decision.approval_id or "",
                decision_id=decision.decision_id or "",
                action_type="telegram",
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
        # ``dispatch_inbound_event`` writes ``case_id`` onto the
        # trigger payload when the event matched a support
        # subscription, so the outbound message can be mirrored
        # into the case timeline. Missing case_id is legitimate
        # (an automation without support integration) --
        # enqueue_delivery accepts a run-only delivery in that case.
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
            channel_kind="telegram",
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


__all__ = ["TelegramSendExecutor"]
