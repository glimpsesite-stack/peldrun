# backend/omweb/automation/shared/errors.py

"""Error taxonomy for the automation module.

All errors map to RFC 9457 (Problem Details for HTTP APIs) so that the
FastAPI exception handlers can produce consistent machine-readable
responses. Errors carry:
  * a stable `code` (never translated, used by clients),
  * an HTTP status,
  * optional structured `extra` for debugging,
  * a default human message (translated at the frontend, not here).

Rules enforced:
  * Domain errors never import from application/adapters/API layers.
  * Every error subclass has a unique `code`.
  * Sensitive data (secrets, tokens) must never appear in `extra`.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from typing import Any


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class AutomationError(Exception):
    """Base class for all automation errors.

    Attributes:
        code: Stable machine-readable identifier (snake_case).
        status_code: HTTP status the API layer should return.
        message: Default human-readable message (English).
        extra: Optional structured payload (never contains secrets).
    """

    code: str = "automation_error"
    status_code: int = 500
    default_message: str = "An unexpected automation error occurred."

    def __init__(
        self,
        message: str | None = None,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.message = message or self.default_message
        self.extra = extra or {}
        super().__init__(self.message)

    def to_problem(self, instance: str | None = None) -> dict[str, Any]:
        """Return an RFC 9457 problem-details document."""
        problem: dict[str, Any] = {
            "type": f"urn:peldrun:automation:error:{self.code}",
            "title": self.code,
            "status": self.status_code,
            "detail": self.message,
        }
        if instance is not None:
            problem["instance"] = instance
        if self.extra:
            # Redact anything that looks like a credential defensively.
            problem["extra"] = _redact(self.extra)
        return problem


# ---------------------------------------------------------------------------
# 4xx — Client errors
# ---------------------------------------------------------------------------


class ValidationError(AutomationError):
    """Input failed schema or business-rule validation."""

    code = "validation_error"
    status_code = 400
    default_message = "The request contains invalid input."


class NotFoundError(AutomationError):
    """Requested resource does not exist or is outside the caller's scope."""

    code = "not_found"
    status_code = 404
    default_message = "The requested resource was not found."


class ConflictError(AutomationError):
    """Optimistic-concurrency or uniqueness constraint violated."""

    code = "conflict"
    status_code = 409
    default_message = "The operation conflicts with current state."


class PermissionDeniedError(AutomationError):
    """Caller lacks the permission for this action."""

    code = "permission_denied"
    status_code = 403
    default_message = "You do not have permission to perform this action."


class AuthenticationError(AutomationError):
    """Caller is not authenticated (missing or invalid session)."""

    code = "authentication_required"
    status_code = 401
    default_message = "Authentication is required."


class RateLimitError(AutomationError):
    """Rate limiter rejected the request; `retry_after` is in seconds."""

    code = "rate_limited"
    status_code = 429
    default_message = "Too many requests. Please retry later."

    def __init__(
        self,
        retry_after: int,
        *,
        message: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload = {"retry_after": retry_after}
        if extra:
            payload.update(extra)
        super().__init__(message, extra=payload)
        self.retry_after = retry_after


class PolicyDeniedError(AutomationError):
    """Policy Broker denied the action; `reason` is a stable code."""

    code = "policy_denied"
    status_code = 403
    default_message = "The action was denied by policy."

    def __init__(
        self,
        reason: str,
        *,
        message: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        payload = {"reason": reason}
        if extra:
            payload.update(extra)
        super().__init__(message, extra=payload)
        self.reason = reason


class ApprovalRequiredError(AutomationError):
    """Action requires human approval before proceeding."""

    code = "approval_required"
    status_code = 202
    default_message = "This action requires human approval."

    def __init__(
        self,
        approval_id: str,
        *,
        message: str | None = None,
    ) -> None:
        super().__init__(message, extra={"approval_id": approval_id})
        self.approval_id = approval_id


# ---------------------------------------------------------------------------
# 5xx — Server errors
# ---------------------------------------------------------------------------


class ConfigurationError(AutomationError):
    """Missing or invalid configuration prevents this operation."""

    code = "configuration_error"
    status_code = 500
    default_message = "The automation module is misconfigured."


class DependencyUnavailableError(AutomationError):
    """A required downstream dependency (model, connector, DB) is down."""

    code = "dependency_unavailable"
    status_code = 503
    default_message = "A required dependency is temporarily unavailable."


class ConcurrencyError(AutomationError):
    """Worker lease conflict or optimistic-lock version mismatch."""

    code = "concurrency_error"
    status_code = 409
    default_message = "A concurrent operation modified this record."


class BudgetExceededError(AutomationError):
    """Token or cost budget for the automation/run has been exceeded."""

    code = "budget_exceeded"
    status_code = 402
    default_message = "The automation budget has been exceeded."


class ExecutionError(AutomationError):
    """A workflow step or run failed during execution."""

    code = "execution_error"
    status_code = 500
    default_message = "The workflow failed during execution."


class UnsupportedCapabilityError(AutomationError):
    """Connector or model does not declare the requested capability."""

    code = "unsupported_capability"
    status_code = 400
    default_message = "The requested capability is not supported."


# ---------------------------------------------------------------------------
# Internal redaction helper
# ---------------------------------------------------------------------------


_SECRET_KEYS = frozenset(
    {"password", "token", "secret", "api_key", "apikey", "authorization", "bot_token"}
)


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    """Recursively redact likely-secret keys from a dict for safe logging."""
    out: dict[str, Any] = {}
    for key, value in payload.items():
        lk = key.lower()
        if any(s in lk for s in _SECRET_KEYS):
            out[key] = "***"
        elif isinstance(value, dict):
            out[key] = _redact(value)
        elif isinstance(value, list):
            out[key] = [
                _redact(v) if isinstance(v, dict) else v for v in value
            ]
        else:
            out[key] = value
    return out
