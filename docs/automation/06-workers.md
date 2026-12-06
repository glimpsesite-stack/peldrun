 docs/automation/06-workers.md

# PELDRUN Automation — Workers

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md`, `02-architecture.md`, `03-domain-model.md`, `04-database-schema.md`.

---

## Table of Contents

1. [Worker Model Overview](#1-worker-model-overview)
2. [Worker Supervisor](#2-worker-supervisor)
3. [Inbox Worker](#3-inbox-worker)
4. [Scheduler Worker](#4-scheduler-worker)
5. [Run Worker](#5-run-worker)
6. [Outbox Worker](#6-outbox-worker)
7. [Recovery Worker](#7-recovery-worker)
8. [Knowledge Worker](#8-knowledge-worker)
9. [Worker Startup Sequence](#9-worker-startup-sequence)
10. [Worker Shutdown Sequence](#10-worker-shutdown-sequence)
11. [Worker Health](#11-worker-health)
12. [Failure Modes Reference](#12-failure-modes-reference)
13. [Adding a New Worker](#13-adding-a-new-worker)
14. [Testing Workers](#14-testing-workers)

---

## 1. Worker Model Overview

Six background workers run inside the automation service's asyncio event
loop. Together they implement:

- Inbound event ingestion (from channels to the inbox)
- Inbound event dispatch (from inbox to runs)
- Schedule-to-run conversion
- Run execution (workflow step-by-step)
- External delivery (from outbox to channels)
- Crash recovery (fix orphaned runs and leases)
- Knowledge reindexing (project files to FTS index)

### 1.1 The Shared Contract

Every worker implements two methods:

```python
async def run_once(self, *, now_iso: str | None = None) -> T:
    """Process at most one unit of work. Return what was done."""
    ...

async def run(self, stop_event: asyncio.Event) -> None:
    """Loop until stop_event is set."""
    ...
```

**Rules:**

1. **`run_once` is deterministic.** It processes at most one "batch"
   (which may contain multiple items, e.g. up to `max_per_pass`). It
   returns a summary of what happened. Tests call `run_once` directly.

2. **`run` is a loop.** It calls `run_once` repeatedly, sleeping between
   empty passes. It stops when `stop_event` is set. Production calls `run`.

3. **The worker opens and closes its own sessions.** It does not receive
   a session; it opens one per `run_once` pass and closes it at the end.

4. **The worker never crashes the loop.** Any exception in `run_once` is
   caught and logged. The loop keeps running.

5. **The worker does not restart itself.** A crashed worker stays crashed
   until the operator intervenes. This is deliberate: an auto-restart
   would hide deterministic bugs.

### 1.2 The Pass Pattern

Every `run_once` follows this pattern:

```python
async def run_once(self, *, now_iso: str | None = None) -> PassResult:
    # 1. Compute now_iso if not supplied
    if now_iso is None:
        now_iso = to_iso(self._clock.now())

    # 2. Open a fresh session
    async with self._db_config.session_factory() as sess:
        # 3. Recover any expired leases (for queue-like workers)
        await recover_expired_leases(sess, now_iso)

        # 4. Claim at most N items
        items = await claim_items(sess, now_iso, max_count=N)

        # 5. Process each item in its own try/except
        results = []
        for item in items:
            try:
                result = await self._process_one(sess, item, now_iso)
                results.append(result)
            except Exception as exc:
                logger.exception("worker.item_failed", extra={...})
                # Continue to next item

        # 6. Commit the entire pass (or the worker's own commits, if
        #    it uses per-item transactions)

    # 7. Return the pass summary
    return PassResult(...)
```

**Note:** Step 6 (commit) is optional. Some workers use per-item
transactions (e.g. `RunWorker` commits after each run execution). Others
use one transaction per pass (e.g. `OutboxWorker` commits once at the
end). Both are valid — the choice depends on the atomicity requirements
of the specific worker.

### 1.3 The Loop Pattern

Every `run` follows this pattern:

```python
async def run(self, stop_event: asyncio.Event) -> None:
    logger.info("worker.started", extra={"worker_id": self._worker_id})
    while not stop_event.is_set():
        try:
            did_work = await self.run_once()
        except Exception:
            logger.exception("worker.loop_error")
            did_work = False

        if not did_work:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=self._idle_sleep_seconds,
                )
    logger.info("worker.stopped", extra={"worker_id": self._worker_id})
```

**Rules:**

1. **`stop_event.wait()` with a timeout** is used instead of
   `asyncio.sleep()`. This lets the worker respond to shutdown
   immediately, even when idle.

2. **`suppress(asyncio.TimeoutError)`** is essential. `wait_for` raises
   `TimeoutError` when the timeout elapses. Suppressing it lets the loop
   continue normally.

3. **The loop logs every phase** — started, stopped, and every error. An
   operator can trace the entire lifecycle in the log.

4. **`did_work` determines the sleep.** If work was done, immediately
   re-run. If not, wait before the next pass.

### 1.4 The Session Ownership Contract

**The worker owns its session lifecycle.** It does not receive a session
from the caller. It opens one at the top of `run_once`, uses it, and
closes it at the end.

**Consequences:**

- **Reads after writes** — must use `populate_existing=True` (the session
  factory sets `expire_on_commit=False`, so without it, a cached instance
  would be stale).
- **Commits are explicit** — the `async with` block auto-closes the
  session on exit, which rolls back uncommitted transactions. If the
  worker wants to persist, it must call `sess.commit()`.
- **Sessions do not survive `await`** — a session held across a network
  call would block the SQLite writer lock. Workers that make network
  calls use short sessions: load, close, call, open, save.

---

## 2. Worker Supervisor

**File:** `workers/supervisor.py`
**Class:** `WorkerSupervisor`

The supervisor owns the lifecycle of all workers. It starts them, monitors
them, and stops them.

### 2.1 Purpose

Workers are independent asyncio tasks. Without a supervisor:

- A crash in one worker would be invisible (only its own log lines).
- Shutdown would require manually cancelling each worker's task.
- The health endpoint would have to query each worker individually.

The supervisor solves all three:

- It tracks each worker's state (running, finished, crashed).
- It provides a single `stop()` that waits for all workers with a
  timeout.
- It exposes a `health()` method that returns per-worker status.

### 2.2 Construction

```python
supervisor = WorkerSupervisor({
    "inbox": inbox_worker.run,
    "scheduler": scheduler_worker.run,
    "recovery": recovery_worker.run,
    "run": run_worker.run,
    "outbox": outbox_worker.run,
})
```

The mapping is `name → async callable`. Each callable takes an
`asyncio.Event` (the stop signal) and runs until the event is set.

**Insertion order matters.** The supervisor stops workers in insertion
order. The correct order is:

1. **Producers first** (inbox, scheduler, recovery) — so they stop
   creating new work.
2. **Consumer last** (outbox) — so in-flight deliveries complete.

This is why `outbox` is added last in `main.py`.

### 2.3 Lifecycle

```python
await supervisor.start()      # Spawn one asyncio task per worker
# ... application runs ...
await supervisor.stop(         # Signal all to stop, wait up to 25s
    timeout_seconds=25.0
)
```

**`start()` is idempotent.** Calling it twice logs a warning and returns
without spawning duplicate tasks.

**`stop()` has a two-phase shutdown:**

1. **Cooperative phase.** Sets `stop_event`. Each worker's `run()` loop
   observes the event and exits cleanly. This can take as long as the
   worker's current pass.
2. **Forced phase.** After `timeout_seconds`, any worker still running is
   cancelled. Cancellation raises `asyncio.CancelledError` in the worker's
   `run()` loop, which is caught and logged as a clean exit.

### 2.4 Health Reporting

```python
snapshot = supervisor.health()
# {
#   "inbox": {"running": True, "finished_cleanly": False, "crashed": False, "last_error": None},
#   "run":   {"running": True, "finished_cleanly": False, "crashed": False, "last_error": None},
#   ...
# }
```

**Field meaning:**

| Field | Meaning |
|---|---|
| `running` | Task exists and has not completed |
| `finished_cleanly` | Task completed normally (either via stop_event or cancellation) |
| `crashed` | Task raised an uncaught exception |
| `last_error` | Error message from the crash, or `None` |

The `/readyz` endpoint surfaces this snapshot to the frontend.

### 2.5 Crash Handling

When a worker raises an exception, the supervisor's `_run_worker` wrapper:

1. Catches the exception.
2. Sets `crashed = True` on the worker state.
3. Logs a full traceback.
4. **Does NOT restart the worker.**

The supervisor's task for that worker is now complete. On shutdown, the
supervisor sees the task is done and skips it.

**Why no auto-restart:** A deterministic crash would cause an infinite
restart loop. The log line and `/readyz` status are the operator's
signals to investigate. Auto-restart would flood logs and burn CPU.

---

## 3. Inbox Worker

**File:** `workers/inbox_worker.py`
**Class:** `InboxWorker`
**Purpose:** Turn `inbox_events` rows into Runs.

### 3.1 Loop Structure

```
recover_expired_leases (cheap UPDATE)
  ↓
claim_next pending event
  ↓
if no event: sleep, return False
  ↓
dispatch_inbound_event(event)  (creates 0+ runs)
  ↓
commit
  ↓
return True
```

### 3.2 Configuration

| Parameter | Default | Purpose |
|---|---|---|
| `worker_id` | required | Unique ID for lease ownership |
| `lease_duration_seconds` | 60 | How long a claimed event stays owned |
| `idle_sleep_seconds` | 1.0 | Sleep between empty passes |
| `retry_after_seconds` | 30 | Backoff on failed dispatch |

**Why 1 second idle sleep:** Events arrive at human pace (messages,
emails). A 1-second poll is responsive without burning CPU.

### 3.3 Responsibilities

- **Lease recovery.** Before claiming, expire any `processing` rows whose
  lease has expired. Without this, a crashed worker would leave events
  stuck forever.
- **Claim.** Atomically select the oldest `pending` event whose
  `available_at <= now`, and transition it to `processing` with a lease.
- **Dispatch.** Call `dispatch_inbound_event`, which:
  - Finds matching subscriptions.
  - Creates one run per subscription (idempotent by event_id).
  - Marks the event `done` or `failed`.
- **Commit.** The entire pass is one transaction.

### 3.4 Failure Modes

| Failure | Behavior |
|---|---|
| No events available | Returns `False`; loop sleeps |
| Claim succeeded but dispatch raised | `event_port.fail()` is called, `retry_after_seconds` backoff applied, event stays pending |
| Lease lost between claim and complete | `event_port.complete()` raises `ConcurrencyError`; event was already processed by another worker |
| DB write fails during dispatch | Pass rolls back; event stays claimed until lease expires |
| Worker process crashes | Lease expires after `lease_duration_seconds`; next pass recovers |

### 3.5 What It Does NOT Do

- **Does NOT directly create runs.** It calls the use case
  `dispatch_inbound_event`, which owns the run creation logic.
- **Does NOT know about automations.** The use case consults
  `AutomationRepository` to decide which automations to fire.
- **Does NOT deliver anything.** That's the outbox worker's job.

### 3.6 Related Tests

- `tests/integration/test_event_intake.py` — unit-level dispatch logic
- `tests/e2e/test_telegram_to_case_e2e.py` — end-to-end flow
- `tests/integration/test_workers_e2e.py::TestInboxWorkerE2E::test_empty_pass`
- `tests/integration/test_workers_e2e.py::TestInboxWorkerE2E::test_dispatch_creates_run` (planned)

---

## 4. Scheduler Worker

**File:** `workers/scheduler_worker.py`
**Class:** `SchedulerWorker`
**Purpose:** Turn due schedules into Runs.

### 4.1 Loop Structure

```
claim_due_schedules(now, max_count)
  ↓
if none: return IntakeResult(claimed=0)
  ↓
for each claimed schedule:
  ├── automation_repo.get(automation_id)
  ├── if paused: skip (complete_fire with None)
  └── dispatch by misfire_policy:
      ├── skip: fire one + advance past now
      ├── run_once: fire one + advance one slot
      └── catch_up: fire N + advance N slots
  ↓
return IntakeResult
```

### 4.2 Configuration

| Parameter | Default | Purpose |
|---|---|---|
| `worker_id` | required | Unique ID for lease ownership |
| `max_per_pass` | 10 | Max schedules claimed per pass |
| `idle_sleep_seconds` | 1.0 | Sleep between empty passes |

### 4.3 Misfire Policies

When a schedule's `next_fire_at` has passed but the worker didn't run in
time (e.g. service was down), the misfire policy determines what happens:

| Policy | Behavior |
|---|---|
| **skip** | Fire ONE run for the original slot, then advance to the next future slot (miss the intermediate ones) |
| **run_once** | Fire ONE catch-up run, then advance one slot from the original |
| **catch_up** | Fire N runs (up to `max_catch_up`), backfilling every missed slot |

The use case `dispatch_due_schedules` owns this decision. The adapter
(`SqliteScheduler`) is policy-agnostic.

### 4.4 Failure Modes

| Failure | Behavior |
|---|---|
| No schedules due | Returns `IntakeResult(claimed=0)`; loop sleeps |
| Automation paused/disabled | `complete_fire(None)` marks the schedule as completed; not an error |
| Cron expression is invalid | `compute_next_fire` raises; schedule is released back to pending; error logged |
| Run creation fails | Claim is released via `release_claim`; retry on next pass |
| Worker process crashes mid-fire | Claimed schedules stay `claimed`; DB admin must manually reset (`UPDATE schedules SET state='pending'`) |

**Note:** Schedule claim recovery is **not automatic** in the current
implementation. A crashed worker leaves rows in `claimed` state. This is
a known limitation. The `recovery_worker` does not fix schedule claims.

### 4.5 Related Tests

- `tests/integration/test_intake.py` — misfire policies
- `tests/integration/test_sqlite_scheduler.py` — scheduler adapter
- `tests/e2e/test_scheduler_e2e.py` — end-to-end schedule → run
- `tests/integration/test_workers_e2e.py::TestSchedulerWorkerE2E`

---

## 5. Run Worker

**File:** `workers/run_worker.py`
**Class:** `RunWorker`
**Purpose:** Execute workflows for leased runs.

### 5.1 Loop Structure

```
queue.lease_one(worker_id, now)
  ↓
if no lease: return False
  ↓
run_repo.get(leased.run_id)
  ↓
executor.execute(run_id, now_iso)  (workflow step-by-step)
  ↓
queue.complete(lease_id)   (on success)
   or queue.fail(lease_id)   (on error)
  ↓
return True
```

### 5.2 Configuration

| Parameter | Default | Purpose |
|---|---|---|
| `worker_id` | required | Unique ID for lease ownership |
| `workflow_loader` | required | `WorkflowLoader` implementation |
| `dispatcher` | `None` | `StepDispatcher` for AI/action steps (optional) |
| `lease_duration_seconds` | 60 | How long a leased run stays owned |
| `idle_sleep_seconds` | 0.5 | Sleep between empty passes |

### 5.3 The Executor

The worker delegates execution to `WorkflowExecutor`. Key behaviors:

1. **Load run** → skip if terminal (idempotent).
2. **Transition to RUNNING** → if pending.
3. **Load workflow** → via the injected `workflow_loader`.
4. **Execute steps in order** → skip already-succeeded steps (idempotent).
5. **Transition to SUCCEEDED** → on all steps success.
6. **Transition to FAILED** → on any step failure.
7. **Transition to WAITING_APPROVAL** → on approval signal.

The worker's contract is: **given a leased run, execute it to a terminal
or waiting state.** Whether it succeeds, fails, or pauses, the worker
does not care.

### 5.4 The Dispatcher (Optional)

The `dispatcher` parameter enables real step execution:

- **`None`** → every step is a no-op success (Phase 3 behavior). Useful
  for testing the queue + executor without a model.
- **`StepDispatcher`** → AI calls, action calls, condition evaluation,
  etc.

**Production today:** `dispatcher=None`. The wiring to a real
`StepDispatcher` requires a model gateway and context resolver, which are
not yet initialized at the automation service bootstrap. This is
documented in `main.py` with the reason: "the actual execution is
deferred."

**What this means:** Runs execute the workflow structure (create step runs,
transition statuses) but the steps themselves do nothing. The pipeline is
fully wired; the step handlers are not.

**When to enable the dispatcher:** Once the model gateway wiring lands in
`main.py`. It is a one-line change:

```python
dispatcher=StepDispatcher(model_gateway=..., context_resolver=..., ...)
```

### 5.5 Failure Modes

| Failure | Behavior |
|---|---|
| No leases available | Returns `False`; loop sleeps |
| `executor.execute()` raises | Logged; `queue.fail()` called; run row is inspected on next pass |
| `queue.complete()` fails (lease lost) | Logged; run is in terminal state but queue item is stuck `sending` until lease expiry |
| Worker crash mid-execution | Lease expires; run's `step_runs` show where it stopped; next worker resumes from that point |
| Workflow is missing | Executor fails the run with `workflow_not_found` |
| Workflow version mismatch | Executor fails the run with `workflow_version_missing` |

### 5.6 Idempotency Guarantees

The executor is idempotent at every level:

- **Run level:** Terminal runs return immediately without executing.
- **Step level:** Succeeded step runs are skipped on re-execution.
- **Queue level:** `lease_one` returns at most one item per worker per pass.

**Consequence:** A crashed worker's run is resumed cleanly. The number of
times the run was attempted does not affect the final outcome.

### 5.7 Related Tests

- `tests/integration/test_create_run.py` — run creation
- `tests/integration/test_run_repo.py` — repository
- `tests/integration/test_workers_e2e.py::TestRunWorkerE2E`

---

## 6. Outbox Worker

**File:** `workers/outbox_worker.py`
**Class:** `OutboxWorker`
**Purpose:** Deliver outbox items to external channels.

### 6.1 Loop Structure

```
recover_expired(now)  (requeue expired sending items)
  ↓
for _ in range(max_per_pass):
  ├── claim_next pending item (lease)
  ├── if none: break
  ├── channel = channel_resolver(item.channel_kind)
  ├── try: channel.send(...)
  │   ├── success: complete(sent)
  │   ├── uncertain: mark_uncertain
  │   ├── retryable: fail(retry_at)
  │   └── permanent: fail(retry_at=None) → DEAD
  └── (continue)
  ↓
commit (entire pass)
```

### 6.2 Configuration

| Parameter | Default | Purpose |
|---|---|---|
| `worker_id` | required | Unique ID for lease ownership |
| `channel_resolver` | required | `(kind: str) → ChannelPort` function |
| `lease_seconds` | 60 | How long a claimed item stays owned |
| `idle_sleep_seconds` | 1.0 | Sleep between empty passes |
| `max_per_pass` | 10 | Max items claimed per pass |

### 6.3 The Channel Resolver

The resolver maps a `channel_kind` string to a `ChannelPort` instance.
In `main.py`, it's a closure:

```python
def _resolve_channel(kind: str) -> ChannelPort:
    if kind == "telegram":
        return _telegram_channel
    if kind == "email":
        return _email_channel
    raise ValueError(f"unknown channel_kind: {kind}")
```

**Failure mode:** If the resolver raises (unknown channel), the item is
marked `DEAD` immediately (not retried). This is correct: an unknown
channel will never become valid.

### 6.4 The Outbox State Machine

```
PENDING ──claim──> SENDING ──complete──> SENT
                     │
                     ├──fail(retry_at)──> PENDING
                     │
                     ├──fail(None)──> DEAD
                     │
                     └──mark_uncertain──> UNCERTAIN
```

**`UNCERTAIN` is terminal.** Never retried. Requires manual
reconciliation via `POST /deliveries/{id}/reconcile`.

### 6.5 Retry Backoff

Retries use exponential backoff:

```
delay = min(2 ** (attempts + 1), 300) seconds
```

So: 2s, 4s, 8s, 16s, 32s, ..., capped at 300s (5 minutes).

### 6.6 Failure Modes

| Failure | Behavior |
|---|---|
| No pending items | Returns `False`; loop sleeps |
| Channel resolver raises | Item marked `DEAD` |
| `channel.send()` raises | Item marked `DEAD` (channel adapter should catch its own errors; a raise here is a bug) |
| `channel.send()` returns `status="uncertain"` | Item marked `UNCERTAIN` |
| `channel.send()` returns an error code | Item marked `DEAD` |
| `channel.send()` returns success but no `external_message_id` | Item marked `UNCERTAIN` (malformed result) |
| Worker crashes mid-send | Lease expires after `lease_seconds`; item returns to `pending`; retry on next pass |
| Complete fails (lease lost) | Logged; item stays `sending` until lease expiry; next pass recovers |

### 6.7 Transaction Semantics

The entire pass is **one transaction**. If any step fails partway:

- The whole pass rolls back.
- No claim is persisted.
- No complete is persisted.
- The item stays in its original state.
- The next pass will retry from scratch.

**Why one transaction per pass:** It matches the pattern of the other
workers (except `RunWorker`, which uses per-item transactions). For the
outbox worker, per-item transactions would let a single failing item
block the entire batch. One transaction per pass is the correct tradeoff
here because delivery failures are usually channel-level (affect all
items) rather than item-specific.

**Actually**, looking at the code more carefully: the outbox worker
does NOT commit per item. It processes items one by one, and each item's
`complete` / `fail` / `mark_uncertain` call is a **flush** on the
session. The commit happens once at the end of the pass. If the process
crashes mid-pass, the whole pass rolls back.

**This means:** An item that was successfully delivered to the channel
but not committed before the crash will be retried on the next pass.
Since the channel adapter is responsible for idempotency (via
`idempotency_key`), this is safe for channels that respect the key.
For channels that don't (like Telegram), the message could be delivered
twice.

**Accepted tradeoff:** Duplicate delivery is preferable to lost delivery.
The alternative (commit per item) would leave a partially-processed
batch that requires careful recovery logic.

### 6.8 Related Tests

- `tests/integration/test_outbox_repo.py` — repository
- `tests/integration/test_outbox_worker.py` — worker logic
- `tests/integration/test_delivery_reconcile.py` — manual reconciliation
- `tests/integration/test_workers_e2e.py::TestOutboxWorkerE2E`

---

## 7. Recovery Worker

**File:** `workers/recovery_worker.py`
**Class:** `RecoveryWorker`
**Purpose:** Periodic scan for orphaned PENDING runs and re-enqueue them.

### 7.1 Loop Structure

```
every interval (default 5 minutes):
  ├── find PENDING runs older than stale_after (default 5 min)
  ├── for each: queue.enqueue(run_id, ...)
  └── commit
```

### 7.2 Configuration

| Parameter | Default | Purpose |
|---|---|---|
| `worker_id` | required | Identity for logging |
| `interval_seconds` | 300 (5 min) | Time between passes |
| `stale_after_seconds` | 300 (5 min) | Age threshold for orphaned runs |

### 7.3 What It Recovers

The recovery worker fixes a specific failure mode:

**The race between `run_repo.add()` and `queue.enqueue()`.**

`application/runs/create.py` does:

```python
await run_repo.add(run)     # run is now in DB
await queue.enqueue(run.id) # run is now in queue
```

If the process crashes between these two writes, the run exists in the
DB but is not in the queue. It is **orphaned** — nobody will ever execute
it. The recovery worker finds these runs and re-enqueues them.

### 7.4 Failure Modes

| Failure | Behavior |
|---|---|
| No orphaned runs | Returns `[]`; loop sleeps for `interval_seconds` |
| Run already in queue | `queue.enqueue` raises `ConcurrencyError`; caught and ignored (idempotent) |
| Enqueue fails (DB error) | Logged; loop continues; retries next interval |
| Worker crashes mid-scan | No partial state (single transaction); retries next interval |

### 7.5 The Orphaned Run Window

A run is considered orphaned if:

- Its `status = 'pending'`
- Its `created_at < now - stale_after_seconds`

**Why 5 minutes:** A `create_run` call should complete in milliseconds.
A run pending for 5+ minutes is definitively orphaned (either crashed
between add and enqueue, or was created by an external process that
didn't enqueue it).

**Why not shorter:** If `create_run` is retried (e.g. after a transient
DB error), the same run could be created twice. A short threshold might
catch a run that's about to be enqueued by a retry. 5 minutes is
conservative but safe.

### 7.6 Related Tests

- `tests/integration/test_workers_e2e.py::TestRecoveryWorkerE2E`

---

## 8. Knowledge Worker

**File:** `workers/knowledge_worker.py`
**Class:** `KnowledgeWorker`
**Purpose:** Periodic reindex of project knowledge files into the FTS index.

### 8.1 Loop Structure

```
every interval (default 30 minutes):
  ├── project_ids = await project_provider()
  ├── for each project_id:
  │   ├── workspace = workspace_resolver(project_id)
  │   ├── sync_project_knowledge(...)
  │   └── commit (per project)
  └── (continue)
```

### 8.2 Configuration

| Parameter | Default | Purpose |
|---|---|---|
| `worker_id` | required | Identity for logging |
| `project_provider` | required | `async () → list[str]` |
| `workspace_resolver` | required | `(project_id) → Path` |
| `interval_seconds` | 1800 (30 min) | Time between passes |

### 8.3 The Injected Providers

The worker does not know how to enumerate projects. It receives two
callables from `main.py`:

```python
async def _list_all_projects() -> list[str]:
    """Return every project ID that has a workspace."""
    # Implementation in main.py queries the PELDRUN projects store.

def _resolve_workspace(project_id: str) -> Path:
    """Return the filesystem path for a project's workspace."""
    # Implementation in main.py reads from PELDRUN's project storage.
```

**Why injected:** The automation service has no dependency on the
PELDRUN project management system. The providers are wired at the
composition root.

### 8.4 What Sync Does

For each project:

1. Read every file under `<workspace>/.peldrun/knowledge/`.
2. Compute the file's SHA-256 hash.
3. Compare with the stored hash in `knowledge_docs.file_hash`.
4. If hash matches: skip (no reindex needed).
5. If hash differs or doc not found:
   - Normalize the text (`normalize_ar`).
   - Chunk it (`chunk_markdown`).
   - Delete old chunks + FTS rows for this doc.
   - Insert new chunks + FTS rows.
6. Delete docs whose files no longer exist on disk.

**All within one transaction per project.** A crash mid-sync rolls back
the entire project's reindex; the next pass retries.

### 8.5 Failure Modes

| Failure | Behavior |
|---|---|
| Project provider raises | `PassResult(projects_seen=0, errors=[...])`; loop sleeps |
| One project's sync raises | Logged; other projects continue; next pass retries |
| A single file fails to read | Logged in `SyncResult.errors`; other files proceed |
| A file is a PDF that requires `pypdf` (not installed) | Extractor returns `degraded=True`; empty text indexed |
| Workspace path is missing | Sync lists nothing (or empty); no error |

### 8.6 Related Tests

- `tests/integration/test_sync.py` — sync logic
- `tests/unit/test_ingest_extract.py` — extractors
- `tests/integration/test_workers_e2e.py` — worker lifecycle

---

## 9. Worker Startup Sequence

The automation service bootstraps workers in `main.py`. The sequence is
critical for correctness.

### 9.1 Startup Order

```
1. Database init + migrations
2. Connector runtime + channels + supervisor
3. Create 5 worker instances (inbox, scheduler, run, outbox, recovery)
4. Create 1 knowledge worker instance
5. Register all 6 with WorkerSupervisor
6. await supervisor.start()
7. Log "Automation platform initialized"
```

**Why this order:**

- **DB must be ready** before any worker starts. Migrations must be
  applied, or the workers will query missing tables.
- **Channels must be ready** before the outbox worker starts. The
  outbox worker uses `channel_resolver` to deliver items.
- **Workers must be created** before the supervisor starts. The
  supervisor spawns an asyncio task per worker; each task begins
  running its `run()` loop.
- **Supervisor.start() is the last step** — once it returns, the service
  is fully operational.

### 9.2 The Critical Fix

An early version of this sequence had the workers started before the
channels were ready. The outbox worker would immediately try to claim an
item (if one existed), then fail when the channel resolver raised. The
fix was to reorder: channels first, workers after.

**Lesson:** Startup order is not arbitrary. It must match the
initialization dependencies.

### 9.3 What If Startup Fails?

If any step in the startup sequence raises:

1. The exception is caught by `main.py`.
2. The automation service is marked as uninitialized
   (`app.state.automation_db = None`).
3. `/readyz` returns 503 with the failure reason.
4. The rest of PELDRUN starts normally (Chat, Agent, etc.).

**Failure isolation:** Automation's broken startup does not crash the
whole backend.

---

## 10. Worker Shutdown Sequence

The automation service shuts down workers in `main.py`'s lifespan
shutdown. The sequence is critical for graceful termination.

### 10.1 Shutdown Order

```
1. await supervisor.stop(timeout_seconds=25.0)
   ├── Signal stop_event to all workers
   ├── Wait up to 25s for cooperative shutdown
   └── Cancel any still-running workers
2. Stop connector runtime (kill child processes)
3. Dispose automation database engine
```

**Why this order:**

- **Supervisor first** — producers stop before consumers, so in-flight
  work is not interrupted.
- **Connector runtime second** — the outbox worker must finish before
  the connector processes are killed.
- **Database engine last** — all sessions must be closed before the
  engine is disposed.

### 10.2 The Timeout Budget

The supervisor's `stop(timeout_seconds=25.0)` gives workers 25 seconds to
finish their current pass. After that, they are cancelled.

**Why 25 seconds:**

- A `RunWorker` pass executes a full workflow. If the workflow has AI
  steps, a single pass could take 30+ seconds.
- 25 seconds is enough for most workflows to complete cleanly.
- Longer timeouts delay the overall shutdown.

**What happens if a worker is cancelled:**

- `asyncio.CancelledError` is raised inside the worker's `run()` loop.
- The `finally` block in the worker's `run_once` allows cleanup.
- Any in-flight transaction is rolled back.
- The work is retried on the next service startup.

### 10.3 Shutdown Logs

A clean shutdown produces this log sequence:

```
worker_supervisor.stopped
connector_runtime stopped
automation database engine disposed
Application shutdown complete.
```

A worker that hits the timeout produces:

```
worker_supervisor.stopped (with warnings about which workers were cancelled)
```

A crashed worker produces:

```
worker_supervisor.worker_crashed: <traceback>
```

---

## 11. Worker Health

The `/readyz` endpoint exposes the supervisor's health snapshot. See
`05-api-reference.md §7.2` for the response shape.

### 11.1 What "Running" Means

A worker is "running" when:

- Its asyncio task exists.
- The task has not yet completed.
- The task has not been cancelled.

A worker is NOT "running" when:

- Its task completed normally (clean stop).
- Its task completed with an exception (crash).
- Its task was cancelled.

### 11.2 What "Crashed" Means

A worker is "crashed" when its `run()` method raised an uncaught exception.

**The supervisor does NOT restart crashed workers.** This is deliberate.

### 11.3 What "Finished Cleanly" Means

A worker is "finished_cleanly" when its `run()` method completed normally
(the `stop_event` was set and the loop exited).

### 11.4 Health State Transitions

```
[not started] ──start──> [running]
                            │
                            ├──stop_event set──> [finished_cleanly]
                            │
                            ├──cancel──> [finished_cleanly]
                            │
                            └──exception──> [crashed]
```

### 11.5 Alerting Suggestions

For production:

| State | Alert Severity |
|---|---|
| `crashed: true` | **Page on-call.** A crashed worker means its domain is silently failing. |
| `running: false` and `finished_cleanly: false` and `crashed: false` | **Warning.** The worker was never started or is between states. |
| All workers `running: true` | **Healthy.** |

---

## 12. Failure Modes Reference

Comprehensive table of every failure mode across all workers, and the
expected behavior.

### 12.1 Transient Failures (Auto-Recover)

| Failure | Worker | Recovery |
|---|---|---|
| DB write timeout | Any | Retry on next pass |
| Network timeout (channel) | Outbox | Lease expiry → retry |
| Channel returns "uncertain" | Outbox | Marked UNCERTAIN; manual reconciliation |
| Lease expires mid-pass | Inbox/Scheduler/Run | Recovered by `recover_expired_leases` |
| Event row missing after claim | Inbox | `complete` raises; logged; pass rolls back |
| Workflow load fails | Run | Run marked FAILED with `workflow_not_found` |
| Cron expression invalid | Scheduler | Error logged; schedule returned to pending; operator must fix |
| Project sync fails | Knowledge | Logged; next pass retries |

### 12.2 Permanent Failures (Manual Intervention)

| Failure | Worker | Manual Action |
|---|---|---|
| Worker crashes deterministically | Any | Operator investigates log; fixes bug; restarts service |
| Channel resolver fails for a kind | Outbox | Item marked DEAD; operator fixes resolver config |
| Master key missing | Outbox (secret retrieval) | Operator sets `AUTOMATION_MASTER_KEY`; restarts service |
| Bundled package deleted | Outbox | Operator re-installs package; restarts service |
| Workflow version missing (DB corruption) | Run | DB admin must repair; or recreate automation |
| Connection row missing | Outbox | DB admin must repair; or mark item DEAD |
| Outbox item UNCERTAIN | Outbox | Operator reconciles via `POST /deliveries/{id}/reconcile` |

### 12.3 Silent Failures (Dangerous)

These are failures that do NOT trigger an obvious error but that cause
incorrect behavior:

| Failure | Detection | Prevention |
|---|---|---|
| Automation paused but event trigger fires | Scheduler worker logs "skip_disabled_automation" | Monitor this log line |
| Notification sent but not committed | Logs show "delivery.complete" without matching "delivery.attempt" | Audit `delivery_attempts` table |
| Worker processing but not committing | Logs show "run.started" without "run.completed" | Monitor run duration; add alerting |
| Knowledge index stale | Sync logs show no recent `last_synced_at` | Add `last_synced_at` to health endpoint (planned) |

**For every silent failure mode, the long-term fix is observability.**
The current implementation logs enough to trace these, but no
alerting system exists. When one is added, each failure mode above
should map to a specific alert.

---

## 13. Adding a New Worker

The process for adding a worker is intentionally simple: implement two
methods, register with the supervisor, wire in `main.py`, and test.

### 13.1 Step 1: Implement the Worker

Create `workers/<name>_worker.py` with this skeleton:

```python
from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from omweb.automation.shared.clock import SystemClock, to_iso
from omweb.automation.shared.db.session import DatabaseConfig


logger = logging.getLogger("omweb.automation.<name>_worker")


class <Name>Worker:
    """One-line description of what this worker does."""

    def __init__(
        self,
        *,
        db_config: DatabaseConfig,
        worker_id: str,
        idle_sleep_seconds: float = 1.0,
    ) -> None:
        if not worker_id or not worker_id.strip():
            raise ValueError("worker_id must be non-empty.")
        self._db_config = db_config
        self._worker_id = worker_id
        self._idle_sleep_seconds = idle_sleep_seconds
        self._clock = SystemClock()

    async def run_once(self, *, now_iso: str | None = None) -> bool:
        if now_iso is None:
            now_iso = to_iso(self._clock.now())

        async with self._db_config.session_factory() as sess:
            try:
                # Do work here.
                did_work = False  # or True if something was processed
                await sess.commit()
            except Exception:
                logger.exception("<name>_worker.pass_failed")
                return False

        return did_work

    async def run(self, stop_event: asyncio.Event) -> None:
        logger.info(
            "<name>_worker.started",
            extra={"worker_id": self._worker_id},
        )
        while not stop_event.is_set():
            try:
                did_work = await self.run_once()
            except Exception:
                logger.exception(
                    "<name>_worker.loop_error",
                    extra={"worker_id": self._worker_id},
                )
                did_work = False

            if not did_work:
                with suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self._idle_sleep_seconds,
                    )
        logger.info(
            "<name>_worker.stopped",
            extra={"worker_id": self._worker_id},
        )


__all__ = ["<Name>Worker"]
```

### 13.2 Step 2: Register with Supervisor

In `main.py`, in the automation bootstrap block:

```python
from omweb.automation.workers.<name>_worker import <Name>Worker

_<name>_worker = <Name>Worker(
    db_config=_automation_db,
    worker_id="<name>-worker-main",
)
```

Then add to the supervisor's worker dict:

```python
_worker_supervisor = WorkerSupervisor({
    "inbox": _inbox_worker.run,
    "scheduler": _scheduler_worker.run,
    "recovery": _recovery_worker.run,
    "run": _run_worker.run,
    "<name>": _<name>_worker.run,  # ← new
    "outbox": _outbox_worker.run,
})
```

**Ordering matters.** Put the new worker BEFORE outbox if it produces
work. Put it AFTER outbox if it consumes work.

### 13.3 Step 3: Test

Add tests to `tests/integration/test_workers_e2e.py`:

```python
class Test<Name>WorkerE2E:
    async def test_empty_pass(self, db_config):
        worker = <Name>Worker(db_config=db_config, worker_id="test")
        result = await worker.run_once(now_iso="2026-01-01T00:00:00Z")
        assert result is False  # or specific no-op result

    async def test_does_work(self, db_config):
        # Seed the DB with an item
        # Call run_once
        # Assert the expected side effect
        ...
```

### 13.4 Step 4: Document

Add a section to this document (`06-workers.md`) describing:
- Purpose
- Configuration
- Loop structure
- Failure modes
- Related tests

### 13.5 Checklist

Before merging a new worker:

- [ ] `run_once` returns a meaningful result
- [ ] `run` handles `stop_event` correctly
- [ ] Every `await` inside `run_once` is wrapped or catchable
- [ ] Session is opened and closed within `run_once` (not `run`)
- [ ] Logs use the worker's namespace (`<name>_worker.*`)
- [ ] Tests cover empty pass + one item + crash recovery
- [ ] `main.py` wiring is correct
- [ ] Documentation is updated
- [ ] Full test suite passes (`725+ passed`)

---

## 14. Testing Workers

### 14.1 The Testing Strategy

Workers are tested at three levels:

| Level | Test file | What it covers |
|---|---|---|
| **Unit** | `tests/integration/test_<name>.py` | The specific logic of the worker |
| **E2E** | `tests/integration/test_workers_e2e.py` | The worker's `run_once` against a real DB |
| **E2E (cross-worker)** | `tests/e2e/test_*.py` | Multiple workers cooperating |

### 14.2 The E2E Test Pattern

The `test_workers_e2e.py` file covers every worker with at least an
"empty pass" test:

```python
class Test<Worker>E2E:
    async def test_empty_pass(self, db_config):
        """Catches clock arithmetic and session bugs."""
        worker = <Worker>(db_config=db_config, worker_id="test")
        result = await worker.run_once(now_iso="2026-01-01T00:00:00Z")
        # Assert specific to worker
```

**Why "empty pass" catches bugs:** The bug we shipped in Phase 6 was
`self._clock.now_iso()` (which doesn't exist) instead of
`to_iso(self._clock.now())`. This was called in the FIRST line of
`run_once`, before any DB access. An empty-pass test would have caught it
immediately.

### 14.3 Testing a Worker with Work

For workers that produce a side effect, seed the DB with the minimum
input and assert the effect:

```python
async def test_scheduler_fires_due_schedule(self, db_config):
    # 1. Seed automation
    automation_id = await _seed_automation(db_config)
    # 2. Seed a past-due schedule
    await _seed_pending_schedule(
        db_config,
        schedule_id="sched-1",
        automation_id=automation_id,
        next_fire_at="2025-12-31T23:59:00Z",  # past
    )
    # 3. Run once
    worker = SchedulerWorker(db_config=db_config, worker_id="test")
    result = await worker.run_once(now_iso="2026-01-01T00:00:00Z")
    # 4. Assert the effect
    assert result.claimed == 1
    assert result.fired == 1
    # 5. Assert the DB state
    async with db_config.session_factory() as sess:
        run_count = (await sess.execute(text("SELECT COUNT(*) FROM runs"))).scalar_one()
    assert run_count == 1
```

### 14.4 Testing Crash Recovery

The pattern for testing crash recovery:

1. Seed a run in a non-terminal state with a known step success.
2. Simulate "crash" by not committing the next write.
3. Call `run_once` again.
4. Assert the run resumed from the correct step.

See `tests/integration/test_resume_after_approval.py` for an example.

### 14.5 The `now_iso` Parameter

Every worker's `run_once` accepts an optional `now_iso` parameter. Tests
**must** supply it to be deterministic:

```python
result = await worker.run_once(now_iso="2026-01-01T00:00:00Z")
```

Without it, the worker uses the real clock, and tests are flaky
(depending on the day of the week, the cron next-fire time changes,
etc.).

### 14.6 Common Test Fixtures

The `tests/conftest.py` provides:

- `db_config`: an isolated temp DB with all migrations applied
- `client`: an httpx AsyncClient wired to the full app

See `tests/conftest.py` for their definitions and setup.

### 14.7 The `_now` Convention

Tests use a fixed timestamp constant:

```python
_NOW = "2025-06-15T12:00:00Z"
```

This is arbitrary but consistent. Do not use `datetime.now()` in tests.

### 14.8 Running Worker Tests

```powershell
# Just one worker's tests
python -m pytest tests/integration/test_workers_e2e.py::TestSchedulerWorkerE2E -v

# All workers
python -m pytest tests/integration/test_workers_e2e.py -v

# Full worker + integration suite
python -m pytest tests/integration -q

# Full suite
python -m pytest tests -q
```

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Engineers debugging, extending, or operating the automation
  service
- **Enforcement**: Any new worker must include a section here before
  merge.
- **Review cadence**: Update when:
  - A new worker is added
  - A worker's configuration changes
  - A failure mode is discovered
  - The startup/shutdown sequence changes
