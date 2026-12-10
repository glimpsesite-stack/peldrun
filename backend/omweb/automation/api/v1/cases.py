# backend/omweb/automation/api/v1/cases.py

"""HTTP endpoints for the Support Application (Phase 13).

Mounted under ``/api/automation/v1/cases`` by
``api/v1/router.py``:

    GET    /                          list cases
    GET    /{case_id}                 case detail
    GET    /{case_id}/messages        full message list
    GET    /{case_id}/timeline        timeline (messages grouped for the UI)
    POST   /{case_id}/drafts          record an AI/operator draft
    POST   /{case_id}/reply           send a reply (draft or inline text)
    POST   /{case_id}/escalate        hand the case to a human
    POST   /{case_id}/status          explicit lifecycle transition
    POST   /{case_id}/tasks           create a project task linked to the case

Ordering of the endpoints mirrors the operator's workflow: see the
queue, open a case, read the thread, draft, approve/send, or hand
off.

Design invariants
-----------------

* **No direct channel calls.** ``/reply`` writes to the outbox and
  returns the queued delivery. The outbox worker performs the send
  (see ``application/support/reply.py``).

* **Every write carries an actor.** Escalation, status changes and
  replies all record who did it, because the case timeline is the
  audit record a support lead reads after an incident.

* **Idempotency is explicit.** ``/reply`` requires an
  ``Idempotency-Key`` header (or a ``reply_key`` body field). A
  duplicate click must not send two messages to a customer.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field

from omweb.automation.adapters.persistence.repositories.support_repo import (
    CaseWithContact,
    SqlSupportRepository,
)
from omweb.automation.api.v1.deps import get_db_config
from omweb.automation.application.support.draft import (
    create_draft_reply,
)
from omweb.automation.application.support.escalation import (
    escalate_case,
)
from omweb.automation.application.support.reply import (
    QUEUED_STATUS,
    send_case_reply,
)
from omweb.automation.application.tasks.create_task import create_task
from omweb.automation.domain.automation.status import (
    CaseStatus,
    MessageDirection,
)
from omweb.automation.domain.support.case import Case
from omweb.automation.domain.support.lifecycle import (
    ALLOWED_CASE_TRANSITIONS,
)
from omweb.automation.domain.support.message import CaseMessage
from omweb.automation.ports.project_tasks import CreateTaskRequest
from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig
from omweb.automation.shared.errors import AutomationError
from omweb.automation.shared.ids import new_id


router = APIRouter(tags=["cases"])


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class CaseMessageResponse(BaseModel):
    """Read-side view of one ``case_messages`` row."""

    message_id: str
    case_id: str
    direction: str
    channel: str
    sender: str
    content_text: str
    content_html: str | None
    external_message_id: str | None
    thread_id: str | None
    attachments: list[dict[str, Any]]
    delivery_status: str | None
    related_run_id: str | None
    context_references: list[dict[str, Any]]
    created_at: str
    updated_at: str


class CaseResponse(BaseModel):
    """Read-side view of a ``cases`` row."""

    case_id: str
    project_id: str | None
    contact_id: str
    connection_id: str
    external_thread_key: str
    status: str
    priority: str
    subject: str | None
    category: str | None
    assigned_to: str | None
    resolved_at: str | None
    closed_at: str | None
    metadata: dict[str, Any]
    created_at: str
    updated_at: str
    #: Statuses this case may move to (from the central state
    #: machine). Lets the UI render only legal buttons instead of
    #: discovering the 400 by trying.
    allowed_transitions: list[str] = Field(default_factory=list)
    #: Enriched metadata for the operator UI.
    contact_display_name: str | None = None
    contact_identities: list[dict[str, Any]] = Field(
        default_factory=list
    )
    connection_channel_kind: str | None = None
    connection_name: str | None = None
    #: Pre-computed human-readable label. Priority:
    #:   subject > contact display name > first identity value
    #:   > "(no subject)".
    display_subject: str = "(no subject)"
    #: Who is currently handling the conversation.
    #: ``"bot"`` (default) or ``"human"``.
    handling_mode: str = "bot"
    #: When ``handling_mode="human"``, the ISO 8601 UTC
    #: instant at which the bot resumes automatically. NULL
    #: means no SLA (human keeps the case indefinitely).
    sla_expires_at: str | None = None


class CaseListResponse(BaseModel):
    """Body for ``GET /``."""

    items: list[CaseResponse]
    count: int


class CaseDetailResponse(BaseModel):
    """Body for ``GET /{case_id}``."""

    case: CaseResponse
    messages: list[CaseMessageResponse]


class TimelineEntry(BaseModel):
    """One row of the case timeline."""

    at: str
    kind: Literal["inbound", "outbound", "draft", "internal_note", "system_event"]
    message_id: str
    actor: str
    text: str
    delivery_status: str | None
    related_run_id: str | None


class TimelineResponse(BaseModel):
    """Body for ``GET /{case_id}/timeline``."""

    case_id: str
    entries: list[TimelineEntry]
    count: int


class CreateDraftRequest(BaseModel):
    """Body for ``POST /{case_id}/drafts``."""

    model_config = ConfigDict(extra="forbid")

    content_text: str = Field(..., min_length=1, max_length=20000)
    sender: str = Field(..., min_length=1, max_length=200)
    channel: str | None = Field(default=None, max_length=50)
    related_run_id: str | None = Field(default=None, max_length=36)
    context_references: list[dict[str, Any]] = Field(
        default_factory=list
    )


class DraftResponse(BaseModel):
    """Body for ``POST /{case_id}/drafts``."""

    case: CaseResponse
    message: CaseMessageResponse
    case_waiting_approval: bool


class ReplyRequest(BaseModel):
    """Body for ``POST /{case_id}/reply``."""

    model_config = ConfigDict(extra="forbid")

    sender: str = Field(..., min_length=1, max_length=200)
    #: Supply one of these two.
    draft_message_id: str | None = Field(default=None, max_length=36)
    content_text: str | None = Field(default=None, max_length=20000)
    subject: str | None = Field(default=None, max_length=300)
    #: Fallback for clients that cannot set the ``Idempotency-Key``
    #: header. Ignored when the header is present.
    reply_key: str | None = Field(default=None, max_length=200)
    mark_waiting_customer: bool = True


class ReplyResponse(BaseModel):
    """Body for ``POST /{case_id}/reply``."""

    case: CaseResponse
    message: CaseMessageResponse
    outbox_item_id: str
    delivery_status: str
    promoted_draft: bool


class EscalateRequest(BaseModel):
    """Body for ``POST /{case_id}/escalate``."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=1, max_length=2000)
    actor: str = Field(..., min_length=1, max_length=200)
    assign_to: str | None = Field(default=None, max_length=200)


class StatusRequest(BaseModel):
    """Body for ``POST /{case_id}/status``."""

    model_config = ConfigDict(extra="forbid")

    target_status: Literal[
        "open",
        "waiting_customer",
        "waiting_human",
        "waiting_approval",
        "resolved",
        "closed",
    ]
    actor: str = Field(..., min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)


class CaseTaskRequest(BaseModel):
    """Body for ``POST /{case_id}/tasks``."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    priority: str = Field(default="medium", max_length=20)
    assignee: str | None = Field(default=None, max_length=200)
    actor: str = Field(..., min_length=1, max_length=200)
    #: Optional caller-supplied key. When omitted, a deterministic
    #: key is derived from the case + title, so re-submitting the
    #: same task form does not create a duplicate.
    idempotency_key: str | None = Field(default=None, max_length=200)


class CaseTaskResponse(BaseModel):
    """Body for ``POST /{case_id}/tasks``."""

    task_id: str
    project_id: str
    status: str
    title: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _http_from_error(exc: Exception) -> HTTPException:
    if isinstance(exc, AutomationError):
        return HTTPException(
            status_code=exc.status_code,
            detail={
                "error": exc.code,
                "message": str(exc),
                "extra": exc.extra or {},
            },
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={"error": "internal_error", "message": str(exc)},
    )


def _to_case_response(
    case: Case,
    enriched: CaseWithContact | None = None,
) -> CaseResponse:
    allowed = ALLOWED_CASE_TRANSITIONS.get(
        case.status, frozenset()
    )
    contact_display_name = (
        enriched.contact_display_name if enriched else None
    )
    contact_identities = (
        list(enriched.contact_identities) if enriched else []
    )
    connection_channel_kind = (
        enriched.connection_channel_kind if enriched else None
    )
    connection_name = (
        enriched.connection_name if enriched else None
    )

    # Fallback chain for the subject line. The UI never shows
    # "(no subject)" as long as we can identify the sender.
    display_subject = (
        (case.subject or "").strip()
        or (contact_display_name or "").strip()
        or next(
            (
                str(i.get("value", "")).strip()
                for i in contact_identities
                if str(i.get("value", "")).strip()
            ),
            "",
        )
        or "(no subject)"
    )

    return CaseResponse(
        case_id=case.id,
        project_id=case.project_id,
        contact_id=case.contact_id,
        connection_id=case.connection_id,
        external_thread_key=case.external_thread_key,
        status=case.status.value,
        priority=case.priority,
        subject=case.subject,
        category=case.category,
        assigned_to=case.assigned_to,
        resolved_at=case.resolved_at,
        closed_at=case.closed_at,
        metadata=dict(case.metadata or {}),
        created_at=case.created_at,
        updated_at=case.updated_at,
        allowed_transitions=sorted(s.value for s in allowed),
        contact_display_name=contact_display_name,
        contact_identities=contact_identities,
        connection_channel_kind=connection_channel_kind,
        connection_name=connection_name,
        display_subject=display_subject,
        handling_mode=case.handling_mode,
        sla_expires_at=case.sla_expires_at,
    )


def _to_message_response(m: CaseMessage) -> CaseMessageResponse:
    return CaseMessageResponse(
        message_id=m.id,
        case_id=m.case_id,
        direction=m.direction.value,
        channel=m.channel,
        sender=m.sender,
        content_text=m.content_text,
        content_html=m.content_html,
        external_message_id=m.external_message_id,
        thread_id=m.thread_id,
        attachments=list(m.attachments),
        delivery_status=m.delivery_status,
        related_run_id=m.related_run_id,
        context_references=list(m.context_references),
        created_at=m.created_at,
        updated_at=m.updated_at,
    )


def _resolve_reply_key(
    header_value: str | None, body_value: str | None
) -> str:
    """Pick the idempotency token for a reply.

    Header wins (it is the standard mechanism); a generated UUID is
    the last resort so a hand-rolled ``curl`` call still works without
    silently losing idempotency across retries -- each manual retry
    is then a distinct intent, which is exactly what a fresh UUID
    means.
    """
    if header_value and header_value.strip():
        return header_value.strip()
    if body_value and body_value.strip():
        return body_value.strip()
    return f"auto-{uuid.uuid4()}"


# ---------------------------------------------------------------------------
# Read endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=CaseListResponse,
    summary="List support cases",
)
async def list_cases_endpoint(
    db: DatabaseConfig = Depends(get_db_config),
    project_id: Annotated[str | None, Query()] = None,
    status_filter: Annotated[
        Literal[
            "open",
            "waiting_customer",
            "waiting_human",
            "waiting_approval",
            "resolved",
            "closed",
            "all",
        ],
        Query(alias="status"),
    ] = "all",
    contact_id: Annotated[str | None, Query()] = None,
    connection_id: Annotated[str | None, Query()] = None,
    channel: Annotated[
        Literal["telegram", "email", "max", "fake"] | None,
        Query(),
    ] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> CaseListResponse:
    """Return cases, most recently active first.

    Filters:

      * ``status``         -- lifecycle status (or ``all``)
      * ``channel``        -- ``telegram`` / ``email`` / ``max``
      * ``q``              -- free-text search by contact name
                              OR identity value (phone, chat id)
    """
    usecase_status = (
        None if status_filter == "all" else status_filter
    )
    async with db.session_factory() as sess:
        try:
            repo = SqlSupportRepository(sess)
            enriched = await repo.list_cases_enriched(
                project_id=project_id,
                status=usecase_status,
                contact_id=contact_id,
                connection_id=connection_id,
                channel=channel,
                contact_query=q,
                limit=limit,
            )
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return CaseListResponse(
        items=[
            _to_case_response(item.case, enriched=item)
            for item in enriched
        ],
        count=len(enriched),
    )


async def _load_case_or_404(
    db: DatabaseConfig, case_id: str
) -> tuple[Case, list[CaseMessage]]:
    """Load a case and its message list, or raise 404.

    Shared by the detail and timeline endpoints so both always agree
    on what "the case" is at a given moment.
    """
    async with db.session_factory() as sess:
        repo = SqlSupportRepository(sess)
        case = await repo.get_case(case_id)
        if case is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "error": "not_found",
                    "message": f"Case {case_id!r} not found.",
                },
            )
        messages = await repo.list_messages_for_case(case.id)
    return case, messages


@router.get(
    "/{case_id}",
    response_model=CaseDetailResponse,
    summary="Get a case with its messages",
)
async def get_case_endpoint(
    case_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> CaseDetailResponse:
    """Fetch one case, its metadata, and its full message list."""
    async with db.session_factory() as sess:
        repo = SqlSupportRepository(sess)
        enriched = await repo.get_case_enriched(case_id)
        if enriched is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={
                    "error": "not_found",
                    "message": f"Case {case_id!r} not found.",
                },
            )
        messages = await repo.list_messages_for_case(
            enriched.case.id
        )
    return CaseDetailResponse(
        case=_to_case_response(
            enriched.case, enriched=enriched
        ),
        messages=[_to_message_response(m) for m in messages],
    )


@router.get(
    "/{case_id}/messages",
    response_model=list[CaseMessageResponse],
    summary="List a case's messages",
)
async def list_messages_endpoint(
    case_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> list[CaseMessageResponse]:
    """Return the case timeline as raw messages, oldest first.

    Separate from ``GET /{case_id}`` so a polling UI can refresh only
    the thread without re-fetching case metadata.
    """
    _, messages = await _load_case_or_404(db, case_id)
    return [_to_message_response(m) for m in messages]


@router.get(
    "/{case_id}/timeline",
    response_model=TimelineResponse,
    summary="Get the case timeline",
)
async def timeline_endpoint(
    case_id: str,
    db: DatabaseConfig = Depends(get_db_config),
) -> TimelineResponse:
    """Return the timeline in the shape the support desk renders.

    This is a projection, not a different data source: every entry
    maps 1:1 to a ``case_messages`` row. It exists so the frontend
    does not have to know the ``direction`` enum or re-derive
    "who said this" from the ``sender`` field on every render.
    """
    _, messages = await _load_case_or_404(db, case_id)
    entries = [
        TimelineEntry(
            at=m.created_at,
            kind=m.direction.value,  # type: ignore[arg-type]
            message_id=m.id,
            actor=m.sender,
            text=m.content_text,
            delivery_status=m.delivery_status,
            related_run_id=m.related_run_id,
        )
        for m in messages
    ]
    return TimelineResponse(
        case_id=case_id,
        entries=entries,
        count=len(entries),
    )


# ---------------------------------------------------------------------------
# Write endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/{case_id}/drafts",
    response_model=DraftResponse,
    summary="Create a draft reply",
)
async def create_draft_endpoint(
    case_id: str,
    payload: CreateDraftRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> DraftResponse:
    """Record a draft reply on the case timeline.

    The draft is visible immediately and can be edited or approved
    later; nothing is sent. Use ``POST /{case_id}/reply`` with
    ``draft_message_id`` to send it.
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            repo = SqlSupportRepository(sess)
            case = await repo.get_case(case_id)
            if case is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": f"Case {case_id!r} not found.",
                    },
                )

            channel = payload.channel
            if not channel:
                messages = await repo.list_messages_for_case(case.id)
                for message in reversed(messages):
                    if message.channel and message.channel != "system":
                        channel = message.channel
                        break
            if not channel:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "channel_unknown",
                        "message": (
                            "Case has no inbound message yet; "
                            "supply 'channel' explicitly."
                        ),
                    },
                )

            result = await create_draft_reply(
                session=sess,
                case_id=case.id,
                content_text=payload.content_text,
                sender=payload.sender,
                channel=channel,
                now_iso=now_iso,
                related_run_id=payload.related_run_id,
                context_references=tuple(
                    payload.context_references
                ),
            )
            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return DraftResponse(
        case=_to_case_response(result.case),
        message=_to_message_response(result.message),
        case_waiting_approval=result.case_waiting_approval,
    )


@router.post(
    "/{case_id}/reply",
    response_model=ReplyResponse,
    summary="Send a reply",
)
async def reply_endpoint(
    case_id: str,
    payload: ReplyRequest,
    db: DatabaseConfig = Depends(get_db_config),
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key")
    ] = None,
) -> ReplyResponse:
    """Queue a reply for delivery through the outbox.

    Nothing is sent synchronously: the response reports the queued
    outbox item, and the worker performs the channel call. This is
    the only way an operator message reaches a customer.

    Errors:

      * 400 -- neither/both of ``draft_message_id`` and
        ``content_text`` supplied, case closed, draft from another
        case, draft already sent, or the contact has no identity on
        the case channel.
      * 404 -- case, contact or draft not found.
    """
    now_iso = to_iso(SystemClock().now())
    reply_key = _resolve_reply_key(idempotency_key, payload.reply_key)

    async with db.session_factory() as sess:
        try:
            result = await send_case_reply(
                session=sess,
                case_id=case_id,
                sender=payload.sender,
                now_iso=now_iso,
                reply_key=reply_key,
                draft_message_id=payload.draft_message_id,
                content_text=payload.content_text,
                subject=payload.subject,
                mark_waiting_customer=(
                    payload.mark_waiting_customer
                ),
            )
            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return ReplyResponse(
        case=_to_case_response(result.case),
        message=_to_message_response(result.message),
        outbox_item_id=result.outbox_item.id,
        delivery_status=QUEUED_STATUS,
        promoted_draft=result.message_was_draft,
    )


@router.post(
    "/{case_id}/escalate",
    response_model=CaseResponse,
    summary="Escalate a case to a human",
)
async def escalate_endpoint(
    case_id: str,
    payload: EscalateRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> CaseResponse:
    """Move the case to ``WAITING_HUMAN`` and record why."""
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            case = await escalate_case(
                session=sess,
                case_id=case_id,
                reason=payload.reason,
                actor=payload.actor,
                now_iso=now_iso,
                assign_to=payload.assign_to,
            )
            await sess.commit()
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_case_response(case)


@router.post(
    "/{case_id}/status",
    response_model=CaseResponse,
    summary="Transition a case status",
)
async def set_status_endpoint(
    case_id: str,
    payload: StatusRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> CaseResponse:
    """Apply an explicit lifecycle transition.

    Only transitions allowed by ``domain/support/lifecycle.py`` are
    accepted; anything else is a 400 with the legal targets listed,
    so the UI can correct itself.
    """
    now_iso = to_iso(SystemClock().now())
    target = CaseStatus(payload.target_status)

    async with db.session_factory() as sess:
        try:
            repo = SqlSupportRepository(sess)
            case = await repo.get_case(case_id)
            if case is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": f"Case {case_id!r} not found.",
                    },
                )

            allowed = ALLOWED_CASE_TRANSITIONS.get(
                case.status, frozenset()
            )
            if target not in allowed:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "invalid_transition",
                        "message": (
                            f"Cannot move case from "
                            f"{case.status.value!r} to "
                            f"{target.value!r}."
                        ),
                        "extra": {
                            "from": case.status.value,
                            "to": target.value,
                            "allowed": sorted(
                                s.value for s in allowed
                            ),
                        },
                    },
                )

            updated = case.with_status(target, now_iso=now_iso)
            await repo.update_case(updated)

            if payload.reason:
                # A status change with a stated reason belongs in the
                # timeline: the next operator should not have to ask
                # why the case was closed.
                await repo.add_message(
                    CaseMessage(
                        id=new_id(),
                        case_id=updated.id,
                        direction=MessageDirection.SYSTEM_EVENT,
                        channel="system",
                        sender=payload.actor.strip(),
                        content_text=(
                            f"Status {case.status.value} -> "
                            f"{target.value}: {payload.reason.strip()}"
                        ),
                        created_at=now_iso,
                        updated_at=now_iso,
                    )
                )

            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return _to_case_response(updated)


@router.post(
    "/{case_id}/tasks",
    response_model=CaseTaskResponse,
    summary="Create a task linked to the case",
)
async def create_case_task_endpoint(
    case_id: str,
    payload: CaseTaskRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> CaseTaskResponse:
    """Create a project task whose metadata points back at the case.

    The Tasks subsystem is owned by ``omweb.projects``; this endpoint
    goes through ``application/tasks/create_task.py`` and the
    ``ProjectTaskPort`` adapter, never through the Tasks database
    directly (plan v2.0 section 33).

    The case link is stored in the task's ``metadata`` because
    ``TaskManager`` has no first-class case association yet
    (documented in ``ports/project_tasks.py``).
    """
    async with db.session_factory() as sess:
        try:
            repo = SqlSupportRepository(sess)
            case = await repo.get_case(case_id)
            if case is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": f"Case {case_id!r} not found.",
                    },
                )
            if case.project_id is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "error": "case_not_project_scoped",
                        "message": (
                            "Global cases cannot own project tasks; "
                            "assign the case to a project first."
                        ),
                    },
                )

            from datetime import datetime, timezone

            from omweb.automation.adapters.project.tasks_adapter import (
                build_tasks_adapter,
            )
            from omweb.automation.ports.project_tasks import (
                CaseTaskLink,
                supports_case_awareness,
            )

            task_port = build_tasks_adapter()
            idempotency_key = (
                payload.idempotency_key
                or f"{case.id}:{payload.title.strip()}"
            )

            task = await create_task(
                project_id=case.project_id,
                request=CreateTaskRequest(
                    title=payload.title,
                    description=payload.description,
                    priority=payload.priority,
                    assignee=payload.assignee,
                    metadata={
                        "source": "automation",
                        "case_id": case.id,
                        "case_status": case.status.value,
                        "created_by": payload.actor.strip(),
                    },
                ),
                actor=payload.actor,
                idempotency_key=idempotency_key,
                task_port=task_port,
            )

            # Register the first-class case<->task association when the
            # wired adapter supports it. Falls back silently to
            # metadata-only linking (already set above) when it does
            # not -- Phase 13 must not require the extension. The link
            # ``reason`` reuses the idempotency key so the natural-key
            # dedup logic on both sides (task_id and case link) stay
            # aligned: same caller, same intent, one task, one link.
            if supports_case_awareness(task_port):
                await task_port.link_case(
                    CaseTaskLink(
                        case_id=case.id,
                        task_id=task.id,
                        reason=idempotency_key,
                        project_id=case.project_id,
                        created_at=datetime.now(timezone.utc),
                    )
                )
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    return CaseTaskResponse(
        task_id=task.id,
        project_id=case.project_id,
        status=task.status,
        title=task.title,
    )


# ---------------------------------------------------------------------------
# Handback (return to AI)
# ---------------------------------------------------------------------------


class HandbackRequest(BaseModel):
    """Body for ``POST /{case_id}/handback``."""

    model_config = ConfigDict(extra="forbid")

    actor: str = Field(..., min_length=1, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)


@router.post(
    "/{case_id}/handback",
    response_model=CaseResponse,
    summary="Hand the case back to the AI",
)
async def handback_endpoint(
    case_id: str,
    payload: HandbackRequest,
    db: DatabaseConfig = Depends(get_db_config),
) -> CaseResponse:
    """Return the case to bot-controlled mode.

    Switches ``handling_mode`` from ``"human"`` back to
    ``"bot"`` and clears ``sla_expires_at``. The next inbound
    message from the customer will be answered by the
    automation instead of being held for the operator.

    Idempotent: when the case is already ``"bot"``, this
    returns 200 OK with the unchanged case (no extra timeline
    entry), so the UI can call this without probing first.

    Records a ``SYSTEM_EVENT`` entry on the timeline so the
    audit trail shows who handed the case back and why.
    """
    now_iso = to_iso(SystemClock().now())

    async with db.session_factory() as sess:
        try:
            repo = SqlSupportRepository(sess)
            case = await repo.get_case(case_id)
            if case is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={
                        "error": "not_found",
                        "message": f"Case {case_id!r} not found.",
                    },
                )

            if case.handling_mode != "bot":
                updated = case.with_handling_mode(
                    "bot", now_iso=now_iso
                )
                await repo.update_case(updated)
                await repo.add_message(
                    CaseMessage(
                        id=new_id(),
                        case_id=updated.id,
                        direction=MessageDirection.SYSTEM_EVENT,
                        channel="system",
                        sender=payload.actor.strip(),
                        content_text=(
                            "Case handed back to AI"
                            + (
                                f": {payload.reason.strip()}"
                                if payload.reason
                                and payload.reason.strip()
                                else ""
                            )
                        ),
                        created_at=now_iso,
                        updated_at=now_iso,
                    )
                )
            await sess.commit()
        except HTTPException:
            raise
        except Exception as exc:
            raise _http_from_error(exc) from exc

    # Enriched fetch so the response carries the
    # contact/connection metadata the UI expects.
    async with db.session_factory() as sess:
        repo = SqlSupportRepository(sess)
        enriched = await repo.get_case_enriched(case_id)
    if enriched is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "error": "not_found",
                "message": f"Case {case_id!r} not found.",
            },
        )
    return _to_case_response(enriched.case, enriched=enriched)


__all__ = ["router"]
