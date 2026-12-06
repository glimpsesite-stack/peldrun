# docs/automation/07-connectors.md

```markdown
# PELDRUN Automation — Connector Platform

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md`, `02-architecture.md`, `03-domain-model.md`, `04-database-schema.md`, `05-api-reference.md`, `06-workers.md`.

---

## Table of Contents

1. [Why Connectors Are Untrusted](#1-why-connectors-are-untrusted)
2. [The Connector Platform Architecture](#2-the-connector-platform-architecture)
3. [The Connector Manifest](#3-the-connector-manifest)
4. [The JSON-RPC Transport](#4-the-json-rpc-transport)
5. [The Connector Protocol](#5-the-connector-protocol)
6. [The Connector Supervisor](#6-the-connector-supervisor)
7. [The Connector Registry](#7-the-connector-registry)
8. [The Package Manager](#8-the-package-manager)
9. [The Subprocess Runtime](#9-the-subprocess-runtime)
10. [The Connector Host](#10-the-connector-host)
11. [Connections and Secrets](#11-connections-and-secrets)
12. [Event Subscriptions](#12-event-subscriptions)
13. [Bundled Connector: Telegram](#13-bundled-connector-telegram)
14. [Bundled Connector: Email (IMAP/SMTP)](#14-bundled-connector-email-imapsmtp)
15. [Writing a New Connector](#15-writing-a-new-connector)
16. [Security Model](#16-security-model)
17. [Failure Modes](#17-failure-modes)
18. [Debugging Connectors](#18-debugging-connectors)

---

## 1. Why Connectors Are Untrusted

The connector platform exists because **external code cannot be trusted**.
A connector is third-party code that:

- Talks to a network the platform does not control (Telegram, an SMTP
  server, a customer's webhook endpoint).
- Parses data from arbitrary sources (customer messages, email headers,
  HTTP responses).
- Holds credentials the operator supplied (bot tokens, passwords).

If a connector ran inside the automation service's process, a bug or
exploit in the connector would compromise the entire platform: read the
automation DB, steal other connections' secrets, take down workers.

The platform's solution: **every connector runs in its own OS process**,
communicating with the automation service over a strict, versioned
protocol. The automation service treats the connector's responses as
untrusted input and validates everything it receives.

### 1.1 Threat Model

| Threat | Defense |
|---|---|
| Connector reads other connections' secrets | Connector receives only its own connection config; secrets fetched per-call |
| Connector corrupts automation DB | Connector has no DB access; all communication is via JSON-RPC |
| Connector calls OS APIs (`rm -rf /`) | Connector runs as the same OS user (no sandbox today); operator must approve `filesystem` permission |
| Connector opens arbitrary network connections | Operator must approve `network` permission |
| Connector crashes the automation service | Separate processes; supervisor restarts with backoff |
| Connector exfiltrates data to a third party | Would require `network` permission; visible in audit |
| Connector hangs forever | Supervisor enforces RPC timeouts |

**What is NOT defended today:**

- **OS-level sandboxing.** A malicious connector can call `os.system` to
  do anything the operator's user account can do, if it has `filesystem`
  permission. This is a known limitation. A future phase will use
  containers, seccomp filters, or an equivalent isolation mechanism.
- **Network egress filtering.** A connector with `network: true` can
  reach any endpoint, not just its declared one. The permission is a
  coarse grant, not a fine-grained ACL.

**Consequence:** Connectors are treated as **trusted code that runs in
an isolated process** — trusted in the sense that the operator must
review and approve them before installation, but isolated so a bug or
compromise does not spread to the automation service.

---

## 2. The Connector Platform Architecture

The platform has six major components:

```
┌─────────────────────────────────────────────────────────────────────┐
│  Automation Service (FastAPI, one process)                          │
│                                                                     │
│  ┌──────────────────┐  ┌──────────────────┐  ┌──────────────────┐  │
│  │  Connector       │  │  Connector       │  │  Event           │  │
│  │  Supervisor      │  │  Registry        │  │  Subscriptions   │  │
│  │                  │  │                  │  │                  │  │
│  │  - Validation    │  │  - FS scanning   │  │  - Reconcile     │  │
│  │  - Permissions   │  │  - Manifest      │  │    sync          │  │
│  │  - Backoff       │  │    parsing       │  │  - Lookup for    │  │
│  │                  │  │                  │  │    dispatch      │  │
│  └────────┬─────────┘  └──────────────────┘  └──────────────────┘  │
│           │                                                         │
│           ▼                                                         │
│  ┌──────────────────┐  ┌──────────────────┐  ┌──────────────────┐  │
│  │  Subprocess      │  │  Channel         │  │  Outbox Worker   │  │
│  │  Runtime         │  │  Adapters        │  │                  │  │
│  │                  │  │                  │  │  - Deliver via   │  │
│  │  - spawn         │  │  - Telegram      │  │    channel       │  │
│  │  - JSON-RPC      │  │  - Email         │  │  - Retry         │  │
│  │    over STDIO    │  │                  │  │  - Mark status   │  │
│  └────────┬─────────┘  └──────────────────┘  └──────────────────┘  │
│           │                                                         │
└───────────┼─────────────────────────────────────────────────────────┘
            │
            │  os/exec (child process)
            ▼
┌─────────────────────────────────────────────────────────────────────┐
│  Connector Process (separate OS process)                            │
│                                                                     │
│  ┌────────────────────────────────────────────────────────────────┐ │
│  │  Connector Code (e.g. telegram/connector.py)                  │ │
│  │                                                                │ │
│  │  - Reads JSON-RPC requests from STDIN                          │ │
│  │  - Writes JSON-RPC responses to STDOUT                         │ │
│  │  - Implements: initialize, send, health, shutdown,             │ │
│  │    subscribe_events                                            │ │
│  │  - Makes external network calls (Telegram API, SMTP server)    │ │
│  └────────────────────────────────────────────────────────────────┘ │
│                                                                     │
└─────────────────────────────────────────────────────────────────────┘
```

### 2.1 Component Responsibilities

| Component | Location | Responsibility |
|---|---|---|
| **Connector Supervisor** | `connectors/supervisor.py` | Lifecycle: contract validation, source-hash verification, permission gating, restart backoff |
| **Connector Registry** | `connectors/registry.py` | Filesystem scanning, manifest parsing, `(package_key, version)` lookup |
| **Subprocess Runtime** | `adapters/connector_runtime/subprocess_runtime.py` | Spawning, killing, I/O management for child processes |
| **JSON-RPC Framing** | `connectors/rpc.py` | Length-prefixed message encoding/decoding, request/response correlation |
| **Package Manager** | `connectors/package_manager.py` | ZIP install/uninstall, bundled collision detection |
| **Subscription Manager** | `connectors/subscriptions.py` | Reconcile `event_subscriptions` against `automations.triggers` |
| **Channel Adapter** | `adapters/channels/{telegram,email,fake}.py` | Translate `ChannelPort` operations to JSON-RPC calls |
| **Connector Host** | `connectors/host.py` | Documentation marker; the "host" role is split across runtime + rpc + supervisor |

---

## 3. The Connector Manifest

The manifest is the connector's declaration of what it does and what it
needs. It is a JSON file at the archive root (or bundled package root).

### 3.1 Schema

```json
{
  "id": "telegram",
  "name": "Telegram",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "description": "Optional human-readable description",
  "runtime": {
    "type": "python",
    "entry_point": "connector:Connector"
  },
  "auth": {
    "type": "bot_token",
    "fields": [
      {
        "key": "bot_token",
        "label": "Bot Token",
        "required": true,
        "secret": true
      }
    ]
  },
  "capabilities": {
    "inbound_events": ["message.received"],
    "outbound_actions": ["message.send"],
    "modes": ["polling"]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

### 3.2 Field Reference

| Field | Type | Required | Purpose |
|---|---|---|---|
| `id` | string | ✅ | Package key, unique per connector |
| `name` | string | ✅ | Display name |
| `version` | string | ✅ | Semantic version |
| `api_contract` | string | ✅ | Must be in `SUPPORTED_API_CONTRACTS` |
| `description` | string | — | Human-readable |
| `runtime.type` | string | ✅ | Currently `"python"` |
| `runtime.entry_point` | string | ✅ | `"module:ClassName"` import path |
| `auth.type` | string | ✅ | `"bot_token"`, `"username_password"`, `"oauth2"`, `"none"` |
| `auth.fields` | array | — | Required config fields (see below) |
| `capabilities.inbound_events` | array | ✅ | Event types the connector can produce |
| `capabilities.outbound_actions` | array | ✅ | Action types the connector can perform |
| `capabilities.modes` | array | ✅ | `"polling"` or `"webhook"` |
| `permissions.network` | bool | ✅ | `true` = requires network access |
| `permissions.filesystem` | bool | ✅ | `true` = requires FS access |

### 3.3 Auth Field Schema

Each entry in `auth.fields` declares one input the operator must provide
when creating a connection:

```json
{
  "key": "imap_password",
  "label": "IMAP Password",
  "required": true,
  "secret": true,
  "placeholder": "your-password",
  "default": ""
}
```

| Field | Purpose |
|---|---|
| `key` | Field name (matches what the connector reads from `config`) |
| `label` | UI label |
| `required` | If true, UI blocks submit when empty |
| `secret` | If true, stored via `SecretStore`; NEVER in `config_json` |
| `placeholder` | UI placeholder text |
| `default` | Default value (rare; used for optional fields) |

### 3.4 The `api_contract` Field

The `api_contract` declares which version of the JSON-RPC protocol the
connector speaks. Currently only `"peldrun.connector.v1"` is supported.

**Why this exists:** If the protocol evolves (e.g. v2 adds streaming
events), a v1 connector remains compatible. The supervisor rejects
connectors that declare an unsupported contract before they start. This
prevents a silent protocol mismatch that would manifest as confusing
runtime errors.

**When `SUPPORTED_API_CONTRACTS` grows:**

- Adding v2: connectors can declare `"v2"`, and the runtime selects the
  matching protocol handler.
- Removing v1: any installed v1 connector fails at launch with a clear
  error. The operator upgrades it.

### 3.5 Manifest Validation

`connectors/manifest.py:parse_manifest(raw_dict)` validates:

- All required fields present.
- `runtime.type == "python"` (currently the only supported type).
- `runtime.entry_point` matches `"module:ClassName"` pattern.
- `auth.type` is one of the known values.
- `capabilities.inbound_events` and `outbound_actions` are non-empty lists.
- `capabilities.modes` contains at least one of `"polling"` / `"webhook"`.
- `permissions.network` / `permissions.filesystem` are booleans.

Invalid manifests raise `ManifestValidationError` with a `field` and
`reason` for the UI to display.

---

## 4. The JSON-RPC Transport

### 4.1 Wire Protocol

The automation service and the connector communicate over STDIO using
**JSON-RPC 2.0** with **length-prefixed framing**.

**Length prefix:**

```
<length>\n<json-payload>
```

Where `<length>` is the decimal byte count of `<json-payload>`.

**Example:**

```
45
{"jsonrpc":"2.0","id":1,"method":"health","params":{}}
```

Followed by the response:

```
67
{"jsonrpc":"2.0","id":1,"result":{"status":"healthy","details":{}}}
```

### 4.2 Why Length-Prefixed

The alternative is newline-delimited JSON (one JSON object per line). But
JSON payloads can contain embedded newlines inside strings, which would
need escaping. Length-prefixing avoids any escaping concern: the reader
knows exactly how many bytes to read.

**Trade-off:** The length prefix must be exact. A single off-by-one byte
in the length corrupts the stream. The protocol is strict — both sides
use the same framing code (`connectors/rpc.py`).

### 4.3 Message Types

**Request (service → connector):**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "send",
  "params": {
    "payload": {
      "chat_id": "123456789",
      "text": "Hello"
    },
    "idempotency_key": "case_reply:case-1:click-abc"
  }
}
```

**Success response (connector → service):**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "status": "sent",
    "external_message_id": "tg-42",
    "error_code": null,
    "error_message": null
  }
}
```

**Error response (connector → service):**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "error": {
    "code": -32000,
    "message": "Telegram API error: 401 Unauthorized"
  }
}
```

**Notification (connector → service, no response expected):**

```json
{
  "jsonrpc": "2.0",
  "method": "event",
  "params": {
    "event_type": "message.received",
    "payload": {
      "external_message_id": "tg-msg-42",
      "sender_external_id": "123456789",
      "content": "Where is my order?",
      "received_at": "2026-12-06T14:00:00Z"
    }
  }
}
```

### 4.4 Request/Response Correlation

Every request has an `id` (integer). The connector must respond with the
same `id`. Responses without a matching pending request are ignored
(logged at WARNING).

**Timeout:** Each request has a configurable timeout (default 30 seconds).
If the connector does not respond, the service raises
`ConnectorRpcTimeoutError`. For delivery operations, this results in an
`UNCERTAIN` outbox state — the send may have succeeded.

### 4.5 Error Codes

Standard JSON-RPC error codes used:

| Code | Meaning |
|---|---|
| `-32700` | Parse error (invalid JSON) |
| `-32600` | Invalid request (malformed JSON-RPC) |
| `-32601` | Method not found |
| `-32602` | Invalid params |
| `-32603` | Internal error |
| `-32000` | Application error (e.g. Telegram API error) |

The `error.data` field may carry additional structured context.

### 4.6 STDIO Handling

**STDOUT is protocol-only.** The connector must never print to stdout
except for JSON-RPC messages. Any stray output corrupts the stream.

**STDERR is for logging.** The connector writes human-readable logs to
stderr. The service captures them and prefixes them with the connector's
package key before logging.

**Example logging from a connector:**

```python
import sys

def log(msg):
    print(f"[telegram-connector] {msg}", file=sys.stderr, flush=True)
```

---

## 5. The Connector Protocol

The connector must implement five methods. These are the only
`method` values the JSON-RPC layer dispatches.

### 5.1 `initialize`

**Called:** Once, immediately after process spawn.

**Purpose:** The connector reads its configuration and prepares for
operation. Must not fail on transient network errors — those are
handled by the method calls, not by init.

**Request:**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "initialize",
  "params": {
    "connection_id": "01a24809-...",
    "config": {
      "bot_username": "@support_bot"
    },
    "secrets": {
      "bot_token": "1234567890:ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    }
  }
}
```

**Note:** Secrets are passed as plaintext at initialize time. The
connector should hold them in memory and never persist them to disk.

**Response:**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "ok": true
  }
}
```

**Failure response:**

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "error": {
    "code": -32000,
    "message": "Bot token is invalid: 401 Unauthorized"
  }
}
```

If `initialize` fails, the supervisor does not start the connection.
The error is surfaced to the API caller.

### 5.2 `send`

**Called:** When the outbox worker has a delivery to perform.

**Purpose:** Send one message to the external service.

**Request:**

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "method": "send",
  "params": {
    "payload": {
      "chat_id": "123456789",
      "text": "Your order ships today."
    },
    "idempotency_key": "case_reply:case-1:click-abc"
  }
}
```

**Response (success):**

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "result": {
    "status": "sent",
    "external_message_id": "tg-msg-42"
  }
}
```

**Response (uncertain — network timeout):**

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "result": {
    "status": "uncertain",
    "external_message_id": null,
    "error_message": "Timeout waiting for Telegram API"
  }
}
```

**Response (permanent failure):**

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "result": {
    "status": "sent",
    "error_code": "chat_not_found",
    "error_message": "Telegram returned 400: chat not found"
  }
}
```

**Important:** A permanent failure returns `status: "sent"` with a
populated `error_code`. This is deliberate — the connector delivered the
request to the external service, which rejected it. The `error_code`
tells the outbox worker this is a permanent failure, not a network issue.

**The `idempotency_key` contract:** The connector **should** forward the
key to the external service if the service supports idempotency (e.g. as
a header or message ID). This makes the delivery effectively-once for
services that honor it. Currently, neither Telegram nor email (SMTP) supports
idempotency, so the key is informational only.

### 5.3 `health`

**Called:** On-demand (via `POST /connections/{id}/test`) and periodically
by the supervisor.

**Purpose:** Check whether the connector can currently communicate with
its external service.

**Request:**

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "method": "health",
  "params": {}
}
```

**Response (healthy):**

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "result": {
    "status": "healthy",
    "details": { "latency_ms": 145 }
  }
}
```

**Response (unhealthy):**

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "result": {
    "status": "unhealthy",
    "details": {
      "error": "Telegram API returned 503"
    }
  }
}
```

### 5.4 `shutdown`

**Called:** When the supervisor stops the connector.

**Purpose:** Clean up resources (close HTTP sessions, flush state).

**Request:**

```json
{
  "jsonrpc": "2.0",
  "id": 4,
  "method": "shutdown",
  "params": {}
}
```

**Response:**

```json
{
  "jsonrpc": "2.0",
  "id": 4,
  "result": { "ok": true }
}
```

After `shutdown` returns, the connector should exit. If it does not exit
within a grace period, the supervisor kills it with `SIGTERM`, then
`SIGKILL`.

### 5.5 `subscribe_events` (Inbound Only)

**Called:** After `initialize`, if the manifest declares
`capabilities.inbound_events`.

**Purpose:** Tell the connector to start polling / listening. The
connector emits `event` notifications as messages arrive.

**Request:**

```json
{
  "jsonrpc": "2.0",
  "id": 5,
  "method": "subscribe_events",
  "params": {
    "event_types": ["message.received"]
  }
}
```

**Response:**

```json
{
  "jsonrpc": "2.0",
  "id": 5,
  "result": {
    "ok": true,
    "mode": "polling",
    "poll_interval_seconds": 5
  }
}
```

**After this:** The connector runs a background task (asyncio loop) that
polls the external service. When a message arrives, it emits an `event`
notification (see §4.3).

**Notification format (repeated):**

```json
{
  "jsonrpc": "2.0",
  "method": "event",
  "params": {
    "event_type": "message.received",
    "payload": {
      "external_message_id": "tg-msg-42",
      "sender_external_id": "123456789",
      "sender_display_name": "Alice",
      "content": "Where is my order?",
      "received_at": "2026-12-06T14:00:00Z",
      "thread_key": "telegram:123456789",
      "attachments": []
    }
  }
}
```

**Important:** Event delivery is **at-least-once**. The connector must
deduplicate on its side (by `external_message_id`) if the external
service allows re-delivery. The inbox worker also deduplicates on
`(connection_id, external_event_id)`.

---

## 6. The Connector Supervisor

**File:** `connectors/supervisor.py`
**Class:** `ConnectorSupervisor`

The supervisor is the gatekeeper between the API and the subprocess
runtime. It enforces four validation gates before spawning a connector.

### 6.1 The Four Gates

```
1. Contract check
   manifest.api_contract ∈ SUPPORTED_API_CONTRACTS

2. Source-hash check (installed packages only)
   manifest.source_hash == connector_packages.source_hash
   (Detects tampering after install)

3. Permission check
   manifest.permissions.network → approved_permissions.network
   manifest.permissions.filesystem → approved_permissions.filesystem
   (Fail-closed: missing permission = deny)

4. Backoff check
   restart_count < MAX_RESTARTS_IN_WINDOW
   next_allowed_start_monotonic <= now
   (Prevents tight crash loops)
```

Only if all four pass does the supervisor call `runtime.start()`.

### 6.2 Construction

```python
supervisor = ConnectorSupervisor(
    runtime=SubprocessRuntime(),
    approved_permissions={
        "telegram": {"network": True, "filesystem": False},
        "email-imap": {"network": True, "filesystem": False},
    },
)
```

The `approved_permissions` dict is loaded from the DB at startup (from
`connector_packages.approved_permissions_json`). It is passed by
reference; changes to the dict affect the supervisor immediately.

### 6.3 The Four Supervisor Errors

| Error | Meaning | HTTP |
|---|---|---|
| `ContractMismatchError` | Manifest declares an unsupported `api_contract` | 409 |
| `SourceHashMismatchError` | Manifest changed since install | 409 |
| `PermissionDeniedError` | Required permission not granted | 403 |
| `RestartBackoffError` | Connector is in a crash-loop backoff | 503 |

### 6.4 Restart Backoff

If `runtime.start()` raises, the supervisor increments a per-package
counter and applies exponential backoff:

```
delay = 2 ^ (restart_count - 1) seconds, capped at 300s
```

**Restart history is in-memory only.** A service restart resets all
counters. This is deliberate: an operator-initiated restart is an
implicit "try again" signal.

**The counter resets to zero on a successful start.**

### 6.5 Startup Sequence

When `ensure_running()` is called:

```
1. Validate contract
2. Validate source hash (if installed)
3. Validate permissions
4. Validate backoff
5. Call runtime.start(package_key, version, entry_point, connection_config)
   - The runtime spawns the process and calls `initialize`
6. On success: reset the backoff counter, return ProcessInfo
7. On failure: increment counter, apply backoff, raise the error
```

### 6.6 Shutdown Sequence

```python
await supervisor.ensure_stopped(package_key="telegram", version="1.0.0")
```

Calls `runtime.stop()`:

1. Send `shutdown` RPC.
2. Wait up to 5 seconds for the process to exit.
3. If still running, send `SIGTERM`.
4. Wait up to 5 seconds.
5. If still running, send `SIGKILL`.

The service's lifespan shutdown calls `supervisor.stop_all()` which
stops every running connector.

### 6.7 Permission Management

Permissions are **per-package**, not per-connection. Two Telegram
connections share the same `telegram` package grant.

**Grant:**

```python
supervisor.grant_permissions(
    package_key="telegram",
    network=True,
    filesystem=False,
)
```

**Revoke:**

```python
supervisor.revoke_permissions(package_key="telegram")
```

The API's `POST /connections/{id}/permissions` endpoint uses these. The
DB update must happen in the same request (see
`application/connections/permissions.py`).

### 6.8 Health Check

```python
healthy = await supervisor.health(package_key="telegram", version="1.0.0")
```

Delegates to `runtime.health()`, which sends the `health` RPC and
returns `True` if the response is `status: "healthy"`.

---

## 7. The Connector Registry

**File:** `connectors/registry.py`
**Class:** `ConnectorRegistry`

The registry scans the filesystem for connector manifests and returns
parsed, validated manifest DTOs.

### 7.1 On-Disk Layout

```
<packages_root>/
├── bundled/
│   ├── telegram/
│   │   ├── manifest.json
│   │   └── connector.py
│   └── email/
│       ├── manifest.json
│       ├── connector.py
│       └── parsing.py
├── installed/
│   ├── slack-1.0.0/
│   │   ├── manifest.json
│   │   └── slack_connector.py
│   └── webhook-2.1.0/
│       ├── manifest.json
│       └── webhook_connector.py
├── .tmp/               (extraction staging; not scanned)
└── .trash/             (uninstall staging; not scanned)
```

**Two sources:**

- **`bundled/`** — ships with the platform. Cannot be uninstalled.
- **`installed/`** — installed from ZIP. Can be uninstalled.

The registry scans both.

### 7.2 Scan API

```python
registry = ConnectorRegistry(packages_root=Path("/path/to/packages"))
result = await registry.scan()
# result.valid: tuple[RegisteredManifest, ...]
# result.broken: tuple[BrokenManifest, ...]
```

**`RegisteredManifest`:**

```python
@dataclass(frozen=True, slots=True)
class RegisteredManifest:
    manifest: Manifest          # Parsed + validated
    source: Literal["bundled", "installed"]
    source_hash: str            # SHA-256 of raw manifest bytes
    file_path: Path             # Full path
```

**`BrokenManifest`:**

```python
@dataclass(frozen=True, slots=True)
class BrokenManifest:
    file_path: Path
    source: Literal["bundled", "installed"]
    reason: str                 # Human-readable failure reason
```

### 7.3 Lookup API

```python
entry = await registry.find(package_key="telegram", version="1.0.0")
```

Scans, then finds the first match by exact `(package_key, version)`.

**No caching.** Filesystem scans are fast (sub-millisecond per file) and
must always reflect current disk state. If caching is added later, it
must be explicitly invalidated on install/uninstall.

### 7.4 Source Hash

The `source_hash` is SHA-256 of the raw manifest file bytes. This is
stored in `connector_packages.source_hash` at install time.

**Purpose:** Detect post-install tampering. If the operator edits
`manifest.json` directly, the on-disk hash differs from the stored one,
and the supervisor refuses to launch.

**Limitations:** The hash covers only the manifest, not the rest of the
package. A modified `connector.py` would not be detected by this check.
Future work should hash the entire package directory.

### 7.5 Broken Manifest Handling

A manifest that fails to parse is collected into `BrokenManifest` and
logged at WARNING. The scan does not fail — other valid manifests are
returned.

**When a broken manifest is fixed:** The operator fixes the file on disk
or reinstalls the package. The next scan picks it up as valid.

---

## 8. The Package Manager

**File:** `connectors/package_manager.py`
**Purpose:** Install a connector from a ZIP, uninstall an installed
connector.

### 8.1 Install Flow

```
1. Extract ZIP to <packages>/.tmp/<uuid>/
2. Locate manifest.json at archive root
3. Parse + validate manifest
4. Reject if bundled/<package_key>/ exists
5. Reject if installed/<package_key>-<version>/ exists
6. Reject if (package_key, version) row exists in DB
7. Move .tmp/<uuid>/ to installed/<package_key>-<version>/
8. Insert connector_packages row
9. On DB failure, delete the moved directory
```

**Atomicity:** The filesystem move happens before the DB insert. If the
DB insert fails, the moved directory is deleted. If the process crashes
between the move and the insert, the next install attempt will hit the
"directory already exists" check and fail with a clear error.

### 8.2 Archive Safety

The ZIP is extracted via `knowledge/ingest/archive.py:extract_archive`,
which enforces:

- **No path traversal.** `../` and absolute paths are rejected.
- **No backslash paths.** Windows-style separators are rejected.
- **Size caps.** Max 200 members, 5MB per member, 50MB total.
- **In-memory extraction.** Nothing touches disk until the manifest is
  validated.

A malicious ZIP cannot:
- Write outside the extraction directory.
- Cause disk fill (via zip bombs).
- Include symlinks (symlinks are not extracted).

### 8.3 Uninstall Flow

```
1. Reject if package is bundled
2. Move installed/<package_key>-<version>/ to .trash/<uuid>/
3. Update connector_packages.status = 'disabled'
4. Best-effort delete .trash/<uuid>/
```

**Why move to trash first:** If the DB update fails after the move, we
can move back. If the DB update succeeds but the trash delete fails, the
trash entry is inert — it will never be scanned as a package, and
nothing references it.

**The DB row is disabled, not deleted.** Historical connections and runs
reference `package_id`; deleting the row would break those FKs. Disabling
prevents new connections but preserves history.

### 8.4 Bundled Package Protection

Two checks prevent bundled override:

1. **Install-time:** If `bundled/<package_key>/` exists, install is
   rejected.
2. **Uninstall-time:** If `connector_packages.source == 'bundled'`,
   uninstall is rejected.

**Rationale:** Bundled packages are the "known-good" implementations.
Allowing override would let a malicious ZIP replace the shipped Telegram
connector with a spy version.

---

## 9. The Subprocess Runtime

**File:** `adapters/connector_runtime/subprocess_runtime.py`
**Class:** `SubprocessRuntime`

The runtime owns the actual OS process lifecycle: `asyncio.create_subprocess_exec`,
STDIO pipes, signal handling.

### 9.1 Responsibilities

- **Spawn.** `asyncio.create_subprocess_exec` with the correct Python
  interpreter and the connector's entry point.
- **Wire I/O.** STDIN (write JSON-RPC requests), STDOUT (read
  responses), STDERR (capture logs).
- **Track processes.** Map `(package_key, version)` → `asyncio.subprocess.Process`.
- **Health checks.** Delegate to the JSON-RPC layer.
- **Kill.** Send `shutdown`, then `SIGTERM`, then `SIGKILL` with
  timeouts.

### 9.2 Spawn Command

```python
import sys

args = [
    sys.executable,            # The current Python interpreter
    "-m", "omweb.automation.connectors.runner",
    "--package-key", package_key,
    "--version", version,
    "--entry-point", entry_point,
]

process = await asyncio.create_subprocess_exec(
    *args,
    stdin=asyncio.subprocess.PIPE,
    stdout=asyncio.subprocess.PIPE,
    stderr=asyncio.subprocess.PIPE,
    limit=1024 * 1024,         # 1 MB line limit for STDIO
)
```

**`runner.py`** (the module invoked): imports the connector's entry point
class and runs the JSON-RPC loop.

### 9.3 Runner Behavior

`connectors/runner.py`:

1. Parses CLI args (`--package-key`, `--version`, `--entry-point`).
2. Resolves the entry point (`module:ClassName` → import).
3. Instantiates the class.
4. Enters the JSON-RPC loop:
   - Reads a length-prefixed message from STDIN.
   - Dispatches to the connector's method.
   - Writes the length-prefixed response to STDOUT.
   - On `shutdown` method: exits cleanly.

**The runner is the only code that the process executes directly.** The
connector's own code is imported by the runner and invoked via the RPC
methods.

### 9.4 STDIO Management

**STDIN:** The service writes JSON-RPC requests. The runner reads them
line-by-line (length-prefixed).

**STDOUT:** The runner writes JSON-RPC responses and event notifications.
The service reads them and correlates by `id`.

**STDERR:** The connector writes logs. The service reads them in a
separate task and prefixes each line with `[<package_key>-<version>]`
before logging.

**Any stdout output that is not JSON-RPC** corrupts the stream and causes
the supervisor to kill the process. This is intentional: connectors must
not print debug info to stdout.

### 9.5 Process Registry

The runtime maintains a dict:

```python
self._processes: dict[tuple[str, str], ConnectorProcess] = {}
```

Where `ConnectorProcess` bundles:

- The `asyncio.subprocess.Process`
- The RPC client (a task that handles request/response correlation)
- The STDERR reader task
- The event handler callback

When `start()` is called for an existing `(package_key, version)`, the
runtime returns the existing process's info (idempotent).

### 9.6 Stop Sequence

```python
async def stop(self, *, package_key: str, version: str) -> None:
    entry = self._processes.pop((package_key, version), None)
    if entry is None:
        return

    # 1. Send shutdown RPC (5s timeout)
    try:
        await entry.rpc_client.call("shutdown", timeout=5.0)
    except Exception:
        pass

    # 2. Wait for exit (5s)
    try:
        await asyncio.wait_for(entry.process.wait(), timeout=5.0)
        return
    except asyncio.TimeoutError:
        pass

    # 3. SIGTERM (5s)
    entry.process.terminate()
    try:
        await asyncio.wait_for(entry.process.wait(), timeout=5.0)
        return
    except asyncio.TimeoutError:
        pass

    # 4. SIGKILL
    entry.process.kill()
    await entry.process.wait()
```

The `stop_all()` method iterates over all processes and calls `stop()`
on each. This is the shutdown path for the automation service.

### 9.7 Crash Detection

If a connector process exits unexpectedly (exit code != 0), the runtime
logs the exit code and the last STDERR lines. The supervisor sees the
process is no longer running and applies backoff.

**The runtime does NOT auto-restart.** A crashed connector stays crashed
until the operator calls `POST /connections/{id}/start` again (which
triggers the backoff check).

---

## 10. The Connector Host

**File:** `connectors/host.py`
**Purpose:** Documentation marker; no executable code.

The "Connector Host" role in the plan's architecture is split across
three modules:

| Role | Module |
|---|---|
| **OS process host** | `adapters/connector_runtime/subprocess_runtime.py` |
| **Protocol host** | `connectors/rpc.py` |
| **Policy host** | `connectors/supervisor.py` |

`host.py` documents this split and exports the module names as
`HOST_COMPONENTS`. It does not implement any logic.

**Why not consolidate:** The three modules have different lifecycles.
`SubprocessRuntime` is instantiated once at startup and lives until
shutdown. `Supervisor` is instantiated once and stays. `rpc.py` is a
stateless library. Merging them would create a monolith with tangled
responsibilities.

---

## 11. Connections and Secrets

### 11.1 Connection Lifecycle

```
1. POST /connections            → row created, status=active, health=unknown
2. POST /connections/{id}/permissions  → grants recorded (per-package)
3. POST /connections/{id}/secrets/{key} → secret encrypted + stored
4. POST /connections/{id}/test         → health probe
5. POST /connections/{id}/start        → process spawned
6. (runtime executes)
7. POST /connections/{id}/stop         → process terminated
8. (connection can be soft-deleted or re-enabled)
```

### 11.2 The Config / Secret Split

**`config_json`:** Non-secret configuration. Visible in the API response
(`GET /connections/{id}`). Contains things like `bot_username`, `imap_host`.

**`connection_secrets`:** Encrypted values. Never returned by the API.
Contains things like `bot_token`, `imap_password`.

**Why this matters:** A `GET /connections` list would leak all bot
tokens if secrets were in `config_json`. Splitting them means the list
endpoint is safe to expose in the UI.

### 11.3 Secret Encryption

Secrets are encrypted via `SecretStore` with:

- **Backend:** OS keyring (preferred) or AES-256-GCM (fallback).
- **AAD:** `f"{project_id or 'global'}|{connection_id}|{secret_key}"`.
- **Format:** `v1:base64url(nonce ‖ ciphertext ‖ tag)`.

The AAD binding means:

- A ciphertext copied to a different row fails decryption.
- A ciphertext decrypted with the wrong scope fails decryption.

See `shared/security/crypto.py` for the implementation.

### 11.4 What the Connector Receives

When a connector is initialized, the runtime:

1. Loads the connection's `config_json`.
2. Loads all secrets for the connection (decrypting each via
   `SecretStore.get_secret`).
3. Passes both as `initialize` params.

The connector sees the plaintext secrets at init time. It should hold
them in memory and never persist them.

**What the connector does NOT receive:**

- Other connections' secrets.
- The master key.
- The encryption algorithm (it does not need it — the service decrypts).

### 11.5 Secret Rotation

To rotate a secret:

1. `POST /connections/{id}/secrets/bot_token` with the new plaintext.
2. `POST /connections/{id}/stop`
3. `POST /connections/{id}/start`

The old ciphertext is overwritten in place. The connector receives the
new secret on `initialize`.

**Zero-downtime rotation is not supported today.** The connector must
be restarted to pick up the new secret.

---

## 12. Event Subscriptions

### 12.1 The Projection

`event_subscriptions` is a **denormalized projection** of
`automations.triggers`. It exists for dispatch speed: the inbox worker
queries it by `(event_type, connection_id)` instead of walking every
automation's `triggers_json` blob.

### 12.2 The Source of Truth

The source of truth is `automations.triggers_json`. If the projection
and the source diverge, the source wins.

**Guarantee:** The `SubscriptionManager` keeps them in sync on every
automation create/update. The projection is a cache, not an authority.

### 12.3 The Sync Contract

`SubscriptionManager.sync_for_automation(automation, now_iso)`:

1. Parse `automation.triggers`.
2. For each trigger with `type == "event"`:
   - Extract `(event_type, connection_id)`.
   - Validate the connection exists (skip if not — never create an
     orphaned FK).
3. Compare with existing rows for this automation.
4. Insert missing rows.
5. Delete stale rows.
6. Re-enable rows that exist but are `enabled=0`.

**Idempotent:** Running twice produces the same state.

**Best-effort:** A failure (e.g. missing connection) is logged but does
not raise. The automation remains usable via manual/schedule triggers.

### 12.4 Dispatch Query

When an event arrives:

```sql
SELECT * FROM event_subscriptions
WHERE enabled = 1
  AND (event_type IS NULL OR event_type = :event_type)
  AND (connection_id IS NULL OR connection_id = :connection_id)
ORDER BY created_at ASC;
```

**Wildcard semantics:**

- `event_type = NULL` matches any event type.
- `connection_id = NULL` matches any connection.

**Consequence:** An automation with a subscription `(NULL, NULL)` fires on
every event. This is almost never what the operator wants; the UI should
warn.

### 12.5 Deduplication

Two triggers with the same `(event_type, connection_id)` collapse to one
subscription. The dispatcher would otherwise fire the automation twice
per event.

**Implementation:** `_desired_pairs()` returns a `set`, so duplicates
within one automation's triggers are naturally deduplicated.

### 12.6 Replay and Recovery

If the sync fails (e.g. transient DB error), the operator can force a
re-sync via a manual API call (planned; not yet implemented). For now,
the only way to force a re-sync is to re-save the automation.

**When an automation is deleted:** Its subscriptions are deleted by the
`ON DELETE CASCADE` FK.

**When an automation is paused/disabled:** Its subscriptions remain but
are not matched during dispatch — the use case skips paused automations
before creating runs.

---

## 13. Bundled Connector: Telegram

**Location:** `connectors/bundled/telegram/`
**Files:** `manifest.json`, `connector.py`

### 13.1 Manifest

```json
{
  "id": "telegram",
  "name": "Telegram",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "runtime": {
    "type": "python",
    "entry_point": "connector:Connector"
  },
  "auth": {
    "type": "bot_token",
    "fields": [
      {
        "key": "bot_token",
        "label": "Bot Token",
        "required": true,
        "secret": true
      }
    ]
  },
  "capabilities": {
    "inbound_events": ["message.received"],
    "outbound_actions": ["message.send"],
    "modes": ["polling"]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

### 13.2 Behavior

**Inbound:** Long-polls the Telegram Bot API `getUpdates` endpoint every
~5 seconds. On receiving a message:

- Extracts `update_id`, `message_id`, `chat_id`, `from.id`, `text`.
- Emits a `message.received` event with the message details.
- Updates the connector's internal `offset` to `update_id + 1`.
- Persists the offset via `connection_state` (state key:
  `telegram_offset`).

**Outbound:** `sendMessage` to the Telegram Bot API. Returns the
`message_id` as `external_message_id`.

**Deduplication:** Telegram can redeliver updates if the connector
crashes before persisting the offset. The inbox worker deduplicates on
`(connection_id, external_event_id)`, so redelivered events are ignored.

**Rate limiting:** Telegram enforces 30 messages/second per bot. The
connector must not exceed this. Future work: token-bucket rate limiter.

### 13.3 Configuration

Required secret:

- `bot_token` — the Telegram bot token from BotFather.

Optional config:

- `bot_username` — informational only (shown in UI).

### 13.4 What It Does NOT Do

- **Does not manage commands.** `/start`, `/help`, etc. are treated as
  regular messages. The automation workflow decides how to respond.
- **Does not handle webhooks.** Only polling mode is supported.
- **Does not manage attachments.** Media messages are stored as metadata
  (filename, size, type), but the binary content is not fetched.

---

## 14. Bundled Connector: Email (IMAP/SMTP)

**Location:** `connectors/bundled/email/`
**Files:** `manifest.json`, `connector.py`, `parsing.py`

### 14.1 Manifest

```json
{
  "id": "email-imap",
  "name": "Email (IMAP/SMTP)",
  "version": "1.0.0",
  "api_contract": "peldrun.connector.v1",
  "runtime": {
    "type": "python",
    "entry_point": "connector:Connector"
  },
  "auth": {
    "type": "username_password",
    "fields": [
      { "key": "imap_host", "label": "IMAP Host", "required": true },
      { "key": "imap_port", "label": "IMAP Port", "required": true, "default": "993" },
      { "key": "imap_username", "label": "IMAP Username", "required": true },
      { "key": "imap_password", "label": "IMAP Password", "required": true, "secret": true },
      { "key": "imap_use_ssl", "label": "Use SSL/TLS", "required": false, "default": "true" },
      { "key": "smtp_host", "label": "SMTP Host", "required": true },
      { "key": "smtp_port", "label": "SMTP Port", "required": true, "default": "587" },
      { "key": "smtp_username", "label": "SMTP Username", "required": true },
      { "key": "smtp_password", "label": "SMTP Password", "required": true, "secret": true },
      { "key": "smtp_use_tls", "label": "Use STARTTLS", "required": false, "default": "true" },
      { "key": "from_address", "label": "From Address", "required": true }
    ]
  },
  "capabilities": {
    "inbound_events": ["message.received"],
    "outbound_actions": ["message.send"],
    "modes": ["polling"]
  },
  "permissions": {
    "network": true,
    "filesystem": false
  }
}
```

### 14.2 Behavior

**Inbound:** Polls IMAP every ~30 seconds. For each new message:

- Parses RFC 822 headers via `parsing.py:parse_message`.
- Extracts `Message-ID`, `From`, `To`, `Cc`, `Subject`, `Date`.
- Computes `thread_key`:
  1. If `In-Reply-To` present: use it.
  2. Else if `References` present: use the first ID.
  3. Else: use `Message-ID` (opens a new thread).
- Extracts text/plain body (or strips HTML if no plain part).
- Extracts attachment metadata (filename, MIME type, size).
- Emits a `message.received` event.
- Marks the message as `\Seen` on the IMAP server.

**Outbound:** Sends via SMTP. Sets `In-Reply-To` and `References` headers
from the original message (if the payload includes them).

**Loop prevention:** Ignores messages with:

- `Auto-Submitted: auto-generated` header.
- `Precedence: bulk|list|junk` header.
- `List-Unsubscribe` header present.

**Thread correlation:** Uses `Message-ID`, `In-Reply-To`, `References`
headers. The support `process_message` use case uses the `thread_key` to
match cases.

### 14.3 The `parsing.py` Module

`parsing.py` provides pure helpers:

- `parse_message(raw) -> ParsedEmail`: Turns bytes / str / Message into a
  structured dataclass.
- `ParsedEmail.thread_key`: Computes the thread key from headers.
- `ParsedEmail.body_text`: Best-effort plain-text body.
- `ParsedEmail.attachments`: Metadata list.
- `ParsedEmail.is_auto_submitted`: Boolean for loop prevention.

`parsing.py` has no network code. It is used by `connector.py` and by
unit tests.

### 14.4 Configuration

Required secrets:

- `imap_password`
- `smtp_password`

Required config:

- `imap_host`, `imap_port`, `imap_username`
- `smtp_host`, `smtp_port`, `smtp_username`
- `from_address`

Optional config:

- `imap_use_ssl` (default: true)
- `smtp_use_tls` (default: true)

### 14.5 What It Does NOT Do

- **Does not sync folders other than INBOX.** A future enhancement could
  add folder selection.
- **Does not download attachment binaries.** Only metadata.
- **Does not handle PGP/S-MIME.** Encrypted emails appear as raw
  multipart payloads.
- **Does not support OAuth2.** Only username/password. Gmail, Outlook,
  and other providers requiring OAuth2 require an app-specific password.

---

## 15. Writing a New Connector

### 15.1 The Scaffold

Create a directory `connectors/bundled/<name>/` (or prepare a ZIP for
`installed/`) with:

```
<name>/
├── manifest.json
├── __init__.py
└── connector.py
```

### 15.2 The Manifest

Follow the schema in §3.1. Key decisions:

- **`permissions.network`**: `true` if the connector makes any outbound
  network call (almost always true for channels).
- **`permissions.filesystem`**: `true` only if the connector reads/writes
  local files (rare; most connectors use only STDIO).
- **`auth.type`**: One of `bot_token`, `username_password`, `oauth2`, or
  `none`. Determines which fields the UI prompts for.
- **`capabilities`**: List only what the connector actually supports. A
  connector that declares `message.send` must implement it or fail
  clearly.

### 15.3 The Connector Class

```python
class Connector:
    """<Name> connector implementation."""

    def __init__(self) -> None:
        self._config: dict = {}
        self._secrets: dict = {}
        self._poll_task: asyncio.Task | None = None
        self._rpc_writer: Callable | None = None

    async def initialize(
        self, *, connection_id: str, config: dict, secrets: dict
    ) -> dict:
        """Store config, validate credentials.

        Must NOT fail on transient network errors. Those are handled
        by the health check and by individual method calls.
        """
        self._config = config
        self._secrets = secrets
        # Optional: validate credentials here.
        return {"ok": True}

    async def send(
        self, *, payload: dict, idempotency_key: str
    ) -> dict:
        """Send one message to the external service.

        Return one of:
          {"status": "sent", "external_message_id": "..."}
          {"status": "sent", "error_code": "...", "error_message": "..."}
          {"status": "uncertain", "error_message": "..."}
        """
        try:
            external_id = await self._do_send(payload)
            return {
                "status": "sent",
                "external_message_id": external_id,
            }
        except PermanentError as exc:
            return {
                "status": "sent",
                "error_code": exc.code,
                "error_message": str(exc),
            }
        except (TimeoutError, ConnectionError) as exc:
            return {
                "status": "uncertain",
                "error_message": str(exc),
            }

    async def health(self) -> dict:
        """Probe the external service.

        Return one of:
          {"status": "healthy", "details": {...}}
          {"status": "unhealthy", "details": {"error": "..."}}
        """
        try:
            await self._probe()
            return {"status": "healthy", "details": {}}
        except Exception as exc:
            return {"status": "unhealthy", "details": {"error": str(exc)}}

    async def shutdown(self) -> dict:
        """Clean up resources."""
        if self._poll_task is not None:
            self._poll_task.cancel()
            self._poll_task = None
        return {"ok": True}

    async def subscribe_events(self, *, event_types: list[str]) -> dict:
        """Start polling / listening for inbound events."""
        self._rpc_writer = _get_rpc_writer()  # provided by runner
        self._poll_task = asyncio.create_task(self._poll_loop())
        return {"ok": True, "mode": "polling"}

    async def _poll_loop(self) -> None:
        """Poll the external service, emit events."""
        while True:
            try:
                messages = await self._fetch_new()
                for msg in messages:
                    await self._emit_event(msg)
            except Exception as exc:
                print(f"[connector] poll error: {exc}", file=sys.stderr)
            await asyncio.sleep(5)

    async def _emit_event(self, msg: dict) -> None:
        """Emit an event notification to the service."""
        if self._rpc_writer is None:
            return
        await self._rpc_writer({
            "jsonrpc": "2.0",
            "method": "event",
            "params": {
                "event_type": "message.received",
                "payload": msg,
            },
        })
```

### 15.4 Implementation Checklist

- [ ] `manifest.json` is valid JSON
- [ ] `manifest.runtime.entry_point` matches `"module:ClassName"`
- [ ] `Connector` class exists with all five methods
- [ ] `initialize` stores config + secrets, does NOT fail on transient errors
- [ ] `send` returns one of the three allowed status dicts
- [ ] `send` forwards `idempotency_key` if the external service supports it
- [ ] `health` returns `"healthy"` or `"unhealthy"`
- [ ] `shutdown` cancels the poll task, releases resources
- [ ] `subscribe_events` starts the poll loop
- [ ] Poll loop handles exceptions without crashing
- [ ] No `print` to stdout (only via RPC)
- [ ] Logs go to stderr
- [ ] Manifest `permissions` reflect reality
- [ ] Connector tested with a fake external service

### 15.5 Testing

- **Unit tests:** Test `send`, `health`, `parse_message` directly with
  mocks.
- **Integration tests:** Install the connector, create a connection,
  start it, send a message, verify the outbox completes.
- **Security tests:** Verify the connector does not print to stdout,
  does not read files without `filesystem: true`, does not open
  unexpected network connections.

### 15.6 Example: A Minimal Webhook Connector

```python
# connector.py
import asyncio
import sys


class Connector:
    def __init__(self) -> None:
        self._url: str = ""
        self._secret: str = ""

    async def initialize(self, *, connection_id: str, config: dict, secrets: dict) -> dict:
        self._url = config.get("webhook_url", "")
        self._secret = secrets.get("webhook_secret", "")
        if not self._url:
            raise ValueError("webhook_url is required")
        return {"ok": True}

    async def send(self, *, payload: dict, idempotency_key: str) -> dict:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            try:
                async with session.post(
                    self._url,
                    json=payload,
                    headers={
                        "X-Idempotency-Key": idempotency_key,
                        "Authorization": f"Bearer {self._secret}",
                    },
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as resp:
                    if resp.status >= 500:
                        return {
                            "status": "uncertain",
                            "error_message": f"HTTP {resp.status}",
                        }
                    if resp.status >= 400:
                        return {
                            "status": "sent",
                            "error_code": "webhook_rejected",
                            "error_message": f"HTTP {resp.status}",
                        }
                    return {
                        "status": "sent",
                        "external_message_id": None,
                    }
            except asyncio.TimeoutError:
                return {
                    "status": "uncertain",
                    "error_message": "timeout",
                }

    async def health(self) -> dict:
        return {"status": "healthy", "details": {}}

    async def shutdown(self) -> dict:
        return {"ok": True}

    async def subscribe_events(self, *, event_types: list[str]) -> dict:
        # Webhook connectors receive events via HTTP POST, not via polling.
        # This method is not supported.
        raise NotImplementedError("webhook connector is outbound-only")
```

---

## 16. Security Model

### 16.1 Defense in Depth

| Layer | Defense |
|---|---|
| **Process isolation** | Connector runs in a separate OS process |
| **Protocol** | Only JSON-RPC over STDIO; no memory sharing |
| **Manifest validation** | Strict schema; unknown fields rejected |
| **Source hash** | Post-install tampering detected |
| **Permission gate** | Network and FS access explicitly granted |
| **No stdout** | Protocol stream cannot be corrupted |
| **STDERR logging** | All logs go through the service, prefixed |
| **Restart backoff** | Crash loops cannot flood the system |
| **No auto-restart** | Deterministic bugs cannot create infinite loops |
| **Secret isolation** | Each connector gets only its own connection's secrets |

### 16.2 What Is NOT Defended (Known Limitations)

- **OS-level sandboxing.** A malicious connector can call
  `os.system("rm -rf /")` if the operator's user has permission. The
  `filesystem: true` permission is the only gate. Future work: containers.
- **Network egress filtering.** A connector with `network: true` can
  reach any endpoint, not just its declared one. No egress allowlist.
- **Resource limits.** A connector can consume unlimited CPU/memory
  until the OS intervenes. No cgroups/rlimits.
- **Package content verification.** The source hash covers only
  `manifest.json`, not the rest of the package.

### 16.3 Operator Responsibility

The operator must:

1. Review a connector's source code before installing it.
2. Grant only the permissions the connector actually needs.
3. Monitor the connector's STDERR logs for anomalies.

**The platform cannot protect against a malicious connector with `filesystem: true` and `network: true` permissions.** That is a grant of full trust. The platform's defense is that the operator must actively choose to grant it.

### 16.4 The Permission Model

Permissions are declared in the manifest and granted per-package.

**Grant is not inheritance.** A new version of a package does not
inherit the old version's grants — it starts with zero permissions. The
operator must re-grant.

**Revoke is immediate.** Calling `revoke_permissions` removes the grant
from the supervisor's in-memory state. The next `start()` will fail with
`PermissionDeniedError`.

### 16.5 Secret Handling in the Connector

The connector receives plaintext secrets at `initialize` time. It must:

- Hold them in memory only.
- Never write them to disk.
- Never log them.
- Never send them to any endpoint other than the declared external
  service.

**There is no technical enforcement of these rules.** A malicious
connector could log the secrets. This is a known risk of the trusted-code
model. The source review (16.3) is the defense.

---

## 17. Failure Modes

### 17.1 Install Failures

| Failure | Behavior |
|---|---|
| Invalid ZIP | 400 `invalid_upload`; nothing written |
| Missing manifest | 400 `validation_error`; temp dir cleaned |
| Invalid manifest | 400 `validation_error`; temp dir cleaned |
| Bundled collision | 400 `validation_error`; temp dir cleaned |
| Directory already exists | 400 `validation_error`; temp dir cleaned |
| DB insert fails | Moved directory deleted; error propagated |

### 17.2 Startup Failures

| Failure | Behavior |
|---|---|
| Contract mismatch | 409; process not spawned |
| Source hash mismatch | 409; process not spawned |
| Permission not granted | 403; process not spawned |
| Backoff active | 503; process not spawned |
| `initialize` RPC fails | 500; process killed; backoff applied |
| Process spawn fails (exec error) | 500; backoff applied |

### 17.3 Runtime Failures

| Failure | Behavior |
|---|---|
| STDIO stream corrupted | Service kills the process; backoff applied |
| RPC timeout | Depends on method: `send` → uncertain; `health` → unhealthy |
| Connector crashes (exit code != 0) | Logged; process gone; backoff applied |
| `subscribe_events` fails | Logged; no inbound events for this connection |
| Poll loop exception | Logged; loop continues |
| STDERR buffer fills | Service reads continuously; no buffer overflow |

### 17.4 Delivery Failures

| Failure | Behavior |
|---|---|
| `send` returns `status: "sent"` | Delivery complete |
| `send` returns `status: "uncertain"` | Outbox item marked UNCERTAIN |
| `send` returns an error code | Outbox item marked DEAD |
| `send` raises an exception | Outbox item marked DEAD (defensive) |
| RPC timeout during `send` | Outbox item marked UNCERTAIN (send may have succeeded) |

### 17.5 Shutdown Failures

| Failure | Behavior |
|---|---|
| `shutdown` RPC times out | SIGTERM sent |
| SIGTERM ignored | SIGKILL sent after 5s |
| Process will not die | Logged; shutdown continues |

---

## 18. Debugging Connectors

### 18.1 Where to Look

**Logs (in order of specificity):**

1. **Connector STDERR** — the connector's own logs, prefixed with
   `[<package_key>-<version>]` in the main log.
2. **Supervisor logs** — `connector.start.failed`,
   `connector.manifest.broken`, etc.
3. **Registry logs** — `connector.manifest.broken`.
4. **Runtime logs** — `connector.spawned`, `connector.exited`.
5. **API logs** — the endpoint that triggered the action.

### 18.2 Common Issues

**Connector won't start:**

1. Check `connector.start.failed` in logs.
2. If `ContractMismatchError`: upgrade the connector to a supported
   `api_contract`.
3. If `SourceHashMismatchError`: reinstall the connector.
4. If `PermissionDeniedError`: call `POST /connections/{id}/permissions`.
5. If `RestartBackoffError`: wait for the backoff window; fix the
   underlying crash.

**Connector starts but events don't arrive:**

1. Check `connector.exited` — did the process crash after starting?
2. Check the connector's STDERR for poll errors.
3. Check the external service — is the connector's credential valid?
4. Check `connection_state` — is the offset being updated?
5. Check `inbox_events` — are events arriving at all?

**Deliveries fail:**

1. Check `outbox.last_error_json` for the specific error.
2. Check `delivery_attempts` for the retry history.
3. Check the connector's STDERR for the send call.
4. If UNCERTAIN: use `POST /deliveries/{id}/reconcile` after manual
   verification.

**Connector crashes repeatedly:**

1. Look for the crash in the log (exit code + STDERR).
2. Common causes:
   - Missing secret (the connector did not get it at init).
   - Invalid external service credential.
   - Network unreachable.
   - Bug in the connector code.
3. Fix the issue; call `POST /connections/{id}/start`.

### 18.2 The Debug Workflow

```
1. Is the package installed?
   → GET /connectors/{package_id}

2. Is the connection created?
   → GET /connections/{id}

3. Are permissions granted?
   → GET /connections/{id} — look at approved_permissions (on the package)
   → If not: POST /connections/{id}/permissions

4. Are secrets set?
   → No API to list secret keys; check the manifest's auth.fields
   → If missing: POST /connections/{id}/secrets/{key}

5. Does the connection test pass?
   → POST /connections/{id}/test
   → If not: check the specific error in the response

6. Does the connection start?
   → POST /connections/{id}/start
   → If not: check the specific error (409/403/503/500)

7. Are events arriving?
   → GET /events?connection_id={id}
   → If not: check connector STDERR, external service

8. Are deliveries being made?
   → GET /deliveries?status=all
   → If not: check outbox worker logs, channel resolver
```

### 18.3 Reading the Logs

**Successful startup:**

```json
{"event": "connector.spawned", "package_key": "telegram", "version": "1.0.0", "pid": 12345}
{"event": "connector.initialized", "package_key": "telegram", "version": "1.0.0"}
{"event": "connector.subscribed", "package_key": "telegram", "version": "1.0.0", "event_types": ["message.received"]}
```

**Failed startup (permission):**

```json
{"event": "connector.start.failed", "package_key": "telegram", "version": "1.0.0", "error": "requires permissions the operator has not granted: ['network']"}
```

**Failed startup (backoff):**

```json
{"event": "connector.start.failed", "package_key": "telegram", "version": "1.0.0", "restart_count": 3, "backoff_seconds": 4.0, "error": "..."}
```

**Crash:**

```json
{"event": "connector.exited", "package_key": "telegram", "version": "1.0.0", "exit_code": 1, "stderr_tail": ["Traceback...", "..."]}
```

**Event received:**

```json
{"event": "connector.event_received", "package_key": "telegram", "version": "1.0.0", "event_type": "message.received", "external_message_id": "tg-msg-42"}
```

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Connector authors, operators managing integrations
- **Enforcement**: Any new bundled connector requires:
  - A manifest
  - The five protocol methods
  - Integration tests in `tests/integration/`
  - A section in this document
- **Review cadence**: Update when:
  - The manifest schema changes
  - The JSON-RPC protocol changes
  - A new bundled connector is added
  - The permission model changes
  - A security limitation is addressed or discovered
```
