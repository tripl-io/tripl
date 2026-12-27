"""Request- and task-scoped context variables: organization, request ID, branch.

Pure ``contextvars`` state with no HTTP or ASGI dependency. The auth
dependencies in ``api.deps`` bind the organization before any slug lookup.
``OrgPathRewriteMiddleware`` resets it per request, so it cannot leak into the
next one. When unbound, :func:`require_org_id` and every slug lookup raise
:class:`OrgContextMissing` (500), while :func:`current_org` returns ``None``.
Workers look projects up by ID, and scripts use :func:`bound_org`.

Plan-branch context is bound only in :func:`tripl.api.deps.get_branch_id_override`,
cleared only with :func:`no_bound_branch`, and read only in
:func:`tripl.services.audit.audit_service.record`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True)
class OrgRef:
    """Organization a request acts in.

    ``step_in_user_id`` is set for a platform admin's read-only step-in rather
    than membership. ``project_access`` treats it as org ``member`` and project
    ``viewer``, and ``api.deps`` refuses every write under it.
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
    """Re-bind the request id for code running outside ``RequestIDMiddleware``.

    ``logging_config._RequestIDFilter`` overwrites ``record.request_id`` from
    :func:`current_request_id`, so binding here is required for log lines
    emitted from ``ServerErrorMiddleware`` to carry the real id.
    """
    token = _request_id_var.set(request_id)
    try:
        yield
    finally:
        _request_id_var.reset(token)


def current_branch() -> tuple[uuid.UUID, str] | None:
    """Return the bound branch ``(id, name)``, or ``None`` for no branch scope.

    Returns ``None`` on main, on routes without ``BranchIdDep``, and outside
    HTTP requests so background callers degrade to a null branch.
    """
    return _branch_var.get()


@contextmanager
def bound_branch(branch_id: uuid.UUID, branch_name: str) -> Iterator[None]:
    """Bind the branch for the enclosed block, then unbind it.

    Bare ``try``/``finally`` with no ``except`` on purpose: FastAPI raises
    ``FastAPIError("Response not awaited…")`` when a yield dependency swallows
    the endpoint's exception, and a bare ``finally`` re-raises.
    """
    token = _branch_var.set((branch_id, branch_name))
    try:
        yield
    finally:
        _branch_var.reset(token)


@contextmanager
def no_bound_branch() -> Iterator[None]:
    """Unbind the branch for the enclosed block, then bind it again.

    For an audit row about something no branch holds, written by a route that
    binds one for its other rows.
    """
    token = _branch_var.set(None)
    try:
        yield
    finally:
        _branch_var.reset(token)
