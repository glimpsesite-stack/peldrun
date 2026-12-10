# Relative path: backend/omweb/main_components/lifespan_startup.py
"""
Contains all initialization logic executed during application startup.
"""
import asyncio
import logging
from pathlib import Path
from typing import Optional
from fastapi import FastAPI
from omweb.config import STORAGE_ROOT
from omweb.automation.shared.db.session import create_database
from omweb.automation.shared.paths import AutomationPaths
from omweb.memory.jobs.batch_scheduler import BatchScheduler

logger = logging.getLogger("omweb.main")

async def execute_startup(app: FastAPI):
    """Executes all startup blocks in the correct dependency order."""

    # 0. Reconcile persisted session state with the live run registry.
    try:
        from omweb.services.recovery import recover_orphaned_sessions
        _recovery_report = await recover_orphaned_sessions()
        _resumable_count = int(_recovery_report.get("resumable_count", 0))
        if _recovery_report.get("interrupted"):
            logger.warning(
                "Session recovery: promoted %d orphaned session(s) "
                "out of %d scanned (%d resumable via POST /resume); "
                "previous process likely crashed or was forcibly terminated.",
                _recovery_report["interrupted"], _recovery_report["scanned"], _resumable_count,
            )
        elif _recovery_report.get("skipped_unreadable") or _recovery_report.get("errors"):
            logger.warning(
                "Session recovery completed with warnings: scanned=%d unreadable=%d errors=%d",
                _recovery_report["scanned"], _recovery_report.get("skipped_unreadable", 0),
                len(_recovery_report.get("errors", [])),
            )
        else:
            logger.info("Session recovery clean: %d session(s) scanned, no orphans.", _recovery_report["scanned"])
    except Exception as _rec_err:
        logger.warning("Session recovery skipped due to error: %s", _rec_err, exc_info=True)

    # 0b. Initialize the Memory Subsystem (P1.7).
    try:
        from omweb.memory import initialize_memory_service
        await initialize_memory_service()
        logger.info("MemoryService initialized cleanly on startup.")
    except Exception as exc:
        logger.warning("MemoryService initialization failed on startup (memory will be unavailable until restart): %s", exc, exc_info=True)

    # 0c. Start the Memory Extraction Worker (Phase 1-C).
    try:
        from omweb.memory import get_memory_service
        _mem_svc = get_memory_service()
        if _mem_svc is not None and _mem_svc.extraction_enabled:
            _recovered_jobs = await _mem_svc.recover_extractions()
            if _recovered_jobs:
                logger.info("Memory extraction recovery: re-enqueued %d job(s) for completed sessions with pending turns.", _recovered_jobs)
            _worker_started = await _mem_svc.start_extraction_worker()
            if _worker_started:
                logger.info("MemoryExtractionWorker started; extraction will process queued jobs in the background using the configured LLM provider.")
            else:
                logger.warning("MemoryExtractionWorker NOT started. This is expected ONLY when transport_provider was explicitly set to return None (opt-out).")
        else:
            logger.debug("Memory extraction pipeline disabled; worker startup skipped.")
    except Exception as exc:
        logger.warning("Memory extraction worker startup failed (non-fatal; extraction unavailable): %s", exc, exc_info=True)

    # 0d. Start the Embedding Worker (Phase 4).
    try:
        from omweb.memory import get_memory_service
        _emb_svc = get_memory_service()
        if _emb_svc is not None and _emb_svc.embedding_enabled:
            _emb_started = await _emb_svc.start_embedding_worker()
            if _emb_started:
                logger.info("EmbeddingWorker started; queued embedding jobs (if any) will be processed in the background using the configured embedding model.")
            else:
                logger.warning("EmbeddingWorker NOT started despite the pipeline being initialized. Check the preceding log lines for the specific failure.")
        else:
            logger.debug("Memory embedding pipeline disabled; worker startup skipped.")
    except Exception as exc:
        logger.warning("Memory embedding worker startup failed (non-fatal; embedding unavailable): %s", exc, exc_info=True)

    # 0e. Start the Batch Scheduler (Phase 4).
    _batch_scheduler: Optional[BatchScheduler] = None
    try:
        from omweb.memory import get_memory_service
        _sched_svc = get_memory_service()
        if _sched_svc is not None:
            _batch_scheduler = BatchScheduler(_sched_svc)
            await _batch_scheduler.start()
            logger.info("BatchScheduler started (poll_interval=60s); auto-batch will run when `batch_auto_schedule_hours` is set in the AI settings.")
        else:
            logger.debug("BatchScheduler: memory service unavailable; scheduler not started.")
    except Exception as exc:
        logger.warning("Batch scheduler startup failed (non-fatal; auto-batch unavailable until restart): %s", exc, exc_info=True)
        _batch_scheduler = None

    # 0f. Automation Platform bootstrap (Phase 1).
    try:
        _automation_paths = AutomationPaths.resolve(STORAGE_ROOT)
        _automation_paths.ensure_directories()

        # --- Automation settings (Phase 1 scalability) ---
        # Read BEFORE any worker is constructed so lease durations,
        # batch sizes, and poll intervals come from the operator's
        # saved settings. A missing or broken settings file falls
        # back to defaults — a typo must never prevent startup.
        _settings = None
        _settings_store = None
        try:
            from omweb.automation.application.settings.automation_settings import (
                AutomationSettings,
                init_automation_settings,
            )
            _settings_store = init_automation_settings(
                _automation_paths.db_path.parent
                / "automation_settings.json"
            )
            _settings = _settings_store.load()
            logger.info(
                "Automation settings loaded: inbox_batch_size=%d, "
                "run_lease_duration_seconds=%d, "
                "connector_poll_interval_seconds=%.1f",
                _settings.inbox_batch_size,
                _settings.run_lease_duration_seconds,
                _settings.connector_poll_interval_seconds,
            )
        except Exception as _settings_err:
            logger.warning(
                "Automation settings init failed "
                "(using conservative defaults): %s",
                _settings_err,
            )
            from omweb.automation.application.settings.automation_settings import (
                AutomationSettings,
            )
            _settings = AutomationSettings()

        _automation_db = create_database(_automation_paths.db_path)

        import alembic.command as _alembic_command
        import alembic.config as _alembic_config
        import os as _os_mig

        _alembic_ini = Path(__file__).resolve().parent.parent / "automation" / "alembic.ini"

        def _run_automation_migrations() -> None:
            cfg = _alembic_config.Config(str(_alembic_ini))
            cfg.attributes["configure_logger"] = False
            _prev = _os_mig.environ.get("AUTOMATION_DB_PATH")
            _os_mig.environ["AUTOMATION_DB_PATH"] = str(_automation_paths.db_path)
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

        from omweb.automation.adapters.connector_runtime.subprocess_runtime import SubprocessRuntime
        from omweb.automation.adapters.channels.telegram import TelegramChannel
        from omweb.automation.adapters.channels.email import EmailChannel
        from omweb.automation.adapters.channels.max import MaxChannel
        from omweb.automation.connectors.supervisor import ConnectorSupervisor
        from omweb.automation.workers.outbox_worker import OutboxWorker
        from omweb.automation.adapters.persistence.repositories.connector_repo import SqlConnectorRepository
        from omweb.automation.connectors.package_manager import bootstrap_bundled_packages
        from omweb.automation.shared.clock import SystemClock, to_iso

        try:
            _seed_result = await bootstrap_bundled_packages(
                session_factory=_automation_db.session_factory,
                packages_root=_automation_paths.connector_packages_dir,
                now_iso=to_iso(SystemClock().now()),
            )
            if _seed_result.inserted or _seed_result.updated:
                logger.info("Bundled connector packages seeded: inserted=%d, updated=%d, skipped=%d", _seed_result.inserted, _seed_result.updated, _seed_result.skipped)
            else:
                logger.debug("Bundled connector packages already seeded (inserted=0, updated=0, skipped=%d).", _seed_result.skipped)
        except Exception as _seed_err:
            logger.error("Bundled connector package seeding failed. /connectors will return an empty list until this is fixed. Error: %s", _seed_err, exc_info=True)

        _connector_runtime = SubprocessRuntime()

        _initial_grants: dict[str, dict[str, bool]] = {}
        try:
            async with _automation_db.session_factory() as _perm_sess:
                _perm_repo = SqlConnectorRepository(_perm_sess)
                _initial_grants = await _perm_repo.load_all_package_permissions()
            if _initial_grants:
                logger.info("Loaded connector permission grants for %d package(s) from DB.", len(_initial_grants))
        except Exception as _perm_err:
            logger.warning("Failed to load connector permission grants from DB; every package starts unapproved until the operator re-grants. Error: %s", _perm_err)

        _connector_supervisor = ConnectorSupervisor(runtime=_connector_runtime, approved_permissions=_initial_grants)

        async def _resolve_package(connection_id: str) -> tuple[str, str]:
            async with _automation_db.session_factory() as _sess:
                _repo = SqlConnectorRepository(_sess)
                _conn = await _repo.get_connection(connection_id)
                if _conn is None: raise ValueError(f"connection {connection_id} not found")
                _pkg = await _repo.get_package(_conn.package_id)
                if _pkg is None: raise ValueError(f"package {_conn.package_id} not found")
                return _pkg.package_key, _pkg.version

        _telegram_channel = TelegramChannel(runtime=_connector_runtime, package_resolver=_resolve_package)
        _email_channel = EmailChannel(runtime=_connector_runtime, package_resolver=_resolve_package)
        _max_channel = MaxChannel(runtime=_connector_runtime, package_resolver=_resolve_package)

        def _resolve_channel(kind: str):
            if kind == "telegram": return _telegram_channel
            if kind == "email": return _email_channel
            if kind == "max": return _max_channel
            raise ValueError(f"unknown channel_kind: {kind}")

        _outbox_worker = OutboxWorker(db_config=_automation_db, worker_id="outbox-worker-main", channel_resolver=_resolve_channel)

        from omweb.automation.workers.inbox_worker import InboxWorker
        _inbox_worker = InboxWorker(
            db_config=_automation_db,
            worker_id="inbox-worker-main",
            batch_size=_settings.inbox_batch_size,
            idle_sleep_seconds=(
                _settings.inbox_worker_idle_sleep_seconds
            ),
            retry_after_seconds=(
                _settings.inbox_retry_after_seconds
            ),
        )

        from omweb.automation.workers.scheduler_worker import SchedulerWorker
        _scheduler_worker = SchedulerWorker(db_config=_automation_db, worker_id="scheduler-worker-main")

        from omweb.automation.workers.knowledge_worker import KnowledgeWorker
        from omweb.project_manager import project_manager as _pm

        async def _list_project_ids_for_knowledge() -> list[str]:
            try:
                lister = getattr(_pm, "list_projects", None)
                if callable(lister):
                    result = lister()
                    if asyncio.iscoroutine(result): result = await result
                    if isinstance(result, list):
                        ids: list[str] = []
                        for entry in result:
                            pid = entry.get("id") if isinstance(entry, dict) else getattr(entry, "id", None)
                            if isinstance(pid, str) and pid.strip(): ids.append(pid)
                        return ids
            except Exception as exc:
                logger.warning("KnowledgeWorker: project_manager.list_projects() failed (%s); falling back to filesystem scan.", exc)
            projects_root = STORAGE_ROOT / "projects"
            if not projects_root.is_dir(): return []
            return sorted(child.name for child in projects_root.iterdir() if child.is_dir() and not child.name.startswith("."))

        def _resolve_project_workspace_for_knowledge(project_id: str) -> Path:
            project = _pm.get_project(project_id)
            if not isinstance(project, dict): raise FileNotFoundError(f"Project not found: {project_id}")
            workspace_type = str(project.get("workspace_type") or "internal").strip().lower()
            if workspace_type == "internal": return STORAGE_ROOT / "projects" / project_id / "workspace"
            if workspace_type == "external":
                configured = project.get("workspace_path")
                if not isinstance(configured, str) or not configured.strip(): raise FileNotFoundError(f"External workspace path is not configured for project {project_id!r}.")
                return Path(configured).expanduser().resolve()
            raise ValueError(f"Invalid workspace_type for project {project_id!r}: {workspace_type!r}")

        _knowledge_worker = KnowledgeWorker(
            db_config=_automation_db, worker_id="knowledge-worker-main",
            project_provider=_list_project_ids_for_knowledge,
            workspace_resolver=_resolve_project_workspace_for_knowledge,
        )

        from omweb.automation.workers.run_worker import RunWorker
        from omweb.automation.application.nodes.catalog import NodeCatalog
        from omweb.automation.application.nodes.runtime_catalog import set_runtime_catalog
        from omweb.automation.builtins.core import register_builtin_nodes

        _node_catalog = NodeCatalog()
        register_builtin_nodes(_node_catalog)

        from omweb.automation.builtins.integrations.ai import register_ai_nodes
        from omweb.automation.builtins.integrations.email import register_email_nodes
        from omweb.automation.builtins.integrations.http import register_http_nodes
        from omweb.automation.builtins.integrations.telegram import register_telegram_nodes
        from omweb.automation.builtins.integrations.agent import register_agent_nodes
        from omweb.automation.builtins.integrations.web_search import register_web_search_nodes
        from omweb.automation.builtins.integrations.tools_provider import register_tools_provider_nodes
        from omweb.automation.builtins.integrations.skills_provider import register_skills_provider_nodes
        from omweb.automation.builtins.integrations.mcp_provider import register_mcp_provider_nodes
        from omweb.automation.builtins.integrations.knowledge_search import register_knowledge_search_nodes
        from omweb.automation.builtins.integrations.tasks_list import register_tasks_list_nodes
        from omweb.automation.builtins.integrations.tasks_create import register_tasks_create_nodes
        from omweb.automation.builtins.integrations.notebook import register_notebook_list_nodes, register_notebook_read_nodes
        from omweb.automation.builtins.integrations.memory_read import register_memory_read_nodes
        from omweb.automation.builtins.integrations.max import register_max_nodes
        from omweb.automation.builtins.integrations.case_create import (
            register_case_create_nodes,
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
        register_tasks_create_nodes(_node_catalog)
        register_notebook_list_nodes(_node_catalog)
        register_notebook_read_nodes(_node_catalog)
        register_memory_read_nodes(_node_catalog)
        register_max_nodes(_node_catalog)
        register_case_create_nodes(_node_catalog)
        set_runtime_catalog(_node_catalog)
        logger.info("Node catalog initialized: %d node definition(s) registered.", len(_node_catalog))

        from omweb.automation.adapters.models.peldrun_model_gateway import PeldrunModelGateway
        from omweb.automation.adapters.models.vault_resolver import VaultResolver
        from omweb.automation.adapters.persistence.repositories.approval_repo import SqlApprovalRepository
        from omweb.automation.adapters.persistence.repositories.automation_repo import SqlAutomationRepository
        from omweb.automation.adapters.persistence.repositories.budget_repo import SqlBudgetRepository
        from omweb.automation.adapters.persistence.repositories.policy_repo import SqlPolicyRepository
        from omweb.automation.application.actions.broker import PolicyBroker
        from omweb.automation.application.actions.session_bound_outbox_adapter import SessionBoundOutboxAdapter
        from omweb.automation.application.workflows.step_dispatcher import StepDispatcher

        _vault_resolver = VaultResolver()

        from omweb.tools.registry import tool_registry as _tool_registry
        _agent_adapter = None
        try:
            from omweb.automation.adapters.agents.peldrun_agent_adapter import PeldrunAgentAdapter
            _agent_adapter = PeldrunAgentAdapter(vault_resolver=_vault_resolver, tool_registry=_tool_registry)
            logger.info("Agent runtime adapter initialized (headless PELDRUN core).")
        except Exception as _agent_err:
            logger.warning("Agent runtime adapter initialization failed (agent.run nodes will fail until this is fixed): %s", _agent_err)

        def _build_dispatcher_for_run(run, automation, session) -> StepDispatcher:
            gateway = PeldrunModelGateway(_vault_resolver)
            broker = PolicyBroker(
                approval_port=SqlApprovalRepository(session), policy_repo=SqlPolicyRepository(session),
                automation_repo=SqlAutomationRepository(session), budget_port=SqlBudgetRepository(session),
            )
            delivery = SessionBoundOutboxAdapter(session)
            return StepDispatcher(
                model_gateway=gateway, default_model=automation.model, policy_broker=broker,
                automation_id=automation.id, project_id=automation.project_id, delivery_port=delivery,
            )

        async def _build_services_for_run(run, automation, session):
            from omweb.automation.ports.execution_services import ExecutionServices
            gateway = PeldrunModelGateway(_vault_resolver)
            broker = PolicyBroker(
                approval_port=SqlApprovalRepository(session), policy_repo=SqlPolicyRepository(session),
                automation_repo=SqlAutomationRepository(session), budget_port=SqlBudgetRepository(session),
            )
            delivery = SessionBoundOutboxAdapter(session)
            project_context = None
            memory_source = None

            if automation.project_id:
                from omweb.automation.adapters.project.knowledge_adapter import KnowledgeAdapter
                from omweb.automation.adapters.project.instructions_adapter import InstructionsAdapter
                from omweb.automation.adapters.project.tasks_adapter import build_tasks_adapter
                from omweb.automation.adapters.project.composite_project_context_adapter import CompositeProjectContextAdapter
                project_context = CompositeProjectContextAdapter(
                    project_id=automation.project_id,
                    knowledge=KnowledgeAdapter(_resolve_project_workspace_for_knowledge),
                    instructions=InstructionsAdapter(config_loader=_pm.get_project),
                    tasks=build_tasks_adapter(),
                )
                try:
                    from omweb.memory import get_memory_service
                    from omweb.automation.adapters.project.memory_adapter import MemoryAdapter
                    _mem_svc = get_memory_service()
                    if _mem_svc is not None: memory_source = MemoryAdapter(_mem_svc)
                except Exception as exc:
                    logger.warning("Could not attach MemorySource to run (run=%s, project=%s): %s", run.id, automation.project_id, exc)

            knowledge_source = None
            if automation.project_id:
                try:
                    from omweb.automation.adapters.knowledge.fts_knowledge_search_adapter import FtsKnowledgeSearchAdapter
                    knowledge_source = FtsKnowledgeSearchAdapter(session)
                except Exception as _ks_err:
                    logger.warning("Could not build KnowledgeSearchAdapter for run=%s project=%s: %s", run.id, automation.project_id, _ks_err)

            notebook_source = None
            if automation.project_id:
                try:
                    from omweb.automation.adapters.project.notebook_adapter import NotebookAdapter
                    notebook_source = NotebookAdapter(_resolve_project_workspace_for_knowledge)
                except Exception as _nb_err:
                    logger.warning("Could not build NotebookAdapter for run=%s project=%s: %s", run.id, automation.project_id, _nb_err)

            # Load the automation's permission policy so the
            # agent adapter can enforce it on RESTRICTED tools.
            # ``parse_permissions`` is fail-closed: a missing or
            # malformed policy yields EMPTY_PERMISSIONS, which
            # causes every RESTRICTED tool to be denied at run
            # time. SAFE tools (knowledge_search, web_search,
            # notebook_*, tasks_list, etc.) are unaffected.
            from omweb.automation.shared.security.permissions import (
                parse_permissions as _parse_permissions,
            )
            _permission_set = _parse_permissions(
                getattr(automation, "policies", None)
            )

            return ExecutionServices(
                policy_broker=broker, delivery_port=delivery, model_gateway=gateway,
                automation_id=automation.id, project_id=automation.project_id, default_model=automation.model,
                project_context=project_context, memory_source=memory_source, knowledge_source=knowledge_source,
                notebook_source=notebook_source, agent_runner=_agent_adapter, tool_registry=_tool_registry,
                permission_set=_permission_set,
                session_factory=_automation_db.session_factory,
            )

        from omweb.automation.adapters.secrets.credential_resolver_adapter import CredentialResolverAdapter
        from omweb.automation.adapters.secrets.os_keyring import build_default_secret_store

        def _build_secret_store_for_session(session):
            return build_default_secret_store(
                session=session,
                data_dir=(getattr(_automation_paths, "root", None) or _automation_paths.db_path.parent),
            )

        async def _resolve_credentials_for_run(refs: tuple[str, ...], automation_id: str | None) -> dict[str, str]:
            resolver = CredentialResolverAdapter(
                session_factory=_automation_db.session_factory,
                secret_store_factory=_build_secret_store_for_session,
                automation_id=automation_id,
            )
            return await resolver.resolve(refs)

        _run_worker = RunWorker(
            db_config=_automation_db, worker_id="run-worker-main", catalog=_node_catalog,
            service_factory=_build_services_for_run, credential_resolver=_resolve_credentials_for_run,
            lease_duration_seconds=_settings.run_lease_duration_seconds,
            idle_sleep_seconds=_settings.run_idle_sleep_seconds,
            recover_interval_seconds=_settings.run_recover_interval_seconds,
        )

        from omweb.automation.workers.recovery_worker import RecoveryWorker
        _recovery_worker = RecoveryWorker(db_config=_automation_db, worker_id="recovery-worker-main")

        from omweb.automation.workers.case_archive_worker import CaseArchiveWorker
        _case_archive_worker = CaseArchiveWorker(
            db_config=_automation_db,
            worker_id="case-archive-worker-main",
        )

        from omweb.automation.workers.connector_poller import ConnectorPoller
        _connector_poller = ConnectorPoller(
            db_config=_automation_db, runtime=_connector_runtime, worker_id="connector-poller-main",
            poll_interval_seconds=_settings.connector_poll_interval_seconds, max_messages_per_poll=100, supervisor=_connector_supervisor,
            automation_data_dir=(getattr(_automation_paths, "root", None) or _automation_paths.db_path.parent),
        )

        from omweb.automation.workers.supervisor import WorkerSupervisor
        _worker_supervisor = WorkerSupervisor({
            "connector_poller": _connector_poller.run, "inbox": _inbox_worker.run,
            "scheduler": _scheduler_worker.run, "knowledge": _knowledge_worker.run,
            "recovery": _recovery_worker.run, "run": _run_worker.run, "outbox": _outbox_worker.run,
            "case_archive": _case_archive_worker.run,
        })
        await _worker_supervisor.start()

        try:
            from sqlalchemy import delete as _sql_delete, select as _sql_select
            from omweb.automation.adapters.persistence.models.event import EventSubscriptionModel as _EventSubModel
            from omweb.automation.adapters.persistence.models.automation import AutomationModel as _AutomationModel
            async with _automation_db.session_factory() as _cleanup_sess:
                _live_ids_subq = _sql_select(_AutomationModel.id)
                _result = await _cleanup_sess.execute(_sql_delete(_EventSubModel).where(~_EventSubModel.automation_id.in_(_live_ids_subq)))
                _deleted = int(_result.rowcount or 0)
                await _cleanup_sess.commit()
                if _deleted > 0: logger.info("Orphan event_subscriptions cleaned: %d subscription(s) pointed at deleted automations and were removed.", _deleted)
                else: logger.debug("Orphan event_subscriptions: none found.")
        except Exception as _cleanup_err:
            logger.warning("Orphan event_subscription cleanup failed (non-fatal): %s", _cleanup_err)

        app.state.connector_runtime = _connector_runtime
        app.state.connector_supervisor = _connector_supervisor
        app.state.channel_resolver = _resolve_channel
        app.state.worker_supervisor = _worker_supervisor
        app.state.connector_poller = _connector_poller
        app.state.outbox_worker = _outbox_worker
        app.state.inbox_worker = _inbox_worker
        app.state.scheduler_worker = _scheduler_worker
        app.state.knowledge_worker = _knowledge_worker
        app.state.recovery_worker = _recovery_worker
        app.state.case_archive_worker = _case_archive_worker
        app.state.automation_settings_store = _settings_store
        logger.info("Automation platform initialized: db=%s (outbox worker running)", _automation_paths.db_path)
    except Exception as exc:
        app.state.automation_db = None
        app.state.automation_paths = None
        app.state.connector_runtime = None
        app.state.connector_supervisor = None
        app.state.channel_resolver = None
        logger.error("Automation platform bootstrap failed (non-fatal; automation unavailable until restart): %s", exc, exc_info=True)

    # 1. Start Resource Monitor subsystem
    try:
        from omweb.services.resource_monitor_service import get_resource_monitor_service
        monitor_service = get_resource_monitor_service()
        await monitor_service.start(app_version="1.0.0")
        logger.info("ResourceMonitorService started cleanly on startup.")
    except Exception as exc:
        logger.error("Failed to start ResourceMonitorService on startup: %s", exc, exc_info=True)

    # 1b. Skills subsystem cleanup
    try:
        from omweb.skills.manager import skill_manager
        cleanup_report = skill_manager.cleanup_orphans()
        logger.info("Skill subsystem cleanup on startup: %s", cleanup_report)
        try:
            skill_manager.list_skills()
            broken = skill_manager.list_broken_skills()
            if broken: logger.warning("Skills subsystem reports %d broken package(s) on startup: %s", len(broken), list(broken.keys()))
        except Exception as warm_err:
            logger.warning("Skill registry warm-up failed on startup: %s", warm_err)

        import os as _os_local
        _pd_raw = _os_local.getenv("PELDRUN_PROGRESSIVE_DISCLOSURE")
        _pd_effective = _pd_raw if _pd_raw is not None else "true (default)"
        _pd_enabled = (_pd_raw or "true").lower() in ("1", "true", "yes")
        logger.info("Skills progressive disclosure: %s (PELDRUN_PROGRESSIVE_DISCLOSURE=%s).", "ENABLED" if _pd_enabled else "DISABLED", _pd_effective)
    except Exception as exc:
        logger.warning("Skill subsystem initialization failed on startup: %s", exc, exc_info=True)

    # 2. Start the periodic temp-artifact cleaner.
    try:
        from omweb.services.temp_artifacts_cleaner import temp_artifacts_cleaner
        await temp_artifacts_cleaner.start()
        logger.info("TempArtifactsCleaner started cleanly on startup.")
    except Exception as exc:
        logger.warning("Failed to start TempArtifactsCleaner on startup: %s", exc, exc_info=True)

    # 3. Discover Provider Packages installed as pip entry points.
    try:
        from peldrun.llm.providers import ensure_external_providers_discovered
        _discovered = ensure_external_providers_discovered()
        if _discovered: logger.info("Discovered %d external provider package(s) on startup.", _discovered)
    except Exception as exc:
        logger.warning("External provider discovery failed on startup (non-fatal): %s", exc)

    # 4. Register installed Provider Packages as runtime adapters.
    try:
        from peldrun.llm.providers.custom_plugin import ensure_plugin_providers_registered
        _plugins = ensure_plugin_providers_registered()
        if _plugins: logger.info("Registered %d provider package(s) as runtime adapters.", _plugins)
    except Exception as exc:
        logger.warning("Provider package registration failed on startup (non-fatal): %s", exc, exc_info=True)

    return _batch_scheduler
