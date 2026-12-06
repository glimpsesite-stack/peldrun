 docs/automation/08-support-application.md

# PELDRUN Automation — Support Application

**Version:** 2.0 (as-built)
**Last Updated:** 2026-12-06
**Prerequisites:** Read `01-overview.md`, `02-architecture.md`, `03-domain-model.md`, `04-database-schema.md`, `05-api-reference.md`, `06-workers.md`, `07-connectors.md`.

---

## Table of Contents

1. [What the Support Application Is](#1-what-the-support-application-is)
2. [Why Support Is an Application, Not the Core](#2-why-support-is-an-application-not-the-core)
3. [The Complete Inbound Message Pipeline](#3-the-complete-inbound-message-pipeline)
4. [Contact Resolution](#4-contact-resolution)
5. [Case Matching](#5-case-matching)
6. [Message Ingestion](#6-message-ingestion)
7. [Draft Generation](#7-draft-generation)
8. [Reply and Delivery](#8-reply-and-delivery)
9. [Escalation](#9-escalation)
10. [Case Status Transitions](#10-case-status-transitions)
11. [Task Integration](#11-task-integration)
12. [Human-in-the-Loop Policies](#12-human-in-the-loop-policies)
13. [Case Lifecycle in Detail](#13-case-lifecycle-in-detail)
14. [Contact Identity Management](#14-contact-identity-management)
15. [Context Retrieval for Replies](#15-context-retrieval-for-replies)
16. [Provenance and Citation Tracking](#16-provenance-and-citation-tracking)
17. [Common Support Scenarios](#17-common-support-scenarios)
18. [Failure Modes and Recovery](#18-failure-modes-and-recovery)
19. [Extending the Support Application](#19-extending-the-support-application)

---

## 1. What the Support Application Is

The **Support Application** is a case-management system built **on top of**
the automation core. It handles one specific business scenario: an
operator (or an automation) managing inbound customer messages across
channels (Telegram, email, WhatsApp), and producing responses that are
context-grounded, policy-compliant, and audit-trailed.

### 1.1 The Entities

Four domain entities and three supporting concepts:

| Entity | Purpose |
|---|---|
| **Contact** | One person/entity, with multiple channel identities |
| **ContactIdentity** | A specific channel identifier (telegram ID, email address) |
| **Case** | One ongoing customer interaction (a thread) |
| **CaseMessage** | One message in a case's timeline (inbound, outbound, draft, etc.) |

Plus:

- **Connection** — the channel (from the connector platform) that
  delivered the message.
- **Task** — a project task linked to a case (via the Tasks subsystem).
- **Run** — the automation run that produced a message or decision.

### 1.2 What It Does

The Support Application handles:

- **Ingesting** inbound messages from channels (via events).
- **Resolving** the sender to a Contact (creating one if new).
- **Matching** the message to an open Case (creating one if new).
- **Recording** the message on the case timeline.
- **Drafting** responses using AI + retrieved context.
- **Gating** drafts through human approval (per policy).
- **Delivering** approved replies via the outbox.
- **Escalating** complex cases to a human operator.
- **Tracking** the full case lifecycle (open → resolved → closed).

### 1.3 What It Does NOT Do

- **Does not manage chat sessions.** A support case is not a chat.
- **Does not run the automation workflow.** It is *called by* workflows
  via AI Task steps and Action steps.
- **Does not manage connections.** Connections are created and managed
  via the connector platform, not the support API.
- **Does not implement routing rules.** Any routing is done by the
  automation's workflow, not by the support application itself.

---

## 2. Why Support Is an Application, Not the Core

The plan (v2.0 §27) makes this distinction explicit:

> "Support ليس هو Automation Core"

The support application is a **business domain** that uses the automation
core's primitives. If the support application did not exist, the
automation core would still be fully functional — you could create
automations, run them, and deliver results. You just wouldn't have cases,
contacts, or a support-specific data model.

### 2.1 Why This Separation Matters

**1. Automations don't need cases.**

An automation that fetches AI news daily does not have a case. It has a
schedule, a workflow, and a run. Forcing it to have a case would violate
YAGNI and add pointless complexity.

**2. Support has domain-specific concepts.**

Contact identity verification, consent state, escalation policies, SLA
tracking — these are support-specific. Putting them in the automation
core would force every automation to carry them.

**3. The core is generic.**

The core's job is: "execute a workflow on a trigger, with policy and
auditing." Any workflow that manipulates cases is a *user* of that core,
not part of it.

### 2.2 The Dependency Direction

```
┌────────────────────────────────────────┐
│   Support Application                  │
│                                        │
│   process_message, match_case,         │
│   draft, reply, escalation, tasks      │
│                                        │
└────────────────┬───────────────────────┘
                 │ uses
                 ▼
┌────────────────────────────────────────┐
│   Automation Core                      │
│                                        │
│   workflows, runs, triggers,           │
│   policies, connectors, outbox         │
│                                        │
└────────────────────────────────────────┘
```

The arrow is one-way. The core knows nothing about cases, contacts, or
support. The support application is built **on top**.

**Consequence:** To delete the support application, you would:

1. Remove `domain/support/` and `application/support/`.
2. Remove `api/v1/cases.py` and `api/v1/contacts.py`.
3. Drop the `contacts`, `contact_identities`, `cases`, `case_messages`
   tables.
4. Nothing else changes.

The core would continue working.

---

## 3. The Complete Inbound Message Pipeline

This is the critical path. When a customer sends a Telegram message, this
is what happens end-to-end.

### 3.1 The Pipeline Diagram

```
┌─────────────────────────────────────────────────────────────────────┐
│  EXTERNAL EVENT                                                     │
│  Customer sends "Where is my order?" via Telegram                   │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  CONNECTOR PROCESS (separate OS process)                            │
│                                                                     │
│  telegram/connector.py: _poll_loop                                  │
│    - Long-polls Telegram API                                        │
│    - Receives update with message_id=42                             │
│    - Emits JSON-RPC event notification                              │
└─────────────────────────────┬───────────────────────────────────────┘
                              │ JSON-RPC over STDIO
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  AUTOMATION SERVICE (FastAPI process)                               │
│                                                                     │
│  adapters/channels/telegram.py: fetch_inbound                       │
│    - Converts RPC payload to InboundMessage DTO                     │
│    - Returns to caller (run_worker or inbox_worker)                 │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  INBOX WORKER (background task)                                     │
│                                                                     │
│  inbox_worker.run_once                                              │
│    1. claim_next from inbox_events                                  │
│    2. dispatch_inbound_event(event)                                 │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  EVENT DISPATCH                                                     │
│                                                                     │
│  application/triggers/event_intake.py: dispatch_inbound_event       │
│    1. find_subscriptions(event_type, connection_id)                 │
│    2. for each subscription:                                        │
│       - get automation                                              │
│       - skip if paused/disabled                                     │
│       - create_run(idempotency_key=event:auto_id:event_id)          │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  RUN WORKER (background task)                                       │
│                                                                     │
│  run_worker.run_once                                                │
│    1. lease_one from run_queue                                      │
│    2. WorkflowExecutor.execute(run_id)                              │
│    3. Execute workflow steps in order                               │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 1: TRIGGER                                           │
│                                                                     │
│  Step type: trigger                                                 │
│  - Validates the run input_payload                                  │
│  - Passes event payload to next step                                │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 2: ACTION (process_message)                          │
│                                                                     │
│  application/support/process_message.py: process_inbound_message    │
│    1. resolve_or_create_contact(kind, value)                        │
│    2. match_or_create_case(contact_id, thread_key)                  │
│    3. new_inbound_message(...)                                      │
│    4. repo.add_message(message)                                     │
│    5. repo.add_case(case)  (if new)                                 │
│    6. repo.add_contact(contact)  (if new)                           │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 3: AI TASK (classify)                                │
│                                                                     │
│  - Calls model with: {message_content, case_history}                │
│  - Returns: {category: "order_status", urgency: "medium"}           │
│  - Uses structured output schema                                    │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 4: ACTION (retrieve_context)                         │
│                                                                     │
│  application/context/resolver.py: resolve_context                   │
│    - Queries project memory (if enabled)                            │
│    - Queries knowledge index (if enabled)                           │
│    - Reads project instructions (if enabled)                        │
│    - Assembles provenance references                                │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 5: AI TASK (draft)                                   │
│                                                                     │
│  - Calls model with:                                                │
│    {message_content, case_history, retrieved_context}               │
│  - Returns: {draft_text, citations}                                 │
│  - Stores related_run_id + context_references                       │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 6: ACTION (create_draft)                             │
│                                                                     │
│  application/support/draft.py: create_draft_reply                   │
│    1. new_draft_message(...)                                        │
│    2. repo.add_message(draft)                                       │
│    3. Transition case to waiting_approval                           │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 7: APPROVAL (policy_gate)                            │
│                                                                     │
│  domain/policy/engine.py: evaluate                                  │
│    1. Check ActionKind.REPLY_TO_CASE permission                     │
│    2. Check policy rules (default: require_approval)                │
│    3. If requires approval: pause run, create approval record       │
│    4. If allowed: continue to send step                             │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
              ┌───────────────┴───────────────┐
              │                               │
              ▼                               ▼
    ┌──────────────────┐          ┌──────────────────┐
    │ AUTO-APPROVED    │          │ REQUIRES APPROVAL│
    │                  │          │                  │
    │ Continue to      │          │ Run pauses;      │
    │ send step        │          │ operator reviews │
    └────────┬─────────┘          └────────┬─────────┘
             │                             │
             │                             │ operator approves
             │                             ▼
             │                    ┌──────────────────┐
             │                    │ Run re-enqueued  │
             │                    └────────┬─────────┘
             │                             │
             ▼                             ▼
┌─────────────────────────────────────────────────────────────────────┐
│  WORKFLOW STEP 8: ACTION (send_reply)                               │
│                                                                     │
│  application/support/reply.py: send_case_reply                      │
│    1. Validate case.status != closed                                │
│    2. Validate draft or content_text supplied (one, not both)       │
│    3. resolve_recipient(contact, channel)                           │
│    4. build_payload(channel, recipient, body)                       │
│    5. enqueue_delivery(idempotency_key=case_reply:case:key)         │
│    6. promote_draft_to_outbound(draft, outbox_id)                   │
│    7. Transition case to waiting_customer                           │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  OUTBOX WORKER (background task)                                    │
│                                                                     │
│  outbox_worker.run_once                                             │
│    1. claim_next pending outbox item                                │
│    2. channel = channel_resolver(item.channel_kind)                 │
│    3. channel.send(item.payload)                                    │
│    4. On success: complete(sent)                                    │
│    5. On uncertain: mark_uncertain                                  │
│    6. On failure: fail(retry_at)                                    │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  CONNECTOR PROCESS (separate OS process)                            │
│                                                                     │
│  telegram/connector.py: send                                        │
│    - Calls Telegram API sendMessage                                 │
│    - Returns external_message_id=tg-msg-43                          │
└─────────────────────────────┬───────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│  CUSTOMER RECEIVES RESPONSE                                         │
│  "Your order ships today. Tracking: TRACK-123"                     │
└─────────────────────────────────────────────────────────────────────┘
```

### 3.2 The Contract Between Support and Core

The support application's use cases are called **from workflow steps**. The
core's job is to execute the workflow; the support application's job is to
do the domain-specific work within a step.

**The support application never:**
- Creates runs.
- Manages the queue.
- Handles the policy decision (that's the broker's job).
- Delivers messages (that's the outbox's job).

**The core never:**
- Knows about contacts, cases, or messages.
- Makes support-specific decisions.
- Reads or writes `cases`, `case_messages`, etc. directly.

**The contract is:** the workflow step calls a support use case; the use
case returns a result; the core persists the step and moves on.

### 3.3 Triggering the Pipeline

The pipeline above assumes:
- An automation exists with an **event trigger** for
  `telegram.message.received`.
- The automation's **workflow** includes the steps shown.
- The **connection** is started and receiving events.

If the trigger is missing, the pipeline never starts. If the workflow
doesn't include the support use cases, only parts of the pipeline run.
The support application is **composable** — the workflow decides what
happens.

**The intended default workflow:**

```
trigger → process_message → classify → retrieve → draft → create_draft → approval → send
```

But this is not enforced by the support application. It's a convention
implemented as a workflow template.

---

## 4. Contact Resolution

**File:** `application/support/resolve_contact.py`
**Function:** `resolve_or_create_contact(...)`
**Purpose:** Map an inbound sender to a Contact entity.

### 4.1 The Algorithm

Given `(kind, value)` (e.g. `("telegram", "123456789")`):

1. **Search** by identity in the support repo. If found, return the
   contact.
2. **Otherwise**, create a new Contact:
   - `id`: new UUIDv7
   - `project_id`: from the automation's scope
   - `display_name`: from the channel's sender name (if available)
   - `identities`: one entry with `(kind, value)`
3. **Persist** the new contact + identity.
4. **Return** the Contact.

### 4.2 Why Not Merge

A new identity is **always** a new contact. Even if the display name
matches an existing contact, no automatic merge happens.

**Rationale:** Merging contacts is a destructive operation. If the
platform merges based on display name:

- Two different customers named "Ahmed" would be merged.
- A customer's identity would be attributed to the wrong case.
- Historical messages would suddenly belong to a different person.

**The rule:** identity merge is an operator action, never automatic.

### 4.3 The Identity Uniqueness Contract

`(kind, value)` is globally unique across **active** identities.

**Partial unique index:**

```sql
CREATE UNIQUE INDEX uq_contact_identities_kind_value_active
ON contact_identities(kind, value)
WHERE disabled = 0;
```

**Consequence:** If a contact is deleted (or its identity is disabled),
the same Telegram ID can be re-onboarded as a new contact.

### 4.4 What the Function Returns

```python
@dataclass(frozen=True, slots=True)
class ContactResolutionResult:
    contact: Contact
    is_new: bool
```

**`is_new=True`** when the contact was created by this call. **`False`**
when it was found.

### 4.5 Failure Modes

| Failure | Behavior |
|---|---|
| `kind` empty | `ValidationError` |
| `value` empty | `ValidationError` |
| DB error | Propagates; caller decides retry |
| Race: two callers create the same identity | One succeeds; the other hits `IntegrityError` on the partial unique index; caller retries or reconciles |

**The race handling:** In `process_inbound_message`, the surrounding
session wraps the whole pipeline. A race in `resolve_or_create_contact`
will roll back the whole pipeline, and the inbox worker will retry the
whole event on the next pass. Idempotency at the event level
(`(connection_id, external_event_id)` UNIQUE) prevents duplicate runs.

---

## 5. Case Matching

**File:** `application/support/match_case.py`
**Function:** `match_or_create_case(...)`
**Purpose:** Find or create the Case that a message belongs to.

### 5.1 The Algorithm

Given `(contact_id, project_id, connection_id, external_thread_key)`:

1. **Search** for an open case with the same
   `(project_id, external_thread_key)`:
   - Status must be one of `open`, `waiting_customer`, `waiting_human`,
     `waiting_approval`.
   - Terminal cases (`resolved`, `closed`) do not match.
2. **If found**, return it.
3. **Otherwise**, search for an open case with the same
   `(contact_id, project_id)`:
   - Same status filter.
   - Ordered by `created_at DESC` (newest first).
4. **If found**, return it.
5. **Otherwise**, create a new case:
   - `external_thread_key`: the given thread key.
   - `status`: `open`.
   - `priority`: `medium` (default).
   - `subject`: derived from the first message (optional).
6. **Persist** and return.

### 5.2 The Thread Key Priority

The thread key is the strongest matching signal. It comes from the
channel adapter:

- **Telegram:** `telegram:{chat_id}` — every message in the same chat
  belongs to the same thread.
- **Email:** the root `Message-ID` from `References`, or the
  `In-Reply-To` header. Messages in the same email thread share a root.
- **Webhook:** the resource ID from the payload. Implementation-specific.

**When the thread key matches an open case, that's almost certainly the
right case.** The fallback to `contact_id` handles the case where the
thread key has changed (e.g. the customer started a new chat but has an
open case from before).

### 5.3 Why "Newest First" for the Fallback

When the thread key doesn't match, we assume the most recent open case
is the right one. The rationale:

- Customers rarely open multiple concurrent cases with the same
  operator.
- If they do, they tend to reference the most recent one.
- Loading older cases would require more context and produce worse
  suggestions.

**The 5-minute window:** If the customer sends two messages within 5
minutes, the second one has a matching thread key (or at least a matching
contact). There's no risk of the fallback creating a duplicate case for
a chat that just opened.

### 5.4 The Case Creation Rules

When a new case is created:

- **`subject`**: If the inbound message has a subject line (email), use
  it. Otherwise, use the first 100 characters of the message body. If
  even that is empty, use `"(no subject)"`.
- **`priority`**: `medium` by default. The workflow can later escalate.
- **`metadata`**: empty dict. The workflow can populate it.

### 5.5 Failure Modes

| Failure | Behavior |
|---|---|
| `contact_id` references nonexistent contact | FK error; caller's transaction rolls back |
| `connection_id` references nonexistent connection | FK error; caller's transaction rolls back |
| `external_thread_key` empty | `ValidationError` (defensive) |
| Race: two messages create two cases | Both succeed (different `external_thread_key` values if data was available); may need manual case-merge |

**The race:** Two messages arriving in the same second from the same
customer, but with no thread key and no existing case. Both create a
case. This is rare but possible (e.g. two simultaneous webhooks). A
manual case-merge operation (future) would resolve it.

---

## 6. Message Ingestion

**File:** `application/support/process_message.py`
**Function:** `process_inbound_message(...)`
**Purpose:** Orchestrate contact + case + message in one transaction.

### 6.1 The Orchestration

```python
async def process_inbound_message(
    *,
    session: AsyncSession,
    project_id: str,
    connection_id: str,
    inbound: InboundMessage,
    now_iso: str,
) -> ProcessMessageResult:
    # Step 1: Resolve contact
    contact, is_new_contact = await resolve_or_create_contact(
        session=session,
        project_id=project_id,
        kind=inbound.channel_kind,
        value=inbound.sender_external_id,
        display_name=inbound.sender_display_name,
        now_iso=now_iso,
    )

    # Step 2: Match or create case
    thread_key = inbound.thread_key or inbound.external_message_id
    case, is_new_case = await match_or_create_case(
        session=session,
        project_id=project_id,
        contact_id=contact.id,
        connection_id=connection_id,
        external_thread_key=thread_key,
        now_iso=now_iso,
    )

    # Step 3: Create message
    message = new_inbound_message(
        case_id=case.id,
        channel=inbound.channel_kind,
        sender=inbound.sender_external_id,
        content_text=inbound.content,
        external_message_id=inbound.external_message_id,
        now_iso=now_iso,
        thread_id=inbound.thread_key,
        attachments=tuple(_attachment_to_dict(a) for a in inbound.attachments),
    )
    await repo.add_message(message)

    return ProcessMessageResult(
        contact=contact,
        case=case,
        message=message,
        is_new_contact=is_new_contact,
        is_new_case=is_new_case,
    )
```

### 6.2 The Single-Transaction Contract

The function does **not** commit. The caller (workflow step) owns the
transaction. This is critical:

- If any step fails, the whole pipeline rolls back.
- No orphaned contacts (contact created but no case).
- No orphaned cases (case created but no message).
- No orphaned messages (message created but case missing).

**The caller's responsibility:**

```python
async with db_config.session_factory() as sess:
    try:
        result = await process_inbound_message(
            session=sess,
            ...
        )
        await sess.commit()
    except Exception:
        await sess.rollback()
        raise
```

### 6.3 The Thread-Key Fallback

`InboundMessage.thread_key` is nullable. `Case.external_thread_key` is
**NOT NULL**.

If the channel adapter did not provide a thread key, we fall back to
`external_message_id`:

- **For channels with thread keys** (Telegram, email): fallback never
  fires.
- **For channels without thread keys** (raw webhooks): each message
  becomes its own thread root.

**Consequence:** For a webhook-based channel, every message creates a
new case (unless the contact-level fallback in `match_case` catches
it).

**The design intent:** A webhook channel where the payload doesn't carry
a thread identifier is a channel that requires a thread key. The channel
adapter should extract one from the payload (e.g. `issue_id` from GitHub,
`thread_id` from Linear). If it can't, each message is treated as a new
conversation.

### 6.4 The `ProcessMessageResult` Contract

```python
@dataclass(frozen=True, slots=True)
class ProcessMessageResult:
    contact: Contact
    case: Case
    message: CaseMessage
    is_new_contact: bool
    is_new_case: bool
```

The `is_new_*` flags let the caller:

- Log differently for new vs. existing customers.
- Trigger a welcome message for new contacts (via a workflow step).
- Assign a human operator to new cases (via a workflow step).

### 6.5 Failure Modes

| Failure | Behavior |
|---|---|
| Empty `project_id` | `ValidationError` |
| Empty `connection_id` | `ValidationError` |
| `inbound` is None | `ValidationError` |
| `inbound.external_message_id` empty | `ValidationError` (from `new_inbound_message`) |
| `inbound.content` empty (non-draft) | `ValidationError` |
| Contact resolution fails | Whole transaction rolls back |
| Case matching fails | Whole transaction rolls back |
| Message creation fails | Whole transaction rolls back |
| FK violation (bad connection_id) | Whole transaction rolls back |

**The guarantee:** Either the whole inbound message is recorded (contact
+ case + message), or nothing is. There is no partial state.

---

## 7. Draft Generation

**File:** `application/support/draft.py`
**Function:** `create_draft_reply(...)`
**Purpose:** Record an AI-generated draft on the case timeline.

### 7.1 The Draft Contract

A draft is a **first-class message** with `direction = DRAFT`. It:

- Lives in `case_messages` (not in memory).
- Appears on the timeline immediately.
- Is editable by the operator (via a UI that re-records it as a new
  draft).
- Becomes an outbound message when promoted (via `send_case_reply`).
- Preserves provenance (`related_run_id`, `context_references`).

### 7.2 Why Drafts Are First-Class

An alternative design would be: hold the draft in the run's
`output_payload`, show it in the UI, and only persist a
`case_message` when the operator approves.

**Why we chose first-class:**

1. **The draft must survive a run crash.** If the AI generates a draft
   and the run crashes, the operator loses the work. Persisting
   immediately means the draft is available even if the run fails
   afterward.
2. **The operator may want to leave the draft for hours.** The UI shows
   drafts alongside inbound messages. If drafts lived in runs, the UI
   would need to join `runs` to `cases` to display them.
3. **Editing is natural.** The operator edits a draft by creating a new
   draft (or by marking the old one as superseded — future
   enhancement). It's the same API operation.
4. **Audit trail.** "What drafts did we produce for this case?" is a
   useful query. It's trivial when drafts are messages.

### 7.3 The Function Contract

```python
async def create_draft_reply(
    *,
    session: AsyncSession,
    case_id: str,
    content_text: str,
    sender: str,
    channel: str,
    now_iso: str,
    related_run_id: str | None = None,
    context_references: tuple[dict, ...] = (),
    move_case_to_waiting_approval: bool = True,
) -> DraftResult:
    ...
```

**`DraftResult`:**

```python
@dataclass(frozen=True, slots=True)
class DraftResult:
    case: Case               # Updated case (status may have changed)
    message: CaseMessage     # The DRAFT message
    case_waiting_approval: bool  # True if the case transitioned
```

### 7.4 The Case Status Transition

When a draft is created (by default), the case transitions to
`waiting_approval`.

**The transition is best-effort:**

- If the case is in `open`, `waiting_customer`, `waiting_human`, or
  `waiting_approval`, and the transition to `waiting_approval` is legal
  (which it is from all of these), it succeeds.
- If the case is in `resolved` or `closed`, the draft is still recorded
  (as a message), but the status does not change. This is deliberate:
  - A draft on a closed case is a workflow bug (the operator should
    reopen first).
  - Failing the whole draft creation would lose the AI work.
  - Logging the inconsistency is the right trade-off.

### 7.5 The Sender Convention

`sender` should be one of:

- `automation:{automation_id}` — for AI-generated drafts
- `operator:{user_id}` — for operator-written drafts

This convention lets the UI distinguish AI from human drafts.

### 7.6 The Channel Parameter

`channel` is normally the case's channel (the channel of the latest
inbound message). But the caller must pass it explicitly because:

- The use case should not have to query messages to determine the
  channel.
- Email and Telegram cases might have different channel detection rules
  in the future (e.g. multi-channel contacts).

**When the channel is invalid:**

- `send_case_reply` will fail with "contact has no {channel} identity".
- The operator fixes the contact (adds the identity) or the draft (uses
  a different channel).

### 7.7 Failure Modes

| Failure | Behavior |
|---|---|
| Empty `content_text` | `ValidationError` |
| Empty `sender` | `ValidationError` |
| Empty `channel` | `ValidationError` |
| Case not found | `NotFoundError` |
| Case in `closed` status | Draft recorded; status unchanged |
| Related run not found | FK error (if `related_run_id` supplied and invalid) |

---

## 8. Reply and Delivery

**File:** `application/support/reply.py`
**Function:** `send_case_reply(...)`
**Purpose:** Queue a reply for delivery via the outbox.

### 8.1 The Two Modes

The function accepts **exactly one** of:

1. **`draft_message_id`:** Promote an existing draft to outbound.
2. **`content_text`:** Write a fresh reply (no draft).

Supplying both or neither is an error. This is a strict contract:

- Silently preferring one over the other would hide operator intent.
- A "both" request usually means the operator's UI has a bug (it sent
  a draft ID when it should have sent content_text).

### 8.2 The Reply Pipeline

```
1. Load case
2. Check case status != CLOSED (else error)
3. Load contact
4. If draft_message_id:
   - Load draft
   - Verify draft.case_id == case.id
   - Verify draft.direction == DRAFT
   - Determine channel from draft.channel
5. Else (content_text):
   - Determine channel from the newest case message
6. Resolve recipient (contact identity matching channel)
7. Build payload (chat_id, text for Telegram; to, subject, body for email)
8. Enqueue outbox item with idempotency_key = case_reply:{case_id}:{reply_key}
9. If draft: promote_draft_to_outbound(draft, outbox_id)
   Else: new_outbound_message(...)
10. Transition case to WAITING_CUSTOMER (if currently open)
```

### 8.3 The Idempotency Key

`case_reply:{case_id}:{reply_key}`

Where `reply_key` is:

- The request's `Idempotency-Key` header, if present.
- The request body's `reply_key` field, if present.
- A freshly generated UUID, if neither is present.

**Consequence:** Two requests with the same `Idempotency-Key` produce
**one** delivery. A double-click with a stable key is safe.

### 8.4 The Draft Promotion Path

When `draft_message_id` is supplied:

1. The draft is **promoted** to outbound:
   - `direction` = `OUTBOUND`
   - `external_message_id` = the outbox item's ID (temporary; replaced
     by the channel's ID after delivery).
   - `delivery_status` = `"queued"`.
   - `updated_at` = now.

2. **The original draft row is modified in place.** It is not deleted
   and duplicated — the same row becomes outbound. This preserves the
   audit trail: the operator can see "this was a draft, at this time,
   and it became outbound at that time."

**Why modify in place vs. duplicate:** Duplicating would double the
timeline entries (one draft, one outbound). The operator would see the
AI's draft next to what was actually sent, which is confusing. One
row that transitions from draft to outbound is cleaner.

### 8.5 The Inline Reply Path

When `content_text` is supplied:

1. A new `CaseMessage` is created with `direction = OUTBOUND`.
2. `external_message_id` = the outbox item's ID.
3. `delivery_status` = `"queued"`.

**This is used by:**

- The manual operator reply (typed directly in the UI).
- A workflow step that generates text without saving a draft first
  (rare; most workflows save a draft for review).

### 8.6 The Case Status Transition

After a successful reply, the case transitions to `waiting_customer` if:

- `mark_waiting_customer` is True (the default).
- The current status allows the transition.

**Why `waiting_customer`:** After we reply, we're waiting for the
customer to respond. This is the semantically correct state.

**When to disable:** If the reply is a closing note ("This case is
resolved, no response needed"), pass `mark_waiting_customer=False` and
transition the case to `resolved` or `closed` separately.

### 8.7 The Channel Mismatch Problem

If the case's channel is `email` but the draft's channel is `telegram`
(or vice versa), the reply would be sent on the wrong channel.

**The defense:**

- `_resolve_case_channel` uses the newest message's channel as the
  authoritative channel.
- If the draft's channel doesn't match, the reply is rejected with
  "Draft channel 'X' does not match the case's current channel 'Y'."

**Why not auto-fix:** Auto-fixing (e.g. sending on the draft's channel)
could deliver the message to the wrong channel. Rejecting forces the
operator to check.

### 8.8 The Recipient Resolution

`_resolve_recipient(contact, channel)` finds the contact's identity for
the target channel:

```python
for identity in contact.identities:
    if identity.disabled:
        continue
    if identity.kind == channel:
        return identity.value
raise ValidationError(f"Contact has no active {channel} identity")
```

**Failure mode:** A contact exists but has no active identity for the
channel. This means:

- The customer contacted us via Telegram, but their Telegram identity
  was later disabled.
- Or the case's channel was changed (rare; not supported).

The operator must re-enable the identity or create a new case via a
different channel.

### 8.9 The Payload Construction

The payload depends on the channel:

**Telegram:**

```json
{ "chat_id": "123456789", "text": "Your order ships today." }
```

**Email:**

```json
{
  "to": ["customer@example.com"],
  "subject": "Re: Order status",
  "body": "Your order ships today."
}
```

**Other channels:** A generic fallback:

```json
{ "to": "recipient", "text": "...", "subject": "..." }
```

The channel adapter is responsible for interpreting the payload.

### 8.10 The Outbox Item

The outbox item is created **before** the message is promoted. This
ordering is critical:

1. **Enqueue first.** If the enqueue fails, the draft stays as a draft
   and remains reviewable.
2. **Promote second.** Only after the enqueue succeeds does the
   message become outbound.

**Why:** A crash between the two steps leaves the draft in DRAFT state
with no outbox item. The operator sees the draft, retries the send. No
duplicate outbox items, no lost drafts.

### 8.11 Failure Modes

| Failure | Behavior |
|---|---|
| Neither draft nor content | `ValidationError` |
| Both draft and content | `ValidationError` |
| Empty `reply_key` | `ValidationError` (from use case) |
| Case not found | `NotFoundError` |
| Case is `closed` | `ValidationError` |
| Contact not found | `NotFoundError` |
| Draft not found | `NotFoundError` |
| Draft belongs to different case | `ValidationError` |
| Draft is not DRAFT | `ValidationError` |
| Draft channel mismatch | `ValidationError` |
| No contact identity for channel | `ValidationError` |
| Outbox enqueue fails | Whole operation rolls back |
| Message promotion fails | Outbox item exists; retry will reconcile |

**The last case is dangerous:** An outbox item exists but the message is
not yet promoted (because promotion failed after enqueue). On retry with
the same idempotency key:

- The outbox enqueue is a no-op (same key).
- The promotion is retried (the message is still a DRAFT in the DB).

**Consequence:** The message is delivered once, and promoted once. No
duplication.

---

## 9. Escalation

**File:** `application/support/escalation.py`
**Function:** `escalate_case(...)`
**Purpose:** Transition a case to `waiting_human` and record the reason.

### 9.1 The Function Contract

```python
async def escalate_case(
    *,
    session: AsyncSession,
    case_id: str,
    reason: str,
    actor: str,
    now_iso: str,
    assign_to: str | None = None,
) -> Case:
    ...
```

**Arguments:**

- `reason`: Why the case is being escalated. Stored on the case for
  audit.
- `actor`: Who triggered the escalation. Stored for audit.
- `assign_to`: Optional human operator ID to assign the case to.

### 9.2 The Transition

`escalate_case` transitions the case to `waiting_human`. If the case is
already in `waiting_human`, the transition is a no-op (idempotent).

**Illegal transitions:**

- From `resolved`: cannot escalate (case is done).
- From `closed`: cannot escalate (case is terminal).

The state machine enforces these.

### 9.3 The Audit Record

The escalation reason and actor are stored in the case's `metadata`:

```json
{
  "escalation": {
    "reason": "Customer mentions legal action",
    "actor": "automation:auto-1",
    "escalated_at": "2026-12-06T14:00:00Z"
  }
}
```

Plus a `system_event` message is added to the timeline:

```json
{
  "direction": "system_event",
  "channel": "system",
  "sender": "automation:auto-1",
  "content_text": "Escalated: Customer mentions legal action"
}
```

**Why both:** The metadata is queryable (list all escalations); the
timeline entry is displayable (the operator sees the escalation inline
with messages).

### 9.4 The Assign-To Field

If `assign_to` is provided, it is stored on `case.assigned_to`.

**Note:** The support application does not enforce permissions on this
field. Any actor can assign to any operator ID. In a multi-user
deployment, this should be validated (only supervisors can assign, etc.).
Single-user deployments ignore this.

### 9.5 Failure Modes

| Failure | Behavior |
|---|---|
| Case not found | `NotFoundError` |
| Case is `closed` | `ValidationError` (illegal transition) |
| Empty `reason` | `ValidationError` |
| Empty `actor` | `ValidationError` |

---

## 10. Case Status Transitions

**File:** `domain/support/lifecycle.py`
**Purpose:** The state machine for case status.

### 10.1 The States

| State | Meaning |
|---|---|
| `open` | Active case, no reply sent yet |
| `waiting_customer` | We replied; waiting for the customer |
| `waiting_human` | Escalated to a human operator |
| `waiting_approval` | A draft is pending operator approval |
| `resolved` | The issue is resolved (but the case is not closed) |
| `closed` | Terminal; the case is done |

### 10.2 The Transitions

```
             ┌──────────────────────────────┐
             ▼                              │
           open ◄───────────────────────┐   │
             │                          │   │
             ├──► waiting_customer ─────┤   │
             │                          │   │
             ├──► waiting_human ────────┤   │
             │                          │   │
             ├──► waiting_approval ─────┤   │
             │                          │   │
             ├──► resolved ──► closed   │   │
             │                          │   │
             └──► closed                │   │
                                        │   │
       (any non-terminal) ──────────────┘   │
                                            │
       resolved ◄───────────────────────────┘
                                            │
       closed ◄─────────────────────────────┘
```

### 10.3 The Transition Table

| From | Allowed to |
|---|---|
| `open` | `waiting_customer`, `waiting_human`, `waiting_approval`, `resolved`, `closed` |
| `waiting_customer` | `open`, `waiting_human`, `waiting_approval`, `resolved`, `closed` |
| `waiting_human` | `open`, `waiting_customer`, `waiting_approval`, `resolved`, `closed` |
| `waiting_approval` | `open`, `waiting_customer`, `waiting_human`, `resolved`, `closed` |
| `resolved` | `closed` |
| `closed` | (terminal) |

**Note:** `resolved` is NOT terminal. A resolved case may be closed
later. Only `closed` is terminal.

### 10.4 The Helper Functions

```python
def can_transition(current: CaseStatus, target: CaseStatus) -> bool:
    """Return True if the transition is legal."""
    ...

def assert_case_transition(current: CaseStatus, target: CaseStatus) -> None:
    """Raise ValidationError if the transition is illegal."""
    ...

def is_case_terminal(status: CaseStatus) -> bool:
    """Return True for terminal states (CLOSED only)."""
    ...
```

### 10.5 The Enforcement Points

Every status transition goes through one of:

- **`Case.with_status(target, now_iso)`** — domain-level transition
  that raises on invalid.
- **`create_draft_reply`** — transitions to `waiting_approval` (if legal).
- **`send_case_reply`** — transitions to `waiting_customer` (if legal).
- **`escalate_case`** — transitions to `waiting_human` (raises if illegal).
- **`POST /cases/{id}/status`** — API endpoint for explicit transitions.

**No code may bypass these.** Direct UPDATE on the `cases.status` column
is a bug.

---

## 11. Task Integration

**File:** `application/tasks/create_task.py`
**Purpose:** Create project tasks linked to cases.

### 11.1 The Two Endpoints

1. **`POST /tasks`** (existing task API) — creates a task, not linked to
   a case.
2. **`POST /cases/{case_id}/tasks`** — creates a task **linked** to the
   case.

The second is a support-specific operation. It:

1. Verifies the case exists.
2. Verifies the case is project-scoped (`case.project_id != None`).
3. Calls `application/tasks/create_task` with a case-specific
   `idempotency_key`.
4. Sets `metadata.case_id` on the task.
5. If the tasks adapter supports `CaseAwareTaskPort`, also creates a
   first-class `task_case_links` row.

### 11.2 The Idempotency Key

```python
idempotency_key = (
    payload.idempotency_key
    or f"case:{case.id}:{title}"
)
```

**Two consequences:**

- **Same case + same title** (within an automation) = same task.
  Double-clicking "Create task" does not create two tasks.
- **Different cases** can create tasks with the same title. They are
  distinct tasks because the case_id is part of the key.

### 11.3 The Metadata

Every task created from a case has:

```json
{
  "metadata": {
    "source": "automation",
    "case_id": "01a24805-...",
    "case_status": "open",
    "created_by": "operator:alice"
  }
}
```

**Why the metadata:** Even if the tasks adapter does not support
`CaseAwareTaskPort`, the case linkage is discoverable via the task's
`metadata.case_id`. This is a fallback, not the primary mechanism.

### 11.4 The `CaseAwareTaskPort` Extension

When the tasks backend supports it, the API also calls:

```python
await task_port.link_case(
    CaseTaskLink(
        case_id=case.id,
        task_id=task.id,
        reason=idempotency_key,
        project_id=case.project_id,
        created_at=datetime.now(timezone.utc),
    )
)
```

**This creates a first-class FK relationship.** The `task_case_links`
table in the tasks DB has a row `(case_id, task_id, reason)`.

**The `reason`:** The idempotency key. Same case + same reason = same
link. Re-submitting the same "Create task" form does not create a
duplicate link.

### 11.5 The `supports_case_awareness` Guard

Not all task backends support case linking. The API checks:

```python
from omweb.automation.ports.project_tasks import supports_case_awareness

if supports_case_awareness(task_port):
    await task_port.link_case(...)
```

**`supports_case_awareness`** is a `isinstance(task_port, CaseAwareTaskPort)`
check. If the adapter does not implement the extension protocol, the
call is skipped.

**Consequence:** A basic tasks backend (no `CaseAwareTaskPort`) still
gets:

- The `metadata.case_id` field (queryable via `search_tasks`).
- No first-class FK.

A full tasks backend gets both. The API degrades gracefully.

### 11.6 Failure Modes

| Failure | Behavior |
|---|---|
| Case not found | `NotFoundError` (404) |
| Case has no project_id | `ValidationError` (400 `case_not_project_scoped`) |
| Task creation fails | `ValidationError` (400); no task linked |
| Link fails after task created | `ValidationError`; task exists but is unlinked; retry with same idempotency_key recovers |

**The last case is the dangerous one:** A task is created but the link
fails (e.g. transient DB error). On retry:

- The task creation is idempotent (same key, returns existing).
- The link retry either succeeds or fails again.

**Worst case:** The task exists but is never linked. The operator can
find it by searching `metadata.case_id` and manually link it. This is
rare but possible.

---

## 12. Human-in-the-Loop Policies

**Purpose:** Define when an action requires human approval vs. auto-execution.

### 12.1 The Policy Defaults

The plan (v2.0 §32) specifies default policies per action:

| Action | Default |
|---|---|
| Classify message | Automatic |
| Retrieve knowledge | Automatic |
| Draft a reply | Automatic |
| Send documented reply | **Can be automatic** |
| Financial request / refund | **Requires approval** |
| Complaint / legal threat | **Escalation** |
| Delete data | **Requires explicit approval** |
| Change task status | Per permission |
| Send sensitive data | **Requires approval** |

### 12.2 The Policy Broker's Role

The Policy Broker (`application/actions/broker.py`) makes the decision.
It checks:

1. **Existing approval** (idempotent short-circuit).
2. **Automation policies** (from `policies_json`).
3. **Budget limits**.
4. **Default behavior** (`allow` if no rule matched).

**The support application does not decide.** It proposes an action
(e.g. "send Telegram message"), and the broker decides whether to allow
it, deny it, or require approval.

### 12.3 The Modes of Operation

The plan describes four modes:

| Mode | Behavior |
|---|---|
| **Draft Only** | AI drafts; operator must manually send |
| **Approval Required** | AI drafts; operator approves via UI; then send |
| **Auto Reply** | AI drafts; policy allows; send directly |
| **Escalation** | AI cannot decide; create task for human |

**These are not `CaseStatus` values.** They are behavioral modes
achieved via workflow configuration:

- **Draft Only**: workflow ends at `create_draft`. No `approval` step.
- **Approval Required**: workflow includes `approval` step.
- **Auto Reply**: workflow's approval step passes policy (allow).
- **Escalation**: workflow includes `escalate_case` action.

**The mode is configured per-automation, not per-case.** Different
automations handle different categories (e.g. one automation for
order-status queries with auto-reply, another for refund requests with
approval required).

### 12.4 The Approval Flow

When a run reaches an `approval` step and the policy requires approval:

1. **Run pauses.** Status → `waiting_approval`.
2. **Approval record created.**
3. **UI shows the pending approval.**
4. **Operator approves or rejects.**
5. **On approve:** run re-enqueued. The broker's `find_approved`
   short-circuit returns `allow`.
6. **On reject:** run failed. The action is not executed.

**The run may have been triggered by:**

- A workflow step that called `send_case_reply`.
- A workflow step that called `escalate_case`.
- Any other action the policy gates.

### 12.5 The Auto-Reply Case

If the policy allows the action (no approval needed):

1. **Run continues.** No pause.
2. **Step calls `send_case_reply`.**
3. **Outbox item queued.**
4. **Outbox worker delivers.**
5. **Case transitions to `waiting_customer`.**

**The operator sees the case in `waiting_customer`** with the reply on
the timeline. They can intervene if needed (reopen, follow up), but the
system did not require them to act.

### 12.6 The Escalation Case

If the policy returns `escalate` (or the workflow decides to):

1. **Step calls `escalate_case`.**
2. **Case transitions to `waiting_human`.**
3. **Task created** (via `POST /cases/{id}/tasks`).
4. **Operator receives notification** (future; today via UI refresh).

**The AI does not attempt to reply.** The case is now owned by a human.

---

## 13. Case Lifecycle in Detail

### 13.1 A Typical Case

```
T0:    Customer sends "Where is my order?" via Telegram
       → Case created, status = "open"
       → Inbound message recorded
       → Automation run created

T0+5s: AI classifies the message: category="order_status"
       AI retrieves context: order info from project memory
       AI drafts reply: "Your order ships today."
       → Draft message recorded, status = "waiting_approval"
       → Approval record created

T0+10s: Operator sees the approval in the UI
       → Reviews the draft
       → Approves via POST /approvals/{id}/decision

T0+12s: Run resumes
       → Step calls send_case_reply
       → Outbox item queued
       → Draft promoted to outbound
       → Case status = "waiting_customer"

T0+15s: Outbox worker delivers to Telegram
       → external_message_id = "tg-43"
       → delivery_status = "sent"

T0+5min: Customer replies "Thanks!"
         → Inbound message recorded
         → Case status = "open" (transitions from waiting_customer)

T0+5min+1s: AI classifies: category="gratitude"
            → No response needed
            → Case status = "resolved" (via workflow decision)

T0+1h: Operator reviews resolved cases
       → Closes the case
       → Case status = "closed"
```

### 13.2 The Case Without an AI Reply

```
T0:    Customer sends "I want to speak to a manager"
       → Case created, status = "open"
       → Inbound message recorded

T0+3s: AI classifies: category="escalation_request"
       AI decides: this needs a human
       → Calls escalate_case
       → Case status = "waiting_human"
       → Task created: "Handle escalation for case X"
       → Escalation reason recorded

T0+5s: Operator sees the task
       → Handles the case manually
       → Sends a manual reply (via UI)
       → Case status = "waiting_customer"

(later)
       → Operator resolves the case
       → Case status = "resolved"
       → Case status = "closed"
```

### 13.3 The Case Without an Automation

The support application works without automation workflows. An operator
can:

1. **See inbound messages** via `GET /events`.
2. **Manually create cases** (future; not yet supported).
3. **Manually reply** via `POST /cases/{id}/reply`.
4. **Manually change status** via `POST /cases/{id}/status`.

**Consequence:** The support application is not useless without
automation. It is a manual support desk. Automation adds AI drafting,
auto-reply, and workflow orchestration.

### 13.4 The Case Without a Contact

Every case has a `contact_id`. There is no "anonymous" case.

**For channels without contact identity** (e.g. a raw webhook that does
not carry a sender ID):

- The adapter must synthesize a contact identity (e.g.
  `("webhook", payload["source_id"])`).
- If it cannot, the event is dropped.

**Consequence:** Contact resolution is a **hard requirement** for case
creation. The channel adapter must provide a sender identity.

---

## 14. Contact Identity Management

### 14.1 One Contact, Multiple Identities

A contact may have:

```json
{
  "contact_id": "01a24805-...",
  "display_name": "Alice",
  "identities": [
    { "kind": "telegram", "value": "123456789" },
    { "kind": "email", "value": "alice@example.com" }
  ]
}
```

**When does a contact get multiple identities?**

- The operator merges two contacts (manual operation; not yet
  implemented).
- The customer contacts us via multiple channels and the same identity
  (email address) appears in both.

**How does identity get added?** Only via explicit operator action or
merge. The automation pipeline adds one identity per contact at
creation time.

### 14.2 The Merge Workflow (Not Yet Implemented)

Merging two contacts:

1. Pick the "survivor" contact (the one that will keep its ID).
2. Pick the "victim" contact (the one that will be merged).
3. Update all cases from victim to survivor (`contact_id = survivor.id`).
4. Mark victim as merged (`merged_into = survivor.id`).
5. Move victim's identities to survivor (or mark them disabled if
   they conflict with survivor's).
6. Add a `system_event` message to each of the victim's cases:
   "This case was merged from contact X to contact Y."

**Why not implemented:**

- Multi-identity contacts are rare (customers usually stick to one
  channel).
- Manual merge is a UI-driven operation.
- The UI does not exist yet.

**Until merged:** A contact with two identities can only reply on the
channel of the case. The other identity is dormant.

### 14.3 The Disabled Identity

An identity is disabled when:

- The customer revoked access (e.g. blocked our bot).
- The operator deleted the identity manually.
- The contact was deleted (identities are disabled, not deleted, to
  preserve history).

**Disabled identities:**

- Do not participate in uniqueness (a new contact can use the same
  Telegram ID).
- Are ignored by `_resolve_recipient` (cannot reply on a disabled
  identity).
- Are still visible in the contact record (for audit).

**Re-enabling:** There is no API to re-enable a disabled identity. The
operator must add a new identity (which will be a duplicate but active).

---

## 15. Context Retrieval for Replies

**File:** `application/context/resolver.py`
**Purpose:** Assemble the sources the AI uses for drafting.

### 15.1 The Five Sources

| Source | Content | Enabled by default |
|---|---|---|
| **Project instructions** | Operator-written guidance | Yes |
| **Project knowledge** | Files in `.peldrun/knowledge/` | Yes |
| **Project memory** | Historical facts, preferences | No |
| **Project tasks** | Open tasks | No |
| **Notebooks** | Project notes (Markdown) | Yes |

**Why memory is disabled by default:** Memory contains facts extracted
from past conversations. Automatically including it in every reply risks
leaking facts across customers (if memory is mis-scoped) or producing
inconsistent replies (if memory changes). The operator opts in per
automation.

### 15.2 The Context Config

The automation's `context_config` specifies which sources to include:

```json
{
  "include_instructions": true,
  "include_knowledge_files": true,
  "knowledge_max_files": 20,
  "include_tasks": false,
  "include_memory": false,
  "memory_limit": 5,
  "include_notebooks": true,
  "notebooks_max_files": 10,
  "max_context_tokens": 5000
}
```

**Only enabled sources are queried.** A disabled source produces an empty
result — not an error.

### 15.3 The Resolved Context

The resolver returns:

```python
@dataclass(frozen=True, slots=True)
class ResolvedContext:
    instructions_text: str | None
    instructions_enabled: bool
    knowledge_files: tuple[KnowledgeFile, ...]
    tasks: tuple[ProjectTask, ...]
    memories: tuple[MemoryEntryRef, ...]
    notebooks: tuple[NotebookEntry, ...]
    references: tuple[dict, ...]  # provenance
```

The workflow step that calls `resolve_context` is responsible for
formatting the result into the prompt. The resolver returns raw data,
not a formatted string.

### 15.4 The Failure Isolation

If a source fails (e.g. knowledge folder missing), the resolver:

1. Logs a WARNING.
2. Returns an empty result for that source.
3. Continues with the other sources.

**The AI sees whatever context is available.** A missing knowledge folder
means the AI replies without that context, but the reply still goes
through. This is the right trade-off: a broken subsystem should not block
support responses entirely.

### 15.5 The Knowledge Index

The `knowledge_files` returned are metadata, not content. The workflow
step must:

1. Search the FTS index for chunks relevant to the customer's message.
2. Include those chunks in the prompt.
3. Preserve the provenance.

**`resolve_context` alone does not provide retrieval.** It enumerates the
files. The workflow step does the actual FTS query.

**Why separate:** Enumerating files is fast; FTS retrieval is the actual
work. Keeping them separate lets the workflow decide whether to use FTS
or a different strategy (e.g. full-file inclusion for small files).

---

## 16. Provenance and Citation Tracking

**File:** `application/context/provenance.py`
**Purpose:** Track which sources fed the model's answer.

### 16.1 The Reference Shape

```python
@dataclass(frozen=True, slots=True)
class ContextReference:
    source_type: SourceType           # enum
    source_id: str                    # file path or memory ID
    retrieved_at: str                 # ISO 8601 UTC
    chunk_id: str | None = None
    project_id: str | None = None
    content_hash: str | None = None   # "sha256:..."
    score: float | None = None        # 0.0-1.0
    extra: dict = field(default_factory=dict)
```

**`SourceType`** enum: `PROJECT_MEMORY`, `PROJECT_KNOWLEDGE`,
`NOTEBOOK`, `INSTRUCTIONS`, `PROJECT_TASKS`, `ATTACHMENT`,
`EXTERNAL_URL`.

### 16.2 When References Are Created

Every piece of context that reaches the model gets a reference:

1. **Instructions** — one reference (no chunking).
2. **Knowledge** — one reference per chunk retrieved.
3. **Notebooks** — one reference per file used.
4. **Memory** — one reference per memory entry.
5. **Tasks** — one reference per task included.

**The workflow step that assembles the prompt is responsible for
collecting references.** It uses the `ProvenanceCollector`:

```python
collector = ProvenanceCollector()
for chunk in fts_search(query):
    ref = new_reference(
        source_type=SourceType.PROJECT_KNOWLEDGE,
        source_id=chunk.doc_id,
        chunk_id=chunk.chunk_id,
        project_id=project_id,
        content_hash=content_hash_text(chunk.content),
        retrieved_at=now_iso,
        score=chunk.score,
    )
    collector.add(ref)
```

### 16.3 The Deduplication

`ProvenanceCollector.add(ref)` deduplicates by
`(source_type, source_id, chunk_id)`. Same chunk retrieved twice = one
reference.

**The first occurrence wins.** If the second retrieval has a different
score, the score is ignored. This is deliberate: the chunk content is
what matters for provenance, not the ranking score.

### 16.4 Where References Are Stored

References are stored in two places:

1. **`case_messages.context_references_json`** — for AI-generated
   messages (drafts and auto-replies).
2. **`runs`** — the run's `output_payload` may include references (if the
   workflow step returns them).

**The case message references are the primary audit trail.** When the
operator reviews a draft, they see which sources fed it.

### 16.5 The UI Display

The UI shows:

- **Per message:** A "sources" panel listing the references.
- **Click a reference:** Opens the source document at the specific chunk
  (for knowledge) or shows the memory entry.

**Why this matters:** A customer asks "What's my order status?" The AI
drafts "Your order ships today." The operator clicks "sources" and sees
"Order #123 was marked 'shipped' in project task #456". This is the
provenance chain.

### 16.6 The Failure Mode: Uncited Claims

The reference system does not guarantee that the AI's claims are
supported by the references. It only guarantees:

- **What sources were available to the model** (the references).
- **What the model produced** (the message text).

**It does not guarantee:**

- That every claim in the message is cited.
- That every citation is accurate.
- That the model didn't hallucinate.

**The defense:** Evaluations (future work) will measure citation
precision. Until then, the operator is responsible for reviewing drafts.

### 16.7 The Content Hash

`content_hash` is a SHA-256 of the chunk content at retrieval time. It
allows:

- **Change detection:** If the source file changes, the hash changes.
  A later audit can detect "the source said X at retrieval time, but
  says Y now."
- **Integrity verification:** If a reference's content is needed for an
  audit, it can be verified against the hash.

**The hash covers only the chunk, not the whole file.** A change to a
different chunk does not invalidate this reference.

---

## 17. Common Support Scenarios

### 17.1 Scenario: Simple Order Status

**Setup:**

- Automation with event trigger `telegram.message.received`.
- Workflow: `process_message → classify → retrieve → draft → send` (auto-reply).

**Flow:**

1. Customer: "Order status?"
2. Classifier: `{category: "order_status", urgency: "normal"}`.
3. Retriever: Finds order info in project knowledge.
4. Drafter: "Your order #123 ships today."
5. Policy: Auto-reply allowed for order status.
6. Sender: Queues outbox item.
7. Outbox: Delivers to Telegram.

**Outcome:** Customer gets a reply in ~10 seconds. Case is
`waiting_customer`.

### 17.2 Scenario: Refund Request

**Setup:**

- Automation with event trigger `telegram.message.received`.
- Workflow: `process_message → classify → retrieve → draft → approval → send`.

**Flow:**

1. Customer: "I want a refund."
2. Classifier: `{category: "refund", urgency: "high"}`.
3. Retriever: Finds refund policy in project knowledge.
4. Drafter: "I've reviewed your request. Refund of $X is approved."
5. Approval: Policy requires approval for refunds.
6. Run pauses. Approval record created.
7. Operator sees approval, reviews, approves.
8. Run resumes. Sender queues outbox item.
9. Outbox delivers.

**Outcome:** Customer gets a reply in ~5 minutes (waiting for
operator). Case is `waiting_customer`.

### 17.3 Scenario: Legal Threat

**Setup:**

- Automation with event trigger `telegram.message.received`.
- Workflow: `process_message → classify → escalate → create_task`.

**Flow:**

1. Customer: "I'm suing you."
2. Classifier: `{category: "legal", urgency: "critical"}`.
3. Escalator: Case → `waiting_human`. Escalation reason recorded.
4. Task creator: "Handle legal escalation for case X".
5. Operator sees the task.

**Outcome:** Customer gets no reply (that would be a mistake). Case is
`waiting_human`. Operator handles manually.

### 17.4 Scenario: Multi-Message Thread

**Setup:** Same as 17.1.

**Flow:**

1. Customer: "Order status?" → Case created, reply sent.
2. Customer: "It hasn't arrived yet." → Same case (thread key match).
3. Classifier: `{category: "delivery_issue", urgency: "medium"}`.
4. Retriever: Finds shipping tracking info.
5. Drafter: "Let me check. Tracking shows it's in transit."
6. Policy: Auto-reply allowed.
7. Outbox delivers.

**Outcome:** The case timeline shows all messages. Case remains
`waiting_customer` after each reply.

### 17.5 Scenario: Contact Reaches Out on Two Channels

**Setup:** Same as 17.1.

**Flow:**

1. Customer emails support@example.com.
   → New contact created with email identity. Case created.

2. Customer also sends a Telegram message.
   → New contact created with telegram identity. **Different case
     created.**

**Outcome:** Two separate contacts, two separate cases. The platform
cannot know they're the same person.

**Resolution:** Operator manually merges the contacts (future feature).
Until then, the operator can:

- Reply on both channels separately.
- Manually link the two cases (future feature; not yet supported).

---

## 18. Failure Modes and Recovery

### 18.1 Contact Resolution Failure

**Symptom:** Inbound message fails, no case created.

**Cause:** Database error during `add_contact` or `add_identity`.

**Recovery:** Inbox worker retries (via event row). If the DB error
persists, the operator must investigate.

### 18.2 Case Matching Failure

**Symptom:** Message fails, no case matched.

**Cause:** Database error during `find_open_case_for_contact` or
`find_case_by_thread_key`.

**Recovery:** Same as 18.1.

### 18.3 Message Ingestion Failure

**Symptom:** Case exists but no message on timeline.

**Cause:** Database error during `add_message`, or validation error
(e.g. empty content).

**Recovery:** Inbox worker retries. If the input is genuinely invalid,
the event row shows the error; operator must manually inspect.

### 18.4 Draft Generation Failure

**Symptom:** Run fails at the draft step; case shows no draft.

**Cause:** Model gateway error (timeout, rate limit), validation error
(empty content), or DB error.

**Recovery:** Run's `step_runs` shows the failure. Operator can:

- Retry the run (if the failure was transient).
- Re-run manually via `POST /runs`.
- Write a draft manually via `POST /cases/{id}/drafts`.

### 18.5 Reply Delivery Failure

**Symptom:** Draft exists, outbox item exists, but delivery fails.

**Cause:** Channel adapter error (network, auth, invalid chat_id).

**Recovery:** Depends on the failure type:

- **Transient:** outbox_worker retries with backoff.
- **Uncertain:** marked UNCERTAIN; operator reconciles via API.
- **Permanent:** marked DEAD; operator must investigate the specific
  error.

### 18.6 Task Creation Failure

**Symptom:** Case marked for task creation but no task exists.

**Cause:** TaskManager error, or adapter misconfiguration.

**Recovery:** Operator retries via `POST /cases/{id}/tasks` with the
same idempotency key. If the task was partially created (task exists
but link failed), the retry finds the existing task and creates the
link.

### 18.7 Case Status Corruption

**Symptom:** Case in a state that doesn't match its history.

**Cause:** Manual DB update, or a bug that bypassed the state machine.

**Recovery:** `POST /cases/{id}/status` can force a specific status (if
the transition is legal). If the corruption is illegal (e.g.
`closed → open`), the operator must manually reset the DB (rare, requires
admin access).

### 18.8 Duplicate Cases

**Symptom:** Same customer, same issue, two separate cases.

**Cause:** Two messages arrived before the first case was created
(race), or a channel did not provide a thread key.

**Recovery:** Manual case-merge (future feature). Until then, the
operator can:

- Reply on one case, close the other.
- Add a `system_event` to both, explaining the duplicate.

---

## 19. Extending the Support Application

### 19.1 Adding a New Channel

The support application is channel-agnostic. To support WhatsApp (for
example):

1. **Write a WhatsApp connector** (see `07-connectors.md`).
2. **No changes to the support application.**
3. **The contact identity kind** will be `"whatsapp"`.
4. **The case thread key** will come from the WhatsApp message
   (implementation-specific; typically the chat ID).

**Consequence:** The support application already handles any channel
that produces `InboundMessage` DTOs.

### 19.2 Adding a New Case Source

The support application assumes inbound messages come from channels. To
add a non-channel source (e.g. "customer submits a web form"):

1. **Implement a channel adapter** that produces `InboundMessage` DTOs
   from the form submission.
2. **Register the channel** in `_resolve_channel` in `main.py`.
3. **No changes to the support application.**

**The channel adapter is the only extension point.** The support
application is source-agnostic.

### 19.3 Adding a New Message Direction

The current directions are: `inbound`, `outbound`, `draft`,
`internal_note`, `system_event`.

To add a new one (e.g. `customer_note`):

1. **Add the enum value** to `MessageDirection`.
2. **Update the validator** if the new direction has invariants (e.g.
   requires content).
3. **Update the UI** to render it distinctly.

**No changes to the core pipeline.** The pipeline treats all directions
as "messages on the timeline."

### 19.4 Adding a New Case Status

The current statuses are: `open`, `waiting_customer`, `waiting_human`,
`waiting_approval`, `resolved`, `closed`.

To add a new status (e.g. `pending_refund`):

1. **Add the enum value** to `CaseStatus`.
2. **Update the transition table** in `lifecycle.py`.
3. **Update the case status endpoint** (`POST /cases/{id}/status`) to
   allow it.
4. **Update the UI** to display it.

**The core pipeline is status-agnostic.** `process_message` and `reply`
only care about `CLOSED` (can't reply). Adding a new intermediate state
does not break them.

### 19.5 Adding a New Action Kind

Actions the support application can perform:

- Reply to a case (`case.reply`).
- Escalate a case (`case.escalate`).
- Change case status (`case.change_status`).
- Create a task (`task.create`).
- Comment on a task (`task.comment`).
- Link a case to a task (`task.link_case`).

To add a new one:

1. **Add the enum value** to `ActionKind`.
2. **Update the automation's policies** to grant/deny it.
3. **Update the broker** to recognize it.
4. **Update the UI** to display it.

**The support application's use cases** call the broker when they
perform an action. Adding a new action kind means the use case has a new
permission to check.

### 19.6 The Extension Checklist

Every support application extension requires:

- [ ] Domain entity change (if adding a state or field)
- [ ] State machine update (if adding a status)
- [ ] Migration (if adding a table or column)
- [ ] Use case update (if changing behavior)
- [ ] API endpoint (if exposing new operation)
- [ ] ActionKind update (if new permission)
- [ ] Integration tests
- [ ] Documentation update (`08-support-application.md`)
- [ ] UI update (if exposing to operator)

**Test coverage is not optional.** Every extension has at least one
integration test that exercises it end-to-end.

---

## Document Metadata

- **Owner**: Automation Platform Team
- **Audience**: Support engineers, workflow authors, backend developers
- **Enforcement**: Any change to the support application's entity model,
  state machine, or use cases requires updating this document.
- **Review cadence**: Update whenever:
  - A new channel is added
  - A new case status or message direction is added
  - A new action kind is added
  - The approval flow changes
  - A new failure mode is discovered
  - A manual operation becomes automated (or vice versa)

