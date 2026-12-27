from __future__ import annotations

import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    computed_field,
    field_validator,
    model_validator,
)

from tripl.models.domain_enums import OrganizationRole
from tripl.schemas.auth import (
    PASSWORD_MAX_LENGTH,
    AuthUserResponse,
    validate_password_strength,
)

# How long the inviter's note may be. Short on purpose: it says who you are and
# why, not a manual. Matches ``invitations.note``.
INVITATION_NOTE_MAX_LENGTH = 500

# The project roles an invitation may carry. ``none`` would invite someone into
# a project to take it away, and ``owner`` is an organization role.
InvitationProjectRole = Literal["viewer", "editor"]


_NOTE_JOINERS = frozenset("\u200c\u200d")


def _kept_in_note(ch: str) -> bool:
    if ch in "\n\t" or ch in _NOTE_JOINERS:
        return True
    return ch.isprintable() or unicodedata.category(ch) == "Zs"


def clean_note(value: str | None) -> str | None:
    """The note as stored: plain text, trimmed, ``None`` when empty.

    Control and format characters are dropped, so a note cannot carry terminal
    escapes, direction overrides or invisible text into an email. Line breaks,
    tabs, every kind of space and the joiners emoji are built with stay.
    """
    if value is None:
        return None
    kept = "".join(ch for ch in value if _kept_in_note(ch))
    return kept.strip() or None


class InvitationCreate(BaseModel):
    """What an owner submits to invite one person."""

    email: EmailStr
    # The ORGANIZATION role the invitee joins with. Defaults to member because
    # that is what self-service registration produces, so inviting is not
    # quietly more privileged than the door it replaces. Inviting an owner
    # takes an owner.
    role: OrganizationRole = OrganizationRole.member
    # Optional: the project of this organization the invitee starts in, and
    # their role there. Only someone who may manage that project's members can
    # name it, and never at a role above their own in it.
    project_id: uuid.UUID | None = None
    project_role: InvitationProjectRole | None = None
    # Optional: a short plain-text note shown on the invite page and in the email.
    note: str | None = Field(default=None, max_length=INVITATION_NOTE_MAX_LENGTH)

    @field_validator("note")
    @classmethod
    def _clean_note(cls, value: str | None) -> str | None:
        return clean_note(value)

    @model_validator(mode="after")
    def _role_needs_project(self) -> Self:
        if self.project_role is not None and self.project_id is None:
            raise ValueError("project_role needs a project_id")
        if self.project_id is not None and self.project_role is None:
            # A viewer by default: the least an invitation into a project grants.
            self.project_role = "viewer"
        return self


class InvitationResponse(BaseModel):
    """A pending invitation as shown on the Members screen.

    Carries no token and no digest of one: the raw token is returned exactly
    once, by the create call, and listing invitations must never hand out a way
    to redeem them.
    """

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    email: str
    # The organization role the invitee joins with, read from
    # ``invitations.org_role``.
    role: OrganizationRole = Field(validation_alias="org_role")
    invited_by_user_id: uuid.UUID | None
    expires_at: datetime
    created_at: datetime
    # The project the invitee starts in and their role there; ``None`` for an
    # organization-only invitation (or once that project was deleted).
    project_id: uuid.UUID | None = None
    project_role: InvitationProjectRole | None = None
    note: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def is_expired(self) -> bool:
        """Whether this link has aged out.

        Computed rather than stored so it cannot go stale, and surfaced because
        expired-but-unused rows are deliberately still listed — an owner needs
        to see that a link they sent no longer works.
        """
        return self.expires_at <= datetime.now(UTC)


class InvitationCreatedResponse(BaseModel):
    """Response from creating an invitation, the only place the redeem link appears.

    ``accept_path`` is relative to the app origin so clients join it to their
    own public origin.
    """

    invitation: InvitationResponse
    accept_path: str
    expires_at: datetime


class InvitationPreview(BaseModel):
    """What an invitation link shows before the invitee signs in or has an account.

    Unauthenticated: returns only details of this invitation, and never whether
    the instance has other users.
    """

    email: str
    role: OrganizationRole
    expires_at: datetime
    # Inviter display name, ``None`` when they have no name or their account is
    # gone. Never fall back to their email: this endpoint is unauthenticated.
    inviter_name: str | None = None
    organization_name: str | None = None
    # Initial project name only (no id or slug) and optional note.
    project_name: str | None = None
    note: str | None = None


# Do not add an email field: a link could then create an account for someone else.
class InvitationAcceptRequest(BaseModel):
    """Payload to redeem an invitation link.

    The account always gets the invited email address. ``password`` must meet the
    registration password policy.
    """

    # Required for new accounts. Signed-in users joining another organization
    # omit it to keep their existing password.
    password: str | None = Field(default=None, max_length=PASSWORD_MAX_LENGTH)
    name: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator("password")
    @classmethod
    def _enforce_password_policy(cls, value: str | None) -> str | None:
        return None if value is None else validate_password_strength(value)


class InvitationAcceptResponse(AuthUserResponse):
    """The account after accepting, plus where it starts.

    ``project_path`` is the org-qualified path of the project's Home when the
    invitation named a project and the account now reaches it; ``None``
    otherwise, and the app picks the organization's home.
    """

    project_path: str | None = None
