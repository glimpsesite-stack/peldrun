# backend/omweb/automation/application/nodes/runtime_catalog.py

"""Process-global NodeCatalog singleton.

The NodeCatalog is built once at startup (in main.py's lifespan) and
is read-only afterward. This module exposes it via a set/get pair so:

    * Bootstrap code (main.py) populates it after building the catalog.
    * API endpoints (nodes.py, workflow_graphs.py) read it via a
      FastAPI dependency without needing app.state plumbing.
    * Tests can install a minimal catalog via set_runtime_catalog()
      without spinning up the full app.

The singleton is intentionally NOT auto-initialized: importing this
module must not trigger any I/O. If no catalog has been installed, a
RuntimeError is raised on first access with a clear message — silent
fallback to an empty catalog would hide startup bugs.
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog


_catalog: NodeCatalog | None = None


def set_runtime_catalog(catalog: NodeCatalog) -> None:
    """Install the process-wide NodeCatalog.

    Called exactly once from main.py's lifespan after
    ``register_builtin_nodes(catalog)``. Tests may call it multiple
    times to swap catalogs — the last one wins.
    """
    global _catalog
    _catalog = catalog


def get_runtime_catalog() -> NodeCatalog:
    """Return the process-wide NodeCatalog.

    Raises:
        RuntimeError: if no catalog has been installed. This is a
            startup wiring bug, not a runtime error — the message
            points to the exact call site that must run first.
    """
    if _catalog is None:
        raise RuntimeError(
            "NodeCatalog has not been initialized. Call "
            "set_runtime_catalog() from the application lifespan "
            "before serving requests."
        )
    return _catalog


def has_runtime_catalog() -> bool:
    """True when a catalog is installed. Used by health checks."""
    return _catalog is not None


def reset_runtime_catalog_for_tests() -> None:
    """Clear the singleton. Intended for test teardown only."""
    global _catalog
    _catalog = None


__all__ = [
    "get_runtime_catalog",
    "has_runtime_catalog",
    "reset_runtime_catalog_for_tests",
    "set_runtime_catalog",
]
