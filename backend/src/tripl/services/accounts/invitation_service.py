from __future__ import annotations

import asyncio
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import extensions, tenancy
from tripl.auth_utils import hash_password, hash_session_token, normalize_email
from tripl.context import require_org_id
from tripl.models.audit_log import AuditLog
from tripl.models.domain_enums import OrganizationRole
from tripl.models.invitation import Invitation
from tripl.models.organization import Organization, OrganizationMember
from tripl.models.project import Project
from tripl.models.project_member import ProjectMember
from tripl.models.user import User
from tripl.services.accounts import auth_service, email_verification_service, invitation_project
from tripl.services.audit import audit_service
from tripl.services.domain_errors import DomainError
from tripl.services.orgs.org_resolution import ORG_IS_ACTIVE
from tripl.services.projects.project_access import ORG_ROLE_RANK

# Long enough that an owner can hand the link over out of band (SMTP is
# optional, so "paste it into Slack" is a first-class path), short enough that a
# forgotten invite is not a standing key to the instance.
INVITATION_TTL_HOURS = 72
# Same generator and width as session and password-reset tokens: 32 bytes via
# ``secrets.token_urlsafe`` is ~256 bits, so the link is not guessable.
INVITATION_TOKEN_BYTES = 32
DEMO_ORGANIZATION_CAPACITY = 10
DEMO_INVITATIONS_PER_HOUR = 10
# The audit action every mint files (:func:`create_invitation`, its one writer).
# The public-demo hourly quota counts these rows, see
# :func:`_check_demo_invitation_limits` for why the audit log is that ledger.
INVITE_AUDIT_ACTION = "user.invite"
# Tag of the per-inviter mint-quota advisory lock: its own key space, so an
# inviter's key can never be an organization's owner-set key.
_DEMO_MINT_LOCK_TAG = b"trplinv1"

# Deliberately identical for unknown / expired / already-used tokens so a
# rejected redemption never reveals which of those it hit.
INVALID_INVITATION_MESSAGE = "This invitation link is invalid, expired, or already used."


def _hash_token(raw_token: str) -> str:
    """Digest an invitation token for storage and lookup.

    Reuses the shared keyed-HMAC hasher rather than adding a third token shape:
    only the digest is persisted, so a leaked ``invitations`` table is useless
    without ``SECRET_KEY``.
    """
    return hash_session_token(raw_token)


def _expires_at() -> datetime:
    return datetime.now(UTC) + timedelta(hours=INVITATION_TTL_HOURS)


async def drop_pending_invitations(
    session: AsyncSession,
    organization_id: uuid.UUID,
    *,
    invited_by_user_id: uuid.UUID,
    email: str | None = None,
    above_role: OrganizationRole | None = None,
) -> int:
    """Delete unused invitations backed by a removed or demoted member without committing.

    Prevents a removed or demoted member from regaining access via earlier
    links. Filters by ``invited_by_user_id`` (plus ``email`` on removal);
    ``above_role`` restricts deletion to roles above it. Returns count.
    """
    condition = Invitation.invited_by_user_id == invited_by_user_id
    if email is not None:
        condition = or_(condition, Invitation.email == normalize_email(email))
    query = delete(Invitation).where(
        Invitation.organization_id == organization_id,
        Invitation.used_at.is_(None),
        condition,
    )
    if above_role is not None:
        floor = ORG_ROLE_RANK[OrganizationRole(above_role).value]
        query = query.where(
            Invitation.org_role.in_([role for role, rank in ORG_ROLE_RANK.items() if rank > floor])
        )
    result = await session.execute(query.execution_options(synchronize_session=False))
    return int(getattr(result, "rowcount", 0) or 0)


async def create_invitation(
    session: AsyncSession,
    *,
    email: str,
    org_role: OrganizationRole,
    organization_id: uuid.UUID,
    invited_by_user_id: uuid.UUID,
    project_id: uuid.UUID | None = None,
    project_role: str | None = None,
    note: str | None = None,
) -> tuple[Invitation, str]:
    """Mint a single-use invitation; commit and return ``(row, raw_token)``.

    The raw token is returned once so the inviter can share the link without SMTP;
    only its digest is stored. Raises 409 if the address is already a member here. An
    account from elsewhere may be invited and accepts via :func:`accept_as_signed_in`.
    Replaces a pending invite for the same address and organization. A public demo
    allows only the ``member`` role, with no project or note.
    """
    normalized = normalize_email(email)
    if tenancy.public_demo():
        if OrganizationRole(org_role) != OrganizationRole.member:
            raise HTTPException(
                status_code=403, detail="Public demo invitations allow only members."
            )
        if project_id is not None or note:
            raise HTTPException(
                status_code=403,
                detail="Public demo invitations cannot name a project or carry a note.",
            )
        await acquire_demo_mint_locks(session, organization_id, invited_by_user_id)

    existing_member: uuid.UUID | None = await session.scalar(
        select(OrganizationMember.id)
        .join(User, User.id == OrganizationMember.user_id)
        .where(User.email == normalized, OrganizationMember.organization_id == organization_id)
    )
    if existing_member is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "That email already has an account in this organization. "
                "Change their role from Members instead."
            ),
        )

    if project_id is not None:
        inviter = await session.get(User, invited_by_user_id)
        if inviter is None:  # pragma: no cover - the route passes the signed-in user
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)
        await invitation_project.check_project_for_invitation(
            session,
            organization_id=organization_id,
            inviter=inviter,
            project_id=project_id,
            project_role=project_role or "viewer",
        )

    if tenancy.public_demo():
        await _check_demo_invitation_limits(
            session, organization_id, invited_by_user_id, normalized
        )

    await session.execute(
        delete(Invitation)
        .where(
            Invitation.email == normalized,
            Invitation.organization_id == organization_id,
            Invitation.used_at.is_(None),
        )
        .execution_options(synchronize_session=False)
    )

    raw_token = secrets.token_urlsafe(INVITATION_TOKEN_BYTES)
    invitation = Invitation(
        email=normalized,
        org_role=OrganizationRole(org_role).value,
        organization_id=organization_id,
        token_hash=_hash_token(raw_token),
        invited_by_user_id=invited_by_user_id,
        expires_at=_expires_at(),
        project_id=project_id,
        project_role=(project_role or "viewer") if project_id is not None else None,
        note=note or None,
    )
    session.add(invitation)
    await session.flush()
    # The one place a mint is audited, in the mint's own transaction: the
    # public-demo quota counts these rows under the locks taken above, so the
    # row must be durable exactly when the invitation is.
    payload: dict[str, object] = {"role": invitation.org_role}
    if invitation.project_id is not None:
        payload["project_id"] = str(invitation.project_id)
        payload["project_role"] = invitation.project_role
    if tenancy.public_demo():
        payload["public_demo"] = True
    await audit_service.record(
        session,
        user=await session.get(User, invited_by_user_id),
        action=INVITE_AUDIT_ACTION,
        target_type="invitation",
        target_id=invitation.id,
        target_name=invitation.email,
        payload=payload,
        organization_id=organization_id,
        commit=False,
    )
    await session.commit()
    await session.refresh(invitation)
    return invitation, raw_token


def demo_mint_lock_key(inviter_id: uuid.UUID) -> int:
    """The signed 64-bit advisory-lock key guarding ``inviter_id``'s mint quota."""
    digest = hashlib.blake2b(_DEMO_MINT_LOCK_TAG + inviter_id.bytes, digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


async def acquire_demo_mint_locks(
    session: AsyncSession, organization_id: uuid.UUID, inviter_id: uuid.UUID
) -> None:
    """Serialize public-demo mints on both org and inviter quotas in lock order.

    Acquires the org's owner-set lock first (shared with acceptance so capacity
    is checked atomically), then the leaf inviter mint lock. Nothing may be
    locked while holding the mint lock. PostgreSQL-only (no-op on SQLite).
    """
    await auth_service.acquire_owner_set_xact_lock(session, organization_id)
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": demo_mint_lock_key(inviter_id)}
    )


async def _check_demo_invitation_limits(
    session: AsyncSession, org_id: uuid.UUID, inviter_id: uuid.UUID, email: str
) -> None:
    """Enforce public-demo hourly mint and capacity quotas under mint locks.

    Counts append-only ``user.invite`` audit rows rather than ``invitations``
    because revocations and re-invites hard-delete invitation rows and would
    otherwise bypass the hourly limit. Callers must hold :func:`acquire_demo_mint_locks`.
    """
    now = datetime.now(UTC)
    for dimension in (AuditLog.organization_id == org_id, AuditLog.user_id == inviter_id):
        count = await session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == INVITE_AUDIT_ACTION,
                AuditLog.created_at >= now - timedelta(hours=1),
                dimension,
            )
        )
        if (count or 0) >= DEMO_INVITATIONS_PER_HOUR:
            raise HTTPException(
                status_code=429, detail="Public demo invitation limit: 10 per hour."
            )
    members = await session.scalar(
        select(func.count())
        .select_from(OrganizationMember)
        .where(
            OrganizationMember.organization_id == org_id,
        )
    )
    pending = await session.scalar(
        select(func.count())
        .select_from(Invitation)
        .where(
            Invitation.organization_id == org_id,
            Invitation.used_at.is_(None),
            Invitation.expires_at > now,
            Invitation.email != email,
        )
    )
    if (members or 0) + (pending or 0) >= DEMO_ORGANIZATION_CAPACITY:
        raise HTTPException(
            status_code=409,
            detail="Public demo organizations allow 10 members and pending invitations.",
        )


async def list_pending_invitations(
    session: AsyncSession, organization_id: uuid.UUID | None = None
) -> list[Invitation]:
    """Outstanding invitations into ``organization_id`` (default: the bound one), newest first.

    Expired-but-unused rows are included on purpose: an owner needs to see that
    a link they sent has gone stale, which is exactly when they would re-issue
    it. The redeem path still refuses them.
    """
    org_id = organization_id if organization_id is not None else require_org_id()
    rows = await session.scalars(
        select(Invitation)
        .where(Invitation.used_at.is_(None), Invitation.organization_id == org_id)
        .order_by(Invitation.created_at.desc())
    )
    return list(rows)


async def revoke_invitation(
    session: AsyncSession, invitation_id: uuid.UUID, organization_id: uuid.UUID | None = None
) -> None:
    """Delete an outstanding invitation, making its link stop working immediately.

    Only an invitation into ``organization_id`` (default: the bound one); any
    other is the same 404 as an unknown id.
    """
    org_id = organization_id if organization_id is not None else require_org_id()
    invitation = await session.get(Invitation, invitation_id)
    if invitation is None or invitation.organization_id != org_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
    await session.delete(invitation)
    await session.commit()


def display_name(user: User | None) -> str | None:
    """How an invitation names the person who sent it: their name, else their address.

    ``None`` when the inviter's account is gone (``invited_by_user_id`` is
    ``ON DELETE SET NULL``), and the texts then say "You were invited".
    """
    if user is None:
        return None
    return (user.name or "").strip() or user.email


async def invitation_sender(
    session: AsyncSession, invitation: Invitation
) -> tuple[str | None, str | None]:
    """Return ``(inviter_name, organization_name)`` for an unauthenticated preview.

    Exposes only the inviter's display name, never their email address; returns
    ``None`` when the inviter has no name set.
    """
    inviter = (
        await session.get(User, invitation.invited_by_user_id)
        if invitation.invited_by_user_id is not None
        else None
    )
    organization_name = await session.scalar(
        select(Organization.name).where(Organization.id == invitation.organization_id)
    )
    inviter_name = (inviter.name or "").strip() if inviter is not None else ""
    return inviter_name or None, organization_name


async def get_valid_invitation(session: AsyncSession, raw_token: str) -> Invitation:
    """Resolve a redeemable invitation, or raise the single neutral 400.

    Unknown, expired and already-used tokens are indistinguishable to the caller.
    """
    invitation = await session.scalar(
        select(Invitation)
        .join(Organization, Organization.id == Invitation.organization_id)
        # Invitations into suspended or deleting organizations are invalid.
        .where(Invitation.token_hash == _hash_token(raw_token), ORG_IS_ACTIVE)
        .execution_options(populate_existing=True)
    )
    if (
        invitation is None
        or invitation.used_at is not None
        or invitation.expires_at <= datetime.now(UTC)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=INVALID_INVITATION_MESSAGE,
        )
    return invitation


async def redeem_invitation(
    session: AsyncSession,
    *,
    raw_token: str,
    password: str,
    name: str | None,
) -> tuple[User, str, Invitation]:
    """Consume an invitation, create its account, and return a live session. Commits.

    Works when registration is closed. Keep that out of ``is_registration_allowed``: a
    mistake there would open self-service sign-up. Take the email and role only from
    the invitation, so the link cannot create another identity. Hosted, the account stays
    unverified because the inviter also held the link; the caller mails a verification link.
    """
    if tenancy.public_demo():
        raise HTTPException(
            status_code=403, detail="Sign in with Google before accepting a demo invitation."
        )
    invitation = await get_valid_invitation(session, raw_token)

    # Re-checked here rather than trusted from mint time: an address can acquire
    # an account between minting and redeeming (the instance may be in "open"
    # mode, or the person may have registered themselves meanwhile).
    existing_user = await session.scalar(select(User).where(User.email == invitation.email))
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account already exists for this email. Sign in instead.",
        )

    stripped_name = (name or "").strip() or None
    user = User(
        email=invitation.email,
        name=stripped_name,
        password_hash=await asyncio.to_thread(hash_password, password),
    )
    if not email_verification_service.verification_required():
        # Not proven: the inviter holds the link too, so the first provider
        # sign-in for the address takes the account over.
        email_verification_service.mark_verified(user, proven=False)
    session.add(user)
    await session.flush()
    auth_service.add_organization_membership(
        session,
        user,
        organization_id=invitation.organization_id,
        org_role=OrganizationRole(invitation.org_role),
    )
    await invitation_project.grant_invited_project(session, invitation, user)

    invitation.used_at = datetime.now(UTC)
    session_token = await auth_service.create_session_for_user(session, user.id)
    await session.commit()
    await session.refresh(user)
    return user, session_token, invitation


class InvitationEmailMismatchError(DomainError):
    """The signed-in account is not the one the invitation was sent to."""

    status_code = 403
    detail = (
        "This invitation was sent to a different email address. Sign in "
        "with that address to accept it."
    )


class AlreadyMemberError(DomainError):
    """The signed-in account already belongs to the invitation's organization."""

    status_code = 409
    detail = "You are already a member of this organization."


class EmailNotVerifiedError(DomainError):
    """A hosted instance's signed-in account has not verified its address yet."""

    status_code = 403
    detail = "Verify your email address before accepting an invitation."


async def accept_as_signed_in(session: AsyncSession, *, raw_token: str, user: User) -> Invitation:
    """Redeem an invitation for an existing signed-in user without committing.

    Requires a case-insensitive email match (leaving the invite unused on
    mismatch) and a verified email in hosted or public-demo mode so unverified
    sign-ups cannot claim another user's invite. Caller records audit and commits.
    """
    invitation = await get_valid_invitation(session, raw_token)
    if tenancy.public_demo():
        await auth_service.acquire_owner_set_xact_lock(session, invitation.organization_id)
        # Another acceptance/revocation may have completed while waiting for the lock.
        invitation = await get_valid_invitation(session, raw_token)
    if normalize_email(user.email) != normalize_email(invitation.email):
        raise InvitationEmailMismatchError
    if email_verification_service.is_blocked(user) or (
        tenancy.public_demo() and user.email_verified_at is None
    ):
        raise EmailNotVerifiedError
    member_id: uuid.UUID | None = await session.scalar(
        select(OrganizationMember.id).where(
            OrganizationMember.organization_id == invitation.organization_id,
            OrganizationMember.user_id == user.id,
        )
    )
    if member_id is not None:
        raise AlreadyMemberError
    if tenancy.public_demo():
        members = await session.scalar(
            select(func.count())
            .select_from(OrganizationMember)
            .where(
                OrganizationMember.organization_id == invitation.organization_id,
            )
        )
        if (members or 0) >= DEMO_ORGANIZATION_CAPACITY:
            raise HTTPException(status_code=409, detail="Public demo organization is full.")
        # Invitations minted before PUBLIC_DEMO was enabled cannot elevate access.
        invitation.org_role = OrganizationRole.member.value
    auth_service.add_organization_membership(
        session,
        user,
        organization_id=invitation.organization_id,
        org_role=OrganizationRole(invitation.org_role),
    )
    # If this person was removed earlier, SSO sign-in is blocked from adding them
    # again. Accepting an invitation lifts that block.
    await extensions.on_membership_restored(session, invitation.organization_id, user.id)
    if tenancy.public_demo():
        await _grant_demo_project_access(session, invitation, user)
    else:
        await invitation_project.grant_invited_project(session, invitation, user)
    invitation.used_at = datetime.now(UTC)
    await session.flush()
    return invitation


async def _grant_demo_project_access(
    session: AsyncSession, invitation: Invitation, user: User
) -> None:
    """Grant only ready demos in the invited org; existing project roles win.

    The demos that become ready LATER are shared by
    :func:`share_demo_with_colleagues`, so between them a colleague sees every
    demo of the organization whatever the order of acceptance and generation.
    """
    projects = await session.scalars(
        select(Project.id).where(
            Project.organization_id == invitation.organization_id,
            Project.is_demo.is_(True),
            Project.generation_status == "ready",
            ~select(ProjectMember.id)
            .where(
                ProjectMember.project_id == Project.id,
                ProjectMember.user_id == user.id,
            )
            .exists(),
        )
    )
    session.add_all(
        [
            ProjectMember(
                project_id=project_id,
                user_id=user.id,
                role="viewer",
                added_by_user_id=invitation.invited_by_user_id,
            )
            for project_id in projects
        ]
    )


async def share_demo_with_colleagues(session: AsyncSession, project: Project) -> None:
    """Grant org ``member`` colleagues viewer access to a newly ready public demo.

    No-op outside public-demo mode; preserves any existing project membership.
    Takes the org's owner-set lock (shared with acceptance) so a concurrent
    acceptance cannot miss both grants. Does not commit.
    """
    if not tenancy.public_demo() or not project.is_demo:
        return
    await auth_service.acquire_owner_set_xact_lock(session, project.organization_id)
    colleagues = await session.scalars(
        select(OrganizationMember.user_id).where(
            OrganizationMember.organization_id == project.organization_id,
            OrganizationMember.role == OrganizationRole.member.value,
            ~select(ProjectMember.id)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == OrganizationMember.user_id,
            )
            .exists(),
        )
    )
    session.add_all(
        [
            ProjectMember(
                project_id=project.id,
                user_id=user_id,
                role="viewer",
                added_by_user_id=project.created_by_user_id,
            )
            for user_id in colleagues
        ]
    )
    await session.flush()
