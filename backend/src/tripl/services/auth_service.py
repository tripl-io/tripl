from __future__ import annotations

import asyncio
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import Delete, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, selectinload

from tripl import tenancy
from tripl.auth_utils import (
    hash_password,
    hash_session_token,
    new_session_token,
    normalize_email,
    password_hash_needs_rehash,
    verify_password,
)
from tripl.config import REGISTRATION_OPEN, settings
from tripl.middleware.org_context import current_org
from tripl.models.api_key import ApiKey
from tripl.models.domain_enums import ApiKeyScope, OrganizationRole, OrganizationStatus
from tripl.models.organization import DEFAULT_ORG_ID, Organization, OrganizationMember
from tripl.models.password_reset_token import PasswordResetToken
from tripl.models.platform_step_in import PlatformStepIn
from tripl.models.user import User
from tripl.models.user_session import AUTH_METHOD_PASSWORD, AUTH_METHOD_SSO, UserSession
from tripl.schemas.auth import (
    ActiveStepInOut,
    AuthUserResponse,
    LoginRequest,
    OrgMembershipOut,
    RegisterRequest,
)
from tripl.services import app_settings_service, email_verification_service
from tripl.services.step_in_expiry import close_expired_step_ins

# Password-reset link lifetime. Short on purpose: a reset link is a bearer
# credential, so it should be usable just long enough for a human to open their
# inbox and click through.
PASSWORD_RESET_TTL_HOURS = 1
# 32 bytes ≈ 256 bits of entropy via ``secrets.token_urlsafe`` — the same
# generator and width as session tokens, so a reset token is never guessable.
PASSWORD_RESET_TOKEN_BYTES = 32

# Shown when a closed instance refuses a signup. Names the exact lever so the
# would-be member can tell an owner what to do, without hinting at whether the
# submitted address already has an account.
REGISTRATION_CLOSED_MESSAGE = (
    "Registration is closed on this instance. Ask an owner to enable it under "
    "Settings -> Instance -> Security & access (or set REGISTRATION_MODE=open) "
    "to create an account."
)

# Hosted sign-up refuses up front when the operator relay cannot send: the new
# account could never verify its address, so it could never use the app.
EMAIL_DELIVERY_NOT_CONFIGURED_MESSAGE = "Email delivery is not configured"

# Single neutral message for both the "we emailed you" and "no such account"
# cases so the request endpoint never reveals whether an address is registered.
PASSWORD_RESET_NEUTRAL_MESSAGE = (
    "If an account exists for that email, a password reset link is on its way."
)
# Deliberately identical for invalid / expired / already-used tokens so confirm
# never leaks which of those a rejected token hit.
_PASSWORD_RESET_INVALID_MESSAGE = "This password reset link is invalid or has expired."

# Tag mixed into every owner-set advisory-lock key. The key is per organization
# (F20 PR4): who owns org A has nothing to do with who owns org B, so their
# owner changes need not wait for each other. Hashed with a fixed tag so the
# keys are stable across releases and unlikely to collide with other advisory
# locks.
_OWNER_SET_LOCK_TAG = b"trplown1"
_DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def normalize_name(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _session_expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(hours=settings.session_ttl_hours)


async def _get_user_by_email(session: AsyncSession, email: str) -> User | None:
    statement = select(User).where(User.email == email)
    return await session.scalar(statement)


async def has_any_users(session: AsyncSession) -> bool:
    """Whether the instance has at least one registered user.

    Single source of truth for the "fresh instance" check: powers both the
    first-user-becomes-owner rule and the unauthenticated /auth/status endpoint.
    """
    user_count = await session.scalar(select(func.count()).select_from(User))
    return bool(user_count)


async def _create_user_session(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    sso_organization_id: uuid.UUID | None = None,
    credential_epoch: int | None = None,
) -> str:
    """A new browser session; an SSO one when ``sso_organization_id`` is given."""
    epoch = (
        credential_epoch
        if credential_epoch is not None
        else (await session.scalar(select(User.credential_epoch).where(User.id == user_id)) or 0)
    )
    session_token = new_session_token()
    session.add(
        UserSession(
            user_id=user_id,
            session_token_hash=hash_session_token(session_token),
            expires_at=_session_expires_at(),
            auth_method=AUTH_METHOD_PASSWORD if sso_organization_id is None else AUTH_METHOD_SSO,
            sso_organization_id=sso_organization_id,
            credential_epoch=epoch,
        )
    )
    await session.flush()
    return session_token


async def create_session_for_user(
    session: AsyncSession, user_id: uuid.UUID, *, sso_organization_id: uuid.UUID | None = None
) -> str:
    """Issue a session token for an existing user, for flows outside this module.

    Exists so ``invitation_service`` can log the invitee straight in after
    redeeming, and the SSO sign-in (``sso_login_service``) can issue a session
    of ``auth_method='sso'`` for the organization it signed in to, without
    reaching across a module boundary into a private helper or growing a second
    copy of the TTL and hashing rules. Does not commit — the caller owns the
    transaction.
    """
    return await _create_user_session(session, user_id, sso_organization_id=sso_organization_id)


def owner_set_lock_key(org_id: uuid.UUID) -> int:
    """The signed 64-bit advisory-lock key guarding ``org_id``'s owner set."""
    digest = hashlib.blake2b(_OWNER_SET_LOCK_TAG + org_id.bytes, digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


async def acquire_owner_set_xact_lock(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Serialise every change to who owns ``org_id``: entry to the set, and exit.

    Registration takes the default organization's lock BEFORE the
    ``has_any_users`` check so two concurrent first registrations can't both
    observe an empty users table and both become owner (TOCTOU). The same key
    guards the demotion side in ``user_service.update_org_role``, where two
    concurrent demotions of an organization's last two owners would otherwise
    each see the other as the survivor and leave it with none. One invariant per
    organization, one lock per organization.

    Lock order, which is what keeps these locks deadlock-free:

    * a transaction holds at most ONE owner-set lock;
    * while holding it, the only advisory lock it may still take is the
      public-demo inviter mint lock (``invitation_service.acquire_demo_mint_locks``),
      and that one is a leaf: nothing is acquired while holding it.

    Taking an owner-set lock while already holding some other lock is allowed
    (a demo's promotion takes it at the end of a seed that took search-index
    locks, ``invitation_service.share_demo_with_colleagues``): no holder of an
    owner-set lock ever waits for anything but a mint lock, so no cycle can
    form. A new path that needs two organizations' locks at once must define a
    global order first (sort by key) and say so here.

    PostgreSQL-only: SQLite (tests) has no advisory
    locks, so this is a no-op there — the suite runs on a single in-memory
    connection where the race cannot occur, so tests are unaffected. The lock
    auto-releases when the surrounding transaction commits or rolls back.
    """
    bind = session.get_bind()
    if bind.dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": owner_set_lock_key(org_id)},
    )


async def is_registration_allowed(session: AsyncSession, *, is_first_user: bool) -> bool:
    """Whether POST /auth/register would be accepted right now.

    The first-owner bootstrap on an empty instance is always allowed — otherwise
    an instance whose owner had closed registration could never be re-claimed
    after a reset. Every later signup needs the instance to be in "open" mode
    (the shipped default; see ``Settings.registration_mode``).
    """
    if is_first_user:
        return True
    return await app_settings_service.get_registration_mode(session) == REGISTRATION_OPEN


def add_organization_membership(
    session: AsyncSession,
    user: User,
    *,
    organization_id: uuid.UUID,
    org_role: OrganizationRole,
) -> OrganizationMember:
    """Stage ``user``'s membership row; the caller flushes and commits.

    Every user creation writes one: the membership is the user's only source of
    rights (F20 PR4), and without it they would get 404 on every
    ``/api/v1/orgs/{org}/...`` URL (and 400 on a hosted instance).
    """
    member = OrganizationMember(
        organization_id=organization_id,
        user_id=user.id,
        role=OrganizationRole(org_role).value,
    )
    session.add(member)
    return member


async def register_user(session: AsyncSession, data: RegisterRequest) -> tuple[User, str]:
    """Self-hosted self-service sign-up into the default organization.

    A multi-tenant instance signs up through its tenancy policy instead
    (``tenancy.TenancyPolicy.register``).

    The first user becomes the default organization's owner AND a platform
    admin, so the instance always has someone who can manage members and the
    operator settings. Every later user joins as ``member``. Every account is
    recorded as email-verified at creation: there may be no SMTP to verify
    with, and nothing enforces it self-hosted anyway. It is not recorded as
    PROVEN (``users.email_proven_at``), so the first provider-verified sign-in
    for the address takes a non-admin account over (``oidc.accounts``).

    The advisory lock closes the TOCTOU window: taken before the empty-table
    check and held until this registration's commit, so a concurrent first
    registration waits and then observes this user — exactly one owner.
    """
    email = normalize_email(data.email)

    await acquire_owner_set_xact_lock(session, DEFAULT_ORG_ID)
    is_first_user = not await has_any_users(session)

    # Checked BEFORE the duplicate-email lookup on purpose: on a closed instance
    # every anonymous signup attempt gets the same 403, so the endpoint can't be
    # used to probe which addresses are registered.
    if not await is_registration_allowed(session, is_first_user=is_first_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=REGISTRATION_CLOSED_MESSAGE,
        )

    existing = await _get_user_by_email(session, email)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User with this email already exists",
        )

    bootstrap = is_first_user and not tenancy.multi_tenant()
    user = User(
        email=email,
        name=normalize_name(data.name),
        password_hash=await asyncio.to_thread(hash_password, data.password),
        is_platform_admin=bootstrap,
    )
    # Verified, as every self-hosted account is, but nobody showed they read the
    # address: the first provider sign-in for it takes the account over.
    email_verification_service.mark_verified(user, proven=False)
    session.add(user)
    await session.flush()
    add_organization_membership(
        session,
        user,
        organization_id=DEFAULT_ORG_ID,
        org_role=OrganizationRole.owner if bootstrap else OrganizationRole.member,
    )

    session_token = await _create_user_session(session, user.id)
    await session.commit()
    await session.refresh(user)
    return user, session_token


async def _membership_rows(
    session: AsyncSession, user_id: uuid.UUID
) -> list[tuple[uuid.UUID, str, str, str, str]]:
    """``(org id, slug, name, role, status)`` for every membership of ``user_id``.

    A ``deleting`` organization is gone for every read (F20 PR6); a
    ``suspended`` one is listed with its status (F20 PR14).
    """
    rows = await session.execute(
        select(
            Organization.id,
            Organization.slug,
            Organization.name,
            OrganizationMember.role,
            Organization.status,
        )
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(
            OrganizationMember.user_id == user_id,
            Organization.status != OrganizationStatus.deleting.value,
        )
        .order_by(Organization.name, Organization.slug)
    )
    return [
        (org_id, slug, name, str(role), str(org_status))
        for org_id, slug, name, role, org_status in rows.all()
    ]


async def _active_step_ins(session: AsyncSession, user: User) -> list[ActiveStepInOut]:
    """A platform admin's live read-only step-ins (F20 PR14), soonest to end first."""
    if not user.is_platform_admin:
        return []
    # Record the natural end of any step-in that ran out since it was last seen.
    await close_expired_step_ins(session, user)
    rows = await session.execute(
        select(PlatformStepIn.id, Organization.slug, PlatformStepIn.expires_at)
        .join(Organization, Organization.id == PlatformStepIn.organization_id)
        .where(
            PlatformStepIn.user_id == user.id,
            PlatformStepIn.ended_at.is_(None),
            PlatformStepIn.expires_at > datetime.now(UTC),
            Organization.status != OrganizationStatus.deleting.value,
        )
        .order_by(PlatformStepIn.expires_at, Organization.slug)
    )
    return [
        ActiveStepInOut(id=step_in_id, org_slug=slug, expires_at=expires_at)
        for step_in_id, slug, expires_at in rows.all()
    ]


async def build_auth_user_response(
    session: AsyncSession, user: User, *, api_key_scope: str | None = None
) -> AuthUserResponse:
    """``/auth/me`` (and the login/register answers) for ``user``.

    ``role`` is the user's role in the organization the request acts in: the
    bound one, else the default organization, else the user's only one; ``None``
    when none of those applies. ``orgs`` lists every membership so the UI can
    tell the roles apart once a user belongs to several. ``active_step_ins``
    lists a platform admin's live read-only step-ins (a browser session only),
    for the step-in banner.
    """
    rows = await _membership_rows(session, user.id)
    by_id = {org_id: role for org_id, _slug, _name, role, _status in rows}
    bound = current_org()
    target = None if bound is None else bound.id
    role: str | None = None
    if target is not None:
        role = by_id.get(target)
    elif DEFAULT_ORG_ID in by_id:
        role = by_id[DEFAULT_ORG_ID]
    else:
        # The user's only ACTIVE organization, as ``org_resolution`` binds it:
        # a suspended membership beside it is listed, never picked.
        active = [row for row in rows if row[4] == OrganizationStatus.active.value]
        if len(active) == 1:
            role = active[0][3]
    return AuthUserResponse(
        id=user.id,
        email=user.email,
        name=user.name,
        role=None if role is None else OrganizationRole(role),
        is_platform_admin=bool(user.is_platform_admin),
        email_verified=user.email_verified_at is not None,
        orgs=[
            OrgMembershipOut(
                slug=slug,
                name=name,
                role=OrganizationRole(org_role),
                status=OrganizationStatus(org_status),
            )
            for _org_id, slug, name, org_role, org_status in rows
        ],
        org=None if bound is None else bound.slug,
        api_key_scope=None if api_key_scope is None else ApiKeyScope(api_key_scope),
        active_step_ins=[] if api_key_scope is not None else await _active_step_ins(session, user),
        created_at=user.created_at,
        updated_at=user.updated_at,
    )


async def authenticate_user(session: AsyncSession, data: LoginRequest) -> tuple[User, str]:
    email = normalize_email(data.email)
    user = await _get_user_by_email(session, email)
    valid_password = await asyncio.to_thread(
        verify_password, data.password, user.password_hash if user else _DUMMY_PASSWORD_HASH
    )
    if user is None or not valid_password:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    # The password was checked without a lock. A provider takeover
    # (``oidc.accounts.reclaim``) or a password reset may have committed since;
    # re-read the hash under a share lock (it waits for one in flight) so a
    # session, or the rehash below, is never minted from a replaced password.
    row = (
        await session.execute(
            select(User.password_hash, User.credential_epoch)
            .where(User.id == user.id)
            .with_for_update(read=True)
        )
    ).first()
    if row is None or row[0] != user.password_hash:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )
    current_epoch = row[1]

    # Opportunistic rehash: if the stored hash predates a scrypt-cost bump, we
    # have the plaintext in hand, so upgrade it to the current parameters now.
    if password_hash_needs_rehash(user.password_hash):
        user.password_hash = await asyncio.to_thread(hash_password, data.password)

    await session.execute(
        delete(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.expires_at <= datetime.now(UTC),
        )
        .execution_options(synchronize_session=False)
    )
    session_token = await _create_user_session(session, user.id, credential_epoch=current_epoch)
    await session.commit()
    await session.refresh(user)
    return user, session_token


async def get_session_by_token(session: AsyncSession, session_token: str) -> UserSession | None:
    """The live session ``session_token`` names, with its user; ``None`` when unknown or expired.

    The auth dependency reads ``auth_method`` / ``sso_organization_id`` off it
    for an organization's "SSO required" (F20).
    """
    statement = (
        select(UserSession)
        .options(selectinload(UserSession.user))
        .where(UserSession.session_token_hash == hash_session_token(session_token))
    )
    db_session = await session.scalar(statement)
    if db_session is None:
        return None

    if (
        db_session.expires_at <= datetime.now(UTC)
        or db_session.credential_epoch != db_session.user.credential_epoch
    ):
        await session.delete(db_session)
        await session.commit()
        return None

    return db_session


async def credential_still_live(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    user_session_id: uuid.UUID | None = None,
    api_key_id: uuid.UUID | None = None,
) -> bool:
    """Whether the session or API key a request authenticated with still signs it in.

    For a response that outlives its request (the project event stream): a
    sign-out or a password reset deletes the session, a revocation or a reset
    revokes the key, and either may run out. Opens (and closes) its own
    short-lived session. Checks only the credentials given.
    """
    now = datetime.now(UTC)
    async with session_factory() as session:
        if user_session_id is not None:
            session_row = (
                await session.execute(
                    select(
                        UserSession.expires_at,
                        UserSession.credential_epoch,
                        User.credential_epoch,
                    )
                    .join(User, User.id == UserSession.user_id)
                    .where(UserSession.id == user_session_id)
                )
            ).first()
            if session_row is None:
                return False
            expires_at, session_epoch, user_epoch = session_row
            if expires_at <= now or session_epoch != user_epoch:
                return False
        if api_key_id is not None:
            key_row = (
                await session.execute(
                    select(ApiKey, User.credential_epoch)
                    .join(User, User.id == ApiKey.user_id)
                    .where(ApiKey.id == api_key_id)
                )
            ).first()
            if key_row is None:
                return False
            key, user_epoch = key_row
            if key.revoked_at is not None or key.credential_epoch != user_epoch:
                return False
            if key.expires_at is not None and key.expires_at <= now:
                return False
    return True


async def get_user_by_session_token(session: AsyncSession, session_token: str) -> User | None:
    db_session = await get_session_by_token(session, session_token)
    return None if db_session is None else db_session.user


async def logout_session(session: AsyncSession, session_token: str | None) -> None:
    if session_token is None:
        return

    await session.execute(
        delete(UserSession).where(
            UserSession.session_token_hash == hash_session_token(session_token)
        )
    )
    await session.commit()


def _hash_reset_token(raw_token: str) -> str:
    """Digest a raw reset token for storage/lookup.

    Reuses the shared keyed-HMAC token hasher (``auth_utils.hash_session_token``)
    rather than rolling a new one: only the digest is ever persisted, so a leaked
    ``password_reset_tokens`` column is useless without ``SECRET_KEY``.
    """
    return hash_session_token(raw_token)


def _reset_expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(hours=PASSWORD_RESET_TTL_HOURS)


def _reset_tokens_of(user_id: uuid.UUID, *, exclude_id: uuid.UUID | None = None) -> Delete:
    """Drop a user's outstanding reset tokens (optionally keeping ``exclude_id``).

    Keeps at most one reset link live per user: run when issuing a new token
    (supersede any earlier link) and on a successful confirm (invalidate every
    sibling of the just-consumed token).
    """
    statement = delete(PasswordResetToken).where(PasswordResetToken.user_id == user_id)
    if exclude_id is not None:
        statement = statement.where(PasswordResetToken.id != exclude_id)
    return statement.execution_options(synchronize_session=False)


def password_reset_path(raw_token: str) -> str:
    """Where a reset link points on the app's public URL.

    The SPA reads ``?reset_token=`` off the ``/auth`` route and switches to
    reset mode.
    """
    return f"/auth?reset_token={raw_token}"


def stage_password_reset_token(
    session: Session, user_id: uuid.UUID, *, issued_by_id: uuid.UUID | None = None
) -> tuple[str, datetime]:
    """Stage a new single-use reset token for ``user_id``. No commit.

    Returns the raw token and when it expires. Every reset token is minted
    here, whether its link is mailed (:func:`request_password_reset`) or handed
    over (``password_reset_links``), so all of them live
    ``PASSWORD_RESET_TTL_HOURS``, work once, and replace any earlier link of
    the account. Sync so the ``tripl-admin`` shell tool, which has no event
    loop, mints through it too; async callers go through
    ``AsyncSession.run_sync``.
    """
    session.execute(_reset_tokens_of(user_id))
    raw_token = secrets.token_urlsafe(PASSWORD_RESET_TOKEN_BYTES)
    expires_at = _reset_expires_at()
    session.add(
        PasswordResetToken(
            user_id=user_id,
            token_hash=_hash_reset_token(raw_token),
            expires_at=expires_at,
            issued_by_id=issued_by_id,
        )
    )
    return raw_token, expires_at


async def request_password_reset(session: AsyncSession, email: str) -> tuple[User, str] | None:
    """Issue a single-use reset token for ``email`` when a user exists.

    Returns ``(user, raw_token)`` when an account matches — the caller emails the
    raw token — or ``None`` when no account matches. The caller responds
    identically either way, so this never reveals whether an address is
    registered. Any earlier outstanding token for the user is invalidated so only
    the newest link works.
    """
    user = await _get_user_by_email(session, normalize_email(email))
    if user is None:
        return None

    raw_token, _expires_at = await session.run_sync(stage_password_reset_token, user.id)
    await session.commit()
    return user, raw_token


async def revoke_all_credentials(
    session: AsyncSession,
    user: User,
    *,
    new_password_hash: str,
    now: datetime,
    keep_reset_token_id: uuid.UUID | None = None,
) -> None:
    """Replace ``user``'s password and end everything minted under the old one. No commit.

    Sessions and password reset tokens go (``keep_reset_token_id``, the one
    being redeemed, stays); API keys are revoked, not deleted, so the audit
    trail keeps their rows.
    """
    # Lock the row first: a password sign-in re-reads the hash under a share
    # lock before it creates a session, so one that verified the old password
    # either finishes before this runs (and its session is deleted below) or
    # waits and sees the new hash.
    current_epoch = await session.scalar(
        select(User.credential_epoch).where(User.id == user.id).with_for_update()
    )
    user.password_hash = new_password_hash
    user.credential_epoch = (current_epoch or 0) + 1
    await session.execute(
        delete(UserSession)
        .where(UserSession.user_id == user.id)
        .execution_options(synchronize_session=False)
    )
    await session.execute(_reset_tokens_of(user.id, exclude_id=keep_reset_token_id))
    await session.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.flush()


async def confirm_password_reset(session: AsyncSession, raw_token: str, new_password: str) -> None:
    """Consume a reset token and set the user's new password.

    The token must exist, be unexpired and unused. On success the password is
    re-hashed with the shared policy-enforced hasher, the token is marked used
    (single-use), every other outstanding token for the user is dropped, all
    active sessions are cleared so a reset always ends other logins, and every
    live API key of the user is revoked (a reset is what an owner does when the
    account may be compromised). The address counts as verified: a mailed link
    reached it, an organization owner's or admin's link is only ever issued to
    an account already verified, and ``tripl-admin``'s operator vouches for it
    (``password_reset_links``). A mailed or ``tripl-admin`` link also records
    the address as proven (``users.email_proven_at``); an owner's or admin's
    does not. That grants nothing further (no
    ``PLATFORM_ADMIN_EMAILS`` promotion: see ``email_verification_service``).
    Password strength is enforced upstream at the schema boundary (same policy
    as register), so an invalid password never reaches here.
    """
    row = await session.scalar(
        select(PasswordResetToken).where(
            PasswordResetToken.token_hash == _hash_reset_token(raw_token)
        )
    )
    now = datetime.now(UTC)
    if row is None or row.used_at is not None or row.expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_PASSWORD_RESET_INVALID_MESSAGE,
        )

    user = await session.get(User, row.user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_PASSWORD_RESET_INVALID_MESSAGE,
        )

    if row.issued_by_id is not None:
        # A link handed over by an owner or admin was vouched for when minted;
        # their say over the account can have ended since (removed, demoted,
        # the account promoted or in an organization they don't manage), so
        # vouch again. Imported here: ``password_reset_links`` imports this module.
        from tripl.services import password_reset_links

        if not await password_reset_links.still_vouched_for(
            session, issued_by_id=row.issued_by_id, user_id=user.id
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=_PASSWORD_RESET_INVALID_MESSAGE,
            )

    # Locked before the re-read: two redemptions of one link cannot both pass it.
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    fresh_row = await session.scalar(
        select(PasswordResetToken)
        .where(PasswordResetToken.id == row.id)
        .execution_options(populate_existing=True)
    )
    if fresh_row is None or fresh_row.used_at is not None or fresh_row.expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_PASSWORD_RESET_INVALID_MESSAGE,
        )
    await revoke_all_credentials(
        session,
        user,
        new_password_hash=await asyncio.to_thread(hash_password, new_password),
        now=now,
        keep_reset_token_id=fresh_row.id,
    )
    # The address is proven or vouched for (see the docstring). No
    # platform-admin grant here: only a confirmed verification link does that.
    # A link an owner or admin handed over reached whoever they gave it to,
    # not necessarily the address, so it proves nothing about the address.
    email_verification_service.mark_verified(user, now=now, proven=row.issued_by_id is None)
    fresh_row.used_at = now
    await session.commit()
