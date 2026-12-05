# backend/omweb/automation/shared/logging.py

"""Structured logging for the automation module.

Uses `structlog` for key-value context preservation across workers,
with automatic secret redaction on every emitted event. Workers,
adapters, and API handlers MUST use `get_logger(__name__)` rather than
the stdlib `logging` module so that:

  * correlation fields (run_id, step_id, automation_id) are attached
    once via `bind_context` and propagate everywhere,
  * secret leakage is prevented centrally,
  * JSON output is consistent with the PELDRUN backend.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog


# ---------------------------------------------------------------------------
# Secret redaction processor
# ---------------------------------------------------------------------------


_REDACT_KEYS = frozenset(
    {
        "password",
        "token",
        "secret",
        "api_key",
        "apikey",
        "authorization",
        "bot_token",
        "bot_secret",
        "client_secret",
        "access_token",
        "refresh_token",
        "private_key",
    }
)


def _redact_processor(
    _logger: Any, _method: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Redact any field whose key looks like a credential."""
    for key in list(event_dict.keys()):
        lowered = key.lower()
        if any(marker in lowered for marker in _REDACT_KEYS):
            event_dict[key] = "***"
    return event_dict


def _drop_none_processor(
    _logger: Any, _method: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Drop fields whose value is None to keep logs compact."""
    return {k: v for k, v in event_dict.items() if v is not None}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


_CONFIGURED = False


def configure_logging(*, level: str = "INFO", json_output: bool = True) -> None:
    """Configure structlog once for the automation process.

    Safe to call multiple times — subsequent calls are no-ops.
    The backend's `omweb.main` lifespan calls this with the same settings
    as the rest of the application so logs are interchangeable.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=getattr(logging, level.upper(), logging.INFO),
    )

    renderer: Any = (
        structlog.processors.JSONRenderer()
        if json_output
        else structlog.dev.ConsoleRenderer(colors=False)
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _drop_none_processor,
            _redact_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            getattr(logging, level.upper(), logging.INFO)
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )

    _CONFIGURED = True


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a bound structlog logger tagged with the module name.

    The `name` is attached as `logger` field, matching the PELDRUN
    convention so that log aggregation groups by module.
    """
    configure_logging()
    logger: structlog.stdlib.BoundLogger = structlog.get_logger()
    if name:
        logger = logger.bind(logger=name)
    return logger


def bind_run_context(
    *,
    automation_id: str | None = None,
    run_id: str | None = None,
    step_id: str | None = None,
    worker: str | None = None,
    correlation_id: str | None = None,
) -> None:
    """Bind correlation context that will be attached to every log event.

    Call this at the start of a worker iteration or request handler.
    Context is cleared by `clear_context()` at the end of the scope.

    `correlation_id` is the cross-artifact anchor derived by
    `shared.correlation` (event id for event-triggered runs, run id
    otherwise). It is optional so existing call sites keep working
    unchanged; new code (event intake, outbox, support API) should
    always pass it.
    """
    structlog.contextvars.bind_contextvars(
        automation_id=automation_id,
        run_id=run_id,
        step_id=step_id,
        worker=worker,
        correlation_id=correlation_id,
    )


def clear_context() -> None:
    """Clear all correlation context. MUST be called between unit-of-work."""
    structlog.contextvars.clear_contextvars()
