# backend/omweb/automation/shared/db/engine.py

"""Async SQLite engine for the automation database.

The automation module uses a **separate** SQLite file (`automation.db`)
from the rest of PELDRUN (`omweb.db`). Reasons (plan §13.2):
  * WAL single-writer isolation between the two workload profiles,
  * independent Alembic migration stream,
  * backup/restore granularity,
  * blast-radius containment.

PRAGMAs applied on every connection:
  * `journal_mode=WAL`      — concurrent readers with one writer,
  * `synchronous=NORMAL`    — safe with WAL, much faster than FULL,
  * `foreign_keys=ON`       — SQLite defaults to OFF; must enforce,
  * `busy_timeout=5000`     — wait 5s before SQLITE_BUSY,
  * `temp_store=MEMORY`     — temp tables in memory.

Callers MUST use `build_engine()` once per process, and never construct
engines ad-hoc. `init_engine_pragmas()` is idempotent and safe to call
from unit tests that build throwaway engines.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


# ---------------------------------------------------------------------------
# SQLite URL helpers
# ---------------------------------------------------------------------------


def sqlite_url(db_path: str | Path) -> str:
    """Return an `sqlite+aiosqlite:///...` URL for a filesystem path."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite+aiosqlite:///{path.as_posix()}"


# ---------------------------------------------------------------------------
# PRAGMA application
# ---------------------------------------------------------------------------


def _apply_pragmas(dbapi_connection: object, _connection_record: object) -> None:
    """Apply the required PRAGMAs on each new DBAPI connection.

    Uses a raw cursor so it works for both sync and async engines because
    aiosqlite exposes a synchronous DBAPI layer to SQLAlchemy's event
    system via the underlying connection pool.
    """
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.execute("PRAGMA temp_store=MEMORY")
    finally:
        cursor.close()


def init_engine_pragmas(engine: AsyncEngine | Engine) -> None:
    """Attach the PRAGMA listener to an engine (async or sync).

    Idempotent: if already attached, no-op. Safe for tests that create
    temporary engines.
    """
    sync_engine = engine.sync_engine if isinstance(engine, AsyncEngine) else engine
    if event.contains(sync_engine, "connect", _apply_pragmas):
        return
    event.listen(sync_engine, "connect", _apply_pragmas)


# ---------------------------------------------------------------------------
# Engine builder
# ---------------------------------------------------------------------------


def build_engine(
    db_path: str | Path,
    *,
    echo: bool = False,
    pool_pre_ping: bool = True,
) -> AsyncEngine:
    """Build the automation AsyncEngine with all PRAGMAs applied.

    Args:
        db_path: Path to `automation.db` (created if missing).
        echo: When True, log all SQL — only use for debugging.
        pool_pre_ping: Verify connections before use; safe default for
            a long-lived worker process.

    Returns:
        A configured `AsyncEngine` ready for `async_sessionmaker`.
    """
    engine = create_async_engine(
        sqlite_url(db_path),
        echo=echo,
        future=True,
        pool_pre_ping=pool_pre_ping,
    )
    init_engine_pragmas(engine)
    return engine
