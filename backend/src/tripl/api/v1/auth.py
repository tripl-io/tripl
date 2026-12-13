import hashlib
import logging
import time
from dataclasses import dataclass

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import tenancy
from tripl.api.deps import (
    CurrentUserDep,
    SessionDep,
    refuse_on_public_demo,
    require_browser_session,
)
from tripl.auth_utils import hash_session_token, normalize_email
from tripl.config import settings
from tripl.middleware.rate_limit import (
    enforce,
    invitation_accept_rate_limiter,
    login_rate_limiter,
    password_reset_rate_limiter,
    register_rate_limiter,
    release_login_attempt,
    reserve_login_attempt,
    status_rate_limiter,
    verify_email_confirm_rate_limiter,
    verify_email_rate_limiter,
)
from tripl.models.domain_enums import OrganizationRole
from tripl.models.invitation import Invitation
from tripl.models.user import User
from tripl.schemas.auth import (
    PASSWORD_MAX_LENGTH,
    AuthStatusResponse,
    AuthUserResponse,
    LoginRequest,
    RegisterRequest,
    VerifyEmailConfirmRequest,
    validate_password_strength,
)
from tripl.schemas.invitation import (
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    InvitationPreview,
)
from tripl.services import (
    account_mail,
    audit_service,
    auth_service,
    email_verification_service,
    google_login_service,
    invitation_project,
    invitation_service,
    oidc_login_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_session_cookie(response: Response, session_token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        httponly=True,
        max_age=settings.session_ttl_hours * 60 * 60,
        samesite="lax",
        secure=settings.session_cookie_secure,
        path="/",
    )


def _clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
        path="/",
    )


class PasswordResetRequestBody(BaseModel):
    # EmailStr normalizes the address; a syntactically invalid email is rejected
    # at the boundary (422) before any lookup, same as register.
    email: EmailStr


class PasswordResetConfirmBody(BaseModel):
    token: str = Field(min_length=1, max_length=512)
    new_password: str = Field(max_length=PASSWORD_MAX_LENGTH)

    @field_validator("new_password")
    @classmethod
    def _enforce_password_policy(cls, value: str) -> str:
        # Same shared policy as register — enforced here at the schema boundary
        # so a weak new password never reaches the service.
        return validate_password_strength(value)


class PasswordResetRequestResponse(BaseModel):
    # Neutral, account-agnostic. ``email_configured`` is an instance-wide fact
    # (identical for every caller regardless of the submitted address), so it
    # lets the UI pick the right copy without enabling per-address enumeration.
    message: str
    email_configured: bool


class PasswordResetConfirmResponse(BaseModel):
    message: str


# Account mail goes out after the response (``account_mail``). The routes queue
# these two by their names in this module, which is what the Community and
# Enterprise tests replace to capture the links.
_send_password_reset_email = account_mail.send_password_reset
_send_verification_email = account_mail.send_verification


def _queue_verification_email(
    background_tasks: BackgroundTasks,
    *,
    user: User,
    raw_token: str,
    mail: account_mail.OperatorMail,
) -> None:
    background_tasks.add_task(
        _send_verification_email,
        recipient=user.email,
        verify_link=email_verification_service.build_verification_link(
            mail.app_base_url, raw_token
        ),
        email_config=mail.config,
    )


@dataclass(frozen=True)
class _StatusFacts:
    """The database-read part of ``/auth/status``."""

    has_users: bool
    registration_enabled: bool
    email_configured: bool


# The database-read part of ``/auth/status``, kept per worker for a few seconds
# so a crowd loading the sign-in page costs one round of queries per worker per
# window instead of one per visitor. Safe to share: the handler reads nothing
# of the request (no cookie, header, user or organization) and the queries hit
# the user count and the OPERATOR-scope settings row only. The rest of the
# response comes from in-process settings and is built fresh every time.
# Staleness: an empty instance is never cached (``has_users`` false is not
# stored), so the first account is never told it is not the first and the
# next visitor never sees the first-account note once it is taken. A
# registration-mode or mail-relay change in Settings shows on the sign-in page
# up to this many seconds late on each worker; harmless, as the register and
# password-reset routes read those settings fresh and decide by them.
_STATUS_CACHE_SECONDS = 5.0
_status_cache: tuple[float, _StatusFacts] | None = None


def reset_status_cache() -> None:
    """Forget the cached ``/auth/status`` facts. For tests."""
    global _status_cache
    _status_cache = None


async def _status_facts(session: AsyncSession, *, hosted: bool) -> _StatusFacts:
    global _status_cache
    now = time.monotonic()
    if _status_cache is not None and now - _status_cache[0] < _STATUS_CACHE_SECONDS:
        return _status_cache[1]
    # A hosted instance has no first-user bootstrap, so it reports ``has_users``
    # true without counting: no first-account note, and an unauthenticated
    # caller cannot learn whether the service is empty.
    has_users = True if hosted else await auth_service.has_any_users(session)
    facts = _StatusFacts(
        has_users=has_users,
        registration_enabled=await auth_service.is_registration_allowed(
            session, is_first_user=not has_users
        ),
        email_configured=(await account_mail.operator_mail(session)).can_send,
    )
    if has_users:
        _status_cache = (now, facts)
    return facts


@router.get(
    "/status",
    response_model=AuthStatusResponse,
    dependencies=[Depends(enforce(status_rate_limiter))],
)
async def get_status(session: SessionDep) -> AuthStatusResponse:
    # Unauthenticated on purpose: the login/register screen queries this before
    # anyone is signed in to decide whether to show the first-account note and
    # whether a sign-up form is worth rendering at all.
    # Rate limited on its own bucket (never shares login/register quota), and
    # the database part is cached briefly (``_status_facts``).
    facts = await _status_facts(session, hosted=tenancy.multi_tenant())
    return AuthStatusResponse(
        has_users=facts.has_users,
        registration_enabled=facts.registration_enabled,
        email_configured=facts.email_configured,
        deployment_mode=settings.deployment_mode,
        email_verification_required=email_verification_service.verification_required(),
        google_sign_in=google_login_service.enabled(),
        oidc_sign_in=oidc_login_service.enabled(),
        oidc_button_label=settings.oidc_button_label if oidc_login_service.enabled() else None,
        public_demo=tenancy.public_demo(),
        multi_org=tenancy.policy().multi_org,
    )


@router.post(
    "/register",
    response_model=AuthUserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(enforce(register_rate_limiter)),
        # Visitors sign up with Google: an address it vouches for, and no mail
        # relay needed to verify a typed one.
        Depends(refuse_on_public_demo("take password sign-ups; sign in with Google")),
    ],
)
async def register(
    response: Response,
    session: SessionDep,
    data: RegisterRequest,
    background_tasks: BackgroundTasks,
) -> AuthUserResponse:
    """Self-service sign-up.

    Self-hosted: into the default organization (the first account owns it and
    is a platform admin); ``org_name`` / ``org_slug`` are ignored.

    Hosted: ``org_name`` and ``org_slug`` are required and the account creates
    and owns that organization. It starts unverified — the verification link
    is mailed through the operator relay after the commit (a failed send is
    logged; the user can resend) — so 503 up front when that relay cannot send.
    """
    policy = tenancy.policy()
    if not policy.multi_tenant:
        user, session_token = await auth_service.register_user(session, data)
        _set_session_cookie(response, session_token)
        return await auth_service.build_auth_user_response(session, user)

    mail = await account_mail.operator_mail(session)
    user, session_token, raw_token = await policy.register(
        session, data, email_can_send=mail.can_send
    )
    _queue_verification_email(background_tasks, user=user, raw_token=raw_token, mail=mail)
    _set_session_cookie(response, session_token)
    return await auth_service.build_auth_user_response(session, user)


@router.get(
    "/invitations/{token}",
    response_model=InvitationPreview,
    dependencies=[Depends(enforce(status_rate_limiter))],
)
async def preview_invitation(session: SessionDep, token: str) -> InvitationPreview:
    """Show who an invitation is for, before the invitee has an account.

    Unauthenticated by necessity — the whole point is that this person cannot
    sign in yet. It discloses nothing the token holder does not already have:
    the address it was issued to, the organization role it grants, when it lapses,
    and who sent it to which organization (the invitation email says both), and
    when the invitation names a project, that project's name and the inviter's
    note, nothing else about the project. It does not reveal whether the
    instance has other users, or who they are.

    Shares the cheap /status bucket rather than the redeem bucket: previewing
    is a read, and it must not consume the quota the invitee needs to actually
    redeem. Unknown, expired and used tokens all return the same 400.
    """
    invitation = await invitation_service.get_valid_invitation(session, token)
    inviter_name, organization_name = await invitation_service.invitation_sender(
        session, invitation
    )
    return InvitationPreview(
        email=invitation.email,
        # The organization role the invitee joins with.
        role=OrganizationRole(invitation.org_role),
        expires_at=invitation.expires_at,
        inviter_name=inviter_name,
        organization_name=organization_name,
        project_name=await invitation_project.project_name(session, invitation),
        note=invitation.note,
    )


@router.post(
    "/invitations/{token}/accept",
    response_model=InvitationAcceptResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(enforce(invitation_accept_rate_limiter))],
)
async def accept_invitation(
    request: Request,
    response: Response,
    session: SessionDep,
    token: str,
    data: InvitationAcceptRequest,
    background_tasks: BackgroundTasks,
) -> InvitationAcceptResponse:
    """Redeem an invitation: into a new account, or into the signed-in one.

    When the invitation names a project the account is added to it at the
    invitation's role, if the inviter still manages that project's members, and
    ``project_path`` is that project's Home for the app to open.

    Signed in (a browser session cookie): the invitation adds a membership of
    its organization to THIS account, but only when the account's email is the
    invitation's (case-insensitive) — else 403 and the invitation stays unused;
    on a hosted instance the account must also have verified its address (403);
    409 when the account is already a member. Answers 200 and leaves the
    session as it is (F20 PR6).

    Not signed in: the new-account path. ``password`` is required, the account
    is created with the invitation's address and the new user is signed
    straight in (201). Self-hosted the account counts as email-verified. Hosted
    it starts unverified — the inviter was handed the raw link, so redeeming it
    proves nothing about the address — and a verification link is mailed
    through the operator relay after the commit (a failed send is logged; the
    user can resend).
    Reachable regardless of ``registration_mode`` —
    an owner-issued, single-use, expiring, address-bound invitation is a
    different mechanism from the instance-wide door, so a closed instance can
    still onboard exactly the people its owner named.

    On the register rate-limit bucket, so guessing tokens costs the same as
    hammering signup.

    Public demos require an already signed-in, verified account matching the
    invitation. Anonymous password redemption is refused with 403, without
    creating an account or sending verification mail. Acceptance grants the
    member organization role and viewer access to its existing ready demos;
    existing project grants are preserved. A full demo organization returns 409.
    """
    cookie = request.cookies.get(settings.session_cookie_name)
    signed_in = await auth_service.get_user_by_session_token(session, cookie) if cookie else None
    if signed_in is not None:
        try:
            invitation = await invitation_service.accept_as_signed_in(
                session, raw_token=token, user=signed_in
            )
        except invitation_service.InvitationEmailMismatchError:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    "This invitation was sent to a different email address. Sign in "
                    "with that address to accept it."
                ),
            ) from None
        except invitation_service.EmailNotVerifiedError:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Verify your email address before accepting an invitation.",
            ) from None
        except invitation_service.AlreadyMemberError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="You are already a member of this organization.",
            ) from None
        await _record_acceptance(session, signed_in, invitation, existing_account=True)
        response.status_code = status.HTTP_200_OK
        return await _accept_response(session, signed_in, invitation)

    if tenancy.public_demo():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Sign in with Google before accepting a demo invitation.",
        )
    if data.password is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A password is required to create the account.",
        )
    user, session_token, invitation = await invitation_service.redeem_invitation(
        session, raw_token=token, password=data.password, name=data.name
    )
    await _record_acceptance(session, user, invitation, existing_account=False)
    if email_verification_service.verification_required():
        await _mail_verification_link(session, background_tasks, user)
    _set_session_cookie(response, session_token)
    return await _accept_response(session, user, invitation)


async def _accept_response(
    session: AsyncSession, user: User, invitation: Invitation
) -> InvitationAcceptResponse:
    """The account after an acceptance, with the Home of the project it starts in."""
    account = await auth_service.build_auth_user_response(session, user)
    return InvitationAcceptResponse(
        **account.model_dump(),
        project_path=await invitation_project.landing_path(session, invitation, user),
    )


async def _mail_verification_link(
    session: AsyncSession, background_tasks: BackgroundTasks, user: User
) -> None:
    """Issue ``user`` a verification token, commit, and queue the mail.

    For an account that already exists and is signed in (an invitation just
    redeemed into it). When the operator relay cannot send, nothing is issued:
    a warning is logged and the user can ask again once it can.
    """
    mail = await account_mail.operator_mail(session)
    if not mail.can_send:
        logger.warning("Verification email not sent: the operator email relay cannot send")
        return
    raw_token = await email_verification_service.issue_token(session, user)
    await session.commit()
    _queue_verification_email(background_tasks, user=user, raw_token=raw_token, mail=mail)


async def _record_acceptance(
    session: AsyncSession, user: User, invitation: Invitation, *, existing_account: bool
) -> None:
    """``user.invite_accept``, filed in the invitation's organization. Commits."""
    await audit_service.record(
        session,
        user=user,
        action="user.invite_accept",
        target_type="invitation",
        target_id=invitation.id,
        target_name=invitation.email,
        payload={
            "role": invitation.org_role,
            "existing_account": existing_account,
        },
        organization_id=invitation.organization_id,
    )


def login_account_key(email: str) -> str:
    """Bucket key for one account's sign-ins: a digest of the normalised e-mail."""
    return hashlib.sha256(normalize_email(email).encode()).hexdigest()


@router.post(
    "/login",
    response_model=AuthUserResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(enforce(login_rate_limiter))],
)
async def login(
    request: Request, response: Response, session: SessionDep, data: LoginRequest
) -> AuthUserResponse:
    # Failed-login throttle per account. A token is reserved before the
    # password is verified, so a guess past the limit is refused even when it
    # is right and concurrent guesses cannot all slip through one free token;
    # it is kept only when the password is wrong. Same answer for an address
    # with no account.
    account = login_account_key(data.email)
    retry_after = await reserve_login_attempt(request, account)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests; please retry shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    wrong_password = False
    try:
        user, session_token = await auth_service.authenticate_user(session, data)
    except HTTPException as exc:
        wrong_password = exc.status_code == status.HTTP_401_UNAUTHORIZED
        raise
    finally:
        if not wrong_password:
            await release_login_attempt(request, account)
    _set_session_cookie(response, session_token)
    return await auth_service.build_auth_user_response(session, user)


@router.post(
    "/password-reset/request",
    response_model=PasswordResetRequestResponse,
    dependencies=[Depends(enforce(password_reset_rate_limiter))],
)
async def request_password_reset(
    session: SessionDep,
    data: PasswordResetRequestBody,
    background_tasks: BackgroundTasks,
) -> PasswordResetRequestResponse:
    # Always 200 with a neutral message so the response never reveals whether the
    # address is registered. A token is minted and emailed ONLY when the instance
    # has SMTP configured AND a matching account exists; otherwise nothing is
    # stored or sent. ``email_configured`` is instance-wide, so returning it
    # (for the UI's fallback copy) does not enable enumeration. The flag has to
    # mean "this can actually send"; see ``email_can_send``.
    mail = await account_mail.operator_mail(session)
    if mail.can_send:
        issued = await auth_service.request_password_reset(session, data.email)
        if issued is not None:
            user, raw_token = issued
            background_tasks.add_task(
                _send_password_reset_email,
                recipient=user.email,
                reset_link=account_mail.password_reset_link(mail, raw_token),
                email_config=mail.config,
            )

    return PasswordResetRequestResponse(
        message=auth_service.PASSWORD_RESET_NEUTRAL_MESSAGE,
        email_configured=mail.can_send,
    )


@router.post(
    "/password-reset/confirm",
    response_model=PasswordResetConfirmResponse,
    dependencies=[Depends(enforce(password_reset_rate_limiter))],
)
async def confirm_password_reset(
    session: SessionDep, data: PasswordResetConfirmBody
) -> PasswordResetConfirmResponse:
    # Password strength is enforced on PasswordResetConfirmBody (422); the service
    # validates the token (invalid/expired/used → 400) and applies the change.
    await auth_service.confirm_password_reset(session, data.token, data.new_password)
    return PasswordResetConfirmResponse(
        message="Your password has been reset. You can now sign in with your new password."
    )


@router.post(
    "/verify-email/request",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(enforce(verify_email_rate_limiter))],
)
async def request_email_verification(
    request: Request,
    session: SessionDep,
    current_user: CurrentUserDep,
    background_tasks: BackgroundTasks,
) -> None:
    """Mail the signed-in account a fresh verification link (a resend).

    A browser session only (an API key is 403). 204 without doing anything
    when the address is already verified or the instance does not require
    verification (self-hosted); 503 when the operator relay cannot send.
    Otherwise every earlier link of the account stops working and the new one
    goes out after the response (a failed send is logged).
    """
    require_browser_session(request)
    if (
        not email_verification_service.verification_required()
        or current_user.email_verified_at is not None
    ):
        return
    mail = await account_mail.operator_mail(session)
    if not mail.can_send:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=auth_service.EMAIL_DELIVERY_NOT_CONFIGURED_MESSAGE,
        )
    raw_token = await email_verification_service.issue_token(session, current_user)
    await session.commit()
    _queue_verification_email(background_tasks, user=current_user, raw_token=raw_token, mail=mail)


@router.post(
    "/verify-email/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(enforce(verify_email_confirm_rate_limiter))],
)
async def confirm_email_verification(
    request: Request, session: SessionDep, data: VerifyEmailConfirmRequest
) -> None:
    """Redeem a verification link, signed in as the account it was issued to.

    Needs a browser session (401 without one): the link alone proves only that
    someone read the mail, the session proves it is the account holder who
    did. A session of a different account gets the same 400 as an unknown,
    expired or used token, and the token stays usable. On success every other
    session of the account is signed out, and on a hosted instance an address
    listed in ``PLATFORM_ADMIN_EMAILS`` becomes a platform admin — the only
    place that grant happens. On its own per-IP bucket, sized like
    the login one, so guessing tokens costs what guessing passwords does.
    """
    cookie = request.cookies.get(settings.session_cookie_name)
    signed_in = await auth_service.get_user_by_session_token(session, cookie) if cookie else None
    if cookie is None or signed_in is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to confirm your email address.",
        )
    await email_verification_service.confirm(
        session,
        data.token,
        session_user=signed_in,
        session_token_hash=hash_session_token(cookie),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    response: Response,
    session: SessionDep,
    current_user: CurrentUserDep,
) -> None:
    del current_user
    await auth_service.logout_session(session, request.cookies.get(settings.session_cookie_name))
    _clear_session_cookie(response)


@router.get("/me", response_model=AuthUserResponse)
async def get_me(
    request: Request, session: SessionDep, current_user: CurrentUserDep
) -> AuthUserResponse:
    """The signed-in account with its organization role(s) and the platform-admin flag.

    For an API key it also names the key's organization (``org``) and scope
    (``api_key_scope``): what ``tripl whoami`` prints. Read from the database on
    every call, so a membership added, changed or removed shows at once.
    """
    return await auth_service.build_auth_user_response(
        session, current_user, api_key_scope=getattr(request.state, "api_key_scope", None)
    )
