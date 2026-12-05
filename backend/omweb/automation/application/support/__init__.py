# backend/omweb/automation/application/support/__init__.py

"""Support Application use cases.

Three use cases compose the inbound-message pipeline:

  * ``resolve_contact``     -- external sender -> Contact (create if new).
  * ``match_case``          -- Contact + thread -> Case (create if new).
  * ``process_message``     -- the composition: resolve + match + append
                               the CaseMessage in one transaction.

Design notes:

1. **Each use case returns ``(entity, was_created)``.**

   The boolean lets the caller distinguish "reused existing row" from
   "just created one" without a second query. ``process_message``
   exposes both flags in its result for logging and for the
   ``InboxWorker`` to decide whether to schedule extra work (e.g.,
   classification of a brand-new case).

2. **No commit inside a use case.**

   Callers own the transaction boundary (ADR-005 + HANDOFF §7.1).
   The repository uses ``flush`` only; the caller (endpoint, worker)
   commits.

3. **Cross-use-case calls share the session.**

   ``process_message`` opens ONE session and passes it to
   ``resolve_contact`` and ``match_case``. This is what makes the
   three-step pipeline atomic: either the contact, case, and message
   all commit together, or none do.
"""
