# backend/omweb/automation/application/tasks/__init__.py

"""Use cases for Tasks integration.

Two verbs, matching HANDOFF §11.4's minimal surface:

  * ``create_task.create_task``  -- idempotent creation with
    ``actor`` and ``idempotency_key`` stamped for audit.
  * ``update_status.update_task_status`` -- validated status
    transition with the same audit contract.

Deliberately absent (deferred):

  * ``add_comment``  -- TaskManager has no comment API; Phase 15.
  * ``link_case``    -- captured via task metadata today; Phase 15
                        introduces ``case_links`` when the UI needs
                        it.

Both use cases take a ``ProjectTaskPort`` (not a concrete adapter)
so tests substitute an in-memory fake without touching
``omweb.projects.task_manager``. The production adapter is wired
in ``adapters/project/tasks_adapter.py``.
"""
