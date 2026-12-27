import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from typing import Annotated, cast

from fastapi import Depends, HTTPException, Query, Request, Security, status
from fastapi.dependencies.models import Dependant
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tripl import extensions, tenancy
from tripl.config import settings
from tripl.context import (
    OrgRef,
    bind_org,
    bound_branch,
    current_org,
    current_org_id,
    require_org_id,
)
from tripl.database import get_session
from tripl.middleware.app_path import app_path
from tripl.middleware.org_context import path_org_slug
from tripl.models.domain_enums import ApiKeyScope, OrganizationRole
from tripl.models.plan_branch import BranchKind, BranchStatus, PlanBranch
from tripl.models.project import Project
from tripl.models.user import User
from tripl.services.accounts import api_key_service, email_verification_service
from tripl.services.accounts.session_lookup import get_session_by_token
from tripl.services.orgs import org_resolution
from tripl.services.orgs.org_resolution import ORG_NOT_FOUND, resolve_request_org, suspended_error
from tripl.services.plan import main_plan_policy
from tripl.services.plan.plan_branch_locks import (
    hold_branch_for_plan_write,
    hold_main_plan_for_write,
    locks_rows,
)
from tripl.services.projects import project_access, project_permissions
from tripl.services.projects.project_lookup import (
    PROJECT_NOT_FOUND,
    project_slug_clause,
    resolve_project_id,
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Declares ``ApiKey`` in OpenAPI ``securitySchemes`` for routes behind
#: :func:`get_current_user`. Declaration only: :func:`_resolve_api_key_user`
#: reads the header so cookie auth still works and bad keys return 401. The
#: session cookie is omitted because ``SESSION_COOKIE_NAME`` is env-configurable
#: and ``test_openapi_contract`` pins a static spec.
API_KEY_SCHEME = HTTPBearer(
    scheme_name="ApiKey",
    description="A tripl API key: `Authorization: Bearer tk_...`.",
    auto_error=False,
)


async def _resolve_api_key_user(request: Request, session: AsyncSession) -> User | None:
    """Resolve ``Authorization: Bearer <token>`` to a User.

    Returns ``None`` when no Bearer header is present (caller falls back to
    cookie auth). Raises 401 on a malformed / revoked / expired token so we
    don't silently downgrade an explicit-but-bad token to anonymous.
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    raw_token = auth.removeprefix("Bearer ").strip()
    if not raw_token:
        return None
    api_key = await api_key_service.verify_and_touch(session, raw_token)
    if api_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired API key",
        )
    key_user = await session.get(User, api_key.user_id)
    if key_user is None or api_key.credential_epoch != key_user.credential_epoch:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired API key",
        )
    _refuse_unverified(request, key_user)
    # Stash on request.state so role/scope checks downstream can tell whether
    # the caller is a session user or an API-key client.
    request.state.api_key_id = api_key.id
    request.state.api_key_scope = api_key.scope
    request.state.api_key_project_id = api_key.project_id
    request.state.api_key_org_id = api_key.organization_id
    # Bind the key's organization before get_current_user runs the project-bound
    # key fence, which resolves a project slug.
    await _bind_request_org(request, session, key_user, key_org_id=api_key.organization_id)
    await extensions.api_key_use_gate(request, session, key_user, api_key.organization_id, api_key)
    return key_user


#: Org-free route prefixes where cookie sessions skip org resolution. Identity
#: and instance-wide routes must work for hosted users with zero or multiple
#: orgs and never resolve project slugs. API keys still bind their own org.
_ORG_FREE_PATH_PREFIXES: tuple[str, ...] = (
    "/api/v1/auth/",
    "/api/v1/settings",
    # Operator console: instance-wide, no organization.
    "/api/v1/platform",
    "/api/v1/project-templates",
    # Org management API: ``/orgs`` has no org, and ``/orgs/{org}/...`` resolves
    # its path org in :func:`_resolve_path_org`. Rewritten org-qualified project
    # URLs never match this prefix.
    "/api/v1/orgs",
)


def _app_path(request: Request) -> str:
    """The routed path without any ``root_path`` prefix."""
    return app_path(request.scope)


#: What an account with an unverified address may still reach on a hosted
#: instance: identity routes — who am I, sign out, verify/resend, preview an
#: invitation.
_UNVERIFIED_ALLOWED_PREFIX = "/api/v1/auth/"


def _refuse_unverified(request: Request, user: User) -> None:
    """Enforce email verification on multi-tenant instances.

    Unverified accounts get 403 on all authenticated routes outside
    ``/api/v1/auth/``. Runs before org resolution so the answer does not depend
    on memberships, and blocks API keys as well as cookie sessions.
    """
    if not email_verification_service.is_blocked(user):
        return
    if _app_path(request).startswith(_UNVERIFIED_ALLOWED_PREFIX):
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=email_verification_service.EMAIL_NOT_VERIFIED_MESSAGE,
    )


def _is_org_free(request: Request) -> bool:
    path = _app_path(request)
    return any(
        path == prefix or path.startswith(prefix if prefix.endswith("/") else prefix + "/")
        for prefix in _ORG_FREE_PATH_PREFIXES
    )


async def _bind_request_org(
    request: Request,
    session: AsyncSession,
    user: User,
    *,
    key_org_id: uuid.UUID | None,
) -> None:
    """Resolve the request's organization and bind it for the rest of the request.

    No reset here: the request's fence is ``OrgPathRewriteMiddleware``, which
    unbinds whatever this bound when the request ends
    (:mod:`tripl.context`).
    """
    if key_org_id is None and _is_org_free(request):
        return
    org = await resolve_request_org(
        session,
        user=user,
        key_org_id=key_org_id,
        path_org_slug=path_org_slug(request),
    )
    refuse_step_in_writes(request, org)
    if key_org_id is None:
        await extensions.org_session_gate(request, session, user, org)
    bind_org(org)


STEP_IN_READ_ONLY = "Step-in is read-only"

#: Read-only batch POSTs allowed during a platform-admin step-in because their
#: ID lists outgrow query strings. All other non-safe methods in a stepped-in
#: organization are refused. Named by handler to avoid circular router imports.
STEP_IN_READ_HANDLERS = frozenset(
    {
        "tripl.api.v1.metrics.query_active_signals",
        "tripl.api.v1.metrics.query_signal_series",
        "tripl.api.v1.metrics.get_events_window_metrics",
    }
)


def _handler_of(request: Request) -> str:
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    return f"{getattr(endpoint, '__module__', '')}.{getattr(endpoint, '__qualname__', '')}"


def refuse_step_in_writes(request: Request, org: OrgRef) -> None:
    """Return 403 for writes in an organization bound via platform-admin step-in.

    Enforced by HTTP method (except :data:`STEP_IN_READ_HANDLERS`) rather than
    route gates so no write route can slip through. Step-ins hold org role
    ``member``, so owner/admin reads remain closed as well.
    """
    if org.step_in_user_id is None or request.method in _SAFE_METHODS:
        return
    if _handler_of(request) in STEP_IN_READ_HANDLERS:
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=STEP_IN_READ_ONLY)


async def _ensure_request_org(request: Request, session: AsyncSession, user: User) -> None:
    """Bind the organization if auth did not (e.g. overridden user dependency).

    Prevents ``OrgContextMissing`` on routes or tests that inject a user
    without :func:`get_current_user`. Resolves as a cookie session since key
    org info is only known to the API-key auth path.
    """
    if current_org() is None:
        await _bind_request_org(request, session, user, key_org_id=None)


async def _enforce_project_scope(
    request: Request, session: AsyncSession, project_id: uuid.UUID
) -> None:
    """Restrict a project-bound API key to its own ``/projects/{slug}/...`` routes.

    Routes without ``slug`` return 403. Another project's slug returns 404
    (never 403) so a fenced key cannot probe which project slugs exist.
    """
    slug = request.path_params.get("slug")
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key is scoped to a single project",
        )
    # An unknown slug 404s inside the lookup with the same detail.
    if await resolve_project_id(session, slug) != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=PROJECT_NOT_FOUND)


async def get_current_user(
    request: Request,
    session: SessionDep,
    _api_key: Annotated[HTTPAuthorizationCredentials | None, Security(API_KEY_SCHEME)],
) -> User:
    # Bearer first — agents shouldn't need to send cookies.
    api_user = await _resolve_api_key_user(request, session)
    if api_user is not None:
        project_id = getattr(request.state, "api_key_project_id", None)
        if project_id is not None:
            await _enforce_project_scope(request, session, project_id)
        return api_user

    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    db_session = await get_session_by_token(session, session_token)
    if db_session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    user = db_session.user
    # Which session it is, so a long-lived response (the event stream) can
    # tell when it has been signed out.
    request.state.user_session_id = db_session.id
    # Stamp minted API keys with the authenticating session's epoch so a key
    # created by an in-flight request after a takeover/reset is rejected.
    request.state.session_credential_epoch = db_session.credential_epoch
    # Auth method and SSO org for organizations enforcing SSO sign-in.
    request.state.session_auth_method = db_session.auth_method
    request.state.session_sso_org_id = db_session.sso_organization_id

    _refuse_unverified(request, user)
    await _bind_request_org(request, session, user, key_org_id=None)
    return user


CurrentUserDep = Annotated[User, Depends(get_current_user)]


_ORG_ROLE_UNSET = object()

#: 403 detail of every organization owner/admin gate.
ORG_ADMIN_REQUIRED = "Organization owner or admin role required"
ORG_MEMBERSHIP_REQUIRED = "Organization membership required"
PLATFORM_ADMIN_REQUIRED = "Platform admin required"
#: 403 detail when a route takes an interactive session and the caller is an
#: API key. The owner and operator gates name the session they want instead.
BROWSER_SESSION_REQUIRED = "A browser session is required"
OWNER_SESSION_REQUIRED = "Owner session required"
PLATFORM_ADMIN_SESSION_REQUIRED = "Platform admin session required"


async def request_org_role(
    request: Request, session: AsyncSession, user: User
) -> OrganizationRole | None:
    """The caller's role in the request's bound organization; ``None`` for a non-member.

    Also ``None`` on an org-free route (``/settings``, ``/auth/...``) where a
    cookie session binds no organization. Cached on ``request.state.org_role``
    so the gates of one request query it once.
    """
    cached = getattr(request.state, "org_role", _ORG_ROLE_UNSET)
    if cached is not _ORG_ROLE_UNSET:
        return cast(OrganizationRole | None, cached)
    org_id = current_org_id()
    role = None if org_id is None else await project_access.org_role_of(session, user.id, org_id)
    request.state.org_role = role
    return role


async def require_org_member(
    session: AsyncSession, user: User, org_id: uuid.UUID | None = None
) -> None:
    """Return 403 unless ``user`` belongs to ``org_id`` (default: bound org).

    Required because self-hosted binds the default org for all sessions,
    members or not. Any org role passes; project roles still gate project actions.
    """
    target = org_id if org_id is not None else require_org_id()
    if await project_access.org_role_of(session, user.id, target) is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_MEMBERSHIP_REQUIRED)


#: 403 detail when a ``check_upload`` key reaches any other write.
CHECK_UPLOAD_SCOPE_ONLY = "API key may only upload check runs"


def require_write_scope(request: Request) -> None:
    """Refuse non-``write`` API keys (403) on mutation endpoints.

    Rejects ``read`` and ``check_upload`` keys (``check_upload`` uses
    :func:`get_check_upload_user`). Session users carry no scope tag and pass.
    """
    scope = getattr(request.state, "api_key_scope", None)
    if scope == ApiKeyScope.read:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API key has read-only scope",
        )
    if scope is not None and scope != ApiKeyScope.write:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=CHECK_UPLOAD_SCOPE_ONLY)


def require_browser_session(request: Request, detail: str = BROWSER_SESSION_REQUIRED) -> None:
    """Return 403 when authenticated by an API key of any scope.

    Protects interactive-only actions (access, key, org, and instance admin).
    Call :func:`require_write_scope` first if ``read`` keys should get the
    read-only scope error instead.
    """
    if getattr(request.state, "api_key_scope", None) is not None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def refuse_on_public_demo(what: str) -> Callable[[], None]:
    """A dependency that refuses the route on a public demo instance (403).

    ``what`` completes "This public demo does not …", so the refusal says what
    is off rather than only that something is.
    """

    def refuse() -> None:
        if tenancy.public_demo():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This public demo does not {what}.",
            )

    return refuse


def refuse_writes_on_public_demo(what: str) -> Callable[[Request], None]:
    """:func:`refuse_on_public_demo` for a whole router's writes; reads stay open.

    For surfaces whose every write configures traffic out of the instance (an
    organization's SMTP relay, AI endpoint, SSO, audit webhook, tracker), so the
    settings pages still load and show what is configured.
    """
    refuse = refuse_on_public_demo(what)

    def refuse_writes(request: Request) -> None:
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            refuse()

    return refuse_writes


async def get_write_user(request: Request, user: CurrentUserDep) -> User:
    require_write_scope(request)
    return user


async def require_project_membership(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> None:
    """Hide projects from non-members with 404 (not 403).

    Mounted in ``api.v1.router`` ``protected_dependencies``, so it runs before a
    slug route's own dependencies and stashes ``request.state.project_role``.
    Routes without ``slug`` are not checked: a list or feed must filter by
    membership itself. API keys inherit their user's access.
    """
    await _ensure_request_org(request, session, user)
    await project_access.require_project_access(request, session, user)


async def _project_role(
    request: Request, session: AsyncSession, user: User
) -> project_access.ProjectRole | None:
    """The caller's role in the path's project, from the membership gate's stash.

    Falls back to resolving it (with the same 404 for a non-member) when the
    request did not pass :func:`require_project_membership`, e.g. a route
    mounted outside ``protected_dependencies``.
    """
    role: project_access.ProjectRole | None = getattr(request.state, "project_role", None)
    if role is not None:
        return role
    await _ensure_request_org(request, session, user)
    return await project_access.require_project_access(request, session, user)


async def get_project_role(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> project_access.ProjectRole | None:
    """The caller's role in the path's project; ``None`` on a route without a slug.

    The public, injectable form of :func:`_project_role`: a non-member gets the
    membership gate's 404.
    """
    return await _project_role(request, session, user)


ProjectRoleDep = Annotated[project_access.ProjectRole | None, Depends(get_project_role)]


async def require_project_mutation_access(
    request: Request, session: AsyncSession, user: User
) -> None:
    """Require an editing project role on routes with a project ``slug``.

    Allows org owners/admins and project ``editor`` members (403 for viewers;
    non-members already got 404). Called by :func:`get_editor_user` and checks
    extension permissions for non-owner editors.
    """
    slug = request.path_params.get("slug")
    if not slug:
        return
    role = await _project_role(request, session, user)
    if not project_access.can_edit(role):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Editor access to this project is required",
        )
    if role == project_access.OWNER:
        # An owner or admin of the project's organization holds every permission.
        return
    await _require_project_permission(request, session, user, slug)


#: 403 detail when an extension takes a write permission away from an editor.
PROJECT_PERMISSION_REFUSED = "Your role in this project does not allow this change"


async def _require_project_permission(
    request: Request, session: AsyncSession, user: User, slug: str
) -> None:
    """Return 403 if an installed extension refuses this route's permission.

    Maps the route template via ``project_permissions.permission_for`` and
    resolves ``slug`` in the bound organization. No-op with no extensions.
    """
    if not extensions.extensions():
        return
    route_path = getattr(request.scope.get("route"), "path", "") or ""
    permission = project_permissions.permission_for(route_path)
    project_id = await resolve_project_id(session, slug)
    if await extensions.project_permission_refused(session, user, project_id, permission):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=PROJECT_PERMISSION_REFUSED
        )


async def can_mutate_projects(
    request: Request,
    session: AsyncSession,
    user: User,
    scopes: Sequence[project_access.ProjectMutationScope],
) -> dict[uuid.UUID, bool]:
    """Whether the caller may make at least one kind of change in each project.

    The value behind ``ProjectResponse.can_mutate``: API-key write scope, project
    role, and for editors ``Extension.project_permission_check``. The UI gates
    every write control on it, so it is ``False`` only when extensions refuse
    every permission; answering for one permission would hide the writes a
    docs-only role is allowed. A single write can still answer 403.
    """
    try:
        require_write_scope(request)
    except HTTPException:
        return {scope.project_id: False for scope in scopes}
    refused = {
        scope.project_id
        for scope in scopes
        if scope.allows() and scope.role != project_access.OWNER
    }
    for permission in project_permissions.PERMISSIONS:
        if not refused:
            break
        refused = await extensions.project_permission_refused_many(
            session, user, sorted(refused), permission.key
        )
    return {
        scope.project_id: scope.allows() and scope.project_id not in refused for scope in scopes
    }


async def get_editor_user(request: Request, session: SessionDep, user: CurrentUserDep) -> User:
    """The write gate for plan edits and for creating things in the organization.

    With a ``slug`` in the path: an editing role in that project. Without one
    (``POST /projects``, the demo routes, a data source's schema): membership of
    the bound organization, any role.
    """
    require_write_scope(request)
    if request.path_params.get("slug"):
        await require_project_mutation_access(request, session, user)
    else:
        await _ensure_request_org(request, session, user)
        await require_org_member(session, user)
    return user


async def get_check_upload_user(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> User:
    """Write gate exclusively for uploading ``tripl check`` runs.

    ``check_upload`` keys only need project membership (viewers allowed; skips
    extension permission checks). Browser sessions and ``write`` keys require
    project editor access; ``read`` keys get 403.
    """
    if getattr(request.state, "api_key_scope", None) == ApiKeyScope.check_upload:
        await _project_role(request, session, user)
        return user
    require_write_scope(request)
    await require_project_mutation_access(request, session, user)
    return user


async def get_org_member_user(request: Request, session: SessionDep, user: CurrentUserDep) -> User:
    """Any member of the bound organization (no scope check)."""
    await _ensure_request_org(request, session, user)
    await require_org_member(session, user)
    return user


async def _owner_gate(
    request: Request, session: AsyncSession, user: User, *, key_reachable: bool
) -> User:
    """Shared owner/admin gate for both browser-only and key-reachable owner deps.

    Requires ``write`` scope, org owner or admin in the bound org, and a browser
    session when ``key_reachable`` is false. Keep the slug check after the org
    role check: it proves that the path's project belongs to the bound org,
    which :data:`PROJECT_SCOPED_GATES` relies on.
    """
    require_write_scope(request)
    await _ensure_request_org(request, session, user)
    if not project_access.is_org_admin_role(await request_org_role(request, session, user)):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_ADMIN_REQUIRED)
    if not key_reachable:
        require_browser_session(request, OWNER_SESSION_REQUIRED)
    if (
        request.path_params.get("slug")
        and await _project_role(request, session, user) != project_access.OWNER
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_ADMIN_REQUIRED)
    return user


async def get_owner_user(request: Request, session: SessionDep, user: CurrentUserDep) -> User:
    """Default owner gate: org owner/admin in an interactive browser session.

    Refuses all API keys so leaked tokens cannot manage users, invitations,
    warehouse credentials, scan SQL, audit feeds, or project deletion. Use
    :func:`get_key_reachable_owner_user` only for explicitly audited routes.
    """
    return await _owner_gate(request, session, user, key_reachable=False)


async def get_key_reachable_owner_user(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> User:
    """Owner gate allowing ``write``-scope API keys for audited owner routes.

    Enforces the same org owner/admin and ``write``-scope checks as
    :func:`get_owner_user` without requiring a cookie session. Routes using
    this gate are pinned by ``test_owner_key_gates.py``.
    """
    return await _owner_gate(request, session, user, key_reachable=True)


async def require_platform_admin(request: Request, user: CurrentUserDep) -> User:
    """Operator gate: ``users.is_platform_admin`` in a browser session.

    Grants instance-wide operator and platform-console access only. Does not
    grant org/project access (reads require a live step-in), and org owners
    receive no operator access from their org role.
    """
    require_write_scope(request)
    require_browser_session(request, PLATFORM_ADMIN_SESSION_REQUIRED)
    if not user.is_platform_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=PLATFORM_ADMIN_REQUIRED)
    return user


async def require_org_creator(request: Request, user: CurrentUserDep) -> User:
    """Gate for ``POST /orgs``; the tenancy policy decides.

    The base policy requires a platform admin in a browser session and
    ``multi_org``. This gate adds no check, so an overriding policy must refuse
    API keys itself.
    """
    return await tenancy.policy().require_org_creator(request, user)


_LEGACY_SETTINGS_ORG_STATE_KEY = "legacy_settings_org_id"


async def legacy_settings_org_id(
    request: Request, session: AsyncSession, user: User
) -> uuid.UUID | None:
    """Resolve the org that org-free ``/settings`` reads answer for, cached per request.

    The default org when self-hosted, the user's only active one when hosted, an
    API key's own. ``None`` when there is none, there are several, it is
    suspended, or an extension's session gate refuses. Never fall back to the
    default org on ``None``: that would answer for another tenant.
    """
    cached = getattr(request.state, _LEGACY_SETTINGS_ORG_STATE_KEY, _ORG_ROLE_UNSET)
    if cached is not _ORG_ROLE_UNSET:
        return cast(uuid.UUID | None, cached)
    org_id: uuid.UUID | None
    try:
        org = await resolve_request_org(
            session,
            user=user,
            key_org_id=getattr(request.state, "api_key_org_id", None),
            path_org_slug=None,
        )
    except HTTPException:
        org_id = None
    else:
        org_id = org.id
        try:
            # An organization requiring SSO is not acted in from another session.
            await extensions.org_session_gate(request, session, user, org)
        except extensions.GateRefused:
            org_id = None
    setattr(request.state, _LEGACY_SETTINGS_ORG_STATE_KEY, org_id)
    return org_id


async def is_settings_admin(request: Request, session: AsyncSession, user: User) -> bool:
    """Whether ``user`` is a settings admin of ``/settings``.

    A platform admin, or an owner/admin of the organization the route
    answers for (:func:`legacy_settings_org_id`): the default organization when
    self-hosted, the user's only organization when hosted.
    """
    if user.is_platform_admin:
        return True
    org_id = await legacy_settings_org_id(request, session, user)
    if org_id is None:
        return False
    return project_access.is_org_admin_role(
        await project_access.org_role_of(session, user.id, org_id)
    )


async def get_settings_admin_user(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> User:
    """The admin gate of ``/settings``: :func:`is_settings_admin`, session only."""
    require_write_scope(request)
    require_browser_session(request, OWNER_SESSION_REQUIRED)
    if not await is_settings_admin(request, session, user):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_ADMIN_REQUIRED)
    return user


# Organization management gates.

ORG_OWNER_REQUIRED = "Organization owner role required"
_MANAGED_ORG_STATE_KEY = "managed_org"


async def _resolve_path_org(
    request: Request, session: AsyncSession, user: User
) -> org_resolution.ManagedOrg:
    """Resolve and bind the org named by ``/orgs/{org}/...``, cached per request.

    Returns 404 before scope/role checks for unknown, deleting, non-member, or
    wrong-org API keys so 403 never leaks org existence. Returns 403 for
    suspended orgs and blocks writes during platform-admin read-only step-ins.
    """
    cached = getattr(request.state, _MANAGED_ORG_STATE_KEY, None)
    if isinstance(cached, org_resolution.ManagedOrg):
        return cached
    key_org_id = getattr(request.state, "api_key_org_id", None)
    try:
        org = await org_resolution.resolve_managed_org(
            session,
            slug=str(request.path_params.get("org", "")),
            user_id=user.id,
            key_org_id=key_org_id,
            platform_admin=bool(user.is_platform_admin) and key_org_id is None,
        )
    except org_resolution.OrgNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=ORG_NOT_FOUND) from None
    except org_resolution.OrgSuspendedError:
        raise suspended_error() from None
    ref = OrgRef(id=org.id, slug=org.slug, step_in_user_id=user.id if org.step_in else None)
    refuse_step_in_writes(request, ref)
    if key_org_id is None:
        await extensions.org_session_gate(request, session, user, ref, role=org.role)
    bind_org(ref)
    request.state.org_role = org.role
    setattr(request.state, _MANAGED_ORG_STATE_KEY, org)
    return org


async def get_path_org_member_user(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> User:
    """Any member of the path's organization; an API key of that organization too."""
    await _resolve_path_org(request, session, user)
    return user


async def get_path_org_admin_user(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> User:
    """An owner or admin of the path's organization, from a browser session."""
    org = await _resolve_path_org(request, session, user)
    require_write_scope(request)
    require_browser_session(request, OWNER_SESSION_REQUIRED)
    if not project_access.is_org_admin_role(org.role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_ADMIN_REQUIRED)
    return user


async def get_path_org_owner_user(
    request: Request, session: SessionDep, user: CurrentUserDep
) -> User:
    """An owner of the path's organization, from a browser session."""
    org = await _resolve_path_org(request, session, user)
    require_write_scope(request)
    require_browser_session(request, OWNER_SESSION_REQUIRED)
    if org.role != OrganizationRole.owner:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_OWNER_REQUIRED)
    return user


async def get_org_owner_user(request: Request, session: SessionDep, user: CurrentUserDep) -> User:
    """Require org ``owner`` (not ``admin``) of the bound org in a browser session.

    Used for org-rewritten owner-only settings (such as
    ``/orgs/{org}/audit/webhook``) where ``/orgs/{org}`` path gates do not run.
    """
    await _owner_gate(request, session, user, key_reachable=False)
    if await request_org_role(request, session, user) != OrganizationRole.owner:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ORG_OWNER_REQUIRED)
    return user


def get_managed_org(request: Request) -> org_resolution.ManagedOrg:
    """What the route's path-org gate resolved; declare it AFTER that gate."""
    org = getattr(request.state, _MANAGED_ORG_STATE_KEY, None)
    if not isinstance(org, org_resolution.ManagedOrg):  # pragma: no cover - wiring error
        raise RuntimeError("get_managed_org needs a path-org gate declared before it")
    return org


PathOrgMemberUserDep = Annotated[User, Depends(get_path_org_member_user)]
PathOrgAdminUserDep = Annotated[User, Depends(get_path_org_admin_user)]
PathOrgOwnerUserDep = Annotated[User, Depends(get_path_org_owner_user)]
ManagedOrgDep = Annotated[org_resolution.ManagedOrg, Depends(get_managed_org)]

WriteUserDep = Annotated[User, Depends(get_write_user)]
EditorUserDep = Annotated[User, Depends(get_editor_user)]
CheckUploadUserDep = Annotated[User, Depends(get_check_upload_user)]
OwnerUserDep = Annotated[User, Depends(get_owner_user)]
KeyReachableOwnerUserDep = Annotated[User, Depends(get_key_reachable_owner_user)]
OrgOwnerUserDep = Annotated[User, Depends(get_org_owner_user)]
OrgMemberUserDep = Annotated[User, Depends(get_org_member_user)]
PlatformAdminUserDep = Annotated[User, Depends(require_platform_admin)]
SettingsAdminUserDep = Annotated[User, Depends(get_settings_admin_user)]

_WriteGate = Callable[..., Awaitable[User]]
_GateReplay = Callable[[Request, AsyncSession, User], Awaitable[User]]

# Every write gate, with the call that runs its checks again by hand, passing the
# arguments FastAPI would inject. get_branch_id_override replays a route's gates
# before its read-only 409 (see :func:`_refuse_writes_to_a_read_only_branch`).
_WRITE_GATE_REPLAYS: dict[_WriteGate, _GateReplay] = {
    get_write_user: lambda request, _session, user: get_write_user(request, user),
    get_editor_user: get_editor_user,
    get_check_upload_user: get_check_upload_user,
    get_owner_user: get_owner_user,
    get_key_reachable_owner_user: get_key_reachable_owner_user,
    require_platform_admin: lambda request, _session, user: require_platform_admin(request, user),
    require_org_creator: lambda request, _session, user: require_org_creator(request, user),
    get_settings_admin_user: get_settings_admin_user,
    get_path_org_admin_user: get_path_org_admin_user,
    get_path_org_owner_user: get_path_org_owner_user,
    get_org_owner_user: get_org_owner_user,
}

# Single source of truth for route audits, derived from _WRITE_GATE_REPLAYS so
# every write gate has a replay and audits stay in sync.
WRITE_GATES = frozenset(_WRITE_GATE_REPLAYS)
# Gates that resolve the path's project as well as the caller's role: the
# mutation audit accepts only these on slug routes. ``get_check_upload_user``
# admits a viewer, but only with a ``check_upload`` key. Do not add
# ``require_project_membership``: it is mounted on every protected route and
# admits viewers, so every mutation would pass the audit. Platform and settings
# gates are left out because they resolve no project.
PROJECT_SCOPED_GATES = frozenset(
    {get_editor_user, get_check_upload_user, get_owner_user, get_key_reachable_owner_user}
)

# Merged and closed branches reject plan writes. Main also has status="merged",
# so callers must split off main before checking this set. Photo writes check
# branch writability in ``event_photo_service._get_plan_writable_event``;
# ``PUT /branches/{id}/target-version`` uses path id (see release_target_service).
_READ_ONLY_BRANCH_STATUSES = frozenset({BranchStatus.merged.value, BranchStatus.closed.value})
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Write-gated handler allowed on merged/closed branches because reindexing
# derives search data without mutating the plan. AI describe stays refused.
# Named by handler to avoid router imports; pinned by
# ``test_branch_context_main_and_read_only``.
_DERIVED_DATA_HANDLERS = frozenset({"tripl.api.v1.search.reindex_project_search"})
# Write-gated routes that change no plan row, so they take no plan lock:
# the AI describe suggestions. They are still refused
# on a merged or closed branch (see above), but holding the branch row across
# an LLM call would only make a merge wait for a request that writes nothing.
# Named by handler for the same reason as above; test_merge_races_pg
# fails if a name stops matching a route.
_LOCK_FREE_WRITE_HANDLERS = frozenset(
    {
        "tripl.api.v1.ai.describe_event",
        "tripl.api.v1.ai.describe_event_type",
    }
)


def _write_gates_in(dependant: Dependant) -> list[_WriteGate]:
    """Every write gate in ``dependant``'s tree, in the order FastAPI runs them.

    FastAPI solves a sub-dependency's own dependencies before the sub-dependency
    itself, and siblings in declaration order, so this walk does the same.
    """
    found: list[_WriteGate] = []
    for sub in dependant.dependencies:
        found.extend(gate for gate in _write_gates_in(sub) if gate not in found)
        call = sub.call
        if call is not None and call in _WRITE_GATE_REPLAYS and call not in found:
            found.append(call)
    return found


def _is_a_write(request: Request) -> bool:
    """Return whether this request is a mutation.

    Decided by the route's write gates, not the method: ``POST /ai/ask`` has no
    gate, so it is a read. :data:`_DERIVED_DATA_HANDLERS` are gated but do not
    count. Without a matched route any unsafe method counts, so an unknown write
    is refused. The branch 409 precedes the route's own 404 and schema 422, but
    not the 422 for malformed JSON sent with a JSON Content-Type.
    """
    if request.method in _SAFE_METHODS:
        return False
    route = request.scope.get("route")
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return True
    endpoint = getattr(route, "endpoint", None)
    handler = f"{getattr(endpoint, '__module__', '')}.{getattr(endpoint, '__qualname__', '')}"
    if handler in _DERIVED_DATA_HANDLERS:
        return False
    return bool(_write_gates_in(dependant))


def _writes_the_plan(request: Request) -> bool:
    """Whether this request must hold its branch's plan lock.

    Every write, as :func:`_is_a_write` decides it, less the handlers in
    :data:`_LOCK_FREE_WRITE_HANDLERS`.
    """
    if not _is_a_write(request):
        return False
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    handler = f"{getattr(endpoint, '__module__', '')}.{getattr(endpoint, '__qualname__', '')}"
    return handler not in _LOCK_FREE_WRITE_HANDLERS


async def _refuse_writes_to_a_read_only_branch(
    request: Request, session: AsyncSession, user: User, plan_branch: PlanBranch
) -> None:
    """Return 409 when a write targets a merged or closed branch.

    Replays the route's write gates first, so an unauthorized caller gets 403
    whatever the parameter order. For a plan write the caller has re-read
    ``plan_branch`` ``FOR SHARE``, so a merge in flight is seen here. A close
    takes no row lock: a write already past this check still lands, which is
    accepted because a closed branch can be reopened.
    """
    if plan_branch.status not in _READ_ONLY_BRANCH_STATUSES or not _is_a_write(request):
        return
    dependant = getattr(request.scope.get("route"), "dependant", None)
    if dependant is not None:
        for gate in _write_gates_in(dependant):
            await _WRITE_GATE_REPLAYS[gate](request, session, user)
    if plan_branch.status == BranchStatus.merged.value:
        detail = f"Branch '{plan_branch.name}' is merged, so its plan is read-only"
    else:
        detail = f"Branch '{plan_branch.name}' is closed; reopen it before editing its plan"
    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


async def _hold_main_for_a_plan_write(request: Request, session: AsyncSession, user: User) -> None:
    """:func:`hold_main_for_a_write`, when this request is a plan write in a project.

    Authorization answers first, as for the read-only branch refusal: the
    route's own write gates are replayed before a policy's 409, so a caller who
    may not write at all gets the gate's 403, not an instruction to use a branch.
    """
    slug = request.path_params.get("slug")
    if not slug or not _writes_the_plan(request):
        return
    try:
        await hold_main_for_a_write(session, slug, user)
    except extensions.GateRefused:
        dependant = getattr(request.scope.get("route"), "dependant", None)
        if dependant is not None:
            for gate in _write_gates_in(dependant):
                await _WRITE_GATE_REPLAYS[gate](request, session, user)
        raise


async def hold_main_for_a_write(session: AsyncSession, slug: str, user: User) -> None:
    """Lock main's branch row for a write and enforce main-plan policies.

    Serializes main edits with in-flight branch merges (which also lock main's
    row before conflict checks). Routes that write main without
    :data:`BranchIdDep` must call this directly before reading the plan.
    """
    # ``locks_rows`` first: off PostgreSQL the lock is a no-op, so the lookup
    # would only cost a query per plan write when no extension asks either.
    hold = locks_rows(session)
    if not (hold or extensions.extensions()):
        return
    # Keyed by project id within the bound organization; unknown slugs 404 in the route.
    project_id = await session.scalar(select(Project.id).where(project_slug_clause(slug)))
    if project_id is None:
        return
    if hold:
        await hold_main_plan_for_write(session, project_id)
    await main_plan_policy.refuse_a_blocked_main_write(session, project_id, user.id)


async def get_branch_id_override(
    request: Request,
    session: SessionDep,
    user: CurrentUserDep,
    branch: Annotated[
        str | None,
        Query(description="Plan branch id (UUID) to read and write instead of the main branch."),
    ] = None,
) -> AsyncIterator[uuid.UUID | None]:
    """Resolve ``?branch=`` to a branch UUID or ``None`` for main, binding audit context.

    Typed ``str`` (400 on bad UUID) and declared as ``Query`` for OpenAPI.
    Validates project ownership, locks ``FOR SHARE`` on plan writes, rejects
    merged/closed writes with 409 (after auth), and resets context on teardown.
    """
    if not branch:
        # Unbound rather than bound-to-None: a route with no ``?branch=`` is
        # main, which is what the contextvar's default already says.
        await _hold_main_for_a_plan_write(request, session, user)
        yield None
        return
    try:
        branch_id = uuid.UUID(branch)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid branch id",
        ) from exc
    slug = request.path_params.get("slug")
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Branch context requires a project slug in the path",
        )
    plan_branch = await session.scalar(
        select(PlanBranch)
        .join(Project, Project.id == PlanBranch.project_id)
        .where(PlanBranch.id == branch_id, project_slug_clause(slug))
    )
    if plan_branch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Branch not found",
        )
    if plan_branch.kind == BranchKind.main.value:
        # Normalize main's branch id to ``None`` and leave branch context
        # unbound: services, cache invalidations, and audit rows treat
        # ``branch_id is None`` as main, so passing main's UUID explicitly must
        # behave identically to omitting ``?branch=``.
        await _hold_main_for_a_plan_write(request, session, user)
        yield None
        return
    if _writes_the_plan(request):
        # Re-read under FOR SHARE, in the session the route writes through, so
        # the lock lasts until the write commits: a merge of this branch that is
        # in flight is waited for, and its ``merged`` is what the refusal below
        # reads; a merge that starts later waits for this write before it
        # snapshots the branch. ``plan_branch_locks`` holds
        # the deadlock audit.
        locked = await hold_branch_for_plan_write(session, plan_branch.id)
        if locked is None:
            # Deleted while this request waited for the lock.
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Branch not found",
            )
        plan_branch = locked
    await _refuse_writes_to_a_read_only_branch(request, session, user, plan_branch)
    # The name comes free — the query above already loads the whole row — and it
    # is what keeps an audit entry readable after the branch is deleted.
    with bound_branch(plan_branch.id, plan_branch.name):
        yield plan_branch.id


BranchIdDep = Annotated[uuid.UUID | None, Depends(get_branch_id_override)]

# A read of a plan branch as it will be once merged into main as main is now
# (``plan_branch_merged_plan_service``). Declared once so every read that offers
# it documents it alike.
MergeWithMainDep = Annotated[
    bool,
    Query(
        description=(
            "With `branch`: read the branch merged into main as main is now, not the "
            "copy of main it was opened from. What the branch changed comes from the "
            "branch, everything else from current main; where both changed one field "
            "the branch's value is used unless a choice is stored on the branch. "
            "Read-only. No effect on main."
        )
    ),
]
