# backend/omweb/automation/migrations/env.py

"""Alembic environment for the automation database.

Responsibilities:
  * Load `Base.metadata` from the automation ORM models.
  * Inject the real SQLite URL from `AutomationPaths.db_path` so no
    path is hardcoded in `alembic.ini`.
  * Apply the same PRAGMAs as the runtime engine (WAL, foreign_keys)
    so migrations behave identically to production connections.

Design notes:
  * Uses the SYNC engine (sqlite3 driver) for migrations — Alembic's
    offline/online contexts are synchronous by design. The runtime
    still uses `sqlite+aiosqlite` at app time.
  * `target_metadata` is populated defensively: if the ORM models
    package is not yet created (early Phase 1), migrations run with
    an empty metadata and `alembic_version` table only.
  * Idempotent: safe to run multiple times.

Invoked from `omweb/main.py` lifespan via
`command.upgrade(alembic_cfg, "head")` OR from CLI:
    alembic -c omweb/automation/alembic.ini upgrade head
"""

from __future__ import annotations

import os
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# ---------------------------------------------------------------------------
# sys.path bootstrap — allow running alembic from anywhere
# ---------------------------------------------------------------------------

_HERE = Path(__file__).resolve().parent           # .../automation/migrations
_AUTOMATION = _HERE.parent                        # .../automation
_BACKEND = _AUTOMATION.parent.parent              # .../backend

for entry in (str(_BACKEND),):
    if entry not in sys.path:
        sys.path.insert(0, entry)


# ---------------------------------------------------------------------------
# Alembic Config object
# ---------------------------------------------------------------------------

config = context.config

# Only reconfigure logging when Alembic is invoked as a CLI tool.
#
# When migrations run programmatically from `omweb.main.lifespan`
# (via `alembic.command.upgrade`), the parent process has ALREADY
# configured uvicorn + application logging. Calling `fileConfig`
# here — even with `disable_existing_loggers=False` — would still
# swap the root handler and silence access logs. The caller sets
# `attributes["configure_logger"] = False` to opt out entirely.
#
# `disable_existing_loggers=False` is a second guard: when running
# from the CLI, existing loggers (uvicorn, third-party) are kept
# alive so nothing the operator needs disappears.
if (
    config.config_file_name is not None
    and config.attributes.get("configure_logger", True)
):
    fileConfig(
        config.config_file_name,
        disable_existing_loggers=False,
    )


# ---------------------------------------------------------------------------
# Target metadata — populated from the ORM models package.
# If models aren't defined yet, we fall back to an empty MetaData so
# `alembic upgrade head` still works (creates only `alembic_version`).
# ---------------------------------------------------------------------------


def _load_target_metadata():  # noqa: ANN202
    try:
        from omweb.automation.shared.db.base import Base

        # Import model modules here so their tables register on Base.metadata.
        # Importing the package registers every model module on
        # Base.metadata. A failure here must be FATAL, not swallowed:
        # silently continuing with empty metadata would generate an
        # empty migration that misses tables, and the bug would only
        # surface at runtime when the ORM hits a missing table.
        import omweb.automation.adapters.persistence.models  # noqa: F401

        return Base.metadata
    except Exception as exc:  # noqa: BLE001
        # Fail loudly: silent empty metadata would be worse.
        raise RuntimeError(
            "Failed to load automation ORM metadata for Alembic."
        ) from exc


target_metadata = _load_target_metadata()


# ---------------------------------------------------------------------------
# URL resolution — injected from AutomationPaths, not from alembic.ini
# ---------------------------------------------------------------------------


def _resolve_db_path() -> Path:
    """Resolve the SQLite file path used for migrations.

    Precedence:
      1. `AUTOMATION_DB_PATH` env var (explicit override for tests/CI).
      2. `AutomationPaths.resolve(STORAGE_ROOT).db_path` (runtime path).
    """
    explicit = os.environ.get("AUTOMATION_DB_PATH")
    if explicit:
        return Path(explicit).expanduser().resolve()

    from omweb.config import STORAGE_ROOT
    from omweb.automation.shared.paths import AutomationPaths

    return AutomationPaths.resolve(STORAGE_ROOT).db_path.resolve()


def _inject_url() -> str:
    """Set the SQLAlchemy URL on the alembic config object."""
    db_path = _resolve_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Use the SYNC sqlite3 driver for migrations.
    url = f"sqlite:///{db_path.as_posix()}"
    config.set_main_option("sqlalchemy.url", url)
    return url


# ---------------------------------------------------------------------------
# Offline mode (generates SQL scripts without touching the DB)
# ---------------------------------------------------------------------------


def run_migrations_offline() -> None:
    url = _inject_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


# ---------------------------------------------------------------------------
# Online mode (executes migrations against the DB)
# ---------------------------------------------------------------------------


def _apply_sqlite_pragmas(dbapi_conn, _record) -> None:
    cur = dbapi_conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
    finally:
        cur.close()


def run_migrations_online() -> None:
    _inject_url()

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}) or {},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )

    from sqlalchemy import event

    event.listen(connectable, "connect", _apply_sqlite_pragmas)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            render_as_batch=True,  # SQLite requires batch mode for ALTERs.
        )
        with context.begin_transaction():
            context.run_migrations()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
