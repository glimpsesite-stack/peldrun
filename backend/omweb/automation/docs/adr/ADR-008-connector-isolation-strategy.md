<!-- docs/adr/ADR-008-connector-isolation-strategy.md -->

# ADR-008: Connector Isolation Strategy

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** Architecture
- **Related:** ADR-001 (Modular Monolith), Blueprint §20.3 (Connector Isolation)

## Context

Peldrun's connector runtime (`backend/omweb/automation/connectors/runner.py`,
`supervisor.py`) currently provides process boundaries but has not been audited
for hard isolation guarantees. The blueprint requires that untrusted plugin
code cannot compromise the host process, the API server, or other tenants.

Two isolation models are viable:

1. **Process isolation** — each connector runs in a dedicated OS subprocess
   with restricted privileges, resource limits, and network restrictions.
2. **Container isolation** — each connector runs in a container (Docker,
   gVisor, or Firecracker microVM) with filesystem and network namespacing.

Each has a different cost profile and a different threat model.

## Decision

**V1 (Releases A–E): Use process isolation with strict limits.**
Container orchestration is deferred to V2 (third-party plugin marketplace).

### Process isolation requirements (MUST)

Each connector invocation MUST:

1. Run in a dedicated subprocess (never `exec` inside the worker's address space).
2. Drop to an unprivileged UID that is not the API or worker UID.
3. Apply OS resource limits before executing user code:
   - `RLIMIT_CPU` — CPU seconds cap
   - `RLIMIT_AS` — address space cap
   - `RLIMIT_NOFILE` — open file descriptors cap
   - `RLIMIT_NPROC` — process count cap
4. Enforce a wall-clock timeout; on exceed, send `SIGKILL` (not `SIGTERM` —
   connector code may ignore the latter).
5. Mount a read-only filesystem root for the process; allow writes only to a
   per-invocation `tmpdir` that is deleted after completion.
6. Deny network egress by default; allow only explicitly-permitted hosts
   (enforced via OS-level filtering or per-connector network namespace).
7. Inherit no environment variables from the parent except an explicit
   allowlist (`PATH`, `LANG`, `TZ`).
8. Receive secrets via **stdin only** (never `argv`, never environment).
   The parent MUST zero the secret buffer in memory after writing it.

### HTTP Node SSRF is independent of connector isolation

Regardless of the isolation model, the `http.request` node MUST enforce SSRF
protection at the application layer (Blueprint §20.2). Isolation does not
substitute for URL/DNS/IP validation.

### V2 (future): Container isolation for third-party plugins

When the plugin marketplace is introduced, third-party connectors MUST run in
containers (gVisor or Firecracker preferred over Docker for stronger isolation).
First-party connectors MAY remain process-isolated if audited.

## Consequences

### Positive

- No added infrastructure cost in V1.
- Keeps ADR-001 (Modular Monolith) intact for V1.
- Process isolation mitigates the realistic threat classes for first-party
  audited connectors (buggy code, resource exhaustion, accidental data access).

### Negative

- Process isolation is weaker than containers against kernel exploits.
- Network egress filtering requires OS-level tooling (iptables/nftables or
  seccomp) that is not portable across all deployment targets (notably macOS
  developer machines and some restricted container runtimes).
- Per-connector UIDs complicate the development environment setup.

### Mitigations

- For local development, relax per-UID separation but keep resource limits and
  timeout enforcement (dev environment is already trusted).
- Document the network egress limitation in the deployment guide; production
  deployments MUST provide OS-level filtering.

## Alternatives Considered

### Containers now (rejected for V1)

Adds 200–400ms cold start per invocation, orchestration complexity, and a new
failure mode (container daemon unavailability). Not justified for first-party
audited connectors.

### No isolation (rejected)

Violates Blueprint §20.3.

### WASM sandbox (deferred)

Promising for pure-compute connectors. Cannot replace SDKs requiring native
libraries, network sockets, or vendor SDKs that ship only as Python packages.
Revisit in V2 as a third isolation tier for specific connector classes.

## Open Questions

- Which connector SDKs are currently in use that would break under
  `RLIMIT_NPROC=1`? (Some SDKs spawn worker threads or subprocesses internally.)
- Do we require per-connector UIDs today, or can we share one unprivileged UID
  in V1 with documented risk? **Recommendation:** per-connector UIDs if the OS
  allows; otherwise shared UID with an explicit note in the security policy.
- What is the current default timeout per connector invocation, and does it
  align with `WorkflowStep.timeout_seconds`? (Today it is unclear — see
  Phase 0 findings CP-002 and ST-006.)
