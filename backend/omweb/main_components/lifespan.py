# Relative path: backend/omweb/main_components/lifespan.py
"""
Application lifespan context manager.
Coordinates the execution of startup and shutdown sequences.
"""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from omweb.main_components.lifespan_startup import execute_startup
from omweb.main_components.lifespan_shutdown import execute_shutdown

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifespan context.
    Delegates to specialized startup and shutdown modules.
    """
    _batch_scheduler = await execute_startup(app)
    yield
    await execute_shutdown(app, _batch_scheduler)
