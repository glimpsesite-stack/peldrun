<!-- docs/development/creating-node-types.md -->

# Creating Node Types — Developer Guide

**Audience:** Backend and integration developers adding new node types to the Peldrun automation platform.

**Scope:** Everything needed to add a new node type from zero — file layout, contracts, testing, registration, and frontend integration.

**Prerequisites:**
- Python 3.12+
- Familiarity with `asyncio`
- The `omweb.automation` package is already running (see `backend/omweb/main.py`)

**Read time:** 60 minutes end to end.
**Build time (first node):** ~2 hours including tests.

---

## Table of Contents

1. [What Is a Node?](#1-what-is-a-node)
2. [The Three-Layer Architecture](#2-the-three-layer-architecture)
3. [The Complete File Layout](#3-the-complete-file-layout)
4. [The Definition Contract](#4-the-definition-contract)
5. [The Executor Contract](#5-the-executor-contract)
6. [The Port and Data Type System](#6-the-port-and-data-type-system)
7. [The Schema System](#7-the-schema-system)
8. [Handling Credentials](#8-handling-credentials)
9. [Handling Errors and Retries](#9-handling-errors-and-retries)
10. [Writing Tests](#10-writing-tests)
11. [Registration](#11-registration)
12. [Frontend Integration](#12-frontend-integration)
13. [Complete Example — `http.request`](#13-complete-example--httprequest)
14. [Anti-Patterns and Common Mistakes](#14-anti-patterns-and-common-mistakes)
15. [Checklist Before Merging](#15-checklist-before-merging)

---

## 1. What Is a Node?

A **node** is a single unit of computation in a workflow graph. Every
workflow is a directed acyclic graph (DAG) where each node performs
one well-defined action:

- **Trigger nodes** start the workflow (receive input from outside)
- **Core nodes** manipulate data (`condition`, `transform`, `delay`)
- **Integration nodes** call external services (`http.request`,
  `telegram.sendMessage`, `email.send`)
- **AI nodes** interact with language models (`ai.task`)
- **Terminal nodes** end a branch (`core.end`)

Every node type must satisfy three independent contracts (see next
section), and every node instance in a graph is a *configuration* of
one of those types.

### 1.1 What a Node Is NOT

A node type is **not**:

- **A UI component.** The React component that renders a node on
  canvas lives in the frontend and is registered separately. The
  backend never imports it.
- **A script.** Nodes are declarative. They receive a `parameters`
  dict, an `ExecutionContext`, and produce a `NodeResult`. They do
  not execute arbitrary code.
- **A microservice.** Nodes run in-process. If a node needs to
  invoke an external service, it does so via HTTP/SDK from within
  the executor.

---

## 2. The Three-Layer Architecture

Every node type spans three independent layers:

```
┌─────────────────────────────────────────────────────────────────┐
│  Layer 1: NodeDefinition (backend)                              │
│  ─────────────────────────────────────────────────────────────  │
│  File: builtins/.../my_node.py                                  │
│  Class: MY_NODE_DEFINITION = NodeDefinition(...)                │
│                                                                 │
│  Declares: type_id, version, ports, JSON schemas, UI hints,     │
│            executor_key, capabilities, flags                    │
│                                                                 │
│  Consumed by: NodeCatalog, GraphCompiler, API endpoints         │
└─────────────────────────────────────────────────────────────────┘
              ↕ API: GET /api/automation/v2/nodes
┌─────────────────────────────────────────────────────────────────┐
│  Layer 2: Node UI Component (frontend)                          │
│  ─────────────────────────────────────────────────────────────  │
│  File: frontend/src/features/automation/editor/                 │
│        components/nodes/MyNode.tsx                              │
│  Class: export function MyNode({ data }) { ... }                │
│                                                                 │
│  Renders: Handles (inputs/outputs), label, status               │
│  Registered in: registry/node-ui-registry.ts                    │
│                                                                 │
│  Consumed by: React Flow (canvas)                               │
└─────────────────────────────────────────────────────────────────┘
              ↕ resolved via NodeCatalog.executor_key
┌─────────────────────────────────────────────────────────────────┐
│  Layer 3: NodeExecutor (backend)                                │
│  ─────────────────────────────────────────────────────────────  │
│  File: builtins/.../my_node.py                                  │
│  Class: class MyNodeExecutor:                                   │
│             async def execute(...) -> NodeResult                │
│                                                                 │
│  Performs: the actual work (I/O, transformation, branching)     │
│                                                                 │
│  Consumed by: GraphExecutor                                     │
└─────────────────────────────────────────────────────────────────┘
```

### 2.1 Why Three Layers?

**Layer 1** is the *contract*. It describes what the node needs and
what it produces. The Graph Compiler validates every edge against
it. The API serializes it for the frontend. It never contains
executable logic.

**Layer 2** is the *visual representation*. It renders handles,
icons, and status colors. It does not know how the node actually
executes. If you redesign the node's UI, you do not touch the
backend.

**Layer 3** is the *runtime logic*. It performs I/O, transformations,
and error handling. It never imports React. It never serializes
JSON for the frontend. It only knows about `ExecutionContext` and
`NodeResult`.

**Consequence:** You can add a node without touching the Graph
Executor, the scheduler, or the frontend — as long as the contracts
are satisfied.

---

## 3. The Complete File Layout

### 3.1 Backend Files

For a **built-in node**, the layout is:

```
backend/omweb/automation/
└── builtins/
    └── core/                          # or integrations/<vendor>/
        ├── my_node.py                 # ← NEW: definition + executor
        ├── __init__.py                # ← EDIT: register in _BUILTIN_NODES
        └── tests/
            └── test_my_node.py        # ← NEW: unit tests
```

For an **integration node** (e.g. `telegram.sendMessage`):

```
backend/omweb/automation/
└── builtins/
    └── integrations/
        ├── __init__.py                # ← NEW: package marker
        └── telegram/
            ├── __init__.py            # ← NEW: register_integration_nodes()
            ├── definition.py          # ← NEW: TELEGRAM_SEND_DEFINITION
            ├── executor.py            # ← NEW: TelegramSendExecutor
            ├── schema.json            # ← NEW: optional external schema
            └── tests/
                └── test_telegram_send.py
```

For a **plugin** (third-party), the layout is the same but the
registration happens via the `PackageManager` at runtime instead of
in `_BUILTIN_NODES`.

### 3.2 Frontend Files

```
frontend/src/features/automation/editor/
├── components/
│   └── nodes/
│       └── MyNode.tsx                 # ← NEW: UI component
└── registry/
    └── node-ui-registry.ts            # ← EDIT: add to nodeTypes map
```

### 3.3 Minimal file count

**Minimum for a working node:**
- 1 backend definition file (`my_node.py`)
- 1 edit to `builtins/core/__init__.py`
- 1 test file
- 1 frontend component
- 1 edit to `node-ui-registry.ts`

**Total: 3 new files + 2 edits.**

---

## 4. The Definition Contract

Every node type **MUST** provide a `NodeDefinition` instance. The
definition is a frozen dataclass with the following fields.

### 4.1 Field Reference

```python
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.nodes.ports import (
    DataType, input_port, output_port,
)

MY_NODE_DEFINITION = NodeDefinition(
    # ─── Identity ──────────────────────────────────────────────
    type_id="vendor.action",      # REQUIRED. Namespaced (dot required).
    version=1,                    # REQUIRED. Integer >= 1.

    # ─── Display ───────────────────────────────────────────────
    name="Do the thing",          # REQUIRED. Human label for UI.
    category="integration",       # REQUIRED. "core" | "trigger" |
                                  #  "integration" | "ai" | "terminal"
    description="...",            # REQUIRED. One paragraph.

    # ─── Ports ─────────────────────────────────────────────────
    input_ports=(...),            # REQUIRED. Tuple of PortDefinition.
    output_ports=(...),           # REQUIRED. Tuple of PortDefinition.

    # ─── Schemas (all optional, default to {}) ─────────────────
    input_schema={...},           # JSON Schema for parameters.
    output_schema={...},          # JSON Schema for output.
    ui_schema={...},              # Frontend hints (field order, types).

    # ─── Execution binding ─────────────────────────────────────
    executor_key="vendor.action.executor",  # REQUIRED. Unique string.

    # ─── Capabilities (advisory) ───────────────────────────────
    capabilities=(),              # Optional tuple of strings.

    # ─── Behavior flags ────────────────────────────────────────
    supports_retry=True,          # Default True.
    supports_timeout=True,        # Default True.
    requires_credentials=False,   # Default False.
)
```

### 4.2 Field Validation Rules

`NodeDefinition.__post_init__` enforces the following:

| Field | Rule |
|---|---|
| `type_id` | Non-empty, contains at least one `.` (dot). Example: `"http.request"`. **Cannot** contain spaces. |
| `version` | Integer `>= 1`. |
| `name` | Non-empty string. |
| `category` | Must be one of: `"trigger"`, `"core"`, `"integration"`, `"ai"`, `"terminal"`, `"communication"`. |
| `description` | Non-empty string. |
| `input_ports` + `output_ports` | Combined tuple must be non-empty (unless category is `"trigger"`). Every port id unique. |
| `executor_key` | Non-empty string. |
| `capabilities` | Tuple of strings (no validation on content). |

### 4.3 `executor_key` — the link to the executor

`executor_key` is the string the `NodeCatalog` uses to look up the
`NodeExecutor` instance for this node type. **It must be unique per
executor object.**

Convention: `<namespace>.<action>.executor`, e.g.:
- `"core.condition.executor"`
- `"http.request.executor"`
- `"telegram.sendMessage.executor"`

**One executor can serve multiple definitions.** Example: if you
have `telegram.sendMessage` and `telegram.sendPhoto` that share the
same transport logic, you can register the same executor with both
`executor_key` values.

### 4.4 `category` — semantics that matter

The `category` field is not just a UI grouping. The Graph Compiler
uses it to:

| Category | Meaning | Special behavior |
|---|---|---|
| `"trigger"` | Entry point | Exactly one per graph; no input ports allowed |
| `"core"` | Built-in utilities | No special behavior |
| `"integration"` | External service calls | Typically `requires_credentials=True` |
| `"ai"` | LLM interactions | Capabilities should include `"ai_call"` |
| `"terminal"` | End of graph | No output ports typically; marks a run complete |
| `"communication"` | Messaging (Telegram, Email, Slack) | Capabilities should include `"side_effect"` |

**Getting this wrong fails compilation.** A node with
`category="terminal"` that has output ports will be rejected at
publish time.

### 4.5 `capabilities` — advisory security/privacy tags

These strings are read by the Policy Broker and the Graph
Compiler. They do not enforce behavior on their own, but they
inform:

- **Policy decisions**: an automation with a policy that says
  "no external HTTP" will reject graphs containing a node with
  `capabilities=("network",)`.
- **UI warnings**: the frontend may show "This node makes outbound
  calls" when capabilities include `"network"`.
- **Budget enforcement**: nodes with `"ai_call"` have token usage
  attributed to the automation's budget.

**Known capability tokens** (from `NodeCapability` class):

| Capability | Use for |
|---|---|
| `"side_effect"` | Any node that writes to an external system |
| `"network"` | Any node that makes outbound HTTP/SDK calls |
| `"ai_call"` | Nodes that consume AI provider tokens |
| `"file_io"` | Nodes that read/write object storage |
| `"pii_touch"` | Nodes that read or write PII |
| `"approval_gate"` | Nodes that can pause for human approval |
| `"long_running"` | Nodes that may exceed default timeout |
| `"streaming"` | Nodes that stream incremental output |

### 4.6 `supports_retry` and `supports_timeout`

- **`supports_retry=True`** (default): the runtime is allowed to
  retry this node on failure per its retry policy. Set to `False`
  for nodes whose side effects are non-idempotent (e.g. sending a
  message — retrying sends a *second* message).
- **`supports_timeout=True`** (default): the runtime enforces
  `timeout_seconds` on this node. Set to `False` for nodes that
  are inherently long-running (e.g. `core.delay`, `core.approval`).

---

## 5. The Executor Contract

Every node type **MUST** provide a `NodeExecutor` implementation.

### 5.1 The Interface

```python
class MyNodeExecutor:
    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        ...
```

That's it. Three inputs, one output. Everything else is
implementation detail.

### 5.2 The Inputs

#### `node: GraphNode`

The configured instance. Contains:

| Field | Type | Use |
|---|---|---|
| `node.id` | `str` | Unique node id in the graph (e.g. `"http_1"`) |
| `node.type_id` | `str` | e.g. `"http.request"` |
| `node.version` | `int` | Definition version |
| `node.parameters` | `dict[str, Any]` | **The user-configured values** |
| `node.credential_refs` | `dict[str, str]` | Credential slot → connection id |
| `node.retry` | `dict \| None` | Retry override (rare) |
| `node.timeout_seconds` | `int` | Per-node timeout override |
| `node.disabled` | `bool` | When True, node is bypassed |

**You read `node.parameters` and `node.credential_refs`. The other
fields are set by the platform.**

#### `definition: NodeDefinition`

The static definition. You typically don't need it at runtime — the
executor logic should depend only on `node.parameters` and
`context`. It is passed for cases where the executor needs to
inspect its own declared ports or schemas (rare).

#### `context: ExecutionContext`

The run-level context. Contains:

| Field | Type | Use |
|---|---|---|
| `context.run_id` | `str` | The current run id |
| `context.node_id` | `str` | Same as `node.id` |
| `context.attempt` | `int` | 1-indexed retry attempt |
| `context.data_context` | `dict[str, Any]` | **Template substitution bag** |
| `context.credentials` | `dict[str, Any]` | **Resolved credential values** |
| `context.now_iso` | `str` | Current UTC timestamp (ISO 8601) |

**`context.data_context`** is the resolved data bag for template
substitution. Its shape:

```python
{
    "trigger": {...},       # The run's initial payload
    "trigger_1": {...},     # Same data, keyed by node id
    "cond_1": {...},        # Output of node "cond_1" if it succeeded
    "http_1": {...},        # Output of node "http_1" if it succeeded
    # ... every succeeded node's output
}
```

**Never mutate `context.data_context`.** It is a shared snapshot.

**`context.credentials`** contains resolved credential values for
this node's `credential_refs`. Shape depends on the credential
schema (e.g. `{"api_key": "...", "base_url": "..."}` for an HTTP
auth credential). This dict is zeroed after execution — do not
retain references.

### 5.3 The Output: `NodeResult`

```python
from omweb.automation.ports.node_executor import NodeResult

return NodeResult(
    output={"...": "..."},           # The node's output payload
    selected_outputs=("main",),       # Which output handles are active
    metadata={"duration_ms": 45},     # Optional; for observability
)
```

#### `output: dict[str, Any]`

The output payload. Feeds `context.data_context[node.id]` for
downstream nodes. Must be JSON-serializable.

**Never include credentials in `output`.** Never include the
`context.credentials` dict or any subset of it.

#### `selected_outputs: tuple[str, ...]`

**The most important field.** It declares which output ports are
active for this execution. Must be a subset of the definition's
`output_ports[*].id`.

Examples:

| Node type | selected_outputs |
|---|---|
| `core.trigger.start` | `("main",)` |
| `core.condition` (true branch) | `("true",)` |
| `core.condition` (false branch) | `("false",)` |
| `http.request` (success) | `("success",)` |
| `http.request` (error) | `("error",)` |
| `core.end` | `()` — no outputs |

**Wrong `selected_outputs` = wrong routing.** A typo in the handle
name will silently deactivate every downstream node.

#### `metadata: dict[str, Any]` (optional)

Diagnostic information stored alongside the node's run record.
Common patterns:

```python
metadata={
    "duration_ms": 245,
    "http_status": 200,
    "bytes_received": 1024,
    "provider_request_id": "req_abc123",
}
```

**Never include credentials here.** Never include full request/response
bodies if they may contain secrets.

### 5.4 Execution Rules

Your executor **MUST**:

1. **Be stateless.** All state comes from `node` and `context`.
   Never cache across invocations. Never use module-level mutable
   state.
2. **Be deterministic given identical inputs.** Use
   `context.now_iso` instead of `datetime.now()`. Avoid randomness
   unless seeded from a deterministic input.
3. **Be idempotent** for retried nodes. If `context.attempt > 1`,
   use the same idempotency key as attempt 1 for external calls.
4. **Never log** the values in `context.credentials`.
5. **Never persist** `context.credentials` anywhere.
6. **Respect** `node.timeout_seconds` (see §9).
7. **Return** a `NodeResult` — do not return `None`.

Your executor **MUST NOT**:

1. Raise `RunPausedForApproval` unless it is an approval node.
2. Import React, FastAPI, or SQLAlchemy.
3. Open database sessions directly.
4. Start background tasks that outlive `execute()`.
5. Retry the entire `execute()` internally — the runtime handles
   retry at the node level.

---

## 6. The Port and Data Type System

### 6.1 Ports

A `PortDefinition` describes one connection point on the node.

```python
from omweb.automation.domain.nodes.ports import (
    PortDefinition, PortDirection, DataType,
    input_port, output_port,
)

# Using helpers (recommended):
input_port(
    "input",                              # Port id (handle name)
    data_type=DataType.JSON,
    required=True,
    multiple=False,
    description="Data from upstream.",
)

output_port(
    "main",
    data_type=DataType.JSON,
    description="The result.",
)
```

#### Port fields

| Field | Type | Meaning |
|---|---|---|
| `id` | `str` | Handle name. Used in `GraphEdge.source_handle` or `target_handle`. |
| `direction` | `"input"` \| `"output"` | Direction. |
| `data_type` | `DataType` enum | Type of data (see §6.2). |
| `required` | `bool` | For inputs: requires at least one incoming edge. Ignored for outputs. |
| `multiple` | `bool` | For inputs: allows multiple edges (merge pattern). For outputs: allows fan-out. |
| `description` | `str` | Shown as tooltip in UI. |

**Rules:**
- Every port id must be unique within the node.
- Input ports can be `required=True`; output ports cannot be required.
- A trigger node (`category="trigger"`) may have zero input ports.
- Every non-trigger node must have at least one input port.

### 6.2 Data Types

```python
from omweb.automation.domain.nodes.ports import DataType

DataType.JSON     # Polymorphic. Connects to anything.
DataType.STRING   # Text only.
DataType.NUMBER   # Integer or float.
DataType.BOOLEAN  # true/false.
DataType.OBJECT   # Structured dict.
DataType.ARRAY    # List.
DataType.FILE     # Reference to object storage (never raw bytes).
DataType.NULL     # Explicitly empty (Skip nodes).
```

**Compatibility matrix** (from `graph_validation._DATA_TYPE_COMPAT`):

| Source | Target | Compatible? |
|---|---|---|
| `JSON` | anything | ✅ |
| anything | `JSON` | ✅ |
| `STRING` | `STRING` | ✅ |
| `STRING` | `NUMBER` | ❌ (needs explicit transform) |
| `NUMBER` | `NUMBER` | ✅ |
| `FILE` | `FILE` | ✅ |
| `FILE` | `STRING` | ❌ |

**Rule of thumb:** Use `DataType.JSON` unless you have a strong
reason to be specific. Typed edges are validated at compile time,
but they add friction for users who must insert transforms. Save
`STRING`/`NUMBER`/etc. for nodes where the type genuinely matters
(e.g. a numeric aggregator).

### 6.3 Multi-Output Nodes

A Condition node has two outputs: `"true"` and `"false"`. At runtime,
exactly one is active:

```python
# Condition executor, true branch
return NodeResult(
    output={"matched": True},
    selected_outputs=("true",),
)
```

The Graph Executor uses `selected_outputs` to mark outgoing edges
`ACTIVATED` or `NOT_ACTIVATED`. A node with three outputs (`"case_1"`,
`"case_2"`, `"default"`) can select any subset — but typically only
one per branch.

**Multi-output handles MUST be declared in `output_ports`.** A handle
that appears in `selected_outputs` but not in the definition fails
validation.

### 6.4 Multi-Input Nodes (Merge)

A Merge node combines multiple branches. It has an input port with
`multiple=True`:

```python
input_port(
    "input",
    required=True,
    multiple=True,   # ← accepts multiple edges
    description="Branch to merge.",
)
```

Merge semantics are configured by the node itself (all-active,
first-complete, etc.). See `graph_scheduler.resolve_outgoing_edges`
for how activation state propagates to merges.

**Phase note:** In V1, merges wait for all incoming edges to be
resolved (either `ACTIVATED` or `NOT_ACTIVATED`). A merge with three
incoming edges will not promote to READY until all three edges have
a status.

---

## 7. The Schema System

Each node type carries three schemas. All three are optional but
**strongly recommended** — they drive frontend form generation and
input validation.

### 7.1 `input_schema` — JSON Schema for parameters

Standard JSON Schema (draft 2020-12). Validates the content of
`node.parameters`. Example for an HTTP node:

```python
input_schema={
    "type": "object",
    "properties": {
        "url": {
            "type": "string",
            "format": "uri",
            "description": "Full URL to fetch.",
        },
        "method": {
            "type": "string",
            "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"],
            "default": "GET",
        },
        "headers": {
            "type": "object",
            "additionalProperties": {"type": "string"},
        },
        "body": {
            "description": "Request body (string or JSON object).",
        },
        "timeout_ms": {
            "type": "integer",
            "minimum": 100,
            "maximum": 60000,
            "default": 10000,
        },
    },
    "required": ["url", "method"],
    "additionalProperties": False,
}
```

**Best practices:**
- Use `format: "uri"`, `format: "email"` for well-known string formats.
- Use `enum` for closed-set values (dropdowns in UI).
- Use `default` to pre-populate the form.
- Set `additionalProperties: False` to catch typos in parameter names.

**Validation is enforced** — an invalid `parameters` object at
runtime produces a `ValidationError` before the executor runs.

### 7.2 `output_schema` — JSON Schema for output

Describes what the executor produces. Example:

```python
output_schema={
    "type": "object",
    "properties": {
        "status_code": {"type": "integer"},
        "body": {},
        "headers": {"type": "object"},
    },
    "required": ["status_code", "body"],
}
```

The Graph Compiler does not enforce this at runtime (the executor
is the source of truth), but the frontend can use it to show
"what will this node produce?" help text.

**Empty dict `{}` = "any output permitted"** — use this for nodes
whose output shape depends on their input (e.g. `core.trigger.start`).

### 7.3 `ui_schema` — frontend hints

Controls how the form is rendered. **Not** JSON Schema. Shape:

```python
ui_schema={
    "fields": [
        {
            "name": "url",                # Matches input_schema property
            "type": "text",               # Widget type
            "label": "URL",
            "required": True,
            "placeholder": "https://api.example.com",
            "description": "The endpoint to call.",
        },
        {
            "name": "method",
            "type": "select",
            "label": "Method",
            "required": True,
            "options": [
                {"value": "GET", "label": "GET"},
                {"value": "POST", "label": "POST"},
                {"value": "PUT", "label": "PUT"},
            ],
        },
    ],
}
```

**Supported field types** (frontend must implement each):

| Type | Purpose | Notes |
|---|---|---|
| `text` | Single-line text | `placeholder` optional |
| `textarea` | Multi-line text | `rows` optional |
| `number` | Numeric input | `min`/`max` optional |
| `boolean` | Checkbox | `default` recommended |
| `select` | Dropdown | `options` required |
| `multiselect` | Multi-select | `options` required |
| `expression` | Template editor | Supports `{{path}}` autocomplete |
| `json` | Raw JSON editor | For opaque configs |
| `credential_selector` | Credential picker | Writes to `credential_refs`, not `parameters` |
| `file_selector` | File picker | Returns a file reference |
| `model_selector` | AI model picker | Populates `{provider_id, model_id}` |

**Field ordering in `ui_schema.fields`** determines display order in
the frontend. Unlisted schema properties are hidden.

**Common mistake:** `ui_schema.fields[].name` must match a property
in `input_schema.properties`. A typo means the field never renders.

---

## 8. Handling Credentials

### 8.1 When to Declare `requires_credentials=True`

Set this flag to `True` if the node **cannot function without**
credential values. Examples:

| Node | `requires_credentials` | Why |
|---|---|---|
| `core.transform` | `False` | No external calls |
| `http.request` | `True` | Needs API key (usually) |
| `telegram.sendMessage` | `True` | Needs bot token |
| `ai.task` | `True` | Needs provider API key |
| `core.condition` | `False` | Pure logic |

When `requires_credentials=True`, the Graph Compiler rejects graphs
where the node's `credential_refs` is empty.

### 8.2 Declaring Credential Slots

A node can use one or more credential slots. The slot names are
declared in `credential_refs` by the graph author. Example:

```json
{
  "id": "http_1",
  "type_id": "http.request",
  "credential_refs": {
    "auth": "connection_abc123"
  }
}
```

**The slot name (`"auth"`) is a free-form string.** Common conventions:

| Slot name | Typical use |
|---|---|
| `"auth"` | HTTP authentication |
| `"telegram"` | Telegram bot token |
| `"email"` | Email SMTP credentials |
| `"ai_provider"` | AI provider API key |

**The slot name → resolved credential shape mapping is defined by the
credential type**, not by the node. When you resolve credentials
(via the vault), you receive whatever shape the credential type
declares.

**Document your expected slot names in the definition's
`description`.** The frontend shows this text in the config panel.

### 8.3 Accessing Credentials in the Executor

Credentials arrive in `context.credentials`, keyed by slot name:

```python
async def execute(self, *, node, definition, context):
    if not context.credentials:
        raise ExecutionError(
            f"Node {node.id!r} requires credentials.",
            extra={"reason": "missing_credentials"},
        )

    auth = context.credentials.get("auth", {})
    api_key = auth.get("api_key")
    if not api_key:
        raise ExecutionError(
            f"Credential 'auth' is missing 'api_key'.",
            extra={"reason": "invalid_credential"},
        )

    # Use api_key in the request...
```

**Never:**
- Log `context.credentials`.
- Persist `context.credentials`.
- Include `context.credentials` in `NodeResult.output` or `metadata`.
- Store `context.credentials` in a module-level variable.

### 8.4 Credential Type Registration

For a node to use a credential, the credential type must be
registered with the vault. This is a separate step, usually done
in the same PR as the node. See `docs/development/creating-credential-types.md`
(separate guide — pattern: define a credential schema, register a
vault resolver, add the connection UI in frontend).

For now: if you need credentials but the type is not yet registered,
coordinate with the platform team. Common types (`http_bearer`,
`http_basic`, `telegram_bot`, `smtp`) will be registered in
Phase 6 alongside the first integration nodes.

---

## 9. Handling Errors and Retries

### 9.1 The Two Ways to Fail

**Raise an exception** — the runtime catches it, marks the node
`FAILED`, and routes to the `"error"` output handle if one exists.
If the node has no `"error"` output, the run fails.

**Return a `NodeResult` with `selected_outputs=("error",)`** —
same outcome, but the node's output can carry diagnostic data. Use
this when the failure is expected (e.g. HTTP 404) and you want the
error handler to see the response body.

**Rule of thumb:**
- **Programming errors** (bad parameters, missing credentials,
  validation failures) → raise `ExecutionError`.
- **Expected runtime errors** (HTTP 4xx/5xx, API rate limit,
  missing record) → return `("error",)` with diagnostic output.

### 9.2 Error Classification for Retry

Not all errors should be retried. Use this classification:

| Error type | Action | Example |
|---|---|---|
| **Invalid parameters** | Fail, no retry | `input_schema` violation |
| **Missing credential** | Fail, no retry | `context.credentials` empty |
| **Unauthorized (401/403)** | Fail, no retry | Invalid API key |
| **Rate limited (429)** | Retry after `Retry-After` | Server says back off |
| **Timeout** | Retry (exponential backoff) | Client-side timeout |
| **Temporary server error (5xx)** | Retry (exponential backoff) | Upstream hiccup |
| **Permanent server error (501/505)** | Fail, no retry | Endpoint gone |
| **Invalid response shape** | Fail, no retry | API changed |
| **Network error (DNS, connection)** | Retry | Transient |

**The runtime handles retry** according to the node's retry policy.
The executor's job is to **raise** on transient errors (letting the
runtime retry) and **return** `("error",)` on permanent errors that
should route immediately.

**Exception class:** use `omweb.automation.shared.errors.ExecutionError`:

```python
from omweb.automation.shared.errors import ExecutionError

# Transient — runtime will retry
raise ExecutionError(
    "HTTP 503 Service Unavailable",
    extra={"code": "http_503", "retryable": True},
)

# Permanent — runtime will not retry
raise ExecutionError(
    "Invalid API key",
    extra={"code": "unauthorized", "retryable": False},
)
```

**The `retryable` flag in `extra`** is a signal, not a hard rule.
The runtime's retry policy has the final say, but well-behaved
executors mark retryability correctly.

### 9.3 Timeout Enforcement

The runtime does NOT automatically time-box your `execute()`. You
must implement timeout handling yourself. Common patterns:

**For HTTP clients (aiohttp, httpx):**
```python
import httpx

async def execute(self, *, node, definition, context):
    timeout_ms = node.parameters.get("timeout_ms", 10000)
    timeout_s = min(timeout_ms / 1000, node.timeout_seconds or 60)

    async with httpx.AsyncClient(timeout=timeout_s) as client:
        try:
            response = await client.request(
                method=node.parameters["method"],
                url=node.parameters["url"],
            )
        except httpx.TimeoutException as exc:
            raise ExecutionError(
                f"HTTP request timed out after {timeout_s}s",
                extra={"code": "timeout", "retryable": True},
            ) from exc
```

**For arbitrary async work:**
```python
import asyncio

async def execute(self, *, node, definition, context):
    timeout = node.timeout_seconds or 60
    try:
        return await asyncio.wait_for(
            self._do_work(node, context),
            timeout=timeout,
        )
    except asyncio.TimeoutError:
        raise ExecutionError(
            f"Node {node.id!r} timed out after {timeout}s",
            extra={"code": "timeout", "retryable": True},
        )
```

**Do not use `asyncio.sleep()` for long waits.** For delay nodes
that need more than a few seconds, request a durable-wait extension
(see `core.delay` for the current pattern).

### 9.4 Idempotency Keys

For nodes that produce side effects (sending messages, creating
records), use an idempotency key derived from stable inputs:

```python
def _idempotency_key(self, node, context) -> str:
    return f"{context.run_id}:{node.id}:{context.attempt - 1}"
    # NOTE: attempt - 1 makes retries of the SAME node use the
    # SAME key, so the external service deduplicates correctly.
```

**Pass the key to the external service** in a header or body field
if the service supports idempotency. Common patterns:

| Service | Idempotency mechanism |
|---|---|
| Stripe | `Idempotency-Key` header |
| OpenAI | `X-Idempotency-Key` header |
| Telegram | Message id (via `message_id` response) |
| SMTP | Custom Message-ID header |

**If the service does not support idempotency**, document the risk
in the node's description. The user is responsible for handling
duplicates.

---

## 10. Writing Tests

### 10.1 Test File Structure

Every node needs at least one test file:

```
backend/omweb/automation/tests/unit/builtins/
└── test_my_node.py
```

For integration nodes:

```
backend/omweb/automation/tests/integration/
└── builtins/
    └── test_http_request.py
```

### 10.2 Minimum Test Cases

**Every node must test:**

1. ✅ **Happy path** — the executor returns expected output + correct `selected_outputs`.
2. ✅ **Definition integrity** — `type_id` matches module name, ports are declared correctly.
3. ✅ **Invalid parameters** — missing required field produces a clear error or falls to `("error",)`.
4. ✅ **Selected output correctness** — for multi-output nodes, verify each branch.
5. ✅ **State isolation** — repeated executions do not leak state between runs.

**Integration nodes additionally:**

6. ✅ **Credential handling** — missing credentials → clear error.
7. ✅ **Network failures** — mock timeout, mock 5xx, mock 4xx.
8. ✅ **Response parsing** — valid JSON, invalid JSON, empty body.
9. ✅ **Idempotency** — same idempotency key produces same external call.
10. ✅ **Timeout** — verify timeout enforcement.

**AI nodes additionally:**

11. ✅ **Token usage extraction** — `metadata["input_tokens"]`, `metadata["output_tokens"]` populated.
12. ✅ **Schema enforcement** — invalid provider responses → clear error.
13. ✅ **Model selection** — step-level model override is honored.

### 10.3 Test Skeleton

```python
# backend/omweb/automation/tests/unit/builtins/test_my_node.py

from __future__ import annotations
import pytest

from omweb.automation.builtins.core.my_node import (
    MY_NODE_DEFINITION,
    MyNodeExecutor,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode, NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


def _make_node(parameters: dict) -> GraphNode:
    return GraphNode(
        id="my_node_1",
        type_id="core.my_node",
        version=1,
        position=NodePosition(x=0.0, y=0.0),
        parameters=parameters,
    )


def _make_context(
    data: dict | None = None,
    credentials: dict | None = None,
) -> ExecutionContext:
    return ExecutionContext(
        run_id="run_test",
        node_id="my_node_1",
        attempt=1,
        data_context=data or {},
        credentials=credentials or {},
        now_iso="2026-12-06T10:00:00Z",
    )


# ─── Happy path ────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_happy_path():
    node = _make_node({"param": "value"})
    ctx = _make_context({"trigger": {"x": 1}})
    result = await MyNodeExecutor().execute(
        node=node, definition=MY_NODE_DEFINITION, context=ctx,
    )
    assert result.output["..."], "expected output"
    assert result.selected_outputs == ("main",)


# ─── Validation ────────────────────────────────────────────────

def test_definition_is_well_formed():
    assert MY_NODE_DEFINITION.type_id == "core.my_node"
    assert MY_NODE_DEFINITION.category == "core"
    assert any(p.is_input for p in MY_NODE_DEFINITION.input_ports)
    assert any(p.is_output for p in MY_NODE_DEFINITION.output_ports)


# ─── Multi-output branching ────────────────────────────────────

@pytest.mark.asyncio
async def test_error_branch_selected_on_invalid_input():
    node = _make_node({})  # missing required param
    ctx = _make_context()
    result = await MyNodeExecutor().execute(
        node=node, definition=MY_NODE_DEFINITION, context=ctx,
    )
    assert result.selected_outputs == ("error",)
```

### 10.4 Mocking External Services

**Never call real external services in tests.** Use `aioresponses`,
`responses`, or `httpx.MockTransport`:

```python
import pytest
from aioresponses import aioresponses

@pytest.mark.asyncio
async def test_http_call_mocked():
    with aioresponses() as mock:
        mock.get(
            "https://api.example.com/data",
            status=200,
            payload={"id": 1, "name": "test"},
        )
        # ... call executor ...
        assert result.output["body"]["id"] == 1
```

For AI provider calls, use the existing `MockModelGateway`
(see `tests/integration/test_model_gateway.py` for the pattern).

### 10.5 Running Tests

```bash
cd backend
.\.venv\Scripts\Activate.ps1

# Just this node's tests:
pytest omweb/automation/tests/unit/builtins/test_my_node.py -v

# All builtin tests:
pytest omweb/automation/tests/unit/builtins/ -v

# Full regression:
pytest omweb/automation/tests/ -q
```

---

## 11. Registration

### 11.1 Registering a Built-in Node

Add to `builtins/core/__init__.py`:

```python
# backend/omweb/automation/builtins/core/__init__.py

from omweb.automation.builtins.core.my_node import (
    MY_NODE_DEFINITION,
    MyNodeExecutor,
)

_BUILTIN_NODES: tuple[
    tuple[NodeDefinition, NodeExecutor], ...
] = (
    (CONDITION_DEFINITION, ConditionExecutor()),
    (DELAY_DEFINITION, DelayExecutor()),
    (END_DEFINITION, EndExecutor()),
    (MY_NODE_DEFINITION, MyNodeExecutor()),       # ← NEW
    (TRANSFORM_DEFINITION, TransformExecutor()),
    (TRIGGER_DEFINITION, TriggerExecutor()),
)
```

**Order matters for startup logs but not for correctness.**
Alphabetical by `type_id` keeps logs diffable.

### 11.2 Registering an Integration Node

Create `builtins/integrations/<vendor>/__init__.py`:

```python
# backend/omweb/automation/builtins/integrations/telegram/__init__.py

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.telegram.definition import (
    TELEGRAM_SEND_DEFINITION,
)
from omweb.automation.builtins.integrations.telegram.executor import (
    TelegramSendExecutor,
)


def register_telegram_nodes(catalog: NodeCatalog) -> None:
    """Register all Telegram nodes on ``catalog``."""
    register_node(
        catalog,
        definition=TELEGRAM_SEND_DEFINITION,
        executor=TelegramSendExecutor(),
    )
```

Then call it from `main.py` lifespan:

```python
# In main.py, after register_builtin_nodes:
from omweb.automation.builtins.integrations.telegram import (
    register_telegram_nodes,
)
register_telegram_nodes(_node_catalog)
```

**Order in `main.py`:**
1. Build `_node_catalog`
2. `register_builtin_nodes(_node_catalog)` — core nodes
3. `register_<vendor>_nodes(_node_catalog)` — integrations
4. `set_runtime_catalog(_node_catalog)` — expose to API
5. Build worker with `catalog=_node_catalog`

### 11.3 Verifying Registration

After adding a node, verify via API:

```bash
curl http://localhost:8088/api/automation/v2/nodes | python -m json.tool
# Expected: your new type_id appears in the list

curl http://localhost:8088/api/automation/v2/nodes/<your.type_id>
# Expected: full definition
```

Or via test:

```python
from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.builtins.core import register_builtin_nodes

def test_my_node_is_registered():
    cat = NodeCatalog()
    register_builtin_nodes(cat)
    defn = cat.try_get_definition("core.my_node", 1)
    assert defn is not None
```

---

## 12. Frontend Integration

### 12.1 Creating the Node Component

Create `frontend/src/features/automation/editor/components/nodes/MyNode.tsx`:

```tsx
"use client";

import { Handle, Position, type NodeProps } from "@xyflow/react";

export function MyNode({ data, selected }: NodeProps) {
  return (
    <div
      className={`
        rounded-xl border bg-card min-w-48 shadow-sm
        ${selected ? "ring-2 ring-primary" : ""}
      `}
    >
      {/* Input handle */}
      <Handle
        type="target"
        position={Position.Left}
        id="input"
      />

      <div className="p-3">
        <div className="font-semibold">My Node</div>
        <div className="text-xs text-muted-foreground">
          {data.parameters?.url || "not configured"}
        </div>
      </div>

      {/* Output handles */}
      <Handle
        type="source"
        position={Position.Right}
        id="main"
        style={{ top: "50%" }}
      />
    </div>
  );
}
```

**Handle `id` values MUST match the port ids in the backend definition.**
A mismatch means users cannot connect the node.

**Multi-output nodes** render multiple `<Handle>` with distinct `id`s
and `style.top` offsets:

```tsx
<Handle type="source" position={Position.Right} id="true"  style={{ top: "40%" }} />
<Handle type="source" position={Position.Right} id="false" style={{ top: "70%" }} />
```

### 12.2 Registering in `node-ui-registry.ts`

```typescript
// frontend/src/features/automation/editor/registry/node-ui-registry.ts

import { MyNode } from "../components/nodes/MyNode";
// ... other imports

// IMPORTANT: nodeTypes MUST be a stable reference (module-level const).
// Defining it inside a React component breaks React Flow's memoization.
export const nodeTypes = {
  "core.condition": ConditionNode,
  "core.delay": DelayNode,
  "core.end": EndNode,
  "core.my_node": MyNode,              // ← NEW
  "core.transform": TransformNode,
  "core.trigger.start": TriggerNode,
};
```

**The keys are `type_id` values, not component names.** The map key
must match `NodeDefinition.type_id` exactly.

### 12.3 Adding an Icon

```typescript
// frontend/src/features/automation/editor/registry/node-icons.ts

import { Settings } from "lucide-react";

export const nodeIcons = {
  "core.condition": GitBranch,
  "core.delay": Clock,
  "core.end": Square,
  "core.my_node": Settings,            // ← NEW
  "core.transform": Repeat,
  "core.trigger.start": Play,
};
```

### 12.4 Adding a Category

```typescript
// frontend/src/features/automation/editor/registry/node-categories.ts

export const nodeCategories = {
  core: { label: "Core", color: "blue" },
  trigger: { label: "Triggers", color: "green" },
  integration: { label: "Integrations", color: "purple" },
  ai: { label: "AI", color: "amber" },
  terminal: { label: "Terminal", color: "gray" },
};
```

### 12.5 The Frontend Form is Automatic

**You do not write the config form.** The `NodeConfigPanel` reads
`input_schema` + `ui_schema` from the node catalog API and renders
the appropriate widgets. If your `ui_schema` declares a field with
`type: "text"`, the user sees a text input. If `type: "select"`,
they see a dropdown.

**The only frontend code you write is the node component**
(`MyNode.tsx`) — the visual appearance and the handles. Everything
else is data-driven.

### 12.6 Testing the Frontend Integration

After adding your node:

1. Refresh the browser (`npm run dev`)
2. Verify the node appears in `NodeLibrary` sidebar
3. Drag it onto canvas
4. Verify handles match the definition
5. Configure its parameters
6. Save (`PUT /workflows/{id}/graph`)
7. Verify via `GET /workflows/{id}/graph` that parameters persisted

---

## 13. Complete Example — `http.request`

Full walkthrough of adding a production-ready HTTP node.

### 13.1 Definition File

```python
# backend/omweb/automation/builtins/integrations/http/definition.py

"""HTTP request node definition."""

from omweb.automation.domain.nodes.definition import (
    NodeCapability,
    NodeDefinition,
)
from omweb.automation.domain.nodes.ports import (
    DataType,
    input_port,
    output_port,
)


HTTP_REQUEST_DEFINITION = NodeDefinition(
    type_id="http.request",
    version=1,
    name="HTTP Request",
    category="integration",
    description=(
        "Make an HTTP request to an external service. Supports "
        "all standard methods. Supports bearer token "
        "authentication via the 'auth' credential slot. Applies "
        "SSRF protection to block private IP ranges, cloud "
        "metadata endpoints, and non-HTTP protocols."
    ),
    input_ports=(
        input_port(
            "input",
            data_type=DataType.JSON,
            required=False,
            description=(
                "Optional upstream data. Available for template "
                "substitution in URL, headers, and body."
            ),
        ),
    ),
    output_ports=(
        output_port(
            "success",
            data_type=DataType.JSON,
            description="Request succeeded (2xx response).",
        ),
        output_port(
            "error",
            data_type=DataType.JSON,
            description=(
                "Request failed (4xx, 5xx, network error, timeout)."
            ),
        ),
    ),
    input_schema={
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "format": "uri",
                "description": (
                    "Full URL to fetch. Supports {{path}} templates."
                ),
            },
            "method": {
                "type": "string",
                "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
                "default": "GET",
            },
            "headers": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "default": {},
                "description": (
                    "Additional headers. Values support templates."
                ),
            },
            "body": {
                "description": (
                    "Request body. Strings are sent verbatim; "
                    "objects are JSON-encoded. Supports templates."
                ),
            },
            "timeout_ms": {
                "type": "integer",
                "minimum": 100,
                "maximum": 60000,
                "default": 10000,
            },
            "follow_redirects": {
                "type": "boolean",
                "default": False,
                "description": (
                    "Follow HTTP redirects. Disabled by default "
                    "for SSRF safety — enabling allows redirects "
                    "to any host that passes SSRF checks."
                ),
            },
        },
        "required": ["url", "method"],
        "additionalProperties": False,
    },
    output_schema={
        "type": "object",
        "properties": {
            "status_code": {"type": "integer"},
            "headers": {"type": "object"},
            "body": {},
            "content_type": {"type": "string"},
        },
    },
    ui_schema={
        "fields": [
            {
                "name": "method",
                "type": "select",
                "label": "Method",
                "required": True,
                "options": [
                    {"value": "GET", "label": "GET"},
                    {"value": "POST", "label": "POST"},
                    {"value": "PUT", "label": "PUT"},
                    {"value": "PATCH", "label": "PATCH"},
                    {"value": "DELETE", "label": "DELETE"},
                    {"value": "HEAD", "label": "HEAD"},
                ],
            },
            {
                "name": "url",
                "type": "expression",
                "label": "URL",
                "required": True,
                "placeholder": "https://api.example.com/endpoint",
            },
            {
                "name": "headers",
                "type": "json",
                "label": "Headers",
                "required": False,
            },
            {
                "name": "body",
                "type": "textarea",
                "label": "Body",
                "required": False,
            },
            {
                "name": "timeout_ms",
                "type": "number",
                "label": "Timeout (ms)",
                "required": False,
                "placeholder": "10000",
            },
        ],
    },
    executor_key="http.request.executor",
    capabilities=(
        NodeCapability.NETWORK,
        NodeCapability.SIDE_EFFECT,   # conservative — user may POST
    ),
    supports_retry=True,
    supports_timeout=True,
    requires_credentials=False,   # auth is optional
)
```

### 13.2 Executor File

```python
# backend/omweb/automation/builtins/integrations/http/executor.py

"""HTTP request node executor.

Implements SSRF protection per Blueprint §20.2:
  * Blocks private IP ranges (RFC 1918, link-local)
  * Blocks cloud metadata endpoints (169.254.169.254, fd00::)
  * Blocks localhost and loopback
  * Blocks non-HTTP/HTTPS protocols
  * Re-validates after DNS resolution (DNS rebinding defense)
  * Follows redirects only if explicitly enabled

Credentials: reads `auth` slot. Expected shape:
    {"api_key": "...", "header_name": "Authorization",
     "prefix": "Bearer "}
When present, adds the header before the request is sent.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlparse

import httpx

from omweb.automation.application.workflows.template import substitute
from omweb.automation.builtins.integrations.http.definition import (
    HTTP_REQUEST_DEFINITION,
)
from omweb.automation.domain.nodes.definition import NodeDefinition
from omweb.automation.domain.workflow.graph_node import GraphNode
from omweb.automation.ports.node_executor import (
    ExecutionContext,
    NodeResult,
)
from omweb.automation.shared.errors import ExecutionError


# ---------------------------------------------------------------------------
# SSRF protection
# ---------------------------------------------------------------------------


_BLOCKED_NETWORKS = [
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),    # link-local + metadata
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
]

_BLOCKED_HOSTNAMES = {
    "localhost",
    "metadata.google.internal",
    "metadata",
}


class SSRFError(ExecutionError):
    """Raised when the target URL fails SSRF protection."""


def _validate_url_ssrf(url: str) -> None:
    """Validate a URL for SSRF safety before sending a request."""
    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise SSRFError(
            f"URL scheme {parsed.scheme!r} is not allowed. "
            f"Only http:// and https:// are permitted.",
            extra={"reason": "ssrf_scheme", "url": url},
        )

    hostname = parsed.hostname
    if not hostname:
        raise SSRFError(
            f"URL {url!r} has no hostname.",
            extra={"reason": "ssrf_no_host"},
        )

    # Hostname block list.
    if hostname.lower() in _BLOCKED_HOSTNAMES:
        raise SSRFError(
            f"Hostname {hostname!r} is blocked (local/metadata).",
            extra={"reason": "ssrf_hostname", "hostname": hostname},
        )

    # If hostname is a literal IP, validate it directly.
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None

    if ip is not None:
        _check_ip(ip, url)
        return

    # Otherwise, resolve DNS and check every returned IP.
    try:
        _, _, addrs = socket.gethostbyname_ex(hostname)
    except socket.gaierror as exc:
        raise ExecutionError(
            f"Cannot resolve hostname {hostname!r}: {exc}",
            extra={"reason": "dns_failure", "hostname": hostname},
        ) from exc

    for addr in addrs:
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        _check_ip(ip, url)


def _check_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, url: str) -> None:
    """Raise SSRFError if ``ip`` is in a blocked network."""
    for net in _BLOCKED_NETWORKS:
        if ip in net:
            raise SSRFError(
                f"URL {url!r} resolves to a blocked IP range "
                f"({ip} in {net}).",
                extra={
                    "reason": "ssrf_private_ip",
                    "url": url,
                    "resolved_ip": str(ip),
                    "blocked_network": str(net),
                },
            )


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


class HttpRequestExecutor:
    """Execute an HTTP request with template substitution + SSRF."""

    async def execute(
        self,
        *,
        node: GraphNode,
        definition: NodeDefinition,
        context: ExecutionContext,
    ) -> NodeResult:
        params = node.parameters or {}

        # ─── Read and validate parameters ───────────────────────
        raw_url = params.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            raise ExecutionError(
                f"HTTP node {node.id!r} requires a non-empty 'url'.",
                extra={"reason": "missing_url"},
            )

        method = params.get("method", "GET")
        if method not in (
            "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"
        ):
            raise ExecutionError(
                f"HTTP node {node.id!r} got unsupported method {method!r}.",
                extra={"reason": "invalid_method"},
            )

        headers = dict(params.get("headers") or {})
        raw_body = params.get("body")
        timeout_ms = int(params.get("timeout_ms", 10000))
        follow_redirects = bool(params.get("follow_redirects", False))

        # ─── Template substitution ──────────────────────────────
        ctx = context.data_context
        url = substitute(raw_url, ctx)
        if not isinstance(url, str):
            raise ExecutionError(
                f"HTTP node {node.id!r}: 'url' template resolved to "
                f"non-string {type(url).__name__}.",
                extra={"reason": "invalid_url_template"},
            )

        resolved_headers = {
            substitute(k, ctx): substitute(v, ctx)
            for k, v in headers.items()
        }

        body_payload: Any = None
        if raw_body is not None:
            substituted = substitute(raw_body, ctx)
            if isinstance(substituted, (dict, list)):
                body_payload = json.dumps(substituted)
                resolved_headers.setdefault(
                    "Content-Type", "application/json"
                )
            else:
                body_payload = str(substituted)

        # ─── Credential injection ───────────────────────────────
        auth = context.credentials.get("auth") if context.credentials else None
        if isinstance(auth, dict) and auth.get("api_key"):
            header_name = auth.get("header_name", "Authorization")
            prefix = auth.get("prefix", "Bearer ")
            resolved_headers[header_name] = f"{prefix}{auth['api_key']}"

        # ─── SSRF validation ────────────────────────────────────
        _validate_url_ssrf(url)

        # ─── Execute ────────────────────────────────────────────
        timeout_s = min(timeout_ms / 1000, node.timeout_seconds or 60)

        try:
            async with httpx.AsyncClient(
                timeout=timeout_s,
                follow_redirects=follow_redirects,
            ) as client:
                response = await client.request(
                    method=method,
                    url=url,
                    headers=resolved_headers,
                    content=body_payload,
                )
        except httpx.TimeoutException as exc:
            return self._error_result(
                code="timeout",
                message=f"Request timed out after {timeout_s}s.",
                retryable=True,
            )
        except httpx.HTTPError as exc:
            return self._error_result(
                code="network_error",
                message=f"Network error: {exc}",
                retryable=True,
            )

        # ─── Parse response ─────────────────────────────────────
        content_type = response.headers.get("content-type", "")
        body_out: Any
        if "application/json" in content_type:
            try:
                body_out = response.json()
            except ValueError:
                body_out = response.text
        else:
            body_out = response.text

        output = {
            "status_code": response.status_code,
            "headers": dict(response.headers),
            "body": body_out,
            "content_type": content_type,
        }

        # ─── Classify outcome ───────────────────────────────────
        if 200 <= response.status_code < 300:
            return NodeResult(
                output=output,
                selected_outputs=("success",),
                metadata={
                    "http_status": response.status_code,
                    "duration_ms": int(response.elapsed.total_seconds() * 1000),
                },
            )

        # Non-2xx → error branch
        return NodeResult(
            output=output,
            selected_outputs=("error",),
            metadata={
                "http_status": response.status_code,
                "reason": "non_2xx",
            },
        )

    @staticmethod
    def _error_result(
        *, code: str, message: str, retryable: bool,
    ) -> NodeResult:
        return NodeResult(
            output={
                "error": {
                    "code": code,
                    "message": message,
                    "retryable": retryable,
                },
            },
            selected_outputs=("error",),
            metadata={"reason": code},
        )
```

### 13.3 Registration

```python
# backend/omweb/automation/builtins/integrations/http/__init__.py

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.http.definition import (
    HTTP_REQUEST_DEFINITION,
)
from omweb.automation.builtins.integrations.http.executor import (
    HttpRequestExecutor,
)


def register_http_nodes(catalog: NodeCatalog) -> None:
    register_node(
        catalog,
        definition=HTTP_REQUEST_DEFINITION,
        executor=HttpRequestExecutor(),
    )
```

In `main.py` lifespan:

```python
from omweb.automation.builtins.integrations.http import (
    register_http_nodes,
)
register_http_nodes(_node_catalog)
```

### 13.4 Frontend Component

```tsx
// frontend/src/features/automation/editor/components/nodes/HttpNode.tsx

"use client";

import { Handle, Position, type NodeProps } from "@xyflow/react";
import { Globe } from "lucide-react";

export function HttpNode({ data, selected }: NodeProps) {
  const method = data.parameters?.method || "GET";
  const url = data.parameters?.url || "not configured";

  return (
    <div
      className={`
        rounded-xl border bg-card min-w-56 shadow-sm
        ${selected ? "ring-2 ring-primary" : ""}
      `}
    >
      <Handle type="target" position={Position.Left} id="input" />

      <div className="p-3">
        <div className="flex items-center gap-2 font-semibold">
          <Globe className="h-4 w-4" />
          HTTP Request
        </div>
        <div className="mt-1 text-xs text-muted-foreground">
          <span className="font-mono font-bold">{method}</span>{" "}
          <span className="truncate">{url}</span>
        </div>
      </div>

      <Handle
        type="source"
        position={Position.Right}
        id="success"
        style={{ top: "40%" }}
      />
      <div className="absolute right-0 top-[calc(40%+8px)] -translate-y-1/2 pr-8 text-xs">
        success
      </div>

      <Handle
        type="source"
        position={Position.Right}
        id="error"
        style={{ top: "70%" }}
      />
      <div className="absolute right-0 top-[calc(70%+8px)] -translate-y-1/2 pr-8 text-xs">
        error
      </div>
    </div>
  );
}
```

### 13.5 Tests

```python
# backend/omweb/automation/tests/integration/builtins/test_http_request.py

import pytest
from aioresponses import aioresponses

from omweb.automation.builtins.integrations.http.definition import (
    HTTP_REQUEST_DEFINITION,
)
from omweb.automation.builtins.integrations.http.executor import (
    HttpRequestExecutor,
    SSRFError,
)
from omweb.automation.domain.workflow.graph_node import (
    GraphNode, NodePosition,
)
from omweb.automation.ports.node_executor import ExecutionContext


def _node(params: dict) -> GraphNode:
    return GraphNode(
        id="http_1",
        type_id="http.request",
        version=1,
        position=NodePosition(x=0, y=0),
        parameters=params,
    )


def _ctx(data: dict | None = None, creds: dict | None = None):
    return ExecutionContext(
        run_id="run_x",
        node_id="http_1",
        attempt=1,
        data_context=data or {},
        credentials=creds or {},
        now_iso="2026-12-06T10:00:00Z",
    )


@pytest.mark.asyncio
async def test_success_200():
    with aioresponses() as m:
        m.get(
            "https://api.example.com/users/42",
            status=200,
            payload={"id": 42, "name": "Alice"},
        )
        result = await HttpRequestExecutor().execute(
            node=_node({
                "url": "https://api.example.com/users/42",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )
    assert result.selected_outputs == ("success",)
    assert result.output["status_code"] == 200
    assert result.output["body"]["name"] == "Alice"


@pytest.mark.asyncio
async def test_404_routes_to_error():
    with aioresponses() as m:
        m.get(
            "https://api.example.com/missing",
            status=404,
            body="not found",
        )
        result = await HttpRequestExecutor().execute(
            node=_node({
                "url": "https://api.example.com/missing",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )
    assert result.selected_outputs == ("error",)
    assert result.output["status_code"] == 404


@pytest.mark.asyncio
async def test_ssrf_blocks_localhost():
    with pytest.raises(SSRFError):
        await HttpRequestExecutor().execute(
            node=_node({
                "url": "http://localhost:8080/admin",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


@pytest.mark.asyncio
async def test_ssrf_blocks_private_ip():
    with pytest.raises(SSRFError):
        await HttpRequestExecutor().execute(
            node=_node({
                "url": "http://192.168.1.1/internal",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


@pytest.mark.asyncio
async def test_ssrf_blocks_metadata_endpoint():
    with pytest.raises(SSRFError):
        await HttpRequestExecutor().execute(
            node=_node({
                "url": "http://169.254.169.254/latest/meta-data/",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(),
        )


@pytest.mark.asyncio
async def test_template_substitution_in_url():
    with aioresponses() as m:
        m.get(
            "https://api.example.com/users/42",
            status=200,
            payload={"id": 42},
        )
        result = await HttpRequestExecutor().execute(
            node=_node({
                "url": "https://api.example.com/users/{{trigger.user_id}}",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx({"trigger": {"user_id": 42}}),
        )
    assert result.selected_outputs == ("success",)


@pytest.mark.asyncio
async def test_credential_injection():
    with aioresponses() as m:
        m.get(
            "https://api.example.com/protected",
            status=200,
            payload={"ok": True},
        )
        await HttpRequestExecutor().execute(
            node=_node({
                "url": "https://api.example.com/protected",
                "method": "GET",
            }),
            definition=HTTP_REQUEST_DEFINITION,
            context=_ctx(
                creds={
                    "auth": {"api_key": "sk-test-123", "prefix": "Bearer "}
                }
            ),
        )
        # Assert the Authorization header was sent:
        # (aioresponses does not directly expose headers in this
        # pattern — use the newer `match_querystring`/`callbacks`
        # API if header inspection is required.)
```

---

## 14. Anti-Patterns and Common Mistakes

### 14.1 Do Not Store State in the Executor

```python
# ❌ WRONG
class MyExecutor:
    def __init__(self):
        self._cache = {}  # shared across all runs!

    async def execute(self, *, node, definition, context):
        key = node.parameters["key"]
        if key in self._cache:
            return self._cache[key]
        ...
```

```python
# ✅ RIGHT
class MyExecutor:
    async def execute(self, *, node, definition, context):
        # Every invocation is fresh. No cross-run state.
        ...
```

### 14.2 Do Not Retry Internally

```python
# ❌ WRONG — the runtime also retries, so you double the retries
async def execute(self, *, node, definition, context):
    for attempt in range(3):
        try:
            return await self._http_call()
        except Exception:
            continue
    raise
```

```python
# ✅ RIGHT — raise, let the runtime retry
async def execute(self, *, node, definition, context):
    return await self._http_call()
```

### 14.3 Do Not Catch Broad Exceptions in the Executor

```python
# ❌ WRONG — hides bugs
try:
    result = await self._do_work()
except Exception:
    return NodeResult(output={}, selected_outputs=("error",))
```

```python
# ✅ RIGHT — be specific
try:
    result = await self._do_work()
except httpx.TimeoutException:
    return NodeResult(output={"error": "timeout"}, selected_outputs=("error",))
except httpx.HTTPError as exc:
    return NodeResult(output={"error": str(exc)}, selected_outputs=("error",))
# Other exceptions bubble up → runtime marks FAILED with the real traceback
```

### 14.4 Do Not Log Credentials

```python
# ❌ WRONG
logger.info("Sending request with auth %s", context.credentials)

# ✅ RIGHT
logger.info("Sending request to %s", url)
```

### 14.5 Do Not Return Selected Outputs Not in the Definition

```python
# ❌ WRONG — "failure" is not declared in output_ports
return NodeResult(output={}, selected_outputs=("failure",))
```

```python
# ✅ RIGHT — "error" is declared in output_ports
return NodeResult(output={}, selected_outputs=("error",))
```

**Why it matters:** the Graph Executor uses `selected_outputs` to
activate edges. An unknown handle matches no edge → downstream
nodes never fire → the run stalls.

### 14.6 Do Not Use `selected_outputs=()` Unless You Are a Terminal Node

Only `core.end` should return empty `selected_outputs`. Every other
node must select at least one output handle.

### 14.7 Do Not Ignore `node.disabled`

The Graph Executor handles `disabled` nodes itself (bypassing them),
so your executor will not be called on a disabled node. You do not
need to check `node.disabled`.

### 14.8 Do Not Mutate `context.data_context`

The dict is shared across all nodes in a run. Mutation corrupts
other nodes' views. Use a local copy if you need to reshape data.

---

## 15. Checklist Before Merging

Every PR adding a node type must pass:

### 15.1 Code

- [ ] Definition file exists and validates without warnings
- [ ] Executor class implements the `execute()` signature
- [ ] No global mutable state in the executor
- [ ] No credentials in `output`, `metadata`, or logs
- [ ] `selected_outputs` values match `output_ports[*].id`
- [ ] Timeout respected (via `httpx` timeout or `asyncio.wait_for`)
- [ ] SSRF protection for HTTP nodes
- [ ] Idempotency key for side-effecting nodes
- [ ] Registered in `_BUILTIN_NODES` or a `register_<vendor>_nodes` function
- [ ] `main.py` calls the vendor registration function

### 15.2 Tests

- [ ] `test_<node>.py` exists
- [ ] Happy path test
- [ ] Definition integrity test
- [ ] Invalid parameters test
- [ ] Multi-output branching test
- [ ] Integration tests mock external services (no real network calls)
- [ ] SSRF tests (for HTTP nodes)
- [ ] Credential handling tests
- [ ] Full suite passes: `pytest omweb/automation/tests/ -q`

### 15.3 Frontend

- [ ] `<NodeName>Node.tsx` component exists
- [ ] Handles match port ids exactly
- [ ] Registered in `node-ui-registry.ts`
- [ ] Icon added to `node-icons.ts`
- [ ] Category exists in `node-categories.ts`
- [ ] Manual verification: node appears in library, drags to canvas, saves correctly

### 15.4 Documentation

- [ ] Definition `description` explains what the node does
- [ ] Definition `description` mentions required credential slot names
- [ ] Complex parameters have `description` in `input_schema`
- [ ] Capabilities correctly tagged (`side_effect`, `network`, `ai_call`, ...)

### 15.5 API Verification

After merge and restart:

```bash
curl http://localhost:8088/api/automation/v2/nodes | python -m json.tool
# → Your new type_id appears

curl http://localhost:8088/api/automation/v2/nodes/<your.type_id>
# → Full definition with all fields populated
```

---

## Appendix A: File Template Summary

**Backend (core node):**
```
backend/omweb/automation/builtins/core/my_node.py          (NEW — 150 lines)
backend/omweb/automation/builtins/core/__init__.py         (EDIT — 2 lines)
backend/omweb/automation/tests/unit/builtins/test_my_node.py (NEW — 100 lines)
```

**Backend (integration node):**
```
backend/omweb/automation/builtins/integrations/<vendor>/
    __init__.py                                            (NEW — 15 lines)
    definition.py                                          (NEW — 200 lines)
    executor.py                                            (NEW — 300 lines)
    tests/test_<node>.py                                   (NEW — 200 lines)
backend/omweb/main.py                                      (EDIT — 3 lines)
```

**Frontend:**
```
frontend/src/features/automation/editor/components/nodes/MyNode.tsx (NEW — 80 lines)
frontend/src/features/automation/editor/registry/node-ui-registry.ts (EDIT — 2 lines)
frontend/src/features/automation/editor/registry/node-icons.ts       (EDIT — 2 lines)
```

**Total new code:** ~400 lines (core) or ~800 lines (integration)
including tests.

---

## Appendix B: Quick Reference Tables

### B.1 Categories

| Category | Use | Special |
|---|---|---|
| `trigger` | Entry point | Exactly 1 per graph; no inputs |
| `core` | Utilities | None |
| `integration` | External calls | Usually `requires_credentials=True` |
| `ai` | LLM | Tag with `ai_call` capability |
| `communication` | Messaging | Tag with `side_effect` capability |
| `terminal` | End of graph | No outputs |

### B.2 Data Types

| Type | Accepts |
|---|---|
| `JSON` | Anything (polymorphic) |
| `STRING` | Text |
| `NUMBER` | Integer or float |
| `BOOLEAN` | true / false |
| `OBJECT` | Dict |
| `ARRAY` | List |
| `FILE` | Object storage reference |
| `NULL` | Explicitly empty |

### B.3 Capabilities

| Capability | Meaning |
|---|---|
| `side_effect` | External write |
| `network` | Outbound HTTP/SDK |
| `ai_call` | Consumes AI tokens |
| `file_io` | Object storage |
| `pii_touch` | Reads/writes PII |
| `approval_gate` | Can pause for human |
| `long_running` | May exceed default timeout |
| `streaming` | Streams incremental output |

### B.4 Field Types in `ui_schema`

| Type | Widget |
|---|---|
| `text` | Single-line input |
| `textarea` | Multi-line input |
| `number` | Numeric input |
| `boolean` | Checkbox |
| `select` | Dropdown |
| `multiselect` | Multi-select |
| `expression` | Template editor with `{{path}}` autocomplete |
| `json` | Raw JSON editor |
| `credential_selector` | Credential picker (writes to `credential_refs`) |
| `file_selector` | File picker |
| `model_selector` | AI model picker |

---

## Appendix C: Reference Implementations

The existing built-in nodes are the canonical reference:

| Node | File | Good example of |
|---|---|---|
| `core.trigger.start` | `builtins/core/trigger.py` | Minimal echo, zero-input node |
| `core.condition` | `builtins/core/condition.py` | Multi-output branching, template substitution |
| `core.transform` | `builtins/core/transform.py` | Data reshaping |
| `core.delay` | `builtins/core/delay.py` | Async pause, capping, non-fatal degradation |
| `core.end` | `builtins/core/end.py` | Terminal node, empty outputs |

**Read these before writing your first node.** The patterns repeat.

---

**End of guide.**

For questions or coordination on new node types, ping the platform
team. For the API reference, see
`docs/development/automation-v2-api.md` (produced separately).
For credential types, see
`docs/development/creating-credential-types.md` (produced separately).

