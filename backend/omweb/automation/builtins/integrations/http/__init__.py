# backend/omweb/automation/builtins/integrations/http/__init__.py

"""HTTP integration node — makes outbound HTTP requests.

Exposes a single ``register_http_nodes()`` function called from
``main.py``'s lifespan after ``register_builtin_nodes()``.

Design decisions
----------------
* **Self-contained.** Unlike Telegram/Email nodes, this executor
  does not depend on ``ExecutionServices`` — it uses ``httpx``
  directly. This makes it usable from any runtime context,
  including the ``/test`` endpoint and unit tests.
* **SSRF-safe by default.** Blocks private IP ranges, cloud
  metadata endpoints, non-HTTP protocols, and DNS-rebinding
  attacks. Users who need to call private endpoints must wait
  for the URL allow-list feature (Phase 6.5).
* **No credentials wired yet.** The node accepts a ``credential_refs["auth"]``
  slot in the definition, but credential resolution is not yet
  wired into ``GraphExecutor``. Executors that find credentials
  empty when ``auth`` is declared will emit a clear error. This
  is fixed in Phase 6.5 (credential resolver integration).
"""

from __future__ import annotations

from omweb.automation.application.nodes.catalog import NodeCatalog
from omweb.automation.application.nodes.register import register_node
from omweb.automation.builtins.integrations.http.definition import (
    HTTP_REQUEST_DEFINITION,
)
from omweb.automation.builtins.integrations.http.executor import (
    HttpRequestExecutor,
)


def register_http_nodes(catalog: NodeCatalog) -> None:
    """Register all HTTP integration nodes on ``catalog``."""
    register_node(
        catalog,
        definition=HTTP_REQUEST_DEFINITION,
        executor=HttpRequestExecutor(),
    )


__all__ = ["register_http_nodes"]
