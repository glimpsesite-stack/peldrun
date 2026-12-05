# backend/omweb/automation/application/automations/__init__.py

"""Automation definition use cases.

Five verbs, mapping to HANDOFF §11.4's automation CRUD surface:

  * ``create.create_automation``   -- persist a new automation.
  * ``update.update_automation``   -- partial update under optimistic
                                       concurrency.
  * ``validate.validate_automation`` -- dry-run validation against the
                                       workflow tables + scope rules;
                                       no writes.
  * ``activate.set_automation_status`` -- transition status via the
                                          validated state machine.
                                          Convenience wrappers
                                          ``activate_automation``,
                                          ``pause_automation``,
                                          ``disable_automation`` are
                                          exported from the same module.

Design notes:

1. **Repository commits internally.**

   ``SqlAutomationRepository.add`` / ``update`` / ``soft_delete`` all
   call ``commit()`` before returning (unlike the newer
   ``support_repo`` / ``connector_repo`` which are flush-only). Use
   cases therefore do NOT manage the transaction boundary -- they
   just call the repository method. The router can safely open a
   session, call the use case, and exit.

2. **Scope is immutable after creation.**

   ``update_automation`` rejects any attempt to change
   ``scope_type`` or ``project_id``. Changing scope would invalidate
   query indexes (``list_for_project`` vs ``list_global``) and the
   audit trail of past runs. If a caller genuinely needs a
   different-scope automation, they soft-delete and create a new
   one. This is documented at the call site, not silently enforced
   by the DB.

3. **No ``add_version`` in Phase 12.6.**

   The port docstring references ``add_version`` but neither the
   protocol nor the adapter implements it. Version snapshot rows
   (``automation_versions``) are a Phase 13+ concern (version
   browsing UI). Creating a run captures the workflow_version as an
   integer field on ``runs``; that is sufficient for reproducibility.

4. **``validate`` takes a ``WorkflowLoader``, not a ``session``.**

   This keeps the use case testable without a DB. The router
   provides an ORM-backed loader (the same one ``RunWorker`` uses),
   so validation sees the real workflow_versions table.
"""
