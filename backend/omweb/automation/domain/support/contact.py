# backend/omweb/automation/domain/support/contact.py

"""Pure domain entity for a Contact (customer identity).

A Contact represents a single person/entity that interacts with the
support system. It may have MULTIPLE identities (Telegram ID, email,
WhatsApp number) — merging identities is a deliberate workflow, never
automatic (plan §10.4).

Rules:
  * Contact identity is stable; merging two contacts produces a
    `merged_into` link on the source, never a rewrite of history.
  * Identity verification is a separate concern (`IdentityVerification`)
    handled by application-layer workflows.
  * Contact has no channel-specific fields — channel data lives in
    `ContactIdentity`, so adding a new channel does not require a
    schema change here.

No external imports from omweb/peldrun are allowed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

from omweb.automation.shared.errors import ValidationError
from omweb.automation.shared.ids import new_id


# ---------------------------------------------------------------------------
# Contact identity
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContactIdentity:
    """A single channel identity belonging to a Contact.

    Examples:
        kind="telegram", value="123456789"
        kind="email",    value="customer@example.com"
        kind="whatsapp", value="+201234567890"

    The `(kind, value)` pair is globally unique across active identities
    — enforced by a UNIQUE index on the ORM model. A disabled identity
    does not participate in uniqueness (so re-onboarding the same
    Telegram ID after deletion is possible).
    """

    kind: str
    value: str
    verified: bool = False
    disabled: bool = False

    def __post_init__(self) -> None:
        if not self.kind or not self.kind.strip():
            raise ValidationError("ContactIdentity.kind must be non-empty.")
        if not self.value or not self.value.strip():
            raise ValidationError("ContactIdentity.value must be non-empty.")


# ---------------------------------------------------------------------------
# Contact
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Contact:
    """Immutable snapshot of a Contact.

    Attributes:
        id: UUIDv7 identifier.
        project_id: Project scope (None = global support).
        display_name: Optional human-readable name.
        identities: Tuple of `ContactIdentity`.
        merged_into: When non-None, this contact has been merged into
            another contact; queries should follow the link.
        consent_state: Optional consent/privacy marker (per policy).
        created_at: ISO 8601 UTC.
        updated_at: ISO 8601 UTC.
        metadata: Free-form extra fields (JSON-safe).
    """

    id: str
    project_id: str | None
    created_at: str
    updated_at: str
    display_name: str | None = None
    identities: tuple[ContactIdentity, ...] = field(default_factory=tuple)
    merged_into: str | None = None
    consent_state: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("Contact.id must be non-empty.")
        if not self.created_at or not self.updated_at:
            raise ValidationError("Contact timestamps must be set.")
        if self.merged_into == self.id:
            raise ValidationError("Contact cannot merge into itself.")
        # Identity uniqueness within a single contact (defensive check).
        seen: set[tuple[str, str]] = set()
        for ident in self.identities:
            key = (ident.kind, ident.value)
            if key in seen:
                raise ValidationError(
                    f"Duplicate identity on Contact: {ident.kind}={ident.value}"
                )
            seen.add(key)

    # ------------------------------------------------------------------
    # Derived
    # ------------------------------------------------------------------

    @property
    def is_merged(self) -> bool:
        return self.merged_into is not None

    def find_identity(self, kind: str, value: str) -> ContactIdentity | None:
        for ident in self.identities:
            if ident.kind == kind and ident.value == value:
                return ident
        return None

    # ------------------------------------------------------------------
    # Transitions
    # ------------------------------------------------------------------

    def with_identity(
        self,
        identity: ContactIdentity,
        *,
        now_iso: str,
    ) -> "Contact":
        return replace(
            self,
            identities=self.identities + (identity,),
            updated_at=now_iso,
        )

    def with_merge(
        self,
        target_id: str,
        *,
        now_iso: str,
    ) -> "Contact":
        return replace(
            self,
            merged_into=target_id,
            updated_at=now_iso,
        )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def new_contact(
    *,
    project_id: str | None,
    now_iso: str,
    display_name: str | None = None,
    identities: tuple[ContactIdentity, ...] = (),
    consent_state: str | None = None,
) -> Contact:
    return Contact(
        id=new_id(),
        project_id=project_id,
        created_at=now_iso,
        updated_at=now_iso,
        display_name=display_name,
        identities=identities,
        consent_state=consent_state,
    )
