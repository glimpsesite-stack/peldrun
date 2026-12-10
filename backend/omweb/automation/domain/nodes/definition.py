# backend/omweb/automation/domain/nodes/definition.py

"""Node Definition — the central contract for any executable node.

Every node type in Peldrun (built-in, connector-backed, or
third-party plugin) is described by exactly one NodeDefinition.
The definition is what the Node Registry stores, what the Graph
Compiler validates against, and what the frontend Node Catalog
displays to users.

Design rules (Blueprint ADR-003, ADR-006, ADR-007):
  * The definition is a frozen value object.
  * It contains NO executable code — execution lives in a NodeExecutor
    resolved via ``executor_key``.
  * It contains NO UI component reference — the frontend maps
    ``type_id`` to a React component via its own registry.
  * It carries JSON Schemas for both the input parameters and the
    output payload, so validation is data-driven end-to-end.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from omweb.automation.domain.nodes.ports import (
    PortDefinition,
    validate_ports,
)
from omweb.automation.domain.workflow.step import RetryPolicy
from omweb.automation.shared.errors import ValidationError


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------


class NodeCapability:
    """Well-known capability tokens used across the platform.

    These are advisory strings, not an enum — plugins may declare
    custom capabilities without a code change. The Graph Compiler and
    the Policy Broker consult these tokens when deciding whether a
    graph is permitted under an automation's policy set.
    """

    SIDE_EFFECT = "side_effect"           # Writes to an external system.
    NETWORK = "network"                   # Makes outbound HTTP calls.
    AI_CALL = "ai_call"                   # Consumes AI provider tokens.
    FILE_IO = "file_io"                   # Reads/writes object storage.
    PII_TOUCH = "pii_touch"               # Reads or writes PII.
    APPROVAL_GATE = "approval_gate"       # Can pause for human approval.
    LONG_RUNNING = "long_running"         # May exceed default timeout.
    STREAMING = "streaming"               # Streams incremental output.


# ---------------------------------------------------------------------------
# Node Definition
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeDefinition:
    """Complete contract for a single node type at a single version.

    Attributes:
        type_id: Namespaced identifier (e.g. ``"telegram.sendMessage"``,
            ``"core.condition"``). MUST be globally unique across all
            registered nodes at a given version.
        version: Monotonic integer version of the definition. Two
            definitions with the same ``type_id`` but different
            ``version`` are distinct contracts; workflows pin the
            version they were built against.
        name: Human-readable display name.
        category: Grouping for the UI (e.g. ``"communication"``,
            ``"core"``, ``"ai"``).
        description: One-paragraph explanation shown in the UI.
        input_ports: Tuple of typed input ports.
        output_ports: Tuple of typed output ports.
        input_schema: JSON Schema (draft 2020-12) for the node's
            ``parameters`` object. Used by the frontend to build the
            configuration form and by the compiler to validate values.
        output_schema: JSON Schema for the node's output payload.
            Empty dict means "any JSON is permitted".
        ui_schema: Optional frontend hints (field ordering, widgets,
            placeholders). Schema-versioned separately from
            ``input_schema``.
        executor_key: Stable string key resolved by the Node Registry
            to a concrete NodeExecutor instance. Example:
            ``"connector.telegram.message.send"``. Plugins register
            executors under this key; the Graph Runtime never imports
            Python modules by user-supplied names.
        capabilities: Tuple of advisory capability tokens (see
            ``NodeCapability``). Consulted by the Policy Broker and
            the Graph Compiler.
        supports_retry: Whether the node type can meaningfully be
            retried by the runtime.
        supports_timeout: Whether the node type respects
            ``timeout_seconds``. Some nodes (e.g. Approval) are
            inherently long-running and ignore timeouts.
        requires_credentials: Whether the node type MUST declare at
            least one entry in ``credential_refs`` for the graph to
            be valid.

    Validation:
        * ``type_id`` and ``name`` are non-empty.
        * ``version`` is >= 1.
        * ``executor_key`` is non-empty.
        * The combined port collection passes ``validate_ports``.
    """

    type_id: str
    version: int
    name: str
    category: str
    description: str
    input_ports: tuple[PortDefinition, ...]
    output_ports: tuple[PortDefinition, ...]
    input_schema: dict[str, Any] = field(default_factory=dict)
    output_schema: dict[str, Any] = field(default_factory=dict)
    ui_schema: dict[str, Any] = field(default_factory=dict)
    executor_key: str = ""
    capabilities: tuple[str, ...] = ()
    supports_retry: bool = True
    supports_timeout: bool = True
    requires_credentials: bool = False
    credential_refs: tuple[str, ...] = ()
    is_source: bool = False
    """When ``True``, this node produces data without consuming any
    input — it is a pure source like a trigger.

    Used by **capability declaration** nodes (``web.search``,
    ``knowledge.search``, ``notebook.read``, ``notebook.list``,
    ``tasks.list``, ``memory.read``) whose only purpose is to expose
    a tool to a downstream ``agent.run`` node. Their single output
    port (``tools``) is wired into ``agent.run.tools``; the agent
    invokes the tool itself in its inner loop.

    Setting this flag exempts the definition from the "every node
    must declare at least one INPUT port" rule, matching the
    trigger exemption. The frontend renders such nodes as pure
    emitters (single ``tools`` handle, no input row).
    """
    default_retry: RetryPolicy | None = None
    allowed_providers: tuple[str, ...] | None = None
    """Optional allowlist of provider ids this node type may use
    (P1-4).

    When ``None`` (default), any provider registered with the
    automation's vault is permitted. When a tuple is supplied,
    a node instance whose ``model.provider_id`` is not in the
    tuple is REJECTED at run time with a clear
    ``ExecutionError``.

    This is the "SMTP server for a mail client" pattern: the
    node type declares its capability boundary, the operator
    cannot inadvertently route a task to a provider the node
    was never designed for (e.g., a summarization node
    accidentally configured with a specialized embedding
    provider).

    An empty tuple is a valid value meaning "no providers
    allowed" -- useful for placeholder nodes during
    development. Prefer ``None`` when intent is "no
    restriction."
    """
    """Default retry policy for this node type (P1-2).

    When set, ``GraphExecutor`` wraps ``executor.execute()`` in
    a retry loop bounded by ``max_attempts`` with exponential
    backoff. When ``None``, the runtime uses
    ``DEFAULT_NODE_RETRY_POLICY`` (3 attempts, 1s/2s backoff,
    capped at 30s).

    ``supports_retry=False`` on the node OVERRIDES this field:
    the executor performs a single attempt regardless.

    Only transient errors (see
    ``domain.execution.retry.is_transient_error``) trigger a
    retry. Permanent errors fail the node immediately.
    """
    """Stable identifiers of credential entries this node type
    consumes. Each entry is a key into the per-run resolved
    credential map (see ``ExecutionContext.credentials``).

    The composition root resolves these per-run via the
    ``SecretStore`` and passes the resulting ``{key: value}``
    dict into the ``GraphExecutor``. Empty tuple means the node
    declares no credential dependencies.

    ``requires_credentials=True`` with an empty
    ``credential_refs`` is a configuration bug. It is caught at
    graph compile time (see
    ``domain/workflow/graph_validation.py``) so that no run
    ever starts with an unresolvable dependency."""

    icon_name: str | None = None
    """Optional icon identifier consumed by the frontend NodeShell
    and NodeLibrary renderers.

    When ``None`` (default), the frontend falls back to its local
    ``node-icons`` registry keyed by ``type_id`` (Lucide icons).
    When set, the value is passed verbatim to the shared
    ``<Icon name={icon_name} />`` component, which resolves it
    against the icon manifest served from ``/icon/manifest.json``
    (e.g. ``"telegram"``, ``"openai-chatgpt"``, ``"deepseek"``).

    Domain layer stays UI-agnostic: this is a stable string token,
    not a React reference. The frontend owns the actual rendering
    and is free to ignore unknown names by falling back to the
    default Lucide icon.
    """
    brand_color: str | None = None
    """Optional brand color (hex, rgb, or any CSS color string)
    applied to the node's icon in the frontend.

    Only consulted when ``icon_name`` is set. The value is passed
    through to the frontend ``<Icon>`` component's ``style.color``
    so that monochrome SVG icons inherit the vendor's brand
    identity. Example: ``"#229ED9"`` for Telegram,
    ``"#10A37F"`` for OpenAI.

    ``None`` means "let the icon render with its own default
    colors" — multi-color brand assets (e.g. the ChatGPT logo)
    should leave this unset so their native palette is preserved.
    """

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def __post_init__(self) -> None:
        if not self.type_id or not self.type_id.strip():
            raise ValidationError(
                "NodeDefinition.type_id must be non-empty."
            )
        if "." not in self.type_id:
            raise ValidationError(
                f"NodeDefinition.type_id must be namespaced with at "
                f"least one dot (e.g. 'telegram.sendMessage'): "
                f"{self.type_id!r}."
            )
        if self.version < 1:
            raise ValidationError("NodeDefinition.version must be >= 1.")
        if not self.name or not self.name.strip():
            raise ValidationError(
                "NodeDefinition.name must be non-empty."
            )
        if not self.executor_key or not self.executor_key.strip():
            raise ValidationError(
                f"NodeDefinition.executor_key must be non-empty for "
                f"{self.type_id!r}@{self.version}."
            )

        # Combined port collection is validated as one unit so that
        # duplicate ids across input and output ports are caught.
        #
        # Nodes that legitimately have NO input ports fall into two
        # categories:
        #
        #   1. Triggers — the graph's entry point, receiving data
        #      from outside the graph (webhook payload, schedule
        #      tick, manual run, …). Identified by category.
        #
        #   2. Source / capability nodes — they DECLARE an available
        #      tool/skill/resource for a downstream agent but do not
        #      execute as a flow step (``web.search``,
        #      ``knowledge.search``, ``notebook.*``, ``tasks.list``,
        #      ``memory.read``). Identified by ``is_source=True``.
        #
        # Both must still declare at least one OUTPUT port —
        # ``validate_ports`` enforces non-empty collections.
        validate_ports(
            self.input_ports + self.output_ports,
            allow_no_input=(
                self.category == "trigger" or self.is_source
            ),
        )

        for port in self.input_ports:
            if not port.is_input:
                raise ValidationError(
                    f"NodeDefinition {self.type_id!r}@{self.version} "
                    f"declares port {port.id!r} as input but its "
                    f"direction is OUTPUT."
                )
        for port in self.output_ports:
            if not port.is_output:
                raise ValidationError(
                    f"NodeDefinition {self.type_id!r}@{self.version} "
                    f"declares port {port.id!r} as output but its "
                    f"direction is INPUT."
                )

    # ------------------------------------------------------------------
    # Derived
    # ------------------------------------------------------------------

    @property
    def key(self) -> tuple[str, int]:
        """Stable identity tuple ``(type_id, version)``."""
        return (self.type_id, self.version)

    def input_port_by_id(self, port_id: str) -> PortDefinition | None:
        for port in self.input_ports:
            if port.id == port_id:
                return port
        return None

    def output_port_by_id(self, port_id: str) -> PortDefinition | None:
        for port in self.output_ports:
            if port.id == port_id:
                return port
        return None

    def has_capability(self, capability: str) -> bool:
        return capability in self.capabilities


__all__ = ["NodeCapability", "NodeDefinition"]
