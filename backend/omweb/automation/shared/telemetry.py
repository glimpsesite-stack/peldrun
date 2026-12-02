# backend/omweb/automation/shared/telemetry.py

"""OpenTelemetry instrumentation helpers for the automation module.

The backend already exports OTel data via `omweb`'s own setup. This
module only provides a *thin* facade so automation code can:

  * create spans without importing the OTel SDK directly,
  * record metrics with a stable prefix (`automation.*`),
  * keep instrumentation lazy (no overhead when OTel is disabled).

Design:
  * `get_tracer()` / `get_meter()` return no-op instances when the SDK
    is absent or disabled, so imports are always safe.
  * Span attributes are typed and small — no huge payloads.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

# ---------------------------------------------------------------------------
# Lazy SDK loading — never fail at import time
# ---------------------------------------------------------------------------

try:
    from opentelemetry import metrics, trace
    from opentelemetry.trace import Status, StatusCode

    _OTEL_AVAILABLE = True
except Exception:  # pragma: no cover - defensive
    _OTEL_AVAILABLE = False
    trace = None  # type: ignore[assignment]
    metrics = None  # type: ignore[assignment]
    Status = None  # type: ignore[assignment]
    StatusCode = None  # type: ignore[assignment]


_SERVICE_NAME = "peldrun-automation"
_TRACER_NAME = "omweb.automation"
_METER_NAME = "omweb.automation"


# ---------------------------------------------------------------------------
# Tracer / Meter accessors
# ---------------------------------------------------------------------------


def get_tracer(component: str | None = None) -> Any:
    """Return an OTel tracer or a no-op stand-in.

    The `component` is used to differentiate spans by subsystem
    (worker, dispatcher, outbox, connector). Traces inherit the service
    name so they group with the rest of PELDRUN.
    """
    if not _OTEL_AVAILABLE:
        return _NoopTracer()
    name = f"{_TRACER_NAME}.{component}" if component else _TRACER_NAME
    return trace.get_tracer(name)


def get_meter(component: str | None = None) -> Any:
    """Return an OTel meter or a no-op stand-in."""
    if not _OTEL_AVAILABLE:
        return _NoopMeter()
    name = f"{_METER_NAME}.{component}" if component else _METER_NAME
    return metrics.get_meter(name)


# ---------------------------------------------------------------------------
# Span helpers
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def span(
    name: str,
    *,
    attributes: dict[str, Any] | None = None,
    component: str | None = None,
) -> Iterator[Any]:
    """Context manager that opens a span with optional attributes.

    On exception, the span is marked ERROR with the exception type as
    a safe attribute (no message — messages may contain secrets).
    """
    tracer = get_tracer(component)
    with tracer.start_as_current_span(name) as current:
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    with contextlib.suppress(Exception):
                        current.set_attribute(key, value)
        try:
            yield current
        except Exception as exc:
            if _OTEL_AVAILABLE:
                with contextlib.suppress(Exception):
                    current.set_attribute("error.type", type(exc).__name__)
                    current.set_status(Status(StatusCode.ERROR))
            raise


def record_exception(exc: BaseException) -> None:
    """Attach the current exception type to the active span, if any."""
    if not _OTEL_AVAILABLE:
        return
    current = trace.get_current_span()
    if current is None or not current.is_recording():
        return
    with contextlib.suppress(Exception):
        current.set_attribute("error.type", type(exc).__name__)
        current.set_status(Status(StatusCode.ERROR))


# ---------------------------------------------------------------------------
# Metric helpers (lazy, cached)
# ---------------------------------------------------------------------------


_COUNTERS: dict[str, Any] = {}
_HISTOGRAMS: dict[str, Any] = {}


def counter(name: str, *, unit: str = "1", description: str = "") -> Any:
    """Return a cached Counter instrument prefixed with `automation.`."""
    key = f"{name}:{unit}"
    if key not in _COUNTERS:
        meter = get_meter()
        _COUNTERS[key] = meter.create_counter(
            name=f"automation.{name}",
            unit=unit,
            description=description or name,
        )
    return _COUNTERS[key]


def histogram(name: str, *, unit: str = "ms", description: str = "") -> Any:
    """Return a cached Histogram instrument prefixed with `automation.`."""
    key = f"{name}:{unit}"
    if key not in _HISTOGRAMS:
        meter = get_meter()
        _HISTOGRAMS[key] = meter.create_histogram(
            name=f"automation.{name}",
            unit=unit,
            description=description or name,
        )
    return _HISTOGRAMS[key]


# ---------------------------------------------------------------------------
# No-op fallbacks (used when OTel is disabled)
# ---------------------------------------------------------------------------


class _NoopSpan:
    def set_attribute(self, *_: Any, **__: Any) -> None: ...
    def set_status(self, *_: Any, **__: Any) -> None: ...
    def is_recording(self) -> bool:  # pragma: no cover
        return False

    def __enter__(self) -> "_NoopSpan":
        return self

    def __exit__(self, *_: Any) -> None: ...


class _NoopTracer:
    @contextlib.contextmanager
    def start_as_current_span(self, *_: Any, **__: Any) -> Iterator[_NoopSpan]:
        yield _NoopSpan()


class _NoopInstrument:
    def add(self, *_: Any, **__: Any) -> None: ...
    def record(self, *_: Any, **__: Any) -> None: ...


class _NoopMeter:
    def create_counter(self, *_: Any, **__: Any) -> _NoopInstrument:
        return _NoopInstrument()

    def create_histogram(self, *_: Any, **__: Any) -> _NoopInstrument:
        return _NoopInstrument()
