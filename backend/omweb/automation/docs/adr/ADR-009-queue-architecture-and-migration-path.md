<!-- docs/adr/ADR-009-queue-architecture-and-migration-path.md -->

# ADR-009: Durable Queue Architecture and Migration Path

- **Status:** Proposed
- **Date:** 2026-12-06
- **Deciders:** Architecture
- **Related:** ADR-001 (Modular Monolith), ADR-005 (Durable Execution), Blueprint §31

## Context

`SqliteDurableQueue` is the current durable queue implementation backing the run
worker. The blueprint requires that scheduling be portable behind a Port so
that the queue technology can change without touching the Graph Runtime.

Three migration paths are plausible:

1. Stay on SQLite indefinitely.
2. Migrate to a Postgres-backed queue (SKIP LOCKED, e.g. `pgmq` or the
   `pg-boss` pattern).
3. Migrate to Redis / BullMQ (n8n queue-mode pattern).

The decision affects operational complexity, blast radius of failures, and
transactional guarantees of enqueue.

## Decision

**Treat the queue as an `ExecutionSchedulerPort`. `SqliteDurableQueue` is the
first adapter. Do NOT commit to a queue vendor.**

Migration path when triggers fire: **SQLite → Postgres-backed → (only if
measured) Redis**.

### Mandatory interface (`ExecutionSchedulerPort`)

The Port MUST be defined in V1 even if `SqliteDurableQueue` is the only
implementation. Workers MUST depend only on the Port, never on SQLite.

Minimum methods:

- `enqueue(run_id, priority, schedule_at)` — schedule a run for pickup.
- `lease(queue_name, visibility_timeout_seconds) -> Lease | None` — atomically
  pick a run and hold a lease for the visibility window.
- `heartbeat(lease) -> bool` — extend the lease; returns `False` if the lease
  was lost (another worker owns it).
- `complete(lease)` — mark the run as successfully processed.
- `fail(lease, retry_at, error)` — mark the run as failed; requeue after
  `retry_at` if within policy.
- `dead(lease, reason)` — send to dead-letter; no further retries.

`lease()` semantics MUST include **visibility timeout** (Temporal/n8n style).
A plain `pop()` without lease renewal is insufficient — long-running nodes
will be stolen by another worker mid-flight, causing duplicate side effects.

### Migration triggers (any one fires the migration)

- Measured p99 job pickup latency > 2 seconds over a 24-hour window.
- Sustained queue depth > 10,000 items for 1 hour.
- Requirement for multi-instance workers on shared storage (horizontal scaling).
- Reaching `SqliteDurableQueue`'s single-writer throughput ceiling under
  realistic production load.

None of these triggers is assumed to be active at V1 launch. **Measure first.**

### Why Postgres before Redis

- Postgres is already deployed (or a reasonable assumption).
- Transactional enqueue via the Outbox pattern is natural.
- `SKIP LOCKED` + `LISTEN/NOTIFY` gives multi-instance workers without a
  new infrastructure component.
- `pgmq` and `pg-boss` are proven battle-tested patterns.

### Why Redis is deferred

- n8n adopted Redis because its throughput requirements reach thousands of
  jobs per second. Peldrun's automation workloads will be in the 1–50/sec
  range for the foreseeable future.
- Redis adds a new failure mode (data loss on restart if persistence is not
  tuned), a new backup target, and a new operational surface.
- The Redis case is only justified by **measured** throughput that Postgres
  cannot sustain.

## Consequences

### Positive

- Zero new infrastructure until justified by measurement.
- Transactional enqueue with business data via Outbox.
- Preserves ADR-001 (Modular Monolith).
- Port/Adapter design makes the queue swappable without touching runtime.

### Negative

- Postgres queue has a lower throughput ceiling than Redis (~1k/sec vs ~10k+
  jobs/sec). Acceptable at current scale.
- Requires implementing `ExecutionSchedulerPort` and refactoring the worker
  to depend on the Port (net new work, but necessary regardless of queue).
- Requires implementing lease renewal and dead-letter handling if not already
  present in `SqliteDurableQueue`.

## Implementation Requirements (V1)

1. Define `ExecutionSchedulerPort` in
   `backend/omweb/automation/ports/execution_scheduler.py`.
2. Wrap `SqliteDurableQueue` in an adapter that implements the Port.
3. Update `run_worker.py` to depend only on the Port.
4. Add lease renewal: a long-running step MUST call `heartbeat()` on a fixed
   interval; the worker MUST abort if heartbeat returns `False`.
5. Add dead-letter handling: after `max_attempts`, `dead()` must be called and
   the run must be marked FAILED with a durable error record.
6. Emit `queue.enqueue`, `queue.lease`, `queue.complete`, `queue.fail`,
   `queue.dead` events to the execution event log (Blueprint §12.3).

## Alternatives Considered

### Redis immediately (rejected for V1)

Premature. Adds one infrastructure component, one failure mode, one backup
target. No measured justification.

### Postgres immediately (rejected for V1)

We don't yet know if SQLite's ceiling is a production problem. The cost of
premature migration is not zero (migration bugs, downtime, new runbook).

### Temporal (rejected for V1)

Temporal is a full replacement for the runtime, not just a queue. Keep as
reference architecture for the execution model (Blueprint §30), but do not
replace the runtime in V1. Re-evaluate in V2 if durable execution needs outgrow
our homegrown engine.

## Open Questions

- What is the current measured ceiling of `SqliteDurableQueue` in production?
  Must be measured before Phase 8 (Scaling).
- Does the current worker implement lease renewal? If not, long-running nodes
  have a recovery hazard today that must be fixed regardless of queue choice.
- Is `run_worker.py` currently coupled to `SqliteDurableQueue` directly, or
  already behind an interface? **Must verify** in Phase 0 batch 2.
