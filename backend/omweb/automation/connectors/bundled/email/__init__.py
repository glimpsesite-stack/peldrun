# backend/omweb/automation/connectors/bundled/email/__init__.py

"""Bundled email connector (IMAP inbound, SMTP outbound).

The package is intentionally split:

  * ``connector.py``  -- the JSON-RPC entry point the supervisor
                         launches. Not imported here so this
                         module stays cheap.
  * ``parsing.py``    -- pure functions that turn a raw RFC 822
                         message into normalized fields.
                         Side-effect free, testable without a
                         network.
  * ``manifest.json`` -- the capability declaration consumed by
                         ``connectors/manifest.py``.

``Connector`` is exported lazily so importing this package does
not require ``imaplib`` or ``smtplib`` to be importable -- the
manifest reader and tests that only touch ``parsing`` should not
pay for the connector's dependencies.
"""

from __future__ import annotations

from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from omweb.automation.connectors.bundled.email.connector import (
        Connector,
    )


def __getattr__(name: str):
    if name == "Connector":
        from omweb.automation.connectors.bundled.email.connector import (
            Connector,
        )
        return Connector
    raise AttributeError(
        f"module {__name__!r} has no attribute {name!r}"
    )


__all__ = ["Connector"]
