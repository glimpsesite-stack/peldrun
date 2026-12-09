# backend/omweb/automation/connectors/bundled/max/__init__.py

"""Bundled MAX (max.ru) connector package.

Registers the MAX connector with the automation connector
registry. The connector speaks the MAX Bot API
(``platform-api2.max.ru``) via ``httpx``. Supports two
delivery modes:

  * ``webhook``  -- production. MAX POSTs updates to
                    ``/api/webhook/max`` on a public HTTPS
                    endpoint. Requires a trusted TLS certificate
                    and a public domain.
  * ``polling``  -- local development. Long-polls
                    ``GET /updates`` on the backend side. No
                    public endpoint, no TLS, no domain.
                    Limited to 2 RPS and 24h event TTL — MAX
                    documentation explicitly says this mode
                    is for development only.

Both modes feed the same ``inbox_events`` table, so
``InboxWorker``, ``dispatch_inbound_event``, ``agent.run``,
and the rest of the pipeline are unaffected.
"""

from __future__ import annotations

from omweb.automation.connectors.bundled.max.connector import (
    MaxConnector,
)

__all__ = ["MaxConnector"]
