import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator

from tripl import tenancy
from tripl.models.domain_enums import ApiKeyScope, OrganizationRole, OrganizationStatus
from tripl.schemas.organization import (
    ORG_NAME_MAX_LENGTH,
    check_org_slug,
    clean_org_name,
)

# Organization role vocabulary (``owner``, ``admin``, ``member``) used by the
# users API and ``/auth/me``. Project-level permissions use project roles.
Role = OrganizationRole

# Single source of truth for password validation before storage.
# ``frontend/src/lib/passwordPolicy.ts`` mirrors these rules.
PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 255
PASSWORD_POLICY_MESSAGE = (
    "Password must be at least 12 characters and include a number and a symbol."
)


def validate_password_strength(value: str) -> str:
    """Enforce the password policy when setting a password.

    Requires at least ``PASSWORD_MIN_LENGTH`` characters, one digit, and one
    non-alphanumeric, non-whitespace symbol. Not applied on login so accounts
    with older passwords can still sign in.
    """
    has_digit = any(char.isdigit() for char in value)
    # A whitespace char is not a "symbol" — the user-facing copy promises a real
    # punctuation/symbol character, so a trailing space must not satisfy the rule.
    has_symbol = any(not char.isalnum() and not char.isspace() for char in value)
    if len(value) < PASSWORD_MIN_LENGTH or not has_digit or not has_symbol:
        raise ValueError(PASSWORD_POLICY_MESSAGE)
    return value


class RegisterRequest(BaseModel):
    # EmailStr checks RFC syntax and lowercases only the domain. ``auth_service``
    # must apply ``normalize_email`` before it looks up or stores the address.
    email: EmailStr
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    # Required on hosted instances (``DEPLOYMENT_MODE=hosted``) to create the
    # caller's initial organization. Ignored and cleared on self-hosted
    # instances, where the user joins the default organization.
    org_name: str | None = None
    org_slug: str | None = None

    @field_validator("password")
    @classmethod
    def _enforce_password_policy(cls, value: str) -> str:
        return validate_password_strength(value)

    @model_validator(mode="after")
    def _organization_fields_by_mode(self) -> Self:
        if not tenancy.multi_tenant():
            self.org_name = None
            self.org_slug = None
            return self
        if self.org_name is None or self.org_slug is None:
            raise ValueError("org_name and org_slug are required to sign up on this instance")
        org_name = clean_org_name(self.org_name)
        if len(org_name) > ORG_NAME_MAX_LENGTH:
            raise ValueError(f"org_name must be at most {ORG_NAME_MAX_LENGTH} characters")
        # ``check_org_slug`` enforces 1..ORG_SLUG_MAX_LENGTH itself.
        self.org_name = org_name
        self.org_slug = check_org_slug(self.org_slug)
        return self


class VerifyEmailConfirmRequest(BaseModel):
    """``POST /auth/verify-email/confirm``: the raw token from the emailed link."""

    token: str = Field(min_length=1, max_length=512)


class LoginRequest(BaseModel):
    # Lenient so legacy email formats can still sign in and any wrong password
    # gets a uniform 401 instead of a 422 revealing password length rules.
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)


class AuthStatusResponse(BaseModel):
    # True once at least one user exists (always true on hosted instances).
    has_users: bool
    # Whether ``POST /auth/register`` is open. Always true on an empty
    # self-hosted instance so the first owner can claim it.
    registration_enabled: bool = True
    # Whether SMTP host and From address are both configured.
    email_configured: bool = False
    # ``self_hosted`` or ``hosted`` (from ``DEPLOYMENT_MODE``).
    deployment_mode: Literal["self_hosted", "hosted"] = "self_hosted"
    # True on hosted instances where accounts must verify email before use.
    email_verification_required: bool = False
    # True when ``GOOGLE_CLIENT_ID`` and ``GOOGLE_CLIENT_SECRET`` are set.
    google_sign_in: bool = False
    # True when OIDC issuer, client id, and secret are set.
    oidc_sign_in: bool = False
    oidc_button_label: str | None = None
    # True on public demo instances (``PUBLIC_DEMO``).
    public_demo: bool = False
    # True when this edition supports multiple organizations.
    multi_org: bool = False


class OrgMembershipOut(BaseModel):
    """One organization the signed-in user belongs to, with their role there.

    Suspended organizations remain listed with ``status="suspended"`` so
    clients can explain why access is blocked.
    """

    slug: str
    name: str
    role: Role
    status: OrganizationStatus = OrganizationStatus.active


class ActiveStepInOut(BaseModel):
    """Active read-only platform-admin step-in session."""

    id: uuid.UUID
    org_slug: str
    expires_at: datetime


# Built by ``auth_service.build_auth_user_response``.
class AuthUserResponse(BaseModel):
    """The signed-in account and its organization memberships.

    ``role`` is the role in the organization the request acts in (``org``). When
    ``org`` is ``None``, it is the role in the default organization, else in the
    user's only active one. It is ``None`` when no such membership exists.
    ``is_platform_admin`` grants operator settings only, not membership inside any
    organization.
    """

    id: uuid.UUID
    email: str
    name: str | None
    role: Role | None
    is_platform_admin: bool = False
    # True when ``users.email_verified_at`` is set (enforced on hosted instances).
    email_verified: bool = False
    orgs: list[OrgMembershipOut] = Field(default_factory=list)
    # Active organization slug when bound (for example an API key's org), or
    # ``None`` for browser sessions on ``/auth/me``.
    org: str | None = None
    # ``read`` or ``write`` for API key auth, or ``None`` for browser sessions.
    api_key_scope: ApiKeyScope | None = None
    # Active read-only platform-admin step-ins; empty for other users and API keys.
    active_step_ins: list[ActiveStepInOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


# Built by ``user_service`` from the organization membership row.
class UserListItem(BaseModel):
    """A member of the active organization and their organization role."""

    id: uuid.UUID
    email: str
    name: str | None
    role: Role
    created_at: datetime


class MemberPasswordResetLink(BaseModel):
    """One-time password reset link returned for an organization member.

    ``reset_path`` is relative to the app base URL (``/auth?reset_token=...``).
    The raw token is returned once, expires at ``expires_at``, and is
    invalidated if a newer link is generated.
    """

    user_id: uuid.UUID
    email: str
    reset_path: str
    expires_at: datetime


class UserRoleUpdate(BaseModel):
    """New organization role (``owner``, ``admin``, or ``member``) for ``PATCH /users/{id}``.

    Project write permissions are managed separately through project roles.
    """

    role: Role
