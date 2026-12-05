# backend/omweb/automation/docs/Phase-13.md

# Phase 11 / 12 Close-out and Phase 13 Kickoff

**Scope of this document**: what was verified to call Phase 11 and
Phase 12 *complete*, what was added to close the remaining gaps, and
what Phase 13 (Customer Support Application) now contains.

**Date**: 2026-12-03
**Working directory**: `backend/omweb/automation` (nothing outside
this folder was modified).

---

## 1. Phase 11 verification — Inbox / Event Runtime

Plan v2.0 section 11.2 + the Phase 11 checklist require:
inbound event contract, event normalization, transactional inbox,
deduplication, event subscriptions, event dispatch, lease, retry,
dead letter, **event replay**, and **correlation ids**.

| Requirement | Status before | Status now | Where |
|---|---|---|---|
| Inbound event contract | done | done | `ports/event_intake.py::InboxEvent` |
| Event normalization | done | done | `adapters/channels/*` -> `InboundMessage` |
| Transactional inbox | done | done | `inbox_events` + `SqlEventRepository.add_event` |
| Deduplication | done | done | `UNIQUE(connection_id, external_event_id)` |
| Event subscriptions | done | done | `event_subscriptions` + `find_subscriptions` |
| Event dispatch | done | done | `application/triggers/event_intake.py::dispatch_inbound_event` |
| Lease / heartbeat | done | done | `claim_next`, `recover_expired_leases` |
| Retry | done | done | `fail(retry_after_seconds=...)` |
| Dead letter | done | done | `status = "dead"` after `max_attempts` |
| **Event replay** | **missing** | **done** | `application/triggers/replay.py`, `api/v1/events.py` |
| **Correlation ids** | **missing** | **done** | `shared/correlation.py`, `shared/logging.py::bind_run_context` |
| Operator read API | missing | done | `api/v1/events.py` (list / get) |

### 1.1 Replay semantics (why two modes)

`replay_event(mode="requeue")` returns the event to `pending`. The
inbox worker dispatches it again, and because run creation is keyed
on `run_key(automation_id, event.id)`, the existing run is returned
instead of a duplicate being created. This is the safe default and
the one an operator uses after fixing the cause of a failure.

`replay_event(mode="rerun")` leaves the event untouched and creates
a NEW run per matching subscription, keyed on
`run_key(automation_id, f"{event.id}#replay:{replay_key}")`. The
caller must supply `replay_key`, so replaying the same operator
action twice cannot double-spend model tokens or send duplicate
outbound messages.

Both modes report `correlation_id = "evt:<event_id>"`, which is the
anchor shared by every run fanned out from that event.

---

## 2. Phase 12 verification — Outbox & Delivery

| Requirement | Status before | Status now | Where |
|---|---|---|---|
| Transactional outbox | done | done | `application/delivery/enqueue.py` |
| Delivery attempts | done | done | `delivery_attempts` (append-only) |
| Idempotency | done | done | `UNIQUE(outbox.idempotency_key)` |
| Retry / backoff | done | done | `workers/outbox_worker.py` |
| Uncertain state | done | done | `mark_uncertain` (terminal, never auto-retried) |
| Dead letter | done | done | `status = "dead"` |
| Lease recovery | done | done | `recover_expired` |
| **Reconciliation** | **missing** | **done** | `application/delivery/reconcile.py`, `api/v1/deliveries.py` |
| Delivery receipt storage | partial | partial | `external_message_id`, `sent_at` (fills on `complete`) |

### 2.1 Why reconciliation is manual

Plan section 35 is explicit that exactly-once is impossible for
external sends: the channel may accept a message and lose the
response. Automatically retrying an `uncertain` row risks a
duplicate message to a customer; automatically marking it `sent`
risks a customer who never got an answer while the case shows as
handled. Reconciliation therefore exposes three operator verdicts
(`sent` with a receipt id, `retry` with a fresh attempt budget,
`dead` with a reason) and writes every verdict into
`outbox.last_error_json` under `reconcile_*` keys, preserving the
worker's original error under `previous_error`.

---

## 3. Phase 13 — Customer Support Application

### 3.1 What already existed (built during 11.3)

- `contacts`, `contact_identities`, `cases`, `case_messages` schema
  and `SqlSupportRepository`.
- `domain/support/{case,contact,message,lifecycle}.py` including the
  central case state machine.
- `application/support/{resolve_contact,match_case,process_message,escalation}.py`.
- `application/tasks/{create_task,update_status}.py` plus the
  `ProjectTaskPort` adapter.

### 3.2 What this phase adds

| Item | File |
|---|---|
| Draft recording (AI or manual) | `application/support/draft.py` |
| Reply send path (promote draft / inline, enqueue delivery) | `application/support/reply.py` |
| Case + contact listing queries | `adapters/persistence/repositories/support_repo.py` (`list_cases`, `list_contacts`) |
| Case API (list/detail/messages/timeline/drafts/reply/escalate/status/tasks) | `api/v1/cases.py` |
| Contact API (list/detail) | `api/v1/contacts.py` |
| Outbound message factory for non-draft replies | `domain/support/message.py::new_outbound_message` |
| Tasks adapter factory (lazy TaskManager binding) | `adapters/project/tasks_adapter.py::build_tasks_adapter` |

### 3.3 Schema change: case-scoped outbox rows

A manual operator reply has no run behind it, but plan section 38
requires every external side effect to go through the outbox.
Migration `h4c5d6e7f8a9` therefore makes `outbox.run_id` nullable
and adds `outbox.case_id` (nullable, FK to `cases.id`, CASCADE).

Exactly one of `run_id` / `case_id` must be set; the invariant is
enforced in `enqueue_delivery`, not by a CHECK constraint, so a
future third origin does not need another migration.

`case_messages.external_message_id` is set to the **outbox item id**
when a reply is queued, with `delivery_status = "queued"`. That id
is the join key between the case timeline and the delivery row. It
is replaced by the channel's message id when a receipt reconciler
lands (Phase 14). This is documented in `application/support/reply.py`
because it otherwise looks like a bug.

### 3.4 The reply pipeline

```text
POST /cases/{id}/drafts            -> CaseMessage(DRAFT) + case -> WAITING_APPROVAL
POST /cases/{id}/reply             -> CaseMessage(OUTBOUND) + outbox(pending)
outbox worker                      -> channel.send()
GET  /deliveries                   -> uncertain rows waiting for a verdict
POST /deliveries/{id}/reconcile    -> sent | retry | dead
```

Nothing in the API calls a channel adapter directly.

### 3.5 Still open for Phase 13 completion

| Item | Reason |
|---|---|
| AI classification / draft generation as workflow steps | Requires the AI step contract to read from the case; today drafts are created through the API. Next slice. |
| Contact merge workflow | Plan section 30 requires a trusted decision path; not implemented, API is read-only. |
| Delivery receipt reconciler (outbox -> case message) | Needs a channel-side lookup per connector (Phase 14). |
| Support desk UI | Frontend phase (plan section 53). |
| Attachment scanning | Plan section 41 item 7; ingestion exists, scanning does not. |

---

## 4. Tests added

| File | Covers |
|---|---|
| `tests/integration/test_events_endpoints.py` | list / get / replay requeue / replay rerun / idempotency of rerun |
| `tests/integration/test_delivery_reconcile.py` | `find_uncertain`, all three verdicts, audit payload, HTTP mapping |
| `tests/integration/test_support_api.py` | draft creation, reply promotion, inline reply, reply-key idempotency, channel resolution failures, cases + contacts HTTP |

The local environment used for this work does not have the project's
runtime dependencies installed (`fastapi`, `sqlalchemy` are absent),
so the suite could not be executed here. Every touched module and
test was syntax-checked with `py_compile`; behavioural verification
requires running `python -m pytest omweb/automation/tests/` inside
the project virtualenv.

---

## 5. Files touched

### New

```text
shared/correlation.py
application/triggers/replay.py
application/delivery/reconcile.py
application/support/draft.py
application/support/reply.py
api/v1/events.py
api/v1/deliveries.py
api/v1/cases.py
api/v1/contacts.py
migrations/versions/20261203_0600_h4c5d6e7f8a9_add_case_scope_to_outbox.py
tests/integration/test_events_endpoints.py
tests/integration/test_delivery_reconcile.py
tests/integration/test_support_api.py
docs/Phase-13.md
```

### Modified

```text
ports/event_intake.py                     (list_events, requeue)
adapters/persistence/repositories/event_repo.py
ports/delivery.py                         (find_uncertain, resolve_uncertain)
adapters/persistence/repositories/outbox_repo.py
adapters/persistence/models/delivery.py   (nullable run_id, case_id)
application/delivery/enqueue.py           (run_id XOR case_id)
domain/support/message.py                 (new_outbound_message)
adapters/persistence/repositories/support_repo.py (list_cases, list_contacts)
adapters/project/tasks_adapter.py         (build_tasks_adapter)
api/v1/router.py                          (register /deliveries)
shared/logging.py                         (correlation_id context field)
```
