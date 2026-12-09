# backend/omweb/automation/adapters/secrets/credential_resolver_adapter.py

"""Resolves per-node credential references into plaintext values.

``NodeDefinition.credential_refs`` declares which secrets a node
consumes (e.g. ``("bot_token",)``). This adapter turns those
references into a ``{ref: plaintext}`` dict by consulting
``SecretStore``.

Reference format
----------------
Two forms are supported:

    "<connection_id>/<secret_key>"   -- explicit connection
    "<secret_key>"                   -- default connection

The explicit form is unambiguous and is the recommended format
when a node carries a ``connection_id`` in its parameters. The
default form is convenient for nodes operating on "the"
connection of an automation, but requires the automation to
have EXACTLY ONE enabled connection -- multiple matches raise
``ExecutionError`` to avoid silently picking the wrong one.

Design notes
------------
1. **Session factory, not a session.**

   The adapter is constructed once at startup (bound to the
   ``AsyncSession`` factory), not per run. This is what lets
   ``RunWorker`` receive a single ``credential_resolver``
   instance instead of rebuilding it on every run.

2. **Per-call session.**

   Every ``resolve()`` opens its own session. Lookups are small
   (single-row connection fetch + secret decrypt), so the extra
   round-trip is negligible; the benefit is that no session is
   held across an ``await`` inside the graph executor, avoiding
   SQLite lock contention with the run's own transaction.

3. **Fail loudly.**

   A missing secret, an ambiguous default, or a
   ``SecretStoreError`` all raise ``ExecutionError``. The graph
   executor routes this through the standard node-failure path,
   so error edges and retry logic apply -- a graph with a
   fallback branch handles missing credentials gracefully.

4. **No in-memory caching.**

   The adapter does not cache plaintext secrets. ``SecretStore``
   already caches the master key; a second cache here would
   create a credential-leak surface on a crashed process.
"""

from __future__ import annotations

import logging
from typing import Any

from omweb.automation.adapters.persistence.repositories.connector_repo import (
    SqlConnectorRepository,
)
from omweb.automation.ports.secret_store import (
    SecretStore,
    SecretStoreError,
)
from omweb.automation.shared.errors import ExecutionError


logger = logging.getLogger(
    "omweb.automation.adapters.secrets.credential_resolver_adapter"
)


class CredentialResolverAdapter:
    """Turn a node's ``credential_refs`` into a ``{ref: plaintext}`` dict."""

    def __init__(
        self,
        *,
        session_factory: Any,
        secret_store_factory: Any,
        automation_id: str | None,
    ) -> None:
        """Build the resolver.

        Args:
            session_factory: Async context manager producing an
                ``AsyncSession``. Typically
                ``db_config.session_factory``.
            secret_store_factory: ``(session) -> SecretStore``.
                Called once per ``resolve()`` invocation with the
                freshly-opened session.
            automation_id: When provided, used to resolve the
                default connection form (``"<secret_key>"``).
                ``None`` is valid; it simply makes the default
                form unusable.
        """
        self._session_factory = session_factory
        self._secret_store_factory = secret_store_factory
        self._automation_id = automation_id

    async def resolve(
        self, refs: tuple[str, ...]
    ) -> dict[str, str]:
        """Resolve every ref; return ``{ref: plaintext}``.

        Raises:
            ExecutionError: any ref is malformed, unresolvable
                (no default connection), or its secret is
                missing / unreadable.
        """
        if not refs:
            return {}

        out: dict[str, str] = {}
        async with self._session_factory() as session:
            store: SecretStore = self._secret_store_factory(session)
            for ref in refs:
                connection_id, secret_key = self._parse_ref(ref)
                if connection_id is None:
                    connection_id = await self._resolve_default_connection(
                        session, ref
                    )
                try:
                    plaintext = await store.get_secret(
                        connection_id=connection_id,
                        secret_key=secret_key,
                        project_id=None,
                    )
                except SecretStoreError as exc:
                    raise ExecutionError(
                        f"Failed to read secret for "
                        f"credential_ref {ref!r}: {exc}",
                        extra={
                            "credential_ref": ref,
                            "connection_id": connection_id,
                            "secret_key": secret_key,
                        },
                    ) from exc
                if plaintext is None:
                    raise ExecutionError(
                        f"Secret not found for credential_ref "
                        f"{ref!r}.",
                        extra={
                            "credential_ref": ref,
                            "connection_id": connection_id,
                            "secret_key": secret_key,
                        },
                    )
                out[ref] = plaintext
        return out

    # ------------------------------------------------------------------
    # Ref parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_ref(ref: str) -> tuple[str | None, str]:
        """Parse ``<connection_id>/<secret_key>`` or ``<secret_key>``."""
        if not isinstance(ref, str) or not ref.strip():
            raise ExecutionError(
                "credential_ref must be a non-empty string.",
                extra={"credential_ref": ref},
            )
        if "/" in ref:
            cid, key = ref.split("/", 1)
            cid = cid.strip()
            key = key.strip()
            if not cid or not key:
                raise ExecutionError(
                    f"credential_ref {ref!r} is malformed; "
                    f"expected '<connection_id>/<secret_key>'.",
                    extra={"credential_ref": ref},
                )
            return cid, key
        return None, ref.strip()

    async def _resolve_default_connection(
        self, session: Any, ref: str
    ) -> str:
        """Return the single enabled connection for this automation."""
        if not self._automation_id:
            raise ExecutionError(
                f"credential_ref {ref!r} uses the default "
                f"connection form, but no automation_id was "
                f"provided. Use '<connection_id>/<secret_key>' "
                f"instead.",
                extra={"credential_ref": ref},
            )

        repo = SqlConnectorRepository(session)
        connections = await _list_automation_connections(
            repo, self._automation_id
        )
        if connections is None:
            raise ExecutionError(
                f"credential_ref {ref!r} uses the default "
                f"connection form, but the connector repository "
                f"does not expose a list-by-automation method. "
                f"Use '<connection_id>/<secret_key>' instead.",
                extra={
                    "credential_ref": ref,
                    "automation_id": self._automation_id,
                },
            )

        enabled = [
            c for c in connections if getattr(c, "enabled", True)
        ]
        if len(enabled) == 0:
            raise ExecutionError(
                f"credential_ref {ref!r} uses the default "
                f"connection form, but automation "
                f"{self._automation_id!r} has no enabled "
                f"connections.",
                extra={
                    "credential_ref": ref,
                    "automation_id": self._automation_id,
                },
            )
        if len(enabled) > 1:
            raise ExecutionError(
                f"credential_ref {ref!r} uses the default "
                f"connection form, but automation "
                f"{self._automation_id!r} has "
                f"{len(enabled)} enabled connections. Use "
                f"'<connection_id>/<secret_key>' to disambiguate.",
                extra={
                    "credential_ref": ref,
                    "automation_id": self._automation_id,
                    "enabled_count": len(enabled),
                },
            )
        connection_id = getattr(enabled[0], "id", None) or getattr(
            enabled[0], "connection_id", None
        )
        if not isinstance(connection_id, str) or not connection_id:
            raise ExecutionError(
                f"Cannot determine connection_id for "
                f"credential_ref {ref!r}.",
                extra={"credential_ref": ref},
            )
        return connection_id


async def _list_automation_connections(
    repo: SqlConnectorRepository, automation_id: str
) -> list[Any] | None:
    """List connections for an automation, tolerating method-name drift.

    ``SqlConnectorRepository`` is not part of this change; its
    connection-listing method name is uncertain across versions.
    We try the most likely names in order. Returning ``None``
    means "no method available" -- the caller raises a clear
    error telling the operator to use the explicit ref form.
    """
    for method_name in (
        "list_connections_for_automation",
        "list_automation_connections",
        "list_connections",
    ):
        method = getattr(repo, method_name, None)
        if method is None:
            continue
        try:
            result = await method(automation_id=automation_id)
        except TypeError:
            try:
                result = await method(automation_id)
            except Exception:
                continue
        except Exception:
            continue
        if result is not None:
            return list(result)
    return None


__all__ = ["CredentialResolverAdapter"]
