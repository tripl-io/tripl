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
from tripl.services.accounts import (
    account_mail,
    auth_service,
    email_verification_service,
    instance_login,
    invitation_project,
    invitation_service,
)
from tripl.services.audit import audit_service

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


# Short per-worker cache for the DB-backed part of ``/auth/status`` (unauthenticated,
# reads only user count and operator settings). Empty instances (``has_users=False``)
# are never cached so first-owner bootstrap stays accurate. Up to 5s UI staleness
# on settings changes is harmless because register and reset read fresh.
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
    oidc_sign_in = instance_login.oidc_provider().configured
    return AuthStatusResponse(
        has_users=facts.has_users,
        registration_enabled=facts.registration_enabled,
        email_configured=facts.email_configured,
        deployment_mode=settings.deployment_mode,
        email_verification_required=email_verification_service.verification_required(),
        google_sign_in=instance_login.google_provider().configured,
        oidc_sign_in=oidc_sign_in,
        oidc_button_label=settings.oidc_button_label if oidc_sign_in else None,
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
    """Register a new account and sign it in (201).

    Self-hosted joins the default org (first user owns it and is platform
    admin). Hosted requires ``org_name`` and ``org_slug``, creates that org,
    mails a verification link, and returns 503 if the mail relay cannot send.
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
    """Preview an invitation's email, role, sender, organization, and optional project.

    Unauthenticated. Returns 400 for unknown, expired, or already-used tokens.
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
    """Accept an invitation into the signed-in account (200) or a new account (201).

    Signed in: 403 if the email differs, or is unverified on a hosted or demo
    instance, and the invitation stays usable. 409 if already a member, or if a
    public demo organization is full.
    Signed out: works when sign-up is closed, but not on public demos (403).
    ``password`` is required (422), and 409 if the email already has an account.
    400 for an invalid, expired or used token. ``project_path`` is the home of the
    invited project, or null if there is none the account can open.
    """
    cookie = request.cookies.get(settings.session_cookie_name)
    signed_in = await auth_service.get_user_by_session_token(session, cookie) if cookie else None
    if signed_in is not None:
        invitation = await invitation_service.accept_as_signed_in(
            session, raw_token=token, user=signed_in
        )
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
    # Password strength is enforced on PasswordResetConfirmBody (422); invalid,
    # expired, or used tokens return 400 from the service.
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
    """Send a fresh email verification link to the signed-in user (204).

    Requires a browser session (403 for API keys). Invalidates earlier links.
    No-op 204 if already verified or verification is not required; returns 503
    if the operator mail relay cannot send.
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
    """Confirm an email verification token for the signed-in browser session (204).

    Requires a browser session (401 without one). Returns 400 for unknown,
    expired, used, or other-account tokens. Signs out all other sessions of the
    account on success.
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
