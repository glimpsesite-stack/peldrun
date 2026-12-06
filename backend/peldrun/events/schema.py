# backend/peldrun/events/schema.py
"""
PELDRUN Core Event Protocol Schemas.
Implements the strict Canonical Envelope Pattern using Pydantic v2 for the unified runtime lifecycle.
Includes canonical Artifact lifecycle and Tool Retry event models under PELDRUN Runtime V1.
Hardened under Phase M3 (PR 5): Enforces multi-agent delegation, approval gates, and child run lifecycle schemas.
"""

from __future__ import annotations

import json
import time
from enum import Enum
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID, uuid4
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class EventType(str, Enum):
    """Supported protocol event types across agent tasks and direct chat interactions."""
    SNAPSHOT = "snapshot"
    STEP_START = "step_start"
    THOUGHT = "thought"
    # Streaming content delta — the model's user-visible output as it
    # is generated, before the step ends. Kept distinct from THOUGHT
    # (internal reasoning) so the frontend can render it in the main
    # response bubble instead of the reasoning panel.
    CHUNK = "chunk"
    AGENT_ACTIVITY = "agent_activity"
    TOOL_CALL = "tool_call"
    OBSERVATION = "observation"
    STEP_END = "step_end"
    FINAL = "final"
    ERROR = "error"
    ASK_HUMAN = "ask_human"

    # Runtime V1 Execution Lifecycle Events
    RUN_STARTED = "run_started"
    RUN_STATUS = "run_status"
    RUN_COMPLETED = "run_completed"  # Compatibility alias
    RUN_CANCELLED = "run_cancelled"
    TOOL_RETRY = "tool_retry"
    TOOL_CALLED = "tool_called"  # Compatibility alias for tool_call

    # Tool Call Starting Event (before the JSON payload is complete)
    #
    # Emitted by ToolCallAgent.think() as soon as the LLM provider
    # produces its FIRST tool-call delta — i.e., BEFORE the arguments
    # JSON has been fully streamed. This lets the frontend show a
    # "preparing <tool_name>…" indicator during the multi-second
    # window between "model decided to call a tool" and "JSON is
    # complete, real TOOL_CALL event fires".
    #
    # Payload shape:
    #   { "tool_name": "str_replace_editor",
    #     "tool_call_id": "call_abc123" }
    #
    # This is NOT a replacement for TOOL_CALL — it's an EARLIER signal.
    # The real TOOL_CALL arrives when the JSON is complete, and the
    # frontend replaces the "loading" placeholder with the real card.
    TOOL_CALL_STARTING = "tool_call_starting"

    # Image Generation Output (Phase 4)
    #
    # Emitted ONCE PER generated image by ToolCallAgent when the
    # StreamNormalizer's `on_image_output` callback fires during
    # streaming. The event carries a STORAGE REFERENCE — never raw
    # bytes — because the persistence layer (Phase 3) has already
    # written the image to disk and registered it as an artifact
    # BEFORE this event is emitted.
    #
    # Deliberate contrast with IMAGE_RESULTS (which lives in
    # sse_events.py, NOT here): IMAGE_RESULTS describes SEARCH
    # results (external URLs the frontend should render via the
    # image proxy). IMAGE_OUTPUT describes MODEL-GENERATED images
    # (internal artifacts the frontend should fetch via
    # /api/generated-media/{file_id}).
    #
    # Ordering: the emitter assigns a monotonic `sequence` to every
    # event. Consumers that need to interleave text CHUNKs and
    # IMAGE_OUTPUTs MUST use `sequence` (or the payload's own
    # `position` when only ordering among images matters) — NOT
    # arrival time, which can differ under network jitter.
    #
    # Degradation path: when the persistence callback failed, the
    # payload carries `inline: true` and `data_base64` so the
    # frontend can still render the image for the CURRENT turn. Such
    # images are NOT recoverable after a page refresh (no file_id
    # exists for them).
    IMAGE_OUTPUT = "image_output"

    # Tool Output Streaming Events (opt-in)
    #
    # Emitted by ToolCallAgent.act() WHILE a tool is running, in
    # parallel with the tool's own execution. Both events carry a
    # `tool_call_id` so the frontend can patch the correct card in
    # the timeline even when several tools run concurrently.
    #
    # TOOL_OUTPUT   -- raw stdout/stderr chunks; appended to the
    #                  live output buffer of the matching tool card.
    # TOOL_PROGRESS -- structured progress update (current/total/
    #                  phase/message); rendered as a progress bar,
    #                  NOT appended to the text area.
    #
    # These events are ADDITIVE. The tool's final output and status
    # still arrive via the existing OBSERVATION event; TOOL_OUTPUT
    # and TOOL_PROGRESS do not replace it. The frontend is expected
    # to keep both: `liveOutput` (accumulated from TOOL_OUTPUT) and
    # `output` (from OBSERVATION) are two separate fields.
    TOOL_OUTPUT = "tool_output"
    TOOL_PROGRESS = "tool_progress"

    # [B13 FIX] Canonical terminal event types.
    #
    # These are the FUTURE canonical names that ``events/terminal.py``
    # already anticipates (see its ``_EVENT_VALUE_TO_KIND`` mapping).
    # They are added to ``EventType`` now so that:
    #
    #   1. ``event_type_for_kind(TerminalKind.CANCELLED)`` returns
    #      ``EventType.CANCELLED`` instead of the historical shim
    #      ``EventType.RUN_CANCELLED``.
    #   2. ``EventEmitter.astream_sse`` can recognize both spellings
    #      and close the SSE socket on cancellation — the exact B13
    #      SSE bug the execution repair plan documents.
    #   3. Future code that emits these events has a canonical name,
    #      so new callers do not accidentally use the RUN_* aliases
    #      while older code paths slowly migrate.
    #
    # The RUN_* aliases above REMAIN for backward compatibility —
    # historical events stored in ``run_store`` still use those
    # strings, and ``terminal.py`` recognizes both.
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"

    # Canonical Artifact Lifecycle Events (Phase M2)
    ARTIFACT_CREATED = "artifact_created"
    ARTIFACT_UPDATED = "artifact_updated"
    ARTIFACT_DELETED = "artifact_deleted"
    ARTIFACT_MOVED = "artifact_moved"

    # Multi-Agent Lineage & Approval Events (Phase M3)
    DELEGATION_REQUESTED = "delegation_requested"
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_RESOLVED = "approval_resolved"
    CHILD_RUN_STARTED = "child_run_started"
    CHILD_RUN_STEP = "child_run_step"
    CHILD_RUN_COMPLETED = "child_run_completed"
    CHILD_RUN_FAILED = "child_run_failed"
    CHILD_RUN_CANCELLED = "child_run_cancelled"
    # Emitted by MultiAgentCoordinator._execute_with_fallback when a
    # child run switches to the next model of the operator's fallback
    # chain after a provider-side failure (429 / overload / timeout /
    # 5xx / connection reset / quota). Carries `from_model`, `model`,
    # `provider`, and a short `reason` for the frontend badge.
    CHILD_RUN_MODEL_SWITCHED = "child_run_model_switched"


# Typed helper payloads for domain modeling and strict event validation
class SnapshotPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: str = Field(default="idle")
    agent_name: Optional[str] = None
    step: int = 0
    total_steps: Optional[int] = None
    workspace_files: List[str] = Field(default_factory=list)
    active_tools: List[str] = Field(default_factory=list)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    snapshot: Optional[Dict[str, Any]] = None


class RunStatusPayload(BaseModel):
    """Payload for top-level runtime status transition broadcasts."""
    model_config = ConfigDict(extra="allow")
    status: str
    old_status: Optional[str] = None
    run_id: Optional[str] = None
    reason: Optional[str] = None
    step: int = 0
    timestamp: float = Field(default_factory=time.time)


class StepStartPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    step: int = 0
    step_number: Optional[int] = None
    agent_name: Optional[str] = ""
    input_prompt: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _unify_step_fields(cls, values: Any) -> Any:
        if isinstance(values, dict):
            if "step_number" in values and "step" not in values:
                values["step"] = values["step_number"]
            elif "step" in values and "step_number" not in values:
                values["step_number"] = values["step"]
        return values


class ThoughtPayload(BaseModel):
    """Payload for internal chain-of-thought and reasoning traces."""
    model_config = ConfigDict(extra="allow")
    thought: str = ""
    is_delta: bool = False


class AgentActivityPayload(BaseModel):
    """Payload for public UX status updates and execution phase transitions."""
    model_config = ConfigDict(extra="allow")
    message: str = ""
    phase: str = "general"
    details: Dict[str, Any] = Field(default_factory=dict)


class ToolCallPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    tool_name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    tool_call_id: str = ""
    attempt: int = 1


class ToolRetryPayload(BaseModel):
    """Payload emitted when an idempotent tool fails and initiates a retry loop."""
    model_config = ConfigDict(extra="allow")
    tool_name: str
    tool_call_id: str = ""
    attempt: int = 1
    max_attempts: int = 3
    error: str = ""
    delay_seconds: float = 0.0


class ToolCallStartingPayload(BaseModel):
    """
    Payload for the ``TOOL_CALL_STARTING`` event.

    Fired the moment the LLM provider produces its first tool-call
    delta — typically several seconds before the arguments JSON is
    complete. The frontend uses this to render a "preparing tool…"
    indicator so the user sees activity during what would otherwise
    be a silent wait.

    Deliberately minimal: only the identity fields needed for the
    placeholder. The real payload arrives later via ``TOOL_CALL``.
    """
    model_config = ConfigDict(extra="allow")
    tool_name: str = ""
    tool_call_id: str = ""


class ToolOutputPayload(BaseModel):
    """
    Payload for a single streamed output chunk.

    Emitted WHILE a tool is running, in parallel with the tool's own
    execution. The frontend appends ``chunk`` to the ``liveOutput``
    field of the matching tool card (identified by ``tool_call_id``),
    preserving the separation between ``stdout`` and ``stderr`` in the
    ``liveStreams`` map.

    Ordering contract
    -----------------
    ``sequence`` is 1-based and strictly monotonic PER tool call. The
    frontend reducer drops any chunk whose ``sequence`` is less than
    or equal to the last one it processed, which provides
    at-least-once delivery under SSE reconnects: after a reconnect the
    client replays from ``last_seen_sequence + 1`` and duplicates are
    discarded at the reducer boundary.

    Retry semantics
    ---------------
    ``attempt`` is 1-based and identifies which retry attempt produced
    the chunk. When a tool fails and is retried, the new attempt's
    ``sequence`` counter restarts at 1. The frontend detects the
    ``attempt`` change and clears the previous attempt's visible text
    before appending the new one, so failed attempts never bleed into
    the successful one.
    """
    model_config = ConfigDict(extra="allow")
    tool_call_id: str = ""
    tool_name: str = ""
    # "progress" is deliberately excluded here: that discriminator
    # routes to the separate TOOL_PROGRESS event type. An unexpected
    # "progress" value inside a TOOL_OUTPUT payload would indicate an
    # emitter bug, and validation should surface it rather than
    # silently accept it.
    stream: Literal["stdout", "stderr", "output"] = "stdout"
    chunk: str = ""
    sequence: int = 0
    attempt: int = 1


class ToolProgressPayload(BaseModel):
    """
    Payload for a structured progress update.

    Unlike ``ToolOutputPayload``, this carries a machine-readable
    percentage (``current``/``total``), an optional phase label
    (``"downloading"``, ``"extracting"``, ...), and an optional
    message. The frontend renders these as a progress bar rather than
    appending to the text area, so the two event types are visually
    independent.

    The ``chunk`` field mirrors ``message`` for consistency with the
    unified ``ToolOutputChunk`` wire shape; tools that only produce
    progress call ``context.emit_progress(message=...)`` and the
    consumer builds the chunk from that.
    """
    model_config = ConfigDict(extra="allow")
    tool_call_id: str = ""
    tool_name: str = ""
    chunk: str = ""
    sequence: int = 0
    attempt: int = 1
    current: Optional[int] = None
    total: Optional[int] = None
    phase: Optional[str] = None


class ObservationPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    tool_name: str = ""
    output: Any = ""
    exit_code: int = 0
    is_error: bool = False
    attempt: int = 1
    artifacts: List[Union[Dict[str, Any], str]] = Field(default_factory=list)
    tool_call_id: str = ""


class ImageOutputPayload(BaseModel):
    """
    Payload for a single generated image (one event per image).

    Emitted by ``ToolCallAgent.think()`` via the
    ``on_image_output`` callback wired through
    ``StreamNormalizer.collect_response``. The payload is a
    wire-safe projection of ``LLMOutputPart.to_wire_dict()`` plus
    the run's attribution fields.

    Identity fields
    ---------------
    ``image_id`` and ``file_id`` are the SAME value in the current
    implementation (both = ``artifact_ref.artifact_id``). They are
    kept as separate fields because:

      * ``image_id`` is the future-proof frontend identifier (may
        diverge from ``file_id`` if we ever deduplicate images
        across revisions).
      * ``file_id`` is the current disk-lookup key used by
        ``GET /api/generated-media/{file_id}``.

    Consumers SHOULD prefer ``image_id`` for React keys and internal
    maps, and ``file_id`` for URL construction.

    Degradation path
    ----------------
    When the persistence callback failed (SQLite lock, disk full,
    permissions), the payload carries:

      * ``inline: true``
      * ``data_base64`` — a base64-encoded copy of the image bytes

    The frontend renders these as ``<img src="data:...;base64,...">``
    for the CURRENT turn. They are NOT recoverable after a page
    refresh because no ``file_id`` exists for them. ``artifact_id``
    and ``url`` will both be ``None`` for such images.

    Never carries bytes when ``inline`` is False. The
    ``data_base64`` field is entirely omitted from the payload in
    the normal case — ``None`` becomes ``null`` in JSON, which the
    frontend interprets as "use file_id/url".
    """
    model_config = ConfigDict(extra="allow")

    # --- Identity ---
    image_id: str = ""
    file_id: str = ""
    artifact_id: Optional[str] = None

    # --- Media metadata (authoritative, from magic bytes) ---
    mime_type: str = "application/octet-stream"
    width: Optional[int] = None
    height: Optional[int] = None
    size_bytes: Optional[int] = None
    sha256: Optional[str] = None

    # --- Ordering ---
    #: 1-based ordinal within the response ("image 1 of N").
    #: Preserved from the source event; the frontend uses this for
    #: labeling, NOT for strict ordering (use the envelope's
    #: ``sequence`` for that).
    position: Optional[int] = None

    # --- Retrieval ---
    #: Internal URL, when known: ``/api/generated-media/{file_id}``.
    #: Present only when the image was persisted. Frontend SHOULD
    #: fall back to constructing this URL from ``file_id`` when
    #: ``url`` is absent (e.g. Phase 4 rollout where the URL is
    #: emitted but the endpoint does not exist yet — the img's
    #: onError handler hides it gracefully).
    url: Optional[str] = None

    # --- Attribution (diagnostics) ---
    provider: Optional[str] = None
    model: Optional[str] = None

    # --- Degradation path ---
    #: ``True`` when the image could not be persisted and only
    #: inline bytes are available. See class docstring.
    inline: bool = False

    #: Base64-encoded bytes. Present ONLY when ``inline == True``.
    #: NEVER set alongside a valid ``file_id``.
    data_base64: Optional[str] = None

    #: Free-form metadata from the provider or the storage layer
    #: (e.g. ``revised_prompt`` for OpenAI, ``provider`` for
    #: diagnostics). Additive; consumers MUST NOT depend on
    #: specific keys.
    metadata: Dict[str, Any] = Field(default_factory=dict)


class StepEndPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    step: int = 0
    step_number: Optional[int] = None
    elapsed_seconds: float = 0.0
    success: bool = True

    @model_validator(mode="before")
    @classmethod
    def _unify_step_fields(cls, values: Any) -> Any:
        if isinstance(values, dict):
            if "step_number" in values and "step" not in values:
                values["step"] = values["step_number"]
            elif "step" in values and "step_number" not in values:
                values["step_number"] = values["step"]
        return values


class FinalPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    output: str = ""
    deliverables: List[str] = Field(default_factory=list)
    total_steps: int = 1
    total_tokens: Optional[int] = None


class ErrorPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    error: str = ""
    error_type: str = "RuntimeError"
    details: Optional[Dict[str, Any]] = None
    recoverable: bool = False


class AskHumanPayload(BaseModel):
    model_config = ConfigDict(extra="allow")
    request_id: str = Field(default_factory=lambda: str(uuid4()))
    question: str
    options: List[str] = Field(default_factory=list)
    timeout_seconds: float = 300.0


class ArtifactPayload(BaseModel):
    """Canonical descriptor payload for workspace artifact lifecycle changes."""
    model_config = ConfigDict(extra="allow")
    artifact_id: str = Field(default_factory=lambda: str(uuid4()))
    job_id: Optional[str] = None
    run_id: Optional[str] = None
    name: str = Field(..., description="File name")
    relative_path: str = Field(..., description="Canonical relative path from workspace root")
    operation: str = Field(default="created", description="Operation type: created, updated, deleted, moved")
    mime_type: str = Field(default="application/octet-stream")
    size_bytes: int = Field(default=0)
    revision: int = Field(default=1, ge=1)
    sha256: Optional[str] = None
    source_tool: Optional[str] = None
    timestamp: float = Field(default_factory=time.time)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class DelegationLifecyclePayload(BaseModel):
    """Payload for multi-agent delegation initiation, step dispatch, and completion."""
    model_config = ConfigDict(extra="allow")
    task_id: str
    parent_run_id: str
    target_agent_id: str
    child_run_id: Optional[str] = None
    instruction: Optional[str] = None
    status: str = "pending"
    duration_seconds: float = 0.0
    deliverables: List[str] = Field(default_factory=list)
    tokens_used: int = 0
    cost_nano_usd: int = 0
    error: Optional[str] = None


class ApprovalLifecyclePayload(BaseModel):
    """Payload for durable Human-in-the-Loop delegation approval gates."""
    model_config = ConfigDict(extra="allow")
    approval_request_id: str
    task_id: str
    parent_run_id: str
    target_agent_id: str
    instruction: str
    status: str = "pending"
    decision: Optional[str] = None
    edited_instruction: Optional[str] = None
    timeout_seconds: float = 300.0


EVENT_PAYLOAD_MAP: Dict[EventType, type[BaseModel]] = {
    EventType.SNAPSHOT: SnapshotPayload,
    EventType.RUN_STARTED: SnapshotPayload,
    EventType.RUN_STATUS: RunStatusPayload,
    EventType.RUN_COMPLETED: FinalPayload,
    EventType.RUN_CANCELLED: RunStatusPayload,
    # [B13 FIX] Payload schemas for the canonical terminal events.
    # Both reuse ``RunStatusPayload`` (which has ``extra="allow"``)
    # because cancellation and interruption carry the same status
    # fields: status, reason, run_id, timestamp. Callers that need
    # richer diagnostics pass them in ``payload.extra`` and they
    # survive round-trip serialization.
    EventType.CANCELLED: RunStatusPayload,
    EventType.INTERRUPTED: RunStatusPayload,
    EventType.STEP_START: StepStartPayload,
    EventType.THOUGHT: ThoughtPayload,
    EventType.AGENT_ACTIVITY: AgentActivityPayload,
    EventType.TOOL_CALL: ToolCallPayload,
    EventType.TOOL_CALLED: ToolCallPayload,
    EventType.TOOL_CALL_STARTING: ToolCallStartingPayload,
    EventType.TOOL_RETRY: ToolRetryPayload,
    EventType.TOOL_OUTPUT: ToolOutputPayload,
    EventType.TOOL_PROGRESS: ToolProgressPayload,
    EventType.OBSERVATION: ObservationPayload,
    EventType.IMAGE_OUTPUT: ImageOutputPayload,
    EventType.STEP_END: StepEndPayload,
    EventType.FINAL: FinalPayload,
    EventType.ERROR: ErrorPayload,
    EventType.ASK_HUMAN: AskHumanPayload,
    EventType.ARTIFACT_CREATED: ArtifactPayload,
    EventType.ARTIFACT_UPDATED: ArtifactPayload,
    EventType.ARTIFACT_DELETED: ArtifactPayload,
    EventType.ARTIFACT_MOVED: ArtifactPayload,
    # Phase M3 Payloads
    EventType.DELEGATION_REQUESTED: DelegationLifecyclePayload,
    EventType.APPROVAL_REQUIRED: ApprovalLifecyclePayload,
    EventType.APPROVAL_RESOLVED: ApprovalLifecyclePayload,
    EventType.CHILD_RUN_STARTED: DelegationLifecyclePayload,
    EventType.CHILD_RUN_STEP: StepStartPayload,
    EventType.CHILD_RUN_COMPLETED: DelegationLifecyclePayload,
    EventType.CHILD_RUN_FAILED: DelegationLifecyclePayload,
    EventType.CHILD_RUN_CANCELLED: DelegationLifecyclePayload,
    # Reuses DelegationLifecyclePayload (extra="allow") so `from_model`,
    # `model`, `provider`, and `reason` survive round-trip serialization.
    EventType.CHILD_RUN_MODEL_SWITCHED: DelegationLifecyclePayload,
}


class PeldrunEvent(BaseModel):
    """
    Unified public event envelope for all PELDRUN runtime event dispatches.
    Enforces strict typing and forbids arbitrary top-level fields on the core envelope.
    """
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
    )

    version: int = Field(default=1, ge=1, description="Protocol envelope schema version")
    event_id: UUID = Field(default_factory=uuid4, description="Unique identifier for the event instance")
    sequence: int = Field(default=0, ge=0, description="Monotonically increasing sequence number within run")
    run_id: Union[UUID, str] = Field(default_factory=uuid4, description="Unique execution or session identifier")
    timestamp: float = Field(default_factory=time.time, description="Unix epoch timestamp in UTC seconds")
    step: int = Field(default=0, ge=0, description="Execution step index (0 for direct chat or initialization)")
    type: EventType = Field(..., description="Discriminator event type")
    payload: Dict[str, Any] = Field(default_factory=dict, description="Event-specific payload content")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Contextual tracing and producer metadata")

    @field_validator("event_id", mode="before")
    @classmethod
    def _validate_event_id(cls, value: Any) -> UUID:
        """Enforce strict UUID validation for atomic event instance identifier."""
        if value is None:
            return uuid4()
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            return UUID(value)
        raise ValueError(f"Value must be a valid UUID or UUID string, got {type(value).__name__}")

    @field_validator("run_id", mode="before")
    @classmethod
    def _validate_run_id(cls, value: Any) -> Union[UUID, str]:
        """Validate run_id allowing UUID instances, UUID strings, or canonical job/chat string tokens."""
        if value is None:
            return uuid4()
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            trimmed = value.strip()
            try:
                return UUID(trimmed)
            except ValueError:
                return trimmed
        raise ValueError(f"Value must be a valid UUID or string identifier, got {type(value).__name__}")

    @classmethod
    def _validate_uuid(cls, value: Any) -> UUID:
        """Backward-compatible helper ensuring strict UUID coercion."""
        if value is None:
            return uuid4()
        if isinstance(value, UUID):
            return value
        if isinstance(value, str):
            return UUID(value)
        raise ValueError(f"Value must be a valid UUID or UUID string, got {type(value).__name__}")

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_fields(cls, values: Any) -> Any:
        """Normalize legacy input fields (id -> event_id, data -> payload) on instantiation."""
        if not isinstance(values, dict):
            return values
        mutable = dict(values)
        if "id" in mutable and "event_id" not in mutable:
            mutable["event_id"] = mutable.pop("id")
        if "data" in mutable and "payload" not in mutable:
            mutable["payload"] = mutable.pop("data")
        return mutable

    @model_validator(mode="after")
    def _validate_payload_model(self) -> PeldrunEvent:
        """Validate payload against registered event payload model."""
        payload_cls = EVENT_PAYLOAD_MAP.get(self.type)
        if payload_cls is not None:
            if isinstance(self.payload, dict):
                validated = payload_cls.model_validate(self.payload)
                self.payload = validated.model_dump(mode="python")
            elif isinstance(self.payload, BaseModel):
                if not isinstance(self.payload, payload_cls):
                    raise ValueError(
                        f"Expected payload of type {payload_cls.__name__} for event type '{self.type.value}', "
                        f"got '{type(self.payload).__name__}'"
                    )
                self.payload = self.payload.model_dump(mode="python")
            else:
                raise ValueError(
                    f"Payload for event type '{self.type.value}' must be a dict or {payload_cls.__name__}, "
                    f"got '{type(self.payload).__name__}'"
                )
        return self

    @property
    def id(self) -> str:
        """String representation of event_id for Python backward compatibility."""
        return str(self.event_id)

    @property
    def data(self) -> Dict[str, Any]:
        """Dictionary access alias pointing to payload for Python backward compatibility."""
        return self.payload

    @data.setter
    def data(self, value: Dict[str, Any]) -> None:
        self.payload = value

    def to_sse_payload(self) -> Dict[str, Any]:
        """Return serialized JSON-safe dictionary representation of the canonical envelope."""
        return self.model_dump(mode="json")

    def to_sse(self) -> str:
        """Serialize event into standard SSE wire protocol frame."""
        serialized = self.to_sse_payload()
        event_name = self.type.value if hasattr(self.type, "value") else str(self.type)
        return f"event: {event_name}\ndata: {json.dumps(serialized, ensure_ascii=False)}\n\n"


# Aliases for backward compatibility
BaseEvent = PeldrunEvent
AgentEvent = PeldrunEvent


# Specialized convenience envelope subclasses
class SnapshotEvent(PeldrunEvent):
    type: Literal[EventType.SNAPSHOT] = EventType.SNAPSHOT

class RunStatusEvent(PeldrunEvent):
    type: Literal[EventType.RUN_STATUS] = EventType.RUN_STATUS

class StepStartEvent(PeldrunEvent):
    type: Literal[EventType.STEP_START] = EventType.STEP_START

class ThoughtEvent(PeldrunEvent):
    type: Literal[EventType.THOUGHT] = EventType.THOUGHT

class AgentActivityEvent(PeldrunEvent):
    type: Literal[EventType.AGENT_ACTIVITY] = EventType.AGENT_ACTIVITY

class ToolCallEvent(PeldrunEvent):
    type: Literal[EventType.TOOL_CALL] = EventType.TOOL_CALL

class ToolRetryEvent(PeldrunEvent):
    type: Literal[EventType.TOOL_RETRY] = EventType.TOOL_RETRY

class ObservationEvent(PeldrunEvent):
    type: Literal[EventType.OBSERVATION] = EventType.OBSERVATION

class StepEndEvent(PeldrunEvent):
    type: Literal[EventType.STEP_END] = EventType.STEP_END

class FinalEvent(PeldrunEvent):
    type: Literal[EventType.FINAL] = EventType.FINAL

class ErrorEvent(PeldrunEvent):
    type: Literal[EventType.ERROR] = EventType.ERROR

class AskHumanEvent(PeldrunEvent):
    type: Literal[EventType.ASK_HUMAN] = EventType.ASK_HUMAN

class ArtifactCreatedEvent(PeldrunEvent):
    type: Literal[EventType.ARTIFACT_CREATED] = EventType.ARTIFACT_CREATED

class ArtifactUpdatedEvent(PeldrunEvent):
    type: Literal[EventType.ARTIFACT_UPDATED] = EventType.ARTIFACT_UPDATED

class ArtifactDeletedEvent(PeldrunEvent):
    type: Literal[EventType.ARTIFACT_DELETED] = EventType.ARTIFACT_DELETED

class ArtifactMovedEvent(PeldrunEvent):
    type: Literal[EventType.ARTIFACT_MOVED] = EventType.ARTIFACT_MOVED


__all__ = [
    "EventType",
    "PeldrunEvent",
    "BaseEvent",
    "AgentEvent",
    "EVENT_PAYLOAD_MAP",
    "SnapshotPayload",
    "RunStatusPayload",
    "StepStartPayload",
    "ThoughtPayload",
    "AgentActivityPayload",
    "ToolCallPayload",
    "ToolCallStartingPayload",
    "ToolRetryPayload",
    "ToolOutputPayload",
    "ToolProgressPayload",
    "ObservationPayload",
    "ImageOutputPayload",
    "StepEndPayload",
    "FinalPayload",
    "ErrorPayload",
    "AskHumanPayload",
    "ArtifactPayload",
    "DelegationLifecyclePayload",
    "ApprovalLifecyclePayload",
    "SnapshotEvent",
    "RunStatusEvent",
    "StepStartEvent",
    "ThoughtEvent",
    "AgentActivityEvent",
    "ToolCallEvent",
    "ToolRetryEvent",
    "ObservationEvent",
    "StepEndEvent",
    "FinalEvent",
    "ErrorEvent",
    "AskHumanEvent",
    "ArtifactCreatedEvent",
    "ArtifactUpdatedEvent",
    "ArtifactDeletedEvent",
    "ArtifactMovedEvent",
]
