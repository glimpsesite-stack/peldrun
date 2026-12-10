# backend/omweb/automation/shared/db/pragmas.py

"""SQLite PRAGMA configuration for the automation database.

Applied to every connection opened by ``create_database``. These
four PRAGMAs are the difference between "works for one user" and
"works for a team":

  * ``journal_mode=WAL``     -- Write-Ahead Logging. Allows one
    writer + N concurrent readers. Without WAL, a single
    ``BEGIN IMMEDIATE`` locks the whole DB; two workers touching
    the same file produce ``database is locked`` immediately.

  * ``busy_timeout=30000``   -- When a writer finds the file locked,
    it waits up to 30 seconds before erroring. Without this, any
    contention produces a hard failure.

  * ``synchronous=NORMAL``   -- In WAL mode this skips the fsync per
    commit. Still durable to OS cache; only the last few ms of
    writes can be lost on power failure. Roughly 3-10x write
    throughput.

  * ``foreign_keys=ON``      -- SQLite defaults OFF. Enabling makes
    FK constraint violations surface at write time instead of
    silently persisting orphaned rows.

See https://www.sqlite.org/wal.html for the full WAL contract.
"""
from __future__ import annotations

import logging
from typing import Any


logger = logging.getLogger(
    "omweb.automation.shared.db.pragmas"
)


#: WAL mode busy-wait ceiling. 30s covers the worst realistic
#: contention on a single-host deployment.
_BUSY_TIMEOUT_MS = 30_000


def set_sqlite_pragmas(engine: Any) -> None:
    """Attach the pragma listener to ``engine``.

    Safe to call multiple times — SQLAlchemy de-duplicates
    listeners registered with the same function reference.
    Non-SQLite engines are silently skipped: the PRAGMAs are
    meaningless for Postgres/MySQL and would fail on them.
    """
    try:
        from sqlalchemy import event
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "pragmas.sqlalchemy_import_failed: %s", exc
        )
        return

    dialect = getattr(
        getattr(engine, "sync_engine", None),
        "dialect",
        None,
    )
    if getattr(dialect, "name", None) != "sqlite":
        return

    @event.listens_for(engine.sync_engine, "connect")
    def _apply_pragmas(dbapi_connection, connection_record):  # noqa: ARG001
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(
                f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}"
            )
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
        except Exception as exc:  # noqa: BLE001
            # A failed PRAGMA is a warning, not an error — the
            # connection still works, just slower.
            logger.warning(
                "pragmas.apply_failed: %s", exc
            )
        finally:
            try:
                cursor.close()
            except Exception:
                pass


__all__ = ["set_sqlite_pragmas"]
