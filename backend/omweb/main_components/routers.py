# Relative path: backend/omweb/main_components/routers.py
"""
Mounts all canonical REST routers and static files to the FastAPI application.
"""
from pathlib import Path
from fastapi.staticfiles import StaticFiles
from omweb.config import STORAGE_ROOT
from omweb.automation.api.v1.router import router as automation_router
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
from omweb.memory.api.memory_crud import router as memory_crud
from omweb.memory.api import memory_agentic
from omweb.routers.store import bundles as store_bundles
from omweb.routers.store import extensions as store_extensions
from omweb.routers.store import providers as store_providers
from omweb.main_components.app_core import app

# Mount Canonical Routers
app.include_router(chats.router, prefix="/api/chats", tags=["chats"])
app.include_router(run.router, prefix="/api/run", tags=["run"])
app.include_router(status.router, prefix="/api/status", tags=["status"])
app.include_router(config_rtr.router, prefix="/api/config", tags=["config"])
app.include_router(catalog_rtr.router, prefix="/api/catalog", tags=["catalog"])
app.include_router(generative_ui_rtr.router, prefix="/api/config", tags=["config", "generative-ui"])
app.include_router(runtime_settings_rtr.router)
app.include_router(search_rtr.router, prefix="/api/search", tags=["search"])
app.include_router(image_proxy_rtr.router, prefix="/api/search", tags=["search", "image-proxy"])
app.include_router(generated_media_rtr.router, prefix="/api", tags=["generated-media"])
app.include_router(files.router, prefix="/api/files", tags=["files"])
app.include_router(mcp.router, prefix="/api/mcp", tags=["mcp"])
app.include_router(setup.router, prefix="/api/setup", tags=["setup"])
app.include_router(storage.router, prefix="/api/storage", tags=["storage"])
app.include_router(store_extensions.router, prefix="/api/store/extensions", tags=["store", "extensions"])
app.include_router(store_rtr.router, prefix="/api/store", tags=["store"])
app.include_router(store_bundles.router, prefix="/api/store/tools", tags=["store", "bundles"])
app.include_router(store_providers.router, prefix="/api/store/providers", tags=["store", "providers"])
app.include_router(memory_rtr.router, prefix="/api/memory", tags=["memory"])
app.include_router(memory_agentic.router, prefix="/api/memory", tags=["memory", "agentic"])
app.include_router(memory_crud, prefix="/api/memory", tags=["memory", "crud"])
app.include_router(skills_rtr.catalog_router, prefix="/api/skills", tags=["skills", "catalog"])
app.include_router(skills_rtr.router, prefix="/api/skills", tags=["skills"])
app.include_router(telemetry.router, prefix="/api/telemetry", tags=["telemetry"])
app.include_router(system_rtr.router, prefix="/api/system", tags=["system"])
app.include_router(source_control.router)
app.include_router(projects.router)
app.include_router(project_knowledge.router)
app.include_router(resource_monitor.router)
app.include_router(mcp_auth.router)

# Mount Storage Filesystem for Deliverables and Downloads
STORAGE_ROOT.mkdir(parents=True, exist_ok=True)
app.mount("/storage", StaticFiles(directory=str(STORAGE_ROOT)), name="storage")

# Automation Platform router (V1)
app.include_router(automation_router, prefix="/api/automation/v1", tags=["automation"])

# V2 automation API (graph platform)
from omweb.automation.api.v2.router import router as automation_v2_router
app.include_router(automation_v2_router, prefix="/api/automation/v2", tags=["automation-v2"])

# MAX webhook and cert routers
from omweb.automation.routers.webhook_max import router as max_webhook_router
from omweb.automation.routers.max_cert import router as max_cert_router
app.include_router(max_cert_router)
app.include_router(max_webhook_router)
