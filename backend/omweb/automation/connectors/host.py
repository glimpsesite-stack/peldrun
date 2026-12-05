# backend/omweb/automation/connectors/host.py

"""Connector Host -- implemented elsewhere; this file is a marker.

The plan (v2.0 §23.5) lists "Connector Host" as a component of the
Connector Platform. In this implementation the host role is split
across three existing modules, none of which is named ``host``:

  * ``adapters/connector_runtime/subprocess_runtime.py``
    -- owns the child process lifecycle: ``asyncio.create_subprocess``,
       stdin/stdout wiring, signal handling, and reaping. This is
       the "host" of the actual OS process.

  * ``connectors/rpc.py``
    -- owns the JSON-RPC 2.0 framing on the STDIO channel:
       length-prefix encoding, request/response correlation,
       and timeout handling. This is the "host protocol".

  * ``connectors/supervisor.py``
    -- owns the policy layer: manifest validation, source-hash
       verification, permission gating, and restart backoff.
       This is the "supervising host" the plan describes.

A future refactor that consolidates these into a single ``Host``
class would land here. Until then, this file deliberately contains
no code so that no importer accidentally depends on a placeholder
that will be replaced.

If you reached this file looking for connector process
management, look at ``supervisor.py`` first -- it is the public
entry point the API and connection use cases consume.
"""

from __future__ import annotations


#: Canonical names for the modules that together form the Host role.
HOST_COMPONENTS: tuple[str, ...] = (
    "omweb.automation.adapters.connector_runtime.subprocess_runtime",
    "omweb.automation.connectors.rpc",
    "omweb.automation.connectors.supervisor",
)


__all__ = ["HOST_COMPONENTS"]
