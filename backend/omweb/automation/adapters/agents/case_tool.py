# backend/omweb/automation/adapters/agents/case_tool.py

"""Agent tool: create a support case (or reuse an existing one).

Wired into ``agent.run`` via the ``case.create`` capability
provider node. When the workflow author connects the
``case.create`` node's ``tools`` output to the agent's
``tools`` input, this tool becomes callable and the LLM
decides per-conversation whether a case is worth creating.

Behaviour
---------
1. **Reuse-first.** If an open case already exists for the
   same contact in the same project, return that case. This
   prevents "one case per message" -- the exact complaint
   operators have about eager creation.
2. **``force_new=True`` overrides reuse.** Used when the agent
   explicitly wants a separate case for a distinct issue
   (e.g. a second product complaint in the same conversation).
3. **Status is ``open``.** Escalation to a human is a separate
   action (``escalate_case``); this tool only opens the case.
4. **Never raises.** All errors become ``ToolResult(is_error=True)``
   so the agent can retry, apologize, or escalate.
5. **Output is wrapped as untrusted.** The tool echoes the
   case subject back to the LLM. In a multi-turn workflow, an
   earlier turn could have injected text into that subject;
   wrapping keeps the LLM treating it as DATA not instructions.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from peldrun.tools.contract import ToolResult

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.domain.support.case import new_case
from omweb.automation.ports.agent_run import CaseContext
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.errors import (
    NotFoundError,
    ValidationError,
)
from omweb.automation.shared.security.untrusted import (
    wrap_tool_output,
)


logger = logging.getLogger(
    "omweb.automation.adapters.agents.case_tool"
)


_CASE_CREATE_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "subject": {
            "type": "string",
            "description": (
                "Short title for the case, in the customer's "
                "language (e.g. 'تسريب في المنتج', 'Refund "
                "request'). Omit when the conversation has not "
                "yet revealed a specific topic."
            ),
        },
        "priority": {
            "type": "string",
            "enum": ["low", "normal", "high", "urgent"],
            "default": "normal",
            "description": (
                "Importance of this case. Use 'urgent' only for "
                "production outages or safety issues; 'high' "
                "for blocking problems; 'normal' as the default; "
                "'low' for informational follow-ups."
            ),
        },
        "force_new": {
            "type": "boolean",
            "default": False,
            "description": (
                "When True, create a NEW case even if one is "
                "already open for this contact. Use only when "
                "the current conversation is about a distinct "
                "issue that deserves its own case. Leave False "
                "for the common case."
            ),
        },
    },
    "required": [],
    "additionalProperties": False,
}


_CASE_CREATE_DESCRIPTION = (
    "Create a support case for the current conversation, or "
    "return the one that is already open for this contact. "
    "A case is the persistent record an operator uses to "
    "review, escalate, and resolve a customer request. Call "
    "this tool when the conversation is worth tracking as a "
    "case (a real issue, not a greeting). Returns the case "
    "id and whether it was newly created."
)


def build_case_create_tool(
    *,
    case_context: CaseContext,
    workspace_root: str,
    run_id: str,
):
    """Return a ``WebToolAdapter`` for ``case_create``."""
    from omweb.adapters.core_adapter import WebToolAdapter

    async def _execute_case_create(
        subject: str | None = None,
        priority: str = "normal",
        force_new: bool = False,
    ) -> ToolResult:
        # --- Validate priority -------------------------------------
        if priority not in ("low", "normal", "high", "urgent"):
            return ToolResult(
                output=wrap_tool_output(
                    f"Error: priority {priority!r} is not allowed. "
                    f"Use one of: low, normal, high, urgent.",
                    tool_name="case_create",
                    run_id=run_id,
                ),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "INVALID_PRIORITY",
                    "priority": priority,
                },
            )

        # --- Normalize subject -------------------------------------
        clean_subject: str | None = None
        if isinstance(subject, str) and subject.strip():
            clean_subject = subject.strip()[:500]

        # --- Timestamp ---------------------------------------------
        now_iso = to_iso(SystemClock().now())

        # --- Act ---------------------------------------------------
        try:
            async with case_context.session_factory() as sess:
                repo = SqlSupportRepository(sess)

                # Reuse-first (unless force_new).
                if not force_new:
                    # Priority 1: the case dispatch_inbound_event
                    # already created for THIS run. Using it
                    # directly eliminates any race between the
                    # dispatch commit and the agent's tool call.
                    existing = None
                    if case_context.case_id:
                        existing = await repo.get_case(
                            case_context.case_id
                        )

                    # Priority 2: any other open case for the same
                    # contact in the same project (covers handback
                    # flows where the operator's case is older
                    # than the inbound dispatch case).
                    if existing is None:
                        existing = (
                            await repo.find_open_case_for_contact(
                                contact_id=case_context.contact_id,
                                project_id=case_context.project_id,
                            )
                        )

                    if existing is not None:
                        logger.info(
                            "case_create_tool.reused",
                            extra={
                                "run_id": run_id,
                                "case_id": existing.id,
                                "source": (
                                    "trigger_case_id"
                                    if case_context.case_id
                                    == existing.id
                                    else "contact_lookup"
                                ),
                            },
                        )
                        return ToolResult(
                            output=wrap_tool_output(
                                f"Reused existing case "
                                f"{existing.id} "
                                f"(status: {existing.status.value}). "
                                f"No new case was created.",
                                tool_name="case_create",
                                run_id=run_id,
                            ),
                            exit_code=0,
                            is_error=False,
                            metadata={
                                "case_id": existing.id,
                                "is_new": False,
                                "reused": True,
                                "status": existing.status.value,
                            },
                        )

                # Create new.
                thread_key = (
                    case_context.external_thread_key
                    or f"agent-{uuid.uuid4().hex[:8]}"
                )
                created = new_case(
                    project_id=case_context.project_id,
                    contact_id=case_context.contact_id,
                    connection_id=case_context.connection_id,
                    external_thread_key=thread_key,
                    now_iso=now_iso,
                    subject=clean_subject,
                    priority=priority,
                )
                await repo.add_case(created)
                await sess.commit()

                logger.info(
                    "case_create_tool.created",
                    extra={
                        "run_id": run_id,
                        "case_id": created.id,
                        "project_id": case_context.project_id,
                        "contact_id": case_context.contact_id,
                        "priority": priority,
                        "force_new": force_new,
                    },
                )

                return ToolResult(
                    output=wrap_tool_output(
                        f"Created case {created.id} "
                        f"(subject: {clean_subject or '(none)'}, "
                        f"priority: {priority}).",
                        tool_name="case_create",
                        run_id=run_id,
                    ),
                    exit_code=0,
                    is_error=False,
                    metadata={
                        "case_id": created.id,
                        "is_new": True,
                        "reused": False,
                        "subject": clean_subject,
                        "priority": priority,
                    },
                )

        except ValidationError as exc:
            logger.warning(
                "case_create_tool.validation_error",
                extra={"run_id": run_id, "error": str(exc)},
            )
            return ToolResult(
                output=wrap_tool_output(
                    f"Case creation rejected: {exc}",
                    tool_name="case_create",
                    run_id=run_id,
                ),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "VALIDATION_ERROR",
                    "detail": str(exc),
                },
            )
        except NotFoundError as exc:
            logger.warning(
                "case_create_tool.not_found",
                extra={"run_id": run_id, "error": str(exc)},
            )
            return ToolResult(
                output=wrap_tool_output(
                    f"Case creation failed: {exc}",
                    tool_name="case_create",
                    run_id=run_id,
                ),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "NOT_FOUND",
                    "detail": str(exc),
                },
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "case_create_tool.unexpected_error",
                extra={"run_id": run_id, "error": str(exc)},
            )
            return ToolResult(
                output=wrap_tool_output(
                    f"Case creation failed: {exc}",
                    tool_name="case_create",
                    run_id=run_id,
                ),
                exit_code=1,
                is_error=True,
                metadata={
                    "error_code": "CASE_CREATE_FAILED",
                    "detail": str(exc),
                },
            )

    return WebToolAdapter(
        name="case_create",
        description=_CASE_CREATE_DESCRIPTION,
        parameters=_CASE_CREATE_PARAMETERS,
        executor=_execute_case_create,
        workspace_root=str(workspace_root),
    )


__all__ = ["build_case_create_tool"]
