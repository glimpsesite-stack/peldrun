# backend/omweb/automation/builtins/integrations/email/executor.py

"""Executor for ``email.send``.

Same flow as ``telegram.sendMessage``: build an ``ActionRequest``,
authorize via the policy broker, enqueue via the delivery port. The
outbox worker resolves SMTP credentials and dispatches through the
existing email connector.
"""

from __future__ import annotations

from typing import Any

from omweb.automation.application.delivery.enqueue import (
    enqueue_delivery,
)
from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.email.definition import (
    EMAIL_SEND_DEFINITION,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.ports.policy import ActionRequest
from omweb.automation.shared.errors import ExecutionError


def _substitute_recipients(
    raw: Any, ctx: dict
) -> list[str]:
    """Normalize a recipients field (string or list) to a list
    of non-empty strings with templates resolved."""
    if isinstance(raw, str):
        resolved = substitute(raw, ctx)
        if not isinstance(resolved, str):
            return []
        resolved = resolved.strip()
        return [resolved] if resolved else []
    if isinstance(raw, list):
        out: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                continue
            resolved = substitute(item, ctx)
            if isinstance(resolved, str) and resolved.strip():
                out.append(resolved.strip())
        return out
    return []


class EmailSendExecutor:
    """Enqueue an email for the outbox worker."""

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
                f"Node {node.id!r} (email.send) requires "
                f"ExecutionServices, but none was provided.",
                extra={
                    "reason": "missing_services",
                    "node_id": node.id,
                },
            )

        # ─── 2. Resolve connection id ───────────────────────────
        connection_id = (node.credential_refs or {}).get("email")
        if not connection_id:
            raise ExecutionError(
                f"Node {node.id!r} (email.send) requires an "
                f"'email' credential slot pointing at a configured "
                f"Email connection.",
                extra={
                    "reason": "missing_credential",
                    "node_id": node.id,
                    "credential_slot": "email",
                },
            )

        # ─── 3. Read + substitute parameters ────────────────────
        params = node.parameters or {}
        ctx = context.data_context

        to = _substitute_recipients(params.get("to"), ctx)
        if not to:
            raise ExecutionError(
                f"Node {node.id!r}: 'to' must resolve to at least "
                f"one non-empty address.",
                extra={
                    "reason": "empty_recipients",
                    "node_id": node.id,
                    "field": "to",
                },
            )

        cc = _substitute_recipients(params.get("cc"), ctx)
        bcc = _substitute_recipients(params.get("bcc"), ctx)

        raw_subject = params.get("subject")
        if not isinstance(raw_subject, str):
            raise ExecutionError(
                f"Node {node.id!r}: 'subject' must be a string.",
                extra={
                    "reason": "invalid_subject",
                    "node_id": node.id,
                },
            )
        subject = substitute(raw_subject, ctx)
        if not isinstance(subject, str) or not subject.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'subject' resolved to an empty "
                f"string.",
                extra={
                    "reason": "empty_subject",
                    "node_id": node.id,
                },
            )

        raw_body = params.get("body")
        if not isinstance(raw_body, str):
            raise ExecutionError(
                f"Node {node.id!r}: 'body' must be a string.",
                extra={
                    "reason": "invalid_body",
                    "node_id": node.id,
                },
            )
        body = substitute(raw_body, ctx)
        if not isinstance(body, str) or not body.strip():
            raise ExecutionError(
                f"Node {node.id!r}: 'body' resolved to an empty "
                f"string.",
                extra={
                    "reason": "empty_body",
                    "node_id": node.id,
                },
            )

        payload: dict = {
            "to": to,
            "subject": subject,
            "body": body,
        }
        raw_html = params.get("html_body")
        if isinstance(raw_html, str) and raw_html.strip():
            html = substitute(raw_html, ctx)
            if isinstance(html, str) and html.strip():
                payload["html_body"] = html
        if cc:
            payload["cc"] = cc
        if bcc:
            payload["bcc"] = bcc

        # ─── 4. Authorize via policy broker ─────────────────────
        broker = context.services.require_policy_broker()
        automation_id = context.services.require_automation_id()
        request = ActionRequest(
            run_id=context.run_id,
            automation_id=automation_id,
            project_id=context.services.project_id,
            action_type="email",
            action_ref=None,
            payload=payload,
        )
        decision = await broker.authorize_action(
            request, now_iso=context.now_iso
        )

        if decision.requires_approval:
            return NodeResult(
                output={
                    "status": "requires_approval",
                    "approval_id": decision.approval_id or "",
                    "decision_id": decision.decision_id or "",
                    "message": (
                        "Policy requires human approval for this "
                        "email. Approval-driven pause/resume is "
                        "not yet wired into the graph runtime."
                    ),
                },
                selected_outputs=("error",),
                metadata={
                    "reason": "approval_required",
                    "decision_id": decision.decision_id,
                },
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

        item = await enqueue_delivery(
            run_id=context.run_id,
            connection_id=connection_id,
            channel_kind="email",
            payload=payload,
            idempotency_key=idempotency_key,
            delivery_port=delivery_port,
            now_iso=context.now_iso,
        )

        return NodeResult(
            output={
                "status": "queued",
                "outbox_item_id": item.id,
                "outbox_status": item.status,
                "to": to,
                "subject": subject,
                "connection_id": connection_id,
            },
            selected_outputs=("success",),
            metadata={"decision_id": decision.decision_id},
        )


__all__ = ["EmailSendExecutor"]
