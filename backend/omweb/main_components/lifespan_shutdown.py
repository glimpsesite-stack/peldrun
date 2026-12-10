# Relative path: backend/omweb/main_components/lifespan_shutdown.py
"""
Contains all graceful shutdown logic executed during application termination.
"""
import asyncio
import logging
from typing import Optional
from fastapi import FastAPI
from omweb.automation.shared.db.session import dispose_database
from omweb.memory.jobs.batch_scheduler import BatchScheduler

logger = logging.getLogger("omweb.main")

async def execute_shutdown(app: FastAPI, _batch_scheduler: Optional[BatchScheduler]):
    """Executes all shutdown blocks in the correct dependency order."""

    # 0. Shutdown automation platform FIRST on the way down.
    try:
        _supervisor = getattr(app.state, "worker_supervisor", None)
        if _supervisor is not None:
            try:
                await _supervisor.stop(timeout_seconds=25.0)
                logger.info("Worker supervisor stopped cleanly.")
            except Exception as exc:
                logger.warning("Worker supervisor shutdown failed: %s", exc)
            app.state.worker_supervisor = None

        _connector_runtime = getattr(app.state, "connector_runtime", None)
        if _connector_runtime is not None:
            try:
                await _connector_runtime.stop_all()
                logger.info("Connector runtime stopped cleanly.")
            except Exception as exc:
                logger.warning("Connector runtime shutdown failed: %s", exc)
            app.state.connector_runtime = None
            app.state.connector_supervisor = None

        _auto_db = getattr(app.state, "automation_db", None)
        if _auto_db is not None:
            await dispose_database(_auto_db)
            logger.info("Automation database engine disposed cleanly.")
        app.state.automation_db = None
    except Exception as exc:
        logger.warning("Automation platform shutdown failed (non-fatal): %s", exc, exc_info=True)

    # 1. Terminate active MCP subprocesses BEFORE anything else.
    try:
        from omweb.extensions.mcp_pool import mcp_session_pool
        await asyncio.wait_for(mcp_session_pool.close_all(), timeout=30.0)
        logger.info("McpSessionPool closed cleanly on shutdown.")
    except asyncio.TimeoutError:
        logger.warning("McpSessionPool.close_all() exceeded 30s during shutdown; any surviving subprocesses will be reaped by the OS.")
    except Exception as exc:
        logger.warning("Failed to close McpSessionPool on shutdown: %s", exc)

    # 2. Stop the temp-artifact cleaner.
    try:
        from omweb.services.temp_artifacts_cleaner import temp_artifacts_cleaner
        await temp_artifacts_cleaner.stop()
        logger.info("TempArtifactsCleaner stopped cleanly on shutdown.")
    except Exception as exc:
        logger.warning("Failed to stop TempArtifactsCleaner on shutdown: %s", exc)

    # 3. Shutdown Resource Monitor subsystem
    try:
        from omweb.services.resource_monitor_service import get_resource_monitor_service
        await get_resource_monitor_service().shutdown()
        logger.info("ResourceMonitorService shut down cleanly.")
    except Exception as exc:
        logger.warning("Failed to shutdown ResourceMonitorService on shutdown: %s", exc)

    # 3. Close BrowserSessionManager
    try:
        from peldrun.tools.builtins.browser_interactive.session import get_session_manager
        await get_session_manager().close()
        logger.info("BrowserSessionManager closed cleanly on shutdown.")
    except Exception as exc:
        logger.warning("Failed to close BrowserSessionManager on shutdown: %s", exc)

    # 3a. Stop the Embedding Worker (Phase 4)
    try:
        from omweb.memory import get_memory_service
        _emb_svc = get_memory_service()
        if _emb_svc is not None:
            await _emb_svc.stop_embedding_worker(timeout_seconds=30)
    except Exception as exc:
        logger.warning("Memory embedding worker stop failed on shutdown (non-fatal): %s", exc)

    # 3-prior. Stop the Auto-Batch Scheduler
    if _batch_scheduler is not None:
        try:
            await _batch_scheduler.stop(timeout_seconds=10)
            logger.info("BatchScheduler stopped cleanly.")
        except Exception as exc:
            logger.warning("Batch scheduler stop failed (non-fatal): %s", exc)
        _batch_scheduler = None

    # 3b. Stop the Memory Extraction Worker
    try:
        from omweb.memory import get_memory_service
        _mem_svc = get_memory_service()
        if _mem_svc is not None:
            await _mem_svc.stop_extraction_worker(timeout_seconds=30)
    except Exception as exc:
        logger.warning("Memory extraction worker stop failed on shutdown (non-fatal): %s", exc)

    # 4. Shutdown the Memory Subsystem (P1.7).
    try:
        from omweb.memory import shutdown_memory_service
        await shutdown_memory_service()
        logger.info("MemoryService shut down cleanly on shutdown.")
    except Exception as exc:
        logger.warning("Failed to shutdown MemoryService on shutdown: %s", exc)
