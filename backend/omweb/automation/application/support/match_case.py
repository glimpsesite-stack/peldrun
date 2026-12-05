# backend/omweb/automation/application/support/match_case.py

"""Use case: match an inbound conversation to an existing case.

When an inbound message arrives, it needs to be attached to a
case. There are three possibilities, tried in order:

1. **Thread match.** The channel provides an
   ``external_thread_key`` (Telegram ``chat_id``, email
   ``Message-ID`` root). If a non-terminal case with that key
   exists for this project, that is the right case.

2. **Contact + open match.** No thread key, or no matching
   thread. Look for any non-terminal case for the same contact
   in the same project, newest first. This handles the case
   where a customer reaches out via a new channel (Telegram)
   about an issue they originally emailed about.

3. **Create new.** No thread match and no open case. Create a
   fresh case at status ``OPEN``.

Semantics
---------

* **``external_thread_key`` is required by the domain.**

  ``Case.__post_init__`` in ``domain/support/case.py`` asserts
  ``external_thread_key`` is non-empty. The use case accepts
  ``external_thread_key: str | None`` from the caller (matching
  the port-level shape where ``thread_key`` is optional) but
  REQUIRES a non-``None`` value to proceed. Callers that cannot
  provide a thread key must supply a sensible fallback -- the
  ``process_inbound_message`` use case uses
  ``inbound.external_message_id`` as the fallback (each message
  is its own thread root; documented limitation).

* **``RESOLVED`` cases are NOT matchable.**

  A follow-up after resolution is treated as a NEW case (see
  ``lifecycle.py``: ``RESOLVED -> {CLOSED}`` only -- no reopen).
  This is the plan's intended behavior: resolution closes the
  issue; a new complaint starts fresh.

* **Priority defaults to ``"normal"``.**

  Classification (Phase 11.5) sets the real priority after the
  case exists. The default matches ``new_case`` in the domain.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.domain.support.case import Case, new_case
from omweb.automation.shared.errors import ValidationError


async def match_or_create_case(
    *,
    session: AsyncSession,
    project_id: str,
    contact_id: str,
    connection_id: str,
    external_thread_key: str,
    now_iso: str,
    subject: str | None = None,
    priority: str = "normal",
) -> tuple[Case, bool]:
    """Match a case for this conversation, creating one if absent.

    Args:
        session: Open ``AsyncSession`` bound to the caller's
            transaction.
        project_id: The project's id.
        contact_id: The resolved contact's id.
        connection_id: The connection the inbound message arrived
            through (NOT NULL -- see ``Case.connection_id``).
        external_thread_key: The channel's thread identifier. Must
            be non-empty (domain invariant).
        now_iso: ISO 8601 UTC timestamp.
        subject: Optional initial subject; used only when creating
            a new case.
        priority: Initial priority; used only when creating. One
            of ``low``, ``normal``, ``high``, ``urgent``.

    Returns:
        ``(case, was_created)`` -- ``was_created`` is ``True`` when
        this call inserted a new ``cases`` row.

    Raises:
        ValidationError: when ``external_thread_key`` is empty.
        ValueError: when ``project_id`` / ``contact_id`` /
            ``connection_id`` is empty.
    """
    if not project_id:
        raise ValueError("project_id must be non-empty.")
    if not contact_id:
        raise ValueError("contact_id must be non-empty.")
    if not connection_id:
        raise ValueError("connection_id must be non-empty.")
    if not external_thread_key or not external_thread_key.strip():
        raise ValidationError(
            "external_thread_key must be non-empty.",
            extra={"external_thread_key": external_thread_key},
        )

    repo = SqlSupportRepository(session)

    # 1. Thread match (strongest signal).
    by_thread = await repo.find_case_by_thread_key(
        project_id=project_id,
        external_thread_key=external_thread_key.strip(),
    )
    if by_thread is not None:
        return by_thread, False

    # 2. Contact + open match.
    by_contact = await repo.find_open_case_for_contact(
        contact_id=contact_id, project_id=project_id
    )
    if by_contact is not None:
        return by_contact, False

    # 3. Create new.
    new = new_case(
        project_id=project_id,
        contact_id=contact_id,
        connection_id=connection_id,
        external_thread_key=external_thread_key.strip(),
        now_iso=now_iso,
        subject=subject,
        priority=priority,
    )
    await repo.add_case(new)
    return new, True


__all__ = ["match_or_create_case"]
