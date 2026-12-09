# backend/omweb/main.py
"""
PELDRUN Web FastAPI Application Entrypoint.

Initializes middleware, static files, and canonical REST routers:
- /api/chats
- /api/run
- /api/status
- /api/config
- /api/search (Dedicated Search Orchestration, Providers & Telemetry API)
- /api/files
- /api/mcp
- /api/setup
- /api/storage
- /api/store
- /api/store/tools/bundles (Tool Bundles Subsystem)
- /api/store/providers (Provider Packages Subsystem — M9)
- /api/telemetry (P1-03D Canonical Analytics & Metering APIs)
- /api/source-control (Source Control Integration: providers,
  repositories, workspaces, approvals, operations, audit)
- /api/resource-monitor (PELDRUN Resource Monitor & Hardware Telemetry API)
- /api/catalog (Model Capability Catalog — LiteLLM + HuggingFace +
  cached provider_live facts, resolved via capability_resolver)

Lifespan management:
    The application installs a FastAPI lifespan context manager that:
    1. Initializes and shuts down the ResourceMonitorService.
    2. Gracefully closes the shared BrowserSessionManager on shutdown.
    This is critical on Windows, where lingering Chromium processes can
    prevent Uvicorn from exiting and cause the event loop to hang after
    browser_interactive runs.
"""

from __future__ import annotations

# =====================================================================
# MUST be the very first executable statement in this module.
# Forces UTF-8 encoding on stdout/stderr and all logging handlers so
# that non-ASCII content returned by providers (Jina, SearXNG, Google,
# Yandex, Brave) never raises UnicodeEncodeError on Windows consoles.
# See omweb/_unicode_setup.py for the full rationale.
# =====================================================================
from omweb._unicode_setup import install_utf8_console
install_utf8_console()

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from omweb.config import STORAGE_ROOT
from omweb.automation.api.v1.router import router as automation_router
from omweb.automation.shared.db.session import (
    create_database,
    dispose_database,
)
from omweb.automation.shared.paths import AutomationPaths
from integrations.source_control.providers import register_builtin_providers

# Register built-in Git providers globally on startup
register_builtin_providers()
from omweb.routers import (
    catalog_rtr,
    chats,
    config_rtr,
    files,
    generated_media_rtr,
    generative_ui_rtr,
    image_proxy_rtr,
    mcp,
    mcp_auth,
    memory_rtr,
    project_knowledge,
    projects,
    resource_monitor,
    run,
    runtime_settings_rtr,
    search_rtr,
    setup,
    skills as skills_rtr,
    source_control,
    status,
    storage,
    store_rtr,
    system as system_rtr,
    telemetry,
)

# Memory Platform -- CRUD router (mounted at /api/memory AFTER
# memory_rtr.router; see the include comment below for ordering).
from omweb.memory.api.memory_crud import router as memory_crud
from omweb.memory.api import memory_agentic

# Phase 4: periodic auto-batch scheduler.
#
# Imported at module level (not lazily inside lifespan) because
# ``BatchScheduler`` itself has no runtime dependency on
# ``MemoryService`` -- it only holds a TYPE_CHECKING import, so
# the module loads without touching the memory service tree.
# Importing at the top lets the lifespan hook reference the
# class once, in block 0e below, without an inline import.
from omweb.memory.jobs.batch_scheduler import BatchScheduler

# Tool Bundles Subsystem router
from omweb.routers.store import bundles as store_bundles
# Extension Catalog Subsystem router (Store -> Extensions -> Catalog).
from omweb.routers.store import extensions as store_extensions
# Provider Packages Subsystem router (M9 administrative layer).
#
# Exposes /api/store/providers/* — list, upload, catalog, enable,
# disable, activate, uninstall, health. The router itself is stateless;
# all lifecycle state lives in storage/store/providers/.
from omweb.routers.store import providers as store_providers

# Attach the bundle manager to the tool registry so installed bundles
# are discoverable by the agent runtime.
from omweb.routers.store.bundles import get_bundle_manager
from omweb.tools.registry import tool_registry as _tool_registry

_tool_registry.set_bundle_manager(get_bundle_manager())

logger = logging.getLogger("omweb.main")


# ---------------------------------------------------------------------------
# Lifespan: graceful shutdown of shared subsystems
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan context.

    On startup:
        Initializes database migrations, environment discovery snapshot,
        and starts the adaptive sampling scheduler for Resource Monitor.

    On shutdown (ordered so orphaned subprocesses cannot block the event loop):
        1. Terminate active MCP subprocesses (Node / Python children).
        2. Conclude the Resource Monitor session and flush sample buffers.
        3. Gracefully terminate the shared BrowserSessionManager.
    """
    # 0. Reconcile persisted session state with the live run registry.
    #
    # Any session left in a non-terminal state (running, paused, starting,
    # ...) by a crashed or interrupted previous process is promoted to
    # "interrupted" so the frontend reports an accurate state and no
    # phantom spinner is displayed in the sidebar or history views.
    #
    # This runs FIRST — before any subsystem — because:
    #   * It is the fastest operation in the startup sequence (JSON file
    #     scan only; no network, no subprocesses).
    #   * It must complete even if a later subsystem fails to start, so
    #     the user never observes a stale "running" state after a crash.
    #
    # See docs/state-contracts.md §7.3 for the full policy.
    #
    # Multi-worker note: this recovery assumes a single-process backend.
    # In a multi-worker deployment each worker would see an empty
    # ACTIVE_JOB_TASKS at startup and would therefore mark sessions that
    # are actually owned by OTHER workers as "interrupted". The current
    # deployment model is single-process (uvicorn default), so this is
    # safe. A future multi-worker refactor must move the live-run
    # registry to a shared store (Redis / disk lockfile) before enabling
    # more than one worker.
    try:
        from omweb.services.recovery import recover_orphaned_sessions

        # [P0-6 FIX — Await the now-async recovery sweep]
        #
        # ``recover_orphaned_sessions`` became an ``async def`` when
        # the RecoveryManager wiring landed (P0 Item 6). Calling it
        # without ``await`` returns a coroutine that never runs and
        # produces a ``RuntimeWarning: coroutine was never awaited``
        # at GC time — the sweep would silently never execute, so
        # every orphaned run would remain in its stale ``running``
        # state forever. The ``await`` is load-bearing.
        #
        # The sweep now consults ``RecoveryManager.plan_resume`` for
        # every orphan and reports the count of runs that are
        # genuinely resumable, so the log line distinguishes
        # "recovered to interrupted, nothing to resume" from
        # "recovered to interrupted, N runs ready for /resume".
        _recovery_report = await recover_orphaned_sessions()
        _resumable_count = int(
            _recovery_report.get("resumable_count", 0)
        )
        if _recovery_report.get("interrupted"):
            logger.warning(
                "Session recovery: promoted %d orphaned session(s) "
                "out of %d scanned (%d resumable via POST /resume); "
                "previous process likely crashed or was forcibly "
                "terminated.",
                _recovery_report["interrupted"],
                _recovery_report["scanned"],
                _resumable_count,
            )
        elif _recovery_report.get("skipped_unreadable") or _recovery_report.get(
            "errors"
        ):
            logger.warning(
                "Session recovery completed with warnings: scanned=%d "
                "unreadable=%d errors=%d",
                _recovery_report["scanned"],
                _recovery_report.get("skipped_unreadable", 0),
                len(_recovery_report.get("errors", [])),
            )
        else:
            logger.info(
                "Session recovery clean: %d session(s) scanned, no orphans.",
                _recovery_report["scanned"],
            )
    except Exception as _rec_err:
        # A recovery failure must never block startup. The next restart
        # will retry the same scan; nothing is lost by skipping.
        logger.warning(
            "Session recovery skipped due to error: %s",
            _rec_err,
            exc_info=True,
        )

    # 0b. Initialize the Memory Subsystem (P1.7).
    #
    # Runs EARLY -- before any handler that might call
    # ``get_memory_service()`` (the dispatcher, the engines, the
    # memory tools, the memory API). The service itself degrades
    # gracefully on failure: a provider initialization error inside
    # ``MemoryService.ainitialize`` falls back to a null provider,
    # so the service stays "initialized" and every ``retrieve``
    # returns an empty context. Startup cannot be blocked by a
    # broken settings file or a missing FTS5 build.
    #
    # ``initialize_memory_service`` takes optional ``db_path`` /
    # ``settings_path`` overrides. Production uses the canonical
    # storage-root locations; tests inject temp paths through the
    # ``set_memory_service_for_tests`` hook instead.
    try:
        from omweb.memory import initialize_memory_service

        await initialize_memory_service()
        logger.info("MemoryService initialized cleanly on startup.")
    except Exception as exc:
        logger.warning(
            "MemoryService initialization failed on startup "
            "(memory will be unavailable until restart): %s",
            exc,
            exc_info=True,
        )

    # 0c. Start the Memory Extraction Worker (Phase 1-C).
    #
    # Runs AFTER `initialize_memory_service()` because the worker
    # depends on the extraction pipeline components the service
    # constructed during its own init (outbox, scanner, router,
    # orchestrator). When extraction is disabled in settings -- or
    # the memory provider is not sqlite_fts -- the service never
    # builds those components, so `start_extraction_worker()`
    # returns False and this block is a no-op.
    #
    # Ordering within the block is load-bearing:
    #
    #   1. `recover_extractions()` FIRST. It re-enqueues sessions
    #      that completed during a previous crash but were never
    #      extracted. Doing this BEFORE the worker starts guarantees
    #      that recovered work is queued before the worker begins
    #      its claim loop, so FIFO ordering is preserved across
    #      restarts.
    #
    #   2. `start_extraction_worker()` SECOND. The worker refuses
    #      to start when no real LLM transport was supplied via
    #      `transport_provider` -- this is the Phase 1-C graceful
    #      degradation: jobs may be enqueued and inspected (Batch
    #      UI, tests, diagnostics) but no LLM call is ever
    #      attempted with the default stub transport.
    #
    # Failure handling: any exception here is logged at WARNING
    # and NEVER blocks startup. The memory subsystem degrades to
    # "extraction unavailable" without affecting any other service
    # -- the P1 regression requirement (T1) is that the app must
    # boot cleanly even when extraction is broken.
    try:
        from omweb.memory import get_memory_service

        _mem_svc = get_memory_service()
        if _mem_svc is not None and _mem_svc.extraction_enabled:
            _recovered_jobs = await _mem_svc.recover_extractions()
            if _recovered_jobs:
                logger.info(
                    "Memory extraction recovery: re-enqueued %d "
                    "job(s) for completed sessions with pending "
                    "turns.",
                    _recovered_jobs,
                )
            _worker_started = await _mem_svc.start_extraction_worker()
            if _worker_started:
                logger.info(
                    "MemoryExtractionWorker started; extraction "
                    "will process queued jobs in the background "
                    "using the configured LLM provider."
                )
            else:
                logger.warning(
                    "MemoryExtractionWorker NOT started. This is "
                    "expected ONLY when transport_provider was "
                    "explicitly set to return None (opt-out). In "
                    "all other cases, check the log above for a "
                    "gateway initialization error. Jobs may still "
                    "be enqueued; they will remain pending until "
                    "the worker starts."
                )
        else:
            logger.debug(
                "Memory extraction pipeline disabled; worker "
                "startup skipped."
            )
    except Exception as exc:
        logger.warning(
            "Memory extraction worker startup failed "
            "(non-fatal; extraction unavailable): %s",
            exc,
            exc_info=True,
        )

    # 0d. Start the Embedding Worker (Phase 4).
    #
    # Runs AFTER `start_extraction_worker()` for two reasons:
    #
    #   1. **Schema warm-up.** The extraction pipeline opens the
    #      ``SqliteMemoryRepository`` first, which triggers the
    #      lazy ``apply_schema`` on its first connection. By the
    #      time the embedding pipeline opens its own
    #      ``SqliteMemoryRepository`` instance, the schema
    #      (memories + FTS + memory_embeddings + memory_vectors
    #      tables) is guaranteed to exist. This ordering is not
    #      strictly required -- both repositories apply the
    #      schema lazily and idempotently -- but it produces a
    #      cleaner startup log and eliminates one class of
    #      first-request cold-start weirdness.
    #
    #   2. **Independent failure domains.** If extraction startup
    #      fails, the embedding worker can still start (and vice
    #      versa). Each is wrapped in its own try/except so one
    #      broken subsystem cannot disable the other.
    #
    # The embedding worker is CREATED during
    # ``MemoryService.ainitialize()`` (via ``_initialize_embedding``)
    # ONLY when:
    #
    #   * ``settings.embedding.enabled == True``,
    #   * ``settings.embedding.model_key`` is a non-empty string,
    #   * memory mode permits writes,
    #   * the memory provider is ``sqlite_fts``.
    #
    # When those preconditions are not met, ``embedding_enabled``
    # is ``False`` and this block is a cheap no-op that logs at
    # DEBUG. The typical deployment (embedding not yet enabled)
    # pays zero cost here.
    #
    # Failure handling: any exception is logged at WARNING and
    # NEVER blocks startup. The memory subsystem degrades to
    # "embedding unavailable" without affecting retrieval,
    # extraction, or any other service -- jobs enqueued by
    # ``POST /api/memory/reindex`` will simply remain in
    # ``pending`` status until the operator fixes the
    # configuration and restarts.
    try:
        from omweb.memory import get_memory_service

        _emb_svc = get_memory_service()
        if _emb_svc is not None and _emb_svc.embedding_enabled:
            _emb_started = await _emb_svc.start_embedding_worker()
            if _emb_started:
                logger.info(
                    "EmbeddingWorker started; queued embedding "
                    "jobs (if any) will be processed in the "
                    "background using the configured embedding "
                    "model."
                )
            else:
                logger.warning(
                    "EmbeddingWorker NOT started despite the "
                    "pipeline being initialized. Check the "
                    "preceding log lines for the specific "
                    "failure. Embedding jobs will remain in "
                    "'pending' status until the worker starts."
                )
        else:
            logger.debug(
                "Memory embedding pipeline disabled; worker "
                "startup skipped."
            )
    except Exception as exc:
        logger.warning(
            "Memory embedding worker startup failed "
            "(non-fatal; embedding unavailable): %s",
            exc,
            exc_info=True,
        )

    # 0e. Start the Batch Scheduler (Phase 4).
    #
    # Runs AFTER the extraction worker (0c) and the embedding
    # worker (0d) because it depends on components BOTH of those
    # blocks may have created:
    #
    #   * ``batch_service`` (from the extraction pipeline, block
    #     0c) -- the scheduler calls
    #     ``batch_service.create_batch`` and
    #     ``batch_service.list_batches``. If extraction is
    #     disabled, ``batch_service is None`` and the scheduler
    #     reads that state via ``_read_schedule_hours``,
    #     returning None and idling. That is the CORRECT
    #     degraded behavior -- no crash, no spurious work.
    #
    #   * ``settings.ai.batch_auto_schedule_hours`` -- read from
    #     the current settings on every tick, so a settings
    #     change via PATCH /api/memory/settings takes effect
    #     within 60 seconds WITHOUT a restart. The scheduler
    #     does not cache the value.
    #
    # Scheduling behavior summary:
    #
    #   * ``batch_enabled=False`` -> scheduler idles (60s polls).
    #   * ``batch_auto_schedule_hours=None`` -> scheduler idles
    #     until the operator sets a value.
    #   * ``batch_auto_schedule_hours=N`` -> waits N hours
    #     (interruptible in 60s slices), then creates a batch
    #     IF no other batch is RUNNING or PAUSED.
    #
    # Failure handling: any exception here is logged at WARNING
    # and NEVER blocks startup. ``_batch_scheduler`` is
    # explicitly set to None BEFORE the try so the shutdown
    # block below can always check ``is not None`` without a
    # ``NameError`` on partial-init failure.
    _batch_scheduler: Optional[BatchScheduler] = None
    try:
        _sched_svc = get_memory_service()
        if _sched_svc is not None:
            _batch_scheduler = BatchScheduler(_sched_svc)
            await _batch_scheduler.start()
            logger.info(
                "BatchScheduler started (poll_interval=60s); "
                "auto-batch will run when "
                "`batch_auto_schedule_hours` is set in the AI "
                "settings. This is a no-op until then."
            )
        else:
            logger.debug(
                "BatchScheduler: memory service unavailable; "
                "scheduler not started."
            )
    except Exception as exc:
        logger.warning(
            "Batch scheduler startup failed (non-fatal; "
            "auto-batch unavailable until restart): %s",
            exc,
            exc_info=True,
        )
        _batch_scheduler = None

    # 0f. Automation Platform bootstrap (Phase 1).
    #
    # Performs three things in this exact order:
    #
    #   1. Resolve automation paths from the central STORAGE_ROOT
    #      (see omweb.config). The automation module NEVER guesses
    #      where PELDRUN stores data — it accepts a root as input.
    #
    #   2. Run Alembic migrations on automation.db. This is the ONLY
    #      place migrations run in production. The upgrade is wrapped
    #      in asyncio.to_thread because the Alembic command API is
    #      synchronous; running it inline would block the event loop
    #      for the migration duration (50–150ms on a warm disk, but
    #      potentially seconds on a cold first boot).
    #
    #   3. Build the AsyncEngine + session factory and stash them on
    #      `app.state.automation_db`. The readiness endpoint reads
    #      this handle; later phases (workers, API handlers) will
    #      retrieve the same object via `request.app.state`.
    #
    # Why after block 0e? The automation module has no dependency on
    # the memory batch scheduler, extraction worker, or embedding
    # worker. Placing its bootstrap after them keeps the memory
    # subsystem's "did I initialize successfully?" log lines
    # adjacent to one another for readability.
    #
    # Failure handling: a bootstrap failure MUST NOT block the
    # backend. Per plan §1.4 rule 7: "فشل Automation لا يوقف
    # Chat/Agent". We log at ERROR, leave `app.state.automation_db`
    # at None, and continue. The readiness endpoint already handles
    # the missing state (returns 503 with `database_not_initialized`),
    # so the UI can surface a proper message without any 500s.
    try:
        _automation_paths = AutomationPaths.resolve(STORAGE_ROOT)
        _automation_paths.ensure_directories()

        _automation_db = create_database(_automation_paths.db_path)

        # Run migrations synchronously in a worker thread.
        # `alembic.command.upgrade` is sync; wrapping it in
        # to_thread avoids blocking the event loop.
        import alembic.command as _alembic_command
        import alembic.config as _alembic_config
        import os as _os_mig
        from pathlib import Path as _Path

        _alembic_ini = (
            _Path(__file__).resolve().parent / "automation" / "alembic.ini"
        )

        def _run_automation_migrations() -> None:
            cfg = _alembic_config.Config(str(_alembic_ini))

            # CRITICAL: tell migrations/env.py to NOT call fileConfig().
            #
            # `fileConfig` (from logging.config) swaps the root logger
            # AND — with its default disable_existing_loggers=True —
            # disables every already-installed logger, including
            # uvicorn's access logger and omweb.main's logger. If we
            # let it run here, the backend loses:
            #   * "Application startup complete" / "shutdown complete"
            #   * uvicorn access logs ("GET /api/... 200 OK")
            #   * every subsystem's "initialized cleanly" line
            # exactly once per process lifetime — which is precisely
            # the symptom operators report as "the console went silent".
            #
            # Passing configure_logger=False keeps the parent process's
            # logging topology untouched while still letting Alembic
            # do everything else (SCRIPT directory, autogenerate,
            # batching, offline SQL).
            cfg.attributes["configure_logger"] = False

            # Override the URL explicitly — Alembic env.py honors
            # AUTOMATION_DB_PATH when set, but we already know the
            # exact path here and want to avoid a second resolution.
            _prev = _os_mig.environ.get("AUTOMATION_DB_PATH")
            _os_mig.environ["AUTOMATION_DB_PATH"] = str(
                _automation_paths.db_path
            )
            try:
                _alembic_command.upgrade(cfg, "head")
            finally:
                if _prev is None:
                    _os_mig.environ.pop("AUTOMATION_DB_PATH", None)
                else:
                    _os_mig.environ["AUTOMATION_DB_PATH"] = _prev

        await asyncio.to_thread(_run_automation_migrations)

        app.state.automation_db = _automation_db
        app.state.automation_paths = _automation_paths

        # --- Phase 10: connector runtime + channels + outbox worker ---
        #
        # The outbox worker runs as a long-lived background task
        # within the backend's event loop. It polls the outbox
        # table for pending items and delivers them via the
        # channel adapters, which forward to the connector
        # process over JSON-RPC.
        #
        # Failure isolation: a broken connector channel (e.g.
        # Telegram API down) does NOT crash the backend -- the
        # worker's per-item error handling transitions the item
        # to retry/dead/uncertain and moves on. The startup
        # block only fails when the wiring itself is malformed
        # (an import error, a missing class), which is a
        # programming bug worth surfacing immediately.
        from omweb.automation.adapters.connector_runtime.subprocess_runtime import (
            SubprocessRuntime,
        )
        from omweb.automation.adapters.channels.telegram import (
            TelegramChannel,
        )
        from omweb.automation.adapters.channels.email import (
            EmailChannel,
        )
        from omweb.automation.adapters.channels.max import (
            MaxChannel,
        )
        from omweb.automation.connectors.supervisor import (
            ConnectorSupervisor,
        )
        from omweb.automation.workers.outbox_worker import OutboxWorker
        from omweb.automation.adapters.persistence.repositories.connector_repo import (
            SqlConnectorRepository,
        )
        from omweb.automation.connectors.package_manager import (
            bootstrap_bundled_packages,
        )
        from omweb.automation.shared.clock import SystemClock, to_iso

        # --- Seed bundled connector packages into the DB ---
        #
        # This MUST run before we hydrate permission grants below,
        # because the grants are keyed by ``package_key`` and a
        # bundled package has no grants until its row exists.
        #
        # Without this block, ``GET /connectors`` returns an empty
        # list even though ``bundled/telegram/manifest.json`` and
        # ``bundled/email/manifest.json`` exist on disk: the API
        # reads from ``connector_packages`` (DB), not from the
        # filesystem. The registry has always been able to see the
        # files; what was missing was this translation step.
        #
        # Failure handling: a seed failure logs at ERROR (this is
        # a visible functional regression — the UI would show
        # zero connectors) but does NOT abort the automation
        # platform bootstrap. The rest of block 0f can still run,
        # and an operator who fixes the DB manually will see the
        # packages reappear on the next restart without any other
        # intervention.
        try:
            _seed_result = await bootstrap_bundled_packages(
                session_factory=_automation_db.session_factory,
                packages_root=_automation_paths.connector_packages_dir,
                now_iso=to_iso(SystemClock().now()),
            )
            if _seed_result.inserted or _seed_result.updated:
                logger.info(
                    "Bundled connector packages seeded: "
                    "inserted=%d, updated=%d, skipped=%d",
                    _seed_result.inserted,
                    _seed_result.updated,
                    _seed_result.skipped,
                )
            else:
                logger.debug(
                    "Bundled connector packages already seeded "
                    "(inserted=0, updated=0, skipped=%d).",
                    _seed_result.skipped,
                )
        except Exception as _seed_err:
            logger.error(
                "Bundled connector package seeding failed. "
                "/connectors will return an empty list until "
                "this is fixed. Error: %s",
                _seed_err,
                exc_info=True,
            )

        _connector_runtime = SubprocessRuntime()

        # Hydrate the supervisor's permission grants from the DB
        # BEFORE construction. Failures fall back to an empty dict --
        # fail-closed, matching the supervisor's default. A missing
        # migration (pre-Phase-11.1 DB) surfaces here as a WARNING,
        # not a crash: the operator will see PermissionDenied when
        # they try to start a connector, which is the correct signal
        # to run the migration and re-grant.
        _initial_grants: dict[str, dict[str, bool]] = {}
        try:
            async with _automation_db.session_factory() as _perm_sess:
                _perm_repo = SqlConnectorRepository(_perm_sess)
                _initial_grants = (
                    await _perm_repo.load_all_package_permissions()
                )
            if _initial_grants:
                logger.info(
                    "Loaded connector permission grants for %d "
                    "package(s) from DB.",
                    len(_initial_grants),
                )
        except Exception as _perm_err:
            logger.warning(
                "Failed to load connector permission grants from "
                "DB; every package starts unapproved until the "
                "operator re-grants. Error: %s",
                _perm_err,
            )

        _connector_supervisor = ConnectorSupervisor(
            runtime=_connector_runtime,
            approved_permissions=_initial_grants,
        )

        async def _resolve_package(
            connection_id: str,
        ) -> tuple[str, str]:
            """Map a connection_id to (package_key, version)."""
            async with _automation_db.session_factory() as _sess:
                _repo = SqlConnectorRepository(_sess)
                _conn = await _repo.get_connection(connection_id)
                if _conn is None:
                    raise ValueError(
                        f"connection {connection_id} not found"
                    )
                _pkg = await _repo.get_package(_conn.package_id)
                if _pkg is None:
                    raise ValueError(
                        f"package {_conn.package_id} not found"
                    )
                return _pkg.package_key, _pkg.version

        _telegram_channel = TelegramChannel(
            runtime=_connector_runtime,
            package_resolver=_resolve_package,
        )
        _email_channel = EmailChannel(
            runtime=_connector_runtime,
            package_resolver=_resolve_package,
        )

        _max_channel = MaxChannel(
            runtime=_connector_runtime,
            package_resolver=_resolve_package,
        )

        def _resolve_channel(kind: str):
            """Map a channel_kind to its ChannelPort instance."""
            if kind == "telegram":
                return _telegram_channel
            if kind == "email":
                return _email_channel
            if kind == "max":
                return _max_channel
            raise ValueError(f"unknown channel_kind: {kind}")

        _outbox_worker = OutboxWorker(
            db_config=_automation_db,
            worker_id="outbox-worker-main",
            channel_resolver=_resolve_channel,
        )

        from omweb.automation.workers.inbox_worker import (
            InboxWorker,
        )
        _inbox_worker = InboxWorker(
            db_config=_automation_db,
            worker_id="inbox-worker-main",
        )

        from omweb.automation.workers.scheduler_worker import (
            SchedulerWorker,
        )
        _scheduler_worker = SchedulerWorker(
            db_config=_automation_db,
            worker_id="scheduler-worker-main",
        )

        # --- P0-1: KnowledgeWorker bootstrap ---
        #
        # Re-indexes every project's knowledge folder on a
        # 30-minute interval. Without this worker, uploading a
        # file to ``/api/projects/{id}/knowledge`` has NO effect
        # on ``/api/automation`` knowledge-search calls: the file
        # is on disk but never enters the FTS/hybrid index.
        #
        # Ordering: the worker runs its FIRST pass immediately on
        # start (see design note 6 in knowledge_worker.py), so a
        # freshly-uploaded file is searchable within seconds, not
        # 30 minutes.
        #
        # Failure handling: the worker NEVER crashes the loop --
        # per-project failures are logged and skipped. A broken
        # project_provider logs once per pass. Global failure
        # modes (DB lock, disk full) surface as per-project
        # errors, not a crashed task.
        from omweb.automation.workers.knowledge_worker import (
            KnowledgeWorker,
        )
        from omweb.project_manager import project_manager as _pm

        async def _list_project_ids_for_knowledge() -> list[str]:
            """Enumerate project IDs for the knowledge indexer.

            Primary source: ``project_manager.list_projects()``
            when that API exists (normal builds). Fallback: scan
            ``STORAGE_ROOT/projects/`` -- that is the CANONICAL
            storage layout that ``routers.projects`` itself
            relies on, so the fallback cannot miss a project
            that has ever been created.

            External workspaces ARE included: ``project_manager``
            always creates ``STORAGE_ROOT/projects/<id>/`` even
            when ``workspace_type='external'`` -- only the
            workspace FILES live elsewhere, not the project
            metadata folder.
            """
            # Preferred path -- public listing API.
            try:
                lister = getattr(_pm, "list_projects", None)
                if callable(lister):
                    result = lister()
                    if asyncio.iscoroutine(result):
                        result = await result
                    if isinstance(result, list):
                        ids: list[str] = []
                        for entry in result:
                            if isinstance(entry, dict):
                                pid = entry.get("id")
                            else:
                                pid = getattr(entry, "id", None)
                            if (
                                isinstance(pid, str)
                                and pid.strip()
                            ):
                                ids.append(pid)
                        return ids
            except Exception as exc:
                logger.warning(
                    "KnowledgeWorker: project_manager."
                    "list_projects() failed (%s); falling "
                    "back to filesystem scan.",
                    exc,
                )

            # Fallback -- canonical directory layout.
            projects_root = STORAGE_ROOT / "projects"
            if not projects_root.is_dir():
                return []
            return sorted(
                child.name
                for child in projects_root.iterdir()
                if child.is_dir()
                and not child.name.startswith(".")
            )

        def _resolve_project_workspace_for_knowledge(
            project_id: str,
        ) -> Path:
            """Resolve the workspace path for ``project_id``.

            Mirrors ``routers.projects._get_project_workspace_path``
            but WITHOUT FastAPI exceptions -- the worker catches
            any ``FileNotFoundError``/``ValueError`` per project
            and continues with the next one (see knowledge_worker
            design note 1).

            For ``workspace_type='external'`` the configured
            absolute path is returned. For ``'internal'`` the
            canonical ``STORAGE_ROOT/projects/<id>/workspace``
            directory is returned.
            """
            project = _pm.get_project(project_id)
            if not isinstance(project, dict):
                raise FileNotFoundError(
                    f"Project not found: {project_id}"
                )
            workspace_type = str(
                project.get("workspace_type") or "internal"
            ).strip().lower()
            if workspace_type == "internal":
                return (
                    STORAGE_ROOT
                    / "projects"
                    / project_id
                    / "workspace"
                )
            if workspace_type == "external":
                configured = project.get("workspace_path")
                if (
                    not isinstance(configured, str)
                    or not configured.strip()
                ):
                    raise FileNotFoundError(
                        f"External workspace path is not "
                        f"configured for project {project_id!r}."
                    )
                return Path(configured).expanduser().resolve()
            raise ValueError(
                f"Invalid workspace_type for project "
                f"{project_id!r}: {workspace_type!r}"
            )

        _knowledge_worker = KnowledgeWorker(
            db_config=_automation_db,
            worker_id="knowledge-worker-main",
            project_provider=_list_project_ids_for_knowledge,
            workspace_resolver=_resolve_project_workspace_for_knowledge,
        )

        from omweb.automation.workers.run_worker import RunWorker
        from omweb.automation.application.nodes.catalog import NodeCatalog
        from omweb.automation.application.nodes.runtime_catalog import (
            set_runtime_catalog,
        )
        from omweb.automation.builtins.core import register_builtin_nodes

        # Build the process-wide Node Catalog. This is the single
        # source of truth for "what node types exist". The Graph
        # Compiler resolves definitions against it; the Graph
        # Executor resolves executors against it. Registration
        # happens ONCE, here, before the worker starts.
        _node_catalog = NodeCatalog()
        register_builtin_nodes(_node_catalog)

        # Register integration nodes (HTTP, and later Telegram /
        # Email / AI). Each integration package exposes a
        # ``register_<vendor>_nodes(catalog)`` function. Call them
        # after built-in nodes so the log reflects the actual
        # registration order.
        from omweb.automation.builtins.integrations.ai import (
            register_ai_nodes,
        )
        from omweb.automation.builtins.integrations.email import (
            register_email_nodes,
        )
        from omweb.automation.builtins.integrations.http import (
            register_http_nodes,
        )
        from omweb.automation.builtins.integrations.telegram import (
            register_telegram_nodes,
        )
        from omweb.automation.builtins.integrations.agent import (
            register_agent_nodes,
        )
        from omweb.automation.builtins.integrations.web_search import (
            register_web_search_nodes,
        )
        from omweb.automation.builtins.integrations.tools_provider import (
            register_tools_provider_nodes,
        )
        from omweb.automation.builtins.integrations.skills_provider import (
            register_skills_provider_nodes,
        )
        from omweb.automation.builtins.integrations.mcp_provider import (
            register_mcp_provider_nodes,
        )
        from omweb.automation.builtins.integrations.knowledge_search import (
            register_knowledge_search_nodes,
        )
        from omweb.automation.builtins.integrations.tasks_list import (
            register_tasks_list_nodes,
        )
        from omweb.automation.builtins.integrations.notebook import (
            register_notebook_list_nodes,
            register_notebook_read_nodes,
        )
        from omweb.automation.builtins.integrations.memory_read import (
            register_memory_read_nodes,
        )
        from omweb.automation.builtins.integrations.max import (
            register_max_nodes,
        )
        register_http_nodes(_node_catalog)
        register_telegram_nodes(_node_catalog)
        register_email_nodes(_node_catalog)
        register_ai_nodes(_node_catalog)
        register_agent_nodes(_node_catalog)
        register_web_search_nodes(_node_catalog)
        register_tools_provider_nodes(_node_catalog)
        register_skills_provider_nodes(_node_catalog)
        register_mcp_provider_nodes(_node_catalog)
        register_knowledge_search_nodes(_node_catalog)
        register_tasks_list_nodes(_node_catalog)
        register_notebook_list_nodes(_node_catalog)
        register_notebook_read_nodes(_node_catalog)
        register_memory_read_nodes(_node_catalog)
        register_max_nodes(_node_catalog)

        # Expose the catalog as a process-wide singleton so the V2
        # API endpoints (/api/automation/v2/nodes, .../workflows)
        # can reach it via FastAPI's dependency injection instead
        # of app.state plumbing. The V2 RunWorker (below) receives
        # the same object via its constructor parameter.
        set_runtime_catalog(_node_catalog)

        logger.info(
            "Node catalog initialized: %d node definition(s) "
            "registered.",
            len(_node_catalog),
        )

        # --- RunWorker with per-run dispatcher factory ---
        #
        # Every run belongs to a different automation, and every
        # automation has its own model, policies, and scope. The
        # dispatcher MUST therefore be built per run -- a shared
        # dispatcher would leak the first automation's configuration
        # into every subsequent run (wrong model, wrong policies,
        # wrong automation_id on ActionRequests).
        #
        # The factory below is invoked from ``RunWorker.run_once``
        # AFTER the worker has leased a run and loaded BOTH the run
        # and its parent automation from the database. The worker
        # passes its CURRENT AsyncSession -- so the broker and its
        # session-bound repositories share the worker's transaction
        # boundary. The worker owns commit/rollback; the factory
        # only constructs objects.
        #
        # What is shared and built ONCE here (safe: no per-run
        # state):
        #   * VaultResolver         -- stateless; reads models_vault.
        #   * OutboxDeliveryAdapter -- opens its own session per call.
        #
        # What is built PER RUN inside the factory:
        #   * PeldrunModelGateway   -- cheap, delegates to the vault.
        #   * PolicyBroker          -- holds the run's session-bound
        #                              repositories (approval, policy,
        #                              automation, budget).
        #   * StepDispatcher        -- embeds automation.id,
        #                              automation.model, and
        #                              automation.project_id.
        from omweb.automation.adapters.models.peldrun_model_gateway import (
            PeldrunModelGateway,
        )
        from omweb.automation.adapters.models.vault_resolver import (
            VaultResolver,
        )
        from omweb.automation.adapters.persistence.repositories.approval_repo import (
            SqlApprovalRepository,
        )
        from omweb.automation.adapters.persistence.repositories.automation_repo import (
            SqlAutomationRepository,
        )
        from omweb.automation.adapters.persistence.repositories.budget_repo import (
            SqlBudgetRepository,
        )
        from omweb.automation.adapters.persistence.repositories.policy_repo import (
            SqlPolicyRepository,
        )
        from omweb.automation.application.actions.broker import (
            PolicyBroker,
        )
        from omweb.automation.application.actions.session_bound_outbox_adapter import (
            SessionBoundOutboxAdapter,
        )
        from omweb.automation.application.workflows.step_dispatcher import (
            StepDispatcher,
        )

        _vault_resolver = VaultResolver()

        # --- Phase 3: PELDRUN agent adapter ---
        #
        # Runs the headless core agent loop (tool discovery,
        # multi-step reasoning) via ``core_executor.execute``.
        # The adapter deliberately bypasses ``PeldrunEngine.run()``
        # (see ``adapters/agents/peldrun_agent_adapter.py``) so
        # automation runs are isolated from chat/job/SSE state.
        #
        # Tool registry: the same one used by chat
        # (``omweb.tools.registry.tool_registry``), aliased at
        # module top as ``_tool_registry``.
        #
        # Failure handling: an ImportError here (e.g. broken
        # peldrun.core module) is logged but does NOT abort the
        # automation platform — the rest of the nodes still work.
        # ``agent.run`` nodes will fail at runtime with a clear
        # "missing_agent_runner" error if the adapter could not
        # be built.
        _agent_adapter = None
        try:
            from omweb.automation.adapters.agents.peldrun_agent_adapter import (
                PeldrunAgentAdapter,
            )
            _agent_adapter = PeldrunAgentAdapter(
                vault_resolver=_vault_resolver,
                tool_registry=_tool_registry,
            )
            logger.info(
                "Agent runtime adapter initialized "
                "(headless PELDRUN core)."
            )
        except Exception as _agent_err:
            logger.warning(
                "Agent runtime adapter initialization failed "
                "(agent.run nodes will fail until this is fixed): "
                "%s",
                _agent_err,
            )

        def _build_dispatcher_for_run(
            run,
            automation,
            session,
        ) -> StepDispatcher:
            """Build a StepDispatcher scoped to ``automation``.

            See ``DispatcherFactory`` in ``run_worker.py`` for the
            full contract. Called once per leased run, with the
            worker's current ``AsyncSession``. The returned
            dispatcher uses:

              * ``automation.model`` as the default AI model, so
                every AI_TASK resolves against the automation's
                actual provider/model pair (from the vault).
              * ``automation.id`` and ``automation.project_id`` on
                every ``ActionRequest``, so policies see the
                correct scope.
              * A real ``PolicyBroker`` backed by session-bound
                repositories, so policy rules are actually
                evaluated (no more "accept everything").
              * A ``SessionBoundOutboxAdapter`` bound to THIS
                worker's session, so outbox INSERTs run inside the
                same SQLite transaction as the step-run UPDATE.
                Opening a second connection here (as the old
                ``OutboxDeliveryAdapter`` did) causes
                ``database is locked`` errors on SQLite.
            """
            gateway = PeldrunModelGateway(_vault_resolver)
            broker = PolicyBroker(
                approval_port=SqlApprovalRepository(session),
                policy_repo=SqlPolicyRepository(session),
                automation_repo=SqlAutomationRepository(session),
                budget_port=SqlBudgetRepository(session),
            )
            delivery = SessionBoundOutboxAdapter(session)
            return StepDispatcher(
                model_gateway=gateway,
                default_model=automation.model,
                policy_broker=broker,
                automation_id=automation.id,
                project_id=automation.project_id,
                delivery_port=delivery,
            )

        # Build a per-run ExecutionServices factory for the V2
        # graph runtime. Reuses the same session-bound building
        # blocks as the V1 dispatcher factory (broker, delivery,
        # model gateway) so integration nodes see identical
        # automation-scoped services in both modes.
        #
        # P0-2 addition: project-scoped services (knowledge,
        # memory, project_context) are constructed here for
        # project-scope automations. Global-scope automations
        # receive None for all three; any project.* node they
        # run will fail with a clear ExecutionError at the
        # ``require_*()`` boundary, matching the plan's "global
        # refuses project nodes" rule.
        async def _build_services_for_run(
            run,
            automation,
            session,
        ):
            from omweb.automation.ports.execution_services import (
                ExecutionServices,
            )
            gateway = PeldrunModelGateway(_vault_resolver)
            broker = PolicyBroker(
                approval_port=SqlApprovalRepository(session),
                policy_repo=SqlPolicyRepository(session),
                automation_repo=SqlAutomationRepository(session),
                budget_port=SqlBudgetRepository(session),
            )
            delivery = SessionBoundOutboxAdapter(session)

            # P0-2: build project-scoped services conditionally.
            # The three adapters below are cheap to construct
            # (closures + lazy database handles) and are ONLY
            # created when the automation has a project_id.
            project_context = None
            memory_source = None

            if automation.project_id:
                from omweb.automation.adapters.project.knowledge_adapter import (
                    KnowledgeAdapter,
                )
                from omweb.automation.adapters.project.instructions_adapter import (
                    InstructionsAdapter,
                )
                from omweb.automation.adapters.project.tasks_adapter import (
                    build_tasks_adapter,
                )
                from omweb.automation.adapters.project.composite_project_context_adapter import (
                    CompositeProjectContextAdapter,
                )

                # Composite bound to THIS run's project_id. The
                # workspace resolver is the same one the
                # KnowledgeWorker uses, so both see an identical
                # filesystem view per project. The config loader
                # is project_manager.get_project -- the same
                # source routers.projects reads from -- so
                # instruction edits in the UI take effect on the
                # NEXT run without a restart.
                project_context = CompositeProjectContextAdapter(
                    project_id=automation.project_id,
                    knowledge=KnowledgeAdapter(
                        _resolve_project_workspace_for_knowledge,
                    ),
                    instructions=InstructionsAdapter(
                        config_loader=_pm.get_project,
                    ),
                    tasks=build_tasks_adapter(),
                )

                # MemorySourcePort -- attached only when the memory
                # service was initialized cleanly in lifespan
                # block 0b. If it failed there, memory_source
                # stays None and any memory.read node fails with
                # a clear ExecutionError at require_memory_source().
                try:
                    from omweb.memory import get_memory_service
                    from omweb.automation.adapters.project.memory_adapter import (
                        MemoryAdapter,
                    )
                    _mem_svc = get_memory_service()
                    if _mem_svc is not None:
                        memory_source = MemoryAdapter(_mem_svc)
                except Exception as exc:
                    logger.warning(
                        "Could not attach MemorySource to run "
                        "services (run=%s, project=%s): %s",
                        run.id,
                        automation.project_id,
                        exc,
                    )

            # Phase 4a: knowledge_source (KnowledgeSearchPort)
            # is now wired for project-scoped automations.
            #
            # The adapter wraps ``SqliteKnowledgeSearch`` (the
            # FTS5 implementation) using the SAME session the
            # graph executor holds. This gives
            # ``knowledge.search`` immediate visibility into
            # files indexed moments ago — no second connection,
            # no isolation surprise.
            #
            # Global automations receive ``None`` by design:
            # ``KnowledgeWorker`` indexes per-project, and the
            # plan (§C4) explicitly refuses knowledge reads on
            # global scope. The node's
            # ``require_project_scope()`` surfaces a clear error
            # if someone forgets to set ``project_id``.
            knowledge_source = None
            if automation.project_id:
                try:
                    from omweb.automation.adapters.knowledge.fts_knowledge_search_adapter import (
                        FtsKnowledgeSearchAdapter,
                    )
                    knowledge_source = FtsKnowledgeSearchAdapter(
                        session
                    )
                except Exception as _ks_err:
                    logger.warning(
                        "Could not build KnowledgeSearchAdapter "
                        "for run=%s project=%s: %s",
                        run.id,
                        automation.project_id,
                        _ks_err,
                    )

            # Phase 5: notebook source (list + read).
            #
            # Reads Markdown files from <workspace>/notebook/.
            # Uses the same workspace resolver as knowledge, so
            # notebooks and knowledge live under the same
            # project-relative tree.
            notebook_source = None
            if automation.project_id:
                try:
                    from omweb.automation.adapters.project.notebook_adapter import (
                        NotebookAdapter,
                    )
                    notebook_source = NotebookAdapter(
                        _resolve_project_workspace_for_knowledge
                    )
                except Exception as _nb_err:
                    logger.warning(
                        "Could not build NotebookAdapter for "
                        "run=%s project=%s: %s",
                        run.id,
                        automation.project_id,
                        _nb_err,
                    )

            return ExecutionServices(
                policy_broker=broker,
                delivery_port=delivery,
                model_gateway=gateway,
                automation_id=automation.id,
                project_id=automation.project_id,
                default_model=automation.model,
                project_context=project_context,
                memory_source=memory_source,
                knowledge_source=knowledge_source,
                notebook_source=notebook_source,
                # Phase 3: agent runtime is scope-independent —
                # available for both global and project automations.
                # ``None`` when the adapter failed to initialize;
                # agent.run nodes then raise a clear error at
                # require_agent_runner().
                agent_runner=_agent_adapter,
                # Phase 4: web.search (and future tool.* nodes)
                # need the platform tool registry to resolve
                # ``web_search`` via resolve_tool_runtime. Uses the
                # SAME singleton (_tool_registry == web_tool_registry
                # at module top) as chat, so web_search calls see
                # identical settings and provider routing.
                tool_registry=_tool_registry,
            )

        # --- P0-4: credential resolver ---
        #
        # Nodes that declare ``credential_refs`` need their secrets
        # resolved at execution time. The resolver below is
        # constructed once at startup and bound to the session
        # factory; every call opens its own session so it cannot
        # deadlock against the run's transaction.
        #
        # Reference format (see credential_resolver_adapter.py):
        #   "<connection_id>/<secret_key>"  -- explicit
        #   "<secret_key>"                  -- default connection
        #
        # Writes go through OsKeyringSecretStore, which prefers the
        # OS keyring and falls back to AES-256-GCM encrypted DB
        # storage. The master key source is the automation root,
        # matching the layout used by build_default_secret_store.
        from omweb.automation.adapters.secrets.credential_resolver_adapter import (
            CredentialResolverAdapter,
        )
        from omweb.automation.adapters.secrets.os_keyring import (
            build_default_secret_store,
        )

        def _build_secret_store_for_session(session):
            return build_default_secret_store(
                session=session,
                data_dir=(
                    getattr(_automation_paths, "root", None)
                    or _automation_paths.db_path.parent
                ),
            )

        async def _resolve_credentials_for_run(
            refs: tuple[str, ...],
            automation_id: str | None,
        ) -> dict[str, str]:
            """Per-call credential resolution for the V2 runtime.

            Opens its own session so the graph executor's session
            stays free of external awaits. Failures propagate as
            ExecutionError and are routed through the standard
            node-failure path.
            """
            resolver = CredentialResolverAdapter(
                session_factory=_automation_db.session_factory,
                secret_store_factory=_build_secret_store_for_session,
                automation_id=automation_id,
            )
            return await resolver.resolve(refs)

        _run_worker = RunWorker(
            db_config=_automation_db,
            worker_id="run-worker-main",
            catalog=_node_catalog,
            service_factory=_build_services_for_run,
            credential_resolver=_resolve_credentials_for_run,
        )

        from omweb.automation.workers.recovery_worker import (
            RecoveryWorker,
        )
        _recovery_worker = RecoveryWorker(
            db_config=_automation_db,
            worker_id="recovery-worker-main",
        )

        # Poll running connectors for inbound messages. This is the
        # PULL side of the connector protocol: the connector process
        # exposes ``connector.fetch_inbound`` but holds no scheduler
        # of its own. The poller drives it on an interval, inserts
        # every new message into ``inbox_events``, and lets the
        # ``inbox_worker`` (below) dispatch matching automations.
        #
        # ``supervisor`` + ``automation_data_dir`` enable the
        # autostart pass at the top of ``run()``: every connection
        # whose ``auto_start`` flag is True and whose ``status`` is
        # ``active`` is started BEFORE the polling loop begins.
        # This is what makes a user's previous manual Start survive
        # a server restart -- without it, every deploy silently
        # kills every live connector.
        #
        # ``automation_data_dir`` resolves to the same root used by
        # ``_build_secret_store_for_session`` below, so the poller
        # can construct a default secret store for each connection
        # it autostarts without needing a request context. The
        # ``getattr`` fallback guards against an older
        # ``AutomationPaths`` layout that may not expose ``root``;
        # ``db_path.parent`` is the canonical automation root in
        # both layouts.
        from omweb.automation.workers.connector_poller import (
            ConnectorPoller,
        )
        _connector_poller = ConnectorPoller(
            db_config=_automation_db,
            runtime=_connector_runtime,
            worker_id="connector-poller-main",
            poll_interval_seconds=5.0,
            max_messages_per_poll=100,
            supervisor=_connector_supervisor,
            automation_data_dir=(
                getattr(_automation_paths, "root", None)
                or _automation_paths.db_path.parent
            ),
        )

        # RunWorker is wired into the graph runtime: it loads the
        # pinned WorkflowGraph for each run, compiles it against
        # the Node Catalog, and executes it via GraphExecutor
        # with a durable checkpoint. Lease heartbeat is provided
        # by the runtime itself.
        from omweb.automation.workers.supervisor import (
            WorkerSupervisor,
        )
        # Insertion order == shutdown order:
        #
        #   1. connector_poller -- stops first so no new events get
        #      inserted while inbox_worker is trying to drain.
        #   2. inbox            -- dispatches events to runs.
        #   3. scheduler        -- creates scheduled runs.
        #   4. recovery         -- requeues orphaned runs.
        #   5. run              -- executes workflows.
        #   6. outbox           -- delivers outbound messages
        #                          (stops last; in-flight deliveries
        #                          complete).
        # Insertion order == shutdown order. ``knowledge`` sits
        # between ``scheduler`` and ``recovery`` because:
        #   * It is a producer (writes index rows), so it must
        #     stop BEFORE the run worker (consumer).
        #   * It has NO dependency on scheduler/recovery state,
        #     so its position within the producer group is
        #     cosmetic -- placed here for log readability.
        _worker_supervisor = WorkerSupervisor({
            "connector_poller": _connector_poller.run,
            "inbox": _inbox_worker.run,
            "scheduler": _scheduler_worker.run,
            "knowledge": _knowledge_worker.run,
            "recovery": _recovery_worker.run,
            "run": _run_worker.run,
            "outbox": _outbox_worker.run,
        })
        await _worker_supervisor.start()

        # One-time cleanup: delete event_subscriptions whose
        # owning automation no longer exists. There is no
        # ``delete_automation`` use case (deletion happens via
        # the entity's ``with_soft_delete`` + repo.update path,
        # which does NOT touch subscriptions). Without this
        # sweep, every message on a bot whose automation was
        # removed produces a ``skip_missing_automation`` log
        # line and never creates contact/case records.
        #
        # Runs ONCE per process start; idempotent (the DELETE is
        # a no-op when there are no orphans). Failures are logged
        # but never block startup -- a broken cleanup is a
        # nuisance, not a regression.
        try:
            from sqlalchemy import delete as _sql_delete, select as _sql_select
            from omweb.automation.adapters.persistence.models.event import (
                EventSubscriptionModel as _EventSubModel,
            )
            from omweb.automation.adapters.persistence.models.automation import (
                AutomationModel as _AutomationModel,
            )

            async with _automation_db.session_factory() as _cleanup_sess:
                _live_ids_subq = _sql_select(_AutomationModel.id)
                _result = await _cleanup_sess.execute(
                    _sql_delete(_EventSubModel).where(
                        ~_EventSubModel.automation_id.in_(_live_ids_subq)
                    )
                )
                _deleted = int(_result.rowcount or 0)
                await _cleanup_sess.commit()
                if _deleted > 0:
                    logger.info(
                        "Orphan event_subscriptions cleaned: %d "
                        "subscription(s) pointed at deleted "
                        "automations and were removed.",
                        _deleted,
                    )
                else:
                    logger.debug(
                        "Orphan event_subscriptions: none found."
                    )
        except Exception as _cleanup_err:
            logger.warning(
                "Orphan event_subscription cleanup failed "
                "(non-fatal): %s",
                _cleanup_err,
            )

        app.state.connector_runtime = _connector_runtime
        app.state.connector_supervisor = _connector_supervisor
        # Expose the channel resolver on app.state so api/v1/deps.py
        # can reach it. The resolver is a local closure; without this
        # assignment, the connections API has no way to reach the
        # channel adapters built here.
        app.state.channel_resolver = _resolve_channel
        app.state.worker_supervisor = _worker_supervisor
        app.state.connector_poller = _connector_poller
        app.state.outbox_worker = _outbox_worker
        app.state.inbox_worker = _inbox_worker
        app.state.scheduler_worker = _scheduler_worker
        app.state.knowledge_worker = _knowledge_worker
        app.state.recovery_worker = _recovery_worker

        logger.info(
            "Automation platform initialized: db=%s "
            "(outbox worker running)",
            _automation_paths.db_path,
        )
    except Exception as exc:
        app.state.automation_db = None
        app.state.automation_paths = None
        app.state.connector_runtime = None
        app.state.connector_supervisor = None
        app.state.channel_resolver = None
        logger.error(
            "Automation platform bootstrap failed (non-fatal; "
            "automation unavailable until restart): %s",
            exc,
            exc_info=True,
        )

    # 1. Start Resource Monitor subsystem
    try:
        from omweb.services.resource_monitor_service import (
            get_resource_monitor_service,
        )

        monitor_service = get_resource_monitor_service()
        await monitor_service.start(app_version="1.0.0")
        logger.info("ResourceMonitorService started cleanly on startup.")
    except Exception as exc:
        logger.error(
            "Failed to start ResourceMonitorService on startup: %s",
            exc,
            exc_info=True,
        )

    # 1b. Skills subsystem: clean up any leftover staging or trash
    # directories from a previous run that crashed mid-install.
    # Runs synchronously (fast) and swallows errors — a cleanup
    # failure must never block startup.
    try:
        from omweb.skills.manager import skill_manager

        cleanup_report = skill_manager.cleanup_orphans()
        logger.info(
            "Skill subsystem cleanup on startup: %s",
            cleanup_report,
        )
        # Prime the registry so the first request sees a warm cache
        # and any broken packages surface in the startup log.
        try:
            skill_manager.list_skills()
            broken = skill_manager.list_broken_skills()
            if broken:
                logger.warning(
                    "Skills subsystem reports %d broken package(s) "
                    "on startup: %s",
                    len(broken),
                    list(broken.keys()),
                )
        except Exception as warm_err:  # noqa: BLE001 — best-effort
            logger.warning(
                "Skill registry warm-up failed on startup: %s",
                warm_err,
            )

        # Log the Progressive Disclosure feature flag once at startup
        # so operators can verify the effective mode from the log
        # without introspecting environment variables after the fact.
        #
        # NOTE: The flag is read on EVERY run inside peldrun_engine.py
        # (not from a cached module-level constant), so a value change
        # takes effect on the next chat run without a restart. This
        # log line reflects the mode at STARTUP time only — if the
        # env var changes later, subsequent runs use the new value
        # but this log stays as historical evidence of the original
        # setting.
        import os as _os_local
        _pd_raw = _os_local.getenv("PELDRUN_PROGRESSIVE_DISCLOSURE")
        _pd_effective = (
            _pd_raw if _pd_raw is not None else "true (default)"
        )
        _pd_enabled = (
            (_pd_raw or "true").lower() in ("1", "true", "yes")
        )
        logger.info(
            "Skills progressive disclosure: %s "
            "(PELDRUN_PROGRESSIVE_DISCLOSURE=%s).",
            "ENABLED" if _pd_enabled else "DISABLED",
            _pd_effective,
        )
    except Exception as exc:
        logger.warning(
            "Skill subsystem initialization failed on startup: %s",
            exc,
            exc_info=True,
        )

    # 2. Start the periodic temp-artifact cleaner.
    #
    # Sweeps ``storage/artifacts/temp/`` every 6 hours and on startup,
    # deleting files older than 24 hours. Reclaims the space occupied
    # by pasted screenshots of past conversations — the workspace copy
    # under ``<chat_files>/.peldrun/user_uploads/`` remains the
    # authoritative fallback, so removing the temp file after 24h
    # cannot break any in-flight or recently-resumed run.
    #
    # Enabled/disabled via PELDRUN_TEMP_CLEANUP_ENABLED (default "1").
    # Interval and threshold overridable via
    # PELDRUN_TEMP_CLEANUP_INTERVAL_HOURS (default "6") and
    # PELDRUN_TEMP_CLEANUP_MAX_AGE_HOURS (default "24").
    try:
        from omweb.services.temp_artifacts_cleaner import (
            temp_artifacts_cleaner,
        )

        await temp_artifacts_cleaner.start()
        logger.info("TempArtifactsCleaner started cleanly on startup.")
    except Exception as exc:
        logger.warning(
            "Failed to start TempArtifactsCleaner on startup: %s",
            exc,
            exc_info=True,
        )

    # 3. Discover Provider Packages installed as pip entry points.
    #
    # Idempotent and never raises — a discovery failure must not block
    # startup, because the built-in adapters are registered at import
    # time regardless of what discovery finds. M9-installed packages
    # in isolated venvs are NOT discovered here — they are registered
    # in step 4 below.
    try:
        from peldrun.llm.providers import (
            ensure_external_providers_discovered,
        )

        _discovered = ensure_external_providers_discovered()
        if _discovered:
            logger.info(
                "Discovered %d external provider package(s) on startup.",
                _discovered,
            )
    except Exception as exc:
        logger.warning(
            "External provider discovery failed on startup "
            "(non-fatal): %s",
            exc,
        )

    # 4. Register installed Provider Packages as runtime adapters.
    #
    # Every enabled package from /api/store/providers gets a
    # registration in provider_registry under its canonical ID, with
    # PluginProviderAdapter as the adapter class and SOURCE_EXTERNAL
    # as its source. After this runs, provider_factory.create(pkg_id,
    # connection) returns a working adapter.
    #
    # For compatible packages: the adapter resolves to a built-in
    # delegate (in-process, no worker). For native/custom packages:
    # the adapter lazily spawns a worker subprocess on the first
    # request (see WorkerSupervisor.start). Startup cost is therefore
    # O(number of packages), not O(number of workers) — subprocess
    # creation is deferred.
    #
    # Failures are logged at WARNING and never block startup, because
    # a broken package must not prevent the backend from starting
    # with its built-in providers intact.
    try:
        from peldrun.llm.providers.custom_plugin import (
            ensure_plugin_providers_registered,
        )

        _plugins = ensure_plugin_providers_registered()
        if _plugins:
            logger.info(
                "Registered %d provider package(s) as runtime adapters.",
                _plugins,
            )
    except Exception as exc:
        logger.warning(
            "Provider package registration failed on startup "
            "(non-fatal): %s",
            exc,
            exc_info=True,
        )

    yield

    # 0. Shutdown automation platform FIRST on the way down.
    #
    # Ordering rationale: automation workers (Phase 3) will hold
    # references to MemoryService, TaskManager, ProviderFactory,
    # and the automation AsyncEngine. Stopping them before any of
    # those subsystems close is critical for a clean shutdown.
    #
    # In Phase 1 there are no workers yet, so this block only
    # disposes the AsyncEngine. The pattern is identical to the
    # future worker-supervisor stop and must remain here.
    try:
        # Stop the worker supervisor FIRST. It stops each worker
        # in insertion order (inbox -> scheduler -> recovery ->
        # outbox) with a 25s total budget. That ordering drains
        # the "producers" (inbox/scheduler/recovery) before the
        # "consumer" (outbox), so any run created by a producer
        # still has its outbox item delivered on the same shutdown
        # cycle. If the budget is exceeded the supervisor cancels
        # remaining tasks -- leases on the DB side take over from
        # there on the next startup.
        _supervisor = getattr(
            app.state, "worker_supervisor", None
        )
        if _supervisor is not None:
            try:
                await _supervisor.stop(timeout_seconds=25.0)
                logger.info(
                    "Worker supervisor stopped cleanly."
                )
            except Exception as exc:
                logger.warning(
                    "Worker supervisor shutdown failed: %s",
                    exc,
                )
            app.state.worker_supervisor = None

        # Stop every running connector process. This kills
        # child processes and reaps their PIDs -- without it,
        # Windows holds the child's file handles and uvicorn
        # cannot exit the event loop cleanly.
        _connector_runtime = getattr(
            app.state, "connector_runtime", None
        )
        if _connector_runtime is not None:
            try:
                await _connector_runtime.stop_all()
                logger.info(
                    "Connector runtime stopped cleanly."
                )
            except Exception as exc:
                logger.warning(
                    "Connector runtime shutdown failed: %s", exc
                )
            app.state.connector_runtime = None
            app.state.connector_supervisor = None

        # Dispose the DB engine LAST.
        _auto_db = getattr(app.state, "automation_db", None)
        if _auto_db is not None:
            await dispose_database(_auto_db)
            logger.info("Automation database engine disposed cleanly.")
        app.state.automation_db = None
    except Exception as exc:
        logger.warning(
            "Automation platform shutdown failed (non-fatal): %s",
            exc,
            exc_info=True,
        )

    # 1. Terminate active MCP subprocesses BEFORE anything else.
    # On Windows, lingering Node/Python child processes hold file handles
    # on the backend's working directory, preventing uvicorn from releasing
    # the event loop cleanly. Shutting them down first avoids the
    # "orphaned subprocess keeps the app alive" failure mode.
    # A hard timeout protects against a wedged subprocess that would
    # otherwise stall shutdown indefinitely.
    try:
        from omweb.extensions.mcp_pool import mcp_session_pool

        await asyncio.wait_for(
            mcp_session_pool.close_all(),
            timeout=30.0,
        )
        logger.info("McpSessionPool closed cleanly on shutdown.")
    except asyncio.TimeoutError:
        logger.warning(
            "McpSessionPool.close_all() exceeded 30s during shutdown; "
            "any surviving subprocesses will be reaped by the OS."
        )
    except Exception as exc:
        logger.warning(
            "Failed to close McpSessionPool on shutdown: %s", exc
        )

    # 2. Stop the temp-artifact cleaner.
    #
    # Cheap (cancel task + await), so it runs before Resource Monitor
    # shutdown. Placed here rather than last so its log line appears
    # before the heavier subsystem shutdowns, keeping logs readable.
    try:
        from omweb.services.temp_artifacts_cleaner import (
            temp_artifacts_cleaner,
        )

        await temp_artifacts_cleaner.stop()
        logger.info("TempArtifactsCleaner stopped cleanly on shutdown.")
    except Exception as exc:
        logger.warning(
            "Failed to stop TempArtifactsCleaner on shutdown: %s", exc
        )

    # 3. Shutdown Resource Monitor subsystem
    try:
        from omweb.services.resource_monitor_service import (
            get_resource_monitor_service,
        )

        await get_resource_monitor_service().shutdown()
        logger.info("ResourceMonitorService shut down cleanly.")
    except Exception as exc:
        logger.warning(
            "Failed to shutdown ResourceMonitorService on shutdown: %s", exc
        )

    # 3. Close BrowserSessionManager
    try:
        from peldrun.tools.builtins.browser_interactive.session import (
            get_session_manager,
        )

        await get_session_manager().close()
        logger.info("BrowserSessionManager closed cleanly on shutdown.")
    except Exception as exc:
        logger.warning(
            "Failed to close BrowserSessionManager on shutdown: %s", exc
        )

    # 3a. Stop the Embedding Worker (Phase 4) BEFORE the extraction
    # worker below.
    #
    # Same rationale as block 3b: the worker's transition methods
    # (``complete`` / ``fail`` / ``retry``) all require its outbox
    # SQLite connection to remain open. Stopping the worker first
    # drains any in-flight job cleanly (up to 30s), then the outbox
    # can be closed by ``shutdown_memory_service()`` below without
    # race conditions.
    #
    # Embedding stops before extraction only for symmetry with the
    # startup ordering (extraction -> embedding). The two pipelines
    # are independent -- they use separate SQLite tables
    # (``memory_jobs`` vs ``memory_embedding_jobs``) and separate
    # repository instances -- so either shutdown order would be
    # correct. The symmetry makes the lifespan log easier to reason
    # about at a glance.
    #
    # Both ``stop_embedding_worker`` and this wrapper are
    # idempotent and never raise -- a shutdown failure here must
    # not prevent the memory service (and the provider it holds)
    # from closing. ``MemoryService.aclose()`` will run its own
    # cleanup pass (``_close_embedding``) afterwards as defense in
    # depth; the second pass sees the worker already stopped and
    # is a no-op.
    try:
        from omweb.memory import get_memory_service

        _emb_svc = get_memory_service()
        if _emb_svc is not None:
            await _emb_svc.stop_embedding_worker(timeout_seconds=30)
    except Exception as exc:
        logger.warning(
            "Memory embedding worker stop failed on shutdown "
            "(non-fatal): %s",
            exc,
        )

    # 3-prior. [PHASE 4] Stop the Auto-Batch Scheduler BEFORE the
    # extraction worker (block 3b) and before the memory service
    # shutdown (block 4).
    #
    # Ordering rationale:
    #
    #   * The scheduler's ``_run_loop`` calls
    #     ``batch_service.create_batch`` and
    #     ``batch_service.list_batches``, both of which touch the
    #     extraction outbox. Stopping the scheduler FIRST
    #     guarantees no in-flight tick races the extraction
    #     worker's shutdown (block 3b, which calls
    #     ``stop_extraction_worker``) or the outbox close (block
    #     4, inside ``shutdown_memory_service``).
    #
    #   * ``BatchScheduler.stop()`` has a 10s timeout -- generous
    #     for a scheduler whose only blocking operation is a
    #     DB write that completes in single-digit milliseconds.
    #     The 10s cap exists to bound the worst case where
    #     ``create_batch`` hits a wedged SQLite transaction; the
    #     scheduler's own ``stop()`` cancels the run task after
    #     the timeout, so shutdown cannot hang indefinitely.
    #
    #   * ``_batch_scheduler`` was initialized to ``None`` at the
    #     top of block 0e, so ``is not None`` is safe even when
    #     startup failed partway through. The outer try/except
    #     catches any exception from ``stop()`` -- a broken
    #     scheduler shutdown must not prevent the extraction
    #     worker or the memory service from shutting down.
    if _batch_scheduler is not None:
        try:
            await _batch_scheduler.stop(timeout_seconds=10)
            logger.info("BatchScheduler stopped cleanly.")
        except Exception as exc:
            logger.warning(
                "Batch scheduler stop failed (non-fatal): %s",
                exc,
            )
        _batch_scheduler = None

    # 3b. [PHASE 1-C] Stop the Memory Extraction Worker BEFORE the
    # memory service shutdown below.
    #
    # Ordering criticality:
    #
    #   1. `stop_extraction_worker()` waits for the current job to
    #      finish (up to 30s). During that wait the worker calls
    #      ``outbox.complete()`` or ``outbox.fail()`` -- BOTH
    #      require the outbox SQLite connection to still be open.
    #
    #   2. `shutdown_memory_service()` (block 4 below) closes the
    #      outbox. If we reversed the order, a running worker would
    #      hit "outbox is not open" on every heartbeat and, worse,
    #      any in-flight complete() would raise -- the job would
    #      stay in `running` until its lease expired, and the
    #      cursor would never advance for that batch of turns.
    #
    # Both the worker stop and this wrapper are idempotent and
    # never raise -- a shutdown failure here must not prevent the
    # memory service (and the provider it holds) from closing.
    try:
        from omweb.memory import get_memory_service

        _mem_svc = get_memory_service()
        if _mem_svc is not None:
            await _mem_svc.stop_extraction_worker(timeout_seconds=30)
    except Exception as exc:
        logger.warning(
            "Memory extraction worker stop failed on shutdown "
            "(non-fatal): %s",
            exc,
        )

    # 4. Shutdown the Memory Subsystem (P1.7).
    #
    # Runs LAST -- after every other subsystem has released its
    # resources. This ordering ensures that in-flight requests,
    # tool handlers, and background extraction jobs (once P1.6
    # lands) can safely call ``get_memory_service()`` until the
    # very end of the shutdown sequence.
    #
    # ``shutdown_memory_service`` is idempotent and never raises
    # -- it clears the singleton and closes the provider, both
    # best-effort. A failure here is logged at WARNING by the
    # service itself; the wrapper below is belt-and-suspenders
    # for an import error.
    try:
        from omweb.memory import shutdown_memory_service

        await shutdown_memory_service()
        logger.info("MemoryService shut down cleanly on shutdown.")
    except Exception as exc:
        logger.warning(
            "Failed to shutdown MemoryService on shutdown: %s", exc
        )


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------

app = FastAPI(
    title="PELDRUN Web & Runtime API",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)


# ---------------------------------------------------------------------------
# Application-level exception handler -- memory API envelope
# ---------------------------------------------------------------------------
#
# FastAPI's default response for request-body validation failures
# (``extra="forbid"`` triggered, wrong type, missing required
# field) is HTTP 422 with FastAPI's OWN error shape -- NOT the
# memory API's uniform envelope. That inconsistency is a real
# problem for the memory UI: the frontend has to parse two
# different error shapes depending on whether the failure came
# from our business logic (400, custom shape) or FastAPI's
# validator (422, default shape).
#
# This handler normalizes EVERY RequestValidationError to:
#
#     HTTP 400
#     {
#         "status": "error",
#         "operation": "request_validation",
#         "error": "invalid_request",
#         "message": "Request validation failed.",
#         "fields": [
#             {"loc": ["body", "mode"], "msg": "...", "type": "..."},
#             ...
#         ]
#     }
#
# The ``fields`` list mirrors the shape produced by
# ``memory_settings._pydantic_error_to_400`` so the frontend
# can highlight the offending field the same way in both paths.
#
# Scope -- INTENTIONALLY GLOBAL
# -----------------------------
#
# We register this handler at the APP level, not per-router. Two
# reasons:
#
#   1. **Consistency.** Every router that uses Pydantic body
#      models benefits (memory_crud, memory_settings,
#      memory_projects, and future routers). A per-router
#      registration would require duplication at every mount
#      site, and any new router that forgot it would silently
#      regress.
#
#   2. **Behavioral contract.** A 400-with-structure is the
#      CORRECT response for "you sent invalid input". FastAPI
#      chose 422 for historical reasons (WebDAV's Unprocessable
#      Entity semantics); most REST APIs use 400 for the same
#      case. This handler aligns our API with the convention
#      the rest of the codebase already uses (see
#      ``memory_settings._pydantic_error_to_400`` and every
#      ``_error_response`` in ``omweb.memory.api.*``).
#
# Does the frontend break?
# ------------------------
#
# No. The frontend must already handle 400 with a structured
# detail (from the business-logic paths). This handler makes the
# validator path produce the SAME shape, so the frontend's
# existing error-handling code works unchanged for both paths.
# Any caller that was specifically checking for 422 will now see
# 400 -- but no such caller exists in this codebase (grep for
# "422" in ``frontend/`` returns zero hits).
@app.exception_handler(RequestValidationError)
async def _memory_style_validation_handler(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    """Normalize FastAPI 422 responses to the memory API's 400 shape."""
    fields = []
    for err in exc.errors():
        if not isinstance(err, dict):
            continue
        fields.append(
            {
                "loc": [str(x) for x in err.get("loc", [])],
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
        )
    return JSONResponse(
        status_code=400,
        content={
            "status": "error",
            "operation": "request_validation",
            "error": "invalid_request",
            "message": "Request validation failed.",
            "fields": fields,
        },
    )


# CORS Configuration
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Mount Canonical Routers
app.include_router(chats.router, prefix="/api/chats", tags=["chats"])
app.include_router(run.router, prefix="/api/run", tags=["run"])
app.include_router(status.router, prefix="/api/status", tags=["status"])
app.include_router(config_rtr.router, prefix="/api/config", tags=["config"])
# Model Capability Catalog.
#
# Read-only view over the cached capability resolution layer
# (LiteLLM registry + HuggingFace configs + models_metadata.json).
# The `POST /refresh` endpoint triggers a LiteLLM cache refresh
# from GitHub — it never touches any provider's endpoint. Live
# provider queries happen ONLY through /api/config/fetch-models
# (the Scan Models button).
app.include_router(
    catalog_rtr.router, prefix="/api/catalog", tags=["catalog"]
)
app.include_router(
    generative_ui_rtr.router,
    prefix="/api/config",
    tags=["config", "generative-ui"],
)
# Runtime settings router — the router already declares
# ``prefix="/api/config/runtime-settings"`` internally, so no prefix=
# argument here (matches source_control / resource_monitor convention).
app.include_router(runtime_settings_rtr.router)
app.include_router(search_rtr.router, prefix="/api/search", tags=["search"])
# Image proxy router — serves images for the image_search gallery
# (/api/search/image-proxy). Mounted under /api/search so it shares
# the same CORS + auth surface as the search endpoints.
app.include_router(
    image_proxy_rtr.router, prefix="/api/search", tags=["search", "image-proxy"]
)
# Generated media router — serves MODEL-GENERATED images produced
# during agent runs and direct chat. Resolves `file_id` through the
# artifact ledger (Phase 3) and streams the persisted bytes.
#
# This is deliberately mounted at `/api` (not `/api/files` or
# `/api/search`) because the URL it produces —
# `/api/generated-media/{file_id}` — is embedded verbatim in
# ``LLMOutputPart.url`` and in the ``IMAGE_OUTPUT`` SSE payload.
# Changing this prefix later would invalidate every reference
# already persisted in chat history.
#
# Orthogonal to ``image_proxy_rtr`` above: that router proxies
# EXTERNAL image URLs (image_search results), this one serves
# INTERNAL artifacts (model-generated outputs). No path overlap.
app.include_router(
    generated_media_rtr.router,
    prefix="/api",
    tags=["generated-media"],
)
app.include_router(files.router, prefix="/api/files", tags=["files"])
app.include_router(mcp.router, prefix="/api/mcp", tags=["mcp"])
app.include_router(setup.router, prefix="/api/setup", tags=["setup"])
app.include_router(storage.router, prefix="/api/storage", tags=["storage"])

# Extension Catalog Subsystem.
#
# MUST be mounted BEFORE store_rtr.router: the store router declares
# DELETE /extensions/{ext_id}, which would otherwise match the path
# /extensions/catalog (ext_id="catalog") and return HTTP 405 for the
# GET catalog request. Registering the literal /catalog paths first
# gives them a full match before the catch-all is tried.
app.include_router(
    store_extensions.router,
    prefix="/api/store/extensions",
    tags=["store", "extensions"],
)
app.include_router(store_rtr.router, prefix="/api/store", tags=["store"])

app.include_router(store_rtr.router, prefix="/api/store", tags=["store"])
app.include_router(
    store_bundles.router,
    prefix="/api/store/tools",
    tags=["store", "bundles"],
)
# Provider Packages Subsystem (M9).
#
# The router internally declares paths as `/`, `/catalog`, `/upload`,
# `/{provider_id}`, etc. FastAPI matches in registration order, so
# mounting at the literal prefix `/api/store/providers` gives us:
#
#     GET    /api/store/providers
#     GET    /api/store/providers/catalog
#     GET    /api/store/providers/catalog/{item_id}
#     POST   /api/store/providers/catalog/refresh
#     POST   /api/store/providers/upload
#     POST   /api/store/providers/{provider_id}/install-from-catalog
#     GET    /api/store/providers/{provider_id}
#     DELETE /api/store/providers/{provider_id}
#     POST   /api/store/providers/{provider_id}/enable
#     POST   /api/store/providers/{provider_id}/disable
#     POST   /api/store/providers/{provider_id}/activate
#     GET    /api/store/providers/{provider_id}/health
#
# The provider package subsystem manages external LLM provider adapters
# loaded from ZIP archives or the built-in catalog. It is entirely
# disjoint from the tool bundle subsystem above — the two share only
# the `/api/store` namespace for UI grouping.
app.include_router(
    store_providers.router,
    prefix="/api/store/providers",
    tags=["store", "providers"],
)

# Memory Platform API (P1.8).
#
# Two includes, ordered. The separation (rather than a single
# aggregator) is enforced by FastAPI's constraint that
# ``include_router(router, prefix="")`` is invalid when the
# child router carries an empty-path route (``@router.get("")``).
# ``memory_crud`` has such a route (the list/create endpoints),
# so it must be mounted at the app level with a non-empty prefix.
#
# Ordering guarantee:
#   1. ``memory_rtr`` first  -- fixed prefixes (/settings,
#      /projects, /import, /export, /usage).
#   2. ``memory_crud`` second -- catch-all (/, /search,
#      /{memory_id}, ...).
# FastAPI matches in registration order, so every fixed-prefix
# router wins before ``/{memory_id}`` is tried.
app.include_router(
    memory_rtr.router,
    prefix="/api/memory",
    tags=["memory"],
)
# Phase 6 agentic search. Registered BEFORE ``memory_crud`` so the
# two-segment ``/search/agentic`` route is matched without ever
# reaching the CRUD router's ``/{memory_id}`` catch-all. Separate
# module and separate endpoint because an agentic run costs several
# LLM calls -- it must not share a URL with the UI's cheap preview
# search (see ``memory_agentic.py``'s module docstring).
app.include_router(
    memory_agentic.router,
    prefix="/api/memory",
    tags=["memory", "agentic"],
)
# NOTE: ``memory_crud`` (imported as ``from omweb.memory.api.memory_crud
# import router as memory_crud``) IS the APIRouter instance -- the
# ``as memory_crud`` alias bound the router object itself, not the
# module. Calling ``memory_crud.router`` would try to access an
# attribute named ``router`` on the APIRouter, which does not exist.
# Pass ``memory_crud`` directly.
app.include_router(
    memory_crud,
    prefix="/api/memory",
    tags=["memory", "crud"],
)

# Skill Catalog sub-router MUST be registered BEFORE the main skills
# router. The main router declares `GET /{skill_id}` which would
# otherwise match `/catalog` as `skill_id="catalog"`. FastAPI matches
# routes in registration order, not by specificity.
app.include_router(
    skills_rtr.catalog_router,
    prefix="/api/skills",
    tags=["skills", "catalog"],
)
app.include_router(
    skills_rtr.router,
    prefix="/api/skills",
    tags=["skills"],
)
app.include_router(telemetry.router, prefix="/api/telemetry", tags=["telemetry"])

# System diagnostics router.
#
# Exposes /api/system/health and /api/system/info for the frontend
# BackendStatusCard. These endpoints are read-only and safe to expose:
# no secrets, no filesystem paths, no config values.
app.include_router(system_rtr.router, prefix="/api/system", tags=["system"])

# Source Control Integration router.
#
# NOTE: The router itself defines its internal prefix as
# `/api/source-control` (see `routers/source_control.py`). Do NOT pass
# a `prefix=` argument here, or the path would be double-prefixed.
app.include_router(source_control.router)

# Projects API router.
#
# NOTE: The router defines its internal prefix as `/api/projects`
# (see `routers/projects.py`). Do NOT pass a `prefix=` argument here,
# or the path would be double-prefixed. This matches the source_control
# and resource_monitor router convention.
app.include_router(projects.router)

# Project Knowledge Base router.
#
# NOTE: Like ``projects.router`` above, this router declares its own
# prefix internally (``/api/projects/{project_id}/knowledge``). Do NOT
# pass a ``prefix=`` argument here, or the path would be double-
# prefixed. Registration order does not matter between these two
# routers because their path patterns do not overlap: FastAPI matches
# ``/api/projects/{project_id}/knowledge/files`` before it would ever
# try to interpret ``/knowledge`` as a project_id under the projects
# router, since ``projects.router`` has no catch-all ``/{project_id}``
# route with a trailing ``/knowledge`` subpath.
app.include_router(project_knowledge.router)

# Resource Monitor & Hardware Telemetry router.
#
# NOTE: The router defines its internal prefix as `/api/resource-monitor`
# (see `routers/resource_monitor.py`). Do NOT pass a `prefix=` argument here.
app.include_router(resource_monitor.router)

# MCP OAuth 2.1 and per-chat credentials router.
#
# NOTE: This router defines its internal paths with absolute prefixes
# (`/api/chats/...` and `/api/mcp/...`). Do NOT pass a prefix= argument
# here, or the paths would be double-prefixed. This matches the
# source_control and resource_monitor router convention.
app.include_router(mcp_auth.router)

# Mount Storage Filesystem for Deliverables and Downloads
STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/storage", StaticFiles(directory=str(STORAGE_ROOT)), name="storage")

# Automation Platform router.
#
# Mounted under /api/automation/v1. All endpoints inside the module
# declare paths relative to this prefix. Auth is provided by the
# existing PELDRUN session middleware — no separate service token.
#
# The router is imported at module top so a broken automation import
# fails at import time, not on the first request. That is the
# fail-fast contract from the plan: a structural error in the
# automation package must surface during startup, not silently 404
# every route.
app.include_router(
    automation_router,
    prefix="/api/automation/v1",
    tags=["automation"],
)

# V2 automation API (graph platform — see ADR-002, ADR-006).
#
# Additive: the V1 API above stays in place for backward
# compatibility. The V2 API is the surface used by the new
# visual editor (Phase F1+).
#
# The import below is placed next to the include because it is
# only needed once. If the import fails, it fails at import time
# (not on first request) — the fail-fast contract the automation
# package already follows.
from omweb.automation.api.v2.router import (
    router as automation_v2_router,
)

app.include_router(
    automation_v2_router,
    prefix="/api/automation/v2",
    tags=["automation-v2"],
)

# MAX webhook router (Phase 5).
from omweb.automation.routers.webhook_max import (
    router as max_webhook_router,
)
# MAX Trusted Root CA management router.
from omweb.automation.routers.max_cert import (
    router as max_cert_router,
)

app.include_router(max_cert_router)
app.include_router(max_webhook_router)


@app.get("/api/health")
async def health_check():
    """Universal health ping endpoint."""
    return {"status": "ok", "app": "peldrun-core", "version": "1.0.0"}


@app.get("/")
async def root():
    return {"message": "peldrun Web Backend is running"}
