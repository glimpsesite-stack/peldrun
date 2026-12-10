# Relative path: backend/omweb/main.py
"""
PELDRUN Web FastAPI Application Entrypoint.

This file serves as the orchestration layer for the FastAPI application.
The heavy lifting has been split into the `main_components` package to
improve maintainability and readability:

- `main_components/app_core.py`:
  FastAPI instance creation, global exception handlers, and CORS middleware.

- `main_components/routers.py`:
  Mounting of all canonical REST routers and static files.

- `main_components/lifespan.py`:
  The lifespan context manager that coordinates startup and shutdown.

- `main_components/lifespan_startup.py`:
  All startup initialization logic (Memory, Automation, Workers, etc.).

- `main_components/lifespan_shutdown.py`:
  All graceful shutdown logic for subsystems and workers.
"""
from __future__ import annotations

# =====================================================================
# MUST be the very first executable statement in this module.
# Forces UTF-8 encoding on stdout/stderr and all logging handlers so
# that non-ASCII content returned by providers never raises
# UnicodeEncodeError on Windows consoles.
# =====================================================================
from omweb._unicode_setup import install_utf8_console
install_utf8_console()

import logging
from fastapi import FastAPI

# Import core application instance
from omweb.main_components.app_core import app

# Import and attach the lifespan context manager
from omweb.main_components.lifespan import lifespan
app.router.lifespan_context = lifespan

# Register built-in Git providers globally on startup
from integrations.source_control.providers import register_builtin_providers
register_builtin_providers()

# Attach the bundle manager to the tool registry so installed bundles
# are discoverable by the agent runtime.
from omweb.routers.store.bundles import get_bundle_manager
from omweb.tools.registry import tool_registry as _tool_registry
_tool_registry.set_bundle_manager(get_bundle_manager())

# Import the routers module to trigger all router mounting side-effects
import omweb.main_components.routers  # noqa: F401

logger = logging.getLogger("omweb.main")


@app.get("/api/health")
async def health_check():
    """Universal health ping endpoint."""
    return {"status": "ok", "app": "peldrun-core", "version": "1.0.0"}


@app.get("/")
async def root():
    return {"message": "peldrun Web Backend is running"}
