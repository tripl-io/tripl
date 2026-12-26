"""Request- and task-scoped context variables: organization, request ID, plan branch.

Pure ``contextvars`` state with no HTTP or ASGI dependency, so services,
logging, tracing and worker tasks read and bind these values without importing
``tripl.middleware``.

Organization context (F20 PR2, GH #273):

Every project lives in exactly one organization, and a project slug is only a
name inside that organization. So a slug is never resolved on its own: it is
resolved against the organization this request is acting in, which this module
carries from the one place that decides it to every place that needs it.

* The one binder is the auth dependency (:func:`tripl.api.deps.get_current_user`
  and ``_resolve_api_key_user``), which resolves the organization through
  :func:`tripl.services.orgs.org_resolution.resolve_request_org` BEFORE anything
  resolves a slug — the project-bound key fence included (critique #2).
* The readers are :mod:`tripl.services.projects.project_lookup` (``resolve_project``,
  ``resolve_project_id``, ``project_slug_clause``) and whatever later needs the
  organization id itself.

An unbound organization is a programming error, not a default:
:func:`require_org_id` raises :class:`OrgContextMissing` (a 500), so a code path
that forgot to resolve one fails loudly instead of quietly reading the default
organization's projects. Worker tasks have no request organization and resolve
projects by id; a script that needs a slug lookup binds one with
:func:`bound_org`.

The fence between requests is :class:`tripl.middleware.org_path_rewrite.
OrgPathRewriteMiddleware`, which sets the variable to ``None`` on entry and
resets it on exit. That reset is load-bearing for the same reason as
:func:`bound_branch`'s: the suite drives the app through
``httpx.ASGITransport``, which awaits it in the CALLER's task, so an unfenced
``set()`` would bleed one request's organization into the next — and a test's
own binding into a request that failed to resolve one.

Plan-branch context for the audit writer:

``audit_service.record`` must not grow a ``branch=`` argument in the
branch-scoped routes that call it — that is a standing invitation for the next
branch-scoped route to forget it, which is how an earlier bug arrived in the first
place. That is a claim about the routes that audit, not about every write route:
whether a write is audited is decided route by route, and some writes record
nothing at all. What this module guarantees is narrower: a row
that IS written from a route that declares ``BranchIdDep``, on a request whose
``?branch=`` resolves to a branch other than main, carries that branch. Two
kinds of request leave ``branch_id`` NULL with a working branch in play: routes
that address the branch by path (``/branches/{id}/revert`` and the like), which
name it in ``target_id`` instead, and routes that deliberately omit
``BranchIdDep`` although the client sends ``?branch=``
(``POST /properties/drifts/{id}/action``, whose write lands on main whatever the
request is scoped to). ``?branch=`` is already resolved in exactly one
place (:func:`tripl.api.deps.get_branch_id_override`), so it is bound there and
read in exactly one place (:func:`tripl.services.audit.audit_service.record`). Those
two are the only binder and the only reader; each names the other in a comment.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True)
class OrgRef:
    """The organization a request acts in. Id and slug travel together.

    ``step_in_user_id`` is set when the caller acts in it through a platform
    admin's read-only step-in (F20 PR14) rather than a membership: that user's
    id. ``services.projects.project_access`` reads it (:func:`stepped_in`) to answer
    organization role ``member`` and project role ``viewer``; ``api.deps``
    refuses every write under it.
    """

    id: uuid.UUID
    slug: str
    step_in_user_id: uuid.UUID | None = None


_org_var: ContextVar[OrgRef | None] = ContextVar("tripl_org", default=None)
_request_id_var: ContextVar[str | None] = ContextVar("tripl_request_id", default=None)
# The id and the name travel as one value so the two can never drift apart: an
# audit row that names a branch it does not point at is worse than no branch.
_branch_var: ContextVar[tuple[uuid.UUID, str] | None] = ContextVar("tripl_branch", default=None)


class OrgContextMissing(RuntimeError):
    """A slug was resolved with no organization bound.

    A programming error — some path skipped org resolution — so it surfaces as a
    500 and is never answered with a default organization.
    """


def current_org() -> OrgRef | None:
    """The organization this request acts in, or ``None`` outside one."""
    return _org_var.get()


def current_org_id() -> uuid.UUID | None:
    ref = _org_var.get()
    return None if ref is None else ref.id


def stepped_in(user_id: uuid.UUID, org_id: uuid.UUID | None = None) -> bool:
    """Whether ``user_id`` acts in the bound organization through a step-in.

    ``org_id`` narrows it to that organization: a step-in never reaches another
    one, whatever the caller passes.
    """
    ref = _org_var.get()
    if ref is None or ref.step_in_user_id is None or ref.step_in_user_id != user_id:
        return False
    return org_id is None or ref.id == org_id


def require_org_id() -> uuid.UUID:
    """The bound organization's id; raises :class:`OrgContextMissing` if unbound."""
    ref = _org_var.get()
    if ref is None:
        raise OrgContextMissing(
            "No organization is bound: resolve one (api.deps) or bind one with bound_org()"
        )
    return ref.id


def bind_org(ref: OrgRef | None) -> Token[OrgRef | None]:
    """Bind ``ref`` for the current context; pair with :func:`reset_org`."""
    return _org_var.set(ref)


def reset_org(token: Token[OrgRef | None]) -> None:
    _org_var.reset(token)


@contextmanager
def bound_org(ref: OrgRef) -> Iterator[None]:
    """Bind the organization for the enclosed block, then unbind it.

    For scripts and tests; request code is bound by the auth dependency. Bare
    ``try``/``finally`` for the reason given in ``bound_branch``.
    """
    token = _org_var.set(ref)
    try:
        yield
    finally:
        _org_var.reset(token)


def current_request_id() -> str | None:
    """Return the request id for the current async task, or None outside a request."""
    return _request_id_var.get()


@contextmanager
def bound_request_id(request_id: str) -> Iterator[None]:
    """Re-bind the contextvar for a block that runs outside the middleware.

    Needed because ``logging_config._RequestIDFilter`` stamps every record from
    :func:`current_request_id` and would overwrite an explicit
    ``extra={"request_id": ...}``. Binding the recovered id around the log call
    is therefore the only way to get the real id onto a log line emitted from
    ServerErrorMiddleware.
    """
    token = _request_id_var.set(request_id)
    try:
        yield
    finally:
        _request_id_var.reset(token)


def current_branch() -> tuple[uuid.UUID, str] | None:
    """The branch this request is scoped to, as ``(id, name)``.

    ``None`` means "no branch scope": a request with no ``?branch=`` or one
    naming main, a route that does not declare ``BranchIdDep``, or any caller
    outside an HTTP request — worker tasks write no audit rows today, but
    a future one must degrade to a null branch rather than raise.
    """
    return _branch_var.get()


@contextmanager
def bound_branch(branch_id: uuid.UUID, branch_name: str) -> Iterator[None]:
    """Bind the branch for the enclosed block, then unbind it.

    Bare ``try``/``finally`` with no ``except`` on purpose: FastAPI 0.141 raises
    ``FastAPIError("Response not awaited…")`` when a yield dependency swallows
    the endpoint's exception, and a bare ``finally`` re-raises.
    """
    token = _branch_var.set((branch_id, branch_name))
    try:
        yield
    finally:
        _branch_var.reset(token)
