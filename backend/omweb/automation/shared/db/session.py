# backend/omweb/automation/shared/db/session.py

"""Async session factory for the automation database.

The session factory is a single module-level object built once per
process. It is the only sanctioned way to obtain an `AsyncSession`:
constructing sessions ad-hoc breaks the PRAGMA setup and Unit of Work
transaction semantics.

`async_sessionmaker` with `expire_on_commit=False` is required because
we return ORM objects to the API layer after commit, and re-fetching
inside the request handler would trigger N+1 queries.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from omweb.automation.shared.db.engine import build_engine
from omweb.automation.shared.db.pragmas import set_sqlite_pragmas


@dataclass(slots=True)
class DatabaseConfig:
    """Immutable database configuration bundled with the session factory.

    `db_path` is exposed so callers (health endpoint, backup scripts)
    can reference the actual file without reaching into SQLAlchemy
    internals.
    """

    db_path: Path
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]


def create_database(db_path: str | Path, *, echo: bool = False) -> DatabaseConfig:
    """Build the engine + session factory for the given SQLite file.

    Called exactly once from the application container during backend
    lifespan startup. Tests may call it multiple times against temp
    paths.

    PRAGMAs (WAL, busy_timeout, synchronous=NORMAL, foreign_keys=ON)
    are attached to the engine here so every connection opened from
    this factory inherits them automatically.
    """
    path = Path(db_path)
    engine = build_engine(path, echo=echo)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
        autoflush=False,
    )

    # Attach WAL + PRAGMA listeners. Must be called BEFORE the first
    # connection is opened (which happens on the first session use),
    # so doing it here — right after engine construction — is correct.
    set_sqlite_pragmas(engine)

    return DatabaseConfig(db_path=path, engine=engine, session_factory=factory)


async def dispose_database(config: DatabaseConfig) -> None:
    """Dispose the engine cleanly on shutdown.

    Must be called from lifespan teardown so WAL is checkpointed and
    open connections are closed. Failing to do so leaves `-wal` files
    behind on Windows.
    """
    await config.engine.dispose()
