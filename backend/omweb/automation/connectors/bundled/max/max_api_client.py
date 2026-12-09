# backend/omweb/automation/connectors/bundled/max/max_api_client.py

"""Minimal async HTTP client for the MAX Bot API.

Wraps the three operations the connector needs:

  * ``get_me``         -- validate the token at startup.
  * ``get_updates``    -- long-poll mode.
  * ``send_message``   -- outbound message delivery.
  * ``subscribe``      -- register a webhook (webhook mode).
  * ``unsubscribe``    -- deregister a webhook (shutdown).

Base URL, auth header, rate limits, and error mapping follow
the official MAX docs at ``dev.max.ru/docs-api``:

  * Base URL: ``https://platform-api2.max.ru``
    (NOT ``platform-api.max.ru`` — that host was deprecated).
  * Auth: ``Authorization: <token>`` header. Query-string
    tokens are disabled by the platform.
  * Rate limit: 30 requests/second per bot.
  * Webhook updates carry ``X-Max-Bot-Api-Secret`` header for
    authentication — the connector MUST verify it against the
    configured secret before trusting the payload.

Design notes
------------

1. **Single shared ``httpx.AsyncClient``.** Every call opens the
   same client, reused across calls. The connector owns its
   lifecycle: ``close()`` is called at shutdown.

2. **Rate-limit-aware.** The platform caps at 30 RPS; the
   client keeps a per-instance monotonic timestamp and sleeps
   if a caller tries to exceed that. This is defense in depth
   — the outbox worker's own rate limiter already enforces
   sensible cadence.

3. **Typed errors.** All HTTP errors are converted to
   ``MaxApiError`` with the upstream error code preserved, so
   the outbox worker can distinguish retryable (5xx) from
   permanent (4xx) failures the way it does for Telegram.

4. **No credential leakage.** The token is never logged — the
   ``__repr__`` masks it, and error messages include only the
   status code + response body prefix.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
import time
from pathlib import Path
from typing import Any

import httpx


logger = logging.getLogger(
    "omweb.automation.connectors.bundled.max.client"
)


#: Canonical base URL for the MAX Bot API. The older
#: ``platform-api.max.ru`` host is deprecated per the official
#: docs — the ``2`` suffix reflects a stable routing version.
BASE_URL = "https://platform-api2.max.ru"

#: Platform-imposed rate limit.
_RATE_LIMIT_RPS = 30

#: Minimum interval between two requests in seconds.
_MIN_INTERVAL = 1.0 / _RATE_LIMIT_RPS


class MaxApiError(Exception):
    """Raised for any MAX API failure.

    Attributes:
        status_code: HTTP status, or ``0`` for network failures.
        code: MAX error code from the JSON body, when present
            (e.g. ``"invalid_token"``).
        message: Human-readable error text.
        retryable: True for 5xx and network errors, False for
            most 4xx (auth, validation, not-found).
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 0,
        code: str | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable


class MaxApiClient:
    """Thin async client for the MAX Bot API."""

    def __init__(
        self,
        *,
        access_token: str,
        base_url: str = BASE_URL,
        request_timeout_seconds: float = 30.0,
        ca_bundle_path: str | None = None,
    ) -> None:
        if not access_token or not access_token.strip():
            raise ValueError(
                "MAX access_token must be non-empty."
            )
        self._access_token = access_token.strip()
        self._base_url = base_url.rstrip("/")
        self._request_timeout = float(request_timeout_seconds)
        self._ca_bundle_path = ca_bundle_path.strip() if ca_bundle_path else None
        self._client: httpx.AsyncClient | None = None
        self._last_request_at: float = 0.0
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _ensure_client(self) -> httpx.AsyncClient:
        """Lazy-init the shared HTTP client."""
        if self._client is None:
            # إعداد سياق SSL
            # httpx 0.28+ يتطلب تمرير ssl.SSLContext بدلاً من مسار نصي
            verify_context: bool | ssl.SSLContext = True
            if self._ca_bundle_path:
                path = Path(self._ca_bundle_path)
                if path.is_file():
                    try:
                        context = ssl.create_default_context(cafile=str(path))
                        # إضافة شهادة الجذر الافتراضية أيضاً لتجنب قطع الاتصالات الأخرى
                        context.load_default_certs()
                        verify_context = context
                    except Exception as exc:
                        logging.getLogger(__name__).error(
                            "Failed to load CA bundle at %s: %s",
                            self._ca_bundle_path, exc
                        )
                        raise RuntimeError(
                            f"Could not load custom CA bundle: {exc}"
                        ) from exc
                else:
                    logging.getLogger(__name__).warning(
                        "CA bundle path %s does not exist. Falling back to default verification.",
                        self._ca_bundle_path
                    )

            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._request_timeout,
                headers={
                    "Authorization": self._access_token,
                    "Content-Type": "application/json",
                    "User-Agent": "peldrun-automation/1.0 (max)",
                },
                verify=verify_context,
            )
        return self._client

    async def close(self) -> None:
        """Close the HTTP client. Safe to call multiple times."""
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None

    # ------------------------------------------------------------------
    # Rate limiting
    # ------------------------------------------------------------------

    async def _throttle(self) -> None:
        """Sleep if the caller would exceed 30 RPS.

        Uses a monotonic timestamp and a per-instance lock so
        parallel callers serialize at the rate limit instead
        of hammering the API.
        """
        async with self._lock:
            now = time.monotonic()
            delta = now - self._last_request_at
            if delta < _MIN_INTERVAL:
                await asyncio.sleep(_MIN_INTERVAL - delta)
            self._last_request_at = time.monotonic()

    # ------------------------------------------------------------------
    # Public operations
    # ------------------------------------------------------------------

    async def get_me(self) -> dict[str, Any]:
        """Return bot identity. Used to validate the token."""
        return await self._request("GET", "/me")

    async def get_updates(
        self,
        *,
        marker: int | None = None,
        timeout_seconds: int = 30,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Long-poll ``GET /updates`` for new events.

        Args:
            marker: Last processed marker. ``None`` means "start
                from the oldest available event".
            timeout_seconds: Long-poll timeout. MAX caps this at
                30 seconds per its documentation.
            limit: Max updates per response. MAX caps at 100.

        Returns:
            ``{"updates": [...], "marker": N | None}``.
        """
        timeout_seconds = max(1, min(30, int(timeout_seconds)))
        limit = max(1, min(100, int(limit)))
        params: dict[str, Any] = {
            "timeout": timeout_seconds,
            "limit": limit,
        }
        if marker is not None:
            params["marker"] = int(marker)
        return await self._request(
            "GET", "/updates", params=params,
            request_timeout_seconds=timeout_seconds + 5.0,
        )

    async def send_message(
        self,
        *,
        chat_id: int | str,
        text: str,
        parse_mode: str | None = None,
        disable_notification: bool = False,
    ) -> dict[str, Any]:
        """Send a text message to a chat.

        MAX API требует передавать идентификатор получателя
        (chat_id или user_id) в query-параметрах URL, а не в теле запроса.
        Тело запроса должно содержать только text и параметры форматирования.
        """
        # MAX API requires chat_id to be an integer. If a template
        # substitution passed it as a numeric string, cast it now.
        effective_chat_id: int | str = chat_id
        if isinstance(chat_id, str) and chat_id.strip().isdigit():
            effective_chat_id = int(chat_id.strip())

        # 1. Тело запроса (только текст и форматирование)
        payload: dict[str, Any] = {
            "text": text,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if disable_notification:
            payload["notify"] = False

        # 2. Параметры URL (получатель)
        # Мы используем chat_id, так как он универсален для диалогов и групп.
        params = {"chat_id": effective_chat_id}

        return await self._request("POST", "/messages", params=params, json=payload)

    async def subscribe(
        self,
        *,
        webhook_url: str,
        secret: str | None = None,
        update_types: list[str] | None = None,
    ) -> dict[str, Any]:
        """Register a webhook subscription.

        MAX recently deprecated ``GET /chats`` in favor of
        ``POST /subscriptions`` for subscription management.
        ``update_types`` defaults to ``["message_created",
        "bot_started"]`` — the two event types the connector
        handles.
        """
        if not webhook_url.startswith("https://"):
            raise MaxApiError(
                "Webhook URL must be HTTPS "
                "(MAX rejects HTTP).",
                code="invalid_webhook_url",
                retryable=False,
            )
        body: dict[str, Any] = {
            "url": webhook_url,
            "update_types": update_types
            or ["message_created", "bot_started"],
        }
        if secret:
            body["secret"] = secret
        return await self._request(
            "POST", "/subscriptions", json=body
        )

    async def unsubscribe(
        self, *, webhook_url: str
    ) -> dict[str, Any]:
        """Deregister a webhook subscription."""
        return await self._request(
            "DELETE", "/subscriptions",
            json={"url": webhook_url},
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        request_timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Execute one HTTP request and normalize errors."""
        await self._throttle()
        client = await self._ensure_client()

        effective_timeout = (
            float(request_timeout_seconds)
            if request_timeout_seconds is not None
            else self._request_timeout
        )

        try:
            response = await client.request(
                method,
                path,
                params=params,
                json=json,
                timeout=effective_timeout,
            )
        except httpx.TimeoutException as exc:
            raise MaxApiError(
                f"MAX API request timed out: {exc}",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise MaxApiError(
                f"MAX API network error: {exc}",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            code: str | None = None
            message = response.text[:300]
            try:
                body = response.json()
                if isinstance(body, dict):
                    code = body.get("code") or body.get("error")
                    message = (
                        body.get("message")
                        or body.get("description")
                        or message
                    )
            except Exception:
                pass

            retryable = response.status_code >= 500 or (
                response.status_code == 429
            )
            raise MaxApiError(
                f"MAX API {response.status_code}: {message}",
                status_code=response.status_code,
                code=str(code) if code is not None else None,
                retryable=retryable,
            )

        try:
            payload = response.json()
        except Exception as exc:
            raise MaxApiError(
                f"MAX API returned non-JSON: "
                f"{response.text[:200]}",
                status_code=response.status_code,
                retryable=False,
            ) from exc
        if not isinstance(payload, dict):
            raise MaxApiError(
                f"MAX API returned non-object JSON: "
                f"{type(payload).__name__}",
                status_code=response.status_code,
                retryable=False,
            )
        return payload

    # ------------------------------------------------------------------
    # Repr safety
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        return (
            f"MaxApiClient(base_url={self._base_url!r}, "
            f"token='***')"
        )


__all__ = ["BASE_URL", "MaxApiClient", "MaxApiError"]
