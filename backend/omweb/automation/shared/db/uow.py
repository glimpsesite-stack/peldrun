# backend/omweb/automation/shared/db/uow.py

"""Unit of Work pattern for transactional use cases.

Semantics:
  * `async with uow:` opens a session and begins a transaction.
  * `await uow.commit()` finalizes the transaction; the session remains
    open so post-commit reads work with `expire_on_commit=False`.
  * Any exception inside the `async with` block triggers rollback.
  * Repositories are accessed via attributes and share the same session,
    so cross-repository operations are atomic.

Design constraint (plan §11.4):
  * Queue/outbox critical writes use `BEGIN IMMEDIATE` to serialize
    writers at the SQLite level. That helper lives in the queue adapter,
    not here, because only the queue knows when IMMEDIATE is required.
    This UoW provides the standard deferred-transaction path.

Nested UoW is intentionally NOT supported — a use case has exactly one
transaction boundary. Callers that need multiple atomic chunks should
open multiple UoWs in sequence.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession


class UnitOfWork:
    """Async Unit of Work bound to a single AsyncSession.

    Repositories are attached lazily via `__getattr__`-style accessors
    in subclasses, or via explicit assignment in `attach_repositories()`.
    Phase 1 keeps the class minimal; Phase 2 (domain model) will extend
    it with typed repository accessors.

    Example:
        async with UnitOfWork(session_factory) as uow:
            item = OutboxItem(...)
            await uow.session.add(item)
            await uow.commit()
    """

    __slots__ = ("_factory", "_session", "_committed", "_rollback_only")

    def __init__(self, session_factory: object) -> None:
        # `session_factory` is `async_sessionmaker[AsyncSession]`; typed
        # as `object` to avoid a circular import in tests.
        self._factory = session_factory
        self._session: AsyncSession | None = None
        self._committed: bool = False
        self._rollback_only: bool = False

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def __aenter__(self) -> Self:
        self._session = self._factory()  # type: ignore[operator]
        self._committed = False
        self._rollback_only = False
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            if exc_type is not None:
                await self.rollback()
            elif not self._committed:
                # Reached end of block without explicit commit — treat as
                # an error. Prevents silent data loss from forgotten
                # commits.
                await self.rollback()
                raise RuntimeError(
                    "UnitOfWork exited without commit or rollback. "
                    "All use cases MUST explicitly commit or rollback."
                )
        finally:
            if self._session is not None:
                await self._session.close()
                self._session = None

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("UnitOfWork is not active.")
        return self._session

    # ------------------------------------------------------------------
    # Transaction control
    # ------------------------------------------------------------------

    async def commit(self) -> None:
        """Commit the current transaction.

        Idempotent: a second `commit()` after a successful commit is a
        no-op. Committing after rollback is forbidden.
        """
        if self._committed:
            return
        if self._rollback_only:
            raise RuntimeError("Cannot commit after rollback.")
        await self.session.commit()
        self._committed = True

    async def rollback(self) -> None:
        """Roll back the current transaction.

        Safe to call multiple times. Sets a flag that prevents later
        commit from succeeding — the transaction is effectively dead.
        """
        if self._committed or self._rollback_only:
            return
        await self.session.rollback()
        self._rollback_only = True

    async def flush(self) -> None:
        """Flush pending changes to the DB without committing.

        Useful for obtaining auto-generated IDs before commit or for
        detecting IntegrityError early.
        """
        await self.session.flush()
