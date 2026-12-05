# backend/omweb/automation/application/support/resolve_contact.py

"""Use case: resolve an external sender to a Contact.

Given a channel-scoped identifier ``(kind, value)``, return the
existing Contact that owns this identity, or create a new Contact
with that identity as its first entry.

Semantics
---------

* **Identity lookup is global across the system** (not project-scoped).

  ``ContactIdentity`` docstring in ``domain/support/contact.py``
  is explicit: "The ``(kind, value)`` pair is globally unique
  across active identities". The ``find_contact_by_identity``
  repo method mirrors that -- it does NOT take a ``project_id``
  parameter. If the same Telegram user contacts two different
  projects, they resolve to ONE Contact with cases spanning both
  projects. This is intentional (a person is one person), and it
  is the reason ``cases.project_id`` carries the scope, not
  ``contacts.project_id``.

* **Project scope is captured on the Contact for reporting.**

  When a NEW Contact is created, ``project_id`` records the
  project that "discovered" this contact. Subsequent cases in
  other projects reuse the same Contact and create their own
  cases with their own ``project_id``. A NULL ``project_id``
  means "global contact" (rare; only manual creation via the
  Phase 15 UI would produce this).

* **Display name is best-effort.**

  ``Contact.display_name`` is ``None`` by default. When the
  inbound message carries a sender display name (Telegram
  ``first_name``, email ``From:`` header), the use case uses it.
  When it does not, the name stays NULL -- the operator can
  enrich it later via Phase 15.

* **Merged contacts are NOT followed in Phase 11.3.**

  ``Contact.merged_into`` exists in the domain, but no code path
  sets it yet (merge is Phase 15). The repo's
  ``find_contact_by_identity`` returns whatever row the JOIN
  finds -- which is always the direct owner in Phase 11.3.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from omweb.automation.adapters.persistence.repositories.support_repo import (
    SqlSupportRepository,
)
from omweb.automation.domain.support.contact import (
    Contact,
    ContactIdentity,
    new_contact,
)


async def resolve_or_create_contact(
    *,
    session: AsyncSession,
    project_id: str,
    kind: str,
    value: str,
    display_name: str | None,
    now_iso: str,
) -> tuple[Contact, bool]:
    """Resolve ``(kind, value)`` to a Contact, creating one if absent.

    Args:
        session: Open ``AsyncSession`` bound to the caller's
            transaction. The caller MUST commit or rollback.
        project_id: The project the inbound message belongs to.
            Used only when creating a new Contact.
        kind: Channel identifier (``"telegram"``, ``"email"``,
            ``"whatsapp"``, ...).
        value: Channel-scoped sender identifier (Telegram user id,
            email address, phone number).
        display_name: Optional human-readable name from the
            channel. Used only when creating a new Contact.
        now_iso: ISO 8601 UTC timestamp.

    Returns:
        ``(contact, was_created)`` where ``was_created`` is ``True``
        when the Contact row was inserted by this call.

    Raises:
        ValueError: when ``kind`` or ``value`` is empty.
    """
    if not kind or not kind.strip():
        raise ValueError("kind must be non-empty.")
    if not value or not value.strip():
        raise ValueError("value must be non-empty.")

    repo = SqlSupportRepository(session)

    existing = await repo.find_contact_by_identity(
        kind=kind.strip(), value=value.strip()
    )
    if existing is not None:
        return existing, False

    new = new_contact(
        project_id=project_id,
        now_iso=now_iso,
        display_name=(
            display_name.strip() if display_name else None
        ),
        identities=(
            ContactIdentity(
                kind=kind.strip(),
                value=value.strip(),
                verified=False,
                disabled=False,
            ),
        ),
    )
    await repo.add_contact(new)
    return new, True


__all__ = ["resolve_or_create_contact"]
