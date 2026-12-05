# backend/omweb/automation/application/connections/__init__.py

"""Connection lifecycle use cases.

Each module in this package exposes ONE verb-first function that
performs a single step of the connection lifecycle:

  * ``create.create_connection``  -- persist a new row.
  * ``list.list_connections``     -- read with filters.
  * ``test.test_connection``      -- channel-level connectivity probe.
  * ``start.start_connection``    -- spawn the connector process.
  * ``stop.stop_connection``      -- terminate the connector process.

Design notes
------------

1. **Use cases take a ``session`` (not ``db_config``).** The
   caller owns the transaction boundary. This mirrors the pattern
   used by every other writing use case in the codebase and keeps
   the use case testable with a plain ``AsyncSession``.

2. **No ``commit()`` inside a use case.** The repository layer
   uses ``flush()`` only (see ADR-005). The endpoint that opens
   the session is the single owner of the commit.

3. **No imports of ``adapters/`` from ``application/`` at module
   level beyond ``connector_repo``.** The connector repo is the
   one exception -- it is not yet behind a port. Phase 12 will
   introduce ``ports/connector.py`` and this package will be
   updated to depend on the protocol instead. Documented here so
   the deviation is intentional, not accidental.
"""
